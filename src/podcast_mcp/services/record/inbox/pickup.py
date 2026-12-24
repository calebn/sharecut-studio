"""Pick up staged guest inbox envelopes into the open project (#5268).

One pass lists the broker's attempts and derives everything else from that list and the upload
store, so a pass after a crash resumes where the last one stopped. Nothing is written down about
an envelope. The remote copy goes only when the broker sees ``Saved`` or ``Closed``.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from filelock import Timeout as FileLockTimeout

from podcast_mcp.engines.guest_inbox import (
    HostFetched,
    HostLanded,
    HostNeedsReview,
    HostRefused,
    NeedsReviewReason,
    Rejected,
    manifest_ct_len_ok,
)
from podcast_mcp.engines.guest_inbox_host_port import (
    BrokerUnavailable,
    ClosedView,
    HostBroker,
    ListedAttempt,
    NeedsReviewView,
    ObjectGone,
    PickedUpView,
    SavedView,
    StagedView,
    UploadingView,
)
from podcast_mcp.engines.guest_inbox_pickup import (
    Accept,
    AlreadyLanded,
    CapabilityScope,
    HeldFile,
    ObservedPlaintext,
    PickupVerdict,
    Refuse,
    Review,
    SegmentKey,
    held_file,
    pickup_verdict,
    scope_take_index,
)
from podcast_mcp.engines.guest_inbox_ports import InboxCipher, InboxCipherError
from podcast_mcp.engines.guest_inbox_seal import open_manifest, unwrap_content_key
from podcast_mcp.engines.guest_inbox_wire import (
    MANIFEST_OBJECT,
    ROOM_TONE_TAKE_INDEX,
    InboxEnvelope,
    InboxHeader,
    KeyId,
    header_hash,
    parse_header,
    part_bounds,
    part_ciphertext_len,
    part_object_name,
)
from podcast_mcp.models import record_artifacts_dir
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.record.acked_landing import Landed, LandFailed, land_acked
from podcast_mcp.services.record.inbox.capabilities import CapabilityKeyMissing, FileCapabilities
from podcast_mcp.services.record.inbox.cipher import Suite1Cipher
from podcast_mcp.services.record.inbox.download import (
    TransferFailed,
    download_parts,
    fetch_checked,
    has_room,
    staged_path,
    sweep_staging,
)
from podcast_mcp.services.record.inbox.facts import (
    HostInboxRevocations,
    load_facts,
    session_state,
)
from podcast_mcp.services.record.inbox.keys import HostInboxKeys, InboxKeyGeneration
from podcast_mcp.services.record.inbox.outcomes import (
    Deferred,
    Elsewhere,
    InReview,
    NotSetUp,
    PassDone,
    PassResult,
    PickupBusy,
    PickupOutcome,
    Refused,
    SavedToProject,
    Unmatched,
    Waiting,
)
from podcast_mcp.services.record.inbox.private_json import guest_inbox_dir
from podcast_mcp.services.record.landing import room_land_lock
from podcast_mcp.services.record.landing_errors import LandBusyError
from podcast_mcp.services.record.upload import (
    ROOM_TONE_SEGMENT_INDEX,
    UPLOAD_KIND_ROOM_TONE,
    RecordUploadError,
    RecordUploadService,
)
from podcast_mcp.services.record.upload_verified import (
    BedRevoked,
    StoreConflict,
    TakeDiscarded,
    VerifiedFileSpec,
    discard_dead_holds,
    discard_held,
    store_verified_file,
)
from podcast_mcp.util.coded_error import CodedValueError, HostSetupError
from podcast_mcp.util.file_locks import exclusive_file_lock
from podcast_mcp.util.workspace_admission import operation, project_ref

log = logging.getLogger(__name__)

_MAX_PAGES = 1_000
_STOPPED = ("withdrawn", "refused", "key_retired")
_OPEN_TAKE = ("recording", "paused")
_STAGED = StagedView | PickedUpView | NeedsReviewView


class _KeyUnreadable(Exception):
    """One envelope names a key generation that cannot be read."""


@dataclass(frozen=True)
class _Attempt:
    """A listed envelope whose header has been checked, with the pass's workspace."""

    listed: ListedAttempt
    header: InboxHeader
    workspace: ProjectWorkspace
    uploader: RecordUploadService

    @property
    def record_dir(self) -> Path:
        return record_artifacts_dir(self.workspace.project.workspace_dir)

    @property
    def completed_ns(self) -> int:
        state = self.listed.state
        return state.completed_ns if isinstance(state, _STAGED) else 0


@dataclass(frozen=True)
class _Opened:
    envelope: InboxEnvelope
    ck: bytes
    generation: InboxKeyGeneration

    @property
    def key(self) -> SegmentKey:
        manifest = self.envelope.manifest
        return (
            manifest.session_id,
            manifest.take_index,
            manifest.participant_id,
            self.envelope.header.segment_index,
        )


def _pages(broker: HostBroker) -> Iterator[ListedAttempt]:
    cursor: str | None = None
    seen: set[str] = set()
    for _ in range(_MAX_PAGES):
        page = broker.list_attempts(cursor)
        yield from page.attempts
        cursor = page.next_cursor
        if cursor is None:
            return
        if cursor in seen:
            break
        seen.add(cursor)
    raise BrokerUnavailable("the broker's listing does not end")


def _checked_header(listed: ListedAttempt) -> InboxHeader | None:
    """The parsed header, None when the listing disagrees with itself (broker damage)."""
    try:
        header = parse_header(listed.header)
    except CodedValueError:
        return None
    ref = listed.ref
    if (header_hash(header), header.capability_id, header.envelope_id) != (
        ref.header_hash,
        ref.capability_id,
        ref.envelope_id,
    ):
        return None
    if not isinstance(listed.state, _STAGED):
        return header
    lengths = {name: obj.ct_len for name, obj in listed.objects.items()}
    manifest_len = lengths.pop(MANIFEST_OBJECT, None)
    wanted = {
        part_object_name(seq): part_ciphertext_len(header.wav_byte_length, seq)
        for seq in range(header.part_count)
    }
    if manifest_len is None or not manifest_ct_len_ok(header, manifest_len) or lengths != wanted:
        return None
    return header


class InboxPickup:
    """Every port is required. Nothing here creates keys, capabilities or a broker."""

    def __init__(
        self,
        broker: HostBroker,
        keys: HostInboxKeys,
        capabilities: FileCapabilities,
        revocations: HostInboxRevocations,
        cipher: InboxCipher | None = None,
        lock_dir: Path | None = None,
    ) -> None:
        self._broker = broker
        self._keys = keys
        self._capabilities = capabilities
        self._revocations = revocations
        self._cipher = cipher or Suite1Cipher()
        self._lock_dir = lock_dir

    def pickup_once(self, workspace: ProjectWorkspace) -> PassResult:
        """One pass over every listed attempt, keepers before room tone.

        Broker outages and refusals, and unreadable keys or project stores, raise and end the
        pass with nothing reported for the envelope they struck.
        """
        lock = exclusive_file_lock((self._lock_dir or guest_inbox_dir()) / "pickup.lock")
        try:
            lock.acquire()
        except FileLockTimeout:
            return PickupBusy()
        try:
            if not self._keys.is_set_up():
                return NotSetUp()
            sweep_staging(record_artifacts_dir(workspace.project.workspace_dir))
            uploader = RecordUploadService(workspace.project)
            listed = sorted(_pages(self._broker), key=self._is_room_tone)
            self._drop_dead_holds(uploader, listed)
            return PassDone(
                tuple((item.ref, self._pick_up(item, workspace, uploader)) for item in listed)
            )
        finally:
            lock.release()

    def _drop_dead_holds(self, uploader: RecordUploadService, listed: list[ListedAttempt]) -> None:
        live = {
            item.ref.envelope_id.hex() for item in listed if not isinstance(item.state, ClosedView)
        }
        try:
            discard_dead_holds(uploader, live)
        except RecordUploadError as exc:
            log.warning("inbox pickup left a held file for the next pass: %s", exc)

    def _is_room_tone(self, listed: ListedAttempt) -> bool:
        header = _checked_header(listed)
        if header is None:
            return False
        try:
            scope = self._capabilities.get(header.capability_id)
        except HostSetupError:
            return False
        try:
            generation = self._generation(header.inbox_key_id) if scope else None
        except _KeyUnreadable:
            return False
        if scope is None or generation is None:
            return False
        return scope_take_index(header, scope, generation.link_root) == ROOM_TONE_TAKE_INDEX

    def _pick_up(
        self, listed: ListedAttempt, workspace: ProjectWorkspace, uploader: RecordUploadService
    ) -> PickupOutcome:
        header = _checked_header(listed)
        if header is None:
            return Deferred("listing_damaged")
        attempt = _Attempt(listed, header, workspace, uploader)
        try:
            return self._by_ownership(attempt)
        except _KeyUnreadable as exc:
            log.error("inbox key: %s", exc)
            return Deferred("key_unreadable")
        except ObjectGone:
            return Deferred("object_gone")
        except RecordUploadError as exc:
            log.warning("inbox pickup could not store an envelope: %s", exc)
            return Deferred("upload_refused")

    def _generation(self, key_id: KeyId) -> InboxKeyGeneration | None:
        try:
            return self._keys.generation(key_id)
        except HostSetupError as exc:
            raise _KeyUnreadable(str(exc)) from exc

    def _by_ownership(self, attempt: _Attempt) -> PickupOutcome:
        """Only a project that knows the envelope's session may report on it."""
        project = attempt.workspace.project
        try:
            scope = self._capabilities.get(attempt.header.capability_id)
        except CapabilityKeyMissing as exc:
            if session_state(project, exc.session_id) is None:
                return Elsewhere()
            return self._review(attempt, "no_key")
        except HostSetupError as exc:
            log.error("inbox capability row: %s", exc)
            return Deferred("capability_unreadable")
        if scope is None:
            return self._unclaimed(attempt)
        if session_state(project, scope.session_id) is None:
            return Elsewhere()
        generation = self._generation(attempt.header.inbox_key_id)
        if generation is None:
            return self._review(attempt, "no_key")
        held = self._held(attempt, scope, generation)
        if isinstance(held, HeldFile) and held.landed:
            if isinstance(attempt.listed.state, ClosedView) and (
                attempt.listed.state.cause == "withdrawn"
            ):
                return Deferred("not_staged")
            return self._prove(attempt, scope, generation)
        if not isinstance(attempt.listed.state, _STAGED):
            return Deferred("not_staged")
        if self._take_open(attempt, scope.session_id):
            return Deferred("take_open")
        if isinstance(held, HeldFile):
            return self._land(attempt, scope, generation, held.key)
        opened = self._open(attempt, generation)
        if not isinstance(opened, _Opened):
            return opened
        return self._receive(attempt, scope, opened)

    def _unclaimed(self, attempt: _Attempt) -> PickupOutcome:
        if not isinstance(attempt.listed.state, _STAGED):
            return Unmatched()
        generation = self._generation(attempt.header.inbox_key_id)
        if generation is None:
            return Unmatched()
        opened = self._open(attempt, generation, report=False)
        if not isinstance(opened, _Opened):
            return Unmatched()
        session_id = opened.envelope.manifest.session_id
        if session_state(attempt.workspace.project, session_id) is None:
            return Unmatched()
        if self._take_open(attempt, session_id):
            return Deferred("take_open")
        return self._act(attempt, self._verdict(attempt, None, opened))

    def _open(
        self, attempt: _Attempt, generation: InboxKeyGeneration, *, report: bool = True
    ) -> _Opened | PickupOutcome:
        listed = attempt.listed
        sealed = fetch_checked(
            self._broker, listed.ref, MANIFEST_OBJECT, listed.objects[MANIFEST_OBJECT]
        )
        if sealed is None:
            return self._review(attempt, "refetch") if report else Unmatched()
        try:
            ck = unwrap_content_key(self._cipher, attempt.header, generation.inbox_sk, "inbox")
            manifest = open_manifest(self._cipher, ck, attempt.header, sealed)
        except (InboxCipherError, CodedValueError):
            return self._review(attempt, "no_key") if report else Unmatched()
        return _Opened(InboxEnvelope(attempt.header, manifest), ck, generation)

    def _verdict(
        self,
        attempt: _Attempt,
        scope: CapabilityScope | None,
        opened: _Opened,
        observed: ObservedPlaintext | None = None,
    ) -> PickupVerdict:
        """``observed`` None is the preflight: the manifest's own digests."""
        manifest = opened.envelope.manifest
        facts = load_facts(
            attempt.workspace.project,
            attempt.uploader,
            self._revocations,
            attempt.header.capability_id,
            None if scope is None else scope.capability,
            opened.key,
        )
        verdict = pickup_verdict(
            opened.envelope,
            facts,
            observed or ObservedPlaintext(manifest.part_sha256, manifest.file_sha256),
            {attempt.header.inbox_key_id: opened.generation.link_root},
            attempt.completed_ns,
        )
        if isinstance(verdict, Accept | AlreadyLanded) or verdict == Review("landed_different"):
            digest = manifest.file_sha256.hex()
            if attempt.uploader.room_tone_revoked(opened.key, digest, attempt.completed_ns):
                return Refuse("guest_withdrew")
        return verdict

    def _held(
        self, attempt: _Attempt, scope: CapabilityScope, generation: InboxKeyGeneration
    ) -> HeldFile | Refuse | Review | None:
        take_index = scope_take_index(attempt.header, scope, generation.link_root)
        if take_index is None:
            return None
        key = (scope.session_id, take_index, scope.participant_id, attempt.header.segment_index)
        facts = load_facts(
            attempt.workspace.project,
            attempt.uploader,
            self._revocations,
            scope.capability_id,
            scope.capability,
            key,
        )
        held = held_file(attempt.header, scope, facts, generation.link_root, attempt.completed_ns)
        digest = held.file_sha256.hex() if isinstance(held, HeldFile) else ""
        if attempt.uploader.room_tone_revoked(key, digest, attempt.completed_ns):
            return Refuse("guest_withdrew")
        return held

    def _take_open(self, attempt: _Attempt, session_id: str) -> bool:
        snap = session_state(attempt.workspace.project, session_id)
        return snap is not None and snap.state in _OPEN_TAKE

    def _receive(self, attempt: _Attempt, scope: CapabilityScope, opened: _Opened) -> PickupOutcome:
        verdict = self._verdict(attempt, scope, opened)
        if isinstance(verdict, AlreadyLanded):
            return self._prove(attempt, scope, opened.generation)
        if not isinstance(verdict, Accept):
            return self._act(attempt, verdict)
        header, manifest = attempt.header, opened.envelope.manifest
        if not has_room(attempt.record_dir, header.wav_byte_length):
            return Deferred("disk_full")
        staged = staged_path(attempt.record_dir, attempt.listed.ref.header_hash)
        try:
            observed = download_parts(
                self._broker,
                self._cipher,
                attempt.listed.ref,
                header,
                manifest,
                opened.ck,
                attempt.listed.objects,
                staged,
            )
            if isinstance(observed, TransferFailed):
                return self._review(attempt, "refetch")
            verdict = self._verdict(attempt, scope, opened, observed)
            if not isinstance(verdict, Accept | AlreadyLanded):
                return self._act(attempt, verdict)
            if self._stopped(attempt):
                return Deferred("not_staged")
            stopped = self._commit(attempt, scope, opened, observed, staged)
        finally:
            staged.unlink(missing_ok=True)
        return stopped or self._land(attempt, scope, opened.generation, opened.key)

    def _commit(
        self,
        attempt: _Attempt,
        scope: CapabilityScope,
        opened: _Opened,
        observed: ObservedPlaintext,
        staged: Path,
    ) -> PickupOutcome | None:
        """Recheck and store under the room's land lock. None when the file is now stored."""
        project = attempt.workspace.project
        session_id = opened.key[0]
        try:
            with (
                operation(project_ref(project)),
                room_land_lock(project.workspace_path(), session_id),
            ):
                verdict = self._verdict(attempt, scope, opened, observed)
                if isinstance(verdict, AlreadyLanded):
                    return None
                if not isinstance(verdict, Accept):
                    return self._act(attempt, verdict)
                if self._take_open(attempt, session_id):
                    return Deferred("take_open")
                spec = _file_spec(opened, attempt.completed_ns)
                stored = store_verified_file(attempt.uploader, spec, staged)
        except LandBusyError:
            return Deferred("land_busy")
        if isinstance(stored, StoreConflict):
            return self._review(attempt, "landed_different")
        if isinstance(stored, TakeDiscarded):
            return self._act(attempt, Refuse("take_discarded"))
        if isinstance(stored, BedRevoked):
            return self._act(attempt, Refuse("guest_withdrew"))
        return None

    def _stopped(self, attempt: _Attempt) -> bool:
        """Report that Studio holds the bytes, and read whether the envelope is still wanted.

        Asked before storing and before landing, because ``HostLanded`` turns a withdrawn
        envelope into ``Saved``.
        """
        answer = self._broker.report(attempt.listed.ref, HostFetched())
        stopped = isinstance(answer, ClosedView) and answer.cause in _STOPPED
        if stopped:
            discard_held(attempt.uploader, attempt.header.envelope_id.hex())
        return stopped

    def _land(
        self,
        attempt: _Attempt,
        scope: CapabilityScope,
        generation: InboxKeyGeneration,
        key: SegmentKey,
    ) -> PickupOutcome:
        held = self._held(attempt, scope, generation)
        if isinstance(held, Refuse | Review):
            return self._act(attempt, held)
        if held is None:
            return self._review(attempt, "landed_different")
        if not held.landed:
            if self._stopped(attempt):
                return Deferred("not_staged")
            room_tone = key[1] == ROOM_TONE_TAKE_INDEX
            envelope = attempt.header.envelope_id.hex()
            releasing = RecordUploadService(attempt.workspace.project, release=envelope)
            releasing.claim_hold(key, held.file_sha256.hex(), envelope)
            outcome = land_acked(
                attempt.workspace,
                releasing,
                key,
                held.file_sha256.hex(),
                UPLOAD_KIND_ROOM_TONE if room_tone else "keeper",
            )
            if isinstance(outcome, LandFailed):
                if outcome.busy:
                    return Deferred("land_busy")
                return self._review(attempt, "land_failed")
            if not isinstance(outcome, Landed):
                first_take = outcome.reason is None
                return Waiting("room_tone_first_take" if first_take else "room_tone_host")
        return self._prove(attempt, scope, generation)

    def _prove(
        self, attempt: _Attempt, scope: CapabilityScope, generation: InboxKeyGeneration
    ) -> PickupOutcome:
        """The only source of a ``saved_mac``: a landed row with this envelope's digest."""
        held = self._held(attempt, scope, generation)
        if isinstance(held, Refuse | Review):
            return self._act(attempt, held)
        if held is None or not held.landed:
            return self._review(attempt, "land_failed")
        answer = self._broker.report(attempt.listed.ref, HostLanded(held.saved_mac))
        if isinstance(answer, SavedView):
            return SavedToProject()
        if isinstance(answer, Rejected):
            log.error("the broker rejected a saved proof: %s", answer.reason)
        return Deferred("proof_rejected")

    def _act(self, attempt: _Attempt, verdict: PickupVerdict) -> PickupOutcome:
        if isinstance(verdict, Refuse):
            discard_held(attempt.uploader, attempt.header.envelope_id.hex())
            self._broker.report(attempt.listed.ref, HostRefused(verdict.kind))
            return Refused(verdict.kind)
        assert isinstance(verdict, Review)
        return self._review(attempt, verdict.reason)

    def _review(self, attempt: _Attempt, reason: NeedsReviewReason) -> PickupOutcome:
        state = attempt.listed.state
        if isinstance(state, UploadingView | ClosedView):
            return Deferred("not_staged")
        if not (isinstance(state, NeedsReviewView) and state.reason == reason):
            self._broker.report(attempt.listed.ref, HostNeedsReview(reason))
        return InReview(reason)


def _file_spec(opened: _Opened, completed_ns: int) -> VerifiedFileSpec:
    header, manifest = opened.envelope.header, opened.envelope.manifest
    key = opened.key
    if manifest.kind == "room_tone":
        key = (key[0], key[1], key[2], ROOM_TONE_SEGMENT_INDEX)
    return VerifiedFileSpec(
        key=key,
        kind=manifest.kind,
        file_sha256=manifest.file_sha256,
        part_sha256=manifest.part_sha256,
        envelope=header.envelope_id.hex(),
        completed_ns=completed_ns,
        part_lengths=tuple(
            end - start
            for start, end in (
                part_bounds(header.wav_byte_length, seq) for seq in range(header.part_count)
            )
        ),
        join_offset_ms=manifest.join_offset_ms,
        clipping=manifest.clipping,
        clipping_truncated=manifest.clipping_truncated,
        input_device=manifest.input_device,
    )

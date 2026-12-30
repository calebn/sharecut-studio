"""The guest's side of a video segment's upload: presign, complete and status.

The parts go to the bucket, or straight to this computer through the host's page (#6041).
Everything but where a part is put is the same: the ledger, consent, quotas, retries and
landing. A row's object key says which of the two stores holds it.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import Literal

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import CorsStatus
from podcast_mcp.services.record import room_clock
from podcast_mcp.services.record.service import RecordSessionService, record_hub_key
from podcast_mcp.services.record.state import (
    RecordSnapshot,
    find_participant,
)
from podcast_mcp.services.record.upload import RecordUploadError
from podcast_mcp.services.record.upload_direct import (
    is_open_video_key,
    is_peer_video_key,
    plan_video_multipart,
    video_segment_object_key,
)
from podcast_mcp.services.record.video_kept import held_segments, kept_segments
from podcast_mcp.services.record.video_landing_authority import (
    removed_cut,
    segment_agreed,
    segment_start_sec,
)
from podcast_mcp.services.record.video_peer_store import PeerVideoStore
from podcast_mcp.services.record.video_segment_store import (
    VideoSegmentKey,
    VideoSegmentReason,
    VideoSegmentRow,
    VideoSegmentState,
    VideoSegmentStore,
    cached_video_segment_store,
)
from podcast_mcp.services.record.video_upload_caps import (
    VIDEO_PART_BYTES,
    VIDEO_PRESIGN_TTL_S,
    TakeSpan,
    VideoObjectRejectedError,
    VideoPartsMissingError,
    VideoSegmentConflictError,
    VideoStoreUnavailableError,
    VideoUploadGoneError,
    VideoUploadNotAbortedError,
    check_video_declared,
    check_video_timing,
    video_part_count,
)
from podcast_mcp.services.record.video_upload_multipart import (
    VideoMultipartSegmentTarget,
    abort_video_multipart,
    complete_video_multipart,
    discard_rejected_upload,
    matching_uploaded_parts,
    presign_video_multipart_parts,
)
from podcast_mcp.services.session_sync import sync_db_path
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.object_store import (
    MultipartUploadGoneError,
    ObjectStoreClient,
    PartChecksumMode,
    PartStore,
    part_checksum_b64,
    upload_part_headers,
)
from podcast_mcp.util.workspace_admission import project_ref

log = logging.getLogger(__name__)

_S = VideoSegmentState
_PURGE_STATES = frozenset({_S.REFUSED, _S.DISCARDED, _S.EXPIRED})
_DIGEST_CHARS: dict[PartChecksumMode, int] = {"sha256": 44, "md5": 24}
_PUT_HEADER: dict[PartChecksumMode, str] = {
    "sha256": "x-amz-checksum-sha256",
    "md5": "content-md5",
}
_ABORT_ROUNDS = 3


@dataclass(frozen=True)
class GuestVideoPresign:
    take_index: int
    segment_index: int
    sha256: str | None
    declared_bytes: int
    start_session_sec: float
    duration_sec: float
    rung_id: str
    parts: tuple[tuple[int, str], ...]


@dataclass(frozen=True)
class GuestVideoPart:
    n: int
    url: str
    content_length: int
    headers: dict[str, str]


@dataclass(frozen=True)
class GuestVideoTicketPart:
    """A part for the host's page: the ticket stands in for a bucket's URL."""

    n: int
    ticket: str
    content_length: int


@dataclass(frozen=True)
class GuestVideoTarget:
    #: ``direct`` to the bucket, or ``peer``: over the data channel to the host's page.
    mode: Literal["direct", "peer"]
    state: str
    checksum: PartChecksumMode
    part_bytes: int
    part_count: int
    expires_at_ms: int
    uploaded: tuple[int, ...]
    parts: tuple[GuestVideoPart, ...] | tuple[GuestVideoTicketPart, ...]


@dataclass(frozen=True)
class CompleteOutcome:
    state: str
    wake: bool


@dataclass(frozen=True)
class GuestVideoStatus:
    take_index: int
    segment_index: int
    state: str
    file_ack: bool
    landed: bool
    land_failed: bool
    reason: str | None
    file_sha256: str
    byte_length: int
    kept: bool
    #: This computer holds the bytes, read back and checked, on the timeline or not.
    on_host: bool


class _RecheckRefused(Exception):
    def __init__(self, cause: Exception) -> None:
        super().__init__("recheck refused")
        self.cause = cause


@dataclass(frozen=True)
class _PartStores:
    workspace: Path
    bucket: ObjectStoreClient | None

    def of(self, object_key: str) -> PartStore | None:
        """The store that holds this object; None for a bucket that is no longer set up."""
        return PeerVideoStore(self.workspace) if is_peer_video_key(object_key) else self.bucket


def _store(ws: ProjectWorkspace) -> VideoSegmentStore:
    return cached_video_segment_store(
        sync_db_path(ws.project), workspace_ref=project_ref(ws.project)
    )


def _traceback_only(
    exc: Exception,
) -> tuple[type[BaseException], BaseException, TracebackType | None]:
    name = type(exc).__name__
    return VideoStoreUnavailableError, VideoStoreUnavailableError(name), exc.__traceback__


@contextmanager
def _store_call() -> Iterator[None]:
    try:
        yield
    except (CodedError, _RecheckRefused):
        raise
    except Exception as exc:
        log.warning(
            "video store call failed (%s)", type(exc).__name__, exc_info=_traceback_only(exc)
        )
        raise VideoStoreUnavailableError("the video store is unavailable") from None


def _target_of(row: VideoSegmentRow) -> VideoMultipartSegmentTarget:
    return VideoMultipartSegmentTarget(
        row.session_id,
        row.participant_id,
        row.take_index,
        row.segment_index,
        row.sha256,
        row.declared_bytes,
    )


def _abort(client: PartStore, row: VideoSegmentRow, object_key: str, upload_id: str) -> None:
    with _store_call():
        abort_video_multipart(
            client,
            session_id=row.session_id,
            participant_id=row.participant_id,
            take_index=row.take_index,
            segment_index=row.segment_index,
            sha256=row.sha256,
            object_key=object_key,
            upload_id=upload_id,
        )


def _checked_parts(request: GuestVideoPresign) -> Mapping[int, str]:
    declared = check_video_declared(request.declared_bytes)
    check_video_timing(request.start_session_sec, request.duration_sec)
    max_part = (
        declared // VIDEO_PART_BYTES if request.sha256 is None else video_part_count(declared)
    )
    digests = dict(request.parts)
    if len(digests) != len(request.parts) or any(not 1 <= n <= max_part for n in digests):
        raise RecordUploadError("invalid parts")
    return digests


def _put_url_status(
    client: ObjectStoreClient,
    object_key: str,
    mode: PartChecksumMode,
    put_allowed: Callable[[str, str], CorsStatus],
) -> CorsStatus | None:
    digest = part_checksum_b64(mode, b"")
    checksum = {"checksum_sha256_b64": digest} if mode == "sha256" else {"content_md5_b64": digest}
    try:
        url = client.presign_upload_part(
            object_key,
            "probe",
            1,
            expires_in=VIDEO_PRESIGN_TTL_S,
            content_length=1,
            **checksum,
        )
    except Exception as exc:
        log.warning(
            "video part URL signing failed (%s)",
            type(exc).__name__,
            exc_info=_traceback_only(exc),
        )
        return None
    with _store_call():
        return put_allowed(url, _PUT_HEADER[mode])


def _abort_replaced(stores: _PartStores, old: VideoSegmentRow, object_key: str) -> str:
    """End the replaced upload. One in the store that the segment leaves may stay behind.

    That store may be the reason to leave: a bucket's own rule clears it after 14 days, and the
    landing worker clears the host's folder.
    """
    assert old.upload_id is not None
    old_store = stores.of(old.object_key)
    leaves = is_peer_video_key(old.object_key) != is_peer_video_key(object_key)
    if old_store is not None:
        try:
            _abort(old_store, old, old.object_key, old.upload_id)
        except VideoStoreUnavailableError:
            if not leaves:
                raise
    return old.upload_id


def _reserve(
    store: VideoSegmentStore,
    stores: _PartStores,
    key: VideoSegmentKey,
    object_key: str,
    request: GuestVideoPresign,
    take_span: TakeSpan,
) -> VideoSegmentRow:
    aborted: str | None = None
    for _ in range(_ABORT_ROUNDS):
        try:
            result = store.reserve(
                key,
                sha256=request.sha256,
                declared_bytes=request.declared_bytes,
                object_key=object_key,
                start_session_sec=request.start_session_sec,
                duration_sec=request.duration_sec,
                rung_id=request.rung_id,
                take_span=take_span,
                aborted_upload_id=aborted,
            )
        except VideoUploadNotAbortedError as exc:
            aborted = _abort_replaced(stores, exc.row, object_key)
            continue
        old = result.replaced
        if (
            old is not None
            and old.upload_id is not None
            and old.object_key != result.row.object_key
            and (old_store := stores.of(old.object_key)) is not None
        ):
            with suppress(VideoStoreUnavailableError), _store_call():
                old_store.delete_object(old.object_key)
        return result.row
    raise VideoStoreUnavailableError("the video segment keeps changing")


def _attach(
    store: VideoSegmentStore,
    client: PartStore,
    row: VideoSegmentRow,
    expected: str | None,
) -> VideoSegmentRow:
    with _store_call():
        planned = plan_video_multipart(
            client,
            row.session_id,
            row.participant_id,
            row.take_index,
            row.segment_index,
            row.declared_bytes,
            None if is_open_video_key(row.object_key) else row.sha256,
            peer=is_peer_video_key(row.object_key),
        )
    done = store.set_upload_id(row.key, row.sha256, planned.upload_id, expected=expected)
    current = done.row
    if current is None:
        raise VideoStoreUnavailableError("the video segment is gone")
    if not done.applied and current.upload_id != planned.upload_id:
        _abort(client, row, planned.object_key, planned.upload_id)
    return current


def _same_request(
    row: VideoSegmentRow, request: GuestVideoPresign, object_key: str
) -> VideoSegmentRow:
    expected_sha = request.sha256 or ""
    if row.sha256 != expected_sha or row.declared_bytes != request.declared_bytes:
        raise VideoSegmentConflictError("the video segment was replaced by other bytes")
    if row.state in {_S.FAILED, _S.EXPIRED} or row.object_key != object_key:
        raise VideoStoreUnavailableError("the video segment changed during the upload")
    return row


def _answer(
    row: VideoSegmentRow,
    mode: PartChecksumMode,
    uploaded: tuple[int, ...] = (),
    parts: tuple[GuestVideoPart, ...] | tuple[GuestVideoTicketPart, ...] = (),
) -> GuestVideoTarget:
    return GuestVideoTarget(
        "peer" if is_peer_video_key(row.object_key) else "direct",
        row.state.value,
        mode,
        VIDEO_PART_BYTES,
        video_part_count(row.declared_bytes),
        int((time.time() + VIDEO_PRESIGN_TTL_S) * 1000),
        uploaded,
        parts,
    )


def _list_target(
    client: PartStore,
    row: VideoSegmentRow,
    mode: PartChecksumMode,
    digests: Mapping[int, str],
) -> GuestVideoTarget | None:
    assert row.upload_id is not None
    with _store_call():
        try:
            if not digests:
                stored = matching_uploaded_parts(
                    client.list_parts(row.object_key, row.upload_id),
                    declared_bytes=row.declared_bytes,
                    total_parts=video_part_count(row.declared_bytes),
                )
                return _answer(row, mode, tuple(part.part_number for part in stored))
            result = presign_video_multipart_parts(
                client,
                target=_target_of(row),
                object_key=row.object_key,
                upload_id=row.upload_id,
                part_numbers=sorted(digests),
                part_digests_b64=digests,
                checksum=mode,
            )
        except (MultipartUploadGoneError, VideoUploadGoneError):
            return None
    uploaded = tuple(part.part_number for part in result.uploaded_parts)
    if is_peer_video_key(row.object_key):
        tickets = tuple(
            GuestVideoTicketPart(part.part_number, part.url, part.content_length)
            for part in result.presigned_parts
        )
        return _answer(row, mode, uploaded, tickets)
    parts = tuple(
        GuestVideoPart(
            part.part_number,
            part.url,
            part.content_length,
            upload_part_headers(checksum_sha256_b64=digests[part.part_number])
            if mode == "sha256"
            else upload_part_headers(content_md5_b64=digests[part.part_number]),
        )
        for part in result.presigned_parts
    )
    return _answer(row, mode, uploaded, parts)


def guest_video_span(
    ws: ProjectWorkspace,
    *,
    session_id: str,
    participant_id: str,
    take_index: int,
    segment_index: int,
) -> tuple[float, float, int] | None:
    """Start, length and ``resumed_ns`` of a reserved segment; None when there is no row."""
    row = _store(ws).get(VideoSegmentKey(session_id, take_index, participant_id, segment_index))
    return None if row is None else (row.start_session_sec, row.duration_sec, row.resumed_ns)


def guest_video_consented(
    session: RecordSessionService,
    participant_id: str,
    *,
    take_index: int,
    segment_index: int,
    span: tuple[float, float] | None,
    reserved_ns: int | None = None,
) -> bool:
    """Whether the person had agreed to be recorded for all of ``span`` (start, length).

    The same consent windows decide what lands, so a guest who declined mid-take can
    still send what was recorded before. For a guest the host removed, the take must have
    a removal limit and the span must end by it. Without a span, any agreed time counts.
    """
    snap = RecordSnapshot.model_validate(session.snapshot())
    person = find_participant(snap, participant_id)
    take = next((item for item in snap.takes if item.take_index == take_index), None)
    if person is None or take is None:
        return False
    if span is None:
        if person.removed and removed_cut(snap, person, take_index) is None:
            return False
        return participant_id in take.consented_participant_ids or bool(
            take.consent_windows.get(participant_id)
        )
    key = VideoSegmentKey(session.session_id, take_index, participant_id, segment_index)
    start_sec = segment_start_sec(session.project, take, key, span[0])
    return segment_agreed(snap, person, take, start_sec, span[1], reserved_ns=reserved_ns)


def _bucket_mode(
    client: ObjectStoreClient | None,
    object_key: str,
    put_allowed: Callable[[str, str], CorsStatus],
) -> PartChecksumMode | None:
    """How the bucket checks parts, or None when the guest's browser can't send it any."""
    if client is None:
        return None
    with _store_call():
        mode = client.probe_part_checksum_mode()
    status = _put_url_status(client, object_key, mode, put_allowed)
    if status == "unknown":
        raise VideoStoreUnavailableError("the video store could not be checked")
    return mode if status == "ok" else None


def _kept_here(held: VideoSegmentRow, request: GuestVideoPresign) -> bool:
    """Whether this computer already got these bytes whole, whatever the bucket says now."""
    return (
        request.sha256 is not None
        and held.state not in {_S.OPEN, _S.FAILED, _S.EXPIRED}
        and (held.sha256, held.declared_bytes) == (request.sha256, request.declared_bytes)
        and is_peer_video_key(held.object_key)
    )


def _keep_open_key(held: VideoSegmentRow | None, request: GuestVideoPresign, *, peer: bool) -> bool:
    """Whether a sealed presign continues an existing ``-open.mp4`` upload on the same store."""
    if (
        request.sha256 is None
        or held is None
        or held.state is not _S.OPEN
        or not is_open_video_key(held.object_key)
        or is_peer_video_key(held.object_key) != peer
    ):
        return False
    if held.sha256 == "":
        return (
            abs(request.start_session_sec - held.start_session_sec) == 0
            and request.rung_id == held.rung_id
        )
    return held.sha256 == request.sha256 and held.declared_bytes == request.declared_bytes


def _take_span(ws: ProjectWorkspace, session_id: str, take_index: int) -> TakeSpan:
    session = RecordSessionService(ws.project, session_id=session_id)
    takes = RecordSnapshot.model_validate(session.snapshot()).takes
    take = next((item for item in takes if item.take_index == take_index), None)
    if take is None:
        raise RecordUploadError("invalid take_index")
    end_ms = take.stopped_wall_ms
    live = end_ms is None
    if end_ms is None:
        end_ms = room_clock.now_ms(record_hub_key(ws.project))
    return TakeSpan(max(0, end_ms - take.session_start_wall_ms) / 1000, live=live)


def presign_guest_video(
    ws: ProjectWorkspace,
    client: ObjectStoreClient | None,
    *,
    session_id: str,
    participant_id: str,
    request: GuestVideoPresign,
    put_allowed: Callable[[str, str], CorsStatus],
    host_takes_it: bool,
) -> GuestVideoTarget | None:
    """Where to put the parts: the bucket, else the host's page while it is connected."""
    digests = _checked_parts(request)
    store = _store(ws)
    key = VideoSegmentKey(session_id, request.take_index, participant_id, request.segment_index)
    held = store.get(key)
    if held is not None and _kept_here(held, request):
        return _answer(held, "sha256")
    stores = _PartStores(ws.project.workspace_path(), client)
    probe_key = video_segment_object_key(
        session_id, participant_id, request.take_index, request.segment_index, request.sha256
    )
    bucket_mode = _bucket_mode(client, probe_key, put_allowed)
    peer = bucket_mode is None
    if bucket_mode is None:
        if not host_takes_it:
            return None
        mode: PartChecksumMode = "sha256"
    else:
        mode = bucket_mode
    key_sha = (
        None
        if request.sha256 is None or _keep_open_key(held, request, peer=peer)
        else request.sha256
    )
    object_key = video_segment_object_key(
        session_id, participant_id, request.take_index, request.segment_index, key_sha, peer=peer
    )
    if any(len(digest) != _DIGEST_CHARS[mode] for digest in digests.values()):
        # Made for the other store: the guest asks again and hears of the change.
        raise VideoStoreUnavailableError("the upload goes to another store now")
    take_span = _take_span(ws, session_id, request.take_index)
    row = _reserve(store, stores, key, object_key, request, take_span)
    if row.state is not _S.OPEN:
        return _answer(row, mode)
    parts = stores.of(object_key)
    assert parts is not None
    if row.upload_id is None:
        row = _attach(store, parts, row, None)
    for attempt in range(2):
        row = _same_request(row, request, object_key)
        if row.state is not _S.OPEN:
            return _answer(row, mode)
        if row.upload_id is None:
            break
        answer = _list_target(parts, row, mode, digests)
        if answer is not None:
            return answer
        if attempt == 0:
            row = _attach(store, parts, row, row.upload_id)
    raise VideoStoreUnavailableError("the video upload keeps disappearing")


def _settled(store: VideoSegmentStore, row: VideoSegmentRow) -> CompleteOutcome:
    current = store.get(row.key)
    if current is None:
        raise VideoUploadGoneError("the video segment is gone")
    if current.sha256 != row.sha256:
        raise VideoSegmentConflictError("the video segment holds other bytes")
    if current.state is _S.FAILED:
        raise VideoObjectRejectedError("the video segment was rejected")
    if current.state in {_S.OPEN, _S.COMPLETING}:
        raise VideoStoreUnavailableError("the video segment changed during completion")
    return CompleteOutcome(current.state.value, False)


def _drive_complete(
    store: VideoSegmentStore,
    client: PartStore,
    row: VideoSegmentRow,
    recheck: Callable[[], None],
) -> CompleteOutcome:
    upload_id = row.upload_id
    assert upload_id is not None

    def gate() -> None:
        try:
            recheck()
        except Exception as exc:
            raise _RecheckRefused(exc) from exc

    def move(to: VideoSegmentState, reason: VideoSegmentReason | None = None) -> bool:
        return store.transition(
            row.key,
            row.sha256,
            _S.COMPLETING,
            to,
            reason=reason,
            upload_id=upload_id,
        ).applied

    try:
        with _store_call():
            complete_video_multipart(
                client,
                target=_target_of(row),
                object_key=row.object_key,
                upload_id=upload_id,
                before_complete=gate,
            )
    except _RecheckRefused as refused:
        move(_S.OPEN)
        raise refused.cause from None
    except (VideoPartsMissingError, VideoUploadGoneError):
        if not move(_S.OPEN):
            return _settled(store, row)
        raise
    except VideoObjectRejectedError:
        current = store.get(row.key)
        if (
            current is None
            or current.sha256 != row.sha256
            or current.state is not _S.COMPLETING
            or current.upload_id != upload_id
        ):
            return _settled(store, row)
        with _store_call():
            discard_rejected_upload(
                client, target=_target_of(row), object_key=row.object_key, upload_id=upload_id
            )
        if not move(_S.FAILED, VideoSegmentReason.OBJECT_REJECTED):
            return _settled(store, row)
        raise
    if not move(_S.UPLOADED):
        return _settled(store, row)
    return CompleteOutcome(_S.UPLOADED.value, True)


def _purge_if_ended(store: VideoSegmentStore, row: VideoSegmentRow) -> CompleteOutcome | None:
    current = store.get(row.key)
    if current is None or current.sha256 != row.sha256 or current.state not in _PURGE_STATES:
        return None
    store.owe_purge(row.key, row.sha256)
    return CompleteOutcome(current.state.value, True)


def complete_guest_video(
    ws: ProjectWorkspace,
    client: ObjectStoreClient | None,
    *,
    session_id: str,
    participant_id: str,
    take_index: int,
    segment_index: int,
    sha256: str,
    recheck: Callable[[], None],
) -> CompleteOutcome:
    store = _store(ws)
    stores = _PartStores(ws.project.workspace_path(), client)
    key = VideoSegmentKey(session_id, take_index, participant_id, segment_index)
    row = store.get(key)
    for _ in range(2):
        if row is None or row.state is _S.EXPIRED:
            raise VideoUploadGoneError("there is no video upload to complete")
        if not row.sha256 or row.sha256 != sha256:
            raise VideoSegmentConflictError("the video segment holds other bytes")
        if row.state is _S.FAILED:
            raise VideoObjectRejectedError("the video segment was rejected")
        if row.state not in {_S.OPEN, _S.COMPLETING}:
            return CompleteOutcome(row.state.value, False)
        if stores.of(row.object_key) is None:
            raise VideoStoreUnavailableError("there is no video store")
        if row.upload_id is None:
            raise VideoUploadGoneError("there is no video upload to complete")
        if row.state is _S.COMPLETING:
            break
        moved = store.transition(key, sha256, _S.OPEN, _S.COMPLETING, upload_id=row.upload_id)
        row = moved.row
        if moved.applied:
            break
    parts = None if row is None else stores.of(row.object_key)
    if row is None or row.state is not _S.COMPLETING or parts is None:
        raise VideoStoreUnavailableError("the video segment changed during completion")
    try:
        outcome = _drive_complete(store, parts, row, recheck)
    except CodedError:
        ended = _purge_if_ended(store, row)
        if ended is not None:
            return ended
        raise
    return _purge_if_ended(store, row) or outcome


def guest_video_status(
    ws: ProjectWorkspace, *, session_id: str, participant_id: str
) -> list[GuestVideoStatus]:
    rows = _store(ws).rows_for_participant(session_id, participant_id)
    kept = kept_segments(ws, rows)
    held = held_segments(ws, rows)
    return [
        GuestVideoStatus(
            row.take_index,
            row.segment_index,
            row.state.value,
            row.file_ack,
            row.landed,
            row.land_failed,
            # That the host deleted their copy is the host's business.
            None if row.reason == VideoSegmentReason.DELETED_BY_HOST.value else row.reason,
            row.sha256,
            row.declared_bytes,
            row.key in kept,
            row.key in held,
        )
        for row in rows
    ]


__all__ = [
    "CompleteOutcome",
    "GuestVideoPart",
    "GuestVideoPresign",
    "GuestVideoStatus",
    "GuestVideoTarget",
    "GuestVideoTicketPart",
    "complete_guest_video",
    "guest_video_consented",
    "guest_video_span",
    "guest_video_status",
    "presign_guest_video",
]

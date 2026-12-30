from __future__ import annotations

import contextlib
import functools
import logging
import time
from collections.abc import Callable, MutableMapping
from dataclasses import dataclass, field, replace
from pathlib import Path

from podcast_mcp.engines.video_sync import CameraSyncMeasurement
from podcast_mcp.models import EpisodeProject, record_artifacts_dir
from podcast_mcp.project.io import resolve_project_path
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import (
    DownloadBusy,
    DownloadCancelled,
    DownloadHashMismatch,
    DownloadObjectChanged,
    DownloadObjectRejected,
    DownloadPaused,
    DownloadRangeFailed,
    free_disk_bytes,
)
from podcast_mcp.services.record.state import HOST_PARTICIPANT_ID
from podcast_mcp.services.record.upload import RecordUploadService
from podcast_mcp.services.record.upload_direct import is_peer_video_key, video_segment_relpath
from podcast_mcp.services.record.video_call_health import call_governor
from podcast_mcp.services.record.video_host_collect import collect_host_video
from podcast_mcp.services.record.video_host_files import HostVideoFiles
from podcast_mcp.services.record.video_landing_authority import (
    Verdict,
    VerdictKind,
    may_hold,
    may_land,
    take_live,
)
from podcast_mcp.services.record.video_landing_land import land_staged_row
from podcast_mcp.services.record.video_live_floor import disk_reserve_bytes
from podcast_mcp.services.record.video_live_pace import (
    LIVE_RANGE_BYTES,
    LOCAL_RATE,
    Pacer,
    watching,
)
from podcast_mcp.services.record.video_peer_store import PeerVideoStore
from podcast_mcp.services.record.video_segment_probe import (
    NotVideoError,
    ProbeToolMissingError,
    ProbeUnavailableError,
    VideoSegmentFacts,
)
from podcast_mcp.services.record.video_segment_store import (
    StagedFile,
    VideoSegmentReason,
    VideoSegmentRow,
    VideoSegmentState,
    VideoSegmentStore,
    cached_video_segment_store,
    stamp_text,
)
from podcast_mcp.services.record.video_upload_caps import (
    VIDEO_OPEN_EXPIRY_S,
    VideoObjectRejectedError,
    VideoPartsMissingError,
    VideoSegmentConflictError,
    VideoUploadGoneError,
)
from podcast_mcp.services.record.video_upload_multipart import (
    STAGING_DIR_NAME,
    StagedVideoSegment,
    VideoMultipartSegmentTarget,
    VideoReadBackError,
    VideoUploadReadiness,
    abort_video_multipart,
    complete_video_multipart,
    discard_rejected_upload,
    purge_video_segment_files,
    stage_video_segment,
    sweep_video_staging,
    video_staging_path,
    video_upload_ready,
)
from podcast_mcp.services.session_sync import session_dir_for_workspace
from podcast_mcp.util.object_store import (
    MultipartUploadGoneError,
    ObjectHead,
    ObjectRange,
    ObjectStoreClient,
    PartStore,
    StoredObjects,
)
from podcast_mcp.util.process import low_priority
from podcast_mcp.util.write_failure import is_disk_full

log = logging.getLogger(__name__)

_S = VideoSegmentState
_R = VideoSegmentReason

NS = 10**9
BASE_DELAY_NS = 15 * NS
LONG_CAP_NS = 30 * 60 * NS
SHORT_CAP_NS = 2 * 60 * NS
STALE_AHEAD_NS = 30 * 60 * NS
LIVE_CHECK_S = 5.0
LAND_RETRY_LIMIT = 3
OPEN_RECHECK_NS = 60 * NS
PURGE_CAP_NS = 2 * 60 * NS
QUIET_NS = 20 * NS

_SHORT_REASONS = frozenset({_R.WAITING_AUDIO, _R.PROJECT_BUSY})

RowId = tuple[str, int, str, int, str]


def row_id(row: VideoSegmentRow) -> RowId:
    return (*row.key, row.sha256)


@dataclass
class WorkerMemory:
    started_ns: int
    attempts: dict[RowId, int] = field(default_factory=dict)
    rechecks: dict[RowId, int] = field(default_factory=dict)
    purges: dict[RowId, tuple[int, int]] = field(default_factory=dict)
    primed: set[Path] = field(default_factory=set)
    waiting_logged: int = -1
    #: Where the sound of a file, by its digest, was found in a recording, by its source.
    heard: dict[tuple[str, str], CameraSyncMeasurement | None] = field(default_factory=dict)
    #: The probe of an installed file that was not allowed yet, so that it is asked first.
    probed: dict[RowId, str] = field(default_factory=dict)
    #: Whose segment was fetched last.
    last_person: str = ""


class CancellableObjects:
    """The staged objects, read until *cancel* says stop."""

    def __init__(
        self, client: StoredObjects, cancel: Callable[[], bool], on_read: Callable[[int], None]
    ) -> None:
        self._client = client
        self._cancel = cancel
        self._on_read = on_read

    def get_range(
        self,
        object_key: str,
        start: int,
        end: int,
        *,
        if_match: str,
        into: memoryview,
        on_read: Callable[[int], None] | None = None,
    ) -> ObjectRange:
        if self._cancel():
            raise DownloadCancelled("The download was cancelled.")
        return self._client.get_range(
            object_key, start, end, if_match=if_match, into=into, on_read=on_read or self._on_read
        )

    def head_object(self, object_key: str) -> ObjectHead | None:
        return self._client.head_object(object_key)

    def delete_object(self, object_key: str) -> None:
        self._client.delete_object(object_key)


class _CasLost(Exception):
    pass


class _NotAllowed(Exception):
    """The authority does not say yes to the probed length, so the file does not count as
    saved: after that a "no" could no longer remove it."""

    def __init__(self, verdict: Verdict) -> None:
        super().__init__("not allowed")
        self.verdict = verdict


class VideoLandingCycle:
    def __init__(
        self,
        *,
        project_file: Path,
        memory: WorkerMemory,
        client_factory: Callable[[], ObjectStoreClient | None],
        clock: Callable[[], int],
        probe: Callable[..., VideoSegmentFacts],
        cancel: Callable[[], bool],
    ) -> None:
        self._path = project_file
        self._mem = memory
        self._client_factory = client_factory
        self._clock = clock
        self._probe = probe
        self._cancel = cancel
        self._root = resolve_project_path(project_file).parent
        self._store: VideoSegmentStore | None = None
        self._client: ObjectStoreClient | None = None
        self._client_read = False
        self._live_checked_at = 0.0
        self._live = False
        self._acted = False

    @property
    def root(self) -> Path:
        return self._root

    @property
    def path(self) -> Path:
        return self._path

    def probe(self, path: Path) -> VideoSegmentFacts:
        return self._probe(path, cancel=self._cancel)

    @property
    def heard(self) -> MutableMapping[tuple[str, str], CameraSyncMeasurement | None]:
        return self._mem.heard

    def stopping(self) -> bool:
        return self._cancel()

    def workspace(self) -> ProjectWorkspace:
        return ProjectWorkspace.open(self._path)

    def store(self) -> VideoSegmentStore:
        if self._store is None:
            self._store = cached_video_segment_store(
                session_dir_for_workspace(self._root) / "sync.db", workspace_ref=self._root
            )
        return self._store

    def _part_store(self, row: VideoSegmentRow) -> PartStore | None:
        """The store that holds this row's upload; None for a bucket that can't be reached."""
        if is_peer_video_key(row.object_key):
            return PeerVideoStore(self._root)
        return self._bucket()

    def _bucket(self) -> ObjectStoreClient | None:
        if not self._client_read:
            self._client_read = True
            try:
                self._client = self._client_factory()
            except Exception as exc:
                log.warning("object store client unavailable (%s)", type(exc).__name__)
                self._client = None
        return self._client

    def now(self) -> int:
        return self._clock()

    def is_quiet(self, path: Path) -> bool:
        """Whether the host's page, which tries again for a while, can be done with this file."""
        changed = max(int(path.stat().st_mtime * NS), self._mem.started_ns)
        return self.now() - changed >= QUIET_NS

    def run(self) -> bool:
        if self._prime():
            return True
        store = self.store()
        host = HostVideoFiles(self._root)
        if not (store.non_terminal_rows() or store.rows_owing_purge() or host.takes()):
            return False
        if self._heal():
            return True
        if self._purge():
            return True
        if self._read_live(self.workspace().project):
            # A take runs: nothing goes on the timeline, and the host's camera is its own.
            return self._stage() or self._settle() or self._acted
        self._log_waiting()
        worked = self._land() or self._stage() or collect_host_video(self) or self._settle()
        return worked or self._acted

    def _prime(self) -> bool:
        if self._root in self._mem.primed:
            return False
        store = self.store()
        sweep_video_staging(self._root, resumable=self._waiting_downloads())
        PeerVideoStore(self._root).sweep(self._peer_keys_in_use)
        for row in store.non_terminal_rows():
            if row.state is _S.LAND_FAILED and row.land_attempts < LAND_RETRY_LIMIT:
                store.transition(row.key, row.sha256, _S.LAND_FAILED, _S.STAGED)
        self._mem.primed.add(self._root)
        return False

    def _waiting_downloads(self) -> list[Path]:
        """The staging copies of the rows that still have to be fetched."""
        return [
            video_staging_path(
                self._root,
                session_id=row.session_id,
                participant_id=row.participant_id,
                take_index=row.take_index,
                segment_index=row.segment_index,
                sha256=row.sha256,
            )
            for row in self.store().non_terminal_rows()
            if row.state is _S.UPLOADED
        ]

    def _peer_keys_in_use(self) -> set[str]:
        store = self.store()
        coming = {_S.OPEN, _S.COMPLETING, _S.UPLOADED}
        rows = [row for row in store.non_terminal_rows() if row.state in coming]
        keys = {row.object_key for row in [*rows, *store.rows_owing_purge()]}
        return {key for key in keys if is_peer_video_key(key)}

    def _heal(self) -> bool:
        store = self.store()
        rows = store.non_terminal_rows()
        if not rows:
            return False
        project = self.workspace().project
        healed = False
        checked: dict[str, set[int]] = {}
        for row in rows:
            if row.session_id not in checked:
                try:
                    checked[row.session_id] = RecordUploadService(project).tombstoned_takes(
                        row.session_id
                    )
                except Exception as exc:
                    log.warning("tombstones unreadable (%s)", type(exc).__name__)
                    checked[row.session_id] = set()
            if row.take_index in checked[row.session_id]:
                healed = store.mark_take_discarded(row.session_id, row.take_index) > 0 or healed
        return healed

    def _purge(self) -> bool:
        store = self.store()
        owed = store.rows_owing_purge()
        if not owed:
            return False
        project = self.workspace().project
        used = {src.path for src in project.sources}
        progress = False
        for stale in owed:
            if self._cancel():
                break
            ident = row_id(stale)
            due_ns, fails = self._mem.purges.get(ident, (0, 0))
            if due_ns > self.now():
                continue
            row = store.get(stale.key)
            if (
                row is None
                or row.sha256 != stale.sha256
                or row.state is not stale.state
                or not row.purge_owed
            ):
                continue
            if self._purge_row(row, used):
                self._mem.purges.pop(ident, None)
                progress = True
            else:
                delay = min(PURGE_CAP_NS, BASE_DELAY_NS * (2**fails))
                self._mem.purges[ident] = (self.now() + delay, min(fails + 1, 30))
        return progress

    def _purge_row(self, row: VideoSegmentRow, used: set[str]) -> bool:
        if row.sha256:
            rel = video_segment_relpath(
                row.session_id,
                row.participant_id,
                row.take_index,
                row.segment_index,
                row.sha256,
            )
            purge_video_segment_files(
                self._root,
                session_id=row.session_id,
                participant_id=row.participant_id,
                take_index=row.take_index,
                segment_index=row.segment_index,
                sha256=row.sha256,
                keep_final=rel in used or row.relpath is not None,
                keep_mismatch=row.state is not _S.REFUSED,
            )
        client = self._part_store(row)
        if client is None:
            return False
        try:
            if row.upload_id:
                with contextlib.suppress(MultipartUploadGoneError):
                    abort_video_multipart(
                        client,
                        session_id=row.session_id,
                        participant_id=row.participant_id,
                        take_index=row.take_index,
                        segment_index=row.segment_index,
                        sha256=row.sha256,
                        object_key=row.object_key,
                        upload_id=row.upload_id,
                    )
            client.delete_object(row.object_key)
        except Exception as exc:
            log.warning("purge of a video segment is waiting (%s)", type(exc).__name__)
            return False
        done = self.store().mark_purged(row.key, row.sha256, row.state)
        return done.applied

    def _not_yet(self, row: VideoSegmentRow) -> None:
        """Say that the row waits for the take; it is asked again on each poll."""
        if row.reason != _R.TAKE_OPEN.value or row.retry_after_ns != 0:
            self.store().defer(
                row.key,
                row.sha256,
                row.state,
                reason=_R.TAKE_OPEN,
                retry_after_ns=0,
                now_ns=self.now(),
            )

    def _log_waiting(self) -> None:
        count = sum(
            1
            for row in self.store().non_terminal_rows()
            if row.reason in {_R.WAITING_AUDIO.value, _R.PROBE_UNREADABLE.value}
        )
        if count != self._mem.waiting_logged:
            self._mem.waiting_logged = count
            log.info("video segments waiting or unreadable count=%d", count)

    def _due(self, row: VideoSegmentRow) -> bool:
        now = self.now()
        if row.state is _S.OPEN and self._mem.rechecks.get(row_id(row), 0) > now:
            return False
        return (
            row.retry_after_ns <= now
            or row.updated_ns < self._mem.started_ns
            or row.retry_after_ns > now + STALE_AHEAD_NS
        )

    def _rows(self, *states: VideoSegmentState) -> list[VideoSegmentRow]:
        return [
            row
            for row in self.store().non_terminal_rows()
            if row.state in states and self._due(row)
        ]

    def defer(self, row: VideoSegmentRow, reason: VideoSegmentReason) -> None:
        now = self.now()
        ident = row_id(row)
        count = self._mem.attempts.get(ident, 0)
        cap = SHORT_CAP_NS if reason in _SHORT_REASONS else LONG_CAP_NS
        delay = min(cap, BASE_DELAY_NS * (2**count))
        self._mem.attempts[ident] = min(count + 1, 30)
        if row.state is _S.OPEN:
            self._mem.rechecks[ident] = now + delay
            return
        self.store().defer(
            row.key, row.sha256, row.state, reason=reason, retry_after_ns=now + delay, now_ns=now
        )

    def _progressed(self, row: VideoSegmentRow) -> bool:
        self._mem.probed.pop(row_id(row), None)
        self._mem.attempts.pop(row_id(row), None)
        self._mem.rechecks.pop(row_id(row), None)
        return True

    def verdict(self, row: VideoSegmentRow) -> Verdict | None:
        verdict = may_land(self.workspace().project, row)
        return self.apply_verdict(row, verdict)

    def apply_verdict(self, row: VideoSegmentRow, verdict: Verdict) -> Verdict | None:
        store = self.store()
        if verdict.kind is VerdictKind.GO:
            return verdict
        if verdict.kind is VerdictKind.DISCARDED:
            store.mark_take_discarded(row.session_id, row.take_index)
            self._acted = True
        elif verdict.kind is VerdictKind.REFUSED:
            self._acted = True
            target = _S.REFUSED
            if row.state is _S.STAGED:
                log.error("video was not allowed after it was saved; the file is kept")
                target = _S.LAND_FAILED
            store.transition(
                row.key, row.sha256, row.state, target, reason=verdict.reason, now_ns=self.now()
            )
        elif verdict.kind is VerdictKind.LIVE:
            self._not_yet(row)
        return None

    def _read_live(self, project: EpisodeProject) -> bool:
        self._live_checked_at = time.monotonic()
        self._live = take_live(project)
        return self._live

    def _live_now(self) -> bool:
        """``_read_live``, at most every few seconds: a download asks after each read."""
        if time.monotonic() - self._live_checked_at >= LIVE_CHECK_S:
            return self._read_live(self.workspace().project)
        return self._live

    def _local_pace(self) -> Pacer:
        return Pacer(lambda: LOCAL_RATE if self._live_now() else None, cancel=self._cancel)

    def _fetch_pace(self, row: VideoSegmentRow) -> Callable[[int], None]:
        """How fast this row's file may be read: the line's rate, or this computer's."""
        if is_peer_video_key(row.object_key):
            pace = self._local_pace()
        else:
            governor = call_governor(self._root)
            pace = Pacer(
                lambda: governor.rate() if self._live_now() else None,
                cancel=self._cancel,
                took=governor.took,
            )
        return watching(pace, self._check_room)

    def _check_room(self) -> None:
        """Stop a fetch that the take's own writing has left too little room for."""
        if not self._live_now():
            return
        free = free_disk_bytes(record_artifacts_dir(self._root) / STAGING_DIR_NAME)
        need = disk_reserve_bytes(self.workspace().project)
        if free < need:
            raise DownloadPaused(
                "The live recording needs the free space.", need_bytes=need, free_bytes=free
            )

    def _land(self) -> bool:
        for row in self._rows(_S.STAGED):
            try:
                if land_staged_row(self, row):
                    return self._progressed(row)
            except DownloadCancelled:
                return False
            except Exception as exc:
                log.warning("video landing deferred (%s)", type(exc).__name__)
                self.defer(row, _R.PROJECT_BUSY)
        return False

    def _stage(self) -> bool:
        # What is on this computer already first, then the oldest, taking people in turn.
        rows = sorted(
            self._rows(_S.UPLOADED),
            key=lambda row: (
                not is_peer_video_key(row.object_key),
                row.participant_id == self._mem.last_person,
                row.created_ns,
            ),
        )
        for row in rows:
            try:
                if self._stage_row(row):
                    return self._progressed(row)
            except Exception as exc:
                log.warning("video staging deferred (%s)", type(exc).__name__)
                self.defer(row, _R.STORE_UNREACHABLE)
        return False

    def _target(self, row: VideoSegmentRow) -> VideoMultipartSegmentTarget:
        return VideoMultipartSegmentTarget(
            row.session_id,
            row.participant_id,
            row.take_index,
            row.segment_index,
            row.sha256,
            row.declared_bytes,
        )

    def _keep_verdict(self, row: VideoSegmentRow) -> Verdict:
        """Whether this file may be saved now; during a take only yes or not yet."""
        project = self.workspace().project
        if self._read_live(project):
            return may_hold(project, row, now_wall_ms=self.now() // 1_000_000)
        return may_land(project, row)

    def _allowed(self, row: VideoSegmentRow, verdict: Verdict) -> bool:
        if verdict.kind is VerdictKind.WAIT and self._live:
            self._not_yet(row)
            return False
        return self.apply_verdict(row, verdict) is not None

    def _stage_row(self, row: VideoSegmentRow) -> bool:
        asked = replace(row, probe_json=self._mem.probed.get(row_id(row), row.probe_json))
        if not self._allowed(row, self._keep_verdict(asked)):
            return False
        client = self._part_store(row)
        if client is None:
            self.defer(row, _R.STORE_UNREACHABLE)
            return False
        store = self.store()

        def on_staged(staged: StagedVideoSegment) -> None:
            relpath = staged.relpath
            facts = self._probe(self._root / relpath, cancel=self._cancel)
            self._mem.probed[row_id(row)] = facts.to_json()
            verdict = self._keep_verdict(replace(row, probe_json=facts.to_json()))
            if verdict.kind is not VerdictKind.GO:
                raise _NotAllowed(verdict)
            moved = store.transition(
                row.key,
                row.sha256,
                _S.UPLOADED,
                _S.STAGED,
                relpath=relpath,
                staged=StagedFile(facts.to_json(), stamp_text(staged.stamp)),
                now_ns=self.now(),
            )
            if not moved.applied:
                raise _CasLost

        stage = functools.partial(
            stage_video_segment,
            self._root,
            CancellableObjects(client, self._cancel, self._fetch_pace(row)),
            target=self._target(row),
            object_key=row.object_key,
            on_staged=on_staged,
            cancel=self._cancel,
            reserve_bytes=disk_reserve_bytes(self.workspace().project),
            # While a take runs: one connection, and ranges small enough to be taken up again.
            range_bytes=LIVE_RANGE_BYTES if self._live else None,
            window=1 if self._live else None,
            on_hash=self._local_pace(),
        )
        self._mem.last_person = row.participant_id
        try:
            with low_priority():
                stage()
        except _CasLost:
            self._acted = True
            return False
        except _NotAllowed as refused:
            self._allowed(row, refused.verdict)
            return False
        except NotVideoError:
            return self._reject_not_video(row, client)
        except ProbeToolMissingError:
            self.defer(row, _R.PROBE_TOOL_MISSING)
            return False
        except (ProbeUnavailableError, VideoReadBackError):
            self.defer(row, _R.PROBE_UNREADABLE)
            return False
        except DownloadCancelled:
            return False
        except DownloadHashMismatch:
            return self._fail(row, _R.SHA256_MISMATCH)
        except DownloadObjectRejected:
            return self._fail(row, _R.OBJECT_REJECTED)
        except DownloadPaused:
            self.defer(row, _R.DISK_FULL)
            return False
        except (DownloadBusy, DownloadObjectChanged, DownloadRangeFailed):
            self.defer(row, _R.STORE_UNREACHABLE)
            return False
        except VideoSegmentConflictError:
            self.defer(row, _R.SEGMENT_CONFLICT)
            return False
        except OSError as exc:
            self.defer(row, _R.DISK_FULL if is_disk_full(exc) else _R.STORE_UNREACHABLE)
            return False
        return True

    def _fail(self, row: VideoSegmentRow, reason: VideoSegmentReason) -> bool:
        done = self.store().transition(
            row.key,
            row.sha256,
            row.state,
            _S.FAILED,
            reason=reason,
            now_ns=self.now(),
            upload_id=row.upload_id,
        )
        return done.applied

    def _reject_not_video(self, row: VideoSegmentRow, client: PartStore) -> bool:
        try:
            client.delete_object(row.object_key)
        except Exception as exc:
            log.warning("rejected video object not deleted (%s)", type(exc).__name__)
            self.defer(row, _R.STORE_UNREACHABLE)
            return False
        # A guest's device has its own copy. The host's is this one, so it stays (#6042).
        if row.participant_id != HOST_PARTICIPANT_ID:
            purge_video_segment_files(
                self._root,
                session_id=row.session_id,
                participant_id=row.participant_id,
                take_index=row.take_index,
                segment_index=row.segment_index,
                sha256=row.sha256,
                keep_mismatch=True,
            )
        return self._fail(row, _R.NOT_VIDEO)

    def _settle(self) -> bool:
        for row in self._rows(_S.COMPLETING, _S.OPEN):
            try:
                if self._settle_row(row):
                    return self._progressed(row)
            except Exception as exc:
                log.warning("video settle deferred (%s)", type(exc).__name__)
                self.defer(row, _R.STORE_UNREACHABLE)
        return False

    def _settle_unknown(self, row: VideoSegmentRow) -> bool:
        if row.state is not _S.OPEN:
            return False
        client = self._part_store(row)
        if (
            client is not None
            and self.now() - row.resumed_ns > VIDEO_OPEN_EXPIRY_S * NS
            and self._readiness(row, client) is not VideoUploadReadiness.READY
        ):
            return bool(self.store().expire_open(now_ns=self.now(), key=row.key))
        self._mem.rechecks[row_id(row)] = self.now() + OPEN_RECHECK_NS
        return False

    def _complete_whole(self, row: VideoSegmentRow) -> bool:
        """While a take runs: complete an upload whose parts are all there. Nothing is
        refused or expired."""
        client = self._part_store(row)
        if client is None:
            self.defer(row, _R.STORE_UNREACHABLE)
            return False
        if row.state is _S.COMPLETING:
            return self._complete(row, client)
        if self._readiness(row, client) is VideoUploadReadiness.READY:
            moved = self.store().transition(
                row.key, row.sha256, _S.OPEN, _S.COMPLETING, now_ns=self.now()
            )
            return moved.row is not None and moved.applied and self._complete(moved.row, client)
        self._mem.rechecks[row_id(row)] = self.now() + OPEN_RECHECK_NS
        return False

    def _settle_row(self, row: VideoSegmentRow) -> bool:
        if self._live:
            return self._complete_whole(row)
        decided = may_land(self.workspace().project, row)
        if decided.kind is VerdictKind.WAIT:
            return self._settle_unknown(row)
        verdict = self.apply_verdict(row, decided)
        if verdict is None:
            return False
        client = self._part_store(row)
        if client is None:
            self.defer(row, _R.STORE_UNREACHABLE)
            return False
        if row.state is _S.COMPLETING:
            return self._complete(row, client)
        readiness = self._readiness(row, client)
        if readiness is VideoUploadReadiness.READY:
            moved = self.store().transition(
                row.key, row.sha256, _S.OPEN, _S.COMPLETING, now_ns=self.now()
            )
            if not moved.applied or moved.row is None:
                return False
            return self._complete(moved.row, client)
        if verdict.send_closed(self.now()):
            done = self.store().transition(
                row.key,
                row.sha256,
                _S.OPEN,
                _S.REFUSED,
                reason=_R.PERSON_REMOVED,
                now_ns=self.now(),
            )
            return done.applied
        age = self.now() - row.resumed_ns
        if age > VIDEO_OPEN_EXPIRY_S * NS:
            expired = self.store().expire_open(now_ns=self.now(), key=row.key)
            return bool(expired)
        self._mem.rechecks[row_id(row)] = self.now() + OPEN_RECHECK_NS
        return False

    def _readiness(self, row: VideoSegmentRow, client: PartStore) -> VideoUploadReadiness:
        if not row.upload_id or not row.sha256:
            return VideoUploadReadiness.MISSING
        return video_upload_ready(
            client,
            target=self._target(row),
            object_key=row.object_key,
            upload_id=row.upload_id,
        )

    def _reopen(self, row: VideoSegmentRow) -> bool:
        back = self.store().transition(
            row.key,
            row.sha256,
            _S.COMPLETING,
            _S.OPEN,
            now_ns=self.now(),
            upload_id=row.upload_id,
        )
        if back.applied and back.row is not None:
            self.defer(back.row, _R.STORE_UNREACHABLE)
        return False

    def _complete(self, row: VideoSegmentRow, client: PartStore) -> bool:
        store = self.store()
        if not row.upload_id:
            return self._reopen(row)
        try:
            complete_video_multipart(
                client,
                target=self._target(row),
                object_key=row.object_key,
                upload_id=row.upload_id,
            )
        except (VideoPartsMissingError, VideoUploadGoneError):
            return self._reopen(row)
        except VideoObjectRejectedError:
            try:
                discard_rejected_upload(
                    client,
                    target=self._target(row),
                    object_key=row.object_key,
                    upload_id=row.upload_id,
                )
            except Exception as exc:
                log.warning("rejected video object not deleted (%s)", type(exc).__name__)
                self.defer(row, _R.STORE_UNREACHABLE)
                return False
            return self._fail(row, _R.OBJECT_REJECTED)
        done = store.transition(
            row.key,
            row.sha256,
            _S.COMPLETING,
            _S.UPLOADED,
            now_ns=self.now(),
            upload_id=row.upload_id,
        )
        return done.applied

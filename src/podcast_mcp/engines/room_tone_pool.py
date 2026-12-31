"""One room-tone pick per recording, recorded with the project.

Picking is done once per recording: :func:`record_room_tone_pool` runs the pick
(``engines/room_tone_pick.py``) at evenly spaced points along the track, keeps the samples
that passed, and records them under the project's ``artifacts``, keyed on the recording's
identity.
"""

from __future__ import annotations

import copy
import json
import logging
import math
import os
import threading
import time
from collections import deque
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, TypeVar

from pydantic import BaseModel

from podcast_mcp.engines.clips_ops import shell_copy_clip
from podcast_mcp.engines.media_probe import has_several_audio_streams
from podcast_mcp.engines.room_tone_floor import (
    LiveFloor,
    Sample,
    Unmeasured,
    _voice_detector_missing,
    _warm_floors,
    track_floor,
)
from podcast_mcp.engines.room_tone_pick import (
    OwnQuietSample,
    _ingest_shift,
    _no_foreign_voice,
    _peer_tracks,
    _pick_sample,
)
from podcast_mcp.models import EpisodeProject, TrackRole
from podcast_mcp.util.atomic_json import write_text_atomic
from podcast_mcp.util.batch_scope import scoped, unscoped
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.parallel import run_parallel
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.project_state import FileRevision, file_revision, project_state_lock
from podcast_mcp.util.tracks import track_audio_path
from podcast_mcp.util.workspace_admission import WorkspaceRef, lease_worker, operation

log = logging.getLogger("podcast_mcp.engines.room_tone")
_M = TypeVar("_M", bound=BaseModel)


def _replaced(model: _M, **fields: Any) -> _M:
    """Shallow-copy ``model`` with ``fields`` swapped in, preserving ``model_fields_set``."""
    copied = model.model_copy()
    copied.__dict__.update(fields)
    return copied


def _pool_project_copy(project: EpisodeProject) -> EpisodeProject:
    """Private snapshot of ``project`` for background room-tone pool recording.

    Copies only the sections the pool recorder reads (``meta``, ``sources``, ``timeline``),
    sharing untouched sections while preserving ``model_fields_set``.
    """
    alignment = project.meta.ingest_alignment
    meta = _replaced(
        project.meta,
        ingest_alignment=None if alignment is None else dict(alignment),
    )
    timeline = _replaced(
        project.timeline,
        tracks=copy.deepcopy(project.timeline.tracks),
        clips=[shell_copy_clip(clip) for clip in project.timeline.clips],
    )
    return _replaced(
        project,
        meta=meta,
        sources=list(project.sources),
        timeline=timeline,
    )


# Pool: one pick per recording, at evenly spaced points along the track: one a minute of
# quiet-run span, within these bounds, so a long recording's fill is never far from its cut.
POOL_ANCHORS_MIN = 12
POOL_ANCHORS_MAX = 64
POOL_ANCHOR_SPACING_SEC = 60.0
# Each pooled sample is up to this long; a request takes the piece it needs.
POOL_SAMPLE_SEC = 2.0
# A pooled sample shorter than this is a scrap that a pad tiles into a stutter.
POOL_MIN_SAMPLE_SEC = 1.0
_POOL_REV = 7
_POOLS_KEPT = 64
_POOL_RECORDS_KEPT = 64
# The track's file, then every other track's with the seconds its clock runs ahead of this
# track's: a peer that appears, changes or realigns can bleed.
PoolKey = tuple[str, FileRevision, tuple[tuple[str, FileRevision, float], ...]]
_POOLS: dict[PoolKey, tuple[Sample, ...]] = {}
_POOLS_LOCK = threading.Lock()


def _file_key(project: EpisodeProject, track_id: str) -> tuple[str, FileRevision] | None:
    try:
        resolved = track_audio_path(project, track_id).resolve(strict=True)
        return str(resolved), file_revision(resolved)
    except (OSError, ValueError):
        return None


def _pool_key(project: EpisodeProject, track_id: str) -> PoolKey | None:
    own = _file_key(project, track_id)
    if own is None:
        return None
    shift = _ingest_shift(project, track_id)
    peers = (
        (key, shift - _ingest_shift(project, other.id))
        for other in _peer_tracks(project, track_id)
        if (key := _file_key(project, other.id)) is not None
    )
    return (*own, tuple(sorted((*key, offset) for key, offset in peers)))


def _norm_workspace(workspace: Path) -> Path:
    return Path(os.path.normcase(workspace.resolve()))


def forget_workspace_pools(workspace: Path) -> None:
    """Drop the pools remembered for audio under ``workspace`` (its folder moved)."""
    root = _norm_workspace(workspace)
    with _POOLS_LOCK:
        for key in [key for key in _POOLS if _norm_workspace(Path(key[0])).is_relative_to(root)]:
            del _POOLS[key]


def pause_workspace_room_tone(workspace: Path, *, owner: int = 0) -> None:
    """Suspend new room-tone pool scheduling and disk writes for ``workspace``."""
    root = _norm_workspace(workspace)
    with _POOLS_LOCK:
        _forget_pause_owners()
        _PAUSED_WORKSPACES.setdefault(root, set()).add(owner)


def resume_workspace_room_tone(workspace: Path, *, owner: int = 0) -> None:
    """Re-enable room-tone pool scheduling for ``workspace`` once no owners pause it."""
    root = _norm_workspace(workspace)
    with _POOLS_LOCK:
        _drop_pause(root, owner)
        _POOLS_DONE.notify_all()


def _drop_pause(root: Path, owner: int) -> None:
    owners = _PAUSED_WORKSPACES.get(root, set())
    owners.discard(owner)
    if not owners:
        _PAUSED_WORKSPACES.pop(root, None)


def _forget_pause_owners() -> None:
    """Drop the pauses of the owners noted in ``_GONE_OWNERS``; the caller holds the lock."""
    while _GONE_OWNERS:
        gone = _GONE_OWNERS.popleft()
        for root in list(_PAUSED_WORKSPACES):
            _drop_pause(root, gone)


def clear_room_tone_pause_owner(owner: int) -> None:
    # A coordinator can be collected while this thread holds the lock, so ``owner`` is noted first.
    _GONE_OWNERS.append(owner)
    if _POOLS_LOCK.acquire(blocking=False):
        try:
            _forget_pause_owners()
        finally:
            _POOLS_LOCK.release()


def is_workspace_room_tone_paused(workspace: Path) -> bool:
    """True while background room-tone scheduling is paused for ``workspace``."""
    root = _norm_workspace(workspace)
    with _POOLS_LOCK:
        _forget_pause_owners()
        return bool(_PAUSED_WORKSPACES.get(root))


def drain_workspace_room_tone(
    workspace: Path,
    *,
    deadline: float,
    cancel_check: Callable[[], bool] | None = None,
) -> bool:
    """Wait for all active background room-tone workers for ``workspace`` to exit before ``deadline``."""
    root = _norm_workspace(workspace)
    while True:
        if cancel_check is not None and cancel_check():
            raise CancelledProgress("cancelled while draining room-tone workers")
        with _POOLS_LOCK:
            threads = list(_WORKSPACE_WORKERS.get(root, ()))
        if not threads:
            return True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        step = remaining if cancel_check is None else min(remaining, _DRAIN_CANCEL_STEP_SEC)
        threads[0].join(timeout=step)


def _remember_pool(key: PoolKey, pool: tuple[Sample, ...]) -> None:
    with _POOLS_LOCK:
        _POOLS.pop(key, None)
        _POOLS[key] = pool
        while len(_POOLS) > _POOLS_KEPT:
            del _POOLS[next(iter(_POOLS))]


def _pool_record_path(project: EpisodeProject, key: PoolKey) -> Path:
    from podcast_mcp.util.hashing import short_digest

    parts = [_POOL_REV, *map(str, key)]
    if has_several_audio_streams(Path(key[0])):
        parts.append("a0")
    return project.artifacts_dir() / "room_tone_pools" / f"{short_digest(json.dumps(parts))}.json"


def _stored_pool(project: EpisodeProject, key: PoolKey) -> tuple[Sample, ...] | None:
    """The pool recorded under ``key``: this process's memory, else the record on disk."""
    with _POOLS_LOCK:
        known = _POOLS.get(key)
    if known is not None:
        return known
    try:
        values = json.loads(_pool_record_path(project, key).read_text(encoding="utf-8"))
        pool = tuple(
            Sample(float(a), float(b), float(c), None if d is None else float(d))
            for a, b, c, d in values["samples"]
        )
    except (OSError, ValueError, KeyError, TypeError):
        return None
    if not all(math.isfinite(x.rms_db) and x.end > x.start >= 0 for x in pool):
        return None
    _remember_pool(key, pool)
    return pool


def read_room_tone_pool(project: EpisodeProject, track_id: str) -> tuple[Sample, ...] | None:
    """The track's pooled samples; ``()`` when none passed, None when it was never picked.

    Read from the process's memory, else from the record an earlier process made. Never
    writes, never decodes: a planning or preview request costs a file read. Inside a batch
    scope the answer, None included, is the batch's first: a pool recorded while the batch
    runs is first read by the next batch, so one batch picks all its cuts the same way.
    """
    track = project.track_by_id(track_id)
    if track is None or track.media is None:
        return None
    key = _pool_key(project, track_id)
    if key is None:
        return None
    return scoped(("room_tone_pool", key), lambda: _stored_pool(project, key))


def record_room_tone_pool(project: EpisodeProject, track_id: str) -> tuple[Sample, ...] | None:
    """Pick the track's room tone once and record it with the project.

    A no-op returning the recorded pool when there is one; while a background recording of
    the same pool runs it waits for that and returns its pool. Runs the pick at
    ``POOL_ANCHORS`` points along the track (a pass over its quiet runs each, measuring
    audio), so it belongs in ingest or a background warm, never in a request. None when the
    recording cannot be read; ``()`` (also recorded) when it is gated or no sample passes,
    so it is not picked again.
    """
    key = _pool_key(project, track_id)
    if key is not None:
        with _POOLS_LOCK:
            _POOLS_DONE.wait_for(lambda: key not in _PENDING_POOLS, timeout=POOL_WAIT_SEC)
    return _record_room_tone_pool(project, track_id)


def _prune_pool_records(directory: Path) -> None:
    """Keep the newest records; one another thread removed meanwhile is skipped."""
    stamped: list[tuple[float, Path]] = []
    for path in directory.glob("*.json"):
        try:
            stamped.append((path.stat().st_mtime, path))
        except OSError:
            continue
    stamped.sort(key=lambda item: item[0])
    for _, old in stamped[:-_POOL_RECORDS_KEPT]:
        old.unlink(missing_ok=True)


def _record_room_tone_pool(project: EpisodeProject, track_id: str) -> tuple[Sample, ...] | None:
    track = project.track_by_id(track_id)
    key = _pool_key(project, track_id)
    if track is None or track.media is None or key is None:
        return None
    known = _stored_pool(project, key)
    if known is not None:
        return known
    if _voice_detector_missing():
        # A pool picked now would skip the ``voiced`` check for good: leave it for a run
        # that has the detector, and do not decode the recording to find that out.
        return None
    read = track_floor(track_audio_path(project, track_id))
    if isinstance(read, Unmeasured):
        return None
    pool: list[Sample] = []
    if isinstance(read, LiveFloor) and not read.gated and read.floor.runs:
        low, high = read.floor.runs[0][0], read.floor.runs[-1][1]
        anchors = min(
            POOL_ANCHORS_MAX,
            max(POOL_ANCHORS_MIN, round((high - low) / POOL_ANCHOR_SPACING_SEC)),
        )
        clear = _no_foreign_voice(project, track_id)
        for index in range(anchors):
            anchor = low + (high - low) * (index + 0.5) / anchors
            picked = _pick_sample(
                read.floor,
                near_sec=anchor,
                duration_sec=POOL_SAMPLE_SEC,
                min_sec=POOL_MIN_SAMPLE_SEC,
                clear=clear,
            )
            if isinstance(picked, OwnQuietSample) and all(
                picked.sample.start != kept.start for kept in pool
            ):
                pool.append(picked.sample)
    if any(x.speech_prob is None for x in pool):
        return None  # the detector went away mid-pick
    result = tuple(pool)
    if is_workspace_room_tone_paused(Path(project.workspace_dir)):
        return None
    record = _pool_record_path(project, key)
    try:
        if not Path(project.workspace_dir).is_dir():
            raise OSError("the project's workspace is gone")
        record.parent.mkdir(parents=True, exist_ok=True)
        write_text_atomic(
            record,
            json.dumps({"samples": [[x.start, x.end, x.rms_db, x.speech_prob] for x in result]}),
        )
        _prune_pool_records(record.parent)
    except OSError:
        log.debug("room tone pool not recorded to %s", record, exc_info=True)
    _remember_pool(key, result)
    return result


_PENDING_POOLS: set[PoolKey] = set()
_POOLS_DONE = threading.Condition(_POOLS_LOCK)
_PAUSED_WORKSPACES: dict[Path, set[int]] = {}
_GONE_OWNERS: deque[int] = deque()
_WORKSPACE_WORKERS: dict[Path, set[threading.Thread]] = {}
_DRAIN_CANCEL_STEP_SEC = 0.05


class _RoomTonePausedError(Exception):
    """Internal signal that scheduling raced a workspace pause."""


# Pools that could not be recorded (no voice detector, unreadable recording), with when:
# a request does not start a thread for one of them again until this many seconds passed.
_UNRECORDED: dict[PoolKey, float] = {}
UNRECORDED_RETRY_SEC = 300.0
_UNRECORDED_KEPT = 256
POOL_SNAPSHOT_LOCK_SEC = 2.0
POOL_WAIT_SEC = 900.0


def ensure_room_tone_pools(project: EpisodeProject, track_ids: Sequence[str]) -> None:
    """Record the pool of each track that has none, now, and return when all are recorded.

    Ingest and background warming record pools. A cut's preview and approval wait for a
    missing one (``await_room_tone_pools``, #4874); other cut requests only read existing
    pools or select live room tone without recording it. Unreadable tracks are skipped. A pool
    being recorded in the background is waited for, not recorded twice. The tracks' pools
    are recorded side by side, each a pure function of its own recording and its peers'.
    """
    wanted = list(dict.fromkeys(track_ids))

    def record(track_id: str) -> None:
        try:
            record_room_tone_pool(project, track_id)
        except Exception:
            log.debug("room tone pool not recorded for %s", track_id, exc_info=True)

    if len(wanted) > 1:
        try:
            if _unrecorded_and_idle(project, wanted):
                _warm_floors(project)
        except Exception:
            log.debug("room tone floors not measured together", exc_info=True)
    run_parallel(wanted, record)


def _unrecorded_and_idle(project: EpisodeProject, track_ids: Sequence[str]) -> bool:
    """Whether some track has no pool and none is being recorded: only then is a warm needed.

    The background thread that is recording a pool measures the floors itself; measuring
    them here too would decode every file twice.
    """
    keys = [_pool_key(project, track_id) for track_id in track_ids]
    with _POOLS_LOCK:
        if any(key in _PENDING_POOLS for key in keys if key is not None):
            return False
    return any(key is not None and _stored_pool(project, key) is None for key in keys)


def _release_pool(key: PoolKey) -> None:
    with _POOLS_DONE:
        _PENDING_POOLS.discard(key)
        _POOLS_DONE.notify_all()


def _note_unrecorded(key: PoolKey) -> None:
    with _POOLS_LOCK:
        _UNRECORDED.pop(key, None)
        _UNRECORDED[key] = time.monotonic()
        while len(_UNRECORDED) > _UNRECORDED_KEPT:
            del _UNRECORDED[next(iter(_UNRECORDED))]


def _claim_pool(
    project: EpisodeProject, track_id: str, key: PoolKey, claimed: list[tuple[str, PoolKey]]
) -> None:
    """Mark ``key`` as being recorded, unless it is known, pending or failed a moment ago."""
    if _stored_pool(project, key) is not None:
        return
    with _POOLS_LOCK:
        failed = _UNRECORDED.get(key)
        if key in _PENDING_POOLS or (
            failed is not None and time.monotonic() - failed < UNRECORDED_RETRY_SEC
        ):
            return
        before = len(claimed)
        try:
            _PENDING_POOLS.add(key)
            claimed.append((track_id, key))
        except BaseException:
            del claimed[before:]
            _PENDING_POOLS.discard(key)
            _POOLS_DONE.notify_all()
            raise


def schedule_room_tone_pools(
    project: EpisodeProject, track_ids: Sequence[str] | None = None, *, owned: bool = False
) -> int:
    """Record the missing pools of these tracks (None: every dialogue track) in the background.

    One low-priority thread records the tracks that have media and no pool, side by side,
    from its own copy of the project taken under ``project_state_lock``: the live
    project is never read by that thread. ``owned`` says no other thread can reach
    ``project`` (a freshly opened one), so the lock is not taken. Once per recording: a pool
    that is known, being recorded or recently unrecordable is skipped. Returns at once with
    how many tracks were queued; 0 when the project's state lock stays busy past
    ``POOL_SNAPSHOT_LOCK_SEC`` or the thread cannot start, and the next call tries again.
    Preparation failures release this call's claims. Ordinary exceptions return 0;
    interruptions propagate. Nothing is queued for a project whose workspace directory
    is not absolute.
    """
    if not Path(project.meta.workspace_dir).is_absolute():
        return 0
    if is_workspace_room_tone_paused(project.workspace_path()):
        return 0
    try:
        with operation(project.workspace_ref or project.workspace_path()) as workspace:
            return _queue_room_tone_pools(project, track_ids, owned=owned, workspace=workspace)
    except Exception:
        log.debug("room tone pools not scheduled", exc_info=True)
        return 0


def _queue_room_tone_pools(
    project: EpisodeProject,
    track_ids: Sequence[str] | None,
    *,
    owned: bool,
    workspace: WorkspaceRef,
) -> int:
    claimed: list[tuple[str, PoolKey]] = []
    own: EpisodeProject | None = None
    lock = None if owned else project_state_lock(project)
    if lock is not None and not lock.acquire(timeout=POOL_SNAPSHOT_LOCK_SEC):
        return 0
    try:
        try:
            wanted = (
                [t.id for t in project.tracks if t.role == TrackRole.DIALOGUE]
                if track_ids is None
                else list(dict.fromkeys(track_ids))
            )
            for track_id in wanted:
                track = project.track_by_id(track_id)
                key = _pool_key(project, track_id) if track and track.media else None
                if key is not None:
                    _claim_pool(project, track_id, key, claimed)
            own = _pool_project_copy(project) if claimed else None
        finally:
            if lock is not None:
                lock.release()
        if own is None:
            return 0

        released: set[PoolKey] = set()

        def record(item: tuple[str, PoolKey]) -> None:
            track_id, key = item
            try:
                if _record_room_tone_pool(own, track_id) is None:
                    _note_unrecorded(key)
            except Exception:
                log.debug("room tone pool not recorded for %s", track_id, exc_info=True)
                _note_unrecorded(key)
            finally:
                _release_pool(key)
                released.add(key)

        ws_key = _norm_workspace(workspace.path)

        def run() -> None:
            from podcast_mcp.util.process import low_priority

            try:
                with unscoped(), low_priority():
                    if len(claimed) > 1:
                        try:
                            _warm_floors(own)
                        except Exception:
                            log.debug("room tone floors not measured together", exc_info=True)
                    run_parallel(claimed, record)
            finally:
                for _, key in claimed:
                    if key not in released:
                        _release_pool(key)
                current_thread = threading.current_thread()
                with _POOLS_LOCK:
                    workers = _WORKSPACE_WORKERS.get(ws_key)
                    if workers is not None:
                        workers.discard(current_thread)
                        if not workers:
                            _WORKSPACE_WORKERS.pop(ws_key, None)
                    _POOLS_DONE.notify_all()

        name = "+".join(track_id for track_id, _ in claimed)
        with lease_worker(workspace, run) as worker:
            thread = threading.Thread(target=worker, name=f"room-tone-pool-{name}", daemon=True)
            with _POOLS_LOCK:
                _forget_pause_owners()
                if ws_key in _PAUSED_WORKSPACES:
                    raise _RoomTonePausedError
                workers = _WORKSPACE_WORKERS.setdefault(ws_key, set())
                workers.add(thread)
                try:
                    thread.start()
                except BaseException:
                    workers.discard(thread)
                    if not workers:
                        _WORKSPACE_WORKERS.pop(ws_key, None)
                    _POOLS_DONE.notify_all()
                    raise
    except _RoomTonePausedError:
        for _, key in claimed:
            _release_pool(key)
        return 0
    except BaseException as exc:
        for _, key in claimed:
            _release_pool(key)
        if not isinstance(exc, Exception):
            raise
        log.debug("room tone pools not scheduled", exc_info=True)
        return 0
    return len(claimed)


def schedule_room_tone_pool(project: EpisodeProject, track_id: str) -> bool:
    """Record the track's pool in a background thread at low priority, once per recording.

    For ingest (a track just added or its media replaced): the pick happens while the user
    is still reviewing, not at their first Approve or Play around. True when queued.
    """
    return schedule_room_tone_pools(project, [track_id]) == 1


PREVIEW_POOL_WAIT_SEC = 8.0
"""How long a preview request waits for missing room-tone pools before it answers
``room_tone_measuring`` (the caller shows "Measuring room tone…" and asks again)."""
APPROVE_POOL_WAIT_SEC = 60.0
"""How long Approve waits for missing room-tone pools before it refuses with ``room_tone_measuring``."""
APPROVE_POOL_RETRYING_WAIT_SEC = 1.0
"""The same wait for a client that sends the approval again itself, so it can say so at once."""
MEASURING_RETRY_AFTER_SEC = 2


class RoomToneMeasuringError(CodedError, RuntimeError):
    """A track's room tone is still being measured, so a cut would pick it live (#4874)."""

    code = "room_tone_measuring"


def await_room_tone_pools(
    project: EpisodeProject,
    track_ids: Sequence[str] | None = None,
    *,
    wait_sec: float,
    schedule: bool = True,
) -> list[str]:
    """Have the missing pools of these tracks (None: every dialogue track) recorded, and wait.

    A cut's preview and its approval pick room tone from the pool; with no pool they pick
    live, a different sample, so the first preview and an early approval would not match a
    later one (#4874). This queues the missing pools in the background (joining a recording
    already running) and waits up to ``wait_sec`` for them, holding no project lock. Returns
    the tracks whose pool is still being recorded when the wait ends. A pool that cannot be
    recorded now (no voice detector, an unreadable recording) is not waited for: that track
    picks live, as before, and so is one the scheduler could not queue (the project lock
    busy past its 2 s). With ``schedule=False`` nothing is queued: only a pool already being
    recorded is waited for, which is what a caller holding the project lock asks. Costs a
    file stat per track and peer when every pool exists.
    """
    wanted = (
        [t.id for t in project.tracks if t.role == TrackRole.DIALOGUE and t.media is not None]
        if track_ids is None
        else list(dict.fromkeys(track_ids))
    )
    keys: dict[str, PoolKey] = {}
    try:
        for track_id in wanted:
            key = _pool_key(project, track_id)
            if key is not None and _stored_pool(project, key) is None:
                keys[track_id] = key
    except RuntimeError:
        # The project changed under this unlocked read (a realign); wait for nothing.
        log.debug("room tone pools not awaited: the project changed", exc_info=True)
        return []
    if not keys:
        return []
    if schedule:
        schedule_room_tone_pools(project, list(keys))

    def measuring() -> list[str]:
        return [track_id for track_id, key in keys.items() if key in _PENDING_POOLS]

    with _POOLS_DONE:
        _POOLS_DONE.wait_for(lambda: not measuring(), timeout=max(0.0, wait_sec))
        return measuring()


def require_room_tone_pools(
    project: EpisodeProject,
    track_ids: Sequence[str] | None = None,
    *,
    wait_sec: float,
    schedule: bool = True,
    message: str = "Measuring room tone…",
) -> None:
    """``await_room_tone_pools``, raising ``RoomToneMeasuringError`` while one is still measured."""
    if await_room_tone_pools(project, track_ids, wait_sec=wait_sec, schedule=schedule):
        raise RoomToneMeasuringError(message)


def room_tone_pool_digest(project: EpisodeProject, track_id: str | None = None) -> str:
    """Identity of every track's pool (or of ``track_id``'s), so a render that depends on it
    changes when it does.

    A preview made before the pool existed picked live; once the pool is recorded the same
    edit approves with a pooled sample, so the cached preview must not be reused.
    """
    parts = []
    for track in project.tracks:
        if track_id is not None and track.id != track_id:
            continue
        pool = read_room_tone_pool(project, track.id)
        if pool is not None:
            parts.append([track.id, [[x.start, x.end] for x in pool]])
    return json.dumps(parts) if parts else ""

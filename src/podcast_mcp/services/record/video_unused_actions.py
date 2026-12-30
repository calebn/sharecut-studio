"""The host adds held camera video to the timeline, or deletes it."""

from __future__ import annotations

import logging
from collections.abc import Sequence, Set
from functools import partial
from pathlib import Path
from typing import Literal

from typing_extensions import TypedDict

from podcast_mcp.engines.video_identity import compute_quick_fp
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import VideoProxyService
from podcast_mcp.services.record.upload import RecordUploadService
from podcast_mcp.services.record.video_landing_authority import VerdictKind, may_land, take_live
from podcast_mcp.services.record.video_landing_land import waits_for_audio
from podcast_mcp.services.record.video_landing_worker import land_staged_now
from podcast_mcp.services.record.video_segment_store import (
    VideoSegmentReason,
    VideoSegmentState,
    VideoSegmentStore,
    cached_video_segment_store,
)
from podcast_mcp.services.record.video_unused import UnusedSegment, unused_segments
from podcast_mcp.services.session_sync import sync_db_path
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import ProgressTask, resolve_progress_task
from podcast_mcp.util.video_gate import video_enabled
from podcast_mcp.util.workspace_admission import project_ref

log = logging.getLogger(__name__)

_S = VideoSegmentState

#: ``added``: on the timeline now. ``waiting``: it goes on by itself once it can.
#: ``failed``: it couldn't be added and stays listed, or its file is no longer good.
AddResult = Literal["added", "waiting", "failed"]

SegmentRef = tuple[int, int]
"""``(take_index, segment_index)``."""


class VideoAddedSegment(TypedDict):
    take_index: int
    segment_index: int
    result: AddResult
    reason: str | None


class VideoAddResult(TypedDict):
    segments: list[VideoAddedSegment]


class VideoDeletedSegment(TypedDict):
    take_index: int
    segment_index: int
    deleted: bool


class VideoDeleteResult(TypedDict):
    segments: list[VideoDeletedSegment]


def _store(ws: ProjectWorkspace) -> VideoSegmentStore:
    return cached_video_segment_store(
        sync_db_path(ws.project), workspace_ref=project_ref(ws.project)
    )


def _selected(
    ws: ProjectWorkspace,
    session_id: str,
    participant_id: str,
    *,
    segments: Sequence[SegmentRef] | None,
    take_index: int | None,
) -> list[UnusedSegment]:
    """The person's listed segments the caller named; all of them when it named none.

    Refuses the call when a named one is no longer listed, so nothing acts on a list
    the caller has not seen.
    """
    if not video_enabled():
        raise CodedValueError("Video is off on this computer.", code="video_disabled")
    tombstoned = RecordUploadService(ws.project).tombstoned_takes(session_id)
    rows = _store(ws).rows_for_participant(session_id, participant_id)
    listed = {
        (found.row.take_index, found.row.segment_index): found
        for found in unused_segments(ws.project, rows, tombstoned).held
        if take_index is None or found.row.take_index == take_index
    }
    wanted = list(listed) if segments is None else list(dict.fromkeys(segments))
    if not wanted or any(ref not in listed for ref in wanted):
        raise CodedValueError(
            "That camera video is no longer in the list. Check the list and try again.",
            code="unused_video_changed",
        )
    return [listed[ref] for ref in wanted]


def add_unused_video(
    ws: ProjectWorkspace,
    session_id: str,
    participant_id: str,
    *,
    segments: Sequence[SegmentRef] | None = None,
    take_index: int | None = None,
) -> VideoAddResult:
    """Put held camera video on the timeline. Naming no segment adds all that can be added."""
    with resolve_progress_task("record-video-add", "Add camera video", prefer_parent=True) as task:
        task.set_phase("check", "Checking the camera video")
        return _add(ws, session_id, participant_id, segments, take_index, task)


def _add(
    ws: ProjectWorkspace,
    session_id: str,
    participant_id: str,
    segments: Sequence[SegmentRef] | None,
    take_index: int | None,
    task: ProgressTask,
) -> VideoAddResult:
    chosen = _selected(ws, session_id, participant_id, segments=segments, take_index=take_index)
    if segments is None:
        chosen = [found for found in chosen if found.kind == "not_added"]
    if not chosen or any(found.kind != "not_added" for found in chosen):
        raise CodedValueError(
            "Video from a discarded take, or a damaged file, can't go on the timeline.",
            code="unused_video_not_addable",
        )
    if take_live(ws.project):
        raise CodedValueError("Stop the recording, then add the video.", code="record_take_open")
    # Asked before anything changes: a refusal by the landing itself would delete the file.
    verdicts = [may_land(ws.project, found.row) for found in chosen]
    if any(verdict.kind is not VerdictKind.GO for verdict in verdicts):
        raise CodedValueError(
            "ShareCut can't confirm this video may be added. The file is kept.",
            code="unused_video_not_confirmed",
        )
    store = _store(ws)
    queued = []
    no_audio = set()
    for found, verdict in zip(chosen, verdicts, strict=True):
        row = found.row
        if waits_for_audio(ws.project, row, verdict):
            no_audio.add(row.key)
            continue
        moved = store.transition(row.key, row.sha256, row.state, _S.STAGED)
        if moved.applied and moved.row is not None:
            queued.append(moved.row)
    task.set_phase("add", "Adding camera video to the timeline")
    task.total = len(queued)
    if queued:
        land_staged_now(ws.path, queued, done=task.advance)
    out: list[VideoAddedSegment] = []
    for found in chosen:
        result: AddResult = "failed"
        reason: str | None = VideoSegmentReason.WAITING_AUDIO.value
        if found.row.key not in no_audio:
            now = store.get(found.row.key)
            # A row the host deleted meanwhile has no path left.
            if now is not None and now.relpath is not None:
                if now.state is _S.LANDED:
                    result = "added"
                elif now.state is _S.STAGED:
                    result = "waiting"
            reason = None if now is None or result == "added" else now.reason
        out.append(
            {
                "take_index": found.row.take_index,
                "segment_index": found.row.segment_index,
                "result": result,
                "reason": reason,
            }
        )
    return {"segments": out}


def delete_unused_video(
    ws: ProjectWorkspace,
    session_id: str,
    participant_id: str,
    *,
    segments: Sequence[SegmentRef] | None = None,
    take_index: int | None = None,
) -> VideoDeleteResult:
    """Delete held camera video the project does not use. It can't be undone."""
    with resolve_progress_task(
        "record-video-delete", "Delete camera video", prefer_parent=True
    ) as task:
        chosen = _selected(ws, session_id, participant_id, segments=segments, take_index=take_index)
        task.set_phase("delete", "Deleting camera video")
        task.total = len(chosen)
        return _delete(ws, chosen, task)


def _delete(
    ws: ProjectWorkspace, chosen: list[UnusedSegment], task: ProgressTask
) -> VideoDeleteResult:
    root = Path(ws.project.workspace_path())
    store = _store(ws)
    fingerprints = {found.file: _fingerprint(root / found.file) for found in chosen}
    out: list[VideoDeletedSegment] = []
    gone: set[str] = set()
    # No save, undo or redo can start using a file while it is being removed.
    with ws.transaction() as project:
        used = {source.path for source in project.sources}
        for found in chosen:
            deleted = found.file not in used and _remove(store, root, found)
            fingerprint = fingerprints[found.file]
            if deleted and fingerprint is not None:
                gone.add(fingerprint)
            out.append(
                {
                    "take_index": found.row.take_index,
                    "segment_index": found.row.segment_index,
                    "deleted": deleted,
                }
            )
            task.advance()
    _drop_previews(ws, gone)
    return {"segments": out}


def _remove(store: VideoSegmentStore, root: Path, found: UnusedSegment) -> bool:
    remove = partial((root / found.file).unlink, missing_ok=True)
    try:
        # A failed segment's file: the row stays, so a damaged one can be sent again.
        if found.kind in ("damaged", "unreadable") or found.row.state is VideoSegmentState.FAILED:
            remove()
            return True
        return store.delete_held(
            found.row.key, found.row.sha256, found.row.state, remove=remove
        ).applied
    except OSError:
        return False


def _fingerprint(path: Path) -> str | None:
    try:
        return compute_quick_fp(path).digest
    except (OSError, ValueError):
        return None


def _drop_previews(ws: ProjectWorkspace, fingerprints: Set[str]) -> None:
    """Remove the frames made from deleted files, unless another source has the same bytes."""
    shared = {source.storage.quick_fp for source in ws.project.sources if source.storage}
    for fingerprint in fingerprints - shared:
        try:
            VideoProxyService(ws.path.parent).drop_previews(fingerprint)
        except Exception as exc:
            log.warning("previews of deleted video not removed (%s)", type(exc).__name__)


def unused_video_path(
    ws: ProjectWorkspace,
    session_id: str,
    participant_id: str,
    segment: SegmentRef,
) -> Path:
    """The listed file, for the host's file manager."""
    (found,) = _selected(ws, session_id, participant_id, segments=[segment], take_index=None)
    return Path(ws.project.workspace_path()) / found.file


__all__ = [
    "AddResult",
    "SegmentRef",
    "VideoAddResult",
    "VideoDeleteResult",
    "add_unused_video",
    "delete_unused_video",
    "unused_video_path",
]

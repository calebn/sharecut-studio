"""Guest camera video this computer holds that the project does not use."""

from __future__ import annotations

from collections.abc import Sequence, Set
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from typing_extensions import TypedDict

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.record.upload_direct import video_segment_relpath
from podcast_mcp.services.record.video_segment_store import (
    VideoSegmentReason,
    VideoSegmentRow,
    VideoSegmentState,
)
from podcast_mcp.services.record.video_upload_multipart import MISMATCH_SUFFIX

_S = VideoSegmentState

#: ``not_added``: checked and not on the timeline. ``discarded``: its take was discarded.
#: ``damaged``: set aside because its bytes are not the ones that were recorded.
#: ``unreadable``: the host's own, which can't be read as video.
UnusedKind = Literal["not_added", "discarded", "damaged", "unreadable"]


class UnusedVideo(TypedDict):
    """One held segment the project does not use. ``file`` is relative to the project folder."""

    kind: UnusedKind
    take_index: int
    segment_index: int
    sec: float
    size_bytes: int
    file: str


@dataclass(frozen=True)
class UnusedSegment:
    row: VideoSegmentRow
    kind: UnusedKind
    file: str
    size_bytes: int
    #: The row's time is in a sum of the session's video, to be taken out of it.
    counted: bool

    def listed(self) -> UnusedVideo:
        return {
            "kind": self.kind,
            "take_index": self.row.take_index,
            "segment_index": self.row.segment_index,
            "sec": self.row.duration_sec,
            "size_bytes": self.size_bytes,
            "file": self.file,
        }


def _kind(row: VideoSegmentRow, *, tombstoned: bool) -> UnusedKind | None:
    match row.state:
        case _S.LANDED | _S.LAND_FAILED:
            if row.relpath is None:
                return None
            return "discarded" if tombstoned else "not_added"
        case _S.DISCARDED:
            return None if row.relpath is None else "discarded"
        case _S.FAILED if row.reason == VideoSegmentReason.NOT_VIDEO.value:
            # Only the host's own keeps its file here.
            return "discarded" if tombstoned else "unreadable"
        case _:
            # Still on its way; the landing worker adds or purges it.
            return None


@dataclass(frozen=True)
class UnusedSegments:
    """What the project does not use of the video this computer received."""

    held: list[UnusedSegment]
    #: Landed, named by no source, and the file is gone: neither saved nor held.
    gone: list[VideoSegmentRow]


def unused_segments(
    project: EpisodeProject, rows: Sequence[VideoSegmentRow], tombstoned: Set[int]
) -> UnusedSegments:
    """Sort *rows* by whether a source of *project* names the file and whether it is here.

    Without the media folder nothing is judged gone, since the drive may only be unmounted.
    """
    root = Path(project.workspace_path())
    used = {source.path for source in project.sources}
    judge_gone = (root / "media").is_dir()
    found = UnusedSegments([], [])
    for row in rows:
        if not row.sha256:
            # Never sealed, also if refused or discarded since: there is no saved file to name.
            continue
        discarded = row.take_index in tombstoned
        file = video_segment_relpath(
            row.session_id, row.participant_id, row.take_index, row.segment_index, row.sha256
        )
        kind = _kind(row, tombstoned=discarded)
        if kind is not None and file not in used:
            size = _size(root / file)
            if size is not None:
                counted = kind != "discarded"
                found.held.append(UnusedSegment(row, kind, file, size, counted))
                # One entry a segment: what was set aside is listed once this one is deleted.
                continue
            if judge_gone and row.state is _S.LANDED:
                found.gone.append(row)
        # A file set aside stays listed whatever became of its row since, so it can be deleted.
        aside = file + MISMATCH_SUFFIX
        size = _size(root / aside)
        if size is not None:
            counted = (
                not discarded
                and row.state is _S.FAILED
                and row.reason == VideoSegmentReason.SHA256_MISMATCH.value
            )
            found.held.append(UnusedSegment(row, "damaged", aside, size, counted))
    return found


def _size(path: Path) -> int | None:
    """None when there is no file here, or it can't be looked at."""
    try:
        return path.stat().st_size if path.is_file() else None
    except OSError:
        return None


__all__ = ["UnusedKind", "UnusedSegment", "UnusedSegments", "UnusedVideo", "unused_segments"]

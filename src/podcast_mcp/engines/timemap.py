from __future__ import annotations

from pathlib import Path
from typing import NamedTuple

from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.timeline_render import resolve_clip_audio_path
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.media_identity import same_recording
from podcast_mcp.util.timebase import TimelineSec


class TimelineMapError(CodedError, ValueError):
    """A timeline position that maps to no source audio; the message says which."""

    code = "timeline_unmappable"


def _source_media_path(project: EpisodeProject, track_id: str) -> Path:
    track = project.track_by_id(track_id)
    if not track or not track.media:
        raise TimelineMapError(f"track {track_id!r} has no media")
    src = Path(track.media.path)
    if not src.is_absolute():
        src = project.workspace_path() / src
    return src


_BOUNDARY_SEC = 1e-9


class _Piece(NamedTuple):
    """One placed piece of a lane clip; ``own`` is the recording it plays when that is not
    the track's media (``None`` when it plays the track's media)."""

    timeline_start: float
    timeline_end: float
    source_start: float
    own: Path | None

    def holds(self, timeline_sec: float, *, end: bool) -> bool:
        """Whether ``timeline_sec`` falls in this piece; as a window ``end`` its own end does."""
        if end:
            return (
                self.timeline_start + _BOUNDARY_SEC
                < timeline_sec
                <= self.timeline_end + _BOUNDARY_SEC
            )
        return (
            self.timeline_start - _BOUNDARY_SEC <= timeline_sec < self.timeline_end - _BOUNDARY_SEC
        )

    def source_at(self, timeline_sec: float) -> float:
        span = self.timeline_end - self.timeline_start
        return self.source_start + min(max(timeline_sec - self.timeline_start, 0.0), span)


def _lane_pieces(project: EpisodeProject, track_id: str) -> list[_Piece]:
    """The pieces of the track's lane clips in timeline order, each with the recording it
    plays as the render reads it (``Clip.source_id``, #4886)."""
    track = project.track_by_id(track_id)
    if track is None:
        return []
    media = _source_media_path(project, track_id) if track.media is not None else None
    pieces: list[_Piece] = []
    for clip in clips_for_track(project, track_id):
        own: Path | None = None
        if clip.source_id:
            path = resolve_clip_audio_path(project, track, clip)
            if media is None or not same_recording(path, media):
                own = path
        for src_a, src_b, tl_a in clip.virtual_pieces():
            pieces.append(_Piece(tl_a, tl_a + (src_b - src_a), src_a, own))
    return sorted(pieces, key=lambda piece: piece.timeline_start)


def _same(first: Path | None, second: Path | None) -> bool:
    if first is None or second is None:
        return first is second
    return same_recording(first, second)


def _map(
    project: EpisodeProject,
    track_id: str,
    pieces: list[_Piece],
    timeline_sec: float,
    *,
    end: bool,
) -> tuple[Path, float]:
    for piece in pieces:
        if piece.own is not None and piece.holds(timeline_sec, end=end):
            return piece.own, piece.source_at(timeline_sec)
    src = _source_media_path(project, track_id)
    if end:
        # A window ending on a clip boundary reads to the end of the clip before it.
        for piece in pieces:
            if piece.own is None and abs(piece.timeline_end - timeline_sec) <= _BOUNDARY_SEC:
                return src, piece.source_at(piece.timeline_end)
    st = SessionTimeline(project)
    mapped = st.timeline_to_source(track_id, TimelineSec(timeline_sec))
    if mapped is not None:
        return src, float(mapped)

    extent = st.timeline_extent(track_id)
    if extent is None:
        return src, timeline_sec
    timeline_end, source_end = extent
    if timeline_sec >= float(timeline_end):
        return src, float(source_end)
    raise TimelineMapError(f"timeline {timeline_sec}s is before first clip on track {track_id!r}")


def timeline_to_source(
    project: EpisodeProject,
    track_id: str,
    timeline_sec: float,
    *,
    end: bool = False,
) -> tuple[Path, float]:
    """Map a timeline second to absolute path and offset in source media.

    A clip that plays another recording (``Clip.source_id``) maps into that recording.
    ``end`` reads ``timeline_sec`` as the end of a window: on a clip boundary it maps to
    the end of the clip before it.
    Positions past the last clip clamp to the end of the last clip's source
    span; positions before the first clip raise ``TimelineMapError``.
    """
    return _map(project, track_id, _lane_pieces(project, track_id), timeline_sec, end=end)


def _stop_in_one_recording(pieces: list[_Piece], start_sec: float, end_sec: float) -> float:
    """Where a window from ``start_sec`` stops reading the recording it starts in.

    In a clip from another recording it runs to the end of that recording's contiguous
    pieces; otherwise it stops at the first clip from another recording.
    """
    here = next((p for p in pieces if p.own is not None and p.holds(start_sec, end=False)), None)
    if here is not None:
        stop = here.timeline_end
        for piece in pieces:
            if (
                piece.own is not None
                and abs(piece.timeline_start - stop) <= _BOUNDARY_SEC
                and _same(piece.own, here.own)
            ):
                stop = piece.timeline_end
        return min(end_sec, stop)
    for piece in pieces:
        if (
            piece.own is not None
            and piece.timeline_start > start_sec + _BOUNDARY_SEC
            and piece.timeline_start < end_sec
        ):
            return piece.timeline_start
    return end_sec


def timeline_range_to_source(
    project: EpisodeProject,
    track_id: str,
    start_sec: float,
    end_sec: float,
) -> tuple[Path, float, float]:
    """Map [start, end] on timeline to source file path and source-time bounds.

    The window reads one recording: where a clip from another recording would come next
    (or the clip it starts in ends and another recording follows), it stops there.
    """
    if end_sec <= start_sec:
        raise TimelineMapError("end must be after start")
    pieces = _lane_pieces(project, track_id)
    path_start, src_start = _map(project, track_id, pieces, start_sec, end=False)
    stop = _stop_in_one_recording(pieces, start_sec, end_sec)
    path_end, src_end = _map(project, track_id, pieces, stop, end=True)
    if not same_recording(path_end, path_start):
        raise TimelineMapError(
            f"{start_sec:g}-{end_sec:g}s on track {track_id!r} maps to two recordings"
        )
    return path_start, src_start, src_end

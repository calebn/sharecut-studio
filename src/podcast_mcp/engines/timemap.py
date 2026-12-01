from __future__ import annotations

from pathlib import Path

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


def _own_source_at(
    project: EpisodeProject, track_id: str, timeline_sec: float, *, end: bool
) -> tuple[Path, float] | None:
    """The recording and offset a lane clip with its own source plays at ``timeline_sec``.

    A clip whose ``source_id`` names a recording other than the track's media plays that
    recording, as the render reads it (#4886). ``end`` reads ``timeline_sec`` as the end of a
    window, so a clip's own end belongs to it. ``None`` when no such clip plays there.
    """
    track = project.track_by_id(track_id)
    if track is None:
        return None
    for clip in clips_for_track(project, track_id):
        if not clip.source_id:
            continue
        for src_a, src_b, tl_a in clip.virtual_pieces():
            tl_b = tl_a + (src_b - src_a)
            if not (tl_a < timeline_sec <= tl_b if end else tl_a <= timeline_sec < tl_b):
                continue
            path = resolve_clip_audio_path(project, track, clip)
            if track.media is not None and same_recording(
                path, _source_media_path(project, track_id)
            ):
                return None
            return path, src_a + (timeline_sec - tl_a)
    return None


def _end_of_piece_at(project: EpisodeProject, track_id: str, timeline_sec: float) -> float | None:
    """Source second where a lane clip piece ending at ``timeline_sec`` stops.

    A window that ends on a clip boundary reads to the end of the clip before it, not into
    the clip that starts there.
    """
    for clip in clips_for_track(project, track_id):
        for src_a, src_b, tl_a in clip.virtual_pieces():
            if abs(tl_a + (src_b - src_a) - timeline_sec) <= _BOUNDARY_SEC:
                return src_b
    return None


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
    own = _own_source_at(project, track_id, timeline_sec, end=end)
    if own is not None:
        return own
    src = _source_media_path(project, track_id)
    if end and (closing := _end_of_piece_at(project, track_id, timeline_sec)) is not None:
        return src, closing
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


def timeline_range_to_source(
    project: EpisodeProject,
    track_id: str,
    start_sec: float,
    end_sec: float,
) -> tuple[Path, float, float]:
    """Map [start, end] on timeline to source file path and source-time bounds."""
    if end_sec <= start_sec:
        raise TimelineMapError("end must be after start")
    path_start, src_start = timeline_to_source(project, track_id, start_sec)
    path_end, src_end = timeline_to_source(project, track_id, end_sec, end=True)
    if path_end != path_start:
        raise TimelineMapError(
            f"{start_sec:g}-{end_sec:g}s on track {track_id!r} spans clips from different "
            "recordings; play a range inside one clip"
        )
    return path_start, src_start, src_end

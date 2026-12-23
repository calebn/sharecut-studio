from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Callable
from functools import cached_property
from itertools import accumulate
from pathlib import Path
from typing import NamedTuple

from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.timeline_render import resolve_clip_audio_path
from podcast_mcp.models import Clip, EpisodeProject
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
# A stop just before another recording's clip is mapped this far before it.
_STOP_NUDGE_SEC = 1e-6


class _Piece(NamedTuple):
    """One placed piece of a lane clip."""

    timeline_start: float
    timeline_end: float
    source_start: float
    clip: Clip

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
        played = min(max(timeline_sec - self.timeline_start, 0.0), span)
        return self.source_start + played / self.clip.time_scale


class _Lane:
    """A track's lane clip pieces in timeline order, and the recording each plays as the
    render reads it (``Clip.source_id``, #4886).

    A piece's recording is resolved only when a mapping reaches that piece, once per
    ``source_id``, so a bad source elsewhere on the track never stops a mapping here.
    """

    def __init__(self, project: EpisodeProject, track_id: str) -> None:
        self.project = project
        self.track_id = track_id
        self.track = project.track_by_id(track_id)
        self.pieces = sorted(
            (
                _Piece(tl_a, tl_a + (src_b - src_a) * clip.time_scale, src_a, clip)
                for clip in clips_for_track(project, track_id)
                for src_a, src_b, tl_a in clip.virtual_pieces()
            ),
            key=lambda piece: piece.timeline_start,
        )
        self._starts = [piece.timeline_start for piece in self.pieces]
        # Highest end so far, so the pieces before the first one that reaches a time end before it.
        self._reached = list(accumulate((piece.timeline_end for piece in self.pieces), max))
        self._own: dict[str, Path | None] = {}

    @cached_property
    def timeline(self) -> SessionTimeline:
        return SessionTimeline(self.project, frozen=True)

    def near(self, timeline_sec: float) -> list[_Piece]:
        """The pieces that hold ``timeline_sec`` or end or start on it, in lane order."""
        first = bisect_left(self._reached, timeline_sec - 2 * _BOUNDARY_SEC)
        return self.pieces[first : bisect_right(self._starts, timeline_sec + 2 * _BOUNDARY_SEC)]

    def media(self) -> Path:
        return _source_media_path(self.project, self.track_id)

    def own(self, piece: _Piece) -> Path | None:
        """The recording ``piece`` plays when it is not the track's media, else ``None``."""
        source_id = piece.clip.source_id
        if not source_id or self.track is None:
            return None
        if source_id not in self._own:
            path = resolve_clip_audio_path(self.project, self.track, piece.clip)
            plays_media = self.track.media is not None and same_recording(path, self.media())
            self._own[source_id] = None if plays_media else path
        return self._own[source_id]

    def map(self, timeline_sec: float, *, end: bool = False) -> tuple[Path, float]:
        near = self.near(timeline_sec)
        for piece in near:
            if piece.holds(timeline_sec, end=end) and (own := self.own(piece)) is not None:
                return own, piece.source_at(timeline_sec)
        src = self.media()
        if end:
            # A window ending on a clip boundary reads to the end of the clip before it.
            for piece in near:
                if (
                    abs(piece.timeline_end - timeline_sec) <= _BOUNDARY_SEC
                    and self.own(piece) is None
                ):
                    return src, piece.source_at(piece.timeline_end)
        st = self.timeline
        mapped = st.timeline_to_source(self.track_id, TimelineSec(timeline_sec))
        if mapped is not None:
            return src, float(mapped)

        extent = st.timeline_extent(self.track_id)
        if extent is None:
            return src, timeline_sec
        timeline_end, source_end = extent
        if timeline_sec >= float(timeline_end):
            return src, float(source_end)
        raise TimelineMapError(
            f"timeline {timeline_sec}s is before first clip on track {self.track_id!r}"
        )

    def stop_in_one_recording(self, start_sec: float, end_sec: float) -> tuple[float, bool]:
        """Where a window from ``start_sec`` stops reading the recording it starts in.

        In a clip from another recording it runs to the end of that recording's contiguous
        pieces. Otherwise it stops at the end of the last track-media piece before the first
        clip from another recording that the window reaches, or (when the window starts in
        track media this lane doesn't place) just before that clip. The flag says the stop
        must be mapped from just before it, so the other recording's clip is never read.
        """
        here = next(
            (p for p in self.pieces if p.holds(start_sec, end=False) and self.own(p) is not None),
            None,
        )
        if here is not None:
            here_own = self.own(here)
            stop = here.timeline_end
            for piece in self.pieces:
                if stop >= end_sec:
                    break
                if abs(piece.timeline_start - stop) > _BOUNDARY_SEC:
                    continue
                own = self.own(piece)
                if own is not None and here_own is not None and same_recording(own, here_own):
                    stop = piece.timeline_end
            return min(end_sec, stop), False
        other = next(
            (
                p
                for p in self.pieces
                if start_sec + _BOUNDARY_SEC < p.timeline_start < end_sec
                and self.own(p) is not None
            ),
            None,
        )
        if other is None:
            return end_sec, False
        ends = [
            p.timeline_end
            for p in self.pieces
            if start_sec < p.timeline_end <= other.timeline_start + _BOUNDARY_SEC
            and self.own(p) is None
        ]
        if ends:
            return max(ends), False
        return other.timeline_start, True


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
    return _Lane(project, track_id).map(timeline_sec, end=end)


def lane_to_source(project: EpisodeProject, track_id: str) -> Callable[..., tuple[Path, float]]:
    """``timeline_to_source`` for many seconds of one track, while the project stays as it is."""
    return _Lane(project, track_id).map


def timeline_range_to_source(
    project: EpisodeProject,
    track_id: str,
    start_sec: float,
    end_sec: float,
) -> tuple[Path, float, float]:
    """Map [start, end] on timeline to source file path and source-time bounds.

    The window reads one recording: where a clip from another recording takes over (or the
    clip from another recording it starts in ends), it stops there.
    """
    if end_sec <= start_sec:
        raise TimelineMapError("end must be after start")
    lane = _Lane(project, track_id)
    path_start, src_start = lane.map(start_sec, end=False)
    stop, before = lane.stop_in_one_recording(start_sec, end_sec)
    if before:
        path_end, src_end = lane.map(stop - _STOP_NUDGE_SEC, end=False)
        src_end += _STOP_NUDGE_SEC
    else:
        path_end, src_end = lane.map(stop, end=True)
    if not same_recording(path_end, path_start) or (stop < end_sec and src_end <= src_start):
        raise TimelineMapError(
            f"{start_sec:g}-{end_sec:g}s on track {track_id!r} reaches another recording "
            "before any audio of its own"
        )
    return path_start, src_start, src_end

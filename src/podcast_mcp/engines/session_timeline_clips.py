"""Pure clip-level timebase helpers shared by ``engines/session_timeline.py``."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path
from typing import Any, Protocol

from podcast_mcp.engines.clip_origin import clip_source_path
from podcast_mcp.engines.split_lanes import is_sibling_copy, split_siblings
from podcast_mcp.models import Clip, EpisodeProject
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.intervals import merge_intervals, subtract_intervals
from podcast_mcp.util.media_identity import same_recording
from podcast_mcp.util.timebase import SourceSec, TimelineSec
from podcast_mcp.util.workspace_paths import resolve_under_workspace

DEFAULT_MERGE_GAP_SEC = 0.15

_EPS = 1e-9
_TWO_EPS = 2.0 * _EPS
_MERGE_EPS = 1e-6

ZERO_LENGTH_WORD_PAD_SEC = 0.001
MIN_SLIP_SEC = 0.01


@dataclass(frozen=True)
class AnchoredTimelineSpan:
    start: TimelineSec
    end: TimelineSec | None


@dataclass(frozen=True, slots=True)
class _VirtualPiece:
    start_tl: float
    start_src: float
    end_src: float
    scale: float

    @property
    def end_tl(self) -> float:
        return self.start_tl + (self.end_src - self.start_src) * self.scale

    def shift_at(self, timeline_s: float) -> float:
        tl = self.start_tl
        return (tl - self.start_src) + (timeline_s - tl) * (1.0 - 1.0 / self.scale)


def _virtual_pieces(clip: Clip) -> list[_VirtualPiece]:
    """Each stretch a timed clip plays, in source/timeline piece form."""
    scale = clip.time_scale
    return [_VirtualPiece(tl, a, b, scale) for a, b, tl in clip.virtual_pieces()]


def word_source_span(start: float, end: float) -> tuple[SourceSec, SourceSec]:
    """Source span to map an ASR word by, padding a zero-length word (``end <= start``).

    Whisper emits zero-duration words; span mapping cannot place an empty span, so they
    map as ``[start, start + ZERO_LENGTH_WORD_PAD_SEC)``. The one convention for GUI word
    views and export/doctor timebase QC (#621).
    """
    s = start if type(start) is float else float(start)
    e = end if type(end) is float else float(end)
    return SourceSec(s), SourceSec(e if e > s else s + ZERO_LENGTH_WORD_PAD_SEC)


def _clip_path(project: EpisodeProject, clip: Clip) -> str | None:
    """Path of the recording ``clip`` plays: its source's, else its lane's."""
    lane = None if clip.source_id else project.track_by_id(clip.track_id)
    return lane.media.path if lane and lane.media else clip_source_path(project, clip)


def recording_clips_for_track(
    project: EpisodeProject,
    track_id: str,
    *,
    clip_path: Callable[[EpisodeProject, Clip], str | None] = _clip_path,
    resolve: Callable[[EpisodeProject, str], Path] = resolve_under_workspace,
    compare: Callable[[Path, Path], bool] = same_recording,
) -> tuple[Clip, ...]:
    """Every clip playing ``track_id``'s recording, cached per ``(source_id, track_id)``."""
    track = project.track_by_id(track_id)
    if track is None or track.media is None or not track.media.path:
        return tuple(c for c in project.clips if c.track_id == track_id)
    media = resolve(project, track.media.path)
    placements: list[Clip] = []
    resolved: dict[str, Path | ValueError] = {}
    path_matches: dict[str, bool] = {}
    matches: dict[tuple[str | None, str], bool] = {}
    siblings = split_siblings(project, track_id)
    clips = (
        [c for c in project.clips if not is_sibling_copy(c, siblings)]
        if siblings
        else project.clips
    )
    for clip in clips:
        key = (clip.source_id, clip.track_id)
        verdict = matches.get(key)
        if verdict is None:
            path = clip_path(project, clip)
            if not path:
                verdict = False
            else:
                if path not in resolved:
                    try:
                        resolved[path] = resolve(project, path)
                    except ValueError as error:
                        resolved[path] = error
                candidate = resolved[path]
                if isinstance(candidate, ValueError):
                    if clip.track_id == track_id:
                        raise candidate
                    verdict = False
                else:
                    if path not in path_matches:
                        path_matches[path] = compare(candidate, media)
                    verdict = path_matches[path]
            matches[key] = verdict
        if verdict:
            placements.append(clip)
    return tuple(placements)


class SourcePlacement(Protocol):
    """Anything placed on the timeline: a ``Clip`` or an index span."""

    @property
    def source_start(self) -> float: ...

    @property
    def timeline_start(self) -> float: ...


def clip_source_to_timeline_shift(clip: SourcePlacement) -> float:
    """Seconds to add to a source time inside ``clip`` to reach the timeline clock.

    ``timeline = source + shift``; its negation is the file time of timeline 0 for
    the clip's placement (negative when the clip starts after timeline 0).

    Raises for a clip with a timing map, whose shift depends on the source point: use
    :func:`shift_at` (R1 of the #1089 design).
    """
    if getattr(clip, "timing", None) is not None:
        raise CodedValueError(
            f"clip {getattr(clip, 'id', '?')!r} has a timing map, so it has no single shift. "
            "Ask for the shift at a source second (shift_at).",
            code="timing_map_needs_source_point",
        )
    return clip.timeline_start - clip.source_start


def shift_at(clip: SourcePlacement, source_s: float) -> float:
    """Shift (timeline - source) in force at ``source_s``; steps at or before it count.

    Defined for any ``source_s`` (inside a skipped span it is the shift after the step).
    """
    timing = getattr(clip, "timing", None)
    base = clip.timeline_start - clip.source_start
    if timing is None:
        return base
    return base + timing.shift_change(clip.source_start, source_s)


def clip_source_at_timeline(clip: SourcePlacement, timeline_sec: float) -> float:
    """Source clock at ``timeline_sec`` on ``clip``'s placement line, with no bounds check.

    The one copy of ``timeline - shift`` for callers that already own the membership
    rule: :func:`seam_source_clocks_over_clips` accepts a cut that starts exactly at a
    clip's ``timeline_end``, where :func:`clip_timeline_point_to_source` raises.

    A clip with a timing map reads the piece that plays at ``timeline_sec``; inside a hole
    it reads the nearer piece edge, and outside the clip it extends the nearest piece.
    """
    if not isinstance(clip, Clip) or clip.timing is None:
        return timeline_sec - clip_source_to_timeline_shift(clip)
    prev: _VirtualPiece | None = None
    for piece in _virtual_pieces(clip):
        if timeline_sec < piece.start_tl:
            if prev is None:
                return timeline_sec - piece.shift_at(timeline_sec)
            end, start = prev.end_tl, piece.start_tl
            near, at = (prev, end) if timeline_sec - end <= start - timeline_sec else (piece, start)
            return at - near.shift_at(at)
        if timeline_sec <= piece.end_tl:
            return timeline_sec - piece.shift_at(timeline_sec)
        prev = piece
    assert prev is not None
    return timeline_sec - prev.shift_at(timeline_sec)


def seam_source_clocks_over_clips(
    clips: Sequence[Clip],
    timeline_start: float,
    timeline_end: float,
) -> tuple[SourceSec, SourceSec] | None:
    """Source clocks on either side of removing ``[timeline_start, timeline_end)``.

    ``pre`` is the source second at ``timeline_start`` on the clip that runs **into**
    the cut; ``post`` is the source second at ``timeline_end`` on the clip that runs
    **out of** it. Both come from ``clips`` in timeline order (never the source-sorted
    merged spans), so a span that crosses a clip moved out of source order still yields
    the joins the cut makes. A side that falls in a gap reads the source clock where
    the first (last) clip inside the cut, in timeline order, enters (leaves) it.
    Membership and both edge matches share ``_MERGE_EPS``, so a clip that only grazes
    the cut (overlap under 1 µs) is neither inside it nor a fallback anchor.
    Returns ``None`` when no clip material lies in the span.
    """
    ordered = list(clips)
    for prev, cur in pairwise(ordered):
        if prev.timeline_start > cur.timeline_start:
            ordered.sort(key=lambda c: c.timeline_start)
            break
    cutoff = timeline_end + _MERGE_EPS
    pre_clip: Clip | None = None
    post_clip: Clip | None = None
    first_inside: Clip | None = None
    last_inside: Clip | None = None
    for clip in ordered:
        tl_s = clip.timeline_start
        if tl_s > cutoff:
            break
        tl_e = clip.timeline_end
        if min(timeline_end, tl_e) - max(timeline_start, tl_s) > _MERGE_EPS:
            if first_inside is None:
                first_inside = clip
            last_inside = clip
        if pre_clip is None and tl_s + _MERGE_EPS < timeline_start <= tl_e + _MERGE_EPS:
            pre_clip = clip
        if post_clip is None and tl_s - _MERGE_EPS <= timeline_end < tl_e - _MERGE_EPS:
            post_clip = clip
    if first_inside is None or last_inside is None:
        return None
    pre = (
        clip_source_at_timeline(pre_clip, timeline_start)
        if pre_clip is not None
        else clip_source_at_timeline(first_inside, max(timeline_start, first_inside.timeline_start))
    )
    post = (
        clip_source_at_timeline(post_clip, timeline_end)
        if post_clip is not None
        else clip_source_at_timeline(last_inside, min(timeline_end, last_inside.timeline_end))
    )
    return SourceSec(pre), SourceSec(post)


def slip_clip_to_shift(
    clip: Clip,
    target_shift: float,
    *,
    media_duration: float,
) -> tuple[float, float, float] | None:
    """Move ``clip``'s source range so its source-to-timeline shift becomes ``target_shift``.

    Unlike :func:`offset_to_clip_geometry`, the clip's timeline window is kept: only its
    source range slips by the delta between the current and target shift. A head that
    would land before the file start trims the clip instead (the timeline start moves
    later and the source start clamps to 0); a tail past ``media_duration`` clamps too.
    Returns ``None`` when the slip would leave the clip with no audio. A clip with a timing
    map slips by its shift at ``source_start``; its steps stay in source time and the caller
    revalidates them against the new range.
    """
    delta = target_shift - shift_at(clip, clip.source_start)
    src_start = clip.source_start - delta
    src_end = clip.source_end - delta
    tl_start = clip.timeline_start
    if src_start < 0:
        tl_start -= src_start * clip.time_scale
        src_start = 0.0
    if media_duration > 0:
        src_end = min(src_end, media_duration)
    if src_end - src_start < MIN_SLIP_SEC:
        return None
    return src_start, src_end, tl_start


def clip_media_key(project: EpisodeProject, clip: Clip) -> str:
    """Media file identity a clip reads: ``sources[source_id].path``, else the lane's media."""
    track = project.track_by_id(clip.track_id)
    lane_path = track.media.path if track is not None and track.media else None
    return clip_source_path(project, clip) or lane_path or f"track:{clip.track_id}"


def source_span_on_timeline(clip: Clip, start_s: float, end_s: float) -> list[tuple[float, float]]:
    """Timeline spans a source span covers; a timed clip splits it per piece."""
    if clip.timing is None:
        shift = shift_at(clip, start_s)
        return [(start_s + shift, end_s + shift_at(clip, max(start_s, end_s - _EPS)))]
    spans: list[tuple[float, float]] = []
    scale = clip.time_scale
    for a, b, tl in clip.virtual_pieces():
        lo, hi = max(start_s, a), min(end_s, b)
        if hi > lo:
            spans.append((tl + (lo - a) * scale, tl + (hi - a) * scale))
    return spans


def hard_mutes_on_timeline(clip: Clip) -> list[tuple[float, float]]:
    hard = [(r.start_s, r.end_s) for r in clip.mute_regions if r.gain_db is None]
    return [span for s, e in hard for span in source_span_on_timeline(clip, s, e)]


def audible_source_duration(clips: Iterable[Clip]) -> float:
    audible = [
        span
        for clip in clips
        for span in subtract_intervals(
            source_span_on_timeline(clip, clip.source_start, clip.source_end),
            hard_mutes_on_timeline(clip),
        )
    ]
    return sum((end - start for start, end in merge_intervals(audible)), 0.0)


class _SpanLike(Protocol):
    @property
    def source_start(self) -> float: ...

    @property
    def source_end(self) -> float: ...

    @property
    def scale(self) -> float: ...

    def timeline_at(self, source_s: float) -> float: ...


class _TrackIndexLike(Protocol):
    @property
    def by_source(self) -> Sequence[_SpanLike]: ...

    @property
    def source_starts(self) -> tuple[float, ...]: ...

    @property
    def source_monotonic(self) -> bool: ...


class SourceSpanCursor:
    """Sequential per-(track, recording) clip cursor over a monotonic track index.

    When ``idx.source_monotonic`` holds and ``[start, end]`` lies strictly inside the
    current or immediately following span with no boundary overlap, maps in O(1) without
    bisect or interval merging; otherwise delegates to the full ``fallback`` mapper.
    """

    __slots__ = ("_cur", "_fallback", "_idx")

    def __init__(
        self,
        idx: _TrackIndexLike | None,
        fallback: Callable[[Any, SourceSec, SourceSec], list[tuple[TimelineSec, TimelineSec]]],
    ) -> None:
        self._idx = idx
        self._fallback = fallback
        self._cur = 0

    def __call__(self, start: SourceSec, end: SourceSec) -> list[tuple[TimelineSec, TimelineSec]]:
        idx = self._idx
        s0 = start if type(start) is float else float(start)
        e0 = end if type(end) is float else float(end)
        if e0 <= s0:
            return []
        if idx is None:
            return [(TimelineSec(s0), TimelineSec(e0))]
        if not idx.source_monotonic:
            return self._fallback(idx, start, end)
        spans = idx.by_source
        n = len(spans)
        if not n:
            return []
        cur = self._cur
        if e0 > s0 + _EPS:
            for k in (cur, cur + 1):
                if k >= n:
                    break
                span = spans[k]
                if s0 < span.source_start:
                    continue
                if k > 0 and spans[k - 1].source_end > s0 - _TWO_EPS:
                    continue
                hi_bound = span.source_end - (_TWO_EPS if k + 1 < n else 0.0)
                if e0 <= hi_bound:
                    self._cur = k
                    tl_start = span.timeline_at(s0)
                    return [
                        (
                            TimelineSec(tl_start),
                            TimelineSec(tl_start + (e0 - s0) * span.scale),
                        )
                    ]
        mapped = self._fallback(idx, start, end)
        pos = bisect_right(idx.source_starts, s0)
        self._cur = pos - 1 if pos > 0 else 0
        return mapped

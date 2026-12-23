"""Central source <-> session-timeline mapping.

This is the ONLY module allowed to do clip time math (enforced by
``tests/test_timebase_guards.py``). Everything that touches rendered audio
(stems, premix, mastered, exports) must translate stored source-clock times
through :class:`SessionTimeline` instead of reading ``clip.timeline_start`` /
``clip.source_start`` directly.

Indexes are cached per clip-set fingerprint, so no invalidation hooks are
needed: any clip mutation produces a new fingerprint and a fresh index.
"""

from __future__ import annotations

import itertools
import math
from bisect import bisect_right
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import asdict, dataclass
from functools import lru_cache, partial
from pathlib import Path
from typing import Any, Protocol

from podcast_mcp.engines.camera_frame import CameraFrameMixin
from podcast_mcp.engines.frozen_lookup import FrozenLookups, frozen_cached
from podcast_mcp.models import Clip, EpisodeProject
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.intervals import HalfOpenIntervalIndex, merge_intervals, subtract_intervals
from podcast_mcp.util.media_identity import same_recording
from podcast_mcp.util.timebase import SourceSec, TimelineSec
from podcast_mcp.util.tracks import dialogue_track_ids
from podcast_mcp.util.workspace_paths import resolve_under_workspace

DEFAULT_MERGE_GAP_SEC = 0.15

_EPS = 1e-9
_MERGE_EPS = 1e-6
_REL_DRIFT_MIN_PIECE_SEC = 1.0  # ignore reference-edit slivers shorter than this

_ClipKey = tuple[float, float, float, float]  # (timeline_start, source_start, source_end, scale)
SourceSpanMapper = Callable[[SourceSec, SourceSec], list[tuple[TimelineSec, TimelineSec]]]

ZERO_LENGTH_WORD_PAD_SEC = 0.001
# Whisper stamps words in 20 ms steps; an inversion within one step is a zero-length word,
# a larger one is corrupt timing (a bad merge or manual edit).
_INVERTED_WORD_TOL_SEC = 0.02


def word_source_span(start: float, end: float) -> tuple[SourceSec, SourceSec]:
    """Source span to map an ASR word by, padding a zero-length word (``end <= start``).

    Whisper emits zero-duration words; span mapping cannot place an empty span, so they
    map as ``[start, start + ZERO_LENGTH_WORD_PAD_SEC)``. The one convention for GUI word
    views and export/doctor timebase QC (#621).
    """
    s = float(start)
    e = float(end)
    return SourceSec(s), SourceSec(e if e > s else s + ZERO_LENGTH_WORD_PAD_SEC)


def _clip_source_path(project: EpisodeProject, clip: Clip) -> str | None:
    """Path of the source recording ``clip.source_id`` names, else ``None``."""
    src = project.source_by_id(clip.source_id) if clip.source_id else None
    return src.path if src and src.path else None


def origin_resolver(project: EpisodeProject) -> Callable[[Clip], str]:
    """``origin_track_id_for_clip`` for many clips of one project state.

    Each distinct source and each track's media is resolved once, so a pass over every
    clip pays one path resolution per recording, not one per clip and track. The
    resolver reads the project as it is when called; build a new one after a mutation.
    """
    by_source: dict[str, str | None] = {}
    track_media: dict[str, Path] = {}

    def media_of(track_id: str, stored: str) -> Path:
        if track_id not in track_media:
            track_media[track_id] = resolve_under_workspace(project, stored)
        return track_media[track_id]

    def origin_of_source(clip: Clip, source_id: str) -> str | None:
        if source_id not in by_source:
            path = _clip_source_path(project, clip)
            if path is None:
                by_source[source_id] = None
                return None
            media = resolve_under_workspace(project, path)
            # Tracks are resolved in order and the scan stops at the first match, as the
            # per-clip answer always did, so a later track's bad path is never reached.
            by_source[source_id] = next(
                (
                    track.id
                    for track in project.tracks
                    if track.media is not None
                    and same_recording(media_of(track.id, track.media.path), media)
                ),
                None,
            )
        return by_source[source_id]

    def origin(clip: Clip) -> str:
        if clip.source_id is None:
            return clip.track_id
        return origin_of_source(clip, clip.source_id) or clip.track_id

    return origin


def origin_track_id_for_clip(project: EpisodeProject, clip: Clip) -> str:
    """Track whose media this clip plays (``source_id`` path, else current lane)."""
    return origin_resolver(project)(clip)


def clip_plays_lane(project: EpisodeProject, clip: Clip, track_id: str) -> bool:
    """Whether ``clip`` plays ``track_id``'s recording, wherever the clip now sits.

    A clip moved to another lane keeps playing the lane it came from: its source is
    that lane's media, or a take with a transcript on that lane.
    """
    if origin_track_id_for_clip(project, clip) == track_id:
        return True
    return clip.source_id is not None and any(
        tr.track_id == track_id and tr.source_id == clip.source_id for tr in project.transcripts
    )


@dataclass(frozen=True)
class _Span:
    timeline_start: float
    source_start: float
    source_end: float
    scale: float = 1.0  # timeline seconds per source second (clock drift, #5589)

    @property
    def timeline_end(self) -> float:
        return self.timeline_at(self.source_end)

    def timeline_at(self, source_s: float) -> float:
        return self.timeline_start + (source_s - self.source_start) * self.scale

    def source_at(self, timeline_s: float) -> float:
        return self.source_start + (timeline_s - self.timeline_start) / self.scale

    def shift_at(self, timeline_s: float) -> float:  # exactly the start shift when unscaled
        tl = self.timeline_start
        return (tl - self.source_start) + (timeline_s - tl) * (1.0 - 1.0 / self.scale)


@dataclass(frozen=True)
class TimelineSourceSpan:
    """A surviving interval with both its timeline and source-media bounds."""

    timeline_start: TimelineSec
    timeline_end: TimelineSec
    source_start: SourceSec
    source_end: SourceSec


@dataclass(frozen=True)
class TimelineClipSpan(TimelineSourceSpan):
    clip: Clip


@dataclass(frozen=True)
class AnchoredTimelineSpan:
    start: TimelineSec
    end: TimelineSec | None


@dataclass(frozen=True)
class _TrackIndex:
    by_timeline: tuple[_Span, ...]  # sorted by timeline_start
    by_source: tuple[_Span, ...]  # sorted by source_start
    timeline_starts: tuple[float, ...]
    source_starts: tuple[float, ...]
    # When spans don't overlap on a given axis, bisect can narrow candidates
    # to a constant-size window; duplicated segments break that guarantee.
    source_monotonic: bool
    timeline_monotonic: bool
    # Running maximum of each sorted axis's span ends: spans before the first one
    # whose running end passes a query's start cannot overlap it, so an index with
    # duplicated segments still narrows candidates to the spans from there on.
    source_end_reach: tuple[float, ...] = ()
    timeline_end_reach: tuple[float, ...] = ()


def _clip_keys(clips: Iterable[Clip]) -> tuple[_ClipKey, ...]:
    """Index keys: one per virtual piece (a clip without ``timing`` is one piece)."""
    return tuple((tl, a, b, c.time_scale) for c in clips for a, b, tl in c.virtual_pieces())


def _is_monotonic(spans: tuple[_Span, ...], *, axis: str) -> bool:
    for prev, cur in itertools.pairwise(spans):
        prev_end = prev.source_end if axis == "source" else prev.timeline_end
        cur_start = cur.source_start if axis == "source" else cur.timeline_start
        if cur_start < prev_end - _EPS:
            return False
    return True


@lru_cache(maxsize=128)
def _build_index(clip_keys: tuple[_ClipKey, ...]) -> _TrackIndex:
    spans = [_Span(tl, ss, se, sc) for tl, ss, se, sc in clip_keys if se > ss + _EPS]
    by_timeline = tuple(sorted(spans, key=lambda s: s.timeline_start))
    by_source = tuple(sorted(spans, key=lambda s: s.source_start))
    return _TrackIndex(
        by_timeline=by_timeline,
        by_source=by_source,
        timeline_starts=tuple(s.timeline_start for s in by_timeline),
        source_starts=tuple(s.source_start for s in by_source),
        source_monotonic=_is_monotonic(by_source, axis="source"),
        timeline_monotonic=_is_monotonic(by_timeline, axis="timeline"),
        source_end_reach=tuple(itertools.accumulate((s.source_end for s in by_source), max)),
        timeline_end_reach=tuple(itertools.accumulate((s.timeline_end for s in by_timeline), max)),
    )


def _candidates_source(idx: _TrackIndex, lo: float, hi: float) -> tuple[_Span, ...]:
    """Spans that could overlap [lo, hi] on the source axis."""
    stop = bisect_right(idx.source_starts, hi + _EPS)
    if not idx.source_monotonic:
        return idx.by_source[bisect_right(idx.source_end_reach, lo - _EPS) : stop]
    start = max(0, bisect_right(idx.source_starts, lo + _EPS) - 1)
    return idx.by_source[start:stop]


def _candidates_timeline(idx: _TrackIndex, lo: float, hi: float) -> tuple[_Span, ...]:
    """Spans that could overlap [lo, hi] on the timeline axis."""
    stop = bisect_right(idx.timeline_starts, hi + _EPS)
    if not idx.timeline_monotonic:
        return idx.by_timeline[bisect_right(idx.timeline_end_reach, lo - _EPS) : stop]
    start = max(0, bisect_right(idx.timeline_starts, lo + _EPS) - 1)
    return idx.by_timeline[start:stop]


def _gap_neighbor_drifts(idx: _TrackIndex, tl_sec: float) -> list[float]:
    """Drift of the reference clip(s) flanking a timeline point with none covering it.

    ``tl_sec`` falls in a reference gap: a track-local punch hole, or before its
    first / past its last clip. With clips on both sides of the gap, both are
    returned so the caller can prefer whichever reads closer to zero (a shared
    cut landing mid-hole shouldn't be mistaken for drift). With a clip on only
    one side, that's the only reference data available.
    """
    prior = bisect_right(idx.timeline_starts, tl_sec) - 1
    return [-s.shift_at(tl_sec) for s in idx.by_timeline[max(prior, 0) : prior + 2]]


def map_timeline_spans_over_clips(
    clips: Sequence[Clip],
    timeline_spans: Sequence[tuple[float, float]],
    *,
    merge_gap: float = _MERGE_EPS,
) -> list[tuple[SourceSec, SourceSec]]:
    """Map timeline spans to source ranges over an explicit clip snapshot.

    Edit operations need this to translate remove windows against the clips as
    they were *before* the cut; :class:`SessionTimeline` always reflects the
    project's current clips.
    """
    keys = _clip_keys(clips)
    if not keys:
        return [(SourceSec(float(s)), SourceSec(float(e))) for s, e in timeline_spans if e > s]
    idx = _build_index(keys)
    out: list[tuple[float, float]] = []
    for tl_start, tl_end in timeline_spans:
        if tl_end <= tl_start:
            continue
        for span in _candidates_timeline(idx, float(tl_start), float(tl_end)):
            ov_start = max(float(tl_start), span.timeline_start)
            ov_end = min(float(tl_end), span.timeline_end)
            if ov_end <= ov_start + _EPS:
                continue
            src_start = span.source_at(ov_start)
            out.append((src_start, src_start + (ov_end - ov_start) / span.scale))
    return [(SourceSec(s), SourceSec(e)) for s, e in merge_intervals(out, gap=merge_gap)]


def clip_timeline_overlap_to_source(
    clip: Clip, tl_start: float, tl_end: float
) -> tuple[float, float] | None:
    """Map a timeline sub-range within one clip to source bounds.

    Edit/render code that works on clip lists (without a full project) should
    call this instead of inlining ``source_start + (tl - timeline_start)``.
    """
    if tl_end <= tl_start + _EPS:
        return None
    spans = map_timeline_spans_over_clips([clip], [(tl_start, tl_end)])
    if not spans:
        return None
    return float(spans[0][0]), float(spans[-1][1])


def clip_timeline_point_to_source(clip: Clip, timeline_sec: float) -> float:
    """Map one timeline second inside a clip to source media time."""
    mapped = clip_timeline_overlap_to_source(clip, timeline_sec, timeline_sec + 1e-6)
    if mapped is None:
        raise CodedValueError(
            f"timeline {timeline_sec}s is outside clip {clip.id!r} "
            f"[{clip.timeline_start}, {clip.timeline_end}). Pick a time inside the clip.",
            code="no_clip_at_time",
        )
    return mapped[0]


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
    prev: _Span | None = None
    for piece in _timeline_pieces(clip):
        if timeline_sec < piece.timeline_start:
            if prev is None:
                return timeline_sec - piece.shift_at(timeline_sec)
            end, start = prev.timeline_end, piece.timeline_start
            near, at = (prev, end) if timeline_sec - end <= start - timeline_sec else (piece, start)
            return at - near.shift_at(at)
        if timeline_sec <= piece.timeline_end:
            return timeline_sec - piece.shift_at(timeline_sec)
        prev = piece
    assert prev is not None
    return timeline_sec - prev.shift_at(timeline_sec)


def _piece_shift_at(pieces: list[_Span], t: float) -> float:
    """Shift (timeline - source) at timeline ``t`` (the nearer piece inside a hole)."""
    return min(pieces, key=lambda p: max(p.timeline_start - t, t - p.timeline_end, 0.0)).shift_at(t)


def _timeline_pieces(clip: Clip) -> list[_Span]:
    """Each stretch a timed clip plays, as an index span."""
    return [_Span(tl, a, b, clip.time_scale) for a, b, tl in clip.virtual_pieces()]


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
    ordered = sorted(clips, key=lambda c: c.timeline_start)
    inside = [
        c
        for c in ordered
        if min(timeline_end, c.timeline_end) - max(timeline_start, c.timeline_start) > _MERGE_EPS
    ]
    if not inside:
        return None
    pre = next(
        (
            clip_source_at_timeline(c, timeline_start)
            for c in ordered
            if c.timeline_start + _MERGE_EPS < timeline_start <= c.timeline_end + _MERGE_EPS
        ),
        clip_source_at_timeline(inside[0], max(timeline_start, inside[0].timeline_start)),
    )
    post = next(
        (
            clip_source_at_timeline(c, timeline_end)
            for c in ordered
            if c.timeline_start - _MERGE_EPS <= timeline_end < c.timeline_end - _MERGE_EPS
        ),
        clip_source_at_timeline(inside[-1], min(timeline_end, inside[-1].timeline_end)),
    )
    return SourceSec(pre), SourceSec(post)


SAME_SOURCE_OVERLAP_TOLERANCE_SEC = 0.05
MIN_SLIP_SEC = 0.01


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
    path = _clip_source_path(project, clip)
    if path is not None:
        return path
    track = next((t for t in project.tracks if t.id == clip.track_id), None)
    if track is not None and track.media and track.media.path:
        return track.media.path
    return f"track:{clip.track_id}"


@dataclass(frozen=True)
class SourceStack:
    """Two overlapping clips that read the same media file."""

    track_ids: tuple[str, str]
    media: str
    clip_ids: tuple[str, str]
    overlap_sec: float


def source_span_on_timeline(clip: Clip, start_s: float, end_s: float) -> list[tuple[float, float]]:
    """Timeline spans a source span covers; a timed clip splits it per piece."""
    if clip.timing is None:
        shift = shift_at(clip, start_s)
        return [(start_s + shift, end_s + shift_at(clip, max(start_s, end_s - _EPS)))]
    spans: list[tuple[float, float]] = []
    for piece in _timeline_pieces(clip):
        lo, hi = max(start_s, piece.source_start), min(end_s, piece.source_end)
        if hi > lo:
            spans.append((piece.timeline_at(lo), piece.timeline_at(hi)))
    return spans


def _hard_mutes_on_timeline(clip: Clip) -> list[tuple[float, float]]:
    hard = [(r.start_s, r.end_s) for r in clip.mute_regions if r.gain_db is None]
    return [span for s, e in hard for span in source_span_on_timeline(clip, s, e)]


def audible_source_duration(clips: Iterable[Clip]) -> float:
    audible = [
        span
        for clip in clips
        for span in subtract_intervals(
            source_span_on_timeline(clip, clip.source_start, clip.source_end),
            _hard_mutes_on_timeline(clip),
        )
    ]
    return sum((end - start for start, end in merge_intervals(audible)), 0.0)


def _audible_overlap_sec(a: Clip, b: Clip, lo: float, hi: float) -> float:
    """Seconds of ``[lo, hi)`` where neither clip mutes its audio."""
    if not (a.mute_regions or b.mute_regions):
        return hi - lo
    muted = [*_hard_mutes_on_timeline(a), *_hard_mutes_on_timeline(b)]
    return sum(end - start for start, end in subtract_intervals([(lo, hi)], muted))


def same_source_timeline_overlaps(
    project: EpisodeProject,
    *,
    clips: Iterable[Clip] | None = None,
    tolerance_sec: float = SAME_SOURCE_OVERLAP_TOLERANCE_SEC,
) -> list[SourceStack]:
    """Clip pairs reading the same media whose timeline spans overlap.

    Flags stacked whole-file copies of a split track (see #520): two clips that would
    play the same audio at the same time. Cross-lane pairs require two dialogue tracks.
    Time either clip mutes does not count, so speaker-split lanes (#1095) flag only
    where two lanes play at once, as ``both`` crosstalk does.
    Stored Restore windows count as potentially audible through automatic mutes.
    This geometric report does not hash recording content, so inactive choices may
    conservatively flag a stack. Full ordinary mutes still exclude their spans.
    Checks ``clips`` (default: every project clip); empty clips are ignored.
    """
    groups: dict[str, list[Clip]] = {}
    clip_order: dict[tuple[str, str], tuple[float, str, str]] = {}
    dialogue_ids = set(dialogue_track_ids(project))
    for clip in project.clips if clips is None else clips:
        if clip.timeline_end <= clip.timeline_start + _EPS:
            continue
        clip_order[(clip.track_id, clip.id)] = (clip.timeline_start, clip.track_id, clip.id)
        groups.setdefault(clip_media_key(project, clip), []).append(clip)

    stacks: list[SourceStack] = []
    for media, members in groups.items():
        ordered = sorted(members, key=lambda c: (c.timeline_start, c.track_id, c.id))
        index = HalfOpenIntervalIndex.build((c.timeline_start, c.timeline_end) for c in ordered)
        for i, a in enumerate(ordered):
            for j in index.overlapping_ordinals(a.timeline_start, a.timeline_end):
                if j <= i:
                    continue
                b = ordered[j]
                if a.track_id != b.track_id and not (
                    a.track_id in dialogue_ids and b.track_id in dialogue_ids
                ):
                    continue
                overlap = _audible_overlap_sec(
                    a, b, b.timeline_start, min(a.timeline_end, b.timeline_end)
                )
                if overlap > tolerance_sec + _EPS:
                    stacks.append(
                        SourceStack(
                            (a.track_id, b.track_id), media, (a.id, b.id), round(overlap, 3)
                        )
                    )
    return sorted(
        stacks,
        key=lambda s: (
            clip_order[(s.track_ids[0], s.clip_ids[0])],
            clip_order[(s.track_ids[1], s.clip_ids[1])],
        ),
    )


def _clips_by_id(clips: Sequence[Clip]) -> dict[str, list[Clip]]:
    """Group clips by id so membership tests compare only clips that can be equal."""
    grouped: dict[str, list[Clip]] = {}
    for clip in clips:
        grouped.setdefault(clip.id, []).append(clip)
    return grouped


def _has_equal_clip(grouped: dict[str, list[Clip]], clip: Clip) -> bool:
    """Whether `clip` equals any grouped clip, exactly as `clip in clips` would."""
    return any(other is clip or other == clip for other in grouped.get(clip.id, ()))


class SessionTimeline(CameraFrameMixin, FrozenLookups):
    """Bidirectional mapping between source media time and session timeline time.

    A track with no clips maps identically (source == timeline), matching how
    ingest treats un-clipped tracks. ``frozen=True`` caches clip lookups
    across threads, for a pass that leaves clips, sources and media as they are.
    """

    def __init__(self, project: EpisodeProject, *, frozen: bool = False) -> None:
        super().__init__(frozen=frozen)
        self._project = project
        self._indexes: dict[str, tuple[tuple[_ClipKey, ...], _TrackIndex | None]] = {}

    @frozen_cached
    def _index(self, track_id: str) -> _TrackIndex | None:
        origin = origin_resolver(self._project)
        keys = _clip_keys(c for c in self._project.clips if origin(c) == track_id)
        track = self._project.track_by_id(track_id)
        if not keys and track is not None and track.timeline_empty:
            return _build_index(())
        with self._lock:
            cached = self._indexes.get(track_id)
        if cached is not None and cached[0] == keys:
            return cached[1]
        index = _build_index(keys) if keys else None
        with self._lock:
            self._indexes[track_id] = (keys, index)
        return index

    @frozen_cached
    def _recording_clips(self, track_id: str) -> tuple[Clip, ...]:
        track = self._project.track_by_id(track_id)
        if track is None or track.media is None or not track.media.path:
            return tuple(c for c in self._project.clips if c.track_id == track_id)
        media = resolve_under_workspace(self._project, track.media.path)
        placements: list[Clip] = []
        resolved: dict[str, Path | ValueError] = {}
        matches: dict[str, bool] = {}
        for clip in self._project.clips:
            if clip.source_id:
                path = _clip_source_path(self._project, clip)
            else:
                lane = self._project.track_by_id(clip.track_id)
                path = lane.media.path if lane and lane.media else None
            if not path:
                continue
            if path not in resolved:
                try:
                    resolved[path] = resolve_under_workspace(self._project, path)
                except ValueError as error:
                    resolved[path] = error
            candidate = resolved[path]
            if isinstance(candidate, ValueError):
                if clip.track_id == track_id:
                    raise candidate
                continue
            if path not in matches:
                matches[path] = same_recording(candidate, media)
            if matches[path]:
                placements.append(clip)
        return tuple(placements)

    @frozen_cached
    def _implicit_recording_lanes(self, track_id: str) -> frozenset[str]:
        track = self._project.track_by_id(track_id)
        if track is None or track.media is None or not track.media.path:
            return frozenset()
        media = resolve_under_workspace(self._project, track.media.path)
        stored_lanes = {clip.track_id for clip in self._project.clips}
        lanes = set()
        for lane in self._project.tracks:
            if (
                lane.id in stored_lanes
                or lane.timeline_empty
                or not (lane.media and lane.media.path)
            ):
                continue
            try:
                candidate = resolve_under_workspace(self._project, lane.media.path)
            except ValueError:
                if lane.id == track_id:
                    raise
                continue
            if same_recording(candidate, media):
                lanes.add(lane.id)
        return frozenset(lanes)

    @frozen_cached
    def _exact_index(self, track_id: str) -> _TrackIndex | None:
        keys = _clip_keys(self._recording_clips(track_id))
        track = self._project.track_by_id(track_id)
        if not keys and track is not None and track.timeline_empty:
            return _build_index(())
        return _build_index(keys) if keys else None

    @frozen_cached
    def lane_clips(self, track_id: str) -> tuple[Clip, ...]:
        """The clips that play ``track_id``'s recording (:func:`clip_plays_lane`)."""
        return tuple(c for c in self._project.clips if clip_plays_lane(self._project, c, track_id))

    @frozen_cached
    def equivalent_source_ids(self, track_id: str, source_id: str | None) -> frozenset[str | None]:
        return self._project.equivalent_source_ids(track_id, source_id)

    @frozen_cached
    def _extents(self) -> HalfOpenIntervalIndex:
        return HalfOpenIntervalIndex.build(
            (c.timeline_start, c.timeline_end) for c in self._project.clips
        )

    def clips_near(self, start: float, end: float) -> Sequence[Clip]:
        """Every clip that overlaps the window, in project order; when not frozen, all clips."""
        clips = self._project.clips
        if not self._frozen:
            return clips
        return [clips[n] for n in sorted(self._extents().overlapping_ordinals(start, end))]

    # --- Point mapping ---

    def source_to_timeline(self, track_id: str, sec: SourceSec) -> TimelineSec | None:
        """Timeline position of a source second, or None if the material was cut."""
        best = self._source_point(self._index(track_id), float(sec))
        return TimelineSec(best) if best is not None else None

    def sources_to_timeline(
        self, track_id: str, secs: Sequence[SourceSec]
    ) -> list[TimelineSec | None]:
        """Batch :meth:`source_to_timeline` against one fresh clip index."""
        idx = self._index(track_id)
        return [
            TimelineSec(best) if (best := self._source_point(idx, float(sec))) is not None else None
            for sec in secs
        ]

    @classmethod
    def _source_point(cls, idx: _TrackIndex | None, sec: float) -> float | None:
        """Earliest timeline position of source ``sec`` (a clip's ``source_end`` counts)."""
        if idx is None:
            return sec
        match = cls._source_point_match(idx, sec)
        return None if match is None else match[0]

    @staticmethod
    def _source_point_match(idx: _TrackIndex, sec: float) -> tuple[float, _Span] | None:
        best: tuple[float, _Span] | None = None
        for span in _candidates_source(idx, sec, sec):
            if span.source_start - _EPS <= sec < span.source_end + _EPS:
                tl = span.timeline_at(sec)
                if best is None or tl < best[0]:
                    best = tl, span
        return best

    def anchor_source_spans(
        self, track_id: str, spans: Sequence[tuple[SourceSec, SourceSec]]
    ) -> list[AnchoredTimelineSpan | None]:
        """Map each start as a source point and keep its end inside the same played piece.

        Missing starts map to None. A mapped point with no positive extent has no end.
        """
        idx = self._index(track_id)
        out: list[AnchoredTimelineSpan | None] = []
        for start, end in spans:
            t_start, t_end = float(start), float(end)
            if idx is not None:
                match = self._source_point_match(idx, start)
                if match is None:
                    out.append(None)
                    continue
                t_start, span = match
                if start >= span.source_start:
                    t_end = span.timeline_at(min(end, span.source_end))
                else:
                    t_end = t_start
            extent = (
                TimelineSec(t_end)
                if math.isfinite(end) and math.isfinite(t_end) and t_end > t_start
                else None
            )
            out.append(AnchoredTimelineSpan(TimelineSec(t_start), extent))
        return out

    def timeline_to_source(self, track_id: str, sec: TimelineSec) -> SourceSec | None:
        """Source position of a timeline second, or None if it falls in a gap."""
        idx = self._index(track_id)
        if idx is None:
            return SourceSec(float(sec))
        for span in _candidates_timeline(idx, float(sec), float(sec)):
            if span.timeline_start - _EPS <= sec < span.timeline_end + _EPS:
                return SourceSec(span.source_at(float(sec)))
        return None

    # --- Range mapping ---

    def map_source_span(
        self, track_id: str, start: SourceSec, end: SourceSec
    ) -> list[tuple[TimelineSec, TimelineSec]]:
        """Timeline intervals covering the surviving parts of a source span.

        A span crossing removed material may map to several intervals; parts
        entirely cut away are omitted. Adjacent results are merged.
        """
        idx = self._index(track_id)
        return self._map_source_span(idx, start, end)

    def map_source_spans(
        self, track_id: str, spans: Sequence[tuple[SourceSec, SourceSec]]
    ) -> list[list[tuple[TimelineSec, TimelineSec]]]:
        """Map a snapshot batch against one fresh clip index."""
        idx = self._index(track_id)
        return [self._map_source_span(idx, start, end) for start, end in spans]

    def source_span_mapper(
        self, track_id: str, *, source_ids: Collection[str | None] | None = None
    ) -> SourceSpanMapper:
        """Map spans against a snapshot of one track or its selected placements."""
        index = (
            self._index(track_id)
            if source_ids is None
            else (self._placements_index(track_id, frozenset(source_ids)) or _build_index(()))
        )
        return partial(self._map_source_span, index)

    def exact_source_span(
        self, track_id: str, start: SourceSec, end: SourceSec
    ) -> tuple[TimelineSec, TimelineSec] | None:
        if end <= start:
            return None
        implicit_lanes = self._implicit_recording_lanes(track_id)
        if implicit_lanes - {track_id} or (implicit_lanes and self._recording_clips(track_id)):
            # Native playback uses a probed extent unavailable to this census.
            return None
        idx = self._exact_index(track_id)
        if idx is None:
            track = self._project.track_by_id(track_id)
            duration = track.media.duration_sec if track and track.media else None
            if (
                track is None
                or track.timeline_empty
                or duration is None
                or not math.isfinite(duration)
                or start < 0
                or end > duration
                or any(c.track_id == track_id for c in self._project.clips)
            ):
                return None
            return TimelineSec(float(start)), TimelineSec(float(end))
        source_cursor, timeline_start, timeline_cursor = float(start), None, None
        for span in _candidates_source(idx, float(start), float(end)):
            lo = max(float(start), span.source_start)
            hi = min(float(end), span.source_end)
            if hi <= lo + _EPS:
                continue
            if abs(lo - source_cursor) > _EPS:
                return None
            tl_start = span.timeline_at(lo)
            if timeline_cursor is not None and abs(tl_start - timeline_cursor) > _EPS:
                return None
            if timeline_start is None:
                timeline_start = tl_start
            source_cursor, timeline_cursor = hi, tl_start + (hi - lo) * span.scale
        if (
            abs(source_cursor - float(end)) > _EPS
            or timeline_start is None
            or timeline_cursor is None
        ):
            return None
        track = self._project.track_by_id(track_id)
        if track is None:
            return None
        path = track.media.path if track.media and track.media.path else f"track:{track_id}"
        media = resolve_under_workspace(self._project, path)
        placement_cursor = timeline_start
        recording_clips = _clips_by_id(self._recording_clips(track_id))
        for clip in sorted(
            (
                c
                for c in self._project.clips
                if c.track_id == track_id or _has_equal_clip(recording_clips, c)
            ),
            key=lambda c: c.timeline_start,
        ):
            lo = max(timeline_start, clip.timeline_start)
            hi = min(timeline_cursor, clip.timeline_end)
            if hi <= lo + _EPS:
                continue
            if not _has_equal_clip(recording_clips, clip):
                return None
            if clip.source_id and _clip_source_path(self._project, clip) is None:
                return None
            if abs(lo - placement_cursor) > _EPS or not same_recording(
                resolve_under_workspace(self._project, clip_media_key(self._project, clip)), media
            ):
                return None
            source_at_lo = clip_source_at_timeline(clip, lo)
            if abs(source_at_lo - (float(start) + (lo - timeline_start))) > _EPS:
                return None
            placement_cursor = hi
        if abs(placement_cursor - timeline_cursor) > _EPS:
            return None
        return TimelineSec(timeline_start), TimelineSec(timeline_cursor)

    def exact_timeline_source_span(
        self, track_id: str, start: TimelineSec, end: TimelineSec, *, on_origin_lane: bool = False
    ) -> tuple[SourceSec, SourceSec] | None:
        """Origin source covering the entire window exactly once, in playback order."""
        idx = self._exact_index(track_id)
        if idx is None:
            source = SourceSec(float(start)), SourceSec(float(end))
        else:
            spans = sorted(
                _candidates_timeline(idx, float(start), float(end)), key=lambda s: s.timeline_start
            )
            cursor = float(start)
            source_start: float | None = None
            source_end: float | None = None
            for span in spans:
                lo, hi = max(float(start), span.timeline_start), min(float(end), span.timeline_end)
                if hi <= lo + _EPS:
                    continue
                if abs(lo - cursor) > _EPS:
                    return None
                at_lo = span.source_at(lo)
                if source_end is not None and abs(at_lo - source_end) > _EPS:
                    return None
                if source_start is None:
                    source_start = at_lo
                source_end = at_lo + (hi - lo) / span.scale
                cursor = hi
            if source_start is None or source_end is None or abs(cursor - float(end)) > _EPS:
                return None
            source = SourceSec(source_start), SourceSec(source_end)
        mapped = self.exact_source_span(track_id, *source)
        if (
            mapped is None
            or abs(float(mapped[0]) - float(start)) > _EPS
            or abs(float(mapped[1]) - float(end)) > _EPS
        ):
            return None
        if on_origin_lane and any(
            clip.track_id != track_id
            and clip.timeline_start < end - _EPS
            and clip.timeline_end > start + _EPS
            for clip in self._recording_clips(track_id)
        ):
            return None
        return source

    def map_selected_source_span(
        self, track_id: str, source_id: str | None, start: SourceSec, end: SourceSec
    ) -> list[tuple[TimelineSec, TimelineSec]]:
        """Map one recording's source clock only through its selected placements."""
        return self.map_selected_source_spans(track_id, source_id, [(start, end)])[0]

    def map_selected_source_spans(
        self, track_id: str, source_id: str | None, spans: Sequence[tuple[SourceSec, SourceSec]]
    ) -> list[list[tuple[TimelineSec, TimelineSec]]]:
        """Map a recording's word batch against one selected-placement index."""
        index = self._selected_index(track_id, source_id)
        return (
            [[] for _ in spans]
            if index is None
            else [self._map_source_span(index, s, e) for s, e in spans]
        )

    @frozen_cached
    def _selected_index(self, track_id: str, source_id: str | None) -> _TrackIndex | None:
        keys = _clip_keys(
            c for c in self._project.clips if c.track_id == track_id and c.source_id == source_id
        )
        return _build_index(keys) if keys else None

    @frozen_cached
    def _placements_index(
        self, track_id: str, source_ids: frozenset[str | None]
    ) -> _TrackIndex | None:
        """Clips that play ``track_id``'s media (as :meth:`_index` does) under ``source_ids``.

        A clip moved to another lane keeps playing its origin lane's recording.
        """
        keys = _clip_keys(
            c
            for c in self._project.clips
            if c.source_id in source_ids and clip_plays_lane(self._project, c, track_id)
        )
        return _build_index(keys) if keys else None

    def map_placements_source_span(
        self,
        track_id: str,
        source_ids: Collection[str | None],
        start: SourceSec,
        end: SourceSec,
    ) -> list[tuple[TimelineSec, TimelineSec]]:
        """Map one recording's source span through the clips naming any of ``source_ids``.

        One recording can be placed under several ``source_id`` spellings (implicit
        primary media and an explicit source of the same file).
        """
        index = self._placements_index(track_id, frozenset(source_ids))
        return self._map_source_span(index, start, end) if index is not None else []

    def map_placements_word_spans(
        self,
        track_id: str,
        source_ids: Collection[str | None],
        words: Sequence[tuple[float, float]],
    ) -> list[list[tuple[TimelineSec, TimelineSec]]]:
        """Map words through the clips naming any of ``source_ids``."""
        index = self._placements_index(track_id, frozenset(source_ids))
        return [[] for _ in words] if index is None else self._map_word_spans(index, words)

    def map_word_spans(
        self, track_id: str, words: Sequence[tuple[float, float]]
    ) -> list[list[tuple[TimelineSec, TimelineSec]]]:
        """Timeline intervals for ASR words given as ``(start, end)`` source seconds.

        Words map by ``word_source_span``. A zero-length word (``end <= start``) whose
        forward 1 ms pad misses because a kept clip ends exactly at ``start`` (a cut that
        begins at the word) maps as the 1 ms before ``start`` when that point survives,
        so a boundary word is not reported unmapped (#621). Shared by export/doctor
        timebase QC and the GUI word views.
        """
        return self._map_word_spans(self._index(track_id), words)

    def map_selected_word_spans(
        self, track_id: str, source_id: str | None, words: Sequence[tuple[float, float]]
    ) -> list[list[tuple[TimelineSec, TimelineSec]]]:
        """Map words only through placements of the selected recording."""
        index = self._selected_index(track_id, source_id)
        return [[] for _ in words] if index is None else self._map_word_spans(index, words)

    @classmethod
    def _map_word_spans(
        cls, idx: _TrackIndex | None, words: Sequence[tuple[float, float]]
    ) -> list[list[tuple[TimelineSec, TimelineSec]]]:
        out: list[list[tuple[TimelineSec, TimelineSec]]] = []
        for start, end in words:
            src_start, src_end = word_source_span(start, end)
            mapped = cls._map_source_span(idx, src_start, src_end)
            if not mapped and end <= start and cls._source_point(idx, float(src_start)) is not None:
                mapped = cls._map_source_span(
                    idx, SourceSec(float(src_start) - ZERO_LENGTH_WORD_PAD_SEC), src_start
                )
            out.append(mapped)
        return out

    @staticmethod
    def _map_source_span(
        idx: _TrackIndex | None, start: SourceSec, end: SourceSec
    ) -> list[tuple[TimelineSec, TimelineSec]]:
        s0, e0 = float(start), float(end)
        if e0 <= s0:
            return []
        if idx is None:
            return [(TimelineSec(s0), TimelineSec(e0))]
        out: list[tuple[float, float]] = []
        for span in _candidates_source(idx, s0, e0):
            ov_start = s0 if s0 >= span.source_start else span.source_start
            ov_end = e0 if e0 <= span.source_end else span.source_end
            if ov_end > ov_start + _EPS:
                tl_start = span.timeline_at(ov_start)
                out.append((tl_start, tl_start + (ov_end - ov_start) * span.scale))
        if len(out) <= 1:
            return [(TimelineSec(s), TimelineSec(e)) for s, e in out]
        return [(TimelineSec(s), TimelineSec(e)) for s, e in merge_intervals(out, gap=_MERGE_EPS)]

    def map_timeline_span(
        self, track_id: str, start: TimelineSec, end: TimelineSec
    ) -> list[tuple[SourceSec, SourceSec]]:
        """Source intervals backing a timeline span (gaps omitted, merged)."""
        source_spans = [
            (float(s.source_start), float(s.source_end))
            for s in self.map_timeline_spans(track_id, start, end)
        ]
        return [
            (SourceSec(s), SourceSec(e)) for s, e in merge_intervals(source_spans, gap=_MERGE_EPS)
        ]

    def map_timeline_spans(
        self, track_id: str, start: TimelineSec, end: TimelineSec
    ) -> list[TimelineSourceSpan]:
        """Surviving timeline intervals with their corresponding source bounds.

        Unlike :meth:`map_timeline_span`, this preserves each clip placement and
        its paired timeline offsets. Track-local gaps are omitted.
        """
        if end <= start:
            return []
        idx = self._index(track_id)
        if idx is None:
            return [TimelineSourceSpan(start, end, SourceSec(float(start)), SourceSec(float(end)))]
        out: list[TimelineSourceSpan] = []
        for span in _candidates_timeline(idx, float(start), float(end)):
            ov_start, ov_end = (
                max(float(start), span.timeline_start),
                min(float(end), span.timeline_end),
            )
            if ov_end <= ov_start + _EPS:
                continue
            out.append(
                TimelineSourceSpan(
                    TimelineSec(ov_start),
                    TimelineSec(ov_end),
                    SourceSec(src_start := span.source_at(ov_start)),
                    SourceSec(src_start + (ov_end - ov_start) / span.scale),
                )
            )
        return out

    def lane_clip_spans(self, track_id: str) -> list[TimelineClipSpan]:
        """Clip placements on the current lane, retaining selected media identity."""
        return [
            TimelineClipSpan(
                TimelineSec(tl_a),
                TimelineSec(tl_a + (src_b - src_a) * clip.time_scale),
                SourceSec(src_a),
                SourceSec(src_b),
                clip,
            )
            for clip in self._project.clips
            if clip.track_id == track_id
            for src_a, src_b, tl_a in clip.virtual_pieces()
        ]

    def origin_placement_lanes(
        self, origin_track_id: str, start: TimelineSec, end: TimelineSec
    ) -> frozenset[str]:
        """Lanes playing this origin in the window, including proven implicit media."""
        if end <= start:
            return frozenset()
        lanes = {
            clip.track_id
            for clip in self._recording_clips(origin_track_id)
            if min(float(end), clip.timeline_end) > max(float(start), clip.timeline_start) + _EPS
        }
        if float(end) > max(float(start), 0.0) + _EPS:
            lanes.update(self._implicit_recording_lanes(origin_track_id))
        return frozenset(lanes)

    def source_to_timeline_clamped(self, track_id: str, sec: SourceSec) -> TimelineSec:
        """Best-effort point mapping for boundary math.

        Cut-away points clamp to the nearest surviving edge: beyond the last
        clip -> timeline end; inside a removed gap -> the timeline join where
        that gap was closed.
        """
        mapped = self.source_to_timeline(track_id, sec)
        if mapped is not None:
            return mapped
        idx = self._index(track_id)
        if idx is None or not idx.by_source:
            return TimelineSec(float(sec))
        last = idx.by_source[-1]
        if float(sec) >= last.source_end:
            return TimelineSec(last.timeline_end)
        for span in idx.by_source:
            if span.source_start > float(sec):
                return TimelineSec(span.timeline_start)
        return TimelineSec(last.timeline_end)

    # --- Transcript projection ---

    def word_intervals_timeline(
        self,
        track_id: str,
        tl_start: TimelineSec,
        tl_end: TimelineSec,
        *,
        include_suppressed: bool = False,
        merge_gap_sec: float = DEFAULT_MERGE_GAP_SEC,
    ) -> list[tuple[TimelineSec, TimelineSec]]:
        """Timeline spans of transcript words within a timeline window, merged.

        Words are stored in source coordinates; each is projected through the
        clip map before window clamping, so results line up with rendered
        stems even after ripple deletes compress the timeline.
        """
        tr = self._project.transcript_for_track(track_id)
        if not tr or tl_end <= tl_start:
            return []
        spans = self.map_source_spans(
            track_id,
            [
                (SourceSec(w.start), SourceSec(w.end))
                for w in tr.words
                if include_suppressed or not w.suppressed
            ],
        )
        raw = [
            (cs, ce)
            for mapped in spans
            for s, e in mapped
            if (ce := min(float(e), float(tl_end))) > (cs := max(float(s), float(tl_start))) + _EPS
        ]
        return [
            (TimelineSec(s), TimelineSec(e)) for s, e in merge_intervals(raw, gap=merge_gap_sec)
        ]

    def timeline_extent(self, track_id: str) -> tuple[TimelineSec, SourceSec] | None:
        """(timeline end, source end at that point) of the last placed clip."""
        idx = self._index(track_id)
        if idx is None or not idx.by_timeline:
            return None
        last = max(idx.by_timeline, key=lambda s: s.timeline_end)
        return TimelineSec(last.timeline_end), SourceSec(last.source_end)

    # --- Diagnostics ---

    def is_identity(self, track_id: str) -> bool:
        """True when source and timeline clocks coincide for this track."""
        idx = self._index(track_id)
        return idx is None or all(
            abs(clip_source_to_timeline_shift(s)) <= _EPS for s in idx.by_timeline
        )

    def max_drift(self, track_id: str) -> float:
        """Largest absolute source-vs-timeline offset across the track's clips."""
        idx = self._index(track_id)
        if idx is None:
            return 0.0
        return max((abs(clip_source_to_timeline_shift(s)) for s in idx.by_timeline), default=0.0)

    def clip_relative_drift(self, clip: Clip, reference_track_id: str) -> float:
        """Signed drift(clip) - drift(reference) with the largest magnitude over the clip.

        The clip's timeline span is split at the reference's span boundaries and each
        piece at least ``_REL_DRIFT_MIN_PIECE_SEC`` long is sampled at its midpoint, so
        an offset region anywhere inside the clip is seen, while a sliver left by per-lane
        cut snapping is not. Ripple cuts shift every track alike and cancel out.

        A piece whose midpoint falls where the reference track itself has no clip
        (its own track-local punch hole, or before its first / past its last clip)
        is scored against whichever flanking reference clip reads closer to zero
        (:func:`_gap_neighbor_drifts`), so a shared cut that lands mid-hole isn't
        mistaken for drift while a clip that's genuinely offset on both sides of
        the hole still is.
        """
        start, end = float(clip.timeline_start), float(clip.timeline_end)
        own_pieces = _timeline_pieces(clip) if clip.timing is not None else []
        own_constant = 0.0 if own_pieces else -clip_source_to_timeline_shift(clip)
        edges = {start, end}
        edges.update(
            b for p in own_pieces for b in (p.timeline_start, p.timeline_end) if start < b < end
        )
        ref_idx = self._index(reference_track_id)
        if ref_idx is not None:
            edges.update(
                b
                for span in _candidates_timeline(ref_idx, start, end)
                for b in (span.timeline_start, span.timeline_end)
                if start < b < end
            )
        pieces = [
            (a, b)
            for a, b in itertools.pairwise(sorted(edges))
            if b - a >= _REL_DRIFT_MIN_PIECE_SEC
        ] or [(start, end)]
        worst = 0.0
        for a, b in pieces:
            mid = TimelineSec((a + b) / 2.0)
            own = -_piece_shift_at(own_pieces, mid) if own_pieces else own_constant
            ref_src = self.timeline_to_source(reference_track_id, mid)
            cands = (
                [float(ref_src) - float(mid)]
                if ref_src is not None
                else (_gap_neighbor_drifts(ref_idx, float(mid)) if ref_idx is not None else [])
            )
            if cands and abs(rel := min((own - d for d in cands), key=abs)) > abs(worst):
                worst = rel
        return worst


_DRIFT_WARN_SEC = 1.0


def timebase_qc_report(project: EpisodeProject) -> dict[str, Any]:
    """Per-track drift, unmapped transcript words and stacked clips for export/doctor QC.

    Source/timeline drift after cuts is expected on edited episodes - reported as
    ``warnings``, not a ship-blocker. Zero-length ASR words (``end <= start``, common in
    Whisper output) map by ``SessionTimeline.map_word_spans`` (1 ms pad; a word at a kept
    clip's source end maps onto that clip); ones that land on the timeline are
    counted as ``zero_length_words`` with a warning (ASR timing flag, #621). Words that
    end more than ``_INVERTED_WORD_TOL_SEC`` before they start are ``inverted_words``, a
    hard issue (corrupt timing). Unmapped transcript words (wrong clock or cut-away) and
    same-source timeline stacks (stacked copies play twice, see #520) remain hard
    ``issues``.
    """
    st = SessionTimeline(project)
    tracks: dict[str, dict[str, float | int]] = {}
    issues: list[str] = []
    warnings: list[str] = []
    track_ids = {c.track_id for c in project.clips} | {tr.track_id for tr in project.transcripts}

    for track_id in sorted(track_ids):
        drift = st.max_drift(track_id)
        tracks[track_id] = {"max_drift_sec": drift}
        if drift > _DRIFT_WARN_SEC:
            warnings.append(
                f"Track {track_id!r} has {drift:.1f}s source/timeline drift "
                "(compressed timeline - ensure consumers use SessionTimeline)"
            )

    for tr in project.transcripts:
        words = [w for w in tr.words if not w.suppressed]
        inverted = sum(1 for w in words if w.end < w.start - _INVERTED_WORD_TOL_SEC)
        timed = [w for w in words if w.end >= w.start - _INVERTED_WORD_TOL_SEC]
        mapped = st.map_word_spans(tr.track_id, [(w.start, w.end) for w in timed])
        unmapped = sum(1 for m in mapped if not m)
        zero_length = sum(1 for w, m in zip(timed, mapped, strict=True) if m and w.end <= w.start)
        tinfo = tracks.setdefault(tr.track_id, {"max_drift_sec": st.max_drift(tr.track_id)})
        if zero_length:
            tinfo["zero_length_words"] = zero_length
            warnings.append(
                f"Track {tr.track_id!r}: {zero_length} transcript word(s) have zero ASR "
                "duration (end <= start); mapped as 1 ms spans - an ASR timing flag, not unmapped"
            )
        if inverted:
            tinfo["inverted_words"] = inverted
            issues.append(
                f"Track {tr.track_id!r}: {inverted} transcript word(s) end more than "
                f"{_INVERTED_WORD_TOL_SEC:g}s before they start (corrupt word timing)"
            )
        if unmapped:
            tinfo["unmapped_words"] = unmapped
            issues.append(
                f"Track {tr.track_id!r}: {unmapped} transcript word(s) fall outside "
                "clip source ranges (may be cut away or stored in wrong clock)"
            )

    stacks = same_source_timeline_overlaps(project)
    for stack in stacks:
        for track_id in set(stack.track_ids):
            tinfo = tracks.setdefault(track_id, {"max_drift_sec": st.max_drift(track_id)})
            tinfo["stacked_clips"] = int(tinfo.get("stacked_clips", 0)) + 1
        a, b = stack.clip_ids
        issues.append(
            f"Tracks {stack.track_ids!r}: clips {a!r} and {b!r} overlap "
            f"{stack.overlap_sec:.2f}s "
            "on the timeline while reading the same source (stacked copies play twice)"
        )

    return {
        "tracks": tracks,
        "warnings": warnings,
        "issues": issues,
        "ok": not issues,
        "stacked_clips": [asdict(s) for s in stacks],
    }

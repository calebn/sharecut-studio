from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from itertools import pairwise
from typing import Any

from podcast_mcp.edits.join_splice_dsp import is_room_tone_pad_clip
from podcast_mcp.engines.room_tone_pads import logged_pad_spans
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import Clip, EditDecision, EditDecisionType, EpisodeProject
from podcast_mcp.util.intervals import merge_intervals, subtract_intervals
from podcast_mcp.util.timebase import SourceSec, TimelineSec

_EPS = 1e-6
_NOTHING_LEFT_SEC = 0.05
"""Remains of a cut's own edges, too short to be what a second cut asks for."""

SpanMapper = Callable[[float, float], list[tuple[TimelineSec, TimelineSec]]]


def placement_span_mapper(
    project: EpisodeProject, track_id: str, source_id: str | None
) -> SpanMapper:
    source_ids = project.equivalent_source_ids(track_id, source_id)
    lane_clips = SessionTimeline(project).lane_clips(track_id)
    on_placements = any(c.source_id in source_ids for c in lane_clips)
    on_default_source = None in source_ids and not lane_clips

    def map_spans(start: float, end: float) -> list[tuple[TimelineSec, TimelineSec]]:
        timeline = SessionTimeline(project)
        if on_placements:
            return timeline.map_placements_source_span(
                track_id, source_ids, SourceSec(start), SourceSec(end)
            )
        if on_default_source:
            return timeline.map_source_span(track_id, SourceSec(start), SourceSec(end))
        return []

    return map_spans


def plays_whole(
    project: EpisodeProject,
    track_id: str,
    source_id: str | None,
    source: tuple[float, float],
    played: tuple[TimelineSec, TimelineSec],
    *,
    timeline: SessionTimeline | None = None,
) -> bool:
    """Whether ``played``, where ``source`` maps to, holds all of it.

    A clip whose clock was corrected plays its recording a little longer or shorter. A caller
    that asks for many cuts passes its frozen ``timeline``, which looks the clips up once.
    """
    start, end = source
    if abs(float(played[1] - played[0]) - (end - start)) <= 1e-6:
        return True
    names = project.equivalent_source_ids(track_id, source_id)
    # A split inside the span leaves both pieces the same clock.
    scales = {
        clip.time_scale
        for clip in (timeline or SessionTimeline(project)).lane_clips(track_id)
        if clip.source_id in names and clip.source_start < end and start < clip.source_end
    }
    scale = scales.pop() if len(scales) == 1 else 1.0
    return abs(float(played[1] - played[0]) - (end - start) * scale) <= 1e-6


def whole_span(
    project: EpisodeProject,
    track_id: str,
    source_id: str | None,
    source: tuple[float, float],
    spans: list[tuple[TimelineSec, TimelineSec]],
    *,
    timeline: SessionTimeline | None = None,
) -> tuple[TimelineSec, TimelineSec] | None:
    """The one place where all of ``source``, which maps to ``spans``, plays."""
    whole = len(spans) == 1 and plays_whole(
        project, track_id, source_id, source, spans[0], timeline=timeline
    )
    return spans[0] if whole else None


def played_span(
    project: EpisodeProject,
    track_id: str,
    source_id: str | None,
    source: tuple[float, float],
    spans: list[tuple[TimelineSec, TimelineSec]],
    *,
    timeline: SessionTimeline | None = None,
) -> tuple[TimelineSec, TimelineSec] | None:
    """:func:`whole_span`, or the place of what earlier cuts left of ``source``."""
    return whole_span(
        project, track_id, source_id, source, spans, timeline=timeline
    ) or span_around_cuts(project, track_id, source_id, source, timeline=timeline)


def span_around_cuts(
    project: EpisodeProject,
    track_id: str,
    source_id: str | None,
    source: tuple[float, float],
    *,
    timeline: SessionTimeline | None = None,
) -> tuple[TimelineSec, TimelineSec] | None:
    """Where what earlier cuts left of ``source`` plays, from its first piece to its last.

    None unless the pieces play in order on one lane, with only what those cuts left between
    them: a gap or its room tone. Pieces that were moved apart or reordered have no such span.
    """
    st = timeline or SessionTimeline(project)
    names = st.equivalent_source_ids(track_id, source_id)
    pads = logged_pad_spans(project, track_id)

    def is_tone(clip: Clip) -> bool:
        return is_room_tone_pad_clip(clip, track_id, pad_spans=pads)

    tones = [clip for clip in st.lane_clips(track_id) if is_tone(clip)]
    kept = sorted(
        (
            clip
            for clip in st.lane_clips(track_id)
            if clip.source_id in names
            and min(clip.source_end, source[1]) > max(clip.source_start, source[0]) + _EPS
            and not is_tone(clip)
        ),
        key=lambda clip: clip.timeline_start,
    )
    if len({clip.track_id for clip in kept}) != 1:
        return None
    first, last = kept[0], kept[-1]
    start = first.source_to_timeline(max(first.source_start, source[0]))
    end = last.source_to_timeline(min(last.source_end, source[1]))
    if start is None or end is None:
        return None
    gaps: list[tuple[float, float]] = []
    for left, right in pairwise(kept):
        cut = (right.source_start - left.source_end) * left.time_scale
        gap = right.timeline_start - left.timeline_end
        if cut < -_EPS or gap < -_EPS:
            return None
        # Closed up to the pad, or still open: any other gap is a beat that someone left there.
        pad = max(
            _pad_left_by_cuts(project, track_id, left.source_end, right.source_start),
            _overlap_sec(tones, left.timeline_end, right.timeline_start),
        )
        if gap > pad + _EPS and abs(gap - cut) > _EPS:
            return None
        gaps.append((left.timeline_end, right.timeline_start))
    if end - start - sum(b - a for a, b in gaps) < _NOTHING_LEFT_SEC:
        return None
    ours = {clip.id for clip in kept}
    for clip in st.clips_near(start, end):
        if (
            clip.id in ours
            or clip.timeline_end <= start + _EPS
            or clip.timeline_start >= end - _EPS
        ):
            continue
        on_lane = clip.track_id in (first.track_id, track_id)
        in_gap = any(
            clip.timeline_start >= a - _EPS and clip.timeline_end <= b + _EPS for a, b in gaps
        )
        if (on_lane or in_gap) and not is_room_tone_pad_clip(
            clip, clip.track_id, pad_spans=logged_pad_spans(project, clip.track_id)
        ):
            return None
    return TimelineSec(start), TimelineSec(end)


def _overlap_sec(clips: Iterable[Clip], start: float, end: float) -> float:
    return sum(
        max(0.0, min(clip.timeline_end, end) - max(clip.timeline_start, start)) for clip in clips
    )


def _pad_left_by_cuts(project: EpisodeProject, track_id: str, start: float, end: float) -> float:
    """The room tone that cuts between two source seconds put in their place.

    A cut that took an earlier one took the pad of that with it.
    """
    pad = 0.0
    later: list[tuple[float, float]] = []
    for record in reversed(project.editorial.edit_log):
        if track_id not in record.track_ids:
            continue
        cut_start, cut_end = record.source_start, record.source_end
        if cut_start is None or cut_end is None:
            continue
        if cut_start < start - _EPS or cut_end > end + _EPS:
            continue
        if not any(a - _EPS <= cut_start and cut_end <= b + _EPS for a, b in later):
            pad += float(record.params.get("replace_gap_sec") or 0.0)
        later.append((cut_start, cut_end))
    return pad


@dataclass(frozen=True, slots=True)
class _PendingPadEntry:
    edit_id: str
    track_id: str
    start: float
    end: float
    mapped: tuple[tuple[float, float], ...]
    min_tl: float
    max_tl: float
    all_positive: bool


class PendingPadBase:
    """Pre-indexed pending source-remove/mute decisions for repeated :func:`pending_pad_source_spans` queries."""

    def __init__(self, project: EpisodeProject) -> None:
        self.decisions_count = len(project.edit_decisions)
        grouped: dict[str, list[EditDecision]] = {}
        source_ids: dict[str, set[str | None]] = {}
        for other in project.edit_decisions:
            if (
                other.applied
                or other.exact_range is not None
                or other.track_id is None
                or other.type not in (EditDecisionType.REMOVE, EditDecisionType.MUTE)
            ):
                continue
            grouped.setdefault(other.track_id, []).append(other)
            source_ids.setdefault(other.track_id, set()).add(other.source_id)
        self.candidates_by_track = {tid: tuple(items) for tid, items in grouped.items()}
        self.source_ids_by_track = {tid: tuple(sids) for tid, sids in source_ids.items()}
        self._cache: dict[
            tuple[str, tuple[Any, ...] | None, frozenset[str | None]],
            tuple[_PendingPadEntry, ...],
        ] = {}

    def entries_for_track(
        self,
        project: EpisodeProject,
        timeline: SessionTimeline,
        track_id: str,
    ) -> tuple[_PendingPadEntry, ...]:
        qualifying = frozenset(
            sid
            for sid in self.source_ids_by_track[track_id]
            if None in project.equivalent_source_ids(track_id, sid)
        )
        if not qualifying:
            return ()
        key = (track_id, timeline.source_index_key(track_id), qualifying)
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        built: list[_PendingPadEntry] = []
        for other in self.candidates_by_track[track_id]:
            if other.source_id not in qualifying:
                continue
            mapped = timeline.map_source_span(
                track_id, SourceSec(other.start), SourceSec(other.end)
            )
            if not mapped:
                continue
            floats = tuple((float(s), float(e)) for s, e in mapped)
            built.append(
                _PendingPadEntry(
                    edit_id=other.id,
                    track_id=track_id,
                    start=other.start,
                    end=other.end,
                    mapped=floats,
                    min_tl=min(a for a, _ in floats),
                    max_tl=max(b for _, b in floats),
                    all_positive=all(b > a for a, b in floats),
                )
            )
        result = tuple(built)
        self._cache[key] = result
        return result


_ACTIVE_PENDING_PAD_BASE: ContextVar[PendingPadBase | None] = ContextVar(
    "_ACTIVE_PENDING_PAD_BASE", default=None
)


@contextmanager
def scoped_pending_pad_base(project: EpisodeProject) -> Iterator[PendingPadBase]:
    """Share pending-pad source-span indexing across a read-only pass over ``project.edit_decisions``."""
    base = PendingPadBase(project)
    token = _ACTIVE_PENDING_PAD_BASE.set(base)
    try:
        yield base
    finally:
        _ACTIVE_PENDING_PAD_BASE.reset(token)


def _merge_removed_bounds(
    removed_timeline_spans: Sequence[tuple[float, float]],
) -> tuple[list[tuple[float, float]], float, float] | None:
    merged = merge_intervals((s, e) for s, e in removed_timeline_spans if e > s)
    if not merged:
        return None
    return merged, merged[0][0], merged[-1][1]


def pending_pad_source_spans_for(
    project: EpisodeProject,
    besides: EditDecision,
    *,
    timeline: SessionTimeline | None = None,
    removed_timeline_spans: Sequence[tuple[float, float]] = (),
    rippled_tracks: Collection[str] = (),
    gone: Collection[str] = (),
) -> dict[str, list[tuple[float, float]]]:
    """Per track, the source that pending cuts other than ``besides`` and the ``gone`` still play."""
    st = timeline or SessionTimeline(project, frozen=True)
    removed_info = (
        _merge_removed_bounds(removed_timeline_spans)
        if timeline is not None and removed_timeline_spans and rippled_tracks
        else None
    )
    gone_set = gone if isinstance(gone, set | frozenset) else frozenset(gone)
    base = _ACTIVE_PENDING_PAD_BASE.get()
    if base is not None and len(project.edit_decisions) == base.decisions_count:
        spans: dict[str, list[tuple[float, float]]] = {}
        for tid in base.candidates_by_track:
            track_check = removed_info if tid in rippled_tracks else None
            track_spans: list[tuple[float, float]] = []
            for entry in base.entries_for_track(project, st, tid):
                if entry.edit_id == besides.id or (gone_set and entry.edit_id in gone_set):
                    continue
                if track_check is not None:
                    merged_removes, r_min, r_max = track_check
                    if (
                        not entry.all_positive or (r_min <= entry.min_tl and entry.max_tl <= r_max)
                    ) and not subtract_intervals(list(entry.mapped), merged_removes):
                        continue
                track_spans.append((entry.start, entry.end))
            if track_spans:
                spans[tid] = track_spans
        return spans

    spans = {}
    equiv_cache: dict[tuple[str, str | None], bool] = {}
    for other in project.edit_decisions:
        if (
            other.id == besides.id
            or other.id in gone_set
            or other.applied
            or other.exact_range is not None
            or other.track_id is None
            or other.type not in (EditDecisionType.REMOVE, EditDecisionType.MUTE)
        ):
            continue
        equiv_key = (other.track_id, other.source_id)
        has_none = equiv_cache.get(equiv_key)
        if has_none is None:
            has_none = None in project.equivalent_source_ids(other.track_id, other.source_id)
            equiv_cache[equiv_key] = has_none
        if not has_none:
            continue
        mapped = st.map_source_span(other.track_id, SourceSec(other.start), SourceSec(other.end))
        if not mapped:
            continue
        if removed_info is not None and other.track_id in rippled_tracks:
            merged_removes, r_min, r_max = removed_info
            floats = [(float(s), float(e)) for s, e in mapped]
            all_pos = all(b > a for a, b in floats)
            if (
                not all_pos
                or (r_min <= min(a for a, _ in floats) and max(b for _, b in floats) <= r_max)
            ) and not subtract_intervals(floats, merged_removes):
                continue
        spans.setdefault(other.track_id, []).append((other.start, other.end))
    return spans

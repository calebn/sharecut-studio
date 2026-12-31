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
from dataclasses import dataclass
from functools import lru_cache

from podcast_mcp.engines.camera_frame import CameraFrameMixin
from podcast_mcp.engines.clip_origin import (
    ClipOrigin,
    LanePlayer,
    group_clips_by_origin,
    group_clips_by_playing_lane,
    lane_player,
    origin_resolver,
)
from podcast_mcp.engines.frozen_lookup import FrozenLookups, frozen_cached
from podcast_mcp.engines.session_timeline_clips import (
    _EPS,
    _MERGE_EPS,
    DEFAULT_MERGE_GAP_SEC,
    MIN_SLIP_SEC,
    ZERO_LENGTH_WORD_PAD_SEC,
    AnchoredTimelineSpan,
    SourcePlacement,
    SourceSpanCursor,
    _clip_path,
    audible_source_duration,
    clip_media_key,
    clip_source_at_timeline,
    clip_source_to_timeline_shift,
    hard_mutes_on_timeline,
    recording_clips_for_track,
    seam_source_clocks_over_clips,
    shift_at,
    slip_clip_to_shift,
    source_span_on_timeline,
    word_source_span,
)
from podcast_mcp.engines.session_timeline_queries import (
    _REL_DRIFT_MIN_PIECE_SEC,
    SessionTimelineQueriesMixin,
    _clips_by_id,
    _gap_neighbor_drifts,
    _has_equal_clip,
)
from podcast_mcp.models import Clip, EpisodeProject
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.intervals import HalfOpenIntervalIndex, merge_intervals
from podcast_mcp.util.media_identity import same_recording
from podcast_mcp.util.timebase import SourceSec, TimelineSec
from podcast_mcp.util.workspace_paths import resolve_under_workspace

_ClipKey = tuple[float, float, float, float]  # (timeline_start, source_start, source_end, scale)
_DEFAULT_LANE_PLAYER = lane_player
SourceSpanMapper = Callable[[SourceSec, SourceSec], list[tuple[TimelineSec, TimelineSec]]]

__all__ = [
    "DEFAULT_MERGE_GAP_SEC",
    "MIN_SLIP_SEC",
    "ZERO_LENGTH_WORD_PAD_SEC",
    "_REL_DRIFT_MIN_PIECE_SEC",
    "AnchoredTimelineSpan",
    "SessionTimeline",
    "SourcePlacement",
    "SourceSpanMapper",
    "TimelineClipSpan",
    "TimelineSourceSpan",
    "_Span",
    "_TrackIndex",
    "_build_index",
    "_candidates_source",
    "_candidates_timeline",
    "_clip_keys",
    "_clip_path",
    "_clips_by_id",
    "_gap_neighbor_drifts",
    "_has_equal_clip",
    "_is_monotonic",
    "audible_source_duration",
    "clip_media_key",
    "clip_source_at_timeline",
    "clip_source_to_timeline_shift",
    "clip_timeline_overlap_to_source",
    "clip_timeline_point_to_source",
    "hard_mutes_on_timeline",
    "lane_player",
    "map_timeline_spans_over_clips",
    "origin_resolver",
    "seam_source_clocks_over_clips",
    "shift_at",
    "slip_clip_to_shift",
    "source_span_on_timeline",
    "word_source_span",
]


@dataclass(frozen=True, slots=True)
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

    def timeline_at(self, source_s: float) -> float:
        """Where the interval plays a second of its source."""
        scale = (self.timeline_end - self.timeline_start) / (self.source_end - self.source_start)
        return self.timeline_start + (source_s - self.source_start) * scale


@dataclass(frozen=True)
class TimelineClipSpan(TimelineSourceSpan):
    clip: Clip


@dataclass(frozen=True, slots=True)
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

    def candidates_source(self, lo: float, hi: float) -> tuple[_Span, ...]:
        """Spans that could overlap [lo, hi] on the source axis."""
        return _candidates_source(self, lo, hi)

    def candidates_timeline(self, lo: float, hi: float) -> tuple[_Span, ...]:
        """Spans that could overlap [lo, hi] on the timeline axis."""
        return _candidates_timeline(self, lo, hi)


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


class SessionTimeline(SessionTimelineQueriesMixin, CameraFrameMixin, FrozenLookups):
    """Bidirectional mapping between source media time and session timeline time.

    A track with no clips maps identically (source == timeline), matching how
    ingest treats un-clipped tracks. ``frozen=True`` caches clip lookups
    across threads, for a pass that leaves clips, sources, takes and media as they are.
    """

    def __init__(self, project: EpisodeProject, *, frozen: bool = False) -> None:
        super().__init__(frozen=frozen)
        self._project = project
        self._indexes: dict[str, tuple[tuple[_ClipKey, ...], _TrackIndex | None]] = {}

    @property
    def project(self) -> EpisodeProject:
        return self._project

    @frozen_cached
    def clip_origin(self) -> ClipOrigin:
        """:func:`~podcast_mcp.engines.clip_origin.origin_resolver`, one for the pass when frozen."""
        return origin_resolver(self._project)

    @frozen_cached
    def _clips_by_origin(self) -> dict[str, tuple[Clip, ...]]:
        return group_clips_by_origin(self._project.clips, self.clip_origin())

    @frozen_cached
    def _index(self, track_id: str) -> _TrackIndex | None:
        if self._frozen:
            keys = _clip_keys(self._clips_by_origin().get(track_id, ()))
        else:
            origin = self.clip_origin()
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
        return recording_clips_for_track(
            self._project,
            track_id,
            clip_path=_clip_path,
            resolve=resolve_under_workspace,
            compare=same_recording,
        )

    @frozen_cached
    def _stored_lanes(self) -> frozenset[str]:
        return frozenset(clip.track_id for clip in self._project.clips)

    @frozen_cached
    def _implicit_recording_lanes(self, track_id: str) -> frozenset[str]:
        track = self._project.track_by_id(track_id)
        if track is None or track.media is None or not track.media.path:
            return frozenset()
        media = resolve_under_workspace(self._project, track.media.path)
        stored_lanes = self._stored_lanes()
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
    def lane_player(self) -> LanePlayer:
        return lane_player(self._project, self.clip_origin())

    @frozen_cached
    def _lane_clips_by_track(self) -> dict[str, tuple[Clip, ...]]:
        return group_clips_by_playing_lane(self._project, self.clip_origin())

    @frozen_cached
    def lane_clips(self, track_id: str) -> tuple[Clip, ...]:
        """The clips that play ``track_id``'s recording."""
        if self._frozen and lane_player is _DEFAULT_LANE_PLAYER:
            return self._lane_clips_by_track().get(track_id, ())
        plays = self.lane_player()
        return tuple(c for c in self._project.clips if plays(c, track_id))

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
    def _source_point_match(
        idx: _TrackIndex, sec: float, near: float = -math.inf
    ) -> tuple[float, _Span] | None:
        """The play of ``sec`` closest to ``near``, the earliest one by default."""
        best: tuple[float, _Span] | None = None
        for span in _candidates_source(idx, sec, sec):
            if span.source_start - _EPS <= sec < span.source_end + _EPS:
                tl = span.timeline_at(sec)
                if best is None or (
                    tl < best[0] if near == -math.inf else abs(tl - near) < abs(best[0] - near)
                ):
                    best = tl, span
        return best

    def timeline_to_source(
        self,
        track_id: str,
        sec: TimelineSec,
        *,
        source_ids: Collection[str | None] | None = None,
    ) -> SourceSec | None:
        """Source position of a timeline second, or None if it falls in a gap.

        With ``source_ids`` only the clips that name one of them count.
        """
        idx = self._snapshot_index(track_id, source_ids)
        if idx is None:
            return SourceSec(float(sec))
        for span in _candidates_timeline(idx, float(sec), float(sec)):
            if span.timeline_start - _EPS <= sec < span.timeline_end + _EPS:
                return SourceSec(span.source_at(float(sec)))
        return None

    # --- Range mapping ---

    def source_index_key(self, track_id: str) -> tuple[_Span, ...] | None:
        """Hashable clip-span signature governing :meth:`map_source_span` on ``track_id``."""
        idx = self._index(track_id)
        return None if idx is None else idx.by_source

    def map_source_span(
        self, track_id: str, start: SourceSec, end: SourceSec
    ) -> list[tuple[TimelineSec, TimelineSec]]:
        """Surviving timeline intervals for ``[start, end]``; adjacent results are merged."""
        if self._frozen:
            return list(self._map_source_span_frozen(track_id, start, end))
        return self._map_source_span(self._index(track_id), start, end)

    @frozen_cached
    def _map_source_span_frozen(
        self, track_id: str, start: SourceSec, end: SourceSec
    ) -> tuple[tuple[TimelineSec, TimelineSec], ...]:
        return tuple(self._map_source_span(self._index(track_id), start, end))

    def map_source_spans(
        self, track_id: str, spans: Sequence[tuple[SourceSec, SourceSec]]
    ) -> list[list[tuple[TimelineSec, TimelineSec]]]:
        """Map a snapshot batch against one fresh clip index."""
        cursor = SourceSpanCursor(self._index(track_id), self._map_source_span)
        return [cursor(start, end) for start, end in spans]

    def source_span_mapper(
        self, track_id: str, *, source_ids: Collection[str | None] | None = None
    ) -> SourceSpanMapper:
        """Map spans against a snapshot of one track or its selected placements."""
        return SourceSpanCursor(self._snapshot_index(track_id, source_ids), self._map_source_span)

    def _snapshot_index(
        self, track_id: str, source_ids: Collection[str | None] | None
    ) -> _TrackIndex | None:
        if source_ids is None:
            return self._index(track_id)
        return self._placements_index(track_id, frozenset(source_ids)) or _build_index(())

    def clock_spans(
        self, track_id: str, source_ids: Collection[str | None] | None
    ) -> list[_ClipKey] | None:
        """What ``source_span_mapper`` maps through, as plain numbers; None is identity."""
        idx = self._snapshot_index(track_id, source_ids)
        if idx is None:
            return None
        return [(s.timeline_start, s.source_start, s.source_end, s.scale) for s in idx.by_source]

    @classmethod
    def map_words_over_spans(
        cls, spans: Sequence[Sequence[float]] | None, words: Sequence[tuple[float, float]]
    ) -> list[list[tuple[TimelineSec, TimelineSec]]]:
        """:meth:`map_word_spans` over the numbers :meth:`clock_spans` gave."""
        keys = None if spans is None else tuple((a, b, c, d) for a, b, c, d in spans)
        return cls._map_word_spans(None if keys is None else _build_index(keys), words)

    def source_pieces(
        self,
        track_id: str,
        start: float,
        end: float,
        *,
        source_ids: Collection[str | None] | None = None,
        selected: bool = False,
    ) -> list[TimelineSourceSpan]:
        """The surviving pieces of a source span in the order they play, not merged.

        ``selected`` reads the placements that :meth:`map_selected_source_span` reads, on this
        lane only; else the pieces are those :meth:`source_span_mapper` maps to.
        """
        if selected:
            found = [self._selected_index(track_id, sid) for sid in source_ids or (None,)]
            indexes = [index for index in found if index is not None]
        elif (index := self._snapshot_index(track_id, source_ids)) is not None:
            indexes = [index]
        elif end > start:
            s, e = TimelineSec(start), TimelineSec(end)
            return [TimelineSourceSpan(s, e, SourceSec(start), SourceSec(end))]
        else:
            return []
        pieces = [
            TimelineSourceSpan(
                TimelineSec(span.timeline_at(lo)),
                TimelineSec(span.timeline_at(hi)),
                SourceSec(lo),
                SourceSec(hi),
            )
            for index in indexes
            for span in _candidates_source(index, start, end)
            if (hi := min(end, span.source_end)) > (lo := max(start, span.source_start)) + _EPS
        ]
        return sorted(pieces, key=lambda piece: (piece.timeline_start, piece.source_start))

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
        if index is None:
            return [[] for _ in spans]
        cursor = SourceSpanCursor(index, self._map_source_span)
        return [cursor(s, e) for s, e in spans]

    @frozen_cached
    def _selected_index(self, track_id: str, source_id: str | None) -> _TrackIndex | None:
        pool: Sequence[Clip]
        if self._frozen:
            primary, sourced = self._clips_by_primary_and_source()
            pool = primary.get(track_id, ()) if source_id is None else sourced.get(source_id, ())
        else:
            pool = self._project.clips
        keys = _clip_keys(c for c in pool if c.track_id == track_id and c.source_id == source_id)
        return _build_index(keys) if keys else None

    @frozen_cached
    def _clips_by_primary_and_source(
        self,
    ) -> tuple[dict[str, tuple[Clip, ...]], dict[str, tuple[Clip, ...]]]:
        """Group clips once per frozen pass: primary (``source_id is None``) by track, rest by source."""
        primary: dict[str, list[Clip]] = {}
        sourced: dict[str, list[Clip]] = {}
        for clip in self._project.clips:
            if clip.source_id is None:
                primary.setdefault(clip.track_id, []).append(clip)
            else:
                sourced.setdefault(clip.source_id, []).append(clip)
        return (
            {tid: tuple(items) for tid, items in primary.items()},
            {sid: tuple(items) for sid, items in sourced.items()},
        )

    @frozen_cached
    def _placements_index(
        self, track_id: str, source_ids: frozenset[str | None]
    ) -> _TrackIndex | None:
        """Clips that play ``track_id``'s media (as :meth:`_index` does) under ``source_ids``.

        A clip moved to another lane keeps playing its origin lane's recording.
        """
        plays = self.lane_player()
        if self._frozen:
            primary, sourced = self._clips_by_primary_and_source()
            has_sourced = any(sid is not None and sid in sourced for sid in source_ids)
            if not has_sourced:
                clips: Iterable[Clip] = primary.get(track_id, ()) if None in source_ids else ()
                keys = _clip_keys(clips)
                return _build_index(keys) if keys else None
            if None not in source_ids:
                chosen = [
                    clip
                    for sid in source_ids
                    if sid is not None
                    for clip in sourced.get(sid, ())
                    if plays(clip, track_id)
                ]
                keys = _clip_keys(chosen)
                return _build_index(keys) if keys else None
        keys = _clip_keys(
            c for c in self._project.clips if c.source_id in source_ids and plays(c, track_id)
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

    @classmethod
    def map_clip_source_span(
        cls, clip: Clip, start: SourceSec, end: SourceSec
    ) -> list[tuple[TimelineSec, TimelineSec]]:
        """Map a source span through one clip alone."""
        return cls._map_source_span(_build_index(_clip_keys([clip])), start, end)

    @classmethod
    def map_clip_word_spans(
        cls, clip: Clip, words: Sequence[tuple[float, float]]
    ) -> list[list[tuple[TimelineSec, TimelineSec]]]:
        """Map words through one clip alone."""
        return cls._map_word_spans(_build_index(_clip_keys([clip])), words)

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
        cursor = SourceSpanCursor(idx, cls._map_source_span)
        out: list[list[tuple[TimelineSec, TimelineSec]]] = []
        for start, end in words:
            src_start, src_end = word_source_span(start, end)
            mapped = cursor(src_start, src_end)
            if not mapped and end <= start and cls._source_point(idx, float(src_start)) is not None:
                pad_lo = SourceSec(float(src_start) - ZERO_LENGTH_WORD_PAD_SEC)
                mapped = cursor(pad_lo, src_start)
            out.append(mapped)
        return out

    @staticmethod
    def _map_source_span(
        idx: _TrackIndex | None, start: SourceSec, end: SourceSec
    ) -> list[tuple[TimelineSec, TimelineSec]]:
        s0 = start if type(start) is float else float(start)
        e0 = end if type(end) is float else float(end)
        if e0 <= s0:
            return []
        if idx is None:
            return [(TimelineSec(s0), TimelineSec(e0))]
        source_starts = idx.source_starts
        stop = bisect_right(source_starts, e0 + _EPS)
        if stop == 0:
            return []
        source_end_reach = idx.source_end_reach
        if source_end_reach[stop - 1] <= s0 - _EPS:
            return []
        if idx.source_monotonic:
            pos = bisect_right(source_starts, s0 + _EPS)
            cand_start = pos - 1 if pos > 0 else 0
        else:
            cand_start = bisect_right(source_end_reach, s0 - _EPS)
        by_source = idx.by_source
        out: list[tuple[TimelineSec, TimelineSec]] = []
        for i in range(cand_start, stop):
            span = by_source[i]
            ov_start = s0 if s0 >= span.source_start else span.source_start
            ov_end = e0 if e0 <= span.source_end else span.source_end
            if ov_end > ov_start + _EPS:
                tl_start = span.timeline_start + (ov_start - span.source_start) * span.scale
                tl_end = tl_start + (ov_end - ov_start) * span.scale
                out.append((TimelineSec(tl_start), TimelineSec(tl_end)))
        if len(out) <= 1:
            return out
        return [(TimelineSec(s), TimelineSec(e)) for s, e in merge_intervals(out, gap=_MERGE_EPS)]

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
            ov_start = max(float(start), span.timeline_start)
            ov_end = min(float(end), span.timeline_end)
            if ov_end <= ov_start + _EPS:
                continue
            src_start = span.source_at(ov_start)
            ts, te = TimelineSec(ov_start), TimelineSec(ov_end)
            ss, se = SourceSec(src_start), SourceSec(src_start + (ov_end - ov_start) / span.scale)
            out.append(TimelineSourceSpan(ts, te, ss, se))
        return out

    @frozen_cached
    def lane_clip_spans(self, track_id: str) -> tuple[TimelineClipSpan, ...]:
        """Clip placements on the current lane, retaining selected media identity."""
        return self._clip_spans(c for c in self._project.clips if c.track_id == track_id)

    def followed_clip_spans(self, track_id: str) -> tuple[TimelineClipSpan, ...]:
        """:meth:`lane_clip_spans`, or once the last clip was dragged away, where it plays now."""
        track = self._project.track_by_id(track_id)
        if track is None or not track.timeline_empty:
            return self.lane_clip_spans(track_id)
        return self._clip_spans(self.lane_clips(track_id))

    @staticmethod
    def _clip_spans(clips: Iterable[Clip]) -> tuple[TimelineClipSpan, ...]:
        return tuple(
            TimelineClipSpan(
                TimelineSec(tl_a),
                TimelineSec(tl_a + (src_b - src_a) * clip.time_scale),
                SourceSec(src_a),
                SourceSec(src_b),
                clip,
            )
            for clip in clips
            for src_a, src_b, tl_a in clip.virtual_pieces()
        )

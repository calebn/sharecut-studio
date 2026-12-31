"""Exact-origin queries, clamping, transcript projection, and drift diagnostics for SessionTimeline."""

from __future__ import annotations

import itertools
import math
from bisect import bisect_right
from collections.abc import Callable, Collection, Hashable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, TypeVar, cast

from podcast_mcp.engines.clip_origin import clip_source_path
from podcast_mcp.engines.session_timeline_clips import (
    _EPS,
    _MERGE_EPS,
    DEFAULT_MERGE_GAP_SEC,
    AnchoredTimelineSpan,
    SourceSpanCursor,
    _virtual_pieces,
    _VirtualPiece,
    clip_media_key,
    clip_source_at_timeline,
    clip_source_to_timeline_shift,
)
from podcast_mcp.models import Clip, EpisodeProject
from podcast_mcp.util.batch_scope import _frozen, frozen
from podcast_mcp.util.intervals import merge_intervals
from podcast_mcp.util.media_identity import same_recording
from podcast_mcp.util.timebase import SourceSec, TimelineSec
from podcast_mcp.util.workspace_paths import resolve_under_workspace

if TYPE_CHECKING:
    import threading

    from podcast_mcp.engines.session_timeline import TimelineSourceSpan, _Span, _TrackIndex

_T = TypeVar("_T")

_REL_DRIFT_MIN_PIECE_SEC = 1.0  # ignore reference-edit slivers shorter than this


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


def _virtual_piece_shift_at(pieces: list[_VirtualPiece], t: float) -> float:
    """Shift (timeline - source) at timeline ``t`` (the nearer piece inside a hole)."""
    return min(pieces, key=lambda p: max(p.start_tl - t, t - p.end_tl, 0.0)).shift_at(t)


def _clips_by_id(clips: Sequence[Clip]) -> dict[str, list[Clip]]:
    """Group clips by id so membership tests compare only clips that can be equal."""
    grouped: dict[str, list[Clip]] = {}
    for clip in clips:
        grouped.setdefault(clip.id, []).append(clip)
    return grouped


def _has_equal_clip(grouped: dict[str, list[Clip]], clip: Clip) -> bool:
    """Whether `clip` equals any grouped clip, exactly as `clip in clips` would."""
    return any(other is clip or other == clip for other in grouped.get(clip.id, ()))


@dataclass(frozen=True, slots=True)
class _ExactPlacementClips:
    recording_clips: dict[str, list[Clip]]
    clips: tuple[Clip, ...]
    timeline_starts: tuple[float, ...]
    timeline_end_reach: tuple[float, ...]
    clip_valid: dict[int, bool]
    clip_same_media: dict[int, bool]


def _frozen_memo(
    timeline: SessionTimelineQueriesMixin, key: tuple[Hashable, ...], make: Callable[[], _T]
) -> _T:
    """Memoize ``make()`` on ``timeline`` when frozen, or in active ``frozen_state()``."""
    if timeline._frozen:
        with timeline._lock:
            if key in timeline._cache:
                return cast(_T, timeline._cache[key])
        value = make()
        with timeline._lock:
            return cast(_T, timeline._cache.setdefault(key, value))
    if _frozen.get() is not None:
        return frozen(
            ("session_timeline_queries", id(timeline._project), *key), make, keep=timeline._project
        )
    return make()


def _build_exact_placement_clips(
    timeline: SessionTimelineQueriesMixin, track_id: str
) -> _ExactPlacementClips:
    recording_clips = _clips_by_id(timeline._recording_clips(track_id))
    ordered = tuple(
        sorted(
            (
                c
                for c in timeline._project.clips
                if c.track_id == track_id or _has_equal_clip(recording_clips, c)
            ),
            key=lambda c: c.timeline_start,
        )
    )
    return _ExactPlacementClips(
        recording_clips=recording_clips,
        clips=ordered,
        timeline_starts=tuple(c.timeline_start for c in ordered),
        timeline_end_reach=tuple(itertools.accumulate((c.timeline_end for c in ordered), max)),
        clip_valid={},
        clip_same_media={},
    )


def _resolve_track_media(project: EpisodeProject, track_id: str) -> Path | None:
    track = project.track_by_id(track_id)
    if track is None:
        return None
    path = track.media.path if track.media and track.media.path else f"track:{track_id}"
    return resolve_under_workspace(project, path)


def _clip_is_valid_recording(
    timeline: SessionTimelineQueriesMixin,
    placements: _ExactPlacementClips,
    clip: Clip,
    memoize: bool,
) -> bool:
    if not memoize:
        if not _has_equal_clip(placements.recording_clips, clip):
            return False
        return not (clip.source_id and clip_source_path(timeline._project, clip) is None)
    clip_key = id(clip)
    with timeline._lock:
        cached = placements.clip_valid.get(clip_key)
    if cached is not None:
        return cached
    ok = _has_equal_clip(placements.recording_clips, clip) and not (
        clip.source_id and clip_source_path(timeline._project, clip) is None
    )
    with timeline._lock:
        return placements.clip_valid.setdefault(clip_key, ok)


def _clip_matches_track_media(
    timeline: SessionTimelineQueriesMixin,
    placements: _ExactPlacementClips,
    clip: Clip,
    media: Path,
    memoize: bool,
) -> bool:
    if not memoize:
        return same_recording(
            resolve_under_workspace(timeline._project, clip_media_key(timeline._project, clip)),
            media,
        )
    clip_key = id(clip)
    with timeline._lock:
        cached = placements.clip_same_media.get(clip_key)
    if cached is not None:
        return cached
    ok = same_recording(
        resolve_under_workspace(timeline._project, clip_media_key(timeline._project, clip)),
        media,
    )
    with timeline._lock:
        return placements.clip_same_media.setdefault(clip_key, ok)


class SessionTimelineQueriesMixin:
    """High-level exact-origin verification, projection, and drift queries on SessionTimeline."""

    if TYPE_CHECKING:
        _project: EpisodeProject
        _frozen: bool
        _lock: threading.Lock
        _cache: dict[tuple[Hashable, ...], object]

        def _index(self, track_id: str) -> _TrackIndex | None: ...

        def _exact_index(self, track_id: str) -> _TrackIndex | None: ...

        def _snapshot_index(
            self, track_id: str, source_ids: Collection[str | None] | None
        ) -> _TrackIndex | None: ...

        def _recording_clips(self, track_id: str) -> tuple[Clip, ...]: ...

        def _implicit_recording_lanes(self, track_id: str) -> frozenset[str]: ...

        @staticmethod
        def _source_point_match(
            idx: _TrackIndex, sec: float, near: float = -math.inf
        ) -> tuple[float, _Span] | None: ...

        def timeline_to_source(
            self,
            track_id: str,
            sec: TimelineSec,
            *,
            source_ids: Collection[str | None] | None = None,
        ) -> SourceSec | None: ...

        def map_source_spans(
            self, track_id: str, spans: Sequence[tuple[SourceSec, SourceSec]]
        ) -> list[list[tuple[TimelineSec, TimelineSec]]]: ...

        def _placements_index(
            self, track_id: str, source_ids: frozenset[str | None]
        ) -> _TrackIndex | None: ...

        @staticmethod
        def _map_source_span(
            idx: _TrackIndex | None, start: SourceSec, end: SourceSec
        ) -> list[tuple[TimelineSec, TimelineSec]]: ...

        def map_timeline_spans(
            self, track_id: str, start: TimelineSec, end: TimelineSec
        ) -> list[TimelineSourceSpan]: ...

    def map_placements_source_spans(
        self,
        track_id: str,
        source_ids: Collection[str | None],
        spans: Sequence[tuple[SourceSec, SourceSec]],
    ) -> list[list[tuple[TimelineSec, TimelineSec]]]:
        """Map a span batch through the clips naming any of ``source_ids``, one index.

        Each answer is that of :meth:`SessionTimeline.map_placements_source_span`.
        """
        index = self._placements_index(track_id, frozenset(source_ids))
        if index is None:
            return [[] for _ in spans]
        cursor = SourceSpanCursor(index, self._map_source_span)
        return [cursor(s, e) for s, e in spans]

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
            ):
                return None
            stored_lanes = _frozen_memo(
                self,
                ("queries._stored_clip_lanes",),
                lambda: frozenset(c.track_id for c in self._project.clips),
            )
            if track_id in stored_lanes:
                return None
            return TimelineSec(float(start)), TimelineSec(float(end))
        source_cursor, timeline_start, timeline_cursor = float(start), None, None
        for span in idx.candidates_source(float(start), float(end)):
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
        media = _frozen_memo(
            self,
            ("queries._track_media", track_id),
            lambda: _resolve_track_media(self._project, track_id),
        )
        if media is None:
            return None
        placements = _frozen_memo(
            self,
            ("queries._exact_placements", track_id),
            lambda: _build_exact_placement_clips(self, track_id),
        )
        placement_cursor = timeline_start
        first = bisect_right(placements.timeline_end_reach, timeline_start)
        stop = bisect_right(placements.timeline_starts, timeline_cursor)
        memoize_clip = self._frozen or _frozen.get() is not None
        for clip in placements.clips[first:stop]:
            lo = max(timeline_start, clip.timeline_start)
            hi = min(timeline_cursor, clip.timeline_end)
            if hi <= lo + _EPS:
                continue
            if not _clip_is_valid_recording(self, placements, clip, memoize_clip):
                return None
            if abs(lo - placement_cursor) > _EPS or not _clip_matches_track_media(
                self, placements, clip, media, memoize_clip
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
                idx.candidates_timeline(float(start), float(end)), key=lambda s: s.timeline_start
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

    def source_to_timeline_clamped(
        self,
        track_id: str,
        sec: SourceSec,
        *,
        near: TimelineSec | None = None,
        source_ids: Collection[str | None] | None = None,
    ) -> TimelineSec:
        """Best-effort point mapping for boundary math.

        With ``source_ids`` only the clips that name one of them count.

        A second that plays more than once maps to its play closest to ``near``.

        Cut-away points clamp to the nearest surviving edge: beyond the last
        clip -> timeline end; inside a removed gap -> the timeline join where
        that gap was closed.
        """
        idx = self._snapshot_index(track_id, source_ids)
        if idx is None or not idx.by_source:
            return TimelineSec(float(sec))
        match = self._source_point_match(
            idx, float(sec), -math.inf if near is None else float(near)
        )
        if match is not None:
            return TimelineSec(match[0])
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
        own_pieces = _virtual_pieces(clip) if clip.timing is not None else []
        own_constant = 0.0 if own_pieces else -clip_source_to_timeline_shift(clip)
        edges = {start, end}
        edges.update(b for p in own_pieces for b in (p.start_tl, p.end_tl) if start < b < end)
        ref_idx = self._index(reference_track_id)
        if ref_idx is not None:
            edges.update(
                b
                for span in ref_idx.candidates_timeline(start, end)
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
            own = -_virtual_piece_shift_at(own_pieces, mid) if own_pieces else own_constant
            ref_src = self.timeline_to_source(reference_track_id, mid)
            cands = (
                [float(ref_src) - float(mid)]
                if ref_src is not None
                else (_gap_neighbor_drifts(ref_idx, float(mid)) if ref_idx is not None else [])
            )
            if cands and abs(rel := min((own - d for d in cands), key=abs)) > abs(worst):
                worst = rel
        return worst

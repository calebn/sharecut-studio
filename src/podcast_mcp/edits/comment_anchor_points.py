"""Source-recording point and span anchor primitives (#3127)."""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Collection, Sequence
from itertools import pairwise

from podcast_mcp.engines.frozen_lookup import frozen_cached
from podcast_mcp.engines.session_timeline import (
    SessionTimeline,
    TimelineClipSpan,
    TimelineSourceSpan,
    map_timeline_spans_over_clips,
)
from podcast_mcp.models import CommentSourceAnchor, EpisodeProject, TrackRole
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.util.intervals import HalfOpenIntervalIndex, intersect_intervals
from podcast_mcp.util.timebase import SourceSec

_EPS = 1e-6
_PT_PROBE = 2e-6
# Neighbouring pieces of one place meet at a cut, give or take a rounding error.
_TOUCH_SEC = 0.01
_REPLAY_SEC = 0.005
_MAX_ANCHORS = 256
"""What a comment stores at most (``TimelineComment.source_anchors``)."""


def current_project_revision(project: EpisodeProject) -> str:
    """Return a deterministic identifier for the current committed edit revision."""
    if project.editorial.edit_log:
        return f"edit:{project.editorial.edit_log[-1].id}"
    if project.history.entries:
        return f"history:{len(project.history.entries)}"
    return f"rev:{project.version}:0"


def _candidate_track_groups(project: EpisodeProject, track_ids: Sequence[str]) -> list[list[str]]:
    if track_ids:
        return [list(track_ids)]
    dialogue = [t.id for t in project.timeline.tracks if t.role == TrackRole.DIALOGUE]
    other = [t.id for t in project.timeline.tracks if t.role != TrackRole.DIALOGUE]
    return [group for group in (dialogue, other) if group]


@frozen_cached
def _comment_lane(
    tl: SessionTimeline, track_id: str
) -> tuple[tuple[TimelineClipSpan, ...], HalfOpenIntervalIndex]:
    spans = tl.lane_clip_spans(track_id)
    index = HalfOpenIntervalIndex.build(
        (float(span.timeline_start) - _EPS, float(span.timeline_end) + 2 * _EPS) for span in spans
    )
    return spans, index


def _lane_spans_near(
    tl: SessionTimeline, track_id: str, start: float, end: float
) -> list[TimelineClipSpan]:
    """The lane's clips that play in or touch ``[start, end]``, in lane order."""
    spans, index = _comment_lane(tl, track_id)
    return [spans[n] for n in sorted(index.overlapping_ordinals(start, end + _EPS))]


def lanes_silent(tl: SessionTimeline, track_ids: Collection[str], start: float, end: float) -> bool:
    """Whether no clip of these lanes plays between ``start`` and ``end``."""
    return not any(
        span.timeline_start < end and span.timeline_end > start
        for track_id in track_ids
        for span in _lane_spans_near(tl, track_id, start, end)
    )


def _collect_point_anchors(
    tl: SessionTimeline,
    candidates: Sequence[str],
    timeline_start: float,
) -> list[CommentSourceAnchor]:
    anchors: list[CommentSourceAnchor] = []
    seen: set[tuple[str, str | None, float]] = set()
    for tid in candidates:
        spans = sorted(
            _lane_spans_near(tl, tid, timeline_start, timeline_start),
            key=lambda s: (float(s.timeline_start), float(s.timeline_end)),
        )
        # Half-open [timeline_start, timeline_end) prefers the incoming clip at an edit seam.
        chosen = next(
            (
                s
                for s in spans
                if float(s.timeline_start) - _EPS <= timeline_start < float(s.timeline_end) - _EPS
            ),
            None,
        )
        if chosen is None:
            chosen = next(
                (
                    s
                    for s in spans
                    if float(s.timeline_start) - _EPS
                    <= timeline_start
                    <= float(s.timeline_end) + _EPS
                ),
                None,
            )
        if chosen is None:
            continue
        if abs(timeline_start - float(chosen.timeline_end)) <= _EPS:
            mapped: float | None = float(chosen.source_end)
        else:
            mapped = chosen.clip.timeline_to_source(timeline_start)
            if mapped is None and abs(timeline_start - float(chosen.timeline_start)) <= _EPS:
                mapped = float(chosen.source_start)
        if mapped is None:
            continue
        src_pt = round(
            min(max(float(mapped), float(chosen.source_start)), float(chosen.source_end)),
            6,
        )
        key = (tid, chosen.clip.source_id, src_pt)
        if key not in seen:
            seen.add(key)
            anchors.append(
                CommentSourceAnchor(
                    track_id=tid,
                    source_id=chosen.clip.source_id,
                    source_start=src_pt,
                    source_end=None,
                )
            )
    return anchors


def _collect_span_anchors(
    tl: SessionTimeline,
    candidates: Sequence[str],
    target_spans: Sequence[tuple[float, float]],
) -> list[CommentSourceAnchor]:
    anchors: list[CommentSourceAnchor] = []
    seen: set[tuple[str, str | None, float, float]] = set()
    for tid in candidates:
        for span_start, span_end in target_spans:
            for clip_span in _lane_spans_near(tl, tid, span_start, span_end):
                ov_start = max(span_start, float(clip_span.timeline_start))
                ov_end = min(span_end, float(clip_span.timeline_end))
                if ov_end <= ov_start + _EPS:
                    continue
                clip = clip_span.clip
                for mapped_s, mapped_e in map_timeline_spans_over_clips(
                    [clip], [(ov_start, ov_end)]
                ):
                    src_s = round(
                        min(
                            max(float(mapped_s), float(clip_span.source_start)),
                            float(clip_span.source_end),
                        ),
                        6,
                    )
                    src_e = round(
                        min(
                            max(float(mapped_e), float(clip_span.source_start)),
                            float(clip_span.source_end),
                        ),
                        6,
                    )
                    if src_e <= src_s + _EPS:
                        continue
                    key = (tid, clip.source_id, src_s, src_e)
                    if key not in seen:
                        seen.add(key)
                        anchors.append(
                            CommentSourceAnchor(
                                track_id=tid,
                                source_id=clip.source_id,
                                source_start=src_s,
                                source_end=src_e,
                            )
                        )
    return joined_to_fit(anchors)


def joined_to_fit(anchors: list[CommentSourceAnchor]) -> list[CommentSourceAnchor]:
    """At most ``_MAX_ANCHORS``: the ones with the least cut audio between them become one.

    What they then hold beside the comment's own audio does not play, unless the cut is restored.
    """
    if len(anchors) <= _MAX_ANCHORS:
        return anchors
    rows = sorted(anchors, key=lambda a: (a.track_id, a.source_id or "", a.source_start))
    gaps = sorted(
        (max(0.0, b.source_start - (a.source_end or a.source_start)), n)
        for n, (a, b) in enumerate(pairwise(rows))
        if (a.track_id, a.source_id) == (b.track_id, b.source_id)
    )
    joined = {n for _gap, n in gaps[: len(rows) - _MAX_ANCHORS]}
    out: list[CommentSourceAnchor] = []
    for n, row in enumerate(rows):
        if n - 1 in joined:
            last = out[-1]
            end = max(last.source_end or 0.0, row.source_end or 0.0)
            out[-1] = last.model_copy(update={"source_end": end})
        else:
            out.append(row)
    return out[:_MAX_ANCHORS]


def anchor_interval_to_sources(
    project: EpisodeProject,
    timeline_start: float,
    timeline_end: float | None,
    *,
    timeline_spans: Sequence[RangeInterval] = (),
    track_ids: Sequence[str] = (),
    timeline: SessionTimeline | None = None,
) -> list[CommentSourceAnchor]:
    """Capture source-recording intervals backing ``[timeline_start, timeline_end]``."""
    tl = timeline or SessionTimeline(project)
    groups = _candidate_track_groups(project, track_ids)
    if timeline_end is None or timeline_end <= timeline_start + _EPS:
        for candidates in groups:
            anchors = _collect_point_anchors(tl, candidates, timeline_start)
            if anchors:
                return anchors
        return []

    target_spans = (
        [
            (float(s.start), float(s.end))
            for s in timeline_spans
            if float(s.end) > float(s.start) + _EPS
        ]
        if timeline_spans
        else [(timeline_start, timeline_end)]
    )
    for candidates in groups:
        anchors = _collect_span_anchors(tl, candidates, target_spans)
        if anchors:
            return anchors
    return []


def nearest_place_spans(
    tl: SessionTimeline, anchor: CommentSourceAnchor, at: Sequence[tuple[float, float]]
) -> list[tuple[float, float]]:
    """Where a span anchor plays, without the copies that play away from ``at``.

    ``at`` holds the comment's own times, already moved by the edit that calls for this. A place
    away from them still counts when it plays seconds that no nearer place does: that part of the
    comment's audio was moved, not copied.
    """
    if anchor.source_end is None:
        return []
    pieces = tl.source_pieces(
        anchor.track_id,
        anchor.source_start,
        anchor.source_end,
        source_ids=anchor_names(tl, anchor.track_id, anchor.source_id),
        selected=True,
    )
    if all(b.source_start >= a.source_end - _REPLAY_SEC for a, b in pairwise(pieces)):
        return [(float(piece.timeline_start), float(piece.timeline_end)) for piece in pieces]
    places: list[list[TimelineSourceSpan]] = []
    for piece in pieces:
        last = places[-1][-1] if places else None
        if (
            last is not None
            and piece.timeline_start <= last.timeline_end + _TOUCH_SEC
            and piece.source_start >= last.source_end - _REPLAY_SEC
        ):
            places[-1].append(piece)
        else:
            places.append([piece])

    at = sorted(at)

    def away(place: list[TimelineSourceSpan]) -> float:
        """Seconds from ``at`` to a place, below 0 where they overlap."""
        return min(
            max(piece.timeline_start - end, start - piece.timeline_end)
            for piece in place
            for next_at in [bisect_left(at, (piece.timeline_end,))]
            for start, end in at[max(0, next_at - 1) : next_at + 1]
        )

    def sources(place: list[TimelineSourceSpan]) -> list[tuple[float, float]]:
        return [(float(piece.source_start), float(piece.source_end)) for piece in place]

    kept: list[TimelineSourceSpan] = []
    ranked = sorted((away(place), index) for index, place in enumerate(places))
    for seconds, index in ranked:
        again = 0.0
        if seconds >= -_EPS:
            again = sum(
                b - a for a, b in intersect_intervals(sources(places[index]), sources(kept))
            )
        if again <= _REPLAY_SEC:
            kept.extend(places[index])
    return [(float(piece.timeline_start), float(piece.timeline_end)) for piece in kept]


def resolve_point_anchors(
    tl: SessionTimeline, anchors: Sequence[CommentSourceAnchor], near: float
) -> float | None:
    """The timeline second nearest ``near`` that plays a point anchor (no positive length)."""
    point_hits: list[float] = []
    for anchor in anchors:
        if anchor.source_end is not None and anchor.source_end > anchor.source_start + _EPS:
            continue
        hits = [start for start, _end in point_plays(tl, anchor)] or [
            end for _start, end in point_plays(tl, anchor, before=True)
        ]
        point_hits.extend(round(hit, 6) for hit in hits)
    return min(point_hits, key=lambda hit: (round(abs(hit - near), 6), hit), default=None)


def point_plays(
    tl: SessionTimeline, anchor: CommentSourceAnchor, *, before: bool = False
) -> list[tuple[float, float]]:
    """Where the moment from the anchor's start on plays, or the one that ends there."""
    start = max(0.0, anchor.source_start - _PT_PROBE) if before else anchor.source_start
    end = anchor.source_start if before else anchor.source_start + _PT_PROBE
    return [
        (float(first), float(last))
        for name in anchor_names(tl, anchor.track_id, anchor.source_id)
        for first, last in tl.map_selected_source_span(
            anchor.track_id, name, SourceSec(start), SourceSec(end)
        )
    ]


def anchor_names(
    tl: SessionTimeline, track_id: str, source_id: str | None
) -> frozenset[str | None]:
    """The names under which clips play one recording.

    A clip of its track's own recording names it or not: moving it to another track and back does.
    """
    return tl.equivalent_source_ids(track_id, source_id) | {source_id}

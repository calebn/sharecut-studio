"""Source-recording point and span anchor primitives (#3127)."""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Sequence
from itertools import pairwise

from podcast_mcp.engines.session_timeline import (
    SessionTimeline,
    TimelineSourceSpan,
    map_timeline_spans_over_clips,
)
from podcast_mcp.models import CommentSourceAnchor, EpisodeProject, TrackRole
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.util.intervals import intersect_intervals
from podcast_mcp.util.timebase import SourceSec

_EPS = 1e-6
_PT_PROBE = 2e-6
# Neighbouring pieces of one place meet at a cut, give or take a rounding error.
_TOUCH_SEC = 0.01
_REPLAY_SEC = 0.005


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


def _collect_point_anchors(
    tl: SessionTimeline,
    candidates: Sequence[str],
    timeline_start: float,
) -> list[CommentSourceAnchor]:
    anchors: list[CommentSourceAnchor] = []
    seen: set[tuple[str, str | None, float]] = set()
    for tid in candidates:
        spans = sorted(
            tl.lane_clip_spans(tid),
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
            for clip_span in tl.lane_clip_spans(tid):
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
    return anchors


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
        source_ids=(anchor.source_id,),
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
        pt = SourceSec(anchor.source_start)
        hits = [
            float(start)
            for start, _end in tl.map_selected_source_span(
                anchor.track_id, anchor.source_id, pt, SourceSec(float(pt) + _PT_PROBE)
            )
        ] or [
            float(end)
            for _start, end in tl.map_selected_source_span(
                anchor.track_id,
                anchor.source_id,
                SourceSec(max(0.0, float(pt) - _PT_PROBE)),
                pt,
            )
        ]
        point_hits.extend(round(hit, 6) for hit in hits)
    return min(point_hits, key=lambda hit: (round(abs(hit - near), 6), hit), default=None)

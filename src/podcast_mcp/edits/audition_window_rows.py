"""Project rows that overlap an audition window: words, effects, comments, edits, placements."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

from typing_extensions import TypedDict

from podcast_mcp.edits.audition_cut_edges import CutEdgeEvidence, CutTarget, pending_cut_target
from podcast_mcp.edits.comments import list_comments
from podcast_mcp.engines.off_record import heard_transcript
from podcast_mcp.engines.ranges import SPAN_EPS_S
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject, TrackRole
from podcast_mcp.util.timebase import SourceSec


class _PlacementRange(TypedDict):
    clock: Literal["timeline", "source"]
    unit: Literal["sec"]
    start: float
    end: float


class _AuxiliaryPlacement(TypedDict):
    clip_id: str
    source_id: str | None
    timeline: _PlacementRange
    source: _PlacementRange


class _AuxiliaryTrack(TypedDict):
    track_id: str
    role: TrackRole
    muted: bool
    placements: list[_AuxiliaryPlacement]


def _auxiliary_tracks(
    project: EpisodeProject,
    timeline: SessionTimeline,
    start: float,
    end: float,
) -> list[_AuxiliaryTrack]:
    tracks: list[_AuxiliaryTrack] = []
    for track in project.tracks:
        if track.role not in (TrackRole.MUSIC, TrackRole.SFX):
            continue
        spans = sorted(
            timeline.lane_clip_spans(track.id), key=lambda span: (span.timeline_start, span.clip.id)
        )
        placements: list[_AuxiliaryPlacement] = [
            {
                "clip_id": span.clip.id,
                "source_id": span.clip.source_id,
                "timeline": {
                    "clock": "timeline",
                    "unit": "sec",
                    "start": span.timeline_start,
                    "end": span.timeline_end,
                },
                "source": {
                    "clock": "source",
                    "unit": "sec",
                    "start": span.source_start,
                    "end": span.source_end,
                },
            }
            for span in spans
            if min(end, span.timeline_end) > max(start, span.timeline_start) + SPAN_EPS_S
        ]
        if placements:
            tracks.append(
                {
                    "track_id": track.id,
                    "role": track.role,
                    "muted": track.muted,
                    "placements": placements,
                }
            )
    return tracks


def _active_effects(project: EpisodeProject, track_id: str) -> list[dict[str, Any]]:
    chain = next((c for c in project.processing_chains if c.track_id == track_id), None)
    if chain is None:
        return []
    return [
        {
            "effect": fx.effect,
            "bypass": fx.bypass,
            "params": fx.params if not fx.bypass else {},
        }
        for fx in chain.effects
        if not fx.bypass
    ]


def _comments_in_window(
    project: EpisodeProject,
    timeline_start: float,
    timeline_end: float,
    *,
    full: bool,
) -> list[dict[str, Any]]:
    rows = []
    for c in list_comments(project, include_resolved=True):
        c_end = c.timeline_end if c.timeline_end is not None else c.timeline_start
        if c_end < timeline_start or c.timeline_start > timeline_end:
            continue
        open_actions = [a for a in c.action_items if not a.done]
        entry: dict[str, Any] = {
            "id": c.id,
            "body": c.body,
            "author": c.author,
            "timeline_start": c.timeline_start,
            "timeline_end": c.timeline_end,
            "resolved": c.resolved,
            "open_action_count": len(open_actions),
        }
        if full:
            entry["track_ids"] = list(c.track_ids)
            entry["action_items"] = [
                {"id": a.id, "text": a.text, "done": a.done} for a in c.action_items
            ]
        rows.append(entry)
    return rows


def _edits_in_window(
    project: EpisodeProject,
    st: SessionTimeline,
    timeline_start: float,
    timeline_end: float,
    *,
    full: bool,
    edges: CutEdgeEvidence | None = None,
) -> dict[str, Any]:
    pending: list[dict[str, Any]] = []
    for e in project.edit_decisions:
        if e.applied:
            continue
        selected = e.exact_range if edges is not None else None
        requested = (
            tuple((interval.start, interval.end) for interval in selected.intervals)
            if selected
            else ()
        )
        if requested and not any(a <= timeline_end and b >= timeline_start for a, b in requested):
            continue
        target = pending_cut_target(project, e) if edges is not None else None
        tl: Sequence[tuple[float, float]]
        if isinstance(target, CutTarget):
            tl = target.ranges
        elif requested:
            # A stale selection belongs in its requested window without claiming placed edges.
            tl = requested
        elif e.timebase == "timeline" or e.track_id is None:
            tl = [(float(e.start), float(e.end))]
        else:
            tl = st.map_source_span(e.track_id, SourceSec(e.start), SourceSec(e.end))
        if tl:
            tl_start = min(a for a, _ in tl)
            tl_end = max(b for _, b in tl)
            if tl_end < timeline_start or tl_start > timeline_end:
                continue
        elif e.track_id is not None:
            mid_src = (e.start + e.end) / 2.0
            mid_tl = st.source_to_timeline(e.track_id, SourceSec(mid_src))
            if mid_tl is None or not (timeline_start <= float(mid_tl) <= timeline_end):
                continue
            tl_start, tl_end = float(mid_tl), float(mid_tl)
        else:
            continue
        entry: dict[str, Any] = {
            "id": e.id,
            "track_id": e.track_id,
            "reason": e.reason,
            "review_required": e.review_required,
            "cut_confidence": e.cut_confidence,
            "timeline_start": tl_start,
            "timeline_end": tl_end,
        }
        if full:
            entry.update(
                {"source_start": e.start, "source_end": e.end, "boundary_mode": e.boundary_mode}
            )
        if edges is not None and target is not None:
            entry["cut_edges"] = edges.report(target) if isinstance(target, CutTarget) else target
        pending.append(entry)

    applied: list[dict[str, Any]] = []
    for r in project.editorial.edit_log:
        rs, re_ = r.timeline_start, r.timeline_end
        if rs is None or re_ is None:
            continue
        if re_ < timeline_start or rs > timeline_end:
            continue
        entry = {
            "id": r.id,
            "operation": r.operation,
            "reason": r.reason,
            "timeline_start": rs,
            "timeline_end": re_,
            "cut_confidence": r.cut_confidence,
        }
        if full:
            entry.update(
                {
                    "track_ids": list(r.track_ids),
                    "source_start": r.source_start,
                    "source_end": r.source_end,
                    "boundary_mode": r.boundary_mode,
                }
            )
        applied.append(entry)

    return {"pending": pending, "applied": applied}


def _has_any_words(
    project: EpisodeProject,
    track_id: str,
    spans: Sequence[tuple[Any, Any]],
) -> bool:
    tr = project.transcript_for_track(track_id)
    if not tr or not tr.words or not spans:
        return False
    return any(w.end > float(a) and w.start < float(b) for w in tr.words for a, b in spans)


def _words_in_source_spans(
    project: EpisodeProject,
    track_id: str,
    spans: Sequence[tuple[Any, Any]],
) -> list[Any]:
    tr = project.transcript_for_track(track_id)
    if not tr or not tr.words or not spans:
        return []
    out = []
    for w in heard_transcript(project, tr).words:
        if w.suppressed:
            continue
        for a, b in spans:
            if w.end > float(a) and w.start < float(b):
                out.append(w)
                break
    return out

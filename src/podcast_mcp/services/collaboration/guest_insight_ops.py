"""Guest read of the project's edit impact and social clips, shared by HTTP twins and guest MCP.

Each function is the body of a ``GUEST_OWNER_ROUTES`` row. When given a share ``row`` for a
pinned Viewer or Commenter link, it computes the view strictly from that version's frozen
``timeline.json`` snapshot (and never reads live ``ws.project``); Editor and unpinned
(``follow_latest=True``) links read the live project as the host does. Answers use a key
allowlist, map host-internal edit reasons to ``Edited by host``, and withhold text naming a
host path (null in JSON, ``(withheld)`` in Markdown). Nothing here writes.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from itertools import pairwise
from typing import Any

from typing_extensions import TypedDict

from podcast_mcp.clips import list_social_clips
from podcast_mcp.edits import edit_impact_report, format_edit_impact_markdown
from podcast_mcp.edits.edit_impact import ImpactKind, record_impact
from podcast_mcp.edits.edit_reasons import guest_edit_reason
from podcast_mcp.engines.clips_ops import JOIN_GAP_TOLERANCE_SEC
from podcast_mcp.models import AppliedEditRecord, EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import guest_scope
from podcast_mcp.services.collaboration.guest_project_ops import guest_only_keys
from podcast_mcp.services.collaboration.guest_results import (
    GuestDeliverStatusView,
    GuestEditImpactResult,
    GuestEditImpactView,
    GuestEditSegment,
    GuestSocialClipCandidate,
    GuestSocialClipsView,
)
from podcast_mcp.services.collaboration.share import drop_absolute_path_strings
from podcast_mcp.services.collaboration.share_pause import snapshot_for_share
from podcast_mcp.util.redact import mentions_host_path

GUEST_LIST_MAX = 500
WITHHELD = "(withheld)"
IMPACT_KEYS = (
    "total_removed_sec",
    "by_track_sec",
    "applied_count",
    "pending_review_count",
    "clip_count",
    "gap_count",
    "timeline_duration_sec",
)
SEGMENT_KEYS = (
    "id",
    "track_id",
    "start",
    "end",
    "duration_sec",
    "reason",
    "applied",
    "review_required",
)
SEGMENT_TEXT_KEYS = ("id", "track_id", "reason")
CLIP_KEYS = (
    "id",
    "track_id",
    "start",
    "end",
    "score",
    "reasons",
    "title_suggestion",
    "caption_suggestion",
    "transcript_excerpt",
    "speaker",
    "review_required",
    "approved",
)
CLIP_TEXT_KEYS = (
    "id",
    "track_id",
    "title_suggestion",
    "caption_suggestion",
    "transcript_excerpt",
    "speaker",
)


def _text(value: Any, mask: str | None = None) -> Any:
    """Free text as the host wrote it, unless it names a host path (then *mask*)."""
    return mask if isinstance(value, str) and mentions_host_path(value) else value


def _segment(row: Mapping[str, Any], mask: str | None) -> GuestEditSegment:
    segment = dict(guest_only_keys(row, SEGMENT_KEYS))
    segment["reason"] = guest_edit_reason(segment["reason"])
    for key in SEGMENT_TEXT_KEYS:
        segment[key] = _text(segment[key], mask)
    if mask is not None and segment["reason"] is None:
        segment["reason"] = ""  # the host wrote no reason; the report prints nothing for it
    return {
        "id": segment["id"],
        "track_id": segment["track_id"],
        "start": segment["start"],
        "end": segment["end"],
        "duration_sec": segment["duration_sec"],
        "reason": segment["reason"],
        "applied": segment["applied"],
        "review_required": segment["review_required"],
    }


def _by_track(by_track: Mapping[str, float], mask: str | None) -> Mapping[str, float]:
    out: dict[str, float] = {}
    for tid, sec in by_track.items():
        key = str(_text(str(tid), mask or WITHHELD))
        out[key] = out.get(key, 0.0) + sec
    return out


class _FrozenEditImpactReport(TypedDict):
    total_removed_sec: float
    by_track_sec: dict[str, float]
    applied_count: int
    pending_review_count: int
    segments: list[GuestEditSegment]
    clip_count: int
    timeline_duration_sec: float
    gap_count: int


def _impact_segment(
    segment_id: str,
    track_id: str,
    start: float,
    end: float,
    duration_sec: float,
    reason: str | None,
    *,
    applied: bool,
    review_required: bool,
) -> GuestEditSegment:
    return {
        "id": segment_id,
        "track_id": track_id,
        "start": start,
        "end": end,
        "duration_sec": duration_sec,
        "reason": reason,
        "applied": applied,
        "review_required": review_required,
    }


def _frozen_edit_impact_report(view: Mapping[str, Any]) -> _FrozenEditImpactReport:
    """Compute an ``edit_impact_report``-shaped dict strictly from a frozen snapshot view."""
    clips_field = view.get("clips")
    tracks_clips = clips_field.get("tracks") if isinstance(clips_field, Mapping) else None
    tracks_map: Mapping[str, Any] = tracks_clips if isinstance(tracks_clips, Mapping) else {}
    clip_count = 0
    timeline_end = 0.0
    gap_count = 0
    for rows in tracks_map.values():
        if not isinstance(rows, list):
            continue
        clip_rows = sorted(
            (c for c in rows if isinstance(c, Mapping)),
            key=lambda c: (
                float(c.get("timeline_start") or 0.0),
                float(c.get("timeline_end") or 0.0),
            ),
        )
        clip_count += len(clip_rows)
        for clip in clip_rows:
            timeline_end = max(timeline_end, float(clip.get("timeline_end") or 0.0))
        gap_count += sum(
            float(right.get("timeline_start") or 0.0) - float(left.get("timeline_end") or 0.0)
            > JOIN_GAP_TOLERANCE_SEC
            for left, right in pairwise(clip_rows)
        )
    if clip_count == 0 and isinstance(view.get("timeline_duration_sec"), (int, float)):
        timeline_end = float(view["timeline_duration_sec"])

    by_track: dict[str, float] = {}
    pending = 0
    applied = 0
    total_removed = 0.0
    segments: list[GuestEditSegment] = []
    for raw in view.get("pending_edits") or []:
        if not isinstance(raw, Mapping):
            continue
        etype = raw.get("type")
        if etype in ("add_chapter", "apply_ducking", "set_envelope"):
            if not bool(raw.get("applied", False)) and bool(raw.get("review_required", False)):
                pending += 1
            continue
        if etype not in ("remove", "mute"):
            continue
        is_applied = bool(raw.get("applied", False))
        review_req = bool(raw.get("review_required", False))
        raw_start = raw.get("source_start")
        raw_end = raw.get("source_end")
        start = float(raw_start if raw_start is not None else (raw.get("timeline_start") or 0.0))
        end = float(raw_end if raw_end is not None else (raw.get("timeline_end") or 0.0))
        dur = max(0.0, end - start)
        tid = str(raw.get("track_id") or "")
        if is_applied:
            applied += 1
            if etype == "remove":
                by_track[tid] = by_track.get(tid, 0.0) + dur
                total_removed += dur
        elif review_req:
            pending += 1
        else:
            continue
        segments.append(
            _impact_segment(
                str(raw.get("id") or ""),
                tid,
                start,
                end,
                dur,
                raw.get("reason"),
                applied=is_applied,
                review_required=review_req,
            )
        )

    applied_field = view.get("applied_edits")
    records = applied_field.get("records") if isinstance(applied_field, Mapping) else None
    padded_edits: set[tuple[str, ...]] = set()
    for raw_record in records or []:
        if not isinstance(raw_record, Mapping):
            continue
        record = AppliedEditRecord.model_validate({"applied_at": "", **raw_record})
        impact = record_impact(record)
        if impact is None:
            continue
        applied += 1
        edit_key = tuple(record.decision_ids)
        if edit_key and edit_key in padded_edits:
            impact = replace(impact, pad_sec=0.0)
        if impact.kind is ImpactKind.CUT:
            if impact.pad_sec:
                padded_edits.add(edit_key)
            total_removed += impact.net_sec
            for tid in impact.spans_by_track:
                by_track[tid] = by_track.get(tid, 0.0) + impact.net_track_sec(tid)
        spans = [s for spans in impact.spans_by_track.values() for s in spans]
        if spans:
            segments.append(
                _impact_segment(
                    record.id,
                    ", ".join(impact.spans_by_track),
                    min(s for s, _ in spans),
                    max(e for _, e in spans),
                    impact.net_sec if impact.kind is ImpactKind.CUT else impact.span_sec,
                    record.reason,
                    applied=True,
                    review_required=False,
                )
            )
    return {
        "total_removed_sec": total_removed,
        "by_track_sec": by_track,
        "applied_count": applied,
        "pending_review_count": pending,
        "segments": segments,
        "clip_count": clip_count,
        "timeline_duration_sec": timeline_end,
        "gap_count": gap_count,
    }


def _guest_visible_project(project: EpisodeProject) -> EpisodeProject:
    seen = [
        e
        for e in project.edit_decisions
        if not guest_scope.hidden_from_guests(e.model_dump(mode="json"))
    ]
    editorial = project.editorial.model_copy(update={"edit_decisions": seen})
    return project.model_copy(update={"editorial": editorial})


def guest_edit_impact_view(
    ws: ProjectWorkspace, *, markdown: bool, row: Mapping[str, Any] | None = None
) -> GuestEditImpactResult:
    """Seconds cut, edits applied and pending, and the segments behind them.

    The Markdown is the host's report format over the same filtered view, so a withheld value
    reads ``(withheld)`` and it lists at most 50 segments, as the host's does.
    """
    snap = snapshot_for_share(row, ws) if row is not None else None
    report = (
        _frozen_edit_impact_report(snap["view"])
        if snap is not None
        else edit_impact_report(_guest_visible_project(ws.project))
    )
    mask = WITHHELD if markdown else None
    rows = report["segments"]
    raw_view = dict(guest_only_keys(report, IMPACT_KEYS))
    raw_view["by_track_sec"] = _by_track(report["by_track_sec"], mask)
    raw_view["segments"] = [_segment(seg, mask) for seg in rows[:GUEST_LIST_MAX]]
    raw_view["segments_total"] = len(rows)
    cleaned: GuestEditImpactView = drop_absolute_path_strings(raw_view)
    if markdown:
        return {"markdown": format_edit_impact_markdown(cleaned)}
    return cleaned


def _clip_candidate(raw: Mapping[str, Any], *, exported: bool) -> GuestSocialClipCandidate:
    row = dict(guest_only_keys(raw, CLIP_KEYS))
    for key in CLIP_TEXT_KEYS:
        row[key] = _text(row[key])
    row["reasons"] = [_text(reason) for reason in row["reasons"]]
    return {
        "id": row["id"],
        "track_id": row["track_id"],
        "start": row["start"],
        "end": row["end"],
        "score": row["score"],
        "reasons": row["reasons"],
        "title_suggestion": row["title_suggestion"],
        "caption_suggestion": row["caption_suggestion"],
        "transcript_excerpt": row["transcript_excerpt"],
        "speaker": row["speaker"],
        "review_required": row["review_required"],
        "approved": row["approved"],
        "exported": exported,
    }


def _frozen_social_clips(
    view: Mapping[str, Any], *, approved: bool | None, review_required: bool | None
) -> tuple[list[GuestSocialClipCandidate], int]:
    raw_clips = view.get("social_clips")
    if not isinstance(raw_clips, list):
        return [], 0
    matched: list[GuestSocialClipCandidate] = []
    total = 0
    for item in raw_clips:
        if not isinstance(item, Mapping):
            continue
        clip_approved = bool(item.get("approved", False))
        clip_review = bool(item.get("review_required", True))
        if approved is not None and clip_approved is not approved:
            continue
        if review_required is not None and clip_review is not review_required:
            continue
        total += 1
        if len(matched) < GUEST_LIST_MAX:
            normalized = {
                "id": item.get("id"),
                "track_id": item.get("track_id"),
                "start": float(item.get("start") or 0.0),
                "end": float(item.get("end") or 0.0),
                "score": float(item.get("score") or 0.0),
                "reasons": list(item.get("reasons") or []),
                "title_suggestion": item.get("title_suggestion"),
                "caption_suggestion": item.get("caption_suggestion"),
                "transcript_excerpt": item.get("transcript_excerpt"),
                "speaker": item.get("speaker"),
                "review_required": clip_review,
                "approved": clip_approved,
            }
            matched.append(
                _clip_candidate(
                    normalized, exported=bool(item.get("exported") or item.get("exported_path"))
                )
            )
    return matched, total


def guest_social_clip_view(
    ws: ProjectWorkspace,
    *,
    approved: bool | None,
    review_required: bool | None,
    row: Mapping[str, Any] | None = None,
) -> GuestSocialClipsView:
    """The project's social clip candidates, optionally by approval or review state."""
    snap = snapshot_for_share(row, ws) if row is not None else None
    if snap is not None:
        clips, total = _frozen_social_clips(
            snap["view"], approved=approved, review_required=review_required
        )
    else:
        found = list_social_clips(ws.project, approved=approved, review_required=review_required)
        clips = [
            _clip_candidate(clip.model_dump(), exported=bool(clip.exported_path))
            for clip in found[:GUEST_LIST_MAX]
        ]
        total = len(found)
    cleaned_clips: list[GuestSocialClipCandidate] = drop_absolute_path_strings(clips)
    return {"clips": cleaned_clips, "total": total}


def guest_deliver_status_view(
    ws: ProjectWorkspace,
    *,
    row: Mapping[str, Any] | None = None,
) -> GuestDeliverStatusView:
    """Deliver output rows, skips, and Next for an Editor link (omits listen and clips)."""
    from podcast_mcp.services.document import DeliverService

    _ = row
    view = DeliverService(ws).status(role="editor").model_dump()
    cleaned: GuestDeliverStatusView = drop_absolute_path_strings(view)
    return cleaned

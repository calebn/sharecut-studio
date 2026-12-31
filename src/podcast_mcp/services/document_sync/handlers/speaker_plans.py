"""Document-plane speaker plans, splits, lane moves and lane merges, each one credited History step."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict
from typing import Any

from podcast_mcp.edits.lane_merge import lane_label, merge_lane
from podcast_mcp.edits.speaker_plans import (
    MISMATCH,
    PlanCounts,
    SplitCounts,
    apply_changes,
    check_current,
    check_split_current,
    read_plan,
    read_split_plan,
    restart_grace,
)
from podcast_mcp.edits.speaker_split import LaneSpanMove, move_lane_span, split_track_by_speaker
from podcast_mcp.engines.waveform_media import schedule_track_waveforms
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync.errors import DocumentConflictError
from podcast_mcp.util.coded_error import CodedError, CodedValueError


def _conflict(exc: CodedError) -> DocumentConflictError:
    return DocumentConflictError.wrapping(exc, code=exc.code)


def apply_speaker_plan(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    """Apply the stored plan the item names, if the words it was computed from are unchanged.

    The sha256, the counts and the inputs are checked before any word changes, so a plan
    that was edited, relabelled or outdated is refused and the item stays pending.
    """
    kind = p["kind"]
    try:
        plan = read_plan(ws.project, kind, p["plan_digest"])
        if plan.counts != PlanCounts.model_validate(p["counts"]):
            raise CodedValueError("The counts on this item are not the plan's", code=MISMATCH)
    except CodedError as exc:
        raise _conflict(exc) from exc

    def mutate(project: EpisodeProject) -> None:
        try:
            check_current(project, plan)
            apply_changes(project, plan.changes)
        except CodedError as exc:
            raise _conflict(exc) from exc

    ws.mutate(f"before speaker {kind}", f"after speaker {kind}", mutate)
    restart_grace(ws.project, kind, p["plan_digest"])
    return {**plan.report, "dry_run": False}


def split_speakers(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    """Split the track with the voices the stored plan heard, if its recording is unchanged."""
    try:
        plan = read_split_plan(ws.project, p["plan_digest"])
        shown = (p["track_id"], p["names"], SplitCounts.model_validate(p["counts"]))
        if (plan.track_id, plan.names, plan.counts()) != shown:
            raise CodedValueError("The speakers on this item are not the plan's", code=MISMATCH)
    except CodedError as exc:
        raise _conflict(exc) from exc

    def mutate(project: EpisodeProject) -> Mapping[str, Any]:
        try:
            check_split_current(project, plan)
            return split_track_by_speaker(
                project,
                plan.track_id,
                plan.attribution,
                media_identity=plan.media,
                names=plan.names,
                crosstalk_mode=p["crosstalk_mode"],
                room_tone_fill=p["room_tone_fill"],
            )
        except CodedError as exc:
            raise _conflict(exc) from exc

    result = ws.mutate(
        "before split speakers",
        "after split speakers",
        mutate,
        operation="split_speakers",
        params={
            "track_id": plan.track_id,
            "speaker_count": len(plan.names),
            "crosstalk_mode": p["crosstalk_mode"],
            "room_tone_fill": p["room_tone_fill"],
        },
    )
    restart_grace(ws.project, "split", p["plan_digest"])
    for lane in result["lanes"][1:]:
        track = ws.project.track_by_id(lane["track_id"])
        if track is not None:
            schedule_track_waveforms(ws.project, track, defaults=ws.effective_config())
    return {**result, "history_head_id": ws.project.history.head_id()}


def move_lane_span_command(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    """Move a source span between sibling lanes, computed at approval from the lanes as they are."""
    move = LaneSpanMove(p["from_lane"], p["to_lane"], p["source_start"], p["source_end"])
    result = ws.mutate(
        f"before move lane span on {move.from_lane}",
        f"after move lane span to {move.to_lane}",
        lambda project: move_lane_span(project, move, defaults=ws.effective_config()),
        operation="move_lane_span",
        params=asdict(move),
    )
    return {**result, "history_head_id": ws.project.history.head_id()}


def merge_speaker_lane(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    """Merge one lane of a split into another, worked out at approval from the lanes as they are."""
    lanes = {"from_lane": p["from_lane"], "to_lane": p["to_lane"]}
    names = {f"{end}_label": lane_label(ws.project, p[f"{end}_lane"]) for end in ("from", "to")}
    result = ws.mutate(
        f"before merge lane {p['from_lane']}",
        f"after merge lane into {p['to_lane']}",
        lambda project: merge_lane(project, **lanes, defaults=ws.effective_config()),
        operation="merge_speaker_lane",
        params={**lanes, **names},
    )
    return {**result, "history_head_id": ws.project.history.head_id()}

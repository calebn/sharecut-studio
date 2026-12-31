"""Submits shared by MCP tools and their CLI commands.

Each returns the reply, or raises ``HeldForHost`` once the item waits for the host.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.edits.review_gate import ReviewStatus
from podcast_mcp.edits.speaker_plans import SpeakerPlan, SplitPlan
from podcast_mcp.models import SpeakerSplitCrosstalk
from podcast_mcp.services.app import ProjectWorkspace, ReviewGateService
from podcast_mcp.services.document_sync.held_runs import prepare_unless_held
from podcast_mcp.services.document_sync.host_submit import submit_host_command_result
from podcast_mcp.services.media import (
    PLAN_COMMAND,
    SPLIT_COMMAND,
    GlossaryLearnService,
    SpeakerPlanService,
    TranscriptPrecorrectService,
    applied_report,
)
from podcast_mcp.util.tracks import resolve_track


def submit_gate_stamp(
    gate: ReviewGateService,
    status: ReviewStatus,
    text: str | None,
    *,
    expected_fingerprint: str | None = None,
) -> Mapping[str, Any]:
    payload = gate.stamp_payload(status, text, expected_fingerprint=expected_fingerprint)
    return submit_host_command_result(gate.ws.path, "StampReviewGate", payload)


def submit_vocabulary(
    ws: ProjectWorkspace,
    *,
    terms: list[str],
    guest_names: list[str],
    base_revision: str | None,
    base_terms: list[str] | None = None,
    base_guest_names: list[str] | None = None,
) -> Mapping[str, Any]:
    service = TranscriptPrecorrectService(ws)
    if not service.check_vocabulary(
        terms=terms, guest_names=guest_names, base_revision=base_revision
    ):
        return service.get_vocabulary()
    return submit_host_command_result(
        ws.path,
        "SetTranscriptVocabulary",
        {
            "terms": terms,
            "guest_names": guest_names,
            "base_revision": base_revision,
            "base_terms": base_terms,
            "base_guest_names": base_guest_names,
        },
    )


def submit_glossary_add(ws: ProjectWorkspace, heard: str, corrected: str) -> Mapping[str, Any]:
    if (known := GlossaryLearnService(ws).preflight_add(heard, corrected)) is not None:
        return known
    return submit_host_command_result(
        ws.path,
        "AddGlossaryEntry",
        {"heard": heard, "corrected": corrected},
    )


def submit_glossary_remove(ws: ProjectWorkspace, entry_id: str) -> Mapping[str, Any]:
    if (row := GlossaryLearnService(ws).entry(entry_id)) is None:
        return {"removed": False, "entry": None}
    return submit_host_command_result(
        ws.path,
        "RemoveGlossaryEntry",
        {"entry_id": entry_id, "match": row["match"], "replace": row["replace"]},
    )


def submit_speaker_plan(plans: SpeakerPlanService, plan: SpeakerPlan) -> Mapping[str, Any]:
    if not plan.changes:
        return applied_report(plan)
    plans.refuse_if_stale(plan)
    return submit_host_command_result(
        plans.ws.path,
        PLAN_COMMAND,
        {
            "kind": plan.kind,
            "plan_digest": plans.keep(plan),
            "counts": plan.counts.model_dump(),
        },
    )


def submit_speaker_split(
    plans: SpeakerPlanService,
    plan: SplitPlan,
    *,
    crosstalk_mode: SpeakerSplitCrosstalk,
    room_tone_fill: bool,
) -> Mapping[str, Any]:
    plans.refuse_if_split_stale(plan)
    return submit_host_command_result(
        plans.ws.path,
        SPLIT_COMMAND,
        {
            "track_id": plan.track_id,
            "plan_digest": plans.keep(plan),
            "counts": plan.counts().model_dump(),
            "names": plan.names,
            "crosstalk_mode": crosstalk_mode,
            "room_tone_fill": room_tone_fill,
        },
    )


def submit_lane_move(
    ws: ProjectWorkspace,
    from_lane: str,
    to_lane: str,
    *,
    source_start: float,
    source_end: float,
) -> Mapping[str, Any]:
    SpeakerPlanService(ws).check_move(from_lane, to_lane, source_start, source_end)
    return submit_host_command_result(
        ws.path,
        "MoveLaneSpan",
        {
            "from_lane": from_lane,
            "to_lane": to_lane,
            "source_start": source_start,
            "source_end": source_end,
        },
    )


def submit_lane_merge(ws: ProjectWorkspace, from_lane: str, to_lane: str) -> Mapping[str, Any]:
    SpeakerPlanService(ws).check_merge(from_lane, to_lane)
    return submit_host_command_result(
        ws.path, "MergeSpeakerLane", {"from_lane": from_lane, "to_lane": to_lane}
    )


def submit_debleed(ws: ProjectWorkspace, *, force: bool) -> Mapping[str, Any]:
    payload = {"force": force}
    prepare_unless_held(ws.path, "DebleedTracks", payload)
    return submit_host_command_result(ws.path, "DebleedTracks", payload)


def submit_track_debleed(
    ws: ProjectWorkspace,
    *,
    track_id: str | None,
    speaker: str | None,
    enabled: bool,
) -> Mapping[str, Any]:
    resolved = resolve_track(ws.project, track_id=track_id, speaker=speaker)
    payload = {"track_id": resolved, "enabled": enabled}
    prepare_unless_held(ws.path, "SetTrackDebleed", payload)
    return submit_host_command_result(ws.path, "SetTrackDebleed", payload)

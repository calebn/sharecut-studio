"""Compute, preview and store the speaker plans the gate and attribution tools hold."""

from __future__ import annotations

import re
from typing import Any, Literal, cast

from typing_extensions import TypedDict

from podcast_mcp.edits.speaker_plans import (
    MISMATCH,
    STALE,
    PlanKind,
    SpeakerPlan,
    check_current,
    count_changes,
    current_inputs,
    diff_changes,
    drop_orphan_plans,
    read_plan,
    write_plan,
)
from podcast_mcp.edits.speaker_split import LaneSpanMove, move_lane_span
from podcast_mcp.engines.speaker_id import (
    label_track_home_speaker,
    resolve_speaker_backend,
    run_speaker_attribution,
)
from podcast_mcp.project.transcript_context import load_transcript_context
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import ProgressReporter, resolve_progress

PLAN_COMMAND: Literal["ApplySpeakerPlan"] = "ApplySpeakerPlan"
__all__ = [
    "PLAN_COMMAND",
    "PlanKind",
    "SpeakerPlanReply",
    "SpeakerPlanService",
    "applied_report",
    "preview_report",
]
_CHANGED_COUNTERS = ("words_suppressed", "attributions_changed")


class SpeakerPlanReply(TypedDict, total=False):
    """The gate or attribution report of a plan, with the preview's token when it has one."""

    dry_run: bool
    plan_token: str | None
    backend: str
    expected_speaker_count: int | None
    speaker_count_source: str | None
    speaker_count_warning: str | None
    words_would_suppress: int
    words_suppressed: int
    tracks: list[dict[str, Any]]
    ran: bool
    skipped_reason: str | None
    profiles: list[str]
    windows_scored: int
    attributions_would_change: int
    attributions_changed: int
    scores: list[dict[str, Any]]


class SpeakerPlanService:
    def __init__(self, workspace: ProjectWorkspace) -> None:
        self.ws = workspace

    def plan(
        self,
        kind: PlanKind,
        *,
        track_id: str | None = None,
        progress: ProgressReporter | None = None,
    ) -> SpeakerPlan:
        """Run the gate or attribution on a copy of the project and keep the words it changed.

        Nothing is locked and nothing is saved, so the model work never holds the project. The
        inputs are read before the run; if a recording or a voiceprint changes during it (the
        attribution's own first enrollment does), the plan is computed once more.
        """
        project = self.ws.project
        ctx = load_transcript_context(project.workspace_path(), defaults=self.ws.effective_config())
        reporter = resolve_progress(progress)
        for _ in range(2):
            inputs = current_inputs(project, kind, track_id)
            work = project.model_copy(deep=True)
            if kind == "gate":
                report = label_track_home_speaker(
                    work,
                    ctx.speaker_id,
                    resolve_speaker_backend(),
                    track_ids=[track_id] if track_id else None,
                    dry_run=False,
                    progress=reporter,
                )
            else:
                report = run_speaker_attribution(work, ctx, dry_run=False, progress=reporter)
            if current_inputs(project, kind, track_id) == inputs:
                changes = diff_changes(project, work)
                return SpeakerPlan(
                    kind=kind,
                    inputs=inputs,
                    changes=changes,
                    counts=count_changes(project, changes),
                    report=report,
                )
        raise CodedValueError(
            "A recording or a voiceprint kept changing while the plan was computed", code=STALE
        )

    def stored(self, kind: PlanKind, track_id: str | None, token: str) -> SpeakerPlan:
        if not re.fullmatch(r"[0-9a-f]{64}", token):
            raise CodedValueError("plan_token is not one a dry run returned", code=MISMATCH)
        plan = read_plan(self.ws.project, kind, token)
        if plan.inputs.track_id != track_id:
            raise CodedValueError("This plan_token was computed for another track", code=MISMATCH)
        return plan

    def check_move(self, from_lane: str, to_lane: str, start: float, end: float) -> None:
        """Raise what the move would raise, on a copy, so a move that cannot run is never held."""
        move_lane_span(
            self.ws.project.model_copy(deep=True), LaneSpanMove(from_lane, to_lane, start, end)
        )

    def pending_digests(self) -> set[str]:
        return {
            str(e.command_proposal.payload.get("plan_digest"))
            for e in self.ws.project.edit_decisions
            if e.command_proposal is not None and e.command_proposal.command_type == PLAN_COMMAND
        }

    def keep(self, plan: SpeakerPlan) -> str:
        """Store ``plan`` for a preview or a hold, first dropping old plans nothing names."""
        drop_orphan_plans(self.ws.project, self.pending_digests())
        return write_plan(self.ws.project, plan)

    def refuse_if_stale(self, plan: SpeakerPlan) -> None:
        """Refuse before holding a plan the project has already moved past."""
        self.ws.reload()
        check_current(self.ws.project, plan)


def preview_report(plan: SpeakerPlan, token: str | None) -> SpeakerPlanReply:
    """The dry-run reply: the report of an apply with nothing applied, and the plan's token."""
    report = {**plan.report, "dry_run": True}
    for key in _CHANGED_COUNTERS:
        if key in report:
            report[key] = 0
    if "tracks" in report:
        report["tracks"] = [{**t, "words_suppressed": 0} for t in report["tracks"]]
    return cast(SpeakerPlanReply, {**report, "plan_token": token})


def applied_report(plan: SpeakerPlan) -> SpeakerPlanReply:
    return cast(SpeakerPlanReply, {**plan.report, "dry_run": False})

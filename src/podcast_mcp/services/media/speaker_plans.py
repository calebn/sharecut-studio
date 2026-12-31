"""Compute, preview and store the speaker plans the gate and attribution tools hold."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from typing import Any, Literal, cast

from typing_extensions import TypedDict

from podcast_mcp.edits.lane_merge import merge_lane
from podcast_mcp.edits.speaker_plans import (
    MISMATCH,
    STALE,
    PlanKind,
    SpeakerPlan,
    SplitPlan,
    VoiceSamples,
    check_current,
    check_split_current,
    count_changes,
    current_inputs,
    diff_changes,
    drop_orphan_plans,
    read_plan,
    read_split_plan,
    recording_key,
    restart_grace,
    split_plan_heard,
    write_plan,
)
from podcast_mcp.edits.speaker_split import LaneSpanMove, move_lane_span
from podcast_mcp.engines.models.speaker_ecapa import speaker_ecapa_id
from podcast_mcp.engines.speaker_id import (
    label_track_home_speaker,
    resolve_speaker_backend,
    run_speaker_attribution,
)
from podcast_mcp.engines.vad_silero import get_shared_vad
from podcast_mcp.project.transcript_context import load_transcript_context
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.restore_on_demand import restore_freed
from podcast_mcp.services.media.speaker import SpeakerService
from podcast_mcp.services.media.speaker_results import AttributionSummary
from podcast_mcp.util.coded_error import CodedError, CodedValueError
from podcast_mcp.util.progress import ProgressReporter, resolve_progress
from podcast_mcp.util.project_state import current_cancel_check
from podcast_mcp.util.write_failure import is_not_writable, project_write_failed

PLAN_COMMAND: Literal["ApplySpeakerPlan"] = "ApplySpeakerPlan"
SPLIT_COMMAND: Literal["SplitSpeakers"] = "SplitSpeakers"
__all__ = [
    "PLAN_COMMAND",
    "SPLIT_COMMAND",
    "PlanKind",
    "SpeakerPlanReply",
    "SpeakerPlanService",
    "SplitPreview",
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


class SplitPreview(AttributionSummary):
    plan_token: str | None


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
        project = restore_freed(self.ws, cancel_check=current_cancel_check())
        ctx = load_transcript_context(project, defaults=self.ws.effective_config())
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
        _check_token(token)
        plan = read_plan(self.ws.project, kind, token)
        if plan.inputs.track_id != track_id:
            raise CodedValueError("This plan_token was computed for another track", code=MISMATCH)
        restart_grace(self.ws.project, kind, token)
        return plan

    def split_plan(
        self,
        track_id: str,
        *,
        speaker_count: int | None = None,
        names: Sequence[str] | None = None,
        enrollment: Mapping[str, Sequence[tuple[float, float]]] | None = None,
        progress: ProgressReporter | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> SplitPlan:
        """Hear who speaks on ``track_id`` without holding the project."""
        restore_freed(self.ws, cancel_check=cancel_check or current_cancel_check())
        recording = recording_key(self.ws.project, track_id)
        speakers, media, attribution = SpeakerService(self.ws).attribute_split(
            track_id,
            speaker_count=speaker_count,
            names=names,
            enrollment=enrollment,
            progress=progress,
            cancel_check=cancel_check,
        )
        return SplitPlan(
            track_id=track_id,
            media=media,
            recording=recording,
            names=speakers,
            attribution=attribution,
            samples=_samples(speakers, enrollment),
            heard_by=_listeners(attribution.backend),
        )

    def heard_split(
        self,
        track_id: str,
        *,
        speaker_count: int | None = None,
        names: Sequence[str] | None = None,
        enrollment: Mapping[str, Sequence[tuple[float, float]]] | None = None,
        progress: ProgressReporter | None = None,
        cancel_check: Callable[[], bool] | None = None,
    ) -> SplitPlan:
        """:meth:`split_plan`, without listening again to what a preview heard already.

        Only the names may differ from that preview: they go to its voices in their order.
        """
        speakers, backend = SpeakerService(self.ws).check_split(
            track_id, speaker_count=speaker_count, names=names, enrollment=enrollment
        )
        heard = split_plan_heard(
            self.ws.project,
            track_id,
            count=len(speakers),
            samples=_samples(speakers, enrollment),
            heard_by=_listeners(backend.name()),
        )
        if heard is not None:
            return heard.model_copy(update={"names": speakers})
        return self.split_plan(
            track_id,
            speaker_count=speaker_count,
            names=names,
            enrollment=enrollment,
            progress=progress,
            cancel_check=cancel_check,
        )

    def stored_split(
        self,
        track_id: str,
        token: str,
        *,
        speaker_count: int | None = None,
        names: list[str] | None = None,
    ) -> SplitPlan:
        """The plan a split dry run stored, refused if the caller now asks for other voices."""
        _check_token(token)
        plan = read_split_plan(self.ws.project, token)
        if plan.track_id != track_id:
            raise CodedValueError("This plan_token was computed for another track", code=MISMATCH)
        if speaker_count not in (None, len(plan.names)) or (names and names != plan.names):
            raise CodedValueError(
                "This plan_token was computed for other speakers; run the dry run again",
                code=MISMATCH,
            )
        restart_grace(self.ws.project, "split", token)
        return plan

    def preview_split(self, plan: SplitPlan) -> SplitPreview:
        summary = SpeakerService(self.ws).preview_split(plan.track_id, plan.attribution, plan.names)
        return {**summary, "plan_token": self.preview_token(plan)}

    def preview_token(self, plan: SpeakerPlan | SplitPlan) -> str | None:
        """Store a dry run's plan; null when the project folder cannot be written."""
        try:
            return self.keep(plan)
        except CodedError as exc:
            if exc.__cause__ is None or not is_not_writable(exc.__cause__):
                raise
            return None

    def refuse_if_split_stale(self, plan: SplitPlan) -> None:
        """Refuse before holding a split of a track that was split or given other media since."""
        self.ws.reload()
        check_split_current(self.ws.project, plan)

    def check_move(self, from_lane: str, to_lane: str, start: float, end: float) -> None:
        """Raise what the move would raise, on a copy, so a move that cannot run is never held."""
        move_lane_span(
            self.ws.project.model_copy(deep=True),
            LaneSpanMove(from_lane, to_lane, start, end),
            defaults=self.ws.effective_config(),
        )

    def check_merge(self, from_lane: str, to_lane: str) -> None:
        """Raise what the merge would raise, on a copy, so one that cannot run is never held."""
        merge_lane(
            self.ws.project.model_copy(deep=True),
            from_lane,
            to_lane,
            defaults=self.ws.effective_config(),
        )

    def pending_digests(self) -> set[str]:
        return {
            str(e.command_proposal.payload.get("plan_digest"))
            for e in self.ws.project.edit_decisions
            if e.command_proposal is not None
            and e.command_proposal.command_type in (PLAN_COMMAND, SPLIT_COMMAND)
        }

    def keep(self, plan: SpeakerPlan | SplitPlan) -> str:
        """Write ``plan`` first, then drop old plans outside pending holds and this digest."""
        try:
            digest = write_plan(self.ws.project, plan)
            drop_orphan_plans(self.ws.project, self.pending_digests() | {digest})
            return digest
        except OSError as exc:
            if (failure := project_write_failed(exc, self.ws.path.parent)) is None:
                raise
            raise failure from exc

    def refuse_if_stale(self, plan: SpeakerPlan) -> None:
        """Refuse before holding a plan the project has already moved past."""
        self.ws.reload()
        check_current(self.ws.project, plan)


def _listeners(backend: str) -> str:
    """The models that tell voices apart, so another one hears a recording again."""
    vad = "no speech detector" if get_shared_vad() is None else "speech detector"
    return f"{backend}, {speaker_ecapa_id()}, {vad}"


def _samples(
    speakers: list[str], enrollment: Mapping[str, Sequence[tuple[float, float]]] | None
) -> VoiceSamples:
    return {
        speakers.index(name): [(float(start), float(end)) for start, end in spans]
        for name, spans in (enrollment or {}).items()
    }


def _check_token(token: str) -> None:
    if not re.fullmatch(r"[0-9a-f]{64}", token):
        raise CodedValueError("plan_token is not one a dry run returned", code=MISMATCH)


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

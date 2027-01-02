"""Domain proposers and appliers for reviewable pending chapter, ducking, and envelope ops."""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.chapter_rules import chapter_edit_refusal
from podcast_mcp.edits.chapters import add_chapter, validate_chapter_inputs
from podcast_mcp.edits.cut_labels import cut_label
from podcast_mcp.edits.cut_policy import SAFETY_LABELS, action_for_safety_observation
from podcast_mcp.edits.ducking import DuckingPlans, plan_ducking
from podcast_mcp.edits.edit_author import current_queued_under
from podcast_mcp.edits.edit_log_archive import archive_decision
from podcast_mcp.edits.edit_reasons import (
    NL_CHAPTER_REASON,
    NL_DUCKING_REASON,
    NL_ENVELOPE_REASON,
)
from podcast_mcp.edits.envelopes import (
    ENVELOPE_CHANGED_CODE,
    apply_envelopes,
    envelope_matches_baseline,
    validate_envelope_point_times,
)
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.models import (
    ChapterProposal,
    DuckingProposal,
    EditDecision,
    EditDecisionType,
    EditTimebase,
    EnvelopePoint,
    EnvelopeProposal,
    EpisodeProject,
)
from podcast_mcp.util.coded_error import CodedValueError


@dataclass(frozen=True)
class HeldEdit:
    """A pending cut Approve all left in the list, with the reason the list shows."""

    edit_id: str
    label: str
    reason: str
    code: str = ""

    @property
    def audio_overridable(self) -> bool:
        return self.code == "needs_confirmation" or (
            self.code in SAFETY_LABELS
            and action_for_safety_observation(self.code, "ripple").acoustic_override
        )


PENDING_OP_TYPES = frozenset(
    {
        EditDecisionType.ADD_CHAPTER,
        EditDecisionType.APPLY_DUCKING,
        EditDecisionType.SET_ENVELOPE,
    }
)

_DUCKING_OPTION_KEYS = frozenset(
    {
        "music_track_id",
        "attack_sec",
        "hold_sec",
        "release_sec",
        "min_gap_sec",
        "min_speech_sec",
        "expected_plan_token",
        "expected_points",
    }
)


def is_pending_op(decision: EditDecision) -> bool:
    """True when ``decision`` is a reviewable chapter, ducking, or envelope proposal."""
    return decision.type in PENDING_OP_TYPES


def is_non_source(decision: EditDecision) -> bool:
    """True when ``decision`` is a split or pending op that has no source-cut audio offer."""
    return (
        decision.type in (EditDecisionType.SPLIT, EditDecisionType.COMMAND)
        or decision.type in PENDING_OP_TYPES
    )


def require_track_id(decision: EditDecision) -> str:
    """Return ``decision.track_id`` when present, else raise ``missing_track_id``."""
    if decision.track_id is None:
        raise CodedValueError(
            f"Decision {decision.id!r} ({decision.type}) has no track_id",
            code="missing_track_id",
        )
    return decision.track_id


def _new_decision_id(prefix: str, project: EpisodeProject) -> str:
    used = {decision.id for decision in project.edit_decisions}
    while True:
        candidate = f"{prefix}_{uuid.uuid4().hex[:8]}"
        if candidate not in used:
            return candidate


def _coerce_points(
    points: Sequence[EnvelopePoint | Mapping[str, Any]],
) -> list[EnvelopePoint]:
    out: list[EnvelopePoint] = []
    for item in points:
        if isinstance(item, EnvelopePoint):
            out.append(item)
        else:
            out.append(EnvelopePoint.model_validate(dict(item)))
    return out


def propose_chapter(
    project: EpisodeProject,
    *,
    time: float,
    title: str,
    end: float | None = None,
    url: str | None = None,
    reason: str = NL_CHAPTER_REASON,
    author: str | None = None,
) -> EditDecision:
    """Append a pending ``ADD_CHAPTER`` decision without mutating ``project.chapters``."""
    valid_time, valid_title = validate_chapter_inputs(time, title, end=end)
    if refusal := chapter_edit_refusal(project.chapters, valid_time, valid_title):
        raise refusal
    valid_end = float(end) if end is not None else None
    try:
        proposal = ChapterProposal(time=valid_time, title=valid_title, end=valid_end, url=url)
    except ValidationError as exc:
        raise CodedValueError(str(exc), code="invalid_chapter") from exc
    decision = EditDecision(
        id=_new_decision_id("chp", project),
        track_id=None,
        type=EditDecisionType.ADD_CHAPTER,
        start=proposal.time,
        end=proposal.end if proposal.end is not None else proposal.time,
        timebase=EditTimebase.TIMELINE,
        reason=reason,
        author=author,
        queued_under=current_queued_under(),
        review_required=True,
        applied=False,
        chapter_proposal=proposal,
    )
    project.edit_decisions.append(decision)
    return decision


def _ducking_span(project: EpisodeProject, plans: DuckingPlans) -> tuple[float, float]:
    regions = [region for track in plans.tracks for region in track.plan.regions]
    if regions:
        return min(start for start, _ in regions), max(end for _, end in regions)
    return 0.0, max(timeline_duration_sec(project), 0.0)


def _resolve_ducking_input(
    proposal: DuckingProposal | None,
    track_ids: Sequence[str] | None,
    dialogue_track_ids: Sequence[str] | None,
    depth_db: float | None,
    options: Mapping[str, Any],
) -> DuckingProposal:
    unknown = sorted(set(options) - _DUCKING_OPTION_KEYS)
    if unknown:
        raise TypeError(f"propose_ducking() got unexpected keyword argument {unknown[0]!r}")
    data: dict[str, Any] = proposal.model_dump() if proposal is not None else {}
    music_track_id = options.get("music_track_id")
    if track_ids is not None:
        data["track_ids"] = list(track_ids)
    elif music_track_id is not None:
        data["track_ids"] = [str(music_track_id)]
    if dialogue_track_ids is not None:
        data["dialogue_track_ids"] = list(dialogue_track_ids)
    if depth_db is not None:
        data["depth_db"] = depth_db
    for key in (
        "attack_sec",
        "hold_sec",
        "release_sec",
        "min_gap_sec",
        "min_speech_sec",
        "expected_plan_token",
    ):
        if key in options and options[key] is not None:
            data[key] = options[key]
    if "expected_points" in options and options["expected_points"] is not None:
        data["expected_points"] = _coerce_points(options["expected_points"])
    try:
        return DuckingProposal.model_validate(data)
    except ValidationError as exc:
        raise CodedValueError(str(exc), code="ducking_bad_param") from exc


def _check_ducking_expected_points(
    project: EpisodeProject,
    target_track_ids: Sequence[str],
    expected_points: Sequence[EnvelopePoint] | None,
    *,
    action_noun: str,
) -> None:
    if expected_points is None:
        return
    raw_expected = [point.model_dump() for point in expected_points]
    for track_id in target_track_ids:
        if not envelope_matches_baseline(project, track_id, raw_expected):
            raise CodedValueError(
                f"Envelope on track {track_id!r} changed since this ducking was planned, "
                f"so {action_noun}.",
                code=ENVELOPE_CHANGED_CODE,
            )


def propose_ducking(
    project: EpisodeProject,
    *,
    defaults: EffectiveConfig,
    proposal: DuckingProposal | None = None,
    track_ids: Sequence[str] | None = None,
    dialogue_track_ids: Sequence[str] | None = None,
    depth_db: float | None = None,
    reason: str = NL_DUCKING_REASON,
    author: str | None = None,
    **options: Any,
) -> EditDecision:
    """Validate ducking via dry-run planning and append a pending ``APPLY_DUCKING`` decision."""
    parsed = _resolve_ducking_input(proposal, track_ids, dialogue_track_ids, depth_db, options)
    plans = plan_ducking(project, parsed.model_dump(exclude_none=True), defaults)
    if parsed.expected_plan_token is not None and parsed.expected_plan_token != plans.token:
        raise CodedValueError(
            "The project changed since this ducking was planned, so no proposal was created.",
            code="document_conflict",
        )
    resolved_tracks = [track.track_id for track in plans.tracks]
    _check_ducking_expected_points(
        project,
        resolved_tracks,
        parsed.expected_points,
        action_noun="no proposal was created",
    )
    span_start, span_end = _ducking_span(project, plans)
    enriched = parsed.model_copy(
        update={
            "target_track_ids": resolved_tracks,
            "resolved_depth_db": plans.depth_db,
            "region_count": sum(len(track.plan.regions) for track in plans.tracks),
            "point_count": sum(len(track.plan.points) for track in plans.tracks),
            "plan_token": plans.token,
        }
    )
    decision = EditDecision(
        id=_new_decision_id("duck", project),
        track_id=resolved_tracks[0] if resolved_tracks else None,
        track_ids=resolved_tracks or None,
        type=EditDecisionType.APPLY_DUCKING,
        start=span_start,
        end=span_end,
        timebase=EditTimebase.TIMELINE,
        reason=reason,
        author=author,
        queued_under=current_queued_under(),
        review_required=True,
        applied=False,
        ducking_proposal=enriched,
    )
    project.edit_decisions.append(decision)
    return decision


def propose_envelope(
    project: EpisodeProject,
    *,
    track_id: str,
    points: Sequence[EnvelopePoint | Mapping[str, Any]],
    expected_points: Sequence[EnvelopePoint | Mapping[str, Any]] | None = None,
    reason: str = NL_ENVELOPE_REASON,
    author: str | None = None,
) -> EditDecision:
    """Validate a volume envelope edit and append a pending ``SET_ENVELOPE`` decision."""
    if project.track_by_id(track_id) is None:
        raise CodedValueError(
            f"Volume envelope track {track_id!r} no longer exists",
            code="envelope_track_missing",
        )
    try:
        parsed_points = _coerce_points(points)
        parsed_expected = _coerce_points(expected_points) if expected_points is not None else None
        proposal = EnvelopeProposal(
            track_id=track_id,
            points=parsed_points,
            expected_points=parsed_expected,
            point_count=len(parsed_points),
        )
    except ValidationError as exc:
        raise CodedValueError(str(exc), code="invalid_envelope_proposal") from exc

    raw_points = [point.model_dump() for point in proposal.points]
    validate_envelope_point_times(
        project, proposal.track_id, raw_points, timeline_duration_sec(project)
    )
    if proposal.expected_points is not None and not envelope_matches_baseline(
        project,
        proposal.track_id,
        [point.model_dump() for point in proposal.expected_points],
    ):
        raise CodedValueError(
            f"Envelope on track {proposal.track_id!r} changed since this edit started, so the "
            "proposal was not created.",
            code=ENVELOPE_CHANGED_CODE,
        )
    if proposal.points:
        span_start = min(point.time for point in proposal.points)
        span_end = max(point.time for point in proposal.points)
    else:
        span_start = 0.0
        span_end = max(timeline_duration_sec(project), 0.0)
    decision = EditDecision(
        id=_new_decision_id("env", project),
        track_id=proposal.track_id,
        type=EditDecisionType.SET_ENVELOPE,
        start=span_start,
        end=span_end,
        timebase=EditTimebase.TIMELINE,
        reason=reason,
        author=author,
        queued_under=current_queued_under(),
        review_required=True,
        applied=False,
        envelope_proposal=proposal,
    )
    project.edit_decisions.append(decision)
    return decision


def _apply_chapter_op(
    project: EpisodeProject, decision: EditDecision, operation: str | None
) -> None:
    proposal = decision.chapter_proposal
    if proposal is None:
        raise CodedValueError(
            f"Pending chapter decision {decision.id!r} is missing chapter_proposal",
            code="invalid_pending_op",
        )
    add_chapter(project, proposal.time, proposal.title, image_url=proposal.url)
    decision.applied = True
    params: dict[str, Any] = {"time": proposal.time, "title": proposal.title}
    if proposal.end is not None:
        params["end"] = proposal.end
    if proposal.url is not None:
        params["url"] = proposal.url
    archive_decision(
        project,
        decision,
        operation=operation or "add_chapter",
        timeline_start=decision.start,
        timeline_end=decision.end,
        track_ids=[],
        params=params,
    )


def _apply_ducking_op(
    project: EpisodeProject,
    decision: EditDecision,
    defaults: EffectiveConfig,
    operation: str | None,
) -> None:
    proposal = decision.ducking_proposal
    if proposal is None:
        raise CodedValueError(
            f"Pending ducking decision {decision.id!r} is missing ducking_proposal",
            code="invalid_pending_op",
        )
    plans = plan_ducking(project, proposal.model_dump(exclude_none=True), defaults)
    if proposal.expected_plan_token is not None and proposal.expected_plan_token != plans.token:
        raise CodedValueError(
            "The project changed since this ducking was planned, so nothing was applied.",
            code="document_conflict",
        )
    target_ids = [track.track_id for track in plans.tracks]
    _check_ducking_expected_points(
        project,
        target_ids,
        proposal.expected_points,
        action_noun="nothing was applied",
    )
    if plans.changed:
        apply_envelopes(
            project,
            {
                track.track_id: [pt._asdict() for pt in track.plan.points]
                for track in plans.tracks
                if track.changed
            },
        )
    decision.applied = True
    archive_decision(
        project,
        decision,
        operation=operation or "apply_ducking",
        timeline_start=decision.start,
        timeline_end=decision.end,
        track_ids=target_ids,
        params={
            "plan_token": plans.token,
            "depth_db": plans.depth_db,
            "changed": plans.changed,
            "track_ids": target_ids,
        },
    )


def _apply_envelope_op(
    project: EpisodeProject, decision: EditDecision, operation: str | None
) -> None:
    proposal = decision.envelope_proposal
    if proposal is None:
        raise CodedValueError(
            f"Pending envelope decision {decision.id!r} is missing envelope_proposal",
            code="invalid_pending_op",
        )
    if project.track_by_id(proposal.track_id) is None:
        raise CodedValueError(
            f"Volume envelope track {proposal.track_id!r} no longer exists",
            code="envelope_track_missing",
        )
    if proposal.expected_points is not None and not envelope_matches_baseline(
        project,
        proposal.track_id,
        [point.model_dump() for point in proposal.expected_points],
    ):
        raise CodedValueError(
            f"Envelope on track {proposal.track_id!r} changed since this edit started, so the "
            "edit was not applied.",
            code=ENVELOPE_CHANGED_CODE,
        )
    apply_envelopes(
        project,
        {proposal.track_id: [point.model_dump() for point in proposal.points]},
    )
    decision.applied = True
    archive_decision(
        project,
        decision,
        operation=operation or "set_envelope",
        timeline_start=decision.start,
        timeline_end=decision.end,
        track_ids=[proposal.track_id],
        params={"track_id": proposal.track_id, "point_count": len(proposal.points)},
    )


def apply_pending_op(
    project: EpisodeProject,
    decision: EditDecision,
    *,
    defaults: EffectiveConfig,
    operation: str | None = None,
) -> None:
    """Apply one pending chapter, ducking, or envelope proposal and record it in ``edit_log``."""
    if decision.type == EditDecisionType.ADD_CHAPTER:
        _apply_chapter_op(project, decision, operation)
        return
    if decision.type == EditDecisionType.APPLY_DUCKING:
        _apply_ducking_op(project, decision, defaults, operation)
        return
    if decision.type == EditDecisionType.SET_ENVELOPE:
        _apply_envelope_op(project, decision, operation)
        return
    raise CodedValueError(
        f"Decision {decision.id!r} has type {decision.type!r}, not a pending op",
        code="invalid_pending_op",
    )


def apply_pending_ops(
    project: EpisodeProject,
    decisions: Sequence[EditDecision],
    defaults: EffectiveConfig,
    held_out: list[HeldEdit] | None = None,
) -> set[str]:
    """Apply all ``decisions`` in order and return their IDs.

    When ``held_out`` is given, a ``CodedValueError`` on one proposal records a
    ``HeldEdit``, leaves that proposal pending without mutating project state for
    it, and continues with the remaining proposals. Without ``held_out``, the first
    error propagates so the caller's atomic copy is discarded.
    """
    if not decisions:
        return set()
    # Copy mix on demand so _cut_copy can keep MixSection shared for source-only cuts.
    project.mix = project.mix.model_copy(
        update={"automation_envelopes": list(project.mix.automation_envelopes)}
    )
    applied_ids: set[str] = set()
    for decision in decisions:
        if held_out is None:
            apply_pending_op(project, decision, defaults=defaults)
            applied_ids.add(decision.id)
            continue
        saved_envelopes = list(project.mix.automation_envelopes)
        saved_chapters = list(project.editorial.chapters)
        saved_log_len = len(project.editorial.edit_log)
        saved_applied = decision.applied
        try:
            apply_pending_op(project, decision, defaults=defaults)
        except CodedValueError as exc:
            project.mix.automation_envelopes = saved_envelopes
            project.editorial.chapters = saved_chapters
            del project.editorial.edit_log[saved_log_len:]
            decision.applied = saved_applied
            held_out.append(HeldEdit(decision.id, cut_label(project, decision), str(exc), exc.code))
            continue
        applied_ids.add(decision.id)
    return applied_ids

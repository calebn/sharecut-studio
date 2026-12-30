"""Apply sealed exact ranges, punched or rippled."""

from __future__ import annotations

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits import cut_effects, cut_safety
from podcast_mcp.edits.audio_check_override import is_human_intent
from podcast_mcp.edits.cut_holds import CompletedHoldContext, _completed_holds
from podcast_mcp.edits.project_copy import adopt_cut_copy
from podcast_mcp.edits.project_copy import cut_copy as _cut_copy
from podcast_mcp.edits.range_punch import archive_range_edits, write_range_edits
from podcast_mcp.edits.range_ripple import (
    plan_range_ripples,
    record_range_ripples,
    ripples_in_edit_time,
)
from podcast_mcp.edits.ripple import RippledSpan
from podcast_mcp.edits.source_removals import ScopeChangedAtApproval
from podcast_mcp.edits.timeline_ops import _write_ripple_delete
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.models import CutIntent, EditDecision, EditDecisionType, EpisodeProject
from podcast_mcp.util.batch_scope import batch_scope
from podcast_mcp.util.coded_error import CodedValueError


def _range_candidate(
    project: EpisodeProject,
    edits: list[EditDecision],
    *,
    application_intent: CutIntent = CutIntent.PROGRAMMATIC,
    defaults: EffectiveConfig,
) -> EpisodeProject:
    rippled = [edit for edit in edits if ripples_in_edit_time(edit)]
    punched = [edit for edit in edits if not ripples_in_edit_time(edit)]
    base = (
        _punch_range_candidate(
            project, punched, application_intent=application_intent, defaults=defaults
        )
        if punched or not rippled
        else project
    )
    if not rippled:
        return base
    return _ripple_ranges(
        project, base, rippled, application_intent=application_intent, defaults=defaults
    )


def _ripple_ranges(
    published: EpisodeProject,
    base: EpisodeProject,
    edits: list[EditDecision],
    *,
    application_intent: CutIntent,
    defaults: EffectiveConfig,
) -> EpisodeProject:
    candidate = _cut_copy(base)
    plan = plan_range_ripples(published, edits, defaults=defaults)
    removal, speech = plan.removal, plan.speech
    spans: list[RippledSpan] = []
    _write_ripple_delete(
        candidate,
        removal,
        record_log=False,
        cut_speech=speech,
        defaults=defaults,
        spans_out=spans,
    )
    record_range_ripples(candidate, plan, spans)
    held = _completed_holds(
        base,
        candidate,
        frozenset(edit.id for edit in edits),
        defaults=defaults,
        context=CompletedHoldContext(
            peers=cut_safety.PeerObservations(None, speech),
            owned=True,
            manual_ids=frozenset(
                edit.id
                for edit in edits
                if is_human_intent(application_intent) or is_human_intent(edit.boundary_intent)
            ),
            mode="ripple",
        ),
    )
    if held:
        raise ScopeChangedAtApproval.for_project(published, held, edits)
    receipts = cut_effects.complete_effect_receipts(base, candidate, edits, removal=removal)
    if receipts:
        raise ScopeChangedAtApproval.for_project(published, receipts, edits)
    return candidate


def _punch_range_candidate(
    project: EpisodeProject,
    edits: list[EditDecision],
    *,
    application_intent: CutIntent = CutIntent.PROGRAMMATIC,
    defaults: EffectiveConfig,
) -> EpisodeProject:
    published = project
    plans = [(edit, edit.exact_range) for edit in edits if edit.exact_range is not None]
    if any(not target.clips for _, target in plans):
        raise CodedValueError(
            "No audible media in this range. Select a range that contains audio.",
            code="no_audible_media",
        )
    project = _cut_copy(project)
    if any(edit.type == EditDecisionType.REMOVE for edit, _target in plans):
        project.timeline.duration_sec = max(
            project.timeline.duration_sec or 0.0,
            timeline_duration_sec(project),
            max(c.timeline_end for _edit, target in plans for c in target.clips),
        )
    writes = write_range_edits(project, published, plans, defaults=defaults)
    archive_range_edits(project, plans, writes)
    ids = frozenset(edit.id for edit in edits)
    held = _completed_holds(
        published,
        project,
        ids,
        defaults=defaults,
        context=CompletedHoldContext(
            exact_ranges={edit.id: target for edit, target in plans},
            manual_ids=frozenset(
                edit.id
                for edit in edits
                if is_human_intent(application_intent) or is_human_intent(edit.boundary_intent)
            ),
        ),
    )
    if held:
        raise ScopeChangedAtApproval.for_project(published, held, edits)
    receipts = cut_effects.complete_effect_receipts(published, project, edits)
    if receipts:
        raise ScopeChangedAtApproval.for_project(published, receipts, edits)
    return project


@batch_scope()
def apply_ranges(
    project: EpisodeProject,
    edits: list[EditDecision],
    *,
    application_intent: CutIntent = CutIntent.PROGRAMMATIC,
    defaults: EffectiveConfig,
) -> None:
    candidate = _range_candidate(
        project, edits, application_intent=application_intent, defaults=defaults
    )
    adopt_cut_copy(project, candidate)

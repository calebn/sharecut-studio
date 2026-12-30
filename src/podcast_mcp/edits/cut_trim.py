"""Clip-edge trims and timeline deletes, applied on a checked copy."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits import cut_effects, cut_safety
from podcast_mcp.edits.audio_check_override import is_human_intent
from podcast_mcp.edits.cut_holds import CompletedHoldContext, _completed_holds
from podcast_mcp.edits.cut_placement import CutScopeHold
from podcast_mcp.edits.cut_speech import assess_cut_speech
from podcast_mcp.edits.project_copy import adopt_cut_copy
from podcast_mcp.edits.project_copy import cut_copy as _cut_copy
from podcast_mcp.edits.ripple import RippleRemoval, TrimPlan
from podcast_mcp.edits.source_removals import ScopeChangedAtApproval
from podcast_mcp.edits.timeline_ops import (
    _write_punch_delete_clips,
    _write_punch_delete_range,
    _write_ripple_delete,
    _write_ripple_delete_clips,
    _write_trim_clip_edge,
)
from podcast_mcp.models import CutIntent, EditMode, EpisodeProject
from podcast_mcp.util.batch_scope import batch_scope


def _checked_trim(
    project: EpisodeProject,
    plan: TrimPlan,
    *,
    application_intent: CutIntent,
    defaults: EffectiveConfig,
) -> tuple[EpisodeProject, dict[str, Any], list[CutScopeHold]]:
    """The project with ``plan`` applied, the change report, and what the audio checks hold."""
    candidate = _cut_copy(project)
    speech = assess_cut_speech(project, plan.removal, defaults=defaults) if plan.removal else None
    report = _write_trim_clip_edge(candidate, plan, cut_speech=speech, defaults=defaults)
    ids = frozenset({plan.clip_id})
    held = _completed_holds(
        project,
        candidate,
        ids,
        defaults=defaults,
        context=CompletedHoldContext(
            peers=cut_safety.PeerObservations(None, speech),
            owned=bool(plan.removal and plan.removal.selected),
            manual_ids=ids if is_human_intent(application_intent) else frozenset(),
            mode="ripple" if plan.mode is EditMode.RIPPLE else "mute",
        ),
    )
    if held:
        return candidate, report, held
    receipts = cut_effects.complete_effect_receipts(
        project, candidate, operation_ids=ids, trim=plan
    )
    return candidate, report, list(receipts)


@batch_scope()
def trim_holds(
    project: EpisodeProject,
    plan: TrimPlan,
    *,
    application_intent: CutIntent = CutIntent.PROGRAMMATIC,
    defaults: EffectiveConfig,
) -> list[CutScopeHold]:
    """What ``apply_trim`` would refuse ``plan`` for; the project is not changed."""
    return _checked_trim(project, plan, application_intent=application_intent, defaults=defaults)[2]


@batch_scope()
def apply_trim(
    project: EpisodeProject,
    plan: TrimPlan,
    *,
    application_intent: CutIntent,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    candidate, report, held = _checked_trim(
        project, plan, application_intent=application_intent, defaults=defaults
    )
    if held:
        raise ScopeChangedAtApproval.for_project(project, held, removal=plan.removal)
    adopt_cut_copy(project, candidate, share_made=True)
    return report


@dataclass(frozen=True)
class TimelineCut:
    removal: RippleRemoval
    mode: EditMode
    clip_ids: tuple[str, ...] = ()


@batch_scope()
def apply_timeline_cut(
    project: EpisodeProject,
    request: TimelineCut,
    *,
    application_intent: CutIntent,
    params: dict[str, Any],
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    candidate = _cut_copy(project)
    speech = (
        assess_cut_speech(project, request.removal, defaults=defaults)
        if request.mode is EditMode.RIPPLE
        else None
    )
    if request.mode is EditMode.RIPPLE:
        report = (
            _write_ripple_delete_clips(
                candidate,
                list(request.clip_ids),
                request.removal,
                cut_speech=speech,
                defaults=defaults,
            )
            if request.clip_ids
            else _write_ripple_delete(
                candidate, request.removal, cut_speech=speech, params=params, defaults=defaults
            )
        )
    elif request.clip_ids:
        report = _write_punch_delete_clips(candidate, list(request.clip_ids), defaults=defaults)
    else:
        start, end = request.removal.spans[0]
        report = _write_punch_delete_range(
            candidate, start, end, list(request.removal.edited_track_ids), defaults=defaults
        )
    ids = frozenset({"timeline_cut"})
    held = _completed_holds(
        project,
        candidate,
        ids,
        defaults=defaults,
        context=CompletedHoldContext(
            peers=cut_safety.PeerObservations(None, speech),
            owned=bool(request.removal.selected),
            manual_ids=ids if is_human_intent(application_intent) else frozenset(),
            mode="ripple" if request.mode is EditMode.RIPPLE else "mute",
        ),
    )
    if held:
        raise ScopeChangedAtApproval.for_project(project, held, removal=request.removal)
    receipts = cut_effects.complete_effect_receipts(
        project, candidate, operation_ids=ids, removal=request.removal, clip_ids=request.clip_ids
    )
    if receipts:
        raise ScopeChangedAtApproval.for_project(project, receipts, removal=request.removal)
    adopt_cut_copy(project, candidate, share_made=True)
    return report

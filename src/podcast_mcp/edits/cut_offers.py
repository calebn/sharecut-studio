"""Assess a proposed cut before it is offered."""

from __future__ import annotations

from typing import Any

from podcast_mcp.edits import cut_policy, cut_safety
from podcast_mcp.edits import pending_ops as _pending_ops
from podcast_mcp.edits.cut_inspect import _scoped_session_timeline
from podcast_mcp.edits.cut_mutes import _apply_mute_edit
from podcast_mcp.edits.cut_placement import CutScopeHold
from podcast_mcp.edits.cut_ranges import _range_candidate
from podcast_mcp.edits.cut_source_remove import _apply_source_remove
from podcast_mcp.edits.cut_speech import CutSpeechConfirmation, UnconfirmedCutSpeech
from podcast_mcp.edits.source_removals import ScopeChangedAtApproval
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import CutIntent, EditDecision, EditDecisionType, EpisodeProject
from podcast_mcp.util.batch_scope import batch_scope


@batch_scope()
def assess_offer(
    project: EpisodeProject,
    edit: EditDecision,
    *,
    defaults: dict[str, Any],
    session_timeline: SessionTimeline | None = None,
) -> list[CutScopeHold]:
    if edit.exact_range is not None:
        try:
            _range_candidate(project, [edit], defaults=defaults)
        except ScopeChangedAtApproval as exc:
            return list(exc.held)
        except UnconfirmedCutSpeech:
            return [CutScopeHold(edit.id, (), "peer_speech")]
        return []
    # Never wrap _apply_source_remove / _apply_mute_edit in an outer frozen_state():
    # _check_source_remove closes its own frozen_state() via proof.close() right before
    # mutating its cut-copy candidate; an outer block turns proof.close() into a no-op.
    st = session_timeline or SessionTimeline(project, frozen=True)
    with _scoped_session_timeline(st):
        result = (
            _apply_mute_edit(project, edit, defaults=defaults)
            if edit.type is EditDecisionType.MUTE
            else _apply_source_remove(project, edit, defaults=defaults, batch=())
        )
    if isinstance(result, CutScopeHold):
        return [result]
    if isinstance(result, CutSpeechConfirmation):
        return [CutScopeHold(edit.id, (), "peer_speech")]
    return []


def assess_source_offer(
    project: EpisodeProject,
    edit: EditDecision,
    *,
    defaults: dict[str, Any],
    session_timeline: SessionTimeline | None = None,
) -> None:
    if edit.boundary_intent is CutIntent.HUMAN_BOUNDARIES or _pending_ops.is_non_source(edit):
        return
    holds = assess_offer(project, edit, defaults=defaults, session_timeline=session_timeline)
    reason = (edit.reason or "").partition(":acoustic_review:")[0]
    edit.reason = reason
    mode: cut_policy.CutMode = "mute" if edit.type is EditDecisionType.MUTE else "ripple"
    labels = [
        cut_safety.safety_observation_label(hold)
        for hold in holds
        if cut_policy.action_for_safety_observation(
            cut_safety.safety_observation_label(hold), mode
        ).action
        == "review"
    ]
    if labels:
        edit.review_required = True
        edit.reason = f"{reason}:acoustic_review:{','.join(dict.fromkeys(labels))}"

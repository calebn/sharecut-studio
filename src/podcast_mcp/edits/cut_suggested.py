"""Apply suggested actions: cut, shorten, lower or leave."""

from __future__ import annotations

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits import suggested_actions
from podcast_mcp.edits.cut_application import approve_edits
from podcast_mcp.edits.cut_inspect import record_suggested_cut_speech
from podcast_mcp.edits.cut_mutes import apply_lower
from podcast_mcp.edits.decisions import HeldEdit, unplayed_pending_ids
from podcast_mcp.edits.project_copy import adopt_cut_copy
from podcast_mcp.edits.suggested_actions import (
    SuggestedActionsResult,
    record_sound_action,
    reject_and_remember,
)
from podcast_mcp.models import CutIntent, EpisodeProject
from podcast_mcp.util.batch_scope import batch_scope


@batch_scope()
def apply_suggested_to_project(
    project: EpisodeProject,
    actions: dict[str, str],
    result: SuggestedActionsResult,
    *,
    application_intent: CutIntent = CutIntent.PROGRAMMATIC,
    defaults: EffectiveConfig,
) -> None:
    """Apply ``actions`` (decision id -> cut / shorten / lower / leave) to ``project`` in place.

    The caller owns the transaction, so a service call and a pipeline step each get one
    undo step.  Lowers go first (a laugh nobody talks over becomes a leave), then leaves,
    then every cut together so the speech guard sees one batch.
    """

    published = project
    # record_sound_action appends to editorial.sound_actions, which _cut_copy shares.
    project = project.model_copy(deep=True)
    by_id = {e.id: e for e in project.edit_decisions}
    cut_ids = [i for i, a in actions.items() if a in ("cut", "shorten") and i in by_id]
    done: set[str] = set()
    for edit_id in [i for i, a in actions.items() if a == "lower" and i in by_id]:
        decision = by_id[edit_id]
        peer = suggested_actions.another_speaker_over(project, decision, defaults=defaults)
        if peer is None:
            result.held.append(edit_id)  # unreadable, so neither lowered nor recorded as left
        elif not peer:
            actions[edit_id] = "leave"
            result.left_no_overlap += 1
        elif apply_lower(
            project, decision, application_intent=application_intent, defaults=defaults
        ):
            record_sound_action(project, decision, "lower")
            done.add(edit_id)
            result.applied["lower"] = result.applied.get("lower", 0) + 1
        else:
            result.held.append(edit_id)
    leave_ids = [i for i, a in actions.items() if a == "leave" and i in by_id]
    reject_and_remember(project, leave_ids)
    if leave_ids:
        result.applied["leave"] = len(leave_ids)
    project.edit_decisions = [e for e in project.edit_decisions if e.id not in done]
    if not cut_ids:
        adopt_cut_copy(published, project)
        return
    before = {e.id for e in project.edit_decisions}
    stale = unplayed_pending_ids(project, set(cut_ids))
    live = [i for i in cut_ids if i not in stale]
    for edit_id in live:
        decision = by_id[edit_id]
        if decision.scope != "track" and decision.exact_range is None:
            record_suggested_cut_speech(project, decision, defaults=defaults)
    over = {i for i in live if by_id[i].cut_speech is not None}
    held: list[HeldEdit] = []
    overridden: set[str] = set()
    approve_edits(
        project,
        live,
        application_intent=application_intent,
        held_out=held,
        override_peer_holds=overridden,
        accept_leaned_on=True,
        defaults=defaults,
        dropped_chapters_out=result.dropped_chapter_titles,
    )
    gone = before - {e.id for e in project.edit_decisions}
    applied_cuts = [i for i in cut_ids if i in gone]
    for action in ("cut", "shorten"):
        n = sum(1 for i in applied_cuts if actions[i] == action)
        if n:
            result.applied[action] = n
    result.cut_over_speaker = len((over | overridden) & set(applied_cuts))
    result.held.extend(h.edit_id for h in held)
    result.held.extend(i for i in cut_ids if i not in gone and i not in result.held)

    adopt_cut_copy(published, project)

from __future__ import annotations

from podcast_mcp.models import EditDecision, EpisodeProject
from podcast_mcp.project.history.held_times import shown_payload


def held_as_shown(project: EpisodeProject, decision: EditDecision) -> EditDecision:
    """*decision*; a held command has its text and its place as the show has them now."""
    from podcast_mcp.services.document_sync.registry import COMMANDS

    held = decision.command_proposal
    if held is None or held.command_type not in COMMANDS:
        return decision
    payload = shown_payload(project, held) or held.payload
    summary = COMMANDS[held.command_type].describe(payload)
    start, end = summary.span or (decision.start, decision.end)
    return decision.model_copy(
        update={
            "command_proposal": held.model_copy(update={"summary": summary.text}),
            "reason": summary.text,
            "start": start,
            "end": end,
        }
    )


def with_held_shown(project: EpisodeProject) -> EpisodeProject:
    """*project* to read only, with every held command as :func:`held_as_shown` gives it."""
    if all(e.command_proposal is None for e in project.edit_decisions):
        return project
    shown = [held_as_shown(project, e) for e in project.edit_decisions]
    editorial = project.editorial.model_copy(update={"edit_decisions": shown})
    return project.model_copy(update={"editorial": editorial})

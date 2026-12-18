from __future__ import annotations

from typing import Any

from actors import HOST_PERSON
from podcast_mcp.edits.cut_speech import APPLY_ANYWAY
from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.models.actor import acting_as
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EditService
from podcast_mcp.services.document_sync import submit_host_command_result
from podcast_mcp.util.coded_error import CodedValueError


def _approve(
    project_path: str,
    ids: list[str] | None = None,
    all_pending: bool = False,
    override_audio_checks: bool = False,
) -> str:
    if all_pending == bool(ids):
        raise CodedValueError("pass ids or all_pending=true", code="approve_needs_target")
    edit_ids = (
        [
            e.id
            for e in EditService(ProjectWorkspace.open(project_path)).list_decisions(
                applied=False, review_required=True
            )
        ]
        if all_pending
        else list(ids or [])
    )
    outcome = submit_host_command_result(
        project_path,
        "ApproveEdits",
        {
            "ids": edit_ids,
            "hold_blocked": True,
            "override_audio_checks": override_audio_checks,
            "skip_unsure": all_pending or len(set(edit_ids)) > 1,
        },
        client_id="mcp:host",
    )
    unknown_ids = outcome["unknown_ids"]
    if edit_ids and len(unknown_ids) == len(set(edit_ids)):
        raise CodedValueError(
            f"no edit matches {', '.join(unknown_ids)}", code="approve_unknown_ids"
        )
    if outcome.get("unchanged"):
        return to_json(outcome)
    result: dict[str, Any] = {
        "operation": "approve_edits",
        "approved_count": outcome["count"],
        "ids": outcome["approved_ids"],
        "held": outcome.get("held", []),
        "unknown_ids": unknown_ids,
    }
    if outcome.get("dropped_chapter_titles"):
        result["dropped_chapter_titles"] = outcome["dropped_chapter_titles"]
    if "needs_confirmation" in outcome:
        result["needs_confirmation"] = outcome["needs_confirmation"]
        result["confirm_ids"] = outcome["confirm_ids"]
    held_by_checks = [h for h in result["held"] if h["reason"] != "unsure_word"]
    if held_by_checks or "needs_confirmation" in outcome:
        result["apply_anyway"] = APPLY_ANYWAY
    return to_json(result)


def _apply_suggested(
    project_path: str,
    ids: list[str] | None = None,
    overrides: dict[str, str] | None = None,
    revise: bool = False,
    override_audio_checks: bool = False,
) -> str:
    return to_json(
        submit_host_command_result(
            project_path,
            "ApplySuggestedActions",
            {
                "ids": ids,
                "overrides": overrides or {},
                "revise": revise,
                "override_audio_checks": override_audio_checks,
                "skip_unsure": not revise and (ids is None or len(set(ids)) > 1),
            },
            client_id="mcp:host",
        )
    )


def approve_edits_tool(*args: Any, **kwargs: Any) -> str:
    with acting_as(HOST_PERSON):
        return _approve(*args, **kwargs)


def apply_suggested_actions_tool(*args: Any, **kwargs: Any) -> str:
    with acting_as(HOST_PERSON):
        return _apply_suggested(*args, **kwargs)


def apply_edit_plan_tool(
    project_path: str,
    edits: list[dict[str, Any]],
    review_required: bool = True,
    use_inaudible_opt: bool | None = None,
) -> str:
    return to_json(
        submit_host_command_result(
            project_path,
            "ApplyEditPlan",
            {
                "edits": edits,
                "review_required": review_required,
                "use_inaudible_opt": use_inaudible_opt,
            },
        )
    )

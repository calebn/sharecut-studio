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
    """Approve pending edits by id (or every pending proposal), applying them to the timeline.

    To give every pending sound its own suggested action at once, use
    ``apply_suggested_actions_tool``.

    ``all_pending=true`` approves every pending proposal; ``ids`` approves those. Either way
    the edits that pass the automatic audio-quality and cut-position checks apply. ``ids`` lists
    the edits this call approved, and ``held`` lists the ones stopped (each with its finding) and
    left pending. ``unknown_ids`` lists requested ids that match no pending or approved edit (the rest still
    apply); the call fails with ``approve_unknown_ids`` when none of the ids match. When the
    user says to approve a held cut anyway, repeat with
    ``override_audio_checks=true``: it skips those checks for this call and records the
    override (actor and surface) in History and the edit log.

    More than one edit (``all_pending`` or several ``ids``) is a bulk approve: a cut that
    covers a word the transcript is unsure about (below ``analysis.unsure_word_confidence``,
    0.7 as shipped) stays pending and comes back in ``held`` with reason ``unsure_word``.
    Check those words (``low_confidence_words_tool``), then approve that one cut by passing
    its single id; ``override_audio_checks`` does not apply to it.
    """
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
    # The wire value of edits.decisions.UNSURE_WORD_REASON (tests pin it); the audio-check
    # override does not apply to an unsure-word hold, so it does not get the apply-anyway hint.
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
    """Apply every pending sound's own suggested action in one undo step.

    Each tighten proposal carries a ``label`` and a ``suggested_action`` (``propose_edits``
    shows them). This applies all of them, or only ``ids``: ``cut`` and ``shorten`` cut
    (a cut held by the automatic audio checks stays pending and is named in ``held``),
    ``lower`` turns a laugh down while another speaker talks over it (otherwise it is left),
    ``leave`` dismisses the proposal and keeps the audio. ``overrides`` maps a decision id to
    another action for that sound. Returns ``applied`` by action, ``cut_over_speaker``,
    ``held`` (ids still pending) and a ``summary`` sentence.
    When the user says to apply the held ones anyway, repeat with
    ``override_audio_checks=true`` (recorded in History and the edit log).

    To change one sound after the batch (say a cut to leave) without undoing the rest, call
    again with ``revise=true`` and ``overrides={id: action}`` and no ``ids``: it steps back
    to before the latest batch (which must still be the latest edit) and applies it again
    with that change, as one undo step. Otherwise it refuses with
    ``no_suggested_batch_to_revise``.

    Applying all pending sounds, or several ``ids``, is a bulk apply: a ``cut`` or ``shorten``
    over a word the transcript is unsure about (below ``analysis.unsure_word_confidence``, 0.7
    as shipped) stays pending and is named in ``held`` and in ``held_unsure``; when every cut is
    held nothing is saved. Check those words (``low_confidence_words_tool``), then apply that
    one cut by passing its single id in ``ids``; ``override_audio_checks`` does not apply to it.
    """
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

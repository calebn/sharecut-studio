"""Bulk edit-plan staging and approval above the cut-application and transcript-cut layers."""

from __future__ import annotations

from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits import cut_application
from podcast_mcp.edits.project_copy import adopt_cut_copy, cut_copy
from podcast_mcp.edits.staged_approval import approve_staged
from podcast_mcp.edits.transcript_cuts import SourceRemoveOptions, add_remove_decision
from podcast_mcp.models import EditDecision, EpisodeProject
from podcast_mcp.util.batch_scope import batch_scope
from podcast_mcp.util.coded_error import CodedError, CodedValueError


@batch_scope()
def apply_edit_plan(
    project: EpisodeProject,
    edits: list[dict[str, Any]],
    *,
    crossfade_ms: int = 10,
    review_required: bool = True,
    use_inaudible_opt: bool | None = None,
    leave_held_pending: bool = False,
    defaults: EffectiveConfig,
) -> list[EditDecision]:
    """Stage and optionally approve a bulk list of edit-plan cuts atomically."""
    candidate = cut_copy(project)
    created: list[EditDecision] = []
    requested: set[str] = set()
    for number, raw in enumerate(edits, 1):
        apply_now = bool(raw.get("applied", False))
        prior_ids = {row.id for row in candidate.edit_decisions}
        merge_ids = {
            row.id for row in candidate.edit_decisions if (row.id in requested) == apply_now
        }
        try:
            decision = _staged_entry(
                candidate,
                raw,
                crossfade_ms=crossfade_ms,
                review_required=review_required,
                use_inaudible_opt=use_inaudible_opt,
                defaults=defaults,
                merge_ids=merge_ids,
            )
        except CodedError as exc:
            raise CodedValueError(
                f"Entry {number} of {len(edits)} ({raw['track_id']}, {raw['start']:g} to "
                f"{raw['end']:g}) can't be cut, so nothing was staged. {exc}",
                code=exc.code,
            ) from exc
        merged = prior_ids - {row.id for row in candidate.edit_decisions}
        created = [decision if row.id in merged else row for row in created]
        created.append(decision)
        requested -= merged
        if apply_now:
            requested.add(decision.id)
    if requested and leave_held_pending:
        approve_staged(candidate, sorted(requested), defaults=defaults)
        requested -= {row.id for row in candidate.edit_decisions}
    elif requested:
        cut_application.approve_edits(candidate, sorted(requested), defaults=defaults)
    adopt_cut_copy(project, candidate)
    return [row.model_copy(update={"applied": row.id in requested}) for row in created]


def _staged_entry(
    candidate: EpisodeProject,
    raw: dict[str, Any],
    *,
    crossfade_ms: int,
    review_required: bool,
    use_inaudible_opt: bool | None,
    defaults: EffectiveConfig,
    merge_ids: set[str],
) -> EditDecision:
    return add_remove_decision(
        candidate,
        str(raw["track_id"]),
        float(raw["start"]),
        float(raw["end"]),
        reason=str(raw.get("reason", "agent:plan")),
        review_required=review_required
        if raw.get("review_required") is None
        else bool(raw["review_required"]),
        crossfade_ms=int(raw.get("crossfade_ms", crossfade_ms)),
        use_inaudible_opt=raw.get("use_inaudible_opt", use_inaudible_opt),
        defaults=defaults,
        source=SourceRemoveOptions(merge_ids=merge_ids),
    )

"""Pure merge-group and identity helpers for transcript cut coalescing."""

from __future__ import annotations

from collections.abc import Sequence

from podcast_mcp.edits import boundary_snap
from podcast_mcp.edits.cut_policy import decision_policy
from podcast_mcp.edits.tighten_reasons import is_pause_reason
from podcast_mcp.models import EditDecision, EditDecisionType


def _is_pause(edit: EditDecision) -> bool:
    return is_pause_reason(edit.reason)


def _keeps_independent_review(left: EditDecision, right: EditDecision) -> bool:
    """Keep generated review-only proposals and approval state separate.

    Repeat/restart, ``filler:acoustic`` and pause reasons and ids identify one
    specific proposal a human must approve.  A neighboring filler can be safely
    coalesced with ordinary cuts, but merging it into one of these proposals
    loses that review context (or auto-applies an acoustic span nobody heard).
    Decisions whose ``applied`` flags differ are never merged either: the merged
    edit would silently apply the pending span or un-apply the approved one.
    Nor are decisions with different authors: the merged edit keeps one author,
    which would grant a share guest another author's span or drop its own. A pause
    trim is one of these proposals (#1055), reviewed or applied: merged into a filler, a
    track-local cut or an NL cut it would lose its label, its air-edge flag and its scope,
    or hold the filler beside it back from applying on its own.
    """
    if left.applied != right.applied or left.author != right.author:
        return True
    return any(
        _is_pause(decision)
        or (
            decision.review_required
            and (policy := decision_policy(decision)) is not None
            and policy.proposal_review
        )
        for decision in (left, right)
    )


def _same_merge_identity(
    left: EditDecision,
    right: EditDecision,
    *,
    allow_primary_witness_completion: bool = False,
) -> bool:
    return (
        left.track_id == right.track_id
        and left.type == right.type
        and left.timebase == right.timebase
        and left.scope == right.scope
        and left.author == right.author
        and left.queued_under == right.queued_under
        and left.applied == right.applied
        and left.source_id == right.source_id
        and (
            (left.source_timeline_span is not None) == (right.source_timeline_span is not None)
            or (
                allow_primary_witness_completion
                and left.source_id is None
                and right.source_id is None
            )
        )
        and boundary_snap.base_boundary_mode(left.boundary_mode)
        == boundary_snap.base_boundary_mode(right.boundary_mode)
        and left.cut_speech == right.cut_speech
        and left.exact_range is None
        and right.exact_range is None
    )


def _ordinary_remove_survivor(row: EditDecision, requested: EditDecision) -> bool:
    return (
        row.type == EditDecisionType.REMOVE
        and row.timebase == "source"
        and _same_merge_identity(row, requested)
        and row.start <= requested.start
        and row.end >= requested.end
    )


def _merge_groups(
    rows: Sequence[EditDecision],
    *,
    merge_gap_sec: float,
    allow_primary_witness_completion: bool = False,
) -> tuple[tuple[EditDecision, ...], ...]:
    by_key: dict[tuple[str, EditDecisionType], list[EditDecision]] = {}
    for row in rows:
        if (
            row.type in (EditDecisionType.REMOVE, EditDecisionType.MUTE)
            and row.exact_range is None
            and row.track_id is not None
        ):
            by_key.setdefault((row.track_id, row.type), []).append(row)
    groups: list[tuple[EditDecision, ...]] = []
    for edits in by_key.values():
        ordered = sorted(edits, key=lambda row: row.start)
        group = [ordered[0]]
        hull = ordered[0].model_copy(deep=True)
        for row in ordered[1:]:
            if (
                row.start <= hull.end + merge_gap_sec
                and _same_merge_identity(
                    hull, row, allow_primary_witness_completion=allow_primary_witness_completion
                )
                and not _keeps_independent_review(hull, row)
            ):
                hull.end = max(hull.end, row.end)
                hull.review_required = hull.review_required or row.review_required
                group.append(row)
            else:
                groups.append(tuple(group))
                group = [row]
                hull = row.model_copy(deep=True)
        groups.append(tuple(group))
    return tuple(groups)


def _joining_remove_ids(
    rows: Sequence[EditDecision],
    new_id: str,
    *,
    merge_gap_sec: float,
    allow_primary_witness_completion: bool = False,
) -> set[str]:
    for group in _merge_groups(
        rows,
        merge_gap_sec=merge_gap_sec,
        allow_primary_witness_completion=allow_primary_witness_completion,
    ):
        if any(row.id == new_id for row in group):
            return {row.id for row in group}
    raise RuntimeError("source remove has no coalescing group")

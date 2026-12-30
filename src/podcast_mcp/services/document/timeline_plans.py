"""Pure mutation step planners for ``TimelineService`` splits and proposals."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits import transcript_cuts
from podcast_mcp.edits.cut_speech import assess_cut_speech
from podcast_mcp.edits.edit_reasons import (
    GUEST_SUGGEST_DELETE_REASON,
    GUEST_SUGGEST_RIPPLE_DELETE_REASON,
    GUEST_SUGGEST_SPLIT_REASON,
)
from podcast_mcp.edits.timeline_ops import plan_delete_clips
from podcast_mcp.models import EditMode, EpisodeProject
from podcast_mcp.services.document.delete_clips_results import DeleteClipsProposal
from podcast_mcp.services.document.split_results import ProposeSplitResult, SplitAtTimeResult
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.tracks import dialogue_track_ids


def _update_first_right_pieces(
    first_right_pieces: list[dict[str, str]] | None,
    replacements: list[dict[str, str]],
) -> list[dict[str, str]]:
    if first_right_pieces is None:
        return [
            {"track_id": piece["track_id"], "clip_id": piece["right_clip_id"]}
            for piece in replacements
        ]
    for replacement in replacements:
        for piece in first_right_pieces:
            if (
                piece["track_id"] == replacement["track_id"]
                and piece["clip_id"] == replacement["original_clip_id"]
            ):
                piece["clip_id"] = replacement["left_clip_id"]
    return first_right_pieces


def apply_split_at_time_step(
    project: EpisodeProject,
    times: list[float],
    track_ids: list[str] | None,
    *,
    propose: bool,
    reason: str | None,
    author: str | None,
    split_clips_fn: Callable[..., dict[str, Any]],
    defaults: EffectiveConfig,
) -> SplitAtTimeResult | ProposeSplitResult:
    """Apply or propose multi-time clip splits inside ``TimelineService.split_at_time``."""
    tids = list(track_ids) if track_ids else dialogue_track_ids(project)
    if not tids:
        raise CodedValueError("no tracks to split", code="no_tracks_to_split")
    if propose:
        edits = [
            transcript_cuts.append_split_decision(
                project,
                t,
                tids,
                reason=reason or GUEST_SUGGEST_SPLIT_REASON,
                author=author,
            ).model_dump(exclude={"bound_pad"})
            for t in times
        ]
        return ProposeSplitResult(operation="propose_split", edit=edits[0], edits=edits)
    summary: dict[str, Any] | None = None
    failure: CodedValueError | None = None
    split_times: list[float] = []
    first_right_pieces: list[dict[str, str]] | None = None
    for t in times:
        try:
            summary = split_clips_fn(project, t, tids, defaults=defaults)
        except CodedValueError as exc:
            if len(times) == 1 or exc.code != "no_clip_at_time":
                raise
            failure = exc
            continue
        split_times.append(t)
        first_right_pieces = _update_first_right_pieces(first_right_pieces, summary["split_pieces"])
    if summary is None:
        assert failure is not None
        raise failure
    if len(times) > 1:
        summary["split_times"] = split_times
    summary.pop("split_pieces", None)
    summary["first_right_pieces"] = first_right_pieces or []
    return SplitAtTimeResult(**summary)


def suggest_delete_clips_step(
    project: EpisodeProject,
    clip_ids: list[str],
    *,
    mode: EditMode,
    reason: str | None,
    author: str | None,
    defaults: EffectiveConfig,
) -> DeleteClipsProposal:
    """Append pending remove proposals inside ``TimelineService.delete_clips``."""
    ripple = mode is EditMode.RIPPLE
    plan_delete_clips(project, clip_ids)
    by_id = {c.id: c for c in project.clips}
    default_reason = GUEST_SUGGEST_RIPPLE_DELETE_REASON if ripple else GUEST_SUGGEST_DELETE_REASON
    edits = []
    for cid in clip_ids:
        clip = by_id[cid]
        decision = transcript_cuts.append_remove_decision(
            project,
            clip.track_id,
            float(clip.source_start),
            float(clip.source_end),
            reason=reason or default_reason,
            review_required=True,
            defaults=defaults,
            options=transcript_cuts.AppendDecisionOptions(
                scope="session" if ripple else "track", author=author
            ),
        )
        if ripple:
            decision.cut_speech = assess_cut_speech(
                project, plan_delete_clips(project, [cid]), defaults=defaults
            )
        edits.append(decision.model_dump(mode="json", exclude={"bound_pad"}))
    return DeleteClipsProposal(operation="propose_delete_clips", mode=mode.value, edits=edits)

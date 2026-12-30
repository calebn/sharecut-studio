"""Apply auto-approved edits selected by reason prefix, with their join fades."""

from __future__ import annotations

from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits import cut_effects
from podcast_mcp.edits.audio_check_override import is_human_intent
from podcast_mcp.edits.cut_holds import CompletedHoldContext, _completed_holds
from podcast_mcp.edits.cut_mutes import _apply_mute_edit
from podcast_mcp.edits.cut_placement import CutScopeHold
from podcast_mcp.edits.cut_proof import CarriedTimelineRms
from podcast_mcp.edits.cut_quality import recommend_cut_fade_ms
from podcast_mcp.edits.cut_source_remove import _apply_source_remove, archive_removal
from podcast_mcp.edits.cut_speech import CutSpeechConfirmation
from podcast_mcp.edits.decisions import _source_extents, edit_timeline_range
from podcast_mcp.edits.edit_log import archive_decision
from podcast_mcp.edits.join_modes import cap_fade_ms
from podcast_mcp.edits.project_copy import adopt_cut_copy
from podcast_mcp.edits.project_copy import cut_copy as _cut_copy
from podcast_mcp.edits.source_removals import ScopeChangedAtApproval
from podcast_mcp.edits.tighten_reasons import (
    FILLER_REASON_PREFIX,
    PAUSE_REASON_PREFIX,
    is_pause_reason,
)
from podcast_mcp.engines.clips_ops import (
    SPLICE_SOURCE_EPS_SEC,
    abutting_pairs,
    clip_split_origin,
    clips_for_track,
)
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import ClipJoinMode, EditDecision, EditDecisionType, EpisodeProject
from podcast_mcp.util.batch_scope import batch_scope


def _write_join_fades(
    project: EpisodeProject,
    decisions: list[EditDecision],
    *,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    pad_origin_ids: set[str | None] = {*cut_effects.native_pad_origins()}
    by_track: dict[str, list[EditDecision]] = {}
    for d in decisions:
        if d.track_id is not None:
            by_track.setdefault(d.track_id, []).append(d)

    affected: set[str] = set()
    contributors: dict[str, frozenset[str]] = {}
    for tid, decs in by_track.items():
        for left, right in abutting_pairs(clips_for_track(project, tid)):
            if any(
                clip_split_origin(clip.id, pad_origin_ids) in pad_origin_ids
                for clip in (left, right)
            ):
                continue
            if right.source_start < left.source_end - SPLICE_SOURCE_EPS_SEC:
                continue
            join_src = left.source_end
            matching = [
                d
                for d in decs
                if (abs(d.end - join_src) < 0.08 or abs(d.start - join_src) < 0.08)
                and left.source_id in project.equivalent_source_ids(tid, d.source_id)
            ]
            if not matching:
                continue
            fade = max(d.crossfade_ms for d in matching)
            if fade <= 0:
                fade = recommend_cut_fade_ms(
                    project,
                    tid,
                    left.source_end,
                    right.source_start,
                    cut_kind="filler",
                    defaults=defaults,
                )
            fade = cap_fade_ms(project, tid, fade, defaults)
            blended = right.join_in_mode == ClipJoinMode.CROSSFADE  # its fades are a blend's length
            left.fade_out_ms = fade if blended else max(left.fade_out_ms, fade)
            right.fade_in_ms = fade if blended else max(right.fade_in_ms, fade)
            right.join_in_mode = ClipJoinMode.FADE
            for clip in (left, right):
                contributors[clip.id] = contributors.get(clip.id, frozenset()) | frozenset(
                    d.id for d in matching
                )
            affected.add(tid)

    return {
        "operation": "apply_join_fades",
        "affected_tracks": sorted(affected),
        "clip_count": len(project.clips),
        "timeline_duration_sec": project.timeline.duration_sec,
        "contributors": contributors,
    }


def _apply_auto_removes(
    project: EpisodeProject,
    removes: list[EditDecision],
    *,
    config_key: str,
    defaults: dict[str, Any],
) -> tuple[EpisodeProject, set[str]]:
    """Ripple ``removes`` right to left, each counting the others as chosen.

    Returns the ids of the removes held back because they would cut other speech.
    """
    batch = _source_extents(removes)
    held: set[str] = set()
    timeline = CarriedTimelineRms(project, one_cut=len(removes) == 1)
    for edit in sorted(removes, key=lambda e: e.start, reverse=True):
        previous = project
        applied = _apply_source_remove(
            project,
            edit,
            defaults=defaults,
            batch=tuple(batch.values()),
            record_log=False,
            timeline=timeline,
        )
        if isinstance(applied, CutSpeechConfirmation | CutScopeHold):
            held.add(edit.id)
            batch.pop(edit.id)
            continue
        project, report = applied
        track_ids, params, cuts = report.track_ids, report.params, report.cuts
        if not track_ids:
            continue
        edit.start = params["source_start"]
        edit.end = params["source_end"]
        edit.crossfade_ms = params.get("crossfade_ms", edit.crossfade_ms)
        edit.replace_gap_sec = params["replace_gap_sec"]
        archive_removal(
            project,
            edit,
            operation="apply_prefix_edits",
            track_ids=track_ids,
            params={**params, "config_key": config_key},
            cuts=cuts,
        )
        if cut_effects.complete_effect_receipts(previous, project, [edit]):
            held.add(edit.id)
            batch.pop(edit.id)
            project = previous
            continue
        timeline.applied(report.timeline_start)
    return project, held


def _apply_prefix_mutes(
    project: EpisodeProject,
    mutes: list[EditDecision],
    *,
    config_key: str,
    defaults: EffectiveConfig,
) -> tuple[EpisodeProject, set[str]]:
    """Apply and archive prefix MUTE decisions in reverse source order."""
    held_mutes: set[str] = set()
    for edit in sorted(mutes, key=lambda e: e.start, reverse=True):
        previous = project
        muted = _apply_mute_edit(project, edit, defaults=defaults)
        if isinstance(muted, CutScopeHold):
            held_mutes.add(edit.id)
            continue
        project, mute_report = muted
        tl_start, tl_end, track_ids, params, inverse = mute_report
        if not track_ids:
            continue
        archive_decision(
            project,
            edit,
            operation="apply_prefix_edits",
            timeline_start=tl_start,
            timeline_end=tl_end,
            track_ids=track_ids,
            params={**params, "config_key": config_key},
            inverse=inverse,
        )
        if cut_effects.complete_effect_receipts(previous, project, [edit]):
            held_mutes.add(edit.id)
            project = previous
    return project, held_mutes


@batch_scope()
def apply_prefix_edits(
    project: EpisodeProject,
    reason_prefix: str | tuple[str, ...],
    *,
    config_key: str,
    defaults: EffectiveConfig,
) -> int:
    """Apply auto-approved REMOVE (ripple) or MUTE (in-place) edits for reason prefixes.

    A remove whose ripple would cut other speech stays pending for review, and the
    speech it covers is chosen by none of the removes that apply.
    """
    published = project
    prefixes = (reason_prefix,) if isinstance(reason_prefix, str) else reason_prefix
    timeline: SessionTimeline | None = None
    selected_indices: list[int] = []
    for index, e in enumerate(published.edit_decisions):
        if e.review_required or e.type not in (
            EditDecisionType.REMOVE,
            EditDecisionType.MUTE,
        ):
            continue
        reason = e.reason or ""
        if not reason.startswith(prefixes):
            continue
        if timeline is None:
            timeline = SessionTimeline(published)
        mapped = edit_timeline_range(published, e, timeline)
        if mapped is None or mapped[1] <= mapped[0]:
            continue
        selected_indices.append(index)

    if not selected_indices:
        return 0

    project = _cut_copy(published)
    applied_decisions = [project.edit_decisions[i] for i in selected_indices]

    mutes = [e for e in applied_decisions if e.type == EditDecisionType.MUTE]
    removes = [e for e in applied_decisions if e.type == EditDecisionType.REMOVE]
    project, held_mutes = _apply_prefix_mutes(
        project, mutes, config_key=config_key, defaults=defaults
    )
    remove_ids = {e.id for e in removes}
    held: set[str] = set()
    while True:
        working = _cut_copy(project)
        working, newly = _apply_auto_removes(
            working,
            [e for e in working.edit_decisions if e.id in remove_ids - held],
            config_key=config_key,
            defaults=defaults,
        )
        if newly:
            held |= newly
            continue
        before_fades = _cut_copy(working)
        fades = _write_join_fades(
            working,
            [
                e
                for e in working.edit_decisions
                if e.id in remove_ids - held and not is_pause_reason(e.reason)
            ],
            defaults=defaults,
        )

        effects_held = _completed_holds(
            before_fades,
            working,
            frozenset(remove_ids - held),
            defaults=defaults,
            context=CompletedHoldContext(
                manual_ids=frozenset(
                    e.id for e in applied_decisions if is_human_intent(e.boundary_intent)
                ),
                contributors_by_clip=fades["contributors"],
            ),
        )
        if effects_held:
            held.update(h.edit_id for h in effects_held)
            continue

        project = working
        break
    applied_decisions = [e for e in applied_decisions if e.id not in held | held_mutes]

    id_set = {e.id for e in applied_decisions}
    before = len(project.edit_decisions)
    project.edit_decisions = [e for e in project.edit_decisions if e.id not in id_set]
    receipts = cut_effects.complete_effect_receipts(
        published, project, [e for e in published.edit_decisions if e.id in id_set]
    )
    if receipts:
        raise ScopeChangedAtApproval.for_project(
            published, receipts, [e for e in published.edit_decisions if e.id in id_set]
        )
    adopt_cut_copy(published, project)
    return before - len(project.edit_decisions)


def apply_auto_edits(project: EpisodeProject, defaults: EffectiveConfig) -> int:
    return apply_prefix_edits(
        project,
        (FILLER_REASON_PREFIX, PAUSE_REASON_PREFIX),
        config_key="tighten",
        defaults=defaults,
    )

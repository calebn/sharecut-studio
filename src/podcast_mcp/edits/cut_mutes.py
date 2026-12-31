"""Mute and lower a source span in place."""

from __future__ import annotations

from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits import cut_effects, cut_placement, cut_safety
from podcast_mcp.edits import pending_ops as _pending_ops
from podcast_mcp.edits.audio_check_override import is_human_intent
from podcast_mcp.edits.cut_holds import CompletedHoldContext, _completed_holds
from podcast_mcp.edits.cut_placement import CutScopeHold
from podcast_mcp.edits.cut_quality import recommend_post_pad_fade_in_ms
from podcast_mcp.edits.decisions import pre_pad_fade_out_ms
from podcast_mcp.edits.edit_log import archive_decision, unmute_source
from podcast_mcp.edits.filler_pacing import filler_pad_mode
from podcast_mcp.edits.project_copy import adopt_cut_copy
from podcast_mcp.edits.project_copy import cut_copy as _cut_copy
from podcast_mcp.edits.timeline_ops import mute_room_tone_fill
from podcast_mcp.edits.word_mutes import mute_on_siblings, spans_meant
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.engines.mute_regions import add_source_mute
from podcast_mcp.models import (
    MUTE_FADE_MS,
    ClipMuteRegion,
    CutIntent,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    UnmuteSource,
    UnmuteSpan,
)
from podcast_mcp.util.batch_scope import batch_scope
from podcast_mcp.util.intervals import subtract_intervals
from podcast_mcp.util.timebase import TimelineSec

LOWER_GAIN_DB = -12.0


LOWER_FADE_MS = 20


_MuteOut = tuple[float, float, list[str], dict[str, Any], UnmuteSource | None]


def _apply_mute_edit(
    project: EpisodeProject,
    edit: EditDecision,
    *,
    application_intent: CutIntent = CutIntent.PROGRAMMATIC,
    defaults: EffectiveConfig,
) -> tuple[EpisodeProject, _MuteOut] | CutScopeHold:
    """Mute ``edit``'s source span in place, with the fill and fades a ripple pad gets.

    The region spans the edit plus its fades, so the edit itself is silent: the clip
    fades out into it as a padded cut fades into its pad, and back in after it over
    the post-pad fade-in, which ends before ``edit.next_burst_sec``. Clips do not move.
    """
    published = project
    project = _cut_copy(project)

    tid = _pending_ops.require_track_id(edit)
    room_tone = filler_pad_mode(defaults=defaults) == "room_tone"
    fade_out = pre_pad_fade_out_ms(defaults)
    fade_in = (
        recommend_post_pad_fade_in_ms(
            project,
            tid,
            edit.end,
            next_burst_sec=edit.next_burst_sec,
            defaults=defaults,
            jump=None,
        )
        or MUTE_FADE_MS
    )
    placement = cut_placement.inspect_source_remove_placement(published, edit)
    observed = cut_safety.SourceCutObservations(
        (TimelineSec(edit.start), TimelineSec(edit.end))
        if isinstance(placement, CutScopeHold)
        else placement,
        placement if isinstance(placement, CutScopeHold) else None,
        None,
        cut_safety.PeerObservations(None, None),
        None,
    )
    tl_start, tl_end = map(float, observed.span)
    span = (max(0.0, edit.start - fade_out / 1000), edit.end + fade_in / 1000)
    written = False
    muted_source_id: str | None = None
    for clip in clips_for_track(project, tid):
        if clip.source_id not in project.equivalent_source_ids(tid, edit.source_id):
            continue
        if edit.end <= clip.source_start or edit.start >= clip.source_end:
            continue
        region = ClipMuteRegion(
            start_s=span[0],
            end_s=span[1],
            fill=mute_room_tone_fill(project, clip, edit.start, edit.end) if room_tone else None,
            fade_out_ms=fade_out,
            fade_in_ms=fade_in,
        )
        if add_source_mute(clip, region):
            written = True
            muted_source_id = muted_source_id or clip.source_id
    siblings = (
        mute_on_siblings(
            project,
            published,
            tid,
            edit.source_id,
            spans_meant(published, edit),
            ClipMuteRegion(start_s=edit.start, end_s=edit.end),
        )
        if written
        else []
    )
    per_track = {tid: list(span)} if written else {}
    for part in siblings:
        lo, hi = per_track.setdefault(part.track_id, [part.start, part.end])
        per_track[part.track_id] = [min(lo, part.start), max(hi, part.end)]
    own = unmute_source(published, tid, muted_source_id, span) if written else None
    inverse = (
        UnmuteSource(spans=opens) if (opens := [*(own.spans if own else ()), *siblings]) else None
    )
    ids = frozenset({edit.id})
    held = _completed_holds(
        published,
        project,
        ids,
        defaults=defaults,
        context=CompletedHoldContext(
            manual_ids=ids
            if is_human_intent(application_intent) or is_human_intent(edit.boundary_intent)
            else frozenset(),
            observation=observed,
        ),
    )
    if held:
        return held[0]
    return project, (
        tl_start,
        tl_end,
        list(per_track),
        {
            "scope": getattr(edit, "scope", "session") or "session",
            "mute": True,
            **({"source_id": edit.source_id} if edit.source_id is not None else {}),
            # What reverting subtracts: the muted region, fades included.
            "per_track_source": per_track,
        },
        inverse,
    )


@batch_scope()
def apply_lower(
    project: EpisodeProject,
    decision: EditDecision,
    db: float = LOWER_GAIN_DB,
    *,
    application_intent: CutIntent = CutIntent.PROGRAMMATIC,
    defaults: EffectiveConfig,
) -> bool:
    published = project
    project = _cut_copy(project)
    mapped = cut_placement.inspect_source_remove_placement(
        project, decision.model_copy(update={"type": EditDecisionType.MUTE})
    )
    observation = cut_safety.SourceCutObservations(
        (TimelineSec(decision.start), TimelineSec(decision.end))
        if isinstance(mapped, CutScopeHold)
        else mapped,
        mapped if isinstance(mapped, CutScopeHold) else None,
        None,
        cut_safety.PeerObservations(None, None),
        None,
    )
    tid = _pending_ops.require_track_id(decision)
    written_spans: list[tuple[float, float]] = []
    for clip in clips_for_track(project, tid):
        if clip.source_id not in project.equivalent_source_ids(tid, decision.source_id):
            continue
        if decision.end <= clip.source_start or decision.start >= clip.source_end:
            continue
        # Only the part no mute already silences: a lowered span never reopens, trims or
        # abuts a mute (render would hold the union at the mute's gain).
        hard = [(r.start_s, r.end_s) for r in clip.mute_regions if r.gain_db is None]
        for lo, hi in subtract_intervals([(decision.start, decision.end)], hard):
            if hi - lo < 1e-3:
                continue
            region = ClipMuteRegion(
                start_s=lo,
                end_s=hi,
                fade_out_ms=LOWER_FADE_MS,
                fade_in_ms=LOWER_FADE_MS,
                gain_db=db,
            )
            if add_source_mute(clip, region) and (lo, hi) not in written_spans:
                written_spans.append((lo, hi))
    if not written_spans:
        return False
    spans = [
        UnmuteSpan(track_id=tid, source_id=decision.source_id, start=lo, end=hi)
        for lo, hi in written_spans
    ]
    spans += mute_on_siblings(
        project,
        published,
        tid,
        decision.source_id,
        spans_meant(published, decision),
        ClipMuteRegion(
            start_s=decision.start,
            end_s=decision.end,
            fade_out_ms=LOWER_FADE_MS,
            fade_in_ms=LOWER_FADE_MS,
            gain_db=db,
        ),
    )
    archive_decision(
        project,
        decision,
        operation="approve_edits",
        timeline_start=observation.span[0],
        timeline_end=observation.span[1],
        track_ids=list(dict.fromkeys(span.track_id for span in spans)),
        params={
            "scope": "track",
            "mute": True,
            "source_id": decision.source_id,
            "lowered_db": db,
            "per_track_source": {tid: [decision.start, decision.end]},
        },
        inverse=UnmuteSource(spans=spans),
    )
    ids = frozenset({decision.id})
    held = _completed_holds(
        published,
        project,
        ids,
        defaults=defaults,
        context=CompletedHoldContext(
            observation=observation,
            mode="mute",
            manual_ids=ids
            if is_human_intent(application_intent) or is_human_intent(decision.boundary_intent)
            else frozenset(),
        ),
    )
    if held:
        return False
    receipts = cut_effects.complete_effect_receipts(published, project, [decision])
    if receipts:
        return False
    adopt_cut_copy(published, project)
    return True

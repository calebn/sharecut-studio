from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits import boundary_snap, filler_pacing, pending_ops
from podcast_mcp.edits.cut_inspect import (
    _scoped_session_timeline,
    inspect_source_remove,
    record_suggested_cut_speech,
    require_requested_source_span,
    require_source_remove,
    source_cut_placement,
)
from podcast_mcp.edits.cut_offers import assess_source_offer
from podcast_mcp.edits.cut_placement import CutScopeHold
from podcast_mcp.edits.cut_safety import CutScopeUnavailable, resolve_cut_scope
from podcast_mcp.edits.edit_author import current_authorship, current_queued_under
from podcast_mcp.edits.edit_reasons import (
    GUEST_SUGGEST_SPLIT_REASON,
    NL_MANUAL_REASON,
    NL_MATCH_REASON_PREFIX,
    NL_RANGE_REASON,
    NL_UTTERANCE_REASON_PREFIX,
    NL_WORDS_REASON,
)
from podcast_mcp.edits.filler_pacing import FillerPacingResult, paced_pad_for_span
from podcast_mcp.edits.inaudible_cuts import (
    CutWordIndex,
    OptimizedCutRange,
    optimize_source_cut_range,
)
from podcast_mcp.edits.placement_spans import (
    SpanMapper,
    placement_span_mapper,
    played_span,
    span_around_cuts,
    whole_span,
)
from podcast_mcp.edits.session_air import SessionAir
from podcast_mcp.edits.source_removals import REQUEST_ID, ScopeChangedAtApproval
from podcast_mcp.edits.speech_energy_guard import PeerSpeechBlocked
from podcast_mcp.edits.transcript_cut_groups import (
    _is_pause,
    _joining_remove_ids,
    _keeps_independent_review,
    _merge_groups,
    _ordinary_remove_survivor,
    _same_merge_identity,
)
from podcast_mcp.edits.transcript_search import derive_combined_transcript, phrase_matches
from podcast_mcp.engines.clip_origin import lane_player
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import (
    CombinedTranscript,
    CutIntent,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    Transcript,
)
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.util.batch_scope import frozen_state
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.timebase import SourceSec
from podcast_mcp.util.tracks import unknown_track

__all__ = [
    "AppendDecisionOptions",
    "SourceRemoveOptions",
    "_is_pause",
    "_joining_remove_ids",
    "_keeps_independent_review",
    "_merge_groups",
    "_ordinary_remove_survivor",
    "_same_merge_identity",
    "add_remove_decision",
    "append_remove_decision",
    "append_split_decision",
    "coalesce_edits",
    "cut_text_match",
    "cut_time_range",
    "cut_utterance",
    "cut_words",
    "time_range_from_utterance",
    "time_range_from_words",
]


@dataclass(frozen=True)
class AppendDecisionOptions:
    """Optional provenance and tuning metadata for :func:`append_remove_decision`."""

    crossfade_ms: int = 10
    cut_confidence: float | None = None
    boundary_mode: str | None = None
    replace_gap_sec: float | None = None
    next_burst_sec: float | None = None
    scope: str = "session"
    decision_type: EditDecisionType = EditDecisionType.REMOVE
    decision_id: str | None = None
    author: str | None = None


@dataclass(frozen=True)
class SourceRemoveOptions:
    """Source-placement and coalescing options for :func:`add_remove_decision`."""

    source_id: str | None = None
    source_aware: bool = False
    merge_ids: set[str] | None = None


def time_range_from_words(
    transcript: Transcript, start_word_index: int, end_word_index: int
) -> tuple[float, float]:
    words = transcript.words
    if not words:
        raise CodedValueError(
            "Transcript has no words. Transcribe that track first.", code="no_transcript_words"
        )
    if not 0 <= start_word_index <= end_word_index < len(words):
        raise CodedValueError(
            f"Words {start_word_index} to {end_word_index} are not in this transcript. "
            f"It has words 0 to {len(words) - 1}. Search it again for the words you mean.",
            code="word_index_out_of_range",
        )
    return words[start_word_index].start, words[end_word_index].end


def time_range_from_utterance(
    combined: CombinedTranscript, utterance_index: int
) -> tuple[str, str | None, float, float, str]:
    if utterance_index < 0 or utterance_index >= len(combined.utterances):
        raise CodedValueError(
            f"Utterance index out of range: {utterance_index}", code="utterance_index_out_of_range"
        )
    utt = combined.utterances[utterance_index]
    return utt.track_id, utt.source_id, utt.start, utt.end, utt.text


def _cut_transcript_for_source(
    project: EpisodeProject, track_id: str, source_id: str | None
) -> Transcript | None:
    return project.transcript_for_source(track_id, source_id)


def append_remove_decision(
    project: EpisodeProject,
    track_id: str,
    start: float,
    end: float,
    *,
    reason: str = NL_MANUAL_REASON,
    review_required: bool = True,
    defaults: EffectiveConfig,
    options: AppendDecisionOptions | None = None,
) -> EditDecision:
    """Append a remove or mute decision without waveform optimization or coalescing.

    ``options.decision_id`` is the generator's stable hit id; omitted, the id is random.
    """
    opts = options or AppendDecisionOptions()
    if end <= start:
        raise CodedValueError(
            "end must be greater than start. Pick an end after the start.",
            code="range_end_before_start",
        )
    if opts.decision_type not in (EditDecisionType.REMOVE, EditDecisionType.MUTE):
        raise CodedValueError("decision_type must be remove or mute", code="edit_type_invalid")
    decision = EditDecision(
        id=opts.decision_id or f"cut_{uuid.uuid4().hex[:8]}",
        track_id=track_id,
        type=opts.decision_type,
        start=start,
        end=end,
        crossfade_ms=opts.crossfade_ms,
        reason=reason,
        review_required=review_required,
        applied=False,
        cut_confidence=opts.cut_confidence,
        boundary_mode=opts.boundary_mode,
        replace_gap_sec=opts.replace_gap_sec,
        next_burst_sec=opts.next_burst_sec,
        scope=opts.scope,
        author=opts.author,
        queued_under=current_queued_under(),
    )

    require_source_remove(project, decision)

    assess_source_offer(project, decision, defaults=defaults)
    project.edit_decisions.append(decision)
    return decision


def append_split_decision(
    project: EpisodeProject,
    at_time: float,
    track_ids: list[str],
    *,
    reason: str = GUEST_SUGGEST_SPLIT_REASON,
    review_required: bool = True,
    author: str | None = None,
) -> EditDecision:
    """Append a pending blade/split decision (timeline clock, start == end)."""
    if not track_ids:
        raise CodedValueError(
            "track_ids required for split proposal. Pass at least one track id.",
            code="track_ids_empty",
        )
    decision = EditDecision(
        id=f"split_{uuid.uuid4().hex[:8]}",
        track_id=track_ids[0],
        type=EditDecisionType.SPLIT,
        start=float(at_time),
        end=float(at_time),
        crossfade_ms=0,
        reason=reason,
        review_required=review_required,
        applied=False,
        track_ids=list(track_ids),
        timebase="timeline",
        boundary_mode="timeline_split",
        author=author,
        queued_under=current_queued_under(),
    )
    project.edit_decisions.append(decision)
    return decision


def _stage_edit_decisions(project: EpisodeProject, extra: EditDecision) -> EpisodeProject:
    """Shallow-copy ``project`` and ``editorial`` with a new ``edit_decisions`` list."""
    editorial = project.editorial.model_copy()
    editorial.__dict__["edit_decisions"] = [*project.editorial.edit_decisions, extra]
    staged = project.model_copy()
    staged.__dict__["editorial"] = editorial
    return staged


def _requested_edit(
    track_id: str,
    start: float,
    end: float,
    reason: str,
    source_id: str | None = None,
    placement: RangeInterval | None = None,
) -> EditDecision:
    return EditDecision(
        id=REQUEST_ID,
        track_id=track_id,
        type=EditDecisionType.REMOVE,
        start=start,
        end=end,
        reason=reason,
        applied=False,
        source_id=source_id,
        source_timeline_span=placement,
    )


def _require_in_recording(project: EpisodeProject, track_id: str, start: float, end: float) -> None:
    track = project.track_by_id(track_id)
    if track is None:
        raise unknown_track(track_id, project)
    length = track.media.duration_sec if track.media else None
    if length is not None and not 0 <= start < end <= length:
        raise CodedValueError(
            f"{start:g} to {end:g} is not in the recording of {track_id}, "
            f"which has the seconds 0 to {length:g}.",
            code="range_outside_recording",
        )


def _place_request(
    project: EpisodeProject,
    track_id: str,
    start: float,
    end: float,
    *,
    reason: str,
    source: SourceRemoveOptions,
    map_spans: SpanMapper,
) -> RangeInterval | None:
    """Where the requested seconds play, less what earlier cuts took.

    A request by recording seconds alone stores a place only when parts of it are cut already.
    """
    if source.source_aware:
        spans = map_spans(start, end)
        span = played_span(project, track_id, source.source_id, (start, end), spans)
        if span is None:
            raise ScopeChangedAtApproval([CutScopeHold(REQUEST_ID, (), "source_geometry")], {})
    else:
        hold, _ = source_cut_placement(project, _requested_edit(track_id, start, end, reason))
        if hold:
            _require_in_recording(project, track_id, start, end)
        span = span_around_cuts(project, track_id, None, (start, end)) if hold else None
    return None if span is None else RangeInterval(start=float(span[0]), end=float(span[1]))


def _resolve_initial_source_placement(
    project: EpisodeProject,
    track_id: str,
    start: float,
    end: float,
    *,
    reason: str,
    source: SourceRemoveOptions,
) -> tuple[
    Transcript | None,
    SpanMapper,
]:
    transcript = (
        _cut_transcript_for_source(project, track_id, source.source_id)
        if source.source_aware
        else None
    )
    if source.source_aware and transcript is None and source.source_id is not None:
        raise CodedValueError(
            f"No transcript for track {track_id} source {source.source_id}. "
            "Transcribe that track first.",
            code="transcript_not_found",
        )
    map_spans = placement_span_mapper(project, track_id, source.source_id)
    placement = _place_request(
        project, track_id, start, end, reason=reason, source=source, map_spans=map_spans
    )
    require_requested_source_span(
        project, _requested_edit(track_id, start, end, reason, source.source_id, placement)
    )
    return transcript, map_spans


def _pace_and_optimize_span(
    project: EpisodeProject,
    track_id: str,
    start: float,
    end: float,
    *,
    defaults: EffectiveConfig,
    use_inaudible_opt: bool | None,
    transcript: Transcript | None,
    source: SourceRemoveOptions,
) -> tuple[FillerPacingResult, OptimizedCutRange, float, float]:
    # Pace from the requested span first so waveform snap cannot pull a boundary
    # onto the next word and then room-tone-expand across real dialogue.
    pacing_kwargs: dict[str, Any] = {"defaults": defaults, "cut_kind": "nl"}
    if source.source_aware:
        pacing_kwargs["transcript"] = transcript
    paced = filler_pacing.apply_filler_pacing(project, track_id, start, end, **pacing_kwargs)
    if paced is None:
        raise CodedValueError(
            "cut would leave flanking words closer than min_gap_after_filler_sec; "
            "widen the retained gap or leave this hesitation in",
            code="filler_gap_too_small",
        )
    optimizer_kwargs: dict[str, Any] = {"force_enabled": use_inaudible_opt, "defaults": defaults}
    if source.source_aware:
        optimizer_kwargs.update(source_id=source.source_id)
        if transcript is not None:
            optimizer_kwargs["word_index"] = CutWordIndex.from_transcript(transcript, track_id)
    opt = optimize_source_cut_range(project, track_id, paced.start, paced.end, **optimizer_kwargs)
    # Keep room-tone pad intent; clamp optimized bounds inside the paced window.
    # Trailing-energy may extend past ``paced.end`` only when the next ASR token
    # overlaps the filler (um→you); otherwise keep lead-in on the next onset
    # (know→like) so it doesn't start cold after the silence pad.
    cut_start, cut_end = opt.start, opt.end
    if paced.pad is not None:
        cut_start = min(max(cut_start, paced.start), paced.end)
        if paced.allow_trailing_past_end and opt.details.get("trailing_energy_extended"):
            cut_end = max(cut_end, cut_start + 0.001)
        else:
            cut_end = max(min(cut_end, paced.end), cut_start)
    if cut_end <= cut_start:
        cut_start, cut_end = paced.start, paced.end
    return paced, opt, cut_start, cut_end


def _stage_and_coalesce_remove(
    project: EpisodeProject,
    decision: EditDecision,
    *,
    track_id: str,
    defaults: EffectiveConfig,
    source: SourceRemoveOptions,
) -> EditDecision:
    staged = _stage_edit_decisions(project, decision)
    placed = decision.source_timeline_span is not None
    joining_ids = _joining_remove_ids(
        staged.edit_decisions,
        decision.id,
        merge_gap_sec=0.05,
        allow_primary_witness_completion=placed,
    )
    if source.merge_ids is not None:
        joining_ids &= source.merge_ids | {decision.id}
    coalesce_edits(
        staged,
        track_id=track_id,
        defaults=defaults,
        merge_ids=joining_ids,
        requested=placed,
    )
    same_id = [row for row in staged.edit_decisions if row.id == decision.id]
    candidates = same_id or [
        row
        for row in staged.edit_decisions
        if row.id in joining_ids
        and not _keeps_independent_review(row, decision)
        and _ordinary_remove_survivor(row, decision)
    ]
    if len(candidates) != 1 or not _ordinary_remove_survivor(candidates[0], decision):
        raise RuntimeError("source remove has no unique ordinary survivor")
    survivor = candidates[0]
    assess_source_offer(staged, survivor, defaults=defaults)
    project.edit_decisions = staged.edit_decisions
    return survivor


def add_remove_decision(
    project: EpisodeProject,
    track_id: str,
    start: float,
    end: float,
    *,
    reason: str = NL_MANUAL_REASON,
    review_required: bool = True,
    crossfade_ms: int = 10,
    use_inaudible_opt: bool | None = None,
    defaults: EffectiveConfig,
    source: SourceRemoveOptions | None = None,
) -> EditDecision:
    if end <= start:
        raise CodedValueError(
            "end must be greater than start. Pick an end after the start.",
            code="range_end_before_start",
        )
    src = source or SourceRemoveOptions()
    transcript, map_spans = _resolve_initial_source_placement(
        project, track_id, start, end, reason=reason, source=src
    )
    paced, opt, cut_start, cut_end = _pace_and_optimize_span(
        project,
        track_id,
        start,
        end,
        defaults=defaults,
        use_inaudible_opt=use_inaudible_opt,
        transcript=transcript,
        source=src,
    )
    placement_witness = _place_request(
        project, track_id, cut_start, cut_end, reason=reason, source=src, map_spans=map_spans
    )

    replace_gap = None if paced.pad is None else paced.pad.seconds(cut_start, cut_end)
    review = review_required
    cut_reason = reason
    decision_id = f"cut_{uuid.uuid4().hex[:8]}"
    resolved = resolve_cut_scope(
        project,
        track_id,
        cut_start,
        cut_end,
        defaults=defaults,
        _admissible_spans=(
            [(float(placement_witness.start), float(placement_witness.end))]
            if placement_witness is not None
            else None
        ),
    )
    if isinstance(resolved, CutScopeUnavailable):
        raise ScopeChangedAtApproval([CutScopeHold(decision_id, (), "scope_unavailable")], {})
    guard = resolved.guard
    if guard is not None and guard.action == "skip":
        raise PeerSpeechBlocked(guard.blocking_track_ids)
    if guard is not None and guard.blocked:
        peers = ",".join(guard.blocking_track_ids)
        review = True
        cut_reason = f"{reason}:other_speaking:{peers}"
    elif resolved.scope == "track":
        review = True

    decision = EditDecision(
        id=decision_id,
        track_id=track_id,
        type=EditDecisionType.REMOVE,
        start=cut_start,
        end=cut_end,
        crossfade_ms=crossfade_ms,
        reason=cut_reason,
        review_required=review,
        applied=False,
        cut_confidence=opt.confidence,
        boundary_mode=opt.mode,
        replace_gap_sec=replace_gap,
        source_id=src.source_id if src.source_aware else None,
        source_timeline_span=placement_witness,
        **current_authorship(),
    )
    require_source_remove(project, decision)
    if guard is not None and guard.blocked:
        record_suggested_cut_speech(project, decision, defaults=defaults)
    return _stage_and_coalesce_remove(
        project, decision, track_id=track_id, defaults=defaults, source=src
    )


def coalesce_edits(
    project: EpisodeProject,
    *,
    track_id: str | None = None,
    merge_gap_sec: float = 0.05,
    defaults: EffectiveConfig,
    skip_counts: dict[str, int] | None = None,
    merge_ids: set[str] | None = None,
    requested: bool = False,
    verified_ids: set[str] | None = None,
    timeline: SessionTimeline | None = None,
    session_air: SessionAir | None = None,
) -> int:
    """Merge overlapping/adjacent same-track REMOVE/MUTE decisions with matching boundary modes.

    A merged cut that any padded cut went into is padded again from the merged span
    (``defaults`` supplies the pacing rule; see :func:`_merged_pad_sec`).

    A cut that someone ``requested`` with a stored place may complete the place of the cuts it
    joins and span parts that are cut already; the merged source interval is still mapped and
    validated before publication.
    """
    if merge_ids == set():
        return 0
    owned = [
        row
        for row in project.edit_decisions
        if (merge_ids is None or row.id in merge_ids)
        and (track_id is None or row.track_id == track_id)
        and row.type in (EditDecisionType.REMOVE, EditDecisionType.MUTE)
        and row.exact_range is None
    ]
    owned_ids = {row.id for row in owned}
    result = [row for row in project.edit_decisions if row.id not in owned_ids]
    merged_count = 0

    # Only copied decisions change during this loop. Keep the speaking index local
    # to these reads of the current clips and transcripts.
    air: SessionAir | None = session_air
    st = timeline or (SessionTimeline(project, frozen=True) if owned else None)

    def pause_air() -> SessionAir:
        nonlocal air
        air = air or SessionAir(project, timeline=st)
        return air

    with frozen_state(), _scoped_session_timeline(st):
        for rows in _merge_groups(
            owned,
            merge_gap_sec=merge_gap_sec,
            allow_primary_witness_completion=requested,
        ):
            if skip_counts is None:
                for row in rows:
                    if (
                        row.type is EditDecisionType.REMOVE
                        and not row.applied
                        and row.timebase == "source"
                    ):
                        require_source_remove(project, row)
            group = [row.model_copy(deep=True) for row in rows]
            survivor = boundary_snap.fold_coalesced_group(group)
            merged_count += len(group) - 1
            if len(group) > 1:
                survivor.boundary_intent = CutIntent.PROGRAMMATIC
                survivor.replace_gap_sec = _merged_pad_sec(project, group, defaults)
                if any(row.source_timeline_span is not None for row in group):
                    assert st is not None
                    tid = pending_ops.require_track_id(survivor)
                    plays = lane_player(project)
                    has_lane_clips = any(plays(clip, tid) for clip in project.clips)
                    selected_source_ids = project.equivalent_source_ids(tid, survivor.source_id)
                    s_lo, s_hi = SourceSec(survivor.start), SourceSec(survivor.end)
                    if None in selected_source_ids and not has_lane_clips:
                        merged_spans = st.map_source_span(tid, s_lo, s_hi)
                    elif has_lane_clips:
                        merged_spans = st.map_placements_source_span(
                            tid, selected_source_ids, s_lo, s_hi
                        )
                    else:
                        merged_spans = []
                    whole = survivor.start, survivor.end
                    find = played_span if requested else whole_span
                    merged_span = find(
                        project, tid, survivor.source_id, whole, merged_spans, timeline=st
                    )
                    if merged_span is None:
                        if skip_counts is None:
                            raise ScopeChangedAtApproval(
                                [CutScopeHold(survivor.id, (), "source_geometry")], {}
                            )
                        skip_counts["source_geometry"] = skip_counts.get("source_geometry", 0) + 1
                        continue
                    survivor.source_timeline_span = RangeInterval(
                        start=float(merged_span[0]), end=float(merged_span[1])
                    )
            if (
                survivor.type == EditDecisionType.REMOVE
                and not survivor.applied
                and survivor.timebase == "source"
            ):
                if skip_counts is None:
                    if len(group) > 1:
                        require_source_remove(project, survivor)
                elif len(group) > 1 or verified_ids is None or survivor.id not in verified_ids:
                    assessment = inspect_source_remove(
                        project, survivor, pause_air=pause_air, timeline=st
                    )
                    if isinstance(assessment, CutScopeHold):
                        skip_counts[assessment.reason] = skip_counts.get(assessment.reason, 0) + 1
                        continue
            if len(group) > 1:
                assess_source_offer(project, survivor, defaults=defaults, session_timeline=st)
            result.append(survivor)
    project.edit_decisions = result
    return merged_count


def _merged_pad_sec(
    project: EpisodeProject, group: list[EditDecision], defaults: EffectiveConfig
) -> float | None:
    """The pad for the cut ``group`` merged into; ``group[0]`` already spans the merge.

    Padded filler and NL cuts are paced again from the merged span, so a cut that now
    removes more is padded for what it removes instead of keeping the larger old pad
    (#1129). A pause's pad is not paced: it makes up a retained stretch that earlier
    ripples shortened, so the largest of those is kept beside the paced pad.
    """
    padded = [e for e in group if e.replace_gap_sec is not None]
    shortfalls = [e.replace_gap_sec or 0.0 for e in padded if _is_pause(e)]
    pad_sec = max(shortfalls, default=0.0)
    if len(shortfalls) < len(padded):
        top = group[0]
        tid = pending_ops.require_track_id(top)
        paced = paced_pad_for_span(
            project,
            tid,
            top.start,
            top.end,
            defaults,
            transcript=_cut_transcript_for_source(project, tid, top.source_id)
            if top.source_timeline_span is not None
            else None,
        )
        pad_sec = max(pad_sec, paced.seconds(top.start, top.end))
    return pad_sec if pad_sec > 0 else None


def cut_time_range(
    project: EpisodeProject,
    track_id: str,
    start: float,
    end: float,
    *,
    reason: str = NL_RANGE_REASON,
    review_required: bool = True,
    crossfade_ms: int = 10,
    use_inaudible_opt: bool | None = None,
    defaults: EffectiveConfig,
) -> EditDecision:
    return add_remove_decision(
        project,
        track_id,
        start,
        end,
        reason=reason,
        review_required=review_required,
        crossfade_ms=crossfade_ms,
        use_inaudible_opt=use_inaudible_opt,
        defaults=defaults,
    )


def cut_text_match(
    project: EpisodeProject,
    query: str,
    *,
    track_id: str | None = None,
    speaker: str | None = None,
    match_all: bool = False,
    review_required: bool = True,
    use_inaudible_opt: bool | None = None,
    defaults: EffectiveConfig,
) -> list[EditDecision]:
    matches = phrase_matches(project, query, track_id=track_id, speaker=speaker)
    # What no longer plays is cut already.
    matches = [m for m in matches if m.timeline_start is not None] or matches[:1]
    return [
        _cut_transcript_source_range(
            project,
            m.track_id,
            m.source_id,
            m.start,
            m.end,
            reason=f"{NL_MATCH_REASON_PREFIX}{query[:40]}",
            review_required=review_required,
            use_inaudible_opt=use_inaudible_opt,
            defaults=defaults,
        )
        for m in (matches if match_all else matches[:1])
    ]


def cut_utterance(
    project: EpisodeProject,
    utterance_index: int,
    *,
    review_required: bool = True,
    use_inaudible_opt: bool | None = None,
    defaults: EffectiveConfig,
) -> EditDecision:
    tid, source_id, start, end, text = time_range_from_utterance(
        derive_combined_transcript(project, defaults=defaults), utterance_index
    )
    return _cut_transcript_source_range(
        project,
        tid,
        source_id,
        start,
        end,
        reason=f"{NL_UTTERANCE_REASON_PREFIX}{text[:40]}",
        review_required=review_required,
        use_inaudible_opt=use_inaudible_opt,
        defaults=defaults,
    )


def cut_words(
    project: EpisodeProject,
    track_id: str,
    start_word_index: int,
    end_word_index: int,
    *,
    source_id: str | None = None,
    review_required: bool = True,
    use_inaudible_opt: bool | None = None,
    defaults: EffectiveConfig,
) -> EditDecision:
    transcript = _cut_transcript_for_source(project, track_id, source_id)
    if not transcript:
        raise CodedValueError(
            f"No transcript for track {track_id} source {source_id}. Transcribe that track first.",
            code="transcript_not_found",
        )
    start, end = time_range_from_words(transcript, start_word_index, end_word_index)
    return _cut_transcript_source_range(
        project,
        track_id,
        source_id,
        start,
        end,
        reason=NL_WORDS_REASON,
        review_required=review_required,
        use_inaudible_opt=use_inaudible_opt,
        defaults=defaults,
    )


def _cut_transcript_source_range(
    project: EpisodeProject,
    track_id: str,
    source_id: str | None,
    start: float,
    end: float,
    *,
    reason: str,
    review_required: bool,
    use_inaudible_opt: bool | None,
    defaults: EffectiveConfig,
) -> EditDecision:
    transcript = _cut_transcript_for_source(project, track_id, source_id)
    if transcript is None and source_id is not None:
        raise CodedValueError(
            f"No transcript for track {track_id} source {source_id}. Transcribe that track first.",
            code="transcript_not_found",
        )
    return add_remove_decision(
        project,
        track_id,
        start,
        end,
        reason=reason,
        review_required=review_required,
        use_inaudible_opt=use_inaudible_opt,
        defaults=defaults,
        source=SourceRemoveOptions(source_id=source_id, source_aware=True),
    )

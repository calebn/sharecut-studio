"""Resolving analyzed cuts into decisions and the analyze_fillers_and_pauses facade."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.acoustic_gap import (
    AcousticGapConfig,
)
from podcast_mcp.edits.audio_cache import build_track_audio_caches
from podcast_mcp.edits.cut_inspect import record_suggested_cut_speech
from podcast_mcp.edits.cut_placement import CutRejected
from podcast_mcp.edits.edit_author import current_authorship
from podcast_mcp.edits.filler_pacing import (
    pause_trim_is_imperceptible,
)
from podcast_mcp.edits.peer_copy_lag import PeerCopyLags
from podcast_mcp.edits.session_air import SessionAir
from podcast_mcp.edits.shared_pause import (
    PauseClaim,
    shared_pause_twins,
    trims_beside_word_cuts,
)
from podcast_mcp.edits.tighten_intensity import with_tighten_intensity
from podcast_mcp.edits.tighten_reasons import (
    FILLER_REASON_PREFIX,
    PAUSE_REASON_PREFIX,
    REPETITION_REASON_PREFIX,
    RESTART_REASON_PREFIX,
    RESTART_RETAKE_REASON_PREFIX,
    is_pause_reason,
)
from podcast_mcp.engines.mute_regions import (
    muted_source_spans,
    source_span_is_muted,
)
from podcast_mcp.engines.pcm_cache import TrackRmsCacheSet
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import (
    ClipMuteRegion,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    Transcript,
)
from podcast_mcp.util.intervals import HalfOpenIntervalIndex
from podcast_mcp.util.tracks import dialogue_track_ids

if TYPE_CHECKING:
    pass
from podcast_mcp.edits.cut_inspect import inspect_source_remove
from podcast_mcp.edits.cut_placement import CutScopeHold
from podcast_mcp.edits.pause_floor import peer_speech_indexes
from podcast_mcp.edits.tighten.acoustic_scan import _add_acoustic_candidates
from podcast_mcp.edits.tighten.candidate import (
    _AnalyzedCut,
    _count_skip,
    _CutCandidate,
    _speaker_cut_context,
    _word_indexes,
)
from podcast_mcp.edits.tighten.collect import (
    _collect_candidates,
)
from podcast_mcp.edits.tighten.pause_trim import pause_stretches
from podcast_mcp.edits.tighten.prepare import (
    analyze_candidates,
)

_RETAKE_CONTAINABLE_PREFIXES = (
    FILLER_REASON_PREFIX,
    PAUSE_REASON_PREFIX,
    REPETITION_REASON_PREFIX,
    RESTART_REASON_PREFIX,
)


def _drop_retake_overlapping_cuts(
    pairs: Sequence[tuple[_CutCandidate, _AnalyzedCut | None]],
    skip_counts: dict[str, int] | None,
) -> set[int]:
    """Drop same-track filler/pause/repetition/restart cuts overlapping a surviving retake."""
    retake_spans: dict[str, list[tuple[float, float, float, float]]] = {}
    for candidate, result in pairs:
        if result is not None and candidate.reason.startswith(RESTART_RETAKE_REASON_PREFIX):
            retake_spans.setdefault(candidate.track_id, []).append(
                (result.start, result.end, candidate.start, candidate.end)
            )
    if not retake_spans:
        return set()
    dropped: set[int] = set()
    for idx, (candidate, result) in enumerate(pairs):
        if result is None or candidate.reason.startswith(RESTART_RETAKE_REASON_PREFIX):
            continue
        if not candidate.reason.startswith(_RETAKE_CONTAINABLE_PREFIXES):
            continue
        spans = retake_spans.get(candidate.track_id, ())
        if any(
            min(result.end, r_end) - max(result.start, r_start) > 1e-6
            or (c_start - 1e-6 <= candidate.start and candidate.end <= c_end + 1e-6)
            for r_start, r_end, c_start, c_end in spans
        ):
            _count_skip(skip_counts, "retake:overlaps_cut")
            dropped.add(idx)
    return dropped


def _word_overlap_index(
    pairs: Sequence[tuple[_CutCandidate, _AnalyzedCut | None]],
    dropped: set[int],
) -> dict[str, HalfOpenIntervalIndex]:
    word_spans: dict[str, list[tuple[float, float]]] = {}
    for idx, (candidate, result) in enumerate(pairs):
        if (
            idx not in dropped
            and result is not None
            and candidate.cut_kind != "pause"
            and (
                not candidate.strictly_bounded
                or candidate.reason.startswith(RESTART_RETAKE_REASON_PREFIX)
            )
        ):
            word_spans.setdefault(candidate.track_id, []).append((result.start, result.end))
    return {tid: HalfOpenIntervalIndex.build(spans) for tid, spans in word_spans.items()}


def _clear_word_cuts(
    project: EpisodeProject,
    pairs: list[tuple[_CutCandidate, _AnalyzedCut | None]],
    dropped: set[int],
    skip_counts: dict[str, int] | None,
    timeline: SessionTimeline | None,
) -> None:
    """Move or drop the pause trims in ``pairs`` that share air with a surviving word cut.

    A trim is dropped as ``replaced_pause`` when half of it or less is left, or when what is
    left would no longer pass its own checks.
    """
    trims: dict[int, PauseClaim] = {}
    cuts: list[PauseClaim] = []
    for idx, (candidate, result) in enumerate(pairs):
        if (
            result is None
            or idx in dropped
            or result.decision_type != "remove"
            or result.scope != "session"
        ):
            continue
        claim = PauseClaim(result.track_id, result.start, result.end)
        if candidate.cut_kind == "pause":
            trims[idx] = claim
        else:
            cuts.append(claim)
    left = trims_beside_word_cuts(project, trims, cuts, timeline=timeline) if cuts else {}
    for idx, span in left.items():
        candidate, result = pairs[idx]
        if span is not None and result is not None:
            result = replace(result, start=span[0], end=span[1])
            assessed = inspect_source_remove(
                project,
                _decision_for_analyzed(result),
                heard_pause_sec=result.pause_sec,
                timeline=timeline,
            )
            span = None if isinstance(assessed, CutScopeHold) else span
        if span is None:
            _count_skip(skip_counts, "replaced_pause")
            dropped.add(idx)
        else:
            pairs[idx] = candidate, result


def _existing_applied_and_held(
    existing: Iterable[EditDecision],
) -> tuple[dict[str, HalfOpenIntervalIndex], set[str]]:
    applied_spans: dict[str, list[tuple[float, float]]] = {}
    held_ids: set[str] = set()
    for decision in existing:
        held_ids.add(decision.id)
        if decision.applied and decision.track_id is not None:
            applied_spans.setdefault(decision.track_id, []).append((decision.start, decision.end))
    return {
        tid: HalfOpenIntervalIndex.build(spans) for tid, spans in applied_spans.items()
    }, held_ids


def _accept_analyzed_candidate(
    candidate: _CutCandidate,
    outcome: _AnalyzedCut | CutRejected,
    *,
    applied_index: Mapping[str, HalfOpenIntervalIndex],
    held_ids: set[str],
    muted: Mapping[str, Sequence[ClipMuteRegion]] | None,
    skip_counts: dict[str, int] | None,
    project: EpisodeProject | None,
    timeline: SessionTimeline | None,
) -> _AnalyzedCut | None:
    if isinstance(outcome, CutRejected):
        prefix = (
            "acoustic:"
            if candidate.strictly_bounded and outcome.skip != "scope_unavailable"
            else ""
        )
        _count_skip(skip_counts, f"{prefix}{outcome.skip}")
        return None
    result: _AnalyzedCut | None = outcome
    index = applied_index.get(candidate.track_id)
    if index is not None and index.overlaps(outcome.start, outcome.end):
        _count_skip(skip_counts, "applied_overlap")
        result = None
    if (
        result is not None
        and result.decision_type == "mute"
        and source_span_is_muted(
            (muted or {}).get(candidate.track_id, ()), result.start, result.end
        )
    ):
        _count_skip(skip_counts, "already_muted")
        result = None
    if result is not None and result.hit_id in held_ids:
        _count_skip(skip_counts, "same_hit")
        result = None
    if result is not None and project is not None and result.decision_type == "remove":
        assessed = inspect_source_remove(
            project,
            _decision_for_analyzed(result),
            heard_pause_sec=result.pause_sec,
            timeline=timeline,
        )
        if isinstance(assessed, CutScopeHold):
            _count_skip(
                skip_counts,
                "imperceptible" if assessed.reason == "pause_imperceptible" else assessed.reason,
            )
            result = None
    if result is not None:
        held_ids.add(result.hit_id)
    return result


def _drop_bounded_and_replaced_pauses(
    pairs: Sequence[tuple[_CutCandidate, _AnalyzedCut | None]],
    dropped: set[int],
    skip_counts: dict[str, int] | None,
) -> None:
    word_index = _word_overlap_index(pairs, dropped)
    bounded_spans: dict[str, list[tuple[float, float]]] = {}
    for idx, (candidate, result) in enumerate(pairs):
        if idx in dropped or not candidate.strictly_bounded or result is None:
            continue
        if candidate.reason.startswith(RESTART_RETAKE_REASON_PREFIX):
            continue
        index = word_index.get(candidate.track_id)
        if index is not None and index.overlaps(result.start, result.end):
            _count_skip(skip_counts, "acoustic:overlaps_cut")
            dropped.add(idx)
            continue
        bounded_spans.setdefault(candidate.track_id, []).append((result.start, result.end))
    bounded_index = {
        tid: HalfOpenIntervalIndex.build(spans) for tid, spans in bounded_spans.items()
    }
    for idx, (candidate, result) in enumerate(pairs):
        if idx in dropped or result is None or candidate.cut_kind != "pause":
            continue
        index = bounded_index.get(candidate.track_id)
        if index is not None and index.overlaps(result.start, result.end):
            _count_skip(skip_counts, "acoustic:replaced_pause")
            dropped.add(idx)


def _drop_imperceptible_and_shared_pauses(
    pairs: list[tuple[_CutCandidate, _AnalyzedCut | None]],
    dropped: set[int],
    *,
    project: EpisodeProject | None,
    skip_counts: dict[str, int] | None,
    timeline: SessionTimeline | None,
) -> None:
    if project is None:
        for idx, (candidate, result) in enumerate(pairs):
            if (
                result is not None
                and idx not in dropped
                and (heard := result.pause_sec or candidate.pause_sec) is not None
                and pause_trim_is_imperceptible(
                    result.end - result.start - (result.replace_gap_sec or 0.0), heard
                )
            ):
                _count_skip(skip_counts, "imperceptible")
                dropped.add(idx)
        return
    _clear_word_cuts(project, pairs, dropped, skip_counts, timeline)
    twins = shared_pause_twins(
        project,
        [
            PauseClaim(result.track_id, result.start, result.end, candidate.yields)
            if result is not None
            and idx not in dropped
            and candidate.cut_kind == "pause"
            and result.scope == "session"
            else None
            for idx, (candidate, result) in enumerate(pairs)
        ],
        timeline=timeline,
    )
    for _ in twins:
        _count_skip(skip_counts, "shared_pause")
    dropped |= twins


def _resolve_analyzed_cuts(
    candidates: list[_CutCandidate],
    results: list[_AnalyzedCut | CutRejected],
    *,
    existing: Iterable[EditDecision] = (),
    muted: Mapping[str, Sequence[ClipMuteRegion]] | None = None,
    skip_counts: dict[str, int] | None = None,
    project: EpisodeProject | None = None,
    timeline: SessionTimeline | None = None,
) -> list[_AnalyzedCut]:
    """Resolve overlaps between analyzed cuts, preserving candidate order.

    Runs after analysis so it sees final (post-pacing) spans:

    * A cut overlapping an already *applied* decision in ``existing`` on the
      same track is dropped: applying does not suppress transcript words, so
      re-proposal would otherwise stack a pending duplicate over approved audio
      (coalescing never merges across ``applied``).
    * A cut whose hit id (:attr:`_CutCandidate.hit_id`) a decision in
      ``existing`` or an earlier cut already holds is dropped: it is that same hit
      again, and decision ids stay unique.
    * A strictly bounded (acoustic) cut overlapping a surviving word-based cut on
      the same track is dropped -- pacing may have widened ``filler:um`` across
      the gap.
    * A pause trim is replaced only by an acoustic cut that *survived* analysis;
      when the acoustic candidate is rejected the pause trim still stands.
    * With a ``project``, a pause trim keeps off a cut of words (:func:`_clear_word_cuts`).
      Then a trim that another track's longer one stands for (:func:`shared_pause_twins`)
      is dropped as ``shared_pause``. Only trims that survived everything above count, so
      one lost to the join gate or an overlap leaves its twin standing.
    """
    applied_index, held_ids = _existing_applied_and_held(existing)
    pairs = [
        (
            candidate,
            _accept_analyzed_candidate(
                candidate,
                outcome,
                applied_index=applied_index,
                held_ids=held_ids,
                muted=muted,
                skip_counts=skip_counts,
                project=project,
                timeline=timeline,
            ),
        )
        for candidate, outcome in zip(candidates, results, strict=True)
    ]
    dropped = _drop_retake_overlapping_cuts(pairs, skip_counts)
    _drop_bounded_and_replaced_pauses(pairs, dropped, skip_counts)
    _drop_imperceptible_and_shared_pauses(
        pairs, dropped, project=project, skip_counts=skip_counts, timeline=timeline
    )
    return [r for idx, (_, r) in enumerate(pairs) if r is not None and idx not in dropped]


def _decision_for_analyzed(result: _AnalyzedCut) -> EditDecision:
    return EditDecision(
        id=result.hit_id,
        track_id=result.track_id,
        type=EditDecisionType.MUTE if result.decision_type == "mute" else EditDecisionType.REMOVE,
        start=result.start,
        end=result.end,
        reason=result.reason,
        review_required=result.review_required,
        applied=False,
        crossfade_ms=result.crossfade_ms,
        cut_confidence=result.cut_confidence,
        boundary_mode=result.boundary_mode,
        replace_gap_sec=result.replace_gap_sec,
        next_burst_sec=result.next_burst_sec,
        scope=result.scope,
        **current_authorship(),
    )


def _apply_analyzed_cut(
    project: EpisodeProject,
    result: _AnalyzedCut,
    *,
    defaults: EffectiveConfig,
    timeline_caches: TrackRmsCacheSet | None = None,
    timeline: SessionTimeline | None = None,
) -> EditDecision:
    """Append the decision; the caller must have passed `_resolve_analyzed_cuts`."""
    decision = _decision_for_analyzed(result)
    if decision.review_required and (is_pause_reason(decision.reason) or result.peers_speaking):
        record_suggested_cut_speech(
            project, decision, defaults=defaults, timeline_caches=timeline_caches, timeline=timeline
        )
    project.edit_decisions.append(decision)
    return decision


def analyze_fillers_and_pauses(
    project: EpisodeProject,
    transcript: Transcript,
    defaults: dict[str, Any],
    *,
    skip_counts: dict[str, int] | None = None,
) -> list[EditDecision]:
    """Serial, single-transcript entry point (kept for direct/standalone callers
    and tests). The pipeline's hot path (propose_tighten_edits in edits/tighten/propose.py)
    instead flattens candidates across ALL transcripts and analyzes them in
    parallel before applying decisions serially -- see that module for why.

    Still builds a decode-once audio cache for this one track (see
    edits/audio_cache.py) so direct callers get the same speedup as the pipeline
    path, just without cross-track parallelism.

    Resolves ``tighten.intensity`` the same way (:func:`~podcast_mcp.edits.tighten_intensity.with_tighten_intensity`).
    """
    defaults = with_tighten_intensity(defaults)
    peer_indexes = peer_speech_indexes(project)
    candidates = _collect_candidates(
        transcript,
        defaults,
        project=project,
        skip_counts=skip_counts,
        peer_indexes=peer_indexes,
    )
    acoustic_enabled = AcousticGapConfig.from_tighten(defaults.get("tighten")).enabled
    # Peers too: a session ripple removes the same window from every dialogue
    # track, and the voiced-speech check reads each one it can.
    audio_caches = (
        build_track_audio_caches(
            project, dict.fromkeys([transcript.track_id, *dialogue_track_ids(project)])
        )
        if candidates or acoustic_enabled
        else {}
    )
    audio_cache = audio_caches.get(transcript.track_id)
    candidates = _add_acoustic_candidates(
        candidates,
        transcript,
        defaults,
        project=project,
        audio_cache=audio_cache,
        audio_caches=audio_caches,
        copy_lags=PeerCopyLags(project),
        skip_counts=skip_counts,
    )
    speaker_context = _speaker_cut_context(project) if candidates else None
    word_indexes = _word_indexes(project, candidates)
    air = SessionAir(project, audio_caches=audio_caches, word_indexes=word_indexes)
    candidates = pause_stretches(project, candidates, defaults, air, peer_indexes)
    results = analyze_candidates(
        project,
        candidates,
        defaults,
        audio_caches=audio_caches,
        speaker_context=speaker_context,
        peer_indexes=peer_indexes,
        word_indexes=word_indexes,
        session_air=air,
        max_workers=1,
    )
    resolved = _resolve_analyzed_cuts(
        candidates,
        results,
        existing=list(project.edit_decisions),
        muted=muted_source_spans(project),
        skip_counts=skip_counts,
        project=project,
    )
    return [_apply_analyzed_cut(project, result, defaults=defaults) for result in resolved]

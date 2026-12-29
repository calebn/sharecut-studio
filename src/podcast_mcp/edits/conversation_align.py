"""Places dialogue clips on one session timeline.

A whole-file clip is re-placed from the file offset; a split, trimmed or rippled
track keeps every timeline edit point and slips its source by the offset delta.
Never blades or splits media.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Set
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits import align_lane_clock
from podcast_mcp.edits.align_acoustic import (
    ACOUSTIC_AGREE_SEC,
    ACOUSTIC_FLOOR_SEC,
    ACOUSTIC_MIN_PEAK,
    LARGE_MOVE_MIN_PEAK,
    AcousticOffset,
    _AcousticCheck,
    _confirm_large_move,
    _confirm_small_bleed,
    kept_in_place,
    resolve_clip_wav,
)
from podcast_mcp.edits.align_apply import apply_alignment_plans
from podcast_mcp.edits.align_artifact import (
    align_artifact_path,
    recordings_only,
    write_alignment_artifact,
)
from podcast_mcp.edits.align_clips import (
    _equal_duration_units,
    _lock_plan,
    dialogue_align_units,
    durations_match,
    fixed_reference,
    pick_reference_track,
    recorded_together,
    reference_for,
    resolve_align_bound_sec,
    room_place_plan,
)
from podcast_mcp.edits.align_gaps import (
    WEAK_OFFSET_CAP_SEC,
    _gap_is_confident,
    _with_silence_refine,
    gap_offset_coarse_fine,
    late_join_offset,
)
from podcast_mcp.edits.align_latency_stage import _bleed_latency_stage
from podcast_mcp.edits.align_notes import (
    rate_kept_note,
    uncorrected_drift_note,
    uncorrected_steps_note,
)
from podcast_mcp.edits.align_plan import (
    BLEED_LAG_METHOD,
    REFERENCE_METHOD,
    AlignResult,
    ClipAlignPlan,
    large_move_sec_from_defaults,
)
from podcast_mcp.edits.align_settle import keep_cut_lanes
from podcast_mcp.edits.align_speech import (
    BLEED_MIN_SHARE,
    MAX_WORD_AUDIBILITY_SEC,
    MIN_BLEED_MATCHES,
    NGRAM_N,
    BleedRef,
    _own_speech_intervals,
    _track_peer_ngrams,
    bleed_phrase_offsets,
    build_bleed_ref,
    union_intervals,
)
from podcast_mcp.edits.split_align import fold_split_lanes, settle_split_lanes
from podcast_mcp.engines import bleed_latency
from podcast_mcp.engines.bleed_lag_segments import LagSteps
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.engines.transcript_align import WordToken, raise_if_cancelled
from podcast_mcp.engines.transcript_sync import words_come_back
from podcast_mcp.models import Clip, EpisodeProject, Track
from podcast_mcp.util.progress import ProgressTask, resolve_progress_task

log = logging.getLogger(__name__)


BLEED_IDENTITY_SEC = 1.0  # |bleed| below this → acoustic confirm (not blind identity)
BLEED_MIN_CONFIDENCE = 0.5


@dataclass(frozen=True)
class _ScorerKnobs:
    ngram_n: int
    min_bleed: int
    min_bleed_share: float
    bleed_identity_sec: float
    max_offset: float
    coarse_step: float
    fine_step: float
    max_word_sec: float
    acoustic: _AcousticCheck


@dataclass(frozen=True)
class _ClipSignals:
    tokens: list[WordToken]
    peers_tokens: list[list[WordToken]]
    peer_ngrams: set[str]
    union: list[tuple[float, float]]
    same_len: bool
    ref_audio: Path | None
    src_audio: Path | None


def _score_one_clip(
    clip: _ClipSignals,
    knobs: _ScorerKnobs,
    *,
    bleed_ref_index: BleedRef | None,
    prev_plan: ClipAlignPlan | None,
    cancel_check: Callable[[], bool] | None,
) -> ClipAlignPlan:
    bleed_ref = [] if bleed_ref_index else [w for pt in clip.peers_tokens for w in pt]
    bleed_off, _bleed_all, bleed_detail = bleed_phrase_offsets(
        bleed_ref,
        clip.tokens,
        n=knobs.ngram_n,
        min_confidence=BLEED_MIN_CONFIDENCE,
        ref_index=bleed_ref_index,
        min_matches=knobs.min_bleed,
        min_share=knobs.min_bleed_share,
    )
    if bleed_off is None:
        plan = _plan_from_gaps(clip, knobs, cancel_check)
        if bleed_detail:
            plan.detail = f"{plan.detail}; {bleed_detail}"
    else:
        plan = _plan_from_bleed(
            bleed_off, bleed_detail, clip, knobs, prev_plan=prev_plan, cancel_check=cancel_check
        )
    plan.bleed_offset_sec, plan.same_length_prior = bleed_off, clip.same_len
    return plan


def _plan_from_bleed(
    bleed_off: float,
    bleed_detail: str | None,
    clip: _ClipSignals,
    knobs: _ScorerKnobs,
    *,
    prev_plan: ClipAlignPlan | None,
    cancel_check: Callable[[], bool] | None,
) -> ClipAlignPlan:
    if abs(bleed_off) < knobs.bleed_identity_sec:
        if (
            prev_plan is not None
            and prev_plan.bleed_offset_sec is not None
            and abs(prev_plan.bleed_offset_sec - bleed_off) < 1e-9
            and prev_plan.method.startswith("bleed")
        ):
            detail = prev_plan.detail or "reused pass-1 bleed"
            return ClipAlignPlan("", "", prev_plan.offset_sec, prev_plan.method, detail)
        method, offset, detail = _confirm_small_bleed(
            bleed_off,
            bleed_detail=bleed_detail,
            ref_audio=clip.ref_audio,
            src_audio=clip.src_audio,
            check=knobs.acoustic,
            cancel_check=cancel_check,
        )
        return ClipAlignPlan("", "", offset, method, detail)
    return ClipAlignPlan("", "", bleed_off, "bleed", bleed_detail or "bleed")


def _plan_from_gaps(
    clip: _ClipSignals,
    knobs: _ScorerKnobs,
    cancel_check: Callable[[], bool] | None,
) -> ClipAlignPlan:
    own_iv = _own_speech_intervals(
        clip.tokens,
        [],
        ngram_n=knobs.ngram_n,
        max_word_sec=knobs.max_word_sec,
        peer_ngrams=clip.peer_ngrams,
    )
    gap = gap_offset_coarse_fine(
        clip.union,
        own_iv,
        max_offset_sec=knobs.max_offset,
        coarse_step=knobs.coarse_step,
        fine_step=knobs.fine_step,
        prior_offset=0.0,
        require_clear_over_prior=clip.same_len,
        cancel_check=cancel_check,
    )
    confident, why = _gap_is_confident(
        gap,
        max_offset=knobs.max_offset,
        fine_step=knobs.fine_step,
        n_islands=len(own_iv),
    )
    gap_wants_move = confident and abs(gap.offset_sec) > WEAK_OFFSET_CAP_SEC

    if gap_wants_move:
        offset, detail = _with_silence_refine(
            clip.union,
            own_iv,
            gap.offset_sec,
            f"gap score; islands={len(own_iv)}",
            max_offset=knobs.max_offset,
            cancel_check=cancel_check,
        )
        log.debug(
            "clip gaps move offset=%.3f (gap=%.3f why=%s); late-join skipped",
            offset,
            gap.offset_sec,
            why,
        )
        return ClipAlignPlan("", "", offset, "gaps", detail, gap.offset_sec)

    late_off, late_detail = late_join_offset(
        clip.union,
        own_iv,
        max_offset_sec=knobs.max_offset,
        fine_step=knobs.fine_step,
        cancel_check=cancel_check,
    )
    if late_off is not None:
        offset, detail = _with_silence_refine(
            clip.union,
            own_iv,
            late_off,
            late_detail or "late-join occupancy",
            max_offset=knobs.max_offset,
            cancel_check=cancel_check,
        )
        return ClipAlignPlan("", "", offset, "gaps_late", detail, gap.offset_sec)

    if confident:
        detail = f"gap score; islands={len(own_iv)}"
        return ClipAlignPlan("", "", gap.offset_sec, "gaps", detail, gap.offset_sec)
    if clip.same_len and abs(gap.offset_sec) >= WEAK_OFFSET_CAP_SEC:
        detail = "equal duration prior (gaps not confident)"
        return ClipAlignPlan("", "", 0.0, "same_length", detail, gap.offset_sec)
    detail = f"gap not confident ({why}; {gap.offset_sec:+.2f}s); held at 0"
    if late_detail:
        detail = f"{detail}; {late_detail}"
    return ClipAlignPlan("", "", 0.0, "weak_hold", detail, gap.offset_sec)


def _flagged(result: AlignResult) -> int:
    """How many lanes the bleed-latency solve could neither apply nor propose."""
    return sum(t.decision == "flag" for t in result.latency.tracks) if result.latency else 0


def _unsteady_lane(latency: bleed_latency.LatencySolution) -> str | None:
    """The one track every unsteady pair has in common, when there is exactly one.

    A pair is unsteady when its line really drifts: more than the tolerance across the span,
    at least ``MIN_LEVEL_DRIFT_RATE``, with or without steps. A pair that only steps, which
    reads ``drifting`` as a slope, is not. A recorder with a drifting clock or a jitter buffer that steps makes
    every pair it is in unsteady and no other; with three or more tracks the pairs
    among the others stay steady, so the lane is named. Two tracks cannot say which of them
    it is.
    """
    unsteady = [
        {p.source_track_id, p.mic_track_id}
        for p in latency.pairs
        if not p.steps_only
        and p.inlier_windows >= bleed_latency.MIN_LEVEL_WINDOWS
        and (
            p.stepped
            or (
                abs(p.trend_sec or 0.0) > latency.settings.tolerance_sec
                and abs(p.drift_rate_sec_per_sec or 0.0) >= bleed_latency.MIN_LEVEL_DRIFT_RATE
            )
        )
    ]
    shared = set.intersection(*unsteady) if unsteady else set()
    return next(iter(shared)) if len(shared) == 1 and len(latency.tracks) > 2 else None


def _rated_reference(project: EpisodeProject, result: AlignResult) -> str | None:
    """The reference when it is the only lane whose clips carry a clock rate (a lane set aside before).

    Once that lane sits on its drift line its pairs no longer drift, so only its rate says
    that the reference chosen again is the lane that was set aside the run before.
    """
    rated = {c.track_id for c in project.clips if c.timing and c.timing.drift_ppm}
    tracks = result.latency.tracks if result.latency else ()
    return (
        result.reference_track_id
        if len(tracks) > 2 and rated == {result.reference_track_id}
        else None
    )


def plan_with_steadier_reference(
    project: EpisodeProject,
    *,
    defaults: EffectiveConfig,
) -> AlignResult:
    """One latency per lane, or a clock per lane, then say what drift and steps were left.

    :mod:`edits.align_lane_clock` has the last word on steps. When it reads a lane that steps or
    drifts, the reference and every lane it reached come from there. When it reads them all
    steady, steps the first solve gave them are dropped, and so is a move of a lane in place.
    Otherwise, or where it cannot prove that the first solve's flags are wrong,
    :func:`_plan_with_steadier_reference` stands. Steps and rates it could not read are marked
    as not confirmed.

    An accepted take or an inserted segment gets no plan: it stays where the person put it.
    """
    project = recordings_only(project)
    result, finish = _plan_with_steadier_reference(project, defaults=defaults)
    if result.skipped_reason:
        return result
    settings = _latency_settings(defaults)
    clock = align_lane_clock.session_clock(
        project, settings, result.latency, _cancel_check(defaults), realign=_realign(defaults)
    )
    if clock is None or clock.steady:
        finish()  # otherwise these plans are replaced whole, so they are never finished
    if clock is not None and not clock.steady:
        if clock.reference == result.reference_track_id:
            finish(clocked=clock.lanes.keys())
            result.reference_note = None
        else:
            result = plan_conversation_alignment(
                project, defaults=defaults, reference_id=clock.reference, clocked=clock.lanes.keys()
            )
        align_lane_clock.place_on_clock(project, result, clock, settings)
    elif clock is not None and (
        still := align_lane_clock.disputed(project, result, clock, settings)
    ):
        if result.reference_track_id != clock.reference:
            result = plan_conversation_alignment(
                project, defaults=defaults, reference_id=clock.reference
            )
            still = align_lane_clock.disputed(project, result, clock, settings)
        if still:
            align_lane_clock.place_on_clock(project, result, still, settings)
    result.lane_rates = {
        c.track_id: c.timing.drift_ppm for c in project.clips if c.timing and c.timing.drift_ppm
    }
    flagged = {
        t.track_id
        for t in (result.latency.tracks if result.latency else ())
        if t.decision == "flag" and t.track_id in result.lane_rates
    }
    for plan in result.plans:
        if plan.track_id in flagged and plan.track_id != result.reference_track_id:
            plan.detail = (
                f"{plan.detail}; {rate_kept_note([plan.track_id], result.lane_rates, named=False)}"
            )
    result.drift_note = uncorrected_drift_note(project, result)
    note = uncorrected_steps_note(
        result.latency, result.reference_track_id, [p.detail for p in result.plans]
    )
    if note:
        result.steps_note = note
        for plan in result.plans:
            if plan.method == BLEED_LAG_METHOD:
                plan.detail = f"{plan.detail}; {note}"
    unread = align_lane_clock.unconfirmed_note(result, clock)
    result.steps_note = "; ".join(filter(None, (result.steps_note, unread))) or None
    result.lane_clock = clock
    return result


def _plan_with_steadier_reference(
    project: EpisodeProject,
    *,
    defaults: EffectiveConfig,
) -> tuple[AlignResult, Callable[..., None]]:
    """Plan every clip against the reference, again against a steadier one if it is the odd lane.

    The longest file is the default reference, and a recorder whose clock runs slow or
    whose jitter buffer stalls records the longest file. Its drift and steps then run
    through every pair it is in: the other lanes are flagged for them, or placed on its
    clock with their steps unread (#5589). When the solve finds the reference is that
    lane (:func:`_unsteady_lane`), the longest of the other tracks takes its place and
    the plan is made again. The new plan stands unless it flags more lanes than the first; it
    is tried only when the first plan flags a lane and the lane is in a stepped pair. A Host or
    a manifest-pinned lane is never replaced (:func:`~podcast_mcp.edits.align_clips.fixed_reference`).

    The choice rests on the latency solve alone, so the plans come back unfinished, with the
    call that finishes them.
    """
    later: list[Callable[..., None]] = []
    result = plan_conversation_alignment(project, defaults=defaults, later=later)
    finish = partial(_run_all, later)
    odd = _unsteady_lane(result.latency) if result.latency else None
    odd = odd or _rated_reference(project, result)
    stepping = any(
        p.stepped and odd in (p.source_track_id, p.mic_track_id)
        for p in (result.latency.pairs if result.latency else ())
    )
    if odd is None or odd != result.reference_track_id or not stepping or not _flagged(result):
        return result, finish
    tracks = {t.id: t for t in project.tracks}
    if fixed_reference(project, tracks[odd], realign=_realign(defaults)):
        return result, finish
    others = [tracks[t] for t in sorted({p.track_id for p in result.plans} - {odd})]
    tried: list[Callable[..., None]] = []
    trial = plan_conversation_alignment(
        project, defaults=defaults, reference_id=pick_reference_track(others).id, later=tried
    )
    if _flagged(trial) > _flagged(result):
        return result, finish
    trial.reference_note = (
        f"reference is {trial.reference_track_id}: {odd} drifts against every other "
        "track, so it was set aside as the reference"
    )
    return trial, partial(_run_all, tried)


def _run_all(calls: list[Callable[..., None]], *, clocked: Set[str] = frozenset()) -> None:
    for call in calls:
        call(clocked=clocked)


def _latency_settings(defaults: EffectiveConfig) -> bleed_latency.LatencySettings:
    cfg = defaults.get("align") or {}
    return bleed_latency.LatencySettings(
        tolerance_sec=float(cfg.get("bleed_lag_tolerance_sec", bleed_latency.TOLERANCE_SEC)),
        deadband_sec=float(cfg.get("bleed_lag_deadband_sec", bleed_latency.DEADBAND_SEC)),
    )


def _realign(defaults: EffectiveConfig) -> bool:
    return bool((defaults.get("align") or {}).get("realign", False))


def _cancel_check(defaults: EffectiveConfig) -> Callable[[], bool] | None:
    check = defaults.get("_pipeline_cancel_check")
    return check if callable(check) else None


_AlignUnit = tuple[Track, Clip, list[WordToken], float]


@dataclass(frozen=True)
class _AlignPlanConfig:
    knobs: _ScorerKnobs
    realign: bool
    large_move_sec: float
    large_min_peak: float
    confirm_fn: Callable[[Path, Path, float], AcousticOffset | None] | None
    latency_settings: bleed_latency.LatencySettings
    cancel_check: Callable[[], bool] | None


@dataclass(frozen=True)
class _ReferenceContext:
    tracks: list[Track]
    ref_track: Track
    ref_audio: Path | None
    ref_clips: list[Clip]
    ref_durs: list[float]
    ref_bleed_index: BleedRef | None
    offsets: dict[tuple[str, str], ClipAlignPlan]


@dataclass
class _AlignPassState:
    project: EpisodeProject
    units: list[_AlignUnit]
    pre_aligned: bool
    peer_ngrams_by_track: dict[str, set[str]]
    placed_iv: dict[tuple[str, str], list[tuple[float, float]]]


def _parse_align_plan_config(
    defaults: EffectiveConfig,
    durations: list[float],
) -> _AlignPlanConfig:
    # Scorer-only knobs are read inline; shared ones use *_from_defaults accessors.
    cfg = defaults.get("align") or {}
    large_move_sec = large_move_sec_from_defaults(defaults)
    # Near-identity bleed skips the stricter large-move confirmation; never above it.
    bleed_identity_sec = min(
        float(cfg.get("bleed_identity_sec", BLEED_IDENTITY_SEC)), large_move_sec
    )
    knobs = _ScorerKnobs(
        ngram_n=int(cfg.get("bleed_ngram", NGRAM_N)),
        min_bleed=int(cfg.get("min_bleed_matches", MIN_BLEED_MATCHES)),
        min_bleed_share=float(cfg.get("bleed_min_share", BLEED_MIN_SHARE)),
        bleed_identity_sec=bleed_identity_sec,
        max_offset=resolve_align_bound_sec(cfg.get("max_offset_sec"), durations=durations),
        coarse_step=float(cfg.get("coarse_step_sec", 0.5)),
        fine_step=float(cfg.get("fine_step_sec", 0.02)),
        max_word_sec=float(cfg.get("max_word_audibility_sec", MAX_WORD_AUDIBILITY_SEC)),
        acoustic=_AcousticCheck(
            min_peak=float(cfg.get("acoustic_min_peak", ACOUSTIC_MIN_PEAK)),
            floor_sec=float(cfg.get("acoustic_floor_sec", ACOUSTIC_FLOOR_SEC)),
            agree_sec=float(cfg.get("acoustic_agree_sec", ACOUSTIC_AGREE_SEC)),
            fn=defaults.get("_align_acoustic_fn"),
        ),
    )
    return _AlignPlanConfig(
        knobs=knobs,
        realign=_realign(defaults),
        large_move_sec=large_move_sec,
        large_min_peak=float(cfg.get("large_move_min_peak", LARGE_MOVE_MIN_PEAK)),
        confirm_fn=defaults.get("_align_acoustic_confirm_fn"),
        latency_settings=_latency_settings(defaults),
        cancel_check=_cancel_check(defaults),
    )


def _prepare_reference_context(
    project: EpisodeProject,
    units: list[_AlignUnit],
    *,
    reference_id: str | None,
    ngram_n: int,
) -> _ReferenceContext:
    tracks = list({t.id: t for t, _c, _tok, _d in units}.values())
    ref_track = reference_for(tracks, reference_id)
    ref_clip = next((c for t, c, _tok, _d in units if t.id == ref_track.id), None)
    ref_audio = resolve_clip_wav(project, ref_track, ref_clip) if ref_clip is not None else None
    ref_clips = clips_for_track(project, ref_track.id)

    offsets: dict[tuple[str, str], ClipAlignPlan] = {}
    ref_durs: list[float] = []
    ref_tokens: list[WordToken] = []
    for track, clip, tokens, dur in units:
        if track.id == ref_track.id:
            offsets[(track.id, clip.id)] = ClipAlignPlan(
                track_id=track.id,
                clip_id=clip.id,
                offset_sec=0.0,
                method=REFERENCE_METHOD,
                detail="reference track",
            )
            ref_durs.append(dur)
            ref_tokens.extend(tokens)

    ref_bleed_index = (
        build_bleed_ref(ref_tokens, n=ngram_n, min_confidence=BLEED_MIN_CONFIDENCE)
        if ref_tokens
        else None
    )
    return _ReferenceContext(
        tracks=tracks,
        ref_track=ref_track,
        ref_audio=ref_audio,
        ref_clips=ref_clips,
        ref_durs=ref_durs,
        ref_bleed_index=ref_bleed_index,
        offsets=offsets,
    )


def _peer_ngrams_for(
    track: Track,
    state: _AlignPassState,
    knobs: _ScorerKnobs,
) -> set[str]:
    grams = state.peer_ngrams_by_track.get(track.id)
    if grams is None:
        grams = _track_peer_ngrams(
            state.units,
            track.id,
            ngram_n=knobs.ngram_n,
            max_word_sec=knobs.max_word_sec,
        )
        state.peer_ngrams_by_track[track.id] = grams
    return grams


def _placed_intervals(
    track: Track,
    tokens: list[WordToken],
    offset: float,
    state: _AlignPassState,
    knobs: _ScorerKnobs,
) -> list[tuple[float, float]]:
    own_iv = _own_speech_intervals(
        tokens,
        [],
        ngram_n=knobs.ngram_n,
        max_word_sec=knobs.max_word_sec,
        peer_ngrams=_peer_ngrams_for(track, state, knobs),
    )
    return [(s + offset, e + offset) for s, e in own_iv]


def _rebuild_placed(
    state: _AlignPassState,
    offsets: dict[tuple[str, str], ClipAlignPlan],
    knobs: _ScorerKnobs,
) -> dict[tuple[str, str], list[tuple[float, float]]]:
    placed: dict[tuple[str, str], list[tuple[float, float]]] = {}
    for track, clip, tokens, _dur in state.units:
        plan = offsets.get((track.id, clip.id))
        if plan is None:
            continue
        placed[(track.id, clip.id)] = _placed_intervals(
            track, tokens, plan.offset_sec, state, knobs
        )
    return placed


def _score_unit_in_pass(
    unit: _AlignUnit,
    pass_i: int,
    cfg: _AlignPlanConfig,
    ref: _ReferenceContext,
    state: _AlignPassState,
    prog: ProgressTask,
) -> None:
    track, clip, tokens, dur = unit
    if track.id == ref.ref_track.id:
        prog.advance(1, message=f"Pass {pass_i + 1}: reference {clip.id}")
        return
    raise_if_cancelled(cfg.cancel_check)
    same_len = any(durations_match(dur, rd) for rd in ref.ref_durs)
    locked = _lock_plan(
        state.project,
        track,
        clip,
        same_len=same_len,
        pre_aligned=state.pre_aligned,
        ref_clips=ref.ref_clips,
        realign=cfg.realign,
    )
    if locked is not None:
        ref.offsets[(track.id, clip.id)] = locked
        state.placed_iv[(track.id, clip.id)] = _placed_intervals(
            track, tokens, locked.offset_sec, state, cfg.knobs
        )
        prog.advance(1, message=f"Pass {pass_i + 1}: locked {clip.id}")
        return
    peer_ivs = [iv for (tid, _cid), iv in state.placed_iv.items() if tid != track.id]
    union = union_intervals(peer_ivs)
    # Peers = other tracks only (never self — self n-grams force Δ=0).
    peers = [tok for t, _c, tok, _d in state.units if t.id != track.id]
    src_audio = resolve_clip_wav(state.project, track, clip)
    signals = _ClipSignals(
        tokens=tokens,
        peers_tokens=peers,
        peer_ngrams=_peer_ngrams_for(track, state, cfg.knobs),
        union=union,
        same_len=same_len,
        ref_audio=ref.ref_audio,
        src_audio=src_audio,
    )
    scored = _score_one_clip(
        signals,
        cfg.knobs,
        bleed_ref_index=ref.ref_bleed_index,
        prev_plan=ref.offsets.get((track.id, clip.id)),
        cancel_check=cfg.cancel_check,
    )
    scored = _confirm_large_move(
        scored,
        ref_audio=ref.ref_audio,
        src_audio=src_audio,
        large_move_sec=cfg.large_move_sec,
        min_peak=cfg.large_min_peak,
        agree_sec=cfg.knobs.acoustic.agree_sec,
        confirm_fn=cfg.confirm_fn,
        prev_plan=ref.offsets.get((track.id, clip.id)),
        cancel_check=cfg.cancel_check,
    )
    if in_place := room_place_plan(state.project, track, clip, ref.ref_clips):
        together = recorded_together(clip, ref.ref_clips)
        scored = kept_in_place(scored, in_place, together, cfg.large_move_sec)
    scored.track_id = track.id
    scored.clip_id = clip.id
    ref.offsets[(track.id, clip.id)] = scored
    # Mid-pass: later tracks see this placement in the peer union.
    state.placed_iv[(track.id, clip.id)] = _placed_intervals(
        track, tokens, scored.offset_sec, state, cfg.knobs
    )
    prog.advance(1, message=f"Pass {pass_i + 1}: clip {clip.id}")


def plan_conversation_alignment(
    project: EpisodeProject,
    *,
    defaults: EffectiveConfig,
    reference_id: str | None = None,
    clocked: Set[str] = frozenset(),
    later: list[Callable[..., None]] | None = None,
) -> AlignResult:
    """Every clip's plan; with ``later``, the call that adds its latency steps goes there."""
    units = dialogue_align_units(project)
    if len(units) < 2:
        return AlignResult(
            skipped_reason="skipped (<2 dialogue clips)",
            large_move_sec=large_move_sec_from_defaults(defaults),
        )

    cfg = _parse_align_plan_config(defaults, [d for _t, _c, _tok, d in units])
    ref = _prepare_reference_context(
        project,
        units,
        reference_id=reference_id,
        ngram_n=cfg.knobs.ngram_n,
    )
    state = _AlignPassState(
        project=project,
        units=units,
        pre_aligned=_equal_duration_units(project, units) is not None,
        peer_ngrams_by_track={},
        placed_iv={},
    )
    clip_total = max(1, len(units) * 2)

    with resolve_progress_task(
        "align_tracks",
        "Aligning conversation",
        total=clip_total,
        prefer_parent=True,
    ) as prog:
        prog.set_phase("search_bleed", "Scoring bleed windows…")
        for pass_i in range(2):
            state.placed_iv = _rebuild_placed(state, ref.offsets, cfg.knobs)
            for unit in units:
                _score_unit_in_pass(unit, pass_i, cfg, ref, state, prog)
        raise_if_cancelled(cfg.cancel_check)
        prog.set_phase("bleed_latency", "Measuring each lane's lag behind its bleed…")
        solve = partial(
            _bleed_latency_stage, project, units, ref.offsets, ref.ref_track.id, ref.ref_clips
        )
        check = partial(raise_if_cancelled, cfg.cancel_check)
        latency, steps = None, _no_steps
        if {t.id for t in ref.tracks} - {ref.ref_track.id}:
            latency, steps = solve(
                cfg.latency_settings, realign=cfg.realign, clocked=clocked, check=check
            )
    result = AlignResult(
        reference_track_id=ref.ref_track.id,
        large_move_sec=cfg.large_move_sec,
        latency=latency,
    )
    finish = partial(_finish_plans, result, ref.offsets, steps, clocked=clocked)
    if later is None:
        finish()
    else:
        result.plans = list(ref.offsets.values())  # which tracks have clips, for a reference trial
        later.append(finish)
    return result


def _no_steps(clocked: Set[str] = frozenset()) -> dict[str, LagSteps]:
    return {}


def _finish_plans(
    result: AlignResult,
    offsets: dict[tuple[str, str], ClipAlignPlan],
    steps: Callable[..., dict[str, LagSteps]],
    *,
    clocked: Set[str] = frozenset(),
) -> None:
    """Search for latency steps, then list the plans: reference first, then by track and clip."""
    result.lag_segments = steps(clocked=clocked)
    result.plans = sorted(
        offsets.values(),
        key=lambda p: (0 if p.method == REFERENCE_METHOD else 1, p.track_id, p.clip_id),
    )


def run_conversation_align(
    project: EpisodeProject,
    *,
    defaults: EffectiveConfig,
) -> AlignResult:
    folded = fold_split_lanes(project)
    result = plan_with_steadier_reference(folded.view, defaults=defaults)
    if result.skipped_reason:
        write_alignment_artifact(project, result)
        return result
    if not _realign(defaults):
        keep_cut_lanes(folded.view, result)
    clips = [clip.model_copy(deep=True) for clip in project.clips]
    before = folded.view.model_copy(update={"timeline": folded.view.timeline.model_copy(deep=True)})
    try:
        with words_come_back(project, {track.id for track in project.tracks}):
            apply_alignment_plans(folded.view, result, defaults=defaults)
            settle_split_lanes(folded, result)
            unsure = align_lane_clock.unverified_note(
                before, folded.view, result, result.lane_clock, _latency_settings(defaults)
            )
            result.steps_note = "; ".join(filter(None, (result.steps_note, unsure))) or None
            write_alignment_artifact(project, result)
    except Exception:
        project.clips = clips
        align_artifact_path(project).unlink(missing_ok=True)
        raise
    return result

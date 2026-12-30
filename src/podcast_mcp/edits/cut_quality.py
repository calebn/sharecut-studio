from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from podcast_mcp.config.defaults import EffectiveConfig, join_micro_fade_ms
from podcast_mcp.edits.audio_cache import (
    JUMP_SAMPLE_RATE,
    TrackAudioCache,
    composited_window_rms_db,
    source_gate_fill_path,
    track_level_profile,
)
from podcast_mcp.edits.inaudible_cuts import (
    CutWordIndex,
    InaudibleCutConfig,
    OptimizedCutRange,
    _distance_to_nearest_boundary,
    _retained_word_boundaries,
    optimize_source_cut_range,
)
from podcast_mcp.engines.audio_audit import measure_window_rms_db
from podcast_mcp.engines.clips_ops import JOIN_GAP_TOLERANCE_SEC
from podcast_mcp.engines.pcm_cache import TrackRmsCache
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB
from podcast_mcp.util.tracks import track_audio_path

if TYPE_CHECKING:
    from podcast_mcp.models import EditDecision, EpisodeProject


@dataclass(frozen=True)
class CutRisk:
    score: float
    reasons: list[str] = field(default_factory=list)

    @property
    def too_risky(self) -> bool:
        return self.score >= 1.0


def _heuristics(defaults: EffectiveConfig) -> dict[str, float | int]:
    h = defaults.get("analysis", {}).get("heuristics", {})
    return {
        "boundary_jump_db": float(h.get("boundary_jump_db", 12.0)),
        "min_fade_ms": int(h.get("min_fade_ms", 10)),
        "recommended_fade_ms": int(h.get("recommended_fade_ms", 20)),
    }


def _tighten_cfg(defaults: EffectiveConfig) -> dict[str, Any]:
    return defaults.get("tighten", {})


def word_margin_violation_sec(
    project: EpisodeProject,
    track_id: str,
    start: float,
    end: float,
    *,
    config: InaudibleCutConfig | None = None,
    word_index: CutWordIndex | None = None,
    defaults: EffectiveConfig,
) -> float:
    cfg = config or InaudibleCutConfig.from_defaults(defaults=defaults)
    margin = cfg.min_word_margin_ms / 1000.0
    if margin <= 0:
        return 0.0
    bounds = (
        word_index.retained_view(start, end)
        if word_index is not None
        else _retained_word_boundaries(project, track_id, exclude_start=start, exclude_end=end)
    )
    start_gap = margin - _distance_to_nearest_boundary(start, bounds)
    end_gap = margin - _distance_to_nearest_boundary(end, bounds)
    return max(0.0, start_gap, end_gap)


def measure_join_jump_db(
    project: EpisodeProject,
    track_id: str,
    join_time: float,
    *,
    audio_cache: TrackAudioCache | None = None,
) -> float | None:
    if audio_cache is not None:
        pre = audio_cache.jump.rms_db(max(0.0, join_time - 0.05), join_time)
        post = audio_cache.jump.rms_db(join_time, join_time + 0.05)
        return None if (pre is None or post is None) else abs(post - pre)
    try:
        path = track_audio_path(project, track_id)
    except ValueError:
        return None
    fill_path = source_gate_fill_path(project, track_id)
    if fill_path is not None:
        pre = composited_window_rms_db(path, fill_path, max(0.0, join_time - 0.05), join_time)
        post = composited_window_rms_db(path, fill_path, join_time, join_time + 0.05)
    else:
        pre = measure_window_rms_db(path, max(0.0, join_time - 0.05), join_time)
        post = measure_window_rms_db(path, join_time, join_time + 0.05)
    if pre is None or post is None:
        return None
    return abs(post - pre)


JumpCache = dict[tuple[str, float], "float | None"]


@dataclass(frozen=True)
class CutRiskOptions:
    """Optional scoring context and memo caches for :func:`assess_cut_risk`."""

    filler_confidence: float | None = None
    boundary_confidence: float | None = None
    cache: JumpCache | None = None
    audio_cache: TrackAudioCache | None = None
    word_index: CutWordIndex | None = None
    score_joins: bool = True


_DEFAULT_CUT_RISK_OPTIONS = CutRiskOptions()


def _measure_join_jump_cached(
    project: EpisodeProject,
    track_id: str,
    join_time: float,
    cache: JumpCache | None,
    *,
    audio_cache: TrackAudioCache | None = None,
) -> float | None:
    """measure_join_jump_db, memoized per (track_id, join_time) when a cache is
    given. assess_cut_risk and recommend_cut_fade_ms are both called for the same
    candidate's boundaries and would otherwise each independently re-measure the
    same join -- callers processing one candidate should pass a fresh dict shared
    across both calls (see edits/tighten/prepare.py::_analyze_candidate).
    """
    if cache is None:
        return measure_join_jump_db(project, track_id, join_time, audio_cache=audio_cache)
    key = (track_id, round(join_time, 6))
    if key not in cache:
        cache[key] = measure_join_jump_db(project, track_id, join_time, audio_cache=audio_cache)
    return cache[key]


def recommend_cut_fade_ms(
    project: EpisodeProject,
    track_id: str,
    start: float,
    end: float,
    *,
    cut_kind: str = "filler",
    defaults: EffectiveConfig,
    cache: JumpCache | None = None,
    audio_cache: TrackAudioCache | None = None,
) -> int:
    h = _heuristics(defaults)
    tighten = _tighten_cfg(defaults)
    base = int(tighten.get("crossfade_ms", h["min_fade_ms"]))
    duration_ms = int((end - start) * 1000)
    if cut_kind == "pause":
        fade = max(base, min(150, duration_ms // 2 or base))
    else:
        fade = max(int(h["min_fade_ms"]), min(50, base + duration_ms // 4))

    start_jump = _measure_join_jump_cached(project, track_id, start, cache, audio_cache=audio_cache)
    end_jump = _measure_join_jump_cached(project, track_id, end, cache, audio_cache=audio_cache)
    jump = (
        max(j for j in (start_jump, end_jump) if j is not None)
        if (start_jump is not None or end_jump is not None)
        else 0.0
    )

    if jump >= float(h["boundary_jump_db"]):
        fade = max(fade, int(h["recommended_fade_ms"]), min(150, int(jump * 2)))
    return fade


def _resume_edge_rms_db(
    project: EpisodeProject,
    track_id: str,
    source_resume_sec: float,
    start_off: float,
    end_off: float,
    *,
    jump: TrackRmsCache | None = None,
) -> float | None:
    t0 = max(0.0, source_resume_sec + start_off)
    t1 = max(t0 + 0.005, source_resume_sec + end_off)
    if jump is not None:
        return jump.rms_db(t0, t1, floor_db=DIGITAL_SILENCE_DB)
    try:
        path = track_audio_path(project, track_id)
    except ValueError:
        return None
    fill_path = source_gate_fill_path(project, track_id)
    if fill_path is not None:
        return composited_window_rms_db(path, fill_path, t0, t1, floor_db=DIGITAL_SILENCE_DB)
    return measure_window_rms_db(path, t0, t1, floor_db=DIGITAL_SILENCE_DB)


def post_pad_fade_in_bounds_ms(defaults: EffectiveConfig) -> tuple[int, int]:
    tighten = _tighten_cfg(defaults)
    min_ms = int(tighten.get("filler_post_pad_fade_in_min_ms", 15))
    max_ms = int(tighten.get("filler_post_pad_fade_in_max_ms", 120))
    return (max_ms, min_ms) if max_ms < min_ms else (min_ms, max_ms)


def fade_reach_sec(
    project: EpisodeProject,
    edit: EditDecision,
    defaults: EffectiveConfig,
    *,
    slack_sec: float = JOIN_GAP_TOLERANCE_SEC,
) -> float:
    """The longest fade that can reach past a cut.

    A clip's own fade counts only when that clip is on the edit's track and its ramp reaches
    the edit: an edge at the cut, or a ramp that runs toward the cut and ends within
    ``slack_sec`` of it. One long fade elsewhere never widens the reach.
    """
    base_ms = max(
        edit.crossfade_ms,
        post_pad_fade_in_bounds_ms(defaults)[1],
        int(_tighten_cfg(defaults).get("filler_pre_pad_fade_out_ms", 5)),
    )
    slack = max(base_ms / 1000.0, slack_sec)
    lo, hi = edit.start, edit.end
    on_timeline = edit.timebase == "timeline"
    clip_ms = 0
    for c in project.clips:
        if c.track_id != edit.track_id:
            continue
        head, tail = (
            (c.timeline_start, c.timeline_end) if on_timeline else (c.source_start, c.source_end)
        )
        fade_in, fade_out = c.fade_in_ms / 1000.0, c.fade_out_ms / 1000.0
        if lo - slack <= head <= hi + slack or (lo - head <= fade_in + slack and head < lo):
            clip_ms = max(clip_ms, c.fade_in_ms)
        if lo - slack <= tail <= hi + slack or (tail - hi <= fade_out + slack and tail > hi):
            clip_ms = max(clip_ms, c.fade_out_ms)
    return max(base_ms, clip_ms) / 1000.0


LONG_FADE_SEC = 1.0


def long_fade_reach_sec(project: EpisodeProject, edit: EditDecision) -> float | None:
    """The longest manual clip fade of ``LONG_FADE_SEC`` or more that ramps within its own length
    of the cut on the edit's track, if any. Its ramp is not assessed as an effect of the cut
    (``cut_effects``); a cut held for another reason names it, since the ramp is part of the
    audio around the cut."""
    lo, hi = edit.start, edit.end
    on_timeline = edit.timebase == "timeline"
    longest = 0.0
    for c in project.clips:
        if c.track_id != edit.track_id:
            continue
        head, tail = (
            (c.timeline_start, c.timeline_end) if on_timeline else (c.source_start, c.source_end)
        )
        fade_in, fade_out = c.fade_in_ms / 1000.0, c.fade_out_ms / 1000.0
        if fade_in >= LONG_FADE_SEC and head <= hi and lo - (head + fade_in) <= fade_in:
            longest = max(longest, fade_in)
        if fade_out >= LONG_FADE_SEC and tail >= lo and (tail - fade_out) - hi <= fade_out:
            longest = max(longest, fade_out)
    return longest or None


def _fit_before_burst_ms(
    fade_ms: int, resume_sec: float, burst_sec: float, defaults: EffectiveConfig
) -> int:
    """``fade_ms`` capped so a ramp starting at ``resume_sec`` ends by ``burst_sec``."""
    headroom_ms = int((burst_sec - resume_sec) * 1000.0 + 1e-6)
    return max(join_micro_fade_ms(defaults), min(fade_ms, headroom_ms))


def recommend_post_pad_fade_in_ms(
    project: EpisodeProject,
    track_id: str,
    source_resume_sec: float,
    *,
    next_burst_sec: float | None = None,
    defaults: EffectiveConfig,
    jump: TrackRmsCache | None,
) -> int:
    """Silence/room-tone pad → speech: fade length from resume-edge energy.

    Scans a short look-ahead after ``source_resume_sec``. Quiet air keeps a
    tiny declick; a hot onset (and how late it arrives) lengthens the fade so
    it still covers the consonant - not a fixed 50/100 ms rule.

    ``next_burst_sec`` is the source time a plosive burst begins after the cut, when
    the cut proposal detected one (``EditDecision.next_burst_sec``). The fade then
    finishes before the burst, so the ramp never attenuates it; the join declick
    (``inaudible_cuts.micro_fade_ms``) is the floor. A gradual onset (fricative,
    glide, vowel) sets no cap: the fade may cover it.
    """
    min_ms, max_ms = post_pad_fade_in_bounds_ms(defaults)
    if max_ms <= 0:
        return 0
    tighten = _tighten_cfg(defaults)

    hot_under_speech_db = float(tighten.get("filler_post_pad_hot_under_speech_db", 7.0))
    look_ahead = float(tighten.get("filler_post_pad_look_ahead_ms", 120)) / 1000.0
    hop = 0.02

    peak_db: float | None = None
    peak_at = 0.0
    t = 0.0
    while t < look_ahead - 1e-9:
        db = _resume_edge_rms_db(
            project,
            track_id,
            source_resume_sec,
            t,
            min(t + hop, look_ahead),
            jump=jump,
        )
        if db is not None and (peak_db is None or db > peak_db):
            peak_db = db
            peak_at = t
        t += hop

    fade_ms = min_ms
    if peak_db is not None:
        profile = (
            jump.profile
            if jump is not None
            else track_level_profile(project, track_id, sample_rate=JUMP_SAMPLE_RATE)
        )
        quiet_db = profile.voice_floor_db
        hot_db = profile.speech_db - hot_under_speech_db
        span = max(1e-6, hot_db - quiet_db)
        energy_t = max(0.0, min(1.0, (peak_db - quiet_db) / span))
        energy_fade = round(min_ms + energy_t * (max_ms - min_ms))
        # Cover into a real onset (not quiet lead-in air) so a late L still softens.
        cover_fade = 0
        if peak_db > quiet_db + 3.0:
            cover_fade = round((peak_at + 0.025) * 1000)
        fade_ms = max(min_ms, min(max_ms, max(energy_fade, cover_fade)))
    if next_burst_sec is None:
        return fade_ms
    return _fit_before_burst_ms(fade_ms, source_resume_sec, next_burst_sec, defaults)


def recommend_prev_word_lead_out_ms(
    project: EpisodeProject,
    track_id: str,
    prev_end_sec: float,
    *,
    defaults: EffectiveConfig,
    audio_cache: TrackAudioCache | None = None,
    max_available_sec: float | None = None,
) -> int:
    """How far past ASR ``prev_end`` to keep before a replace-gap cut.

    Nasals/releases often ring past the transcript end. Scan until energy
    reaches the quiet floor (clamped).
    """
    tighten = _tighten_cfg(defaults)
    min_ms = int(tighten.get("filler_prev_word_lead_out_min_ms", 40))
    max_ms = int(tighten.get("filler_prev_word_lead_out_max_ms", 250))
    if max_ms < min_ms:
        min_ms, max_ms = max_ms, min_ms
    if max_ms <= 0:
        return 0

    look = float(tighten.get("filler_prev_word_look_ahead_ms", 300)) / 1000.0
    if max_available_sec is not None:
        look = min(look, max(0.0, max_available_sec))
    hop = 0.02

    saw_energy = False
    quiet_db = math.inf
    quiet_at: float | None = None
    t = 0.0
    while t < look - 1e-9:
        db = _resume_edge_rms_db(
            project,
            track_id,
            prev_end_sec,
            t,
            min(t + hop, look),
            jump=audio_cache.jump if audio_cache is not None else None,
        )
        if db is not None:
            if not saw_energy:
                quiet_db = track_level_profile(
                    project, track_id, audio_cache, sample_rate=JUMP_SAMPLE_RATE
                ).voice_floor_db
            saw_energy = True
            if db <= quiet_db:
                quiet_at = t
                break
        t += hop

    if not saw_energy:
        return min_ms
    out = max_ms if quiet_at is None else round((quiet_at + 0.02) * 1000)
    return max(min_ms, min(max_ms, out))


def assess_cut_risk(
    project: EpisodeProject,
    track_id: str,
    start: float,
    end: float,
    *,
    defaults: EffectiveConfig,
    options: CutRiskOptions = _DEFAULT_CUT_RISK_OPTIONS,
) -> CutRisk:
    """Score a cut from boundary and ASR confidence, word margins and, for a splice,
    the level jump at each edge. ``options.score_joins=False`` drops the jump terms
    for a cut whose edges meet a pad instead of each other (#978)."""
    tighten = _tighten_cfg(defaults)
    max_score = float(tighten.get("max_cut_risk_score", 0.65))
    reasons: list[str] = []
    score = 0.0

    if options.boundary_confidence is not None and options.boundary_confidence < 0.35:
        score += 0.35
        reasons.append(f"low boundary confidence ({options.boundary_confidence:.2f})")

    margin_violation = word_margin_violation_sec(
        project, track_id, start, end, word_index=options.word_index, defaults=defaults
    )
    if margin_violation > 0:
        score += min(0.35, margin_violation * 20.0)
        reasons.append(f"within word margin ({margin_violation * 1000:.0f}ms)")

    min_filler_conf = float(tighten.get("min_filler_confidence", 0.15))
    if options.filler_confidence is not None and options.filler_confidence < min_filler_conf:
        score += 0.25
        reasons.append(f"low filler ASR confidence ({options.filler_confidence:.2f})")

    if options.score_joins:
        h = _heuristics(defaults)
        for label, edge in (("start", start), ("end", end)):
            jump = _measure_join_jump_cached(
                project, track_id, edge, options.cache, audio_cache=options.audio_cache
            )
            if jump is not None and jump >= float(h["boundary_jump_db"]):
                score += 0.2
                reasons.append(f"harsh {label} join (~{jump:.1f} dB)")

    if end - start < 0.02:
        score += 0.15
        reasons.append("very short cut window")

    normalized = min(1.0, score / max(max_score, 1e-6))
    risk = CutRisk(score=normalized, reasons=reasons)
    if normalized >= 1.0:
        return CutRisk(score=1.0, reasons=reasons)
    return risk


def optimize_and_assess(
    project: EpisodeProject,
    track_id: str,
    start: float,
    end: float,
    *,
    filler_confidence: float | None = None,
    defaults: EffectiveConfig,
    force_enabled: bool | None = None,
    cache: JumpCache | None = None,
    audio_cache: TrackAudioCache | None = None,
    word_index: CutWordIndex | None = None,
) -> tuple[OptimizedCutRange, CutRisk]:
    tighten = _tighten_cfg(defaults)
    use_opt = tighten.get("inaudible_opt", True)
    if force_enabled is None:
        force_enabled = use_opt
    opt = optimize_source_cut_range(
        project,
        track_id,
        start,
        end,
        force_enabled=force_enabled,
        audio_cache=audio_cache,
        word_index=word_index,
        defaults=defaults,
    )
    risk = assess_cut_risk(
        project,
        track_id,
        opt.start,
        opt.end,
        defaults=defaults,
        options=CutRiskOptions(
            filler_confidence=filler_confidence,
            boundary_confidence=opt.confidence,
            cache=cache,
            audio_cache=audio_cache,
            word_index=word_index,
        ),
    )
    return opt, risk

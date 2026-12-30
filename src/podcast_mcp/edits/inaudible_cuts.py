from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import numpy as np

from podcast_mcp.config.defaults import (
    DEFAULT_MICRO_FADE_MS,
    EffectiveConfig,
    join_micro_fade_ms,
)
from podcast_mcp.edits import audio_cache as _ac
from podcast_mcp.edits.audio_cache import TrackAudioCache, track_level_profile
from podcast_mcp.edits.boundary_snap import (
    clamp_bounds_to_word_margins,
    quietest_hop_from_samples,
    refine_zero_crossing_hires,
    rms_db_hops,
    score_all_samples,
    score_sample_at,
    snap_boundary_window,
    zero_crossing_score,
)
from podcast_mcp.edits.inaudible_cut_words import (
    CutWordIndex as CutWordIndex,
)
from podcast_mcp.edits.inaudible_cut_words import (
    _distance_to_nearest_boundary as _distance_to_nearest_boundary,
)
from podcast_mcp.edits.inaudible_cut_words import (
    _enforce_word_margin as _enforce_word_margin,
)
from podcast_mcp.edits.inaudible_cut_words import (
    _nearest_word_boundary as _nearest_word_boundary,
)
from podcast_mcp.edits.inaudible_cut_words import (
    _retained_word_boundaries as _retained_word_boundaries,
)
from podcast_mcp.edits.inaudible_cut_words import (
    _RetainedBoundaryView as _RetainedBoundaryView,
)
from podcast_mcp.edits.pause_prosody import adaptive_trailing_silence_retain_sec
from podcast_mcp.edits.played_recording import played_range
from podcast_mcp.engines.align import load_mono_window
from podcast_mcp.engines.level_profile import LevelProfile, file_level_profile
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject, Track
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.dsp import clamp
from podcast_mcp.util.tracks import recording_audio_path, track_audio_path

CutMode = Literal["vocal_transcript_guided", "waveform_only"]
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class InaudibleCutConfig:
    enabled: bool = True
    search_window_ms: int = 40
    max_shift_ms: int = 80
    min_word_margin_ms: int = 5
    micro_fade_ms: int = DEFAULT_MICRO_FADE_MS
    weight_energy: float = 0.65
    weight_zero_cross: float = 0.2
    weight_continuity: float = 0.15
    # Short filler/NL cuts: extend end through a voiced blob that straddles the
    # word-timed boundary (ASR often ends "um" early while energy continues).
    short_cut_max_sec: float = 1.2
    trailing_energy_extend_ms: int = 350
    # Levels are dB over the track's voice floor (``LevelProfile.voice_floor_db``).
    trailing_energy_hot_over_floor_db: float = 6.0
    trailing_energy_quiet_over_floor_db: float = -3.0
    trailing_energy_hop_ms: int = 10
    # After a cut ends at a word boundary, absorb quiet dead air up to the next
    # word so restarts/ripples do not leave a double-breath. Only runs when the
    # entire gap to the next word is within max_sec (skips long silences).
    absorb_trailing_silence: bool = True
    absorb_trailing_silence_retain_sec: float = 0.4
    absorb_trailing_silence_max_sec: float = 2.0
    absorb_trailing_silence_quiet_over_floor_db: float = -3.0

    @classmethod
    def from_defaults(cls, defaults: EffectiveConfig) -> InaudibleCutConfig:
        cfg = defaults.get("inaudible_cuts", {})
        w = cfg.get("weights", {})
        return cls(
            enabled=bool(cfg.get("enabled", True)),
            search_window_ms=int(cfg.get("search_window_ms", 40)),
            max_shift_ms=int(cfg.get("max_shift_ms", 80)),
            min_word_margin_ms=int(cfg.get("min_word_margin_ms", 5)),
            micro_fade_ms=join_micro_fade_ms(defaults),
            weight_energy=float(w.get("energy", 0.65)),
            weight_zero_cross=float(w.get("zero_cross", 0.2)),
            weight_continuity=float(w.get("continuity", 0.15)),
            short_cut_max_sec=float(cfg.get("short_cut_max_sec", 1.2)),
            trailing_energy_extend_ms=int(cfg.get("trailing_energy_extend_ms", 350)),
            trailing_energy_hot_over_floor_db=float(
                cfg.get("trailing_energy_hot_over_floor_db", 6.0)
            ),
            trailing_energy_quiet_over_floor_db=float(
                cfg.get("trailing_energy_quiet_over_floor_db", -3.0)
            ),
            trailing_energy_hop_ms=int(cfg.get("trailing_energy_hop_ms", 10)),
            absorb_trailing_silence=bool(cfg.get("absorb_trailing_silence", True)),
            absorb_trailing_silence_retain_sec=float(
                cfg.get("absorb_trailing_silence_retain_sec", 0.4)
            ),
            absorb_trailing_silence_max_sec=float(cfg.get("absorb_trailing_silence_max_sec", 2.0)),
            absorb_trailing_silence_quiet_over_floor_db=float(
                cfg.get("absorb_trailing_silence_quiet_over_floor_db", -3.0)
            ),
        )


@dataclass(frozen=True)
class OptimizedCutRange:
    start: float
    end: float
    mode: CutMode
    shifted_start_ms: float
    shifted_end_ms: float
    confidence: float
    details: dict[str, float | str]


def detect_track_cut_mode(track: Track) -> CutMode:
    return "vocal_transcript_guided" if track.role.value == "dialogue" else "waveform_only"


def _zero_crossing_score(samples: np.ndarray, idx: int) -> float:
    return zero_crossing_score(samples, idx)


def _score_samples(
    samples: np.ndarray,
    idx: int,
    config: InaudibleCutConfig,
    *,
    sample_rate: int = 16000,
    speech_rms: float | None = None,
) -> float:
    return score_sample_at(samples, idx, config, sample_rate=sample_rate, speech_rms=speech_rms)


def _score_all_samples(
    samples: np.ndarray,
    config: InaudibleCutConfig,
    *,
    sample_rate: int = 16000,
    speech_rms: float | None = None,
) -> np.ndarray:
    """:func:`_score_samples` of every index; gain-invariant 15 ms RMS envelope + zero-cross."""
    return score_all_samples(samples, config, sample_rate=sample_rate, speech_rms=speech_rms)


def _read_audio_window(
    path: Path, start: float, duration: float, sample_rate: int, audio_cache: TrackAudioCache | None
) -> np.ndarray:
    if audio_cache is not None and audio_cache.waveform.sample_rate == sample_rate:
        return audio_cache.window(start, start + duration)
    return load_mono_window(path, start_sec=start, duration_sec=duration, sample_rate=sample_rate)


def _snap_boundary_to_waveform(
    path: Path,
    center_time: float,
    *,
    config: InaudibleCutConfig,
    sample_rate: int = 16000,
    side_window_sec: float | None = None,
    audio_cache: TrackAudioCache | None = None,
    speech_rms: float | None = None,
) -> float:
    window = side_window_sec if side_window_sec is not None else config.search_window_ms / 1000.0
    effective_rms = speech_rms
    if effective_rms is None and audio_cache is not None and audio_cache.profile.live:
        effective_rms = audio_cache.profile.speech_rms
    return snap_boundary_window(
        path,
        center_time,
        window_sec=window,
        sample_rate=sample_rate,
        config=config,
        speech_rms=effective_rms,
        read_window=lambda p, s, d, sr: _read_audio_window(p, s, d, sr, audio_cache),
        score_samples=_score_all_samples,
        refine_hires=refine_zero_crossing_hires,
    )


def _rms_db_hops(
    samples: np.ndarray, sample_rate: int, *, hop_ms: int
) -> list[tuple[float, float]]:
    return rms_db_hops(samples, sample_rate, hop_ms=hop_ms)


def _prev_word_end_at_or_before(
    project: EpisodeProject, track_id: str, t: float, word_index: CutWordIndex | None = None
) -> float | None:
    if word_index is not None:
        return word_index.prev_end(t + 1e-6)
    tr = project.transcript_for_track(track_id)
    ends = [
        float(w.end)
        for w in (tr.words if tr else ())
        if not w.suppressed and w.end > w.start and w.end <= t + 1e-6
    ]
    return max(ends) if ends else None


def _clamp_to_word_margins(
    project: EpisodeProject,
    track_id: str,
    bounds: tuple[float, float, float, float],
    *,
    margin_sec: float,
    max_shift: float,
    word_index: CutWordIndex | None,
) -> tuple[float, float, float | None]:
    _, _, orig_start, orig_end = bounds
    kept_bounds = (
        word_index.retained_view(orig_start, orig_end)
        if word_index is not None
        else _retained_word_boundaries(
            project, track_id, exclude_start=orig_start, exclude_end=orig_end
        )
    )
    return clamp_bounds_to_word_margins(
        bounds,
        prev_end=_prev_word_end_at_or_before(project, track_id, orig_start, word_index),
        next_start=_next_word_start_at_or_after(project, track_id, orig_end, word_index),
        margin_sec=margin_sec,
        max_shift=max_shift,
        enforce_margin=lambda t, orig, m, ms: _enforce_word_margin(t, orig, kept_bounds, m, ms),
    )


def _next_word_start_at_or_after(
    project: EpisodeProject, track_id: str, t: float, word_index: CutWordIndex | None = None
) -> float | None:
    """Start of the first transcript word with ``start >= t``."""
    if word_index is not None:
        return word_index.next_start(project, track_id, t - 1e-9)
    tr = project.transcript_for_track(track_id)
    if not tr:
        return None
    for w in tr.words:
        if w.end <= w.start:
            continue
        if w.start >= t - 1e-9:
            return float(w.start)
    return None


def _quietest_hop_end(
    path: Path,
    cut_end: float,
    search_limit: float,
    *,
    config: InaudibleCutConfig,
    sample_rate: int,
    audio_cache: TrackAudioCache | None,
) -> tuple[float, float, float] | None:
    if search_limit <= cut_end + 0.005:
        return None
    look_start = max(0.0, cut_end - 0.02)
    look_dur = search_limit - look_start
    if look_dur < 0.02:
        return None
    try:
        samples = _read_audio_window(path, look_start, look_dur, sample_rate, audio_cache)
    except Exception as exc:
        log.debug("Could not inspect trailing audio near %.3fs: %s", cut_end, exc)
        return None
    if samples.size < 8:
        return None
    return quietest_hop_from_samples(
        samples,
        look_start=look_start,
        cut_end=cut_end,
        hop_ms=config.trailing_energy_hop_ms,
        sample_rate=sample_rate,
    )


def _extend_end_past_trailing_energy(
    path: Path,
    cut_start: float,
    cut_end: float,
    *,
    config: InaudibleCutConfig,
    floor_db: float,
    sample_rate: int = 16000,
    audio_cache: TrackAudioCache | None = None,
    search_until: float | None = None,
) -> tuple[float, bool]:
    """Push cut_end to the quietest place before ``search_until`` (within max extend).

    Prefers the quietest RMS hop in ``[cut_end, min(search_until, cut_end + max_extend)]``.
    Never crosses ``search_until`` (enforcing ``min_word_margin_ms`` before the next word).

    Returns (new_end, extended).
    """
    max_extend = config.trailing_energy_extend_ms / 1000.0
    if max_extend <= 0 or (cut_end - cut_start) > config.short_cut_max_sec:
        return cut_end, False

    hard_cap = cut_end + max_extend
    search_limit = hard_cap
    if search_until is not None:
        if search_until <= cut_end:
            return cut_end, False
        search_limit = min(hard_cap, search_until)

    picked = _quietest_hop_end(
        path,
        cut_end,
        search_limit,
        config=config,
        sample_rate=sample_rate,
        audio_cache=audio_cache,
    )
    if picked is None:
        return cut_end, False
    new_end, end_db, quietest_db = picked

    hot = floor_db + config.trailing_energy_hot_over_floor_db
    quiet = floor_db + config.trailing_energy_quiet_over_floor_db
    improve_db = 3.0
    needs = end_db >= hot or end_db > quiet or quietest_db < end_db - improve_db
    if not needs or quietest_db >= end_db - 0.5:
        return cut_end, False
    if new_end <= cut_end + 1e-4:
        return cut_end, False
    return min(new_end, search_limit), True


def _region_is_quiet(
    path: Path,
    start: float,
    end: float,
    *,
    quiet_db: float,
    hop_ms: int,
    sample_rate: int,
    audio_cache: TrackAudioCache | None,
) -> bool:
    if end <= start + 0.01:
        return True
    try:
        samples = _read_audio_window(path, start, end - start, sample_rate, audio_cache)
    except Exception as exc:
        log.debug("Could not inspect quiet audio from %.3fs to %.3fs: %s", start, end, exc)
        return False
    hops = _rms_db_hops(samples, sample_rate, hop_ms=hop_ms) if samples.size >= 8 else []
    return bool(hops) and max(db for _, db in hops) <= quiet_db


def _absorb_trailing_silence(
    project: EpisodeProject,
    track_id: str,
    path: Path,
    cut_end: float,
    *,
    level_profile: LevelProfile,
    config: InaudibleCutConfig,
    sample_rate: int = 16000,
    audio_cache: TrackAudioCache | None = None,
    word_index: CutWordIndex | None = None,
) -> tuple[float, bool]:
    """Extend ``cut_end`` through quiet air before the next word, keeping an adaptive beat."""
    if not config.absorb_trailing_silence:
        return cut_end, False
    retain = adaptive_trailing_silence_retain_sec(
        project, track_id, cut_end, config.absorb_trailing_silence_retain_sec
    )
    max_gap = max(retain + 0.05, float(config.absorb_trailing_silence_max_sec))
    next_start = _next_word_start_at_or_after(project, track_id, cut_end, word_index)
    if next_start is None:
        return cut_end, False
    gap = next_start - cut_end
    if gap <= retain + 0.02 or gap > max_gap:
        return cut_end, False
    quiet_db = level_profile.voice_floor_db + config.absorb_trailing_silence_quiet_over_floor_db
    if not _region_is_quiet(
        path,
        cut_end,
        next_start,
        quiet_db=quiet_db,
        hop_ms=config.trailing_energy_hop_ms,
        sample_rate=sample_rate,
        audio_cache=audio_cache,
    ):
        return cut_end, False
    return next_start - retain, True


def _effective_cut_optimization_enabled(
    config: InaudibleCutConfig, force_enabled: bool | None
) -> bool:
    return config.enabled if force_enabled is None else force_enabled


def _clamp_end_to_ceiling(start: float, end: float, ceiling: float | None) -> float:
    return ceiling if ceiling is not None and end > ceiling and ceiling > start + 1e-4 else end


def _apply_trailing_end_passes(
    project: EpisodeProject,
    track_id: str,
    src: Path,
    bounds: tuple[float, float, float],
    *,
    cfg: InaudibleCutConfig,
    ceiling: float | None,
    source_id: str | None,
    audio_cache: TrackAudioCache | None,
    word_index: CutWordIndex | None,
) -> tuple[float, bool, bool]:
    start, end, orig_end = bounds
    margin_sec = max(0.0, cfg.min_word_margin_ms / 1000.0)
    trailing_extended = silence_absorbed = False
    profile: LevelProfile | None = None
    try:
        if ceiling is None:
            later_word = _next_word_start_at_or_after(project, track_id, end, word_index)
            ceiling = later_word - margin_sec if later_word is not None else None
        is_primary = _ac.is_primary_source(project, track_id, source_id)
        profile = (
            track_level_profile(project, track_id, audio_cache)
            if is_primary
            else file_level_profile(src)
        )
        end, trailing_extended = _extend_end_past_trailing_energy(
            src,
            start,
            end,
            config=cfg,
            floor_db=profile.voice_floor_db,
            audio_cache=audio_cache,
            search_until=ceiling,
        )
    except Exception as exc:
        log.debug("Could not extend trailing energy for %s: %s", track_id, exc)
    end = max(orig_end, start + 0.01) if end <= start + 1e-4 else end
    if profile is not None:
        try:
            end, silence_absorbed = _absorb_trailing_silence(
                project,
                track_id,
                src,
                end,
                level_profile=profile,
                config=cfg,
                audio_cache=audio_cache,
                word_index=word_index,
            )
        except Exception as exc:
            log.debug("Could not absorb trailing silence for %s: %s", track_id, exc)
    end = _clamp_end_to_ceiling(start, end, ceiling)
    end = max(orig_end, start + 0.01) if end <= start + 1e-4 else end
    return end, trailing_extended, silence_absorbed


def optimize_source_cut_range(
    project: EpisodeProject,
    track_id: str,
    start: float,
    end: float,
    *,
    config: InaudibleCutConfig | None = None,
    force_enabled: bool | None = None,
    audio_cache: TrackAudioCache | None = None,
    word_index: CutWordIndex | None = None,
    source_id: str | None = None,
    defaults: EffectiveConfig,
) -> OptimizedCutRange:
    cfg = config or InaudibleCutConfig.from_defaults(defaults=defaults)
    enabled = _effective_cut_optimization_enabled(cfg, force_enabled)
    track = project.track_by_id(track_id)
    if not track:
        return OptimizedCutRange(
            start=start,
            end=end,
            mode="waveform_only",
            shifted_start_ms=0.0,
            shifted_end_ms=0.0,
            confidence=0.0,
            details={"strategy": "passthrough:no-track"},
        )
    mode = detect_track_cut_mode(track)
    if end <= start:
        raise CodedValueError(
            "end must be after start. Pick an end later than the start.",
            code="range_end_before_start",
        )
    max_shift = cfg.max_shift_ms / 1000.0
    orig_start, orig_end = start, end
    trailing_extended = silence_absorbed = False
    src: Path | None = None
    selected_audio_cache: TrackAudioCache | None = None
    if enabled and mode == "vocal_transcript_guided":
        start = _nearest_word_boundary(project, track_id, start, max_shift, word_index)
        end = _nearest_word_boundary(project, track_id, end, max_shift, word_index)
    if enabled:
        try:
            src = (
                recording_audio_path(project, track_id, source_id)
                if source_id is not None
                else track_audio_path(project, track_id)
            )
            selected_audio_cache = _ac.select_source_audio_cache(
                project, track_id, source_id, src, audio_cache
            )
            start = _snap_boundary_to_waveform(
                src, start, config=cfg, audio_cache=selected_audio_cache
            )
            end = _snap_boundary_to_waveform(src, end, config=cfg, audio_cache=selected_audio_cache)
        except Exception as exc:
            log.debug("Could not snap cut boundaries for %s: %s", track_id, exc)
            src = None
    start = clamp(start, max(0.0, orig_start - max_shift), orig_start + max_shift)
    end = clamp(end, max(start + 0.001, orig_end - max_shift), orig_end + max_shift)
    end = max(orig_end, start + 0.01) if end <= start + 1e-4 else end
    margin_sec = max(0.0, cfg.min_word_margin_ms / 1000.0)
    next_word_ceiling: float | None = None
    if enabled and mode == "vocal_transcript_guided":
        start, end, next_word_ceiling = _clamp_to_word_margins(
            project,
            track_id,
            (start, end, orig_start, orig_end),
            margin_sec=margin_sec,
            max_shift=max_shift,
            word_index=word_index,
        )
    if enabled and mode == "vocal_transcript_guided" and src is not None:
        end, trailing_extended, silence_absorbed = _apply_trailing_end_passes(
            project,
            track_id,
            src,
            (start, end, orig_end),
            cfg=cfg,
            ceiling=next_word_ceiling,
            source_id=source_id,
            audio_cache=selected_audio_cache,
            word_index=word_index,
        )
    shifted_start_ms = (start - orig_start) * 1000.0
    shifted_end_ms = (end - orig_end) * 1000.0
    # Confidence: intentional extends should not tank score alone.
    shift_budget = cfg.max_shift_ms * 2 + (
        cfg.trailing_energy_extend_ms if trailing_extended else 0
    )
    if silence_absorbed:
        shift_budget += int(cfg.absorb_trailing_silence_max_sec * 1000)
    conf = max(0.0, 1.0 - (abs(shifted_start_ms) + abs(shifted_end_ms)) / max(1.0, shift_budget))
    strategy = "word+waveform" if mode == "vocal_transcript_guided" else "waveform"
    if trailing_extended:
        strategy = f"{strategy}+trailing_energy"
    if silence_absorbed:
        strategy = f"{strategy}+absorb_silence"
    return OptimizedCutRange(
        start=start,
        end=end,
        mode=mode,
        shifted_start_ms=shifted_start_ms,
        shifted_end_ms=shifted_end_ms,
        confidence=round(conf, 3),
        details={
            "strategy": strategy,
            "search_window_ms": float(cfg.search_window_ms),
            "max_shift_ms": float(cfg.max_shift_ms),
            "trailing_energy_extended": trailing_extended,
            "absorb_trailing_silence": silence_absorbed,
        },
    )


def optimize_timeline_cut_range(
    project: EpisodeProject,
    track_id: str,
    timeline_start: float,
    timeline_end: float,
    *,
    config: InaudibleCutConfig | None = None,
    force_enabled: bool | None = None,
    timeline: SessionTimeline | None = None,
    defaults: EffectiveConfig,
) -> OptimizedCutRange:
    if timeline_end <= timeline_start:
        raise CodedValueError(
            "timeline_end must be after timeline_start. Pick a timeline_end later than timeline_start.",
            code="range_end_before_start",
        )
    st = timeline or SessionTimeline(project, frozen=True)
    played = played_range(project, st, track_id, timeline_start, timeline_end)
    if played is None:
        track = project.track_by_id(track_id)
        mode: CutMode = detect_track_cut_mode(track) if track else "waveform_only"
        return OptimizedCutRange(
            timeline_start, timeline_end, mode, 0.0, 0.0, 0.0, {"strategy": "passthrough"}
        )
    cfg = config or InaudibleCutConfig.from_defaults(defaults=defaults)
    enabled = _effective_cut_optimization_enabled(cfg, force_enabled)
    word_index: CutWordIndex | None = None
    if enabled:
        tr = (
            project.transcript_for_source(track_id, played.source_id)
            if played.source_id is not None
            else project.transcript_for_track(track_id)
        )
        if tr is not None:
            window_pad = (
                max(0.0, cfg.max_shift_ms / 1000.0)
                + max(0.0, cfg.min_word_margin_ms / 1000.0)
                + max(0.0, cfg.trailing_energy_extend_ms / 1000.0)
                + max(2.5, cfg.absorb_trailing_silence_max_sec + 0.5)
            )
            word_index = CutWordIndex.for_window(
                tr, track_id, played.start - window_pad, played.end + window_pad
            )
    optimized = optimize_source_cut_range(
        project,
        track_id,
        played.start,
        played.end,
        config=cfg,
        force_enabled=enabled,
        source_id=played.source_id,
        word_index=word_index,
        defaults=defaults,
    )

    out_start, out_end = timeline_start, timeline_end
    if enabled:
        out_start = played.moved(st, track_id, timeline_start, optimized.start, played.start)
        out_end = played.moved(st, track_id, timeline_end, optimized.end, played.end)
    if out_end <= out_start:  # one edge of a very short range moved past the other
        out_start, out_end = timeline_start, timeline_end
    return OptimizedCutRange(
        out_start,
        out_end,
        optimized.mode,
        (optimized.start - played.start) * 1000.0,
        (optimized.end - played.end) * 1000.0,
        optimized.confidence,
        optimized.details,
    )

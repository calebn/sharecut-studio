"""Gain-invariant boundary snapping, 48 kHz zero-crossing refinement, and pacing metadata sync."""

from __future__ import annotations

import logging
import math
import wave
from collections.abc import Callable
from dataclasses import is_dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

import numpy as np

from podcast_mcp.engines.align import read_open_wav_mono_window
from podcast_mcp.util.batch_scope import scoped_by_file
from podcast_mcp.util.wav import open_wav

if TYPE_CHECKING:
    from podcast_mcp.edits.inaudible_cuts import InaudibleCutConfig, OptimizedCutRange

log = logging.getLogger(__name__)

ENVELOPE_WINDOW_SEC = 0.015
HIRES_REFINE_RATE = 48000
HIRES_REFINE_RADIUS_SEC = 0.005
_HIRES_MICRO_HALF_WINDOW_SEC = 0.0005
_MIN_SCALE = 1e-12
_CENTER_TIE_EPS = 1e-5


def select_best_index(scores: np.ndarray, *, center_idx: int) -> int:
    """Return index of minimum score, breaking exact/near ties toward ``center_idx``."""
    size = scores.size
    if size == 0:
        return 0
    clamped_center = min(max(0, center_idx), size - 1)
    clean = np.where(np.isnan(scores), np.inf, scores)
    tie_bias = _CENTER_TIE_EPS * (np.abs(np.arange(size) - clamped_center) / max(1, size))
    return int(np.argmin(clean + tie_bias))


def is_effectively_silent(samples: np.ndarray) -> bool:
    """True when a waveform slice contains only digital silence."""
    return samples.size == 0 or float(np.max(np.abs(samples))) <= _MIN_SCALE


def envelope_half_window(sample_rate: int, *, window_sec: float = ENVELOPE_WINDOW_SEC) -> int:
    """Half-width in samples for the smoothed RMS envelope (15 ms full window by default)."""
    return max(1, round(0.5 * window_sec * sample_rate))


def normalize_snap_samples(samples: np.ndarray, *, speech_rms: float | None = None) -> np.ndarray:
    """Normalize a waveform window so boundary scoring is invariant to uniform gain scaling.

    Uses ``speech_rms`` (from ``LevelProfile.speech_rms``) when live and finite; otherwise
    falls back to the window's own RMS so scaling the waveform by any positive constant ``k``
    cancels identically.
    """
    arr = np.asarray(samples, dtype=np.float64)
    if arr.size == 0:
        return arr
    if speech_rms is not None and math.isfinite(speech_rms) and speech_rms > _MIN_SCALE:
        scale = float(speech_rms)
    else:
        scale = float(np.sqrt(np.mean(arr * arr)))
    if not math.isfinite(scale) or scale <= _MIN_SCALE:
        return arr
    return arr / scale


def zero_crossing_score(samples: np.ndarray, idx: int) -> float:
    """Return 0 at a sign change, else the minimum absolute amplitude across the 3-sample neighborhood."""
    if idx <= 0 or idx >= samples.size - 1:
        return abs(float(samples[idx]))
    prev_v = float(samples[idx - 1])
    cur_v = float(samples[idx])
    nxt_v = float(samples[idx + 1])
    crossed = (prev_v <= 0 <= cur_v) or (cur_v <= 0 <= nxt_v) or (prev_v * cur_v < 0)
    if crossed:
        return 0.0
    return min(abs(prev_v), abs(cur_v), abs(nxt_v))


def _local_rms_prefix(norm: np.ndarray) -> np.ndarray:
    prefix = np.empty(norm.size + 1, dtype=np.float64)
    prefix[0] = 0.0
    np.cumsum(norm * norm, out=prefix[1:])
    return prefix


def score_sample_at(
    samples: np.ndarray,
    idx: int,
    config: InaudibleCutConfig,
    *,
    sample_rate: int = 16000,
    speech_rms: float | None = None,
    half_win: int | None = None,
) -> float:
    """Gain-invariant boundary score for one sample index (matches :func:`score_all_samples`)."""
    norm = normalize_snap_samples(samples, speech_rms=speech_rms)
    size = norm.size
    if size == 0:
        return 0.0
    hw = envelope_half_window(sample_rate) if half_win is None else max(1, half_win)
    prefix = _local_rms_prefix(norm)
    left = max(0, idx - hw)
    right = min(size, idx + hw)
    count = max(1, right - left)
    local_rms = math.sqrt(max(0.0, float(prefix[right] - prefix[left])) / count)
    amp = abs(float(norm[idx]))
    zc = zero_crossing_score(norm, idx)
    continuity = abs(float(norm[min(size - 1, idx + 1)] - norm[max(0, idx - 1)]))
    return (
        config.weight_energy * (local_rms + 0.25 * amp)
        + config.weight_zero_cross * zc
        + config.weight_continuity * continuity
    )


def score_all_samples(
    samples: np.ndarray,
    config: InaudibleCutConfig,
    *,
    sample_rate: int = 16000,
    speech_rms: float | None = None,
    half_win: int | None = None,
) -> np.ndarray:
    """Vectorized gain-invariant 15 ms RMS envelope + zero-cross + continuity boundary scores."""
    norm = normalize_snap_samples(samples, speech_rms=speech_rms)
    size = norm.size
    if size == 0:
        return np.empty(0, dtype=np.float64)
    hw = envelope_half_window(sample_rate) if half_win is None else max(1, half_win)
    prefix = _local_rms_prefix(norm)
    idx = np.arange(size)
    left = np.maximum(0, idx - hw)
    right = np.minimum(size, idx + hw)
    counts = np.maximum(1, right - left)
    local_rms = np.sqrt(np.maximum(0.0, prefix[right] - prefix[left]) / counts)
    prev = np.concatenate((norm[:1], norm[:-1]))
    nxt = np.concatenate((norm[1:], norm[-1:]))
    crossed = ((prev <= 0) & (norm >= 0)) | ((norm <= 0) & (nxt >= 0)) | (prev * norm < 0)
    abs_cur = np.abs(norm)
    zc = np.where(crossed, 0.0, np.minimum(np.minimum(np.abs(prev), abs_cur), np.abs(nxt)))
    zc[0], zc[-1] = abs_cur[0], abs_cur[-1]
    continuity = np.abs(nxt - prev)
    return (
        config.weight_energy * (local_rms + 0.25 * abs_cur)
        + config.weight_zero_cross * zc
        + config.weight_continuity * continuity
    )


def _probe_wav_rate(path: Path) -> int:
    with open_wav(path) as reader:
        return int(reader.getframerate())


def _native_wav_rate(path: Path) -> int | None:
    """``path``'s sample rate, read once per batch while a batch runs; ``None`` if unreadable."""
    try:
        return scoped_by_file("boundary_snap:wav_rate", path, None, lambda: _probe_wav_rate(path))
    except (OSError, ValueError, wave.Error):
        return None


def refine_zero_crossing_hires(
    path: Path,
    center_time: float,
    *,
    config: InaudibleCutConfig,
    coarse_rate: int,
    speech_rms: float | None = None,
    min_time: float,
    max_time: float,
) -> float:
    """Refine a coarse 15 ms envelope minimum to a native/48 kHz zero-crossing within ±5 ms.

    Uses a fast in-process WAV header check (no subprocess spawn). Non-WAV files or files
    already at or below ``coarse_rate`` keep ``center_time`` untouched.
    """
    if coarse_rate >= HIRES_REFINE_RATE or not path.is_file():
        return center_time
    native_sr = _native_wav_rate(path)
    if native_sr is None or native_sr <= coarse_rate:
        return center_time
    try:
        with open_wav(path) as reader:
            lo = max(0.0, min_time, center_time - HIRES_REFINE_RADIUS_SEC)
            hi = min(max_time, center_time + HIRES_REFINE_RADIUS_SEC)
            if hi - lo < 0.001:
                return center_time
            micro_hw = max(1, round(_HIRES_MICRO_HALF_WINDOW_SEC * native_sr))
            pad_sec = micro_hw / native_sr
            read_lo = max(0.0, lo - pad_sec)
            read_dur = (hi + pad_sec) - read_lo
            hires, _ = read_open_wav_mono_window(
                reader, start_sec=read_lo, duration_sec=read_dur, out_rate=native_sr
            )
    except (OSError, ValueError, wave.Error):
        return center_time
    lead = round((lo - read_lo) * native_sr)
    cand_n = min(hires.size - lead, max(0, round((hi - lo) * native_sr)))
    if cand_n < 8:
        return center_time
    cand = hires[lead : lead + cand_n]
    if is_effectively_silent(cand):
        return center_time
    all_scores = score_all_samples(
        hires,
        config,
        sample_rate=native_sr,
        speech_rms=speech_rms,
        half_win=micro_hw,
    )
    scores = all_scores[lead : lead + cand_n]
    center_idx = round((center_time - lo) * native_sr)
    best = select_best_index(scores, center_idx=center_idx)
    return lo + (best / native_sr)


def snap_boundary_window(
    path: Path,
    center_time: float,
    *,
    window_sec: float,
    sample_rate: int,
    config: InaudibleCutConfig,
    speech_rms: float | None,
    read_window: Callable[[Path, float, float, int], np.ndarray],
    score_samples: Callable[..., np.ndarray],
    refine_hires: Callable[..., float] = refine_zero_crossing_hires,
) -> float:
    """Snap ``center_time`` inside ``±window_sec`` using an untruncated 15 ms RMS envelope."""
    start = max(0.0, center_time - window_sec)
    duration = max(0.01, window_sec * 2)
    pad_sec = envelope_half_window(sample_rate) / sample_rate
    read_start = max(0.0, start - pad_sec)
    read_duration = (start + duration + pad_sec) - read_start
    samples = read_window(path, read_start, read_duration, sample_rate)
    lead = round((start - read_start) * sample_rate)
    cand_n = min(samples.size - lead, max(0, round(duration * sample_rate)))
    if cand_n < 8:
        return center_time
    cand = samples[lead : lead + cand_n]
    if is_effectively_silent(cand):
        return center_time
    all_scores = score_samples(samples, config, sample_rate=sample_rate, speech_rms=speech_rms)
    scores = all_scores[lead : lead + cand_n]
    best = select_best_index(scores, center_idx=round((center_time - start) * sample_rate))
    snapped = start + (best / sample_rate)
    return refine_hires(
        path,
        snapped,
        config=config,
        coarse_rate=sample_rate,
        speech_rms=speech_rms,
        min_time=start,
        max_time=start + duration,
    )


def clamp_bounds_to_word_margins(
    bounds: tuple[float, float, float, float],
    *,
    prev_end: float | None,
    next_start: float | None,
    margin_sec: float,
    max_shift: float,
    enforce_margin: Callable[[float, float, float, float], float],
) -> tuple[float, float, float | None]:
    """Clamp snapped bounds to kept-word floor/ceiling margins."""
    start, end, orig_start, orig_end = bounds
    prev_floor = min(orig_start, prev_end + margin_sec) if prev_end is not None else None
    next_ceiling = next_start - margin_sec if next_start is not None else None
    if margin_sec > 0:
        start = enforce_margin(start, orig_start, margin_sec, max_shift)
        end = enforce_margin(end, orig_end, margin_sec, max_shift)
        if prev_floor is not None and start < prev_floor < end - 1e-4:
            start = prev_floor
        if next_ceiling is not None and end > next_ceiling and next_ceiling > start + 1e-4:
            end = next_ceiling
        if end <= start + 1e-4:
            end = max(orig_end, start + 0.01)
    return start, end, next_ceiling


def rms_db_hops(samples: np.ndarray, sample_rate: int, *, hop_ms: int) -> list[tuple[float, float]]:
    """Return ``(offset_sec_from_window_start, rms_db)`` hops."""
    hop = max(1, int(sample_rate * hop_ms / 1000.0))
    count = samples.size // hop
    if count == 0:
        return []
    frames = samples[: count * hop].reshape(count, hop)
    rms = np.sqrt(np.square(frames, dtype=np.float64).sum(axis=1) / hop) + 1e-12
    return [(i * hop / sample_rate, 20.0 * math.log10(r)) for i, r in enumerate(rms.tolist())]


def quietest_hop_from_samples(
    samples: np.ndarray,
    *,
    look_start: float,
    cut_end: float,
    hop_ms: int,
    sample_rate: int,
) -> tuple[float, float, float] | None:
    """Return ``(new_end, end_db, quietest_db)`` for hops at or after ``cut_end``."""
    hops = rms_db_hops(samples, sample_rate, hop_ms=hop_ms)
    if not hops:
        return None
    end_rel = cut_end - look_start
    near_end = [db for t, db in hops if abs(t - end_rel) <= 0.015]
    after = [(t, db) for t, db in hops if t >= end_rel - 1e-9]
    if not after:
        return None
    end_db = max(near_end) if near_end else after[0][1]
    quietest_db = min(db for _, db in after)
    plateau = [(t, db) for t, db in after if db <= quietest_db + 0.5]
    best_t = min(plateau, key=lambda x: x[0])[0]
    return look_start + best_t, end_db, quietest_db


PACING_REANCHOR_TAG = "+pacing_reanchor"


def base_boundary_mode(mode: str | None) -> str | None:
    """Strip the ``+pacing_reanchor`` metadata suffix so coalescing compares base modes."""
    if mode is None:
        return None
    if mode.endswith(PACING_REANCHOR_TAG):
        return mode[: -len(PACING_REANCHOR_TAG)]
    return mode


def merge_boundary_modes(modes: Any) -> str | None:
    """Combine boundary modes across a coalesced group, keeping ``+pacing_reanchor`` if any had it."""
    items = list(modes)
    if not items:
        return None
    first = items[0]
    if first is None:
        return None
    base = base_boundary_mode(first)
    if base is None:
        return None
    if any(isinstance(m, str) and PACING_REANCHOR_TAG in m for m in items):
        return f"{base}{PACING_REANCHOR_TAG}"
    return base


def fold_coalesced_group(group: Any) -> Any:
    """Fold span, burst, review flag, and boundary mode from ``group[1:]`` into ``group[0]``."""
    survivor = group[0]
    for row in group[1:]:
        if row.end > survivor.end:
            survivor.next_burst_sec = row.next_burst_sec
        survivor.end = max(survivor.end, row.end)
        survivor.review_required = survivor.review_required or row.review_required
    if len(group) > 1:
        survivor.boundary_mode = merge_boundary_modes(row.boundary_mode for row in group)
    return survivor


def opt_was_reanchored(opt: Any) -> bool:
    """Return True when ``opt`` was moved by pacing or edge-gating after initial snap."""
    details = getattr(opt, "details", None)
    if not isinstance(details, dict):
        return False
    return str(details.get("strategy", "")).endswith((PACING_REANCHOR_TAG, "+edge_gate"))


def resolved_boundary_mode(opt: Any) -> str:
    """Return the boundary mode stamped onto a proposed decision after pacing/edge sync."""
    base = str(getattr(opt, "mode", ""))
    details = getattr(opt, "details", None)
    strategy = str(details.get("strategy", "")) if isinstance(details, dict) else ""
    if PACING_REANCHOR_TAG in strategy and PACING_REANCHOR_TAG not in base:
        return f"{base}{PACING_REANCHOR_TAG}"
    return base


def sync_optimized_cut_range(
    opt: OptimizedCutRange,
    *,
    orig_start: float,
    orig_end: float,
    final_start: float,
    final_end: float,
    defaults: dict[str, Any],
    pacing_reanchored: bool = False,
) -> OptimizedCutRange:
    """Sync ``opt`` metadata after pacing or edge-gating moves the cut span.

    Recomputes ``start``, ``end``, ``shifted_start_ms``, ``shifted_end_ms``, ``confidence``,
    and ``details["strategy"]`` from the final anchored span while keeping ``mode`` valid.
    """
    if abs(final_start - opt.start) <= 1e-9 and abs(final_end - opt.end) <= 1e-9:
        return opt
    if not is_dataclass(opt):
        return opt
    details = getattr(opt, "details", None)
    details_map = details if isinstance(details, dict) else {}
    inaudible = defaults.get("inaudible_cuts", {}) or {}
    tighten = defaults.get("tighten", {}) or {}
    shifted_start_ms = (final_start - orig_start) * 1000.0
    shifted_end_ms = (final_end - orig_end) * 1000.0
    if pacing_reanchored:
        max_shift_ms = float(details_map.get("max_shift_ms", inaudible.get("max_shift_ms", 80.0)))
        shift_budget = max_shift_ms * 2.0
        if details_map.get("trailing_energy_extended"):
            shift_budget += float(inaudible.get("trailing_energy_extend_ms", 350.0))
        if details_map.get("absorb_trailing_silence"):
            shift_budget += float(inaudible.get("absorb_trailing_silence_max_sec", 2.0)) * 1000.0
        shift_budget += max(
            float(tighten.get("filler_room_tone_max_expand_sec", 2.0)) * 1000.0,
            (abs(final_start - opt.start) + abs(final_end - opt.end)) * 1000.0,
        )
        total_shift = abs(shifted_start_ms) + abs(shifted_end_ms)
        conf = round(max(0.0, 1.0 - total_shift / max(1.0, shift_budget)), 3)
    else:
        conf = opt.confidence
    strategy = str(details_map.get("strategy", opt.mode))
    tag = "+pacing_reanchor" if pacing_reanchored else "+edge_gate"
    if tag not in strategy:
        strategy = f"{strategy}{tag}"
    return replace(
        opt,
        start=final_start,
        end=final_end,
        shifted_start_ms=shifted_start_ms,
        shifted_end_ms=shifted_end_ms,
        confidence=conf,
        details={**details_map, "strategy": strategy},
    )

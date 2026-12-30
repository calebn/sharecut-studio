"""Low-level frame RMS, level-band, run-predicate, and span-selection primitives for breath detection."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

import numpy as np

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.room_model import BREATH_BELOW_SPEECH_DB
from podcast_mcp.edits.sibilant import is_sibilant_audio
from podcast_mcp.util.dsp import bool_runs, db_to_amplitude
from podcast_mcp.util.voicing import DEFAULT_PROBE_SEC, F0_MAX_HZ, F0_MIN_HZ

# A breath is unvoiced noise. Any YIN voicing probe at or above this confidence marks
# a run as speech, never breath. Only frames at or above the band floor are probed.
_CLEAR_PITCH_PEAK = 0.55
_PITCH_FRAME_SEC = DEFAULT_PROBE_SEC
_PITCH_HOP_SEC = 0.01
_PITCH_FMIN_HZ = F0_MIN_HZ
_PITCH_FMAX_HZ = F0_MAX_HZ
# A breath's level is only meaningful against the track's own room tone and speech.
# Both are read from the kept audio flanking a cut, this much on each side
# (``level_profile``). On the lab tape breaths sit 6-39 dB below that speech level
# and 12-45 dB above that floor (#814); a fixed audibility floor put the band at
# -32.4 to -31 dBFS and found 1 of 26.
_LEVEL_CONTEXT_SEC = 5.0
_BREATH_ABOVE_FLOOR_DB = 9.5


@dataclass(frozen=True)
class BreathSpan:
    start: float
    end: float
    side: str


@dataclass(frozen=True)
class LevelBand:
    """Linear RMS interval a 10 ms frame must fall in to be part of a breath run."""

    lo: float
    hi: float


@dataclass(frozen=True)
class BreathSearchBounds:
    """Duration, cut-edge, kept-word, search-span, and crossing constraints for a breath scan."""

    min_duration_sec: float = 0.08
    max_duration_sec: float = 0.45
    cut_edge: str | None = None
    keep_out: Sequence[tuple[float, float]] = ()
    search_sec: tuple[float, float] | None = None
    crossing_sec: float | None = None


DEFAULT_BREATH_BOUNDS = BreathSearchBounds()


def breath_level_floor(noise_floor_rms: float, speech_rms: float) -> float:
    return max(
        noise_floor_rms * db_to_amplitude(_BREATH_ABOVE_FLOOR_DB),
        speech_rms * db_to_amplitude(-BREATH_BELOW_SPEECH_DB[1]),
    )


def breath_level_band(noise_floor_rms: float, speech_rms: float) -> LevelBand | None:
    lo = breath_level_floor(noise_floor_rms, speech_rms)
    hi = speech_rms * db_to_amplitude(-BREATH_BELOW_SPEECH_DB[0])
    if not (0.0 < lo < hi):
        return None
    return LevelBand(lo=lo, hi=hi)


def _breath_cfg(defaults: EffectiveConfig) -> dict[str, Any]:
    cfg = defaults.get("tighten", {}).get("breath_handling", {})
    return {
        "enabled": bool(cfg.get("enabled", True)),
        "search_before_ms": int(cfg.get("search_before_ms", 400)),
        "search_after_ms": int(cfg.get("search_after_ms", 250)),
        "min_duration_ms": int(cfg.get("min_duration_ms", 80)),
        "max_duration_ms": int(cfg.get("max_duration_ms", 450)),
        "attenuate_loud_breaths": bool(cfg.get("attenuate_loud_breaths", False)),
        "attenuate_db": float(cfg.get("attenuate_db", -9.0)),
        # "heuristic" (default, level band between the flanking room tone and speech
        # level) or "silero" (VAD speech-probability dip). Silero is opt-in: it needs
        # real audio to tune the probability band (see docs/audio-engineering.md), so
        # it never changes default behavior.
        "vad_backend": str(cfg.get("vad_backend", "heuristic")),
    }


def _frame_rms(samples: np.ndarray, frame: int, frame_size: int) -> float:
    start = frame * frame_size
    end = min(samples.size, start + frame_size)
    if end <= start:
        return 0.0
    chunk = samples[start:end]
    return float(np.sqrt(np.mean(chunk**2)))


def _frame_levels(samples: np.ndarray, frame_size: int, count: int) -> np.ndarray:
    levels = np.zeros(count, dtype=np.float64)
    whole = min(count, samples.size // frame_size) if frame_size > 0 else 0
    if whole:
        block = samples[: whole * frame_size].reshape(whole, frame_size)
        levels[:whole] = np.sqrt(np.mean(block**2, axis=1))
    for frame in range(whole, count):
        levels[frame] = _frame_rms(samples, frame, frame_size)
    return levels


def _is_sibilant(samples: np.ndarray, sample_rate: int) -> bool:
    return is_sibilant_audio(samples, sample_rate)


def _blocked_frames(
    keep_out: Sequence[tuple[float, float]], window_start: float, frame_duration: float, count: int
) -> np.ndarray:
    """Frame mask of a window: ``True`` where a frame overlaps a ``keep_out`` span."""
    blocked = np.zeros(count, dtype=bool)
    for start, end in keep_out:
        lo = max(0, math.floor((start - window_start) / frame_duration + 1e-9))
        hi = min(count, math.ceil((end - window_start) / frame_duration - 1e-9))
        if hi > lo:
            blocked[lo:hi] = True
    return blocked


def _joined_to_kept_word(
    levels: np.ndarray, blocked: np.ndarray, start: int, end: int, cut_edge: str, floor: float
) -> bool:
    """Whether the run continues a kept word on its far side without a return to the floor.

    Walking away from the cut from the run's far edge, a ``blocked`` frame reached
    before any frame at or below ``floor`` makes the run that word's decay (before
    the cut) or onset (after it), whatever its own shape.
    """
    walk = range(start - 1, -1, -1) if cut_edge == "end" else range(end, levels.size)
    for i in walk:
        if blocked[i]:
            return True
        if levels[i] <= floor:
            return False
    return False


def _breath_run_predicate(
    samples: np.ndarray,
    sample_rate: int,
    frame_size: int,
    cut_edge: str | None,
    *,
    blocked: np.ndarray,
    is_unvoiced: Callable[..., bool],
    levels: np.ndarray | None = None,
    band: LevelBand | None = None,
    cut_sample: int | None = None,
) -> Callable[[int, int], bool]:
    """Predicate over frame runs: the run and the gap to the cut are breath-shaped and unvoiced.

    ``cut_edge`` is the protected side: ``"end"`` for a window before
    the cut, ``"start"`` for one after it, ``None`` when the window is the candidate
    itself. The cut is extended out to the run, so audio between them is removed too:
    nothing in the run or that gap may be a ``blocked`` frame (a kept transcript
    word), the gap is checked for sibilance on its own (a word-final ``s`` next to a
    loud breath would otherwise average out below the split) and for voicing together
    with the run, over probes at or above the band floor. With per-frame ``levels``
    and a ``band``, no gap frame may exceed the band ceiling (vocal fry between a
    breath and the cut scores 0.1-0.4 on the pitch probe but sits at speech level),
    and the run may not continue a kept word without the level first falling to the
    band floor (:func:`_joined_to_kept_word`). ``cut_sample`` locates a cut inside
    the window, where the full crossing run must be separate from kept words on
    both sides.
    """
    floor = band.lo if band is not None else 0.0
    edge = cut_sample if cut_sample is not None else (0 if cut_edge == "start" else samples.size)
    edge_frame = edge // frame_size

    def accept(start: int, end: int) -> bool:
        run_lo, run_hi = start * frame_size, end * frame_size
        if cut_edge == "start":
            gap = samples[edge:run_lo]
        elif cut_edge == "end":
            gap = samples[run_hi:edge]
        else:
            gap = samples[:0]
        lo = min(edge, run_lo) if cut_edge == "start" else run_lo
        hi = max(edge, run_hi) if cut_edge == "end" else run_hi
        first = min(edge_frame, start) if cut_edge == "start" else start
        last = max(edge_frame, end) if cut_edge == "end" else end
        if blocked[first:last].any():
            return False
        if levels is not None and band is not None:
            gap_levels = levels[edge_frame:start] if cut_edge == "start" else levels[end:edge_frame]
            if cut_edge is not None and (
                (gap_levels > band.hi).any()
                or _joined_to_kept_word(levels, blocked, start, end, cut_edge, band.lo)
            ):
                return False
            if cut_sample is not None and any(
                _joined_to_kept_word(levels, blocked, start, end, side, band.lo)
                for side in ("start", "end")
            ):
                return False
        return (
            not _is_sibilant(samples[run_lo:run_hi], sample_rate)
            and not _is_sibilant(gap, sample_rate)
            and is_unvoiced(samples[lo:hi], sample_rate, min_rms=floor)
        )

    return accept


def _search_frames(
    search_sec: tuple[float, float] | None, window_start: float, frame_duration: float, count: int
) -> np.ndarray:
    """Frame mask of the frames lying inside ``search_sec`` (all frames when ``None``)."""
    if search_sec is None:
        return np.ones(count, dtype=bool)
    starts = window_start + np.arange(count) * frame_duration
    return (starts >= search_sec[0] - 1e-6) & (starts + frame_duration <= search_sec[1] + 1e-6)


def _first_breath_span(
    active: np.ndarray,
    window_start: float,
    frame_duration: float,
    bounds: BreathSearchBounds,
    accept: Callable[[int, int], bool],
    *,
    search_frames: np.ndarray,
    crossing_refiner: Callable[[BreathSpan], BreathSpan | None] | None = None,
) -> BreathSpan | None:
    """First accepted run, refined before testing a requested crossing boundary."""
    for start, end in bool_runs(active):
        if not search_frames[start:end].any():
            continue
        start_sec = window_start + start * frame_duration
        end_sec = window_start + end * frame_duration
        duration = (end - start) * frame_duration
        if bounds.min_duration_sec <= duration <= bounds.max_duration_sec and accept(start, end):
            hit = BreathSpan(
                start=start_sec,
                end=end_sec,
                side="detected",
            )
            if bounds.crossing_sec is None:
                return hit
            if crossing_refiner is None:
                if start_sec < bounds.crossing_sec < end_sec:
                    return hit
                continue
            refined = crossing_refiner(hit)
            if refined is not None and refined.start < bounds.crossing_sec < refined.end:
                return refined
    return None


def _connected_activity(levels: np.ndarray, floor: float) -> list[tuple[int, int]]:
    return list(bool_runs(levels > floor))

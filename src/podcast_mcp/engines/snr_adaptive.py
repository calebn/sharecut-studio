"""SNR-adaptive pure-DSP helpers shared by gate fill, room tone, and level profiling (#5587).

Every threshold here is a positive relative dB offset, ratio, fraction, frequency, or duration;
no absolute dBFS or linear amplitude thresholds are used, so all decisions are invariant to
recording gain. This module is stateless (no process caches).
"""

from __future__ import annotations

from collections.abc import Sequence

import numpy as np

from podcast_mcp.util.dsp import (
    DIGITAL_SILENCE_DB,
    DIGITAL_SILENCE_RMS,
    bool_runs,
    clamp,
    next_fast_len,
    voicing_pitch_probes,
)

# Credibility floor for steady uncontaminated room tone / comfort noise (dB below speech).
# Foreign bleed and voice are rejected separately by peer-envelope correlation and speech-band
# periodicity rather than a 30 dB SNR cliff.
MIN_SNR_BELOW_SPEECH_DB = 15.0
PERIODICITY_BELOW_SPEECH_DB = 30.0

# Lossy / dithered gate-hole plateau detection on 10 ms frame RMS levels.
GATE_FRAME_SEC = 0.01
GATE_MIN_PLATEAU_SEC = 0.04
GATE_DROP_BELOW_ROOM_DB = 15.0
GATE_DROP_BELOW_SPEECH_DB = 45.0
GATE_DEEP_CODEC_DROP_DB = 65.0
GATE_DEEP_CODEC_MIN_PLATEAU_SEC = 0.10
GATE_DEEP_CODEC_MAX_IQR_DB = 0.20
GATE_DEEP_CODEC_MAX_SPREAD_DB = 0.5
GATE_DEEP_CODEC_EDGE_STEP_DB = 6.0
GATE_SPEECH_MARGIN_DB = 15.0
GATE_PLATEAU_CLUSTER_SPREAD_DB = 6.0
GATE_PLATEAU_MAX_SPREAD_DB = 4.0
GATE_PLATEAU_MAX_DRIFT_DB = 5.5
GATE_EDGE_STEP_DROP_DB = 10.0
GATE_EDGE_LOOK_FRAMES = 3
GATE_STEADY_RUN_FRAMES = 10
GATE_STEADY_MAX_SPREAD_DB = 3.0
GATE_MIN_OPEN_ROOM_FRAMES = 10
GATE_MIN_OPEN_ROOM_RUNS = 2
GATE_MAX_SPEECH_FREE_STEADY_FRAC = 0.15
GATE_LOUD_OVER_SPEECH_DB = 6.0

# Speech-band (100-4000 Hz) voiced periodicity / harmonic check for room-tone candidates.
SPEECH_BAND_LOW_HZ = 100.0
SPEECH_BAND_HIGH_HZ = 4000.0
VOICED_PITCH_MIN_HZ = 80.0
VOICED_PITCH_MAX_HZ = 400.0
VOICED_PROBE_SEC = 0.04
VOICED_HOP_SEC = 0.02
VOICED_AUTOCORR_MIN_RATIO = 0.45
VOICED_FRAME_MIN_FRAC = 0.25
VOICED_HARMONIC_MIN_FRAC = 0.10
VOICED_HARMONIC_MULT = 1.5

# Otsu 2-mode speech/room split and speaker-LRA dynamic-range scaling for LevelProfile.
OTSU_BINS = 64
OTSU_MIN_SEPARATION_DB = 12.0
ROOM_GATED_OTSU_MIN_SEPARATION_DB = 15.0
ROOM_MIN_LIVE_FRAMES = 10
ROOM_DOMINANT_SPEECH_MIN_QUIET_FRAMES = 50
ROOM_GATED_MIN_CLOSED_FRAC = 0.10
ROOM_GATED_MIN_SINGLE_FRAMES = 100
ROOM_GATED_MIN_MULTI_FRAMES = 40
ROOM_GATED_MIN_MULTI_RUNS = 2
ROOM_GATED_MIN_TRACK_FRAC = 0.05
ROOM_GATED_FLOOR_BAND_DB = 6.0
ROOM_STEADY_RUN_FRAMES = 10
ROOM_STEADY_MAX_SPREAD_DB = 4.0
ROOM_BIMODAL_PERCENTILE = 25.0
ROOM_UNIMODAL_PERCENTILE = 10.0
ROOM_DOMINANT_SPEECH_MAX_QUIET_FRAC = 0.15

LRA_BLOCK_SEC = 0.4
LRA_HOP_SEC = 0.1
LRA_MIN_SPEECH_FRAC = 1.0
LRA_MIN_BLOCKS = 20
LRA_MIN_LIVE_FRAMES = 200
LRA_MIN_DYNAMIC_SPREAD_DB = 2.0
LRA_NOMINAL_DB = 11.5
VOICE_FLOOR_DEPTH_BASE_DB = 27.0
VOICE_FLOOR_DEPTH_MIN_DB = 18.0
VOICE_FLOOR_DEPTH_MAX_DB = 36.0


def otsu_threshold_db(values: np.ndarray, *, bins: int = OTSU_BINS) -> tuple[float, float] | None:
    """Two-mode 1D Otsu split on finite dB values.

    Returns ``(threshold_db, mean_separation_db)`` or ``None`` when ``values`` are constant
    or too sparse to split into two populated modes.
    """
    if values.size < 4:
        return None
    lo, hi = float(np.min(values)), float(np.max(values))
    if not (np.isfinite(lo) and np.isfinite(hi)) or hi - lo <= 1e-6:
        return None
    hist, edges = np.histogram(values, bins=bins, range=(lo, hi))
    weights = hist.astype(np.float64)
    total = float(weights.sum())
    if total <= 0.0:
        return None
    centers = 0.5 * (edges[:-1] + edges[1:])
    w1 = np.cumsum(weights)[:-1]
    w2 = total - w1
    valid = (w1 > 0.0) & (w2 > 0.0)
    if not valid.any():
        return None
    c_sum = np.cumsum(weights * centers)
    total_sum = float(c_sum[-1])
    m1 = np.divide(c_sum[:-1], w1, out=np.zeros_like(w1), where=valid)
    m2 = np.divide(total_sum - c_sum[:-1], w2, out=np.zeros_like(w2), where=valid)
    between = np.where(valid, w1 * w2 * (m1 - m2) ** 2, -1.0)
    idx = int(np.argmax(between))
    if between[idx] <= 0.0:
        return None
    return float(edges[idx + 1]), float(m2[idx] - m1[idx])


def _steady_frame_mask(
    levels_db: np.ndarray,
    eligible: np.ndarray,
    *,
    min_run: int,
    max_spread_db: float,
) -> np.ndarray:
    """Mark frames inside eligible runs that hold a steady local level."""
    out = np.zeros(levels_db.size, dtype=bool)
    if min_run <= 1 or levels_db.size < min_run:
        return out
    for start, end in bool_runs(eligible):
        if end - start < min_run:
            continue
        seg = levels_db[start:end]
        windows = np.lib.stride_tricks.sliding_window_view(seg, min_run)
        flat = np.ptp(windows, axis=1) <= max_spread_db
        for idx in np.flatnonzero(flat).tolist():
            out[start + idx : start + idx + min_run] = True
    return out


def _two_floor_ceiling_db(
    levels_db: np.ndarray,
    finite_mask: np.ndarray,
    voice_ref_db: float,
    floor_p05: float,
) -> float | None:
    """Return the closed-gate ceiling dB when speech-bearing open-gate room air exists.

    A noise gate opens around speech and holds briefly; isolated speech-free mid-level
    islands (such as peer bleed on an ungated room mic) must not spoof open-gate air.
    """
    speech_mask = finite_mask & (levels_db > voice_ref_db - GATE_SPEECH_MARGIN_DB)
    non_speech = finite_mask & ~speech_mask
    above_cluster = non_speech & (levels_db > floor_p05 + GATE_PLATEAU_CLUSTER_SPREAD_DB)
    steady_open = _steady_frame_mask(
        levels_db,
        above_cluster,
        min_run=GATE_STEADY_RUN_FRAMES,
        max_spread_db=GATE_STEADY_MAX_SPREAD_DB,
    )
    if int(np.count_nonzero(steady_open)) < GATE_MIN_OPEN_ROOM_FRAMES:
        return None
    live_room_db = float(np.percentile(levels_db[steady_open], ROOM_BIMODAL_PERCENTILE))
    if live_room_db - floor_p05 < GATE_DROP_BELOW_ROOM_DB:
        return None
    ceiling_db = min(
        live_room_db - GATE_DROP_BELOW_ROOM_DB,
        voice_ref_db - GATE_DROP_BELOW_SPEECH_DB,
    )
    open_mask = finite_mask & (levels_db > ceiling_db)
    speech_open_frames = 0
    speech_open_runs = 0
    speech_free_frames = 0
    for start, end in bool_runs(open_mask):
        n_steady = int(np.count_nonzero(steady_open[start:end]))
        if n_steady == 0:
            continue
        if speech_mask[start:end].any():
            speech_open_frames += n_steady
            speech_open_runs += 1
        else:
            speech_free_frames += n_steady
    if (
        speech_open_frames < GATE_MIN_OPEN_ROOM_FRAMES
        or speech_open_runs < GATE_MIN_OPEN_ROOM_RUNS
        or speech_free_frames > GATE_MAX_SPEECH_FREE_STEADY_FRAC * speech_open_frames
    ):
        return None
    return ceiling_db


def gate_plateau_mask(
    levels_db: np.ndarray,
    *,
    frame_sec: float = GATE_FRAME_SEC,
    include_edges: bool = False,
) -> np.ndarray:
    """Boolean mask of non-zero lossy/dithered source-gate hole plateaus.

    Detects contiguous flat runs sitting well below both live open-gate room air
    (``GATE_DROP_BELOW_ROOM_DB``) and speech (``GATE_DROP_BELOW_SPEECH_DB``), bounded by
    abrupt step drops. Ungated tracks with a single continuous room floor return all False.
    """
    n = levels_db.size
    mask = np.zeros(n, dtype=bool)
    finite_mask = levels_db > DIGITAL_SILENCE_DB
    finite = levels_db[finite_mask]
    if finite.size < GATE_MIN_OPEN_ROOM_FRAMES:
        return mask
    p90, p99, floor_p05 = (float(v) for v in np.percentile(finite, (90.0, 99.0, 5.0)))
    voice_ref_db = max(p90, p99 - GATE_LOUD_OVER_SPEECH_DB)
    if voice_ref_db - floor_p05 < GATE_DROP_BELOW_SPEECH_DB:
        return mask
    two_floor_ceiling = _two_floor_ceiling_db(levels_db, finite_mask, voice_ref_db, floor_p05)
    two_floor = two_floor_ceiling is not None
    if two_floor_ceiling is not None:
        ceiling_db = two_floor_ceiling
        edge_step_db = GATE_EDGE_STEP_DROP_DB
        min_run = max(1, round(GATE_MIN_PLATEAU_SEC / frame_sec))
    elif voice_ref_db - floor_p05 >= GATE_DEEP_CODEC_DROP_DB:
        ceiling_db = voice_ref_db - GATE_DEEP_CODEC_DROP_DB
        edge_step_db = GATE_DEEP_CODEC_EDGE_STEP_DB
        min_run = max(1, round(GATE_DEEP_CODEC_MIN_PLATEAU_SEC / frame_sec))
    else:
        return mask
    cand = finite_mask & (levels_db <= ceiling_db)
    look = GATE_EDGE_LOOK_FRAMES
    interior_runs: list[tuple[int, int]] = []
    edge_runs: list[tuple[int, int]] = []
    for start, end in bool_runs(cand):
        if end - start < min_run or (start == 0 and end == n):
            continue
        is_edge = start == 0 or end == n
        if is_edge and not include_edges:
            continue
        seg = levels_db[start:end]
        p10, p25, p75, p90 = (float(v) for v in np.percentile(seg, (10.0, 25.0, 75.0, 90.0)))
        half = seg.size // 2
        drift = abs(float(np.median(seg[:half])) - float(np.median(seg[half:])))
        if two_floor:
            if (
                float(np.std(seg)) > GATE_PLATEAU_MAX_SPREAD_DB
                or (p90 - p10) > GATE_PLATEAU_MAX_DRIFT_DB
                or drift > GATE_PLATEAU_MAX_DRIFT_DB
            ):
                continue
        elif (
            (p75 - p25) > GATE_DEEP_CODEC_MAX_IQR_DB
            or (p90 - p10) > GATE_DEEP_CODEC_MAX_SPREAD_DB
            or drift > GATE_DEEP_CODEC_MAX_SPREAD_DB
        ):
            continue
        med = float(np.median(seg))
        left_slice = levels_db[max(0, start - look) : start]
        right_slice = levels_db[end : min(n, end + look)]
        if not two_floor and (
            (start > 0 and levels_db[start - 1] <= DIGITAL_SILENCE_DB)
            or (end < n and levels_db[end] <= DIGITAL_SILENCE_DB)
        ):
            continue
        left_ok = start == 0 or float(np.max(left_slice)) - med >= edge_step_db
        right_ok = end == n or float(np.max(right_slice)) - med >= edge_step_db
        if left_ok and right_ok:
            (edge_runs if is_edge else interior_runs).append((start, end))
    if not interior_runs:
        return mask
    for start, end in interior_runs:
        mask[start:end] = True
    if include_edges:
        for start, end in edge_runs:
            mask[start:end] = True
    return mask


def gate_closed_mask(levels_db: np.ndarray, *, frame_sec: float = GATE_FRAME_SEC) -> np.ndarray:
    """Boolean mask of all closed-gate frames: exact digital silence OR lossy/dithered plateaus."""
    return (levels_db <= DIGITAL_SILENCE_DB) | gate_plateau_mask(
        levels_db, frame_sec=frame_sec, include_edges=True
    )


def detect_plateau_hole_bounds(
    levels_db: np.ndarray,
    *,
    sample_rate: int,
    total_frames: int,
    live_bounds: tuple[int, int],
    existing_bounds: Sequence[tuple[int, int]] = (),
    frame_sec: float = GATE_FRAME_SEC,
) -> tuple[tuple[int, int], tuple[tuple[int, int], ...]]:
    """Merge non-zero lossy/dithered gate-hole plateaus with exact-zero ``existing_bounds``.

    Returns ``(updated_live_bounds, merged_bounds)``. Existing exact-zero bounds are kept
    unchanged; newly detected plateau holes that do not overlap any existing bound are added.
    """
    if levels_db.size == 0 or total_frames <= 0 or sample_rate <= 0:
        return live_bounds, tuple(existing_bounds)
    frame_len = max(1, round(sample_rate * frame_sec))
    interior_mask = gate_plateau_mask(levels_db, frame_sec=frame_sec, include_edges=False)
    if not interior_mask.any():
        return live_bounds, tuple(existing_bounds)
    all_closed = gate_closed_mask(levels_db, frame_sec=frame_sec)
    live_idx = np.flatnonzero(~all_closed)
    if live_idx.size == 0:
        return live_bounds, tuple(existing_bounds)
    first_live = max(live_bounds[0], int(live_idx[0]) * frame_len)
    last_live = min(live_bounds[1], min(total_frames, (int(live_idx[-1]) + 1) * frame_len))
    if last_live <= first_live:
        return live_bounds, tuple(existing_bounds)
    merged = list(existing_bounds)
    for f0, f1 in bool_runs(interior_mask):
        a = f0 * frame_len
        b = min(total_frames, f1 * frame_len)
        if a <= first_live or b > last_live or b <= a:
            continue
        if any(a < eb and ea < b for ea, eb in existing_bounds):
            continue
        merged.append((a, b))
    merged.sort()
    return (first_live, last_live), tuple(merged)


def has_voiced_speech_periodicity(audio: np.ndarray, sample_rate: int) -> bool:
    """True when ``audio`` carries multi-harmonic voiced speech periodicity in 100-4000 Hz.

    Steady broadband/pink room noise and 50/60 Hz hum stay below the pitch autocorrelation
    threshold; pure single-frequency test tones lack upper-harmonic structure and pass.
    """
    min_samples = max(64, round(VOICED_PROBE_SEC * sample_rate))
    if audio.size < min_samples or sample_rate <= 0:
        return False
    x = audio.astype(np.float64, copy=False)
    x = x - float(np.mean(x))
    size = next_fast_len(x.size)
    spec = np.fft.rfft(x, n=size)
    freqs = np.fft.rfftfreq(size, d=1.0 / sample_rate)
    band_gain = ((freqs >= SPEECH_BAND_LOW_HZ) & (freqs <= SPEECH_BAND_HIGH_HZ)).astype(np.float64)
    bp = np.fft.irfft(spec * band_gain, n=size)[: x.size]
    f0, peaks = voicing_pitch_probes(
        bp,
        sample_rate,
        probe_sec=VOICED_PROBE_SEC,
        hop_sec=VOICED_HOP_SEC,
        fmin=VOICED_PITCH_MIN_HZ,
        fmax=VOICED_PITCH_MAX_HZ,
        interior=True,
    )
    if peaks.size == 0:
        return False
    voiced = peaks >= VOICED_AUTOCORR_MIN_RATIO
    if float(np.mean(voiced)) < VOICED_FRAME_MIN_FRAC:
        return False
    med_f0 = float(np.median(f0[voiced]))
    if med_f0 <= 0.0:
        return False
    win_spec = np.abs(np.fft.rfft(bp * np.hanning(bp.size))) ** 2
    win_freqs = np.fft.rfftfreq(bp.size, d=1.0 / sample_rate)
    in_band = (win_freqs >= SPEECH_BAND_LOW_HZ) & (win_freqs <= SPEECH_BAND_HIGH_HZ)
    total_power = float(np.sum(win_spec[in_band]))
    if total_power <= 1e-30:
        return False
    upper_power = float(np.sum(win_spec[in_band & (win_freqs >= VOICED_HARMONIC_MULT * med_f0)]))
    return (upper_power / total_power) >= VOICED_HARMONIC_MIN_FRAC


def _measure_speech_dynamic_range_db(
    levels_db: np.ndarray,
    speech_mask: np.ndarray,
    *,
    frame_sec: float = GATE_FRAME_SEC,
) -> float | None:
    """Speaker LRA estimate (p95 - p10) over interior 400 ms active-speech energy blocks."""
    win = max(1, round(LRA_BLOCK_SEC / frame_sec))
    hop = max(1, round(LRA_HOP_SEC / frame_sec))
    if levels_db.size < win:
        return None
    lin = np.where(levels_db > DIGITAL_SILENCE_DB, np.power(10.0, levels_db / 10.0), 0.0)
    cs_lin = np.concatenate(([0.0], np.cumsum(lin)))
    cs_sp = np.concatenate(([0], np.cumsum(speech_mask.astype(np.int64))))
    starts = np.arange(0, levels_db.size - win + 1, hop)
    sp_frac = (cs_sp[starts + win] - cs_sp[starts]) / win
    keep = sp_frac >= LRA_MIN_SPEECH_FRAC
    if int(np.count_nonzero(keep)) < LRA_MIN_BLOCKS:
        return None
    kept_starts = starts[keep]
    power = (cs_lin[kept_starts + win] - cs_lin[kept_starts]) / win
    floor_power = 10.0 ** (DIGITAL_SILENCE_DB / 10.0)
    block_db = 10.0 * np.log10(np.maximum(power, floor_power))
    p95, p10 = (float(v) for v in np.percentile(block_db, (95.0, 10.0)))
    spread = p95 - p10
    return spread if spread >= LRA_MIN_DYNAMIC_SPREAD_DB else None


def _gated_live_room_db(levels_db: np.ndarray, non_speech_mask: np.ndarray) -> float:
    """Estimate live open-gate room air on a gated track, or ``DIGITAL_SILENCE_DB`` if absent."""
    steady_air = _steady_frame_mask(
        levels_db,
        non_speech_mask,
        min_run=ROOM_STEADY_RUN_FRAMES,
        max_spread_db=ROOM_STEADY_MAX_SPREAD_DB,
    )
    steady_vals = levels_db[steady_air]
    if steady_vals.size < ROOM_GATED_MIN_MULTI_FRAMES:
        return DIGITAL_SILENCE_DB
    floor_p10 = float(np.percentile(steady_vals, ROOM_UNIMODAL_PERCENTILE))
    at_floor = steady_air & (levels_db <= floor_p10 + ROOM_GATED_FLOOR_BAND_DB)
    floor_count = int(np.count_nonzero(at_floor))
    if floor_count < ROOM_GATED_MIN_TRACK_FRAC * levels_db.size:
        return DIGITAL_SILENCE_DB
    floor_runs = len(bool_runs(at_floor))
    has_room_air = floor_count >= ROOM_GATED_MIN_SINGLE_FRAMES or (
        floor_count >= ROOM_GATED_MIN_MULTI_FRAMES and floor_runs >= ROOM_GATED_MIN_MULTI_RUNS
    )
    return float(np.median(levels_db[at_floor])) if has_room_air else DIGITAL_SILENCE_DB


def estimate_room_and_dynamic_range(
    levels_db: np.ndarray,
    *,
    whole_track: bool,
    frame_sec: float = GATE_FRAME_SEC,
) -> tuple[float, float | None]:
    """Estimate ``(room_db, dynamic_range_db)`` from 10 ms frame levels.

    On ``whole_track=True``, excludes digital silence and detected lossy/dithered gate
    plateaus from ``room_db`` when genuine steady live non-speech air exists, uses a 2-mode
    Otsu split so >90%-speech tracks do not pull ``room_db`` into speech, and measures
    speaker dynamic range (LRA) over interior active-speech blocks.
    """
    finite_mask = np.isfinite(levels_db)
    if not whole_track:
        live = levels_db[finite_mask & (levels_db > DIGITAL_SILENCE_DB)]
        if live.size == 0:
            return DIGITAL_SILENCE_DB, None
        return float(np.percentile(live, ROOM_UNIMODAL_PERCENTILE)), None

    closed = gate_closed_mask(levels_db, frame_sec=frame_sec) | ~finite_mask
    live_mask = ~closed
    live = levels_db[live_mask]
    if live.size == 0:
        return DIGITAL_SILENCE_DB, None

    split = otsu_threshold_db(live)
    bimodal = split is not None and split[1] >= OTSU_MIN_SEPARATION_DB
    has_closed = int(np.count_nonzero(closed)) >= ROOM_GATED_MIN_CLOSED_FRAC * levels_db.size

    if bimodal:
        assert split is not None
        thresh, sep_db = split
        non_speech_mask = live_mask & (levels_db < thresh)
        speech_mask = live_mask & (levels_db >= thresh)
        if has_closed:
            room_db = (
                _gated_live_room_db(levels_db, non_speech_mask)
                if sep_db >= ROOM_GATED_OTSU_MIN_SEPARATION_DB
                else DIGITAL_SILENCE_DB
            )
        else:
            ns_count = int(np.count_nonzero(non_speech_mask))
            if (
                ns_count >= ROOM_DOMINANT_SPEECH_MIN_QUIET_FRAMES
                and ns_count < ROOM_DOMINANT_SPEECH_MAX_QUIET_FRAC * live.size
            ):
                room_db = float(np.percentile(levels_db[non_speech_mask], ROOM_BIMODAL_PERCENTILE))
            else:
                room_db = float(np.percentile(levels_db[finite_mask], ROOM_UNIMODAL_PERCENTILE))
    else:
        speech_mask = live_mask
        room_db = (
            DIGITAL_SILENCE_DB
            if has_closed
            else float(np.percentile(levels_db[finite_mask], ROOM_UNIMODAL_PERCENTILE))
        )

    dynamic_range_db: float | None = None
    if live.size >= LRA_MIN_LIVE_FRAMES:
        dynamic_range_db = _measure_speech_dynamic_range_db(
            levels_db, speech_mask, frame_sec=frame_sec
        )
    return room_db, dynamic_range_db


def voice_floor_depth_db(dynamic_range_db: float | None) -> float:
    """How far below ``speech_db`` the voice/audibility floor sits for a track's dynamic range."""
    if dynamic_range_db is None or not np.isfinite(dynamic_range_db):
        return VOICE_FLOOR_DEPTH_BASE_DB
    depth = VOICE_FLOOR_DEPTH_BASE_DB + (dynamic_range_db - LRA_NOMINAL_DB)
    return clamp(depth, VOICE_FLOOR_DEPTH_MIN_DB, VOICE_FLOOR_DEPTH_MAX_DB)


class FrameLevelAccumulator:
    """One-pass 10 ms per-frame RMS dB accumulator over streamed ``(n, ch)`` float blocks."""

    def __init__(self, sample_rate: int, *, frame_sec: float = GATE_FRAME_SEC) -> None:
        self._frame = max(1, round(sample_rate * frame_sec))
        self._carry = np.empty(0, dtype=np.float64)
        self._parts: list[np.ndarray] = []

    def push(self, block: np.ndarray) -> None:
        if block.size == 0:
            return
        sq = np.mean(np.square(block, dtype=np.float64), axis=1)
        buf = np.concatenate((self._carry, sq)) if self._carry.size else sq
        count = buf.size // self._frame
        if count:
            pwr = buf[: count * self._frame].reshape(count, self._frame).mean(axis=1)
            out = np.full(count, DIGITAL_SILENCE_DB, dtype=np.float64)
            loud = pwr >= DIGITAL_SILENCE_RMS**2
            out[loud] = 10.0 * np.log10(pwr[loud])
            self._parts.append(out)
        self._carry = buf[count * self._frame :]

    def finish(self) -> np.ndarray:
        if not self._parts:
            return np.empty(0, dtype=np.float64)
        return self._parts[0] if len(self._parts) == 1 else np.concatenate(self._parts)


def classify_track_floor(
    frames: np.ndarray,
    *,
    frame_sec: float,
    floor_percentile: float,
    floor_band_db: float,
    speech_percentile: float,
    speech_guard_sec: float,
) -> tuple[float, float | None, tuple[tuple[float, float], ...], bool] | None:
    """Classify 10 ms frame levels into ``(floor_db, speech_db, quiet_runs, gated)``.

    Excludes both digital silence and detected lossy/dithered gate-hole plateaus from live
    frames so localized gate holes do not corrupt the room floor or quiet runs. Returns
    ``None`` when no live frames exist.
    """
    live = ~gate_closed_mask(frames, frame_sec=frame_sec)
    if not live.any():
        return None
    floor_db = float(np.percentile(frames[live], floor_percentile))
    quiet = live & (frames <= floor_db + floor_band_db)
    gated = int(np.count_nonzero(~live)) > int(np.count_nonzero(quiet))
    guard = round(speech_guard_sec / frame_sec)
    raw_runs = [] if gated else bool_runs(quiet)
    trimmed = [
        (i + guard if i > 0 else i, j - guard if j < frames.size else j) for i, j in raw_runs
    ]
    loud = frames[live & (frames > floor_db + floor_band_db)]
    speech_db = float(np.percentile(loud, speech_percentile)) if loud.size else None
    runs = tuple((i * frame_sec, j * frame_sec) for i, j in trimmed if j > i)
    return floor_db, speech_db, runs, gated

"""Pure multi-method camera sync and ``unsynced`` confidence gate engine (VID-06).

Sign convention (consistent across all five sync methods):
    lead_sec = media_pts_sec + offset_sec + (drift_ppm * 1e-6) * media_pts_sec
               + sum(step.delta_sec for step in steps if media_pts_sec >= step.at_sec)

Positive ``offset_sec``: camera started after lead; negative: before lead. Use :func:`map_media_to_lead_sec`.
"""

from __future__ import annotations

import itertools
import math
import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from typing import Any, Literal

import numpy as np
from numpy.typing import NDArray
from typing_extensions import TypedDict

from podcast_mcp.util.coded_error import CodedValueError

SYNC_CONFIDENCE_GATE: float = 3.0
DEFAULT_MAX_OFFSET_SEC: float = 30.0
DEFAULT_STEP_THRESHOLD_SEC: float = 0.020
MAX_LINEAR_DRIFT_PPM: float = 1000.0
_EPS: float = 1e-12
_PHAT_REG_RATIO: float = 1e-4
_CLAP_MATCH_TOL_SEC: float = 0.025
_LEDGER_TIGHT_SPREAD_SEC: float = 0.002
_LEDGER_BASE_CONFIDENCE: float = 10.0
_SMPTE_RE = re.compile(r"^(\d{2}):(\d{2}):(\d{2})([:;])(\d{2})\Z")

SyncMethod = Literal["ledger", "audio", "clap", "timecode", "manual"]
SyncStatus = Literal["synced", "unsynced"]
FloatArray = NDArray[np.float64]
_Target = tuple[str, str, float, float]


class _CommonKw(TypedDict):
    media_id: str
    lead_source_id: str
    lip_offset_ms: float
    confidence_gate: float


@dataclass(frozen=True)
class SyncStep:
    at_sec: float
    delta_sec: float


@dataclass(frozen=True)
class LedgerAnchor:
    media_pts_sec: float
    lead_sec: float


@dataclass(frozen=True)
class ClapFlashEvidence:
    lead_audio_peaks_sec: tuple[float, ...] = ()
    cam_audio_peaks_sec: tuple[float, ...] = ()
    cam_flash_peaks_sec: tuple[float, ...] = ()


@dataclass(frozen=True)
class TimecodeInfo:
    lead_tc: str
    cam_tc: str
    fps: float
    drop_frame: bool | None = None


@dataclass(frozen=True)
class CameraSyncMeasurement:
    """Measured camera-to-lead sync relationship and confidence-gate eligibility."""

    media_id: str
    lead_source_id: str
    offset_sec: float
    drift_ppm: float = 0.0
    steps: tuple[SyncStep, ...] = ()
    lip_offset_ms: float = 0.0
    method: SyncMethod = "audio"
    confidence: float = 0.0
    confirmed: bool = False
    status: SyncStatus = "unsynced"
    detail: str = ""

    @property
    def director_eligible(self) -> bool:
        return self.status == "synced"

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        return {**d, "steps": list(d["steps"]), "director_eligible": self.director_eligible}


def _bad(msg: str) -> CodedValueError:
    return CodedValueError(msg, code="invalid_arguments")


def _finite(v: float, name: str) -> float:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
        raise _bad(f"{name} must be a finite number.")
    return float(v)


def _positive(v: float, name: str) -> float:
    if (val := _finite(v, name)) <= 0.0:
        raise _bad(f"{name} must be greater than zero.")
    return val


def _pos_int(v: int, name: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or v < 1:
        raise _bad(f"{name} must be a positive integer.")
    return v


def _target(mid: str, lid: str, lip_ms: float, gate: float) -> _Target:
    if not isinstance(mid, str) or not mid.strip() or not isinstance(lid, str) or not lid.strip():
        raise _bad("media_id and lead_source_id must be non-empty strings.")
    return (mid, lid, _finite(lip_ms, "lip_offset_ms"), _positive(gate, "confidence_gate"))


def _mono_f64(pcm: NDArray[Any] | Sequence[float], name: str) -> FloatArray:
    arr = np.asarray(pcm, dtype=np.float64)
    if arr.ndim != 1 or (arr.size > 0 and not bool(np.all(np.isfinite(arr)))):
        raise _bad(f"{name} must be a finite 1-D mono array.")
    return arr


def _make(
    tgt: _Target,
    off: float,
    method: SyncMethod,
    conf: float,
    detail: str,
    *,
    drift: float = 0.0,
    steps: tuple[SyncStep, ...] = (),
    confirmed: bool = False,
) -> CameraSyncMeasurement:
    mid, lid, lip, gate = tgt
    st: SyncStatus = "synced" if (confirmed or conf >= gate) else "unsynced"
    return CameraSyncMeasurement(
        mid, lid, off, drift, steps, lip, method, conf, confirmed, st, detail
    )


def map_media_to_lead_sec(media_pts_sec: float, measurement: CameraSyncMeasurement) -> float:
    """Map a camera presentation timestamp to the lead audio timeline in seconds."""
    pts = _finite(media_pts_sec, "media_pts_sec")
    step_delta = sum(step.delta_sec for step in measurement.steps if pts >= step.at_sec)
    return pts + measurement.offset_sec + (measurement.drift_ppm * 1e-6) * pts + step_delta


def _fit_segmented_model(
    ts: list[float], ds: list[float], step_thresh: float
) -> tuple[float, float, tuple[SyncStep, ...], list[float]]:
    n, max_slope, half = len(ts), MAX_LINEAR_DRIFT_PPM * 1e-6, 0.5 * step_thresh
    step_idx: list[int] = []
    if n >= 4:
        for i in range(2, n - 1):
            if ts[i] - ts[i - 1] <= _EPS or abs(ds[i] - ds[i - 1]) < step_thresh:
                continue
            pre = abs(ds[i - 1] - ds[i - 2]) < half + max_slope * max(0.0, ts[i - 1] - ts[i - 2])
            post = abs(ds[i + 1] - ds[i]) < half + max_slope * max(0.0, ts[i + 1] - ts[i])
            if pre and post:
                step_idx.append(i)

    bounds = [0, *step_idx, n]
    slopes = [
        (ds[j] - ds[i]) / (ts[j] - ts[i])
        for s0, s1 in itertools.pairwise(bounds)
        for i in range(s0, s1)
        for j in range(i + 1, s1)
        if ts[j] - ts[i] > _EPS
    ]
    slope = float(np.clip(float(np.median(slopes)), -max_slope, max_slope)) if slopes else 0.0
    steps = tuple(
        SyncStep(
            ts[k],
            (ds[k] - slope * ts[k]) - (ds[k - 1] - slope * ts[k - 1]),
        )
        for k in step_idx
    )
    step_map = dict(zip(step_idx, (s.delta_sec for s in steps), strict=True))
    cum, cum_steps, intercepts = 0.0, [], []
    for i, (t_sec, d_sec) in enumerate(zip(ts, ds, strict=True)):
        cum += step_map.get(i, 0.0)
        cum_steps.append(cum)
        intercepts.append(d_sec - slope * t_sec - cum)
    off = float(np.median(intercepts))
    res = [abs((off + slope * t + c) - d) for t, d, c in zip(ts, ds, cum_steps, strict=True)]
    if not step_idx and slope != 0.0:
        off0 = float(np.median(ds))
        res0 = [abs(off0 - d) for d in ds]
        if float(np.median(res0)) < float(np.median(res)) - _EPS:
            return off0, 0.0, (), res0
    return off, slope * 1e6, steps, res


def sound_measurement(
    media_id: str,
    lead_source_id: str,
    lip_offset_ms: float,
    offset_sec: float,
    confidence: float,
    detail: str,
    drift_ppm: float,
    steps: tuple[SyncStep, ...],
) -> CameraSyncMeasurement:
    """An ``audio`` measurement, synced when *confidence* clears the gate."""
    tgt = _target(media_id, lead_source_id, lip_offset_ms, SYNC_CONFIDENCE_GATE)
    return _make(tgt, offset_sec, "audio", confidence, detail, drift=drift_ppm, steps=steps)


def sync_from_ledger(
    anchors: Sequence[LedgerAnchor],
    *,
    media_id: str,
    lead_source_id: str,
    lip_offset_ms: float = 0.0,
    step_threshold_sec: float = DEFAULT_STEP_THRESHOLD_SEC,
    confidence_gate: float = SYNC_CONFIDENCE_GATE,
) -> CameraSyncMeasurement | None:
    """Fit camera sync offset, linear drift, and step jumps from ledger anchors."""
    tgt = _target(media_id, lead_source_id, lip_offset_ms, confidence_gate)
    step_thresh = _positive(step_threshold_sec, "step_threshold_sec")
    if not anchors:
        return None
    pairs = sorted(
        (_finite(a.media_pts_sec, "media_pts_sec"), _finite(a.lead_sec, "lead_sec"))
        for a in anchors
    )
    ts, ds = [p[0] for p in pairs], [p[1] - p[0] for p in pairs]
    if len(pairs) == 1:
        return _make(tgt, ds[0], "ledger", _LEDGER_BASE_CONFIDENCE, "Single ledger anchor.")
    off, ppm, steps, res = _fit_segmented_model(ts, ds, step_thresh)
    spread = max(float(np.median(res)), 0.5 * max(res))
    conf = _LEDGER_BASE_CONFIDENCE * min(1.0, _LEDGER_TIGHT_SPREAD_SEC / max(spread, _EPS))
    msg = f"Ledger fit ({len(pairs)} anchors, spread={spread * 1000.0:.2f} ms)."
    return _make(tgt, off, "ledger", conf, msg, drift=ppm, steps=steps)


def _select_top_peaks(
    ratios: FloatArray, ts: FloatArray, min_ratio: float, min_sep: int, max_peaks: int
) -> tuple[float, ...]:
    cands = sorted(
        (int(i) for i in np.flatnonzero(ratios >= min_ratio) if np.isfinite(ratios[i])),
        key=lambda i: float(ratios[i]),
        reverse=True,
    )
    picked: list[int] = []
    for idx in cands:
        if all(abs(idx - k) >= min_sep for k in picked):
            picked.append(idx)
            if len(picked) >= max_peaks:
                break
    return tuple(float(ts[i]) for i in sorted(picked))


def detect_audio_clap_peaks(
    pcm: NDArray[Any] | Sequence[float],
    sample_rate: int,
    *,
    frame_ms: float = 5.0,
    min_prominence_ratio: float = 6.0,
    max_peaks: int = 8,
) -> tuple[float, ...]:
    """Detect gain-invariant sharp transient clap onsets from mono PCM audio."""
    sr, f_ms = _pos_int(sample_rate, "sample_rate"), _positive(frame_ms, "frame_ms")
    min_ratio = _positive(min_prominence_ratio, "min_prominence_ratio")
    limit = _pos_int(max_peaks, "max_peaks")
    arr = _mono_f64(pcm, "pcm")
    if arr.size == 0:
        return ()
    centered = arr - float(np.mean(arr))
    frame_len = max(1, round(sr * f_ms / 1000.0))
    n_frames = centered.size // frame_len
    if n_frames < 3 or float(np.max(np.abs(centered))) <= _EPS:
        return ()
    blocks = centered[: n_frames * frame_len].reshape(n_frames, frame_len)
    env = np.sqrt(np.mean(blocks * blocks, axis=1))
    onset = np.maximum(0.0, np.diff(env, prepend=env[0]))
    hw = max(5, round(250.0 / f_ms))
    meds = np.asarray(
        [float(np.median(env[max(0, i - hw) : i + hw + 1])) for i in range(n_frames)], dtype=float
    )
    ratios = onset / np.maximum(meds, _EPS)
    ts = (np.arange(n_frames, dtype=np.float64) * frame_len) / sr
    return _select_top_peaks(ratios, ts, min_ratio, max(1, round(150.0 / f_ms)), limit)


def detect_brightness_flash_peaks(
    luma_series: Sequence[float] | NDArray[Any],
    fps: float,
    *,
    min_prominence_ratio: float = 5.0,
    max_peaks: int = 8,
) -> tuple[float, ...]:
    """Detect sharp positive luminance flash onset timestamps in seconds."""
    rate, min_ratio = _positive(fps, "fps"), _positive(min_prominence_ratio, "min_prominence_ratio")
    limit = _pos_int(max_peaks, "max_peaks")
    luma = _mono_f64(luma_series, "luma_series")
    if luma.size < 3:
        return ()
    diffs = np.diff(luma)
    ratios = np.maximum(0.0, diffs) / max(float(np.median(np.abs(diffs))), _EPS)
    ts = np.arange(1, luma.size, dtype=np.float64) / rate
    return _select_top_peaks(ratios, ts, min_ratio, max(1, round(0.20 * rate)), limit)


def sync_from_clap_or_flash(
    evidence: ClapFlashEvidence,
    *,
    media_id: str,
    lead_source_id: str,
    max_offset_sec: float = DEFAULT_MAX_OFFSET_SEC,
    lip_offset_ms: float = 0.0,
    confidence_gate: float = SYNC_CONFIDENCE_GATE,
) -> CameraSyncMeasurement | None:
    """Align camera and lead timelines from clap audio peaks and/or brightness flash peaks."""
    tgt = _target(media_id, lead_source_id, lip_offset_ms, confidence_gate)
    max_off = _positive(max_offset_sec, "max_offset_sec")
    lead_p = tuple(_finite(t, "lead_audio_peaks_sec") for t in evidence.lead_audio_peaks_sec)
    cam_a = tuple(_finite(t, "cam_audio_peaks_sec") for t in evidence.cam_audio_peaks_sec)
    cam_f = tuple(_finite(t, "cam_flash_peaks_sec") for t in evidence.cam_flash_peaks_sec)
    if not lead_p or (not cam_a and not cam_f):
        return None

    cands = sorted(
        (
            (t_l - t_c, i, kind)
            for i, t_l in enumerate(lead_p)
            for kind, peaks in (("audio", cam_a), ("flash", cam_f))
            for t_c in peaks
            if abs(t_l - t_c) <= max_off
        ),
        key=lambda item: item[0],
    )
    if not cands:
        return _make(tgt, 0.0, "clap", 0.0, "No clap/flash pairs within max_offset_sec.")
    clusters: list[tuple[float, int, float]] = []
    used: set[int] = set()
    for i, (seed_lag, _, _) in enumerate(cands):
        if i in used:
            continue
        lags, seen = [], set()
        for j in range(i, len(cands)):
            lag_j, lead_idx, kind = cands[j]
            if lag_j - seed_lag > _CLAP_MATCH_TOL_SEC:
                break
            used.add(j)
            if (lead_idx, kind) not in seen:
                seen.add((lead_idx, kind))
                lags.append(lag_j)
        center = float(np.median(lags))
        clusters.append((center, len(lags), max(abs(v - center) for v in lags)))
    clusters.sort(key=lambda c: (-c[1], c[2]))
    best_off, best_v, _ = clusters[0]
    sec_v = clusters[1][1] if len(clusters) > 1 else 0
    conf = (
        5.0 + min(5.0, float(best_v - 1) * 2.0)
        if sec_v == 0
        else (1.0 if best_v <= sec_v else 2.0 * (best_v / sec_v) + 0.5 * (best_v - sec_v))
    )
    msg = f"Clap/flash lag={best_off:+.4f} s (votes={best_v}, runner_up={sec_v})."
    return _make(tgt, best_off, "clap", conf, msg)


def parse_smpte_timecode(tc: str, fps: float, *, drop_frame: bool | None = None) -> float:
    """Parse ``HH:MM:SS:FF`` (NDF) or ``HH:MM:SS;FF`` (DF) SMPTE timecode into seconds."""
    rate = _positive(fps, "fps")
    if not isinstance(tc, str) or (m := _SMPTE_RE.match(tc)) is None:
        raise _bad(f"Malformed SMPTE timecode {tc!r}; expected HH:MM:SS:FF or HH:MM:SS;FF.")
    hh, mm, ss, ff = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(5))
    nominal = round(rate)
    if nominal < 1 or not (0 <= hh <= 23 and 0 <= mm <= 59 and 0 <= ss <= 59 and 0 <= ff < nominal):
        raise _bad(f"SMPTE timecode {tc!r} has out-of-range fields for {rate:g} fps.")

    use_df = (m.group(4) == ";") if drop_frame is None else drop_frame
    base_frames = (hh * 3600 + mm * 60 + ss) * nominal + ff
    if not use_df:
        return base_frames / rate
    if abs(rate - (30000.0 / 1001.0)) < 0.02:
        drop_frames, actual_fps = 2, 30000.0 / 1001.0
    elif abs(rate - (60000.0 / 1001.0)) < 0.02:
        drop_frames, actual_fps = 4, 60000.0 / 1001.0
    else:
        raise _bad(f"Drop-frame timecode requires 29.97 or 59.94 fps (got {rate:g}).")
    if ss == 0 and mm % 10 != 0 and ff < drop_frames:
        raise _bad(f"Invalid drop-frame timecode {tc!r}: frame {ff:02d} is dropped.")
    total_min = 60 * hh + mm
    return (base_frames - drop_frames * (total_min - total_min // 10)) / actual_fps


def sync_from_timecode(
    tc: TimecodeInfo,
    *,
    media_id: str,
    lead_source_id: str,
    lip_offset_ms: float = 0.0,
    confidence: float = 4.0,
    confidence_gate: float = SYNC_CONFIDENCE_GATE,
) -> CameraSyncMeasurement:
    """Compute camera-to-lead offset from SMPTE start timecodes."""
    tgt = _target(media_id, lead_source_id, lip_offset_ms, confidence_gate)
    conf = _finite(confidence, "confidence")
    if conf < 0.0:
        raise _bad("confidence must be non-negative.")
    cam_s = parse_smpte_timecode(tc.cam_tc, tc.fps, drop_frame=tc.drop_frame)
    lead_s = parse_smpte_timecode(tc.lead_tc, tc.fps, drop_frame=tc.drop_frame)
    msg = f"SMPTE timecode delta ({tc.cam_tc} - {tc.lead_tc} @ {tc.fps:g} fps)."
    return _make(tgt, cam_s - lead_s, "timecode", conf, msg)


def confirm_manual_sync(
    *,
    media_id: str,
    lead_source_id: str,
    offset_sec: float,
    drift_ppm: float = 0.0,
    steps: Sequence[SyncStep] = (),
    lip_offset_ms: float = 0.0,
    detail: str = "Confirmed manually by editor.",
) -> CameraSyncMeasurement:
    """Create an editor-confirmed manual sync measurement that is always director-eligible."""
    tgt = _target(media_id, lead_source_id, lip_offset_ms, SYNC_CONFIDENCE_GATE)
    clean_steps = (
        SyncStep(_finite(s.at_sec, "at_sec"), _finite(s.delta_sec, "delta_sec")) for s in steps
    )
    ordered = tuple(sorted(clean_steps, key=lambda s: s.at_sec))
    off, drift = _finite(offset_sec, "offset_sec"), _finite(drift_ppm, "drift_ppm")
    return _make(
        tgt, off, "manual", SYNC_CONFIDENCE_GATE, detail, drift=drift, steps=ordered, confirmed=True
    )


def measure_camera_sync(
    *,
    media_id: str,
    lead_source_id: str,
    ledger_anchors: Sequence[LedgerAnchor] | None = None,
    sound: CameraSyncMeasurement | None = None,
    clap_evidence: ClapFlashEvidence | None = None,
    timecode: TimecodeInfo | None = None,
    manual_offset_sec: float | None = None,
    lip_offset_ms: float = 0.0,
    max_offset_sec: float = DEFAULT_MAX_OFFSET_SEC,
    confidence_gate: float = SYNC_CONFIDENCE_GATE,
) -> CameraSyncMeasurement:
    """Run the 5-method sync waterfall: ledger -> audio -> clap -> timecode -> manual."""
    tgt = _target(media_id, lead_source_id, lip_offset_ms, confidence_gate)
    max_off = _positive(max_offset_sec, "max_offset_sec")
    kw: _CommonKw = {
        "media_id": tgt[0],
        "lead_source_id": tgt[1],
        "lip_offset_ms": tgt[2],
        "confidence_gate": tgt[3],
    }
    attempts: list[CameraSyncMeasurement] = []

    def _check(res: CameraSyncMeasurement | None) -> CameraSyncMeasurement | None:
        if res is not None:
            if res.director_eligible:
                return res
            attempts.append(res)
        return None

    if ledger_anchors is not None and (hit := _check(sync_from_ledger(ledger_anchors, **kw))):
        return hit
    if hit := _check(sound):
        return hit
    if clap_evidence is not None and (
        hit := _check(sync_from_clap_or_flash(clap_evidence, max_offset_sec=max_off, **kw))
    ):
        return hit
    if timecode is not None and (hit := _check(sync_from_timecode(timecode, **kw))):
        return hit
    if manual_offset_sec is not None:
        return confirm_manual_sync(
            media_id=tgt[0],
            lead_source_id=tgt[1],
            offset_sec=manual_offset_sec,
            lip_offset_ms=tgt[2],
        )
    return (
        max(attempts, key=lambda x: x.confidence)
        if attempts
        else _make(tgt, 0.0, "audio", 0.0, "No sync evidence provided.")
    )

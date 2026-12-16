"""Spectral join-cost measures from concatenative TTS literature (FOSS reimpl).

Citations (algorithms reimplemented in numpy; no proprietary deps):

- Vepa, King et al., ICSLP / TTS workshops 2002-2006 - MFCC / LSF / MCA join
  costs vs perceived discontinuity.
- Weighted fusion starting weights from Vepa TTS 2002 (0.15 MFCC + 0.35 LSF +
  0.5 MCA).

These scores are 0..1 “badness” proxies for fusion into join_continuity.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from functools import lru_cache

import numpy as np

from podcast_mcp.edits.join_detectors import DetectorHit
from podcast_mcp.util.dsp import (
    DIGITAL_SILENCE_RMS,
    clamp01,
    linear_rms,
    rms_db,
)
from podcast_mcp.util.voicing import (
    DEFAULT_PROBE_SEC,
    F0_MAX_HZ,
    F0_MIN_HZ,
    yin_frame,
    yin_pitch_probes,
)

log = logging.getLogger(__name__)

_clamp01 = clamp01
_DEFAULT_LPC_ORDER = 16


def _preemph(x: np.ndarray, a: float = 0.97) -> np.ndarray:
    y = x.astype(np.float64).copy()
    if y.size < 2:  # pragma: no cover
        return y
    y[1:] = y[1:] - a * y[:-1]
    return y


def _pad_frame(x: np.ndarray, n: int) -> np.ndarray:
    if x.size >= n:
        return x.astype(np.float64)
    pad = np.zeros(n, dtype=np.float64)  # pragma: no cover
    pad[: x.size] = x
    return pad


@lru_cache(maxsize=8)
def _lsf_unit_grid(n_fft: int = 512) -> tuple[np.ndarray, np.ndarray]:
    """Read-only angle grid ``w`` and unit-circle points ``exp(1j * w)`` for LSF root search."""
    w = np.linspace(0, np.pi, n_fft, endpoint=False)
    z = np.exp(1j * w)
    w.flags.writeable = False
    z.flags.writeable = False
    return w, z


@lru_cache(maxsize=16)
def hann_window(n: int) -> np.ndarray:
    """Read-only periodic-endpoint Hann window matching ``0.5 - 0.5*cos(2*pi*i/(n-1))``."""
    win = (
        np.ones(max(n, 0), dtype=np.float64)
        if n <= 1
        else 0.5 - 0.5 * np.cos(2.0 * np.pi * np.arange(n) / (n - 1))
    )
    win.flags.writeable = False
    return win


@lru_cache(maxsize=16)
def _dct_matrix(n_mfcc: int, n_m: int) -> np.ndarray:
    """Read-only DCT-II cosine matrix for MFCC projection."""
    mat = np.cos(np.pi * np.outer(np.arange(n_mfcc), np.arange(n_m) + 0.5) / n_m)
    mat.flags.writeable = False
    return mat


@lru_cache(maxsize=16)
def _rfft_freqs(n_fft: int, sr: int) -> np.ndarray:
    """Read-only ``rfftfreq(n_fft, d=1.0 / sr)``."""
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / sr)
    freqs.flags.writeable = False
    return freqs


def lpc_burg(x: np.ndarray, order: int) -> np.ndarray:
    """Burg LPC coefficients a[1..order] (a[0]=1 implied). Pure numpy."""
    x = np.asarray(x, dtype=np.float64)
    n = x.size
    if n <= order + 2:
        return np.zeros(order, dtype=np.float64)
    f = x.copy()
    b = x.copy()
    a = np.zeros(order, dtype=np.float64)
    a_prev = np.empty(order, dtype=np.float64)
    buf_f = np.empty(n, dtype=np.float64)
    buf_b = np.empty(n, dtype=np.float64)
    for m in range(order):
        fv = f[m + 1 :]
        bv = b[m : n - 1]
        num = -2.0 * float(np.dot(fv, bv))
        den = float(np.dot(fv, fv) + np.dot(bv, bv))
        if den <= 1e-20:
            break
        k = num / den
        if m > 0:
            prev = a_prev[:m]
            prev[:] = a[:m]
            a[:m] = prev + k * prev[::-1]
        a[m] = k
        if m + 1 < order:
            rem = fv.size
            tf = buf_f[:rem]
            tb = buf_b[:rem]
            np.multiply(bv, k, out=tf)
            tf += fv
            np.multiply(fv, k, out=tb)
            bv += tb
            fv[:] = tf
    return a


def lpc_to_lsf(a: np.ndarray) -> np.ndarray:
    """Convert LPC a[1..p] to line spectral frequencies in (0, pi)."""
    p = a.size
    aa = np.empty(p + 1, dtype=np.float64)
    aa[0] = 1.0
    aa[1:] = a
    p_poly = np.empty(p + 2, dtype=np.float64)
    q_poly = np.empty(p + 2, dtype=np.float64)
    p_poly[: p + 1] = aa
    p_poly[p + 1] = 0.0
    p_poly[1:] += aa[::-1]
    q_poly[: p + 1] = aa
    q_poly[p + 1] = 0.0
    q_poly[1:] -= aa[::-1]
    w, z = _lsf_unit_grid(512)
    # P(z) and Q(z) carry a linear phase factor e^{j(p+1)w/2}; unrotate it so
    # Re(rot * P) and Im(rot * Q) have only the true LSF roots (not k*pi/(p+1)).
    rot = np.exp(-0.5j * (p + 1) * w)
    pz = np.real(np.polyval(p_poly[::-1], z) * rot)
    qz = np.imag(np.polyval(q_poly[::-1], z) * rot)
    # Q(z) always has its trivial root at z = 1 (w = 0); its evaluated value is rounding
    # noise, whose sign would add a spurious near-zero LSF and shift every later one.
    qz[0] = 0.0
    lsf_parts: list[np.ndarray] = []
    for arr in (pz, qz):
        a0 = arr[:-1]
        a1 = arr[1:]
        z_idx = np.flatnonzero(a0 == 0.0)
        if z_idx.size:
            lsf_parts.append(w[z_idx])
        c_idx = np.flatnonzero(a0 * a1 < 0.0)
        if c_idx.size:
            t = a0[c_idx] / (a0[c_idx] - a1[c_idx])
            lsf_parts.append(w[c_idx] + t * (w[c_idx + 1] - w[c_idx]))
    if lsf_parts:
        raw = np.concatenate(lsf_parts)
        raw = raw[(raw > 0.0) & (raw < np.pi)]
        lsfs = sorted({round(float(x), 8) for x in raw.tolist()})
    else:
        lsfs = []
    out = np.zeros(p, dtype=np.float64)
    take = lsfs[:p]
    out[: len(take)] = take
    if len(take) < p:
        fill = np.linspace(0.1, np.pi - 0.1, p)
        out[len(take) :] = fill[len(take) :]
    return out


@lru_cache(maxsize=16)
def _mel_filterbank(sr: int, n_fft: int) -> np.ndarray:
    """Return a read-only filterbank shared by same-rate join windows."""
    n_mels = 26

    def hz_to_mel(f: float) -> float:
        return 2595.0 * float(np.log10(1.0 + f / 700.0))

    def mel_to_hz(m: float) -> float:
        return 700.0 * (10.0 ** (m / 2595.0) - 1.0)

    mels = np.linspace(hz_to_mel(0.0), hz_to_mel(sr / 2.0), n_mels + 2)
    hz = np.array([mel_to_hz(m) for m in mels])
    bins = np.floor((n_fft + 1) * hz / sr).astype(int)
    fb = np.zeros((n_mels, n_fft // 2 + 1), dtype=np.float64)
    for i in range(n_mels):
        left, center, right = bins[i], bins[i + 1], bins[i + 2]
        if center <= left:  # pragma: no cover
            center = left + 1
        if right <= center:  # pragma: no cover
            right = center + 1
        for j in range(left, min(center, fb.shape[1])):
            fb[i, j] = (j - left) / (center - left)
        for j in range(center, min(right, fb.shape[1])):
            fb[i, j] = (right - j) / (right - center)
    fb.flags.writeable = False
    return fb


def mfcc_vector(frame: np.ndarray, sr: int, n_mfcc: int = 13, n_fft: int = 256) -> np.ndarray:
    """Simple MFCC (c0..c_{n-1}) for one window."""
    if frame.size < 8:  # pragma: no cover
        return np.zeros(n_mfcc, dtype=np.float64)
    n = min(n_fft, frame.size)
    x = frame[:n].astype(np.float64) * hann_window(n)
    if n < n_fft:  # pragma: no cover
        pad = np.zeros(n_fft, dtype=np.float64)
        pad[:n] = x
        x = pad
    mag = np.abs(np.fft.rfft(x))
    mel = _mel_filterbank(sr, n_fft) @ mag
    log_mel = np.log(mel + 1e-10)
    return _dct_matrix(n_mfcc, log_mel.size) @ log_mel


def mca_coefficients(frame: np.ndarray, sr: int, n_cent: int = 6) -> np.ndarray:
    """Multiple Centroid Analysis - energy-weighted spectral centroids in bands.

    Simplified FOSS proxy of MCA used in Vepa/King join-cost studies: split the
    magnitude spectrum into ``n_cent`` bands and return each band's centroid (Hz)
    plus relative band energy.
    """
    n_fft = 256
    n = min(n_fft, max(frame.size, 1))
    x = frame[:n].astype(np.float64) * hann_window(n)
    if n < n_fft:
        pad = np.zeros(n_fft, dtype=np.float64)
        pad[:n] = x
        x = pad
    mag = np.abs(np.fft.rfft(x))
    freqs = _rfft_freqs(n_fft, sr)
    edges = np.linspace(0, mag.size, n_cent + 1, dtype=int)
    out = np.zeros(n_cent * 2, dtype=np.float64)
    total = float(np.sum(mag) + 1e-20)
    for i in range(n_cent):
        s, e = edges[i], edges[i + 1]
        if e <= s:
            continue
        band = mag[s:e]
        fr = freqs[s:e]
        wsum = float(np.sum(band) + 1e-20)
        out[i] = float(np.sum(fr * band) / wsum)
        out[n_cent + i] = wsum / total
    return out


@dataclass(frozen=True)
class SpectralJoinScores:
    mfcc: float
    lsf: float
    mca: float
    weighted: float


@dataclass(frozen=True)
class SpectralSide:
    mfcc: np.ndarray
    lsf: np.ndarray | None
    mca: np.ndarray


@dataclass(frozen=True)
class SpectralJoinDetector:
    """Adapt spectral measurements to the shared weighted-hit contract."""

    left: np.ndarray
    right: np.ndarray
    sample_rate: int
    weights: Mapping[str, float]

    def detect(
        self, *, sides: tuple[SpectralSide, SpectralSide] | None = None
    ) -> list[DetectorHit]:
        scores = (
            score_spectral_join(self.left, self.right, sample_rate=self.sample_rate)
            if sides is None
            else _compare_sides(*sides, lpc_order=_DEFAULT_LPC_ORDER)
        )
        return [
            DetectorHit(name, value, self.weights[name], {"score": round(value, 4)})
            for name, value in (
                ("mfcc_join_cost", scores.mfcc),
                ("lsf_mahalanobis", scores.lsf),
                ("mca_join_cost", scores.mca),
                ("weighted_spectral_join", scores.weighted),
            )
        ]


def score_spectral_join(
    left: np.ndarray,
    right: np.ndarray,
    *,
    sample_rate: int,
    lpc_order: int = _DEFAULT_LPC_ORDER,
) -> SpectralJoinScores:
    """Return 0..1 discontinuity scores for left|right splice sides."""
    return _compare_sides(
        measure_spectral_side(left, sample_rate=sample_rate, from_end=True, lpc_order=lpc_order),
        measure_spectral_side(right, sample_rate=sample_rate, from_end=False, lpc_order=lpc_order),
        lpc_order=lpc_order,
    )


def measure_spectral_side(
    samples: np.ndarray, *, sample_rate: int, from_end: bool, lpc_order: int = _DEFAULT_LPC_ORDER
) -> SpectralSide:
    """Read the features of one side independently of its splice partner."""
    n = max(32, int(0.025 * sample_rate))
    frame = samples[-n:] if from_end else samples[:n]
    frame = _preemph(frame if frame.size >= n else _pad_frame(frame, n))
    mfcc = mfcc_vector(frame, sample_rate)
    try:
        lsf = lpc_to_lsf(lpc_burg(frame, lpc_order))
    except Exception:
        log.debug("LSF estimation failed; falling back to MFCC/MCA", exc_info=True)
        lsf = None

    hop = max(16, n // 2)
    if from_end:
        starts = (samples.size - n - k * hop for k in range(3))
    else:
        starts = (k * hop for k in range(3))
    vectors = [
        mca_coefficients(samples[start : start + n], sample_rate)
        for start in starts
        if 0 <= start <= samples.size - n
    ]
    mca = (
        np.mean(np.stack(vectors), axis=0)
        if vectors
        else mca_coefficients(samples[-n:] if from_end else samples[:n], sample_rate)
    )
    return SpectralSide(mfcc, lsf, mca)


def _compare_sides(
    left: SpectralSide, right: SpectralSide, *, lpc_order: int
) -> SpectralJoinScores:
    mfcc_score = _clamp01(float(np.linalg.norm(left.mfcc[1:] - right.mfcc[1:])) / 35.0)
    lsf_score = 0.5
    if left.lsf is not None and right.lsf is not None:
        diff = left.lsf - right.lsf
        var = (np.pi / max(lpc_order, 1)) ** 2
        mahal = float(np.sqrt(np.sum((diff * diff) / var)))
        lsf_score = _clamp01(mahal / 8.0)
    mca_score = _clamp01(float(np.linalg.norm(left.mca - right.mca)) / 2500.0)

    weighted = _clamp01(0.15 * mfcc_score + 0.35 * lsf_score + 0.5 * mca_score)
    return SpectralJoinScores(mfcc=mfcc_score, lsf=lsf_score, mca=mca_score, weighted=weighted)


_SPLICE_F0_MIN_HZ = F0_MIN_HZ
_SPLICE_F0_MAX_HZ = F0_MAX_HZ
_SPLICE_YIN_THRESHOLD = 0.35
_SPLICE_N_FFT = 256


@dataclass(frozen=True)
class SpliceSideFeatures:
    """Per-side splice measurements shared across left/right placement combinations."""

    edge_db: float
    full_db: float
    flux_mag: np.ndarray | None
    flux_norm: float
    spectral: SpectralSide
    floor_db: float
    f0: float | None
    bic_unit: np.ndarray | None
    onset_early_db: float | None
    late_energy: float


def side_floor_db(samples: np.ndarray, sample_rate: int) -> float:
    """10th-percentile 10 ms frame RMS in dB for one splice side."""
    hop = max(1, int(0.01 * sample_rate))
    count = (samples.size - 1) // hop if samples.size > hop else 0
    if count == 0:  # pragma: no cover
        return rms_db(samples)
    frames = samples[: count * hop].reshape(count, hop)
    vals = np.sqrt(np.square(frames, dtype=np.float64).sum(axis=1) / hop + 1e-20)
    return 20.0 * float(np.log10(float(np.percentile(vals, 10)) + 1e-20))


def estimate_f0(samples: np.ndarray, sr: int) -> float | None:
    """Estimate voiced pitch F0 in Hz for one splice side via YIN, or ``None`` if unvoiced."""
    if samples.size < sr * 0.02 or linear_rms(samples, epsilon=1e-20) < DIGITAL_SILENCE_RMS:
        return None
    probe_n = round(sr * DEFAULT_PROBE_SEC)
    if samples.size > probe_n:
        pairs = yin_pitch_probes(
            samples,
            sr,
            probe_sec=DEFAULT_PROBE_SEC,
            hop_sec=0.02,
            fmin=_SPLICE_F0_MIN_HZ,
            fmax=_SPLICE_F0_MAX_HZ,
            threshold=_SPLICE_YIN_THRESHOLD,
            reject_hum=True,
        )
        voiced_f0 = [f0 for conf, f0 in pairs if conf > 0.0 and f0 > 0.0]
        if voiced_f0:
            return float(np.median(voiced_f0))
        return None
    res = yin_frame(
        samples,
        sr,
        fmin=_SPLICE_F0_MIN_HZ,
        fmax=_SPLICE_F0_MAX_HZ,
        threshold=_SPLICE_YIN_THRESHOLD,
        reject_hum=True,
    )
    return res.f0_hz if res.voiced else None


def late_energy_ratio(right: np.ndarray, sr: int) -> float:
    """RIR proxy: decaying late tail (50-200 ms) vs early energy (0-50 ms) after resume.

    Does not penalize normal rising consonant-to-vowel onsets (quiet early consonant
    ramping into a louder vowel body) or sustained voiced speech.
    """
    early_n = int(0.05 * sr)
    if right.size < early_n:
        return 0.0
    late1 = min(right.size, int(0.20 * sr))
    if late1 <= early_n:
        return 0.0
    early_seg = right[:early_n]
    late_seg = right[early_n:late1]
    early = linear_rms(early_seg, epsilon=1e-20)
    late = linear_rms(late_seg, epsilon=1e-20)
    late_voiced = estimate_f0(late_seg, sr) is not None
    if early < 1e-6:
        return 0.0 if late_voiced else _clamp01(late * 50.0)
    if late > early * 1.05:
        # Rising envelope (e.g. quiet consonant onset -> louder vowel nucleus) is normal
        # speech articulation, not a reverberant decay tail.
        return 0.0
    if late_voiced and estimate_f0(early_seg, sr) is not None:
        return 0.0
    return _clamp01((late / (early + 1e-20) - 0.15) / 0.85)


def measure_splice_side_features(
    samples: np.ndarray, *, sample_rate: int, from_end: bool
) -> SpliceSideFeatures:
    """Compute all single-side features used by ``score_splice_samples`` once per side."""
    win_n = min(samples.size, int(0.05 * sample_rate))
    edge_slice = (samples[-win_n:] if win_n else samples[:0]) if from_end else samples[:win_n]
    edge_db = rms_db(edge_slice)
    full_db = rms_db(samples)

    n_fft = _SPLICE_N_FFT
    hop = n_fft // 2
    win = hann_window(n_fft)
    flux_mag: np.ndarray | None = None
    bic_mag: np.ndarray | None = None
    if from_end:
        seg = samples[-(n_fft * 2) :]
        if seg.size >= n_fft:
            last_start = ((seg.size - n_fft) // hop) * hop
            flux_mag = np.abs(
                np.fft.rfft(seg[last_start : last_start + n_fft].astype(np.float64) * win)
            )
            if last_start + n_fft == seg.size:
                bic_mag = flux_mag
            else:
                bic_mag = np.abs(np.fft.rfft(samples[-n_fft:].astype(np.float64) * win))
    elif samples.size >= n_fft:
        flux_mag = np.abs(np.fft.rfft(samples[:n_fft].astype(np.float64) * win))
        bic_mag = flux_mag

    flux_norm = float(np.linalg.norm(flux_mag)) if flux_mag is not None else 0.0

    bic_unit: np.ndarray | None = None
    if bic_mag is not None:
        freqs = _rfft_freqs(n_fft, sample_rate)
        mask = (freqs >= 200.0) & (freqs <= 2000.0)
        if np.any(mask):
            vec = bic_mag[mask]
            bic_unit = vec / (np.linalg.norm(vec) + 1e-20)

    onset_early_db: float | None = None
    late_energy = 0.0
    if not from_end:
        edge = samples[: min(samples.size, int(0.03 * sample_rate))]
        if edge.size >= 8:
            onset_early_db = rms_db(edge[: max(1, edge.size // 3)])
        late_energy = late_energy_ratio(samples, sample_rate)

    return SpliceSideFeatures(
        edge_db=edge_db,
        full_db=full_db,
        flux_mag=flux_mag,
        flux_norm=flux_norm,
        spectral=measure_spectral_side(samples, sample_rate=sample_rate, from_end=from_end),
        floor_db=side_floor_db(samples, sample_rate),
        f0=estimate_f0(samples, sample_rate),
        bic_unit=bic_unit,
        onset_early_db=onset_early_db,
        late_energy=late_energy,
    )

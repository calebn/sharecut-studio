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
from podcast_mcp.util.dsp import clamp01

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


def lpc_burg(x: np.ndarray, order: int) -> np.ndarray:
    """Burg LPC coefficients a[1..order] (a[0]=1 implied). Pure numpy."""
    x = np.asarray(x, dtype=np.float64)
    n = x.size
    if n <= order + 2:
        return np.zeros(order, dtype=np.float64)
    f = x.copy()
    b = x.copy()
    a = np.zeros(order, dtype=np.float64)
    e = float(np.dot(x, x) / n)
    for m in range(order):
        num = -2.0 * float(np.dot(f[m + 1 :], b[m : n - 1]))
        den = float(np.dot(f[m + 1 :], f[m + 1 :]) + np.dot(b[m : n - 1], b[m : n - 1]))
        if den <= 1e-20:
            break
        k = num / den
        a_prev = a[:m].copy()
        a[m] = k
        if m > 0:
            a[:m] = a_prev + k * a_prev[::-1]
        f_new = f[m + 1 :] + k * b[m : n - 1]
        b_new = b[m : n - 1] + k * f[m + 1 :]
        f = np.concatenate([f[: m + 1], f_new])
        b = np.concatenate([b[:m], b_new, b[n - 1 :]])
        e *= 1.0 - k * k
    return a


def lpc_to_lsf(a: np.ndarray) -> np.ndarray:
    """Convert LPC a[1..p] to line spectral frequencies in (0, pi)."""
    p = a.size
    # Polynomial A(z) = 1 + a1 z^-1 + ... + ap z^-p
    aa = np.concatenate([[1.0], a])
    # P(z) = A(z) + z^-(p+1) A(z^-1); Q(z) = A(z) - z^-(p+1) A(z^-1)
    p_poly = np.zeros(p + 2, dtype=np.float64)
    q_poly = np.zeros(p + 2, dtype=np.float64)
    for i in range(p + 1):
        p_poly[i] += aa[i]
        p_poly[p + 1 - i] += aa[i]
        q_poly[i] += aa[i]
        q_poly[p + 1 - i] -= aa[i]
    # Roots on unit circle via Chebyshev / polynomial roots on cos
    # Evaluate odd/even polynomials via FFT-style frequency grid
    n_fft = 512
    w = np.linspace(0, np.pi, n_fft, endpoint=False)
    z = np.exp(1j * w)
    # Evaluate P and Q on unit circle
    pz = np.polyval(p_poly[::-1], z)
    qz = np.polyval(q_poly[::-1], z)
    # Find zero crossings of imag/real parts as LSF candidates
    lsfs: list[float] = []
    for arr in (np.real(pz), np.real(qz)):
        for i in range(len(arr) - 1):
            if arr[i] == 0:
                lsfs.append(float(w[i]))
            elif arr[i] * arr[i + 1] < 0:
                t = arr[i] / (arr[i] - arr[i + 1])
                lsfs.append(float(w[i] + t * (w[i + 1] - w[i])))
    lsfs = sorted(set(round(x, 8) for x in lsfs if 0 < x < np.pi))
    # Pad/truncate to order
    out = np.zeros(p, dtype=np.float64)
    take = lsfs[:p]
    out[: len(take)] = take
    if len(take) < p:
        # fill evenly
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
    win = 0.5 - 0.5 * np.cos(2 * np.pi * np.arange(n) / max(n - 1, 1))
    x = frame[:n].astype(np.float64) * win
    if n < n_fft:  # pragma: no cover
        pad = np.zeros(n_fft, dtype=np.float64)
        pad[:n] = x
        x = pad
    mag = np.abs(np.fft.rfft(x))
    mel = _mel_filterbank(sr, n_fft) @ mag
    log_mel = np.log(mel + 1e-10)
    mfcc = np.empty(n_mfcc, dtype=np.float64)
    n_m = log_mel.size
    for k in range(n_mfcc):
        mfcc[k] = np.sum(log_mel * np.cos(np.pi * k * (np.arange(n_m) + 0.5) / n_m))
    return mfcc


def mca_coefficients(frame: np.ndarray, sr: int, n_cent: int = 6) -> np.ndarray:
    """Multiple Centroid Analysis - energy-weighted spectral centroids in bands.

    Simplified FOSS proxy of MCA used in Vepa/King join-cost studies: split the
    magnitude spectrum into ``n_cent`` bands and return each band's centroid (Hz)
    plus relative band energy.
    """
    n_fft = 256
    n = min(n_fft, max(frame.size, 1))
    win = 0.5 - 0.5 * np.cos(2 * np.pi * np.arange(n) / max(n - 1, 1))
    x = frame[:n].astype(np.float64) * win
    if n < n_fft:
        pad = np.zeros(n_fft, dtype=np.float64)
        pad[:n] = x
        x = pad
    mag = np.abs(np.fft.rfft(x))
    freqs = np.fft.rfftfreq(n_fft, d=1.0 / sr)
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

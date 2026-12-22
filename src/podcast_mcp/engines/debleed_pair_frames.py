"""Per-frame curves of one ``(victim, peer)`` pair: sub-band amplitudes and their correlation.

Computed a chunk of frames at a time, for the similarity and directionality stages
in ``debleed_similarity``.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from podcast_mcp.engines.debleed_envelope import (
    envelope_to_db,
    normalized_frame_envelope,
    shift_frames,
)
from podcast_mcp.engines.debleed_samples import (
    FRAME_CHUNK,
    Samples,
    SampleView,
    head,
    iter_spans,
)
from podcast_mcp.engines.level_profile import LevelProfile

NUM_GUARD = 1e-12
_N_SPEECH_BANDS = 24
_SPEECH_LOW_HZ = 120.0
_SPEECH_HIGH_HZ = 6500.0
_MID_LOW_HZ = 300.0
_MID_HIGH_HZ = 3000.0
_HF_LOW_HZ = 6000.0
_HF_HIGH_HZ = 16000.0


def _frame_count(size: int, hop: int, win: int) -> int:
    return 1 + max(0, (size - win) // hop)


def _band_amplitudes(
    samples: Samples,
    sample_rate: int,
    *,
    hop_sec: float,
    win_sec: float,
    first_frame: int = 0,
    end_frame: int | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Return ``(band_amp, mid_pow, hf_pow)`` for frames ``[first_frame, end_frame)``.

    Frames sit on a uniform grid of ``hop`` samples; a frame that runs past the end of
    ``samples`` reads zeros, as does the single frame of a signal shorter than one window.
    """
    hop = max(1, round(sample_rate * hop_sec))
    win = max(hop, round(sample_rate * win_sec))
    n_fft = 1
    while n_fft < win:
        n_fft <<= 1
    n_fft = max(n_fft, 512)
    n_frames = _frame_count(samples.size, hop, win)
    stop = n_frames if end_frame is None else min(end_frame, n_frames)
    lo = first_frame * hop
    hi = (stop - 1) * hop + win
    arr = np.asarray(samples[lo : min(hi, samples.size)], dtype=np.float64).reshape(-1)
    if arr.size < hi - lo:
        arr = np.pad(arr, (0, hi - lo - arr.size), mode="constant")
    frames = np.lib.stride_tricks.sliding_window_view(arr, win)[::hop][: stop - first_frame]
    window = np.hanning(win + 1)[:-1]
    spec_pow = np.abs(np.fft.rfft(frames * window[None, :], n=n_fft, axis=1)) ** 2
    freqs = np.fft.rfftfreq(n_fft, 1.0 / max(sample_rate, 1))
    nyq = 0.45 * sample_rate
    hi_hz = min(_SPEECH_HIGH_HZ, nyq)
    lo_hz = min(_SPEECH_LOW_HZ, hi_hz * 0.5)
    edges = np.geomspace(max(lo_hz, 40.0), max(hi_hz, 200.0), _N_SPEECH_BANDS + 1)
    band_list: list[np.ndarray] = []
    for i in range(_N_SPEECH_BANDS):
        mask = (freqs >= edges[i]) & (freqs < edges[i + 1])
        if not np.any(mask):
            nearest = int(np.argmin(np.abs(freqs - 0.5 * (edges[i] + edges[i + 1]))))
            band_list.append(np.sqrt(np.maximum(spec_pow[:, nearest], 0.0)))
        else:
            band_list.append(np.sqrt(np.maximum(np.mean(spec_pow[:, mask], axis=1), 0.0)))
    band_amp = np.stack(band_list, axis=1)
    mid_mask = (freqs >= _MID_LOW_HZ) & (freqs <= min(_MID_HIGH_HZ, nyq))
    hf_mask = (freqs >= min(_HF_LOW_HZ, nyq * 0.7)) & (freqs <= min(_HF_HIGH_HZ, nyq))
    n_rows = frames.shape[0]
    mid_pow = np.mean(spec_pow[:, mid_mask], axis=1) if np.any(mid_mask) else np.zeros(n_rows)
    hf_pow = np.mean(spec_pow[:, hf_mask], axis=1) if np.any(hf_mask) else np.zeros(n_rows)
    return band_amp, mid_pow, hf_pow


def _correlation_window(window_frames: int, n_frames: int) -> int:
    return min(max(5, window_frames | 1), max(5, n_frames | 1))


def _band_correlation_rows(
    vp: np.ndarray,
    pp: np.ndarray,
    *,
    window_frames: int,
    n_total: int,
) -> np.ndarray:
    """Correlate edge-padded band rows; the output has ``len(vp) - 2 * pad`` frames.

    ``n_total`` is the length of the whole signal, which fixes the window size so a chunk
    matches the one-pass result.
    """
    w = _correlation_window(window_frames, n_total)
    n_frames = vp.shape[0] - 2 * (w // 2)
    v_win = np.lib.stride_tricks.sliding_window_view(vp, w, axis=0)[:n_frames]
    p_win = np.lib.stride_tricks.sliding_window_view(pp, w, axis=0)[:n_frames]
    # v_win, p_win shape: (n_frames, n_bands, w)
    v_c = v_win - np.mean(v_win, axis=2, keepdims=True)
    p_c = p_win - np.mean(p_win, axis=2, keepdims=True)
    num = np.sum(v_c * p_c, axis=2)
    v_var = np.sum(v_c * v_c, axis=2)
    p_var = np.sum(p_c * p_c, axis=2)
    denom = np.sqrt(np.maximum(v_var * p_var, 0.0)) + NUM_GUARD
    corr_fb = np.clip(num / denom, -1.0, 1.0)
    # Weight bands by local peer modulation energy so quiet/noise bands never dilute speech.
    weights = p_var
    w_sum = np.sum(weights, axis=1)
    active = w_sum > NUM_GUARD
    out = np.zeros(n_frames, dtype=np.float64)
    out[active] = np.sum(corr_fb[active] * weights[active], axis=1) / w_sum[active]
    return np.clip(out, -1.0, 1.0)


@dataclass(frozen=True)
class PairFrames:
    """Per-frame curves of one ``(victim, peer)`` pair on the peer-aligned 5 ms grid."""

    v_db: np.ndarray
    p_db: np.ndarray
    v_mid: np.ndarray
    v_hf: np.ndarray
    p_mid: np.ndarray
    p_hf: np.ndarray
    band_corr: np.ndarray
    v_band: np.ndarray | None
    p_band: np.ndarray | None


def pair_frames(
    victim: Samples,
    peer: Samples,
    sample_rate: int,
    victim_profile: LevelProfile,
    peer_profile: LevelProfile,
    *,
    lag_ms: float | None,
    hop_sec: float,
    win_sec: float,
    keep_bands: bool,
    chunk_frames: int = FRAME_CHUNK,
) -> PairFrames:
    """Frame curves for ``(victim, peer)``, computed ``chunk_frames`` frames at a time.

    The peer is read ``lag_ms`` late through a view, so no shifted copy exists. Sub-band
    amplitudes are only ever held for one chunk plus the correlation halo, unless
    ``keep_bands`` asks for the whole matrices.
    """
    n = min(victim.size, peer.size)
    v_src = head(victim, n)
    p_src = head(peer, n)
    lag_samples = round(((lag_ms or 0.0) / 1000.0) * sample_rate)
    p_aligned = SampleView(p_src, -lag_samples, n)
    hop = max(1, round(sample_rate * hop_sec))
    win = max(hop, round(sample_rate * win_sec))
    v_env, _ = normalized_frame_envelope(
        v_src,
        sample_rate,
        victim_profile,
        hop_sec=hop_sec,
        win_sec=win_sec,
        chunk_frames=chunk_frames,
    )
    p_env, _ = normalized_frame_envelope(
        p_src,
        sample_rate,
        peer_profile,
        hop_sec=hop_sec,
        win_sec=win_sec,
        chunk_frames=chunk_frames,
    )
    n_f = min(_frame_count(n, hop, win), v_env.size, p_env.size)
    v_db = envelope_to_db(v_env[:n_f])
    lag_frames = round(((lag_ms or 0.0) / 1000.0) / max(hop_sec, NUM_GUARD))
    p_db_raw = envelope_to_db(p_env[:n_f])
    edge_fill = float(p_db_raw[-1]) if lag_frames < 0 else float(p_db_raw[0])
    p_db = shift_frames(p_db_raw, lag_frames, fill=edge_fill)

    fast_f = max(5, round(0.06 / max(hop_sec, NUM_GUARD)) | 1)
    slow_f = max(11, round(0.20 / max(hop_sec, NUM_GUARD)) | 1)
    pad_fast = _correlation_window(fast_f, n_f) // 2
    pad_slow = _correlation_window(slow_f, n_f) // 2
    halo = max(pad_fast, pad_slow)
    v_mid, v_hf, p_mid, p_hf, band_corr = (np.empty(n_f, dtype=np.float64) for _ in range(5))
    v_keep = np.empty((n_f, _N_SPEECH_BANDS)) if keep_bands else None
    p_keep = np.empty((n_f, _N_SPEECH_BANDS)) if keep_bands else None
    for c_lo, c_hi in iter_spans(n_f, chunk_frames):
        e_lo, e_hi = max(0, c_lo - halo), min(n_f, c_hi + halo)
        v_band, vm, vh = _band_amplitudes(
            v_src,
            sample_rate,
            hop_sec=hop_sec,
            win_sec=win_sec,
            first_frame=e_lo,
            end_frame=e_hi,
        )
        p_band, pm, ph = _band_amplitudes(
            p_aligned,
            sample_rate,
            hop_sec=hop_sec,
            win_sec=win_sec,
            first_frame=e_lo,
            end_frame=e_hi,
        )
        keep = slice(c_lo - e_lo, c_hi - e_lo)
        v_mid[c_lo:c_hi], v_hf[c_lo:c_hi] = vm[keep], vh[keep]
        p_mid[c_lo:c_hi], p_hf[c_lo:c_hi] = pm[keep], ph[keep]
        if v_keep is not None and p_keep is not None:
            v_keep[c_lo:c_hi], p_keep[c_lo:c_hi] = v_band[keep], p_band[keep]
        edge = ((halo - (c_lo - e_lo), halo - (e_hi - c_hi)), (0, 0))
        v_ext = np.pad(v_band, edge, mode="edge")
        p_ext = np.pad(p_band, edge, mode="edge")
        rows = c_hi - c_lo
        corr = []
        for window_frames, pad in ((fast_f, pad_fast), (slow_f, pad_slow)):
            lo = halo - pad
            corr.append(
                _band_correlation_rows(
                    v_ext[lo : lo + rows + 2 * pad],
                    p_ext[lo : lo + rows + 2 * pad],
                    window_frames=window_frames,
                    n_total=n_f,
                )
            )
        band_corr[c_lo:c_hi] = np.maximum(corr[1], 0.85 * corr[0] + 0.15 * corr[1])
    return PairFrames(v_db, p_db, v_mid, v_hf, p_mid, p_hf, band_corr, v_keep, p_keep)

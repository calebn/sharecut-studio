"""The 2 ms envelope lag between two de-bleed tracks."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

import numpy as np

from podcast_mcp.engines.debleed_pair_frames import NUM_GUARD
from podcast_mcp.engines.debleed_samples import FRAME_CHUNK, Samples, iter_spans
from podcast_mcp.util.parallel import map_in_order


def fine_envelope(
    samples: Samples, sample_rate: int, *, chunk_frames: int = FRAME_CHUNK
) -> np.ndarray:
    """RMS envelope on a 2 ms hop with 16 ms windows, ``chunk_frames`` frames at a time."""
    hop = max(1, round(0.002 * sample_rate))
    win = max(hop, round(0.016 * sample_rate))
    n_frames = (samples.size - win) // hop + 1 if samples.size >= win else 0
    out = np.empty(n_frames, dtype=np.float64)
    for f_lo, f_hi in iter_spans(n_frames, chunk_frames):
        block = np.asarray(samples[f_lo * hop : (f_hi - 1) * hop + win], dtype=np.float64)
        frames = np.lib.stride_tricks.sliding_window_view(block, win)[::hop][: f_hi - f_lo]
        out[f_lo:f_hi] = np.sqrt(np.mean(frames * frames, axis=1))
    return out


def fine_envelope_lag_ms(
    victim_env: np.ndarray,
    peer_env: np.ndarray,
    *,
    max_lag_ms: float = 150.0,
) -> float:
    """Return signed 2 ms-grid envelope lag (positive = peer leads victim)."""
    nf = min(victim_env.size, peer_env.size)
    if nf < 5:
        return 0.0
    ve = victim_env[:nf] - np.mean(victim_env[:nf])
    pe = peer_env[:nf] - np.mean(peer_env[:nf])
    denom = float(np.linalg.norm(ve) * np.linalg.norm(pe))
    if denom <= NUM_GUARD:
        return 0.0
    ve /= np.linalg.norm(ve)
    pe /= np.linalg.norm(pe)
    max_s = min(round(max_lag_ms / 2.0), nf // 4)
    best_s = 0
    best_r = -1.0
    for s in range(-max_s, max_s + 1):
        r = float(np.dot(ve[s:], pe[: nf - s])) if s >= 0 else float(np.dot(ve[: nf + s], pe[-s:]))
        if r > best_r:
            best_r = r
            best_s = s
    if best_r < 0.25:
        return 0.0
    return float(best_s * 2.0)


def pair_env_lags(
    tracks: Mapping[str, Samples],
    sample_rate: int,
    pairs: Sequence[tuple[str, str]],
    *,
    max_workers: int,
) -> dict[tuple[str, str], float]:
    """Fine-envelope lag of each pair (positive = peer leads victim), tracks taken whole.

    Each track's envelope is made once, on up to ``max_workers`` threads. The lag searches run
    on the calling thread with that pool closed: their BLAS dot products slow down badly beside
    worker threads, and a different kernel would change the lags.
    """
    track_ids = list(dict.fromkeys(tid for pair in pairs for tid in pair))
    envelopes = map_in_order(
        track_ids,
        lambda tid: fine_envelope(tracks[tid], sample_rate),
        max_workers=max_workers,
    )
    fine = dict(zip(track_ids, envelopes, strict=True))
    return {(v, p): fine_envelope_lag_ms(fine[v], fine[p]) for v, p in pairs}

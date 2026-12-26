"""Per-frame curves of one ``(victim, peer)`` pair: sub-band amplitudes and their correlation.

Computed a chunk of frames at a time, for the similarity and directionality stages
in ``debleed_similarity``.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

import numpy as np

from podcast_mcp.engines import debleed_kernels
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
    merged_spans,
)
from podcast_mcp.engines.level_profile import LevelProfile
from podcast_mcp.util.parallel import map_in_order

NUM_GUARD = 1e-12
_N_SPEECH_BANDS = 24
_SPEECH_LOW_HZ = 120.0
_SPEECH_HIGH_HZ = 6500.0
_MID_LOW_HZ = 300.0
_MID_HIGH_HZ = 3000.0
_HF_LOW_HZ = 6000.0
_HF_HIGH_HZ = 16000.0
# Small enough that serial cache use does not suffer; large enough that threads running
# this kernel are not slowed by handing the GIL over between many short numpy calls.
_CORR_ROWS = 1024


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


@dataclass(frozen=True)
class FrameGrid:
    """Hop and window of the per-frame curves."""

    hop_sec: float
    win_sec: float


@dataclass(frozen=True)
class TrackFrames:
    """Sub-band amplitudes and mid and high band power of one track at one lag, whole block."""

    band_amp: np.ndarray
    mid_pow: np.ndarray
    hf_pow: np.ndarray

    def rows(self, lo: int, hi: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        return self.band_amp[lo:hi], self.mid_pow[lo:hi], self.hf_pow[lo:hi]


@dataclass(frozen=True)
class SharedFrames:
    """The features of one pair that other pairs also read.

    With ``p_bands`` None the peer's bands are read at the pair's lag, a chunk at a time.
    """

    v_env: np.ndarray
    p_env: np.ndarray
    v_bands: TrackFrames
    p_bands: TrackFrames | None = None


def track_frames(samples: Samples, sample_rate: int, grid: FrameGrid) -> TrackFrames:
    """The read-only bands of a whole track at lag 0, for every pair it is the victim of."""
    hop = max(1, round(sample_rate * grid.hop_sec))
    win = max(hop, round(sample_rate * grid.win_sec))
    n_frames = _frame_count(samples.size, hop, win)
    band_amp = np.empty((n_frames, _N_SPEECH_BANDS))
    mid_pow, hf_pow = np.empty(n_frames), np.empty(n_frames)
    for lo, hi in merged_spans(n_frames, FRAME_CHUNK // 2):
        band_amp[lo:hi], mid_pow[lo:hi], hf_pow[lo:hi] = _band_amplitudes(
            samples,
            sample_rate,
            hop_sec=grid.hop_sec,
            win_sec=grid.win_sec,
            first_frame=lo,
            end_frame=hi,
        )
    for array in (band_amp, mid_pow, hf_pow):
        array.setflags(write=False)
    return TrackFrames(band_amp, mid_pow, hf_pow)


def track_envelopes(
    tracks: Mapping[str, Samples],
    sample_rate: int,
    profiles: Mapping[str, LevelProfile],
    grid: FrameGrid,
    *,
    max_workers: int,
) -> dict[str, np.ndarray]:
    """Each track's read-only unshifted envelope, on up to ``max_workers`` threads."""

    def envelope(track_id: str) -> np.ndarray:
        env, _ = normalized_frame_envelope(
            tracks[track_id],
            sample_rate,
            profiles[track_id],
            hop_sec=grid.hop_sec,
            win_sec=grid.win_sec,
        )
        env.setflags(write=False)
        return env

    track_ids = list(tracks)
    envelopes = map_in_order(track_ids, envelope, max_workers=max_workers)
    return dict(zip(track_ids, envelopes, strict=True))


def _lag_in_samples(lag_ms: float | None, sample_rate: int) -> int:
    return round(((lag_ms or 0.0) / 1000.0) * sample_rate)


class BlockFrames:
    """Envelopes and bands of one block's tracks, each computed once however many pairs read it.

    Envelopes are read unshifted, so they are per track. Bands are per track and lag in samples.
    A block over ``FRAME_CHUNK`` frames is not held whole, and neither are tracks of unequal
    length: ``pair`` then returns ``None`` and ``pair_frames`` computes the pair alone.
    """

    def __init__(
        self,
        tracks: Mapping[str, np.ndarray],
        sample_rate: int,
        profiles: Mapping[str, LevelProfile],
        grid: FrameGrid,
    ) -> None:
        self._tracks = tracks
        self._sample_rate = sample_rate
        self._profiles = profiles
        self._grid = grid
        sizes = {samples.size for samples in tracks.values()}
        hop = max(1, round(sample_rate * grid.hop_sec))
        win = max(hop, round(sample_rate * grid.win_sec))
        self._shares = len(sizes) == 1 and _frame_count(min(sizes), hop, win) <= FRAME_CHUNK
        self._envelopes: dict[str, np.ndarray] = {}
        self._bands: dict[tuple[str, int], TrackFrames] = {}

    def pair(self, victim_id: str, peer_id: str, lag_ms: float | None) -> SharedFrames | None:
        if not self._shares:
            return None
        return SharedFrames(
            self._envelope(victim_id),
            self._envelope(peer_id),
            self._band_frames(victim_id, 0),
            self._band_frames(peer_id, _lag_in_samples(lag_ms, self._sample_rate)),
        )

    def _envelope(self, track_id: str) -> np.ndarray:
        if track_id not in self._envelopes:
            self._envelopes[track_id], _ = normalized_frame_envelope(
                self._tracks[track_id],
                self._sample_rate,
                self._profiles[track_id],
                hop_sec=self._grid.hop_sec,
                win_sec=self._grid.win_sec,
            )
        return self._envelopes[track_id]

    def _band_frames(self, track_id: str, lag_samples: int) -> TrackFrames:
        key = (track_id, lag_samples)
        if key not in self._bands:
            samples = self._tracks[track_id]
            shifted = SampleView(samples, -lag_samples, samples.size) if lag_samples else samples
            self._bands[key] = TrackFrames(
                *_band_amplitudes(
                    shifted,
                    self._sample_rate,
                    hop_sec=self._grid.hop_sec,
                    win_sec=self._grid.win_sec,
                )
            )
        return self._bands[key]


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
    return _correlate(vp, pp, _correlation_window(window_frames, n_total))


def _band_correlation_numpy(vp: np.ndarray, pp: np.ndarray, w: int) -> np.ndarray:
    """The reference for ``_debleed_ckernels.band_corr``; ``w`` is the odd window in frames."""
    n_frames = vp.shape[0] - 2 * (w // 2)
    out = np.zeros(n_frames, dtype=np.float64)
    dtype = np.result_type(vp, pp)
    for lo in range(0, n_frames, _CORR_ROWS):
        rows = min(_CORR_ROWS, n_frames - lo)
        v = vp[lo : lo + rows + w - 1]
        p = pp[lo : lo + rows + w - 1]
        shape = (rows, vp.shape[1])
        # The output bytes depend on one add per window frame, k ascending. einsum, matmul,
        # cumsum and np.add.reduce may reorder or fuse.
        mv, mp, num, v_var, p_var = (np.zeros(shape, dtype=dtype) for _ in range(5))
        a, b, prod = (np.empty(shape, dtype=dtype) for _ in range(3))
        for k in range(w):
            mv += v[k : k + rows]
            mp += p[k : k + rows]
        mv /= w
        mp /= w
        for k in range(w):
            np.subtract(v[k : k + rows], mv, out=a)
            np.subtract(p[k : k + rows], mp, out=b)
            num += np.multiply(a, b, out=prod)
            v_var += np.multiply(a, a, out=prod)
            p_var += np.multiply(b, b, out=prod)
        denom = np.sqrt(np.maximum(v_var * p_var, 0.0)) + NUM_GUARD
        corr_fb = np.clip(num / denom, -1.0, 1.0)
        # Weight bands by local peer modulation energy so quiet/noise bands never dilute speech.
        weights = p_var
        w_sum = np.sum(weights, axis=1)
        active = w_sum > NUM_GUARD
        block = out[lo : lo + rows]
        block[active] = np.sum(corr_fb[active] * weights[active], axis=1) / w_sum[active]
    return np.clip(out, -1.0, 1.0)


_correlate = debleed_kernels.select_band_correlation(
    _band_correlation_numpy, debleed_kernels.load_extension()
)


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
    grid: FrameGrid,
    keep_bands: bool,
    chunk_frames: int = FRAME_CHUNK,
    shared: SharedFrames | None = None,
) -> PairFrames:
    """Frame curves for ``(victim, peer)``, computed ``chunk_frames`` frames at a time.

    The peer is read ``lag_ms`` late through a view, so no shifted copy exists. Sub-band
    amplitudes computed here are only ever held for one chunk plus the correlation halo,
    unless ``keep_bands`` asks for the whole matrices. ``shared`` holds features already
    computed on the same ``grid``: both envelopes, the victim's bands and, when given, the
    peer's bands at this lag. A given side's kept bands are a view of those. A pair
    shorter than one window ignores ``shared``: its frame reads zeros past the shorter track,
    which a whole-track feature does not.
    """
    n = min(victim.size, peer.size)
    v_src = head(victim, n)
    p_src = head(peer, n)
    p_aligned = SampleView(p_src, -_lag_in_samples(lag_ms, sample_rate), n)
    hop_sec, win_sec = grid.hop_sec, grid.win_sec
    hop = max(1, round(sample_rate * hop_sec))
    win = max(hop, round(sample_rate * win_sec))
    if n < win:
        shared = None
    if shared is None:
        v_env, p_env = (
            normalized_frame_envelope(
                src,
                sample_rate,
                profile,
                hop_sec=hop_sec,
                win_sec=win_sec,
                chunk_frames=chunk_frames,
            )[0]
            for src, profile in ((v_src, victim_profile), (p_src, peer_profile))
        )
    else:
        v_env, p_env = shared.v_env, shared.p_env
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
    sides = (
        (v_src, None if shared is None else shared.v_bands),
        (p_aligned, None if shared is None else shared.p_bands),
    )
    v_keep = p_keep = None
    if keep_bands:
        v_keep, p_keep = (
            np.empty((n_f, _N_SPEECH_BANDS)) if bands is None else bands.band_amp[:n_f]
            for _, bands in sides
        )
    for c_lo, c_hi in iter_spans(n_f, chunk_frames):
        e_lo, e_hi = max(0, c_lo - halo), min(n_f, c_hi + halo)
        (v_band, vm, vh), (p_band, pm, ph) = (
            _band_amplitudes(
                src,
                sample_rate,
                hop_sec=hop_sec,
                win_sec=win_sec,
                first_frame=e_lo,
                end_frame=e_hi,
            )
            if bands is None
            else bands.rows(e_lo, e_hi)
            for src, bands in sides
        )
        keep = slice(c_lo - e_lo, c_hi - e_lo)
        v_mid[c_lo:c_hi], v_hf[c_lo:c_hi] = vm[keep], vh[keep]
        p_mid[c_lo:c_hi], p_hf[c_lo:c_hi] = pm[keep], ph[keep]
        for kept, rows_read, (_, bands) in zip(
            (v_keep, p_keep), (v_band, p_band), sides, strict=True
        ):
            if kept is not None and bands is None:
                kept[c_lo:c_hi] = rows_read[keep]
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

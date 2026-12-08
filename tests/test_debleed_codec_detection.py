"""Zoom-style codec bleed 10 to 24 dB under the host is found and removed (#5695)."""

from __future__ import annotations

import math

import numpy as np
import pytest
from tests.test_debleed_candidates import (
    ALIGNED_DIR,
    SR,
    _delayed,
    _phase_scramble_codec_copy,
    _room_noise,
)

from podcast_mcp.engines.align import load_mono_window
from podcast_mcp.engines.debleed_hybrid import apply_hybrid_debleed


def _rms(a: np.ndarray) -> float:
    return math.sqrt(float(np.mean(np.asarray(a, dtype=np.float64) ** 2)))


def _turn_taking(bleed_db: float | None) -> dict[str, np.ndarray]:
    """Host talks 0.5-12.5 s, then the guest alone from 12 s; codec bleed of the host."""
    ref = load_mono_window(
        ALIGNED_DIR / "raw" / "reference.wav", start_sec=0.0, duration_sec=14.0, sample_rate=SR
    )
    gst = load_mono_window(
        ALIGNED_DIR / "raw" / "guest.wav", start_sec=0.0, duration_sec=14.0, sample_rate=SR
    )
    n = round(18.0 * SR)
    peer = np.zeros(n, dtype=np.float32)
    guest = np.zeros(n, dtype=np.float32)
    host_utt = ref[round(2.0 * SR) : round(8.0 * SR)]
    guest_utt = gst[round(8.0 * SR) : round(14.0 * SR)]
    peer[round(0.5 * SR) : round(0.5 * SR) + host_utt.size] += host_utt
    peer[round(6.5 * SR) : round(6.5 * SR) + host_utt.size] += host_utt
    guest[round(12.0 * SR) : round(12.0 * SR) + guest_utt.size] += guest_utt
    victim = guest + _room_noise(n, rms=0.0012, seed=103)
    if bleed_db is not None:
        codec = _phase_scramble_codec_copy(peer, SR, rolloff_hz=4500.0, seed=101)
        victim = victim + _delayed(codec, 4.0, bleed_db, SR)
    return {
        "peer": (peer + _room_noise(n, rms=0.0012, seed=102)).astype(np.float32),
        "victim": victim.astype(np.float32),
    }


def _change_db(before: np.ndarray, after: np.ndarray, start: float, stop: float) -> float:
    sl = slice(round(start * SR), round(stop * SR))
    return 20.0 * math.log10(max(_rms(after[sl]), 1e-12) / max(_rms(before[sl]), 1e-12))


@pytest.mark.parametrize("bleed_db", [-24.0, -20.0, -14.0, -10.0])
def test_quiet_codec_bleed_is_found_and_removed(bleed_db: float) -> None:
    """Before #5695 the guest's own turn hid this bleed from the coupling search entirely."""
    tracks = _turn_taking(bleed_db)
    res = apply_hybrid_debleed(tracks, SR)
    coupling = res.couplings[("victim", "peer")]
    assert coupling.coherent
    assert coupling.lag_ms is not None and abs(coupling.lag_ms) <= 10.0

    out = res.tracks["victim"]
    assert _change_db(tracks["victim"], out, 1.0, 11.0) <= -12.0
    # The guest's own turn stays as it was.
    assert abs(_change_db(tracks["victim"], out, 13.0, 17.5)) <= 0.25
    # The host's own track is never touched.
    assert abs(_change_db(tracks["peer"], res.tracks["peer"], 0.0, 18.0)) <= 0.25


def test_noise_floor_ducked_while_the_host_talks_is_not_bleed() -> None:
    """A guest track whose room noise drops whenever the host talks (a ducking app or
    noise gate) moves against the host, not with it; that is not bleed to remove."""
    tracks = _turn_taking(None)
    peer = tracks["peer"].astype(np.float64)
    n = peer.size
    win = round(0.05 * SR)
    env = np.sqrt(np.convolve(peer**2, np.full(win, 1.0 / win), mode="same"))
    duck = np.where(env > 0.01, 0.1, 1.0)
    duck = np.convolve(duck, np.full(win, 1.0 / win), mode="same")
    victim = tracks["victim"].astype(np.float64)
    ducked = victim * np.r_[duck[: round(12.0 * SR)], np.ones(n - round(12.0 * SR))]
    tracks["victim"] = (ducked * 4.0).astype(np.float32)
    res = apply_hybrid_debleed(tracks, SR)
    assert not res.couplings[("victim", "peer")].coherent
    assert abs(_change_db(tracks["victim"], res.tracks["victim"], 0.0, 18.0)) <= 0.25


def test_turn_taking_without_bleed_is_left_alone() -> None:
    tracks = _turn_taking(None)
    res = apply_hybrid_debleed(tracks, SR)
    assert not res.couplings[("victim", "peer")].coherent
    for tid in ("victim", "peer"):
        assert abs(_change_db(tracks[tid], res.tracks[tid], 0.0, 18.0)) <= 0.25

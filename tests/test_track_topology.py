"""Clean, bleed, combined call and duplicate track pairs are told apart (#5693)."""

from __future__ import annotations

import functools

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
from podcast_mcp.engines.level_profile import track_profile
from podcast_mcp.engines.track_topology import PairTopology, classify_pair_topology

_N = round(26.0 * SR)


def _put(dst: np.ndarray, src: np.ndarray, at: float, start: float, stop: float) -> None:
    seg = src[round(start * SR) : round(stop * SR)]
    dst[round(at * SR) : round(at * SR) + seg.size] += seg


@functools.cache
def _voices() -> tuple[np.ndarray, np.ndarray, float]:
    """Host and guest taking turns, and how much louder the host speaks than the guest."""
    ref = load_mono_window(
        ALIGNED_DIR / "raw" / "reference.wav", start_sec=0.0, duration_sec=30.0, sample_rate=SR
    )
    gst = load_mono_window(
        ALIGNED_DIR / "raw" / "guest.wav", start_sec=0.0, duration_sec=30.0, sample_rate=SR
    )
    host = np.zeros(_N, dtype=np.float32)
    guest = np.zeros(_N, dtype=np.float32)
    _put(host, ref, 0.5, 2.0, 8.0)
    _put(guest, gst, 6.8, 8.0, 14.0)
    _put(host, ref, 13.0, 14.0, 20.0)
    _put(guest, gst, 19.3, 2.0, 8.0)
    host_db = track_profile(host + _noise(1), SR).speech_db
    guest_db = track_profile(guest + _noise(2), SR).speech_db
    return host, guest, float(host_db - guest_db)


def _noise(seed: int) -> np.ndarray:
    return _room_noise(_N, rms=0.0012, seed=seed)


def _scene(kind: str, level_db: float = 0.0, *, codec: bool = True) -> dict[str, np.ndarray]:
    """``level_db``: the host's copy in the guest track against the guest's own voice."""
    host, guest, host_over_guest = _voices()
    tracks = {"host": host + _noise(1), "guest": guest + _noise(2)}
    copy = _phase_scramble_codec_copy(host, SR, rolloff_hz=4500.0, seed=101) if codec else host
    gain = level_db - host_over_guest
    if kind == "bleed":
        tracks["guest"] = tracks["guest"] + _delayed(copy, 4.0, gain, SR)
    elif kind == "combined":  # the guest sent the call's mixed audio, with the host in it
        tracks["guest"] = tracks["guest"] + _delayed(copy, 60.0, gain, SR)
    elif kind == "duplicate":  # both files are the same mixdown
        mix = host + guest
        mixed = _phase_scramble_codec_copy(mix, SR, rolloff_hz=4500.0, seed=7) if codec else mix
        tracks = {"host": mix + _noise(1), "guest": _delayed(mixed, 30.0, 0.0, SR) + _noise(2)}
    return {k: v.astype(np.float32) for k, v in tracks.items()}


def _classify(
    tracks: dict[str, np.ndarray], guest_gain_db: float = 0.0
) -> tuple[PairTopology, PairTopology]:
    guest = (tracks["guest"] * 10.0 ** (guest_gain_db / 20.0)).astype(np.float32)
    host = tracks["host"]
    return classify_pair_topology(
        guest,
        host,
        SR,
        track_profile(guest, SR),
        track_profile(host, SR),
        track_id="guest",
        peer_id="host",
    )


@pytest.mark.parametrize("codec", [True, False])
@pytest.mark.parametrize(
    ("kind", "level_db", "guest_kind", "host_kind"),
    [
        ("clean", 0.0, "independent", "independent"),
        ("bleed", -20.0, "bleed", "independent"),
        ("bleed", -12.0, "bleed", "independent"),
        # The issue's edges: the loudest bleed and the quietest combined recording.
        ("bleed", -6.0, "bleed", "independent"),
        ("combined", -3.0, "contains_peer", "independent"),
        ("combined", 0.0, "contains_peer", "independent"),
        ("combined", 6.0, "contains_peer", "independent"),
        ("duplicate", 0.0, "duplicate", "duplicate"),
    ],
)
def test_each_topology_is_recognised(
    kind: str, level_db: float, guest_kind: str, host_kind: str, codec: bool
) -> None:
    guest, host = _classify(_scene(kind, level_db, codec=codec))
    assert (guest.kind, host.kind) == (guest_kind, host_kind), (guest, host)
    assert guest.track_id == "guest" and host.track_id == "host"


def test_combined_recording_reads_near_the_owners_voice_and_bleed_well_under_it() -> None:
    combined, _ = _classify(_scene("combined", 0.0))
    bleed, _ = _classify(_scene("bleed", -12.0))
    assert combined.peer_level_db is not None and bleed.peer_level_db is not None
    assert combined.peer_level_db > bleed.peer_level_db + 8.0
    assert combined.lag_ms is not None and abs(combined.lag_ms - 60.0) <= 10.0
    # The call recording never drops the host: every host word is in it.
    assert combined.uncarried_frac <= 0.05


@pytest.mark.parametrize("kind", ["bleed", "combined", "duplicate"])
def test_recording_gain_moves_nothing(kind: str) -> None:
    """J1: the same recording at -12 and -24 dB classifies and measures the same."""
    tracks = _scene(kind, -12.0 if kind == "bleed" else 0.0)
    base, _ = _classify(tracks)
    for gain in (-12.0, -24.0):
        moved, _ = _classify(tracks, gain)
        assert moved.kind == base.kind
        assert moved.peer_level_db == pytest.approx(base.peer_level_db, abs=0.5)


def test_a_silent_peer_is_unknown_not_independent() -> None:
    tracks = _scene("clean")
    tracks["host"] = _noise(1).astype(np.float32)
    guest, _ = _classify(tracks)
    assert guest.kind == "unknown"
    assert guest.peer_level_db is None

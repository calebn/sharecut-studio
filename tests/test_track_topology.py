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
    """Host and guest taking turns, and how much louder the host talks than the guest."""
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
    # The fixtures hold one phrase each (reference 2-8 s, guest 8-14 s); each speaker says
    # theirs twice.
    _put(host, ref, 13.0, 2.0, 8.0)
    _put(guest, gst, 19.3, 8.0, 14.0)
    return host, guest, _active_level_db(host) - _active_level_db(guest)


def _active_level_db(voice: np.ndarray) -> float:
    """Mean power over the 20 ms frames within 30 dB of the loudest, like an active speech
    level: a yardstick the classifier does not use, so the test cannot agree with itself."""
    x = np.asarray(voice, dtype=np.float64)
    frame = round(0.02 * SR)
    power = np.mean(x[: x.size // frame * frame].reshape(-1, frame) ** 2, axis=1)
    voiced = power[power >= power.max() * 1e-3]
    return float(10.0 * np.log10(np.mean(voiced)))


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


def test_levels_read_against_the_tracks_own_voice() -> None:
    combined, _ = _classify(_scene("combined", 0.0))
    bleed, _ = _classify(_scene("bleed", -12.0))
    assert combined.peer_level_db is not None and bleed.peer_level_db is not None
    assert combined.peer_level_db == pytest.approx(0.0, abs=2.0)
    assert bleed.peer_level_db == pytest.approx(-12.0, abs=2.0)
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


@pytest.mark.parametrize("level_db", [-24.0, -20.0, -15.0])
def test_mutual_bleed_reads_as_bleed_both_ways(level_db: float) -> None:
    """Two mics in one room each pick up the other; the peer's track holding the track's
    own voice must not count as the peer talking."""
    host, guest, host_over_guest = _voices()
    tracks = {
        "host": host + _noise(1) + _delayed(guest, 3.0, level_db + host_over_guest, SR),
        "guest": guest + _noise(2) + _delayed(host, 4.0, level_db - host_over_guest, SR),
    }
    guest_dir, host_dir = _classify({k: v.astype(np.float32) for k, v in tracks.items()})
    for d in (guest_dir, host_dir):
        assert d.kind == "bleed", d
        assert d.peer_level_db == pytest.approx(level_db, abs=3.0)


@pytest.mark.parametrize(("level_db", "kind"), [(-12.0, "bleed"), (0.0, "contains_peer")])
def test_the_louder_speakers_track_can_carry_the_quieter_one(level_db: float, kind: str) -> None:
    host, guest, host_over_guest = _voices()
    tracks = {
        "host": host + _noise(1) + _delayed(guest, 60.0, level_db + host_over_guest, SR),
        "guest": guest + _noise(2),
    }
    _, host_dir = _classify({k: v.astype(np.float32) for k, v in tracks.items()})
    assert host_dir.kind == kind, host_dir
    assert host_dir.peer_level_db == pytest.approx(level_db, abs=2.0)


@pytest.mark.parametrize("silent", ["host", "guest"])
def test_a_silent_track_is_unknown_not_independent(silent: str) -> None:
    tracks = _scene("combined", 0.0)
    tracks[silent] = np.zeros_like(tracks[silent])
    for d in _classify(tracks):
        assert d.kind == "unknown", d
        assert d.peer_level_db is None


@pytest.mark.parametrize("sec", [0.0, 0.01, 0.06, 0.1])
def test_a_window_shorter_than_a_syllable_is_unknown(sec: float) -> None:
    """Whole-track profiles with a tiny analysis window give unknown, never an error."""
    tracks = _scene("combined", 0.0)
    n = round(sec * SR)
    guest, host = tracks["guest"], tracks["host"]
    pair = classify_pair_topology(
        guest[:n], host[:n], SR, track_profile(guest, SR), track_profile(host, SR)
    )
    assert [d.kind for d in pair] == ["unknown", "unknown"], pair


def test_a_peer_with_only_room_noise_is_unknown() -> None:
    tracks = _scene("clean")
    tracks["host"] = _noise(1).astype(np.float32)
    guest, _ = _classify(tracks)
    assert guest.kind == "unknown"
    assert guest.peer_level_db is None


def test_a_host_who_talks_far_more_still_reads_as_the_clean_side() -> None:
    """The combined file holds the host's own words at the host's level; from the host's
    side those must not read as the guest talking."""
    ref = load_mono_window(
        ALIGNED_DIR / "raw" / "reference.wav", start_sec=2.0, duration_sec=6.0, sample_rate=SR
    )
    gst = load_mono_window(
        ALIGNED_DIR / "raw" / "guest.wav", start_sec=8.0, duration_sec=6.0, sample_rate=SR
    )
    host = np.zeros(_N, dtype=np.float32)
    guest = np.zeros(_N, dtype=np.float32)
    for at in (0.5, 6.7, 13.0):
        _put(host, ref, at, 0.0, 6.0)
    _put(guest, gst, 19.3, 0.0, 6.0)
    host_over_guest = _active_level_db(host) - _active_level_db(guest)
    for codec in (True, False):
        copy = _phase_scramble_codec_copy(host, SR, rolloff_hz=4500.0, seed=101) if codec else host
        tracks = {
            "host": host + _noise(1),
            "guest": guest + _noise(2) + _delayed(copy, 60.0, -host_over_guest, SR),
        }
        guest_dir, host_dir = _classify({k: v.astype(np.float32) for k, v in tracks.items()})
        assert guest_dir.kind == "contains_peer", guest_dir
        assert host_dir.kind == "independent", host_dir


def test_a_patchy_copy_at_voice_level_is_unknown_not_bleed() -> None:
    """Bleed gets cleaned automatically, so a voice-level copy that misses words is not
    called bleed."""
    tracks = _scene("combined", 0.0, codec=False)
    host, _, host_over_guest = _voices()
    copy = _delayed(host, 60.0, -host_over_guest, SR)
    # Drop a quarter of the copy in 200 ms blocks, as a failing call connection would.
    block = round(0.2 * SR)
    keep = np.repeat(np.arange(copy.size // block + 1) % 4 != 1, block)[: copy.size]
    tracks["guest"] = (tracks["guest"] - copy + copy * keep).astype(np.float32)
    guest, _ = _classify(tracks)
    assert guest.uncarried_frac > 0.1
    assert guest.kind == "unknown", guest


def test_a_noise_gated_track_keeps_its_evidence_in_range() -> None:
    tracks = _scene("clean")
    gated = tracks["guest"].copy()
    gated[np.abs(_voices()[1]) < 1e-4] = 0.0
    tracks["guest"] = gated
    guest, _ = _classify(tracks)
    assert guest.peer_level_db is not None and guest.peer_level_db > -80.0


_LONG = round(60.0 * SR)


def _long_call(
    guest_turns: tuple[tuple[float, float], ...],
) -> tuple[np.ndarray, np.ndarray, float]:
    """A minute of conversation: the host's phrase six times, the guest's at ``(at, sec)``."""
    ref = load_mono_window(
        ALIGNED_DIR / "raw" / "reference.wav", start_sec=0.0, duration_sec=30.0, sample_rate=SR
    )
    gst = load_mono_window(
        ALIGNED_DIR / "raw" / "guest.wav", start_sec=0.0, duration_sec=30.0, sample_rate=SR
    )
    host = np.zeros(_LONG, dtype=np.float32)
    guest = np.zeros(_LONG, dtype=np.float32)
    for at in (0.5, 9.0, 17.5, 31.5, 40.0, 48.5):
        _put(host, ref, at, 2.0, 8.0)
    for at, sec in guest_turns:
        _put(guest, gst, at, 8.0, 8.0 + sec)
    return host, guest, _active_level_db(host) - _active_level_db(guest)


def _long_noise(seed: int) -> np.ndarray:
    return _room_noise(_LONG, rms=0.0012, seed=seed)


def _classify_long(guest: np.ndarray, host: np.ndarray) -> tuple[PairTopology, PairTopology]:
    g, h = guest.astype(np.float32), host.astype(np.float32)
    return classify_pair_topology(g, h, SR, track_profile(g, SR), track_profile(h, SR))


@pytest.mark.parametrize(("lag_ms", "codec"), [(30.0, True), (45.0, True), (45.0, False)])
def test_copies_of_one_mix_read_as_duplicates_over_a_long_call(lag_ms: float, codec: bool) -> None:
    """Lags between 20 ms frames and codec level swings do not make a copy look like a voice."""
    host, guest, _ = _long_call(((7.0, 6.0), (25.0, 6.0), (38.0, 2.0), (55.0, 4.5)))
    mix = host + guest
    copy = _phase_scramble_codec_copy(mix, SR, rolloff_hz=4500.0, seed=7) if codec else mix
    a, b = _classify_long(mix + _long_noise(2), _delayed(copy, lag_ms, 0.0, SR) + _long_noise(1))
    assert (a.kind, b.kind) == ("duplicate", "duplicate"), (a, b)


@pytest.mark.parametrize("guest_sec", [1.8, 2.5])
def test_a_guest_who_barely_talks_leaves_the_host_mic_clean(guest_sec: float) -> None:
    """The combined track's owner says a couple of seconds in a minute: still not a duplicate."""
    host, guest, host_over_guest = _long_call(((26.0, guest_sec),))
    copy = _phase_scramble_codec_copy(host, SR, rolloff_hz=3400.0, seed=5)
    combined = guest + _delayed(copy, 130.0, -host_over_guest, SR) + _long_noise(2)
    a, b = _classify_long(combined, host + _long_noise(1))
    assert a.kind == "contains_peer", (a, b)
    assert b.kind in ("independent", "unknown"), (a, b)


@pytest.mark.parametrize("bleed_lag_ms", [4.0, 150.0])
def test_bleed_in_the_mic_beside_a_combined_track_reads_as_bleed(bleed_lag_ms: float) -> None:
    """The clean side's own bleed is found on the peer's words, at the bleed's own lag."""
    host, guest, host_over_guest = _long_call(((7.0, 6.0), (25.0, 6.0), (55.0, 4.5)))
    copy = _phase_scramble_codec_copy(host, SR, rolloff_hz=4500.0, seed=101)
    combined = guest + _delayed(copy, 60.0, -host_over_guest, SR) + _long_noise(2)
    mic = host + _delayed(guest, bleed_lag_ms, -15.0 + host_over_guest, SR) + _long_noise(1)
    a, b = _classify_long(combined, mic)
    assert (a.kind, b.kind) == ("contains_peer", "bleed"), (a, b)
    assert b.lag_ms is not None and abs(b.lag_ms - bleed_lag_ms) <= 20.0, b


@pytest.mark.parametrize("host_copy_lag_ms", [60.0, 80.0])
def test_two_combined_tracks_never_read_as_a_clean_mic(host_copy_lag_ms: float) -> None:
    """Both people sent the call's mix at one balance: each track holds the other's voice.

    One pair of copies lines up at one lag only, so which side reads as the container can
    go either way; neither may be offered as a clean mic or as bleed to remove.
    """
    host, guest, host_over_guest = _long_call(((7.0, 6.0), (25.0, 6.0), (55.0, 4.5)))
    to_guest = _phase_scramble_codec_copy(host, SR, rolloff_hz=4500.0, seed=101)
    to_host = _phase_scramble_codec_copy(guest, SR, rolloff_hz=4500.0, seed=7)
    g = guest + _delayed(to_guest, 60.0, -host_over_guest, SR) + _long_noise(2)
    h = host + _delayed(to_host, host_copy_lag_ms, host_over_guest, SR) + _long_noise(1)
    a, b = _classify_long(g, h)
    kinds = {a.kind, b.kind}
    assert kinds <= {"duplicate", "contains_peer", "unknown"}, (a, b)
    assert kinds & {"duplicate", "contains_peer"}, (a, b)

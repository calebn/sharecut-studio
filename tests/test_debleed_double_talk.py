"""Stage 2 de-bleed keeps the guest's own words when both people talk at once (#5695)."""

from __future__ import annotations

import math

import numpy as np
from tests.test_debleed_candidates import (
    ALIGNED_DIR,
    SR,
    _delayed,
    _phase_scramble_codec_copy,
    _room_noise,
)

from podcast_mcp.engines.align import load_mono_window
from podcast_mcp.engines.debleed_doubletalk import (
    DoubleTalkConfig,
    double_talk_runs,
    protection_floor_gain,
    retention_evidence,
)
from podcast_mcp.engines.debleed_hybrid import apply_hybrid_debleed

HOP = 0.005


def _rms(a: np.ndarray) -> float:
    return math.sqrt(float(np.mean(np.asarray(a, dtype=np.float64) ** 2)))


def _crosstalk_scene(bleed_db: float, *, codec: bool) -> tuple[dict[str, np.ndarray], np.ndarray]:
    """Host talks 0.5-12.5 s; the guest talks over the host from 9 s on, then alone."""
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
    guest[round(9.0 * SR) : round(9.0 * SR) + guest_utt.size] += guest_utt
    source = _phase_scramble_codec_copy(peer, SR, rolloff_hz=4500.0, seed=101) if codec else peer
    bleed = _delayed(source, 4.0, bleed_db, SR)
    clean_guest = guest + _room_noise(n, rms=0.0012, seed=103)
    tracks = {
        "peer": (peer + _room_noise(n, rms=0.0012, seed=102)).astype(np.float32),
        "victim": (clean_guest + bleed).astype(np.float32),
    }
    return tracks, clean_guest


def _overlap_changes_db(out: np.ndarray, clean_guest: np.ndarray) -> list[float]:
    """Output vs the guest's clean voice, per 100 ms, while both talk (9-12.5 s)."""
    changes = []
    step = round(0.1 * SR)
    for start in range(round(9.0 * SR), round(12.5 * SR), step):
        sl = slice(start, start + step)
        if _rms(clean_guest[sl]) > 0.01:
            changes.append(20.0 * math.log10(max(_rms(out[sl]), 1e-12) / _rms(clean_guest[sl])))
    return changes


def _host_turn_drop_db(tracks: dict[str, np.ndarray], out: np.ndarray) -> float:
    sl = slice(round(1.0 * SR), round(8.5 * SR))
    return 20.0 * math.log10(_rms(tracks["victim"][sl]) / max(_rms(out[sl]), 1e-12))


def test_codec_crosstalk_keeps_the_guests_words() -> None:
    """Zoom-style bleed 10 dB down: the guest talking over the host is not pulled down with it."""
    tracks, clean_guest = _crosstalk_scene(-10.0, codec=True)
    out = apply_hybrid_debleed(tracks, SR).tracks["victim"]

    changes = _overlap_changes_db(out, clean_guest)
    assert len(changes) >= 25
    # Before the guard the guest averaged about 9 dB down here, with words 27 dB down.
    assert float(np.mean(changes)) >= -3.5, changes
    assert sum(c < -6.0 for c in changes) <= 2, changes
    # The host's turn alone is still cleaned as before.
    assert _host_turn_drop_db(tracks, out) >= 25.0


def test_linear_crosstalk_keeps_the_guests_words_and_host_cleanup() -> None:
    tracks, clean_guest = _crosstalk_scene(-8.0, codec=False)
    out = apply_hybrid_debleed(tracks, SR).tracks["victim"]

    changes = _overlap_changes_db(out, clean_guest)
    assert float(np.mean(changes)) >= -3.0, changes
    assert min(changes) >= -16.0, changes
    assert _host_turn_drop_db(tracks, out) >= 25.0


def test_short_evidence_blips_do_not_open_the_guard() -> None:
    cfg = DoubleTalkConfig()
    evidence = np.zeros(400)
    evidence[100:110] = 1.0  # 50 ms: a codec flutter, not a word
    assert not double_talk_runs(evidence, HOP, cfg).any()


def test_a_word_opens_the_guard_early_and_holds_through_its_tail() -> None:
    cfg = DoubleTalkConfig()
    evidence = np.zeros(600)
    evidence[200:260] = 1.0  # 300 ms of the guest talking
    runs = double_talk_runs(evidence, HOP, cfg)
    on = np.flatnonzero(runs)
    lead = round(cfg.lead_ms / 1000.0 / HOP)
    hold = round(cfg.hold_ms / 1000.0 / HOP)
    assert on[0] <= 200 - lead + 10
    assert on[-1] >= 260 + hold - 10
    assert not runs[:150].any()


def test_guard_floor_caps_stage_two_at_a_light_duck() -> None:
    cfg = DoubleTalkConfig()
    mask = np.zeros(300, dtype=bool)
    mask[100:200] = True
    floor = protection_floor_gain(mask, HOP, cfg)
    cap = 10.0 ** (-cfg.max_attenuation_db / 20.0)
    # A short attack ramp avoids a click, then the floor sits at the cap.
    attack = round(cfg.floor_attack_ms / 1000.0 / HOP)
    assert floor[100] > 0.3 * cap
    assert floor[100 + 2 * attack] > 0.9 * cap
    assert np.allclose(floor[100 + 5 * attack : 200], cap, rtol=0.01)
    assert floor[:100].max() == 0.0
    # Eases off after the run instead of snapping shut on the next syllable.
    assert 0.0 < floor[210] < cap
    assert floor[-1] < 0.05


def test_retention_votes_only_while_the_peer_talks() -> None:
    cfg = DoubleTalkConfig()
    det = np.zeros(60)
    # Stage 1 cut most frames hard (bleed) and left a few alone (the victim's own voice).
    applied = np.tile([-0.5, -9.0, -9.0], 20)
    peer_on = np.ones(60, dtype=bool)
    peer_on[45:] = False
    votes = retention_evidence(det, applied, peer_on, cfg)
    assert votes[0] > 0.9  # Stage 1 left the frame alone: the victim's own voice
    assert votes[1] < 0.05  # Stage 1 took most of it: bleed
    assert not votes[45:].any()


def test_retention_stays_silent_when_stage_one_left_the_pair_alone() -> None:
    """A skipped or barely cut pair keeps every frame, which says nothing about who talks."""
    cfg = DoubleTalkConfig()
    det = np.zeros(200)
    peer_on = np.ones(200, dtype=bool)
    assert not retention_evidence(det, np.zeros(200), peer_on, cfg).any()
    assert not retention_evidence(det, np.full(200, -2.0), peer_on, cfg).any()
    # Too few peer frames to judge.
    few = np.zeros(200, dtype=bool)
    few[:5] = True
    assert not retention_evidence(det, np.full(200, -9.0), few, cfg).any()


def test_retention_still_votes_when_the_guest_talks_over_most_of_the_peer_turn() -> None:
    """Most peer frames hold the guest's voice; the cut bleed-only tail still shows Stage 1 worked."""
    cfg = DoubleTalkConfig()
    det = np.zeros(100)
    applied = np.full(100, -0.5)
    applied[:30] = -25.0  # bleed-only frames Stage 1 cut hard
    peer_on = np.ones(100, dtype=bool)
    votes = retention_evidence(det, applied, peer_on, cfg)
    assert votes[50] > 0.9
    assert votes[10] < 0.05


def test_stage_two_ignores_retention_on_pairs_stage_one_did_not_cut() -> None:
    """Handing Stage 2 an untouched copy (a skipped pair) must not freeze its cleanup."""
    import dataclasses

    from podcast_mcp.engines.debleed_expander import (
        LagExpanderConfig,
        apply_lag_compensated_expander,
    )

    tracks, _ = _crosstalk_scene(-10.0, codec=True)
    side = {k: v.copy() for k, v in tracks.items()}
    # Disable similarity-based bleed gating so only ``retention_pairs`` decides.
    base = LagExpanderConfig(use_similarity_own_protect=False)
    cfg = dataclasses.replace(
        base,
        double_talk=dataclasses.replace(
            base.double_talk, retention_engage_gain_db=100.0, retention_min_frames=0
        ),
    )

    def drop(pairs: frozenset[tuple[str, str]] | None) -> float:
        res = apply_lag_compensated_expander(
            dict(tracks), SR, sidechain_tracks=side, config=cfg, retention_pairs=pairs
        )
        return _host_turn_drop_db(tracks, res.tracks["victim"])

    assert drop(frozenset()) >= 25.0
    assert drop(None) < 10.0


def test_hybrid_lets_only_the_pair_stage_one_cut_use_retention() -> None:
    tracks, _ = _crosstalk_scene(-10.0, codec=True)
    res = apply_hybrid_debleed(tracks, SR)
    cut = {(r.victim_id, r.peer_id) for r in res.spectral_reports if r.applied}
    assert cut == {("victim", "peer")}

"""Unit, synthetic, and J1 gain-invariance tests for #5695 default V1 + V2 de-bleed refinements."""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
import pytest
from tests.test_debleed_candidates import (
    ALIGNED_DIR,
    LAB_BLEED_DIR,
    SR,
    _delayed,
    _phase_scramble_codec_copy,
    _room_noise,
)

from podcast_mcp.engines.align import load_mono_window
from podcast_mcp.engines.bleed_diagnose import diagnose_bleed_pair
from podcast_mcp.engines.debleed_envelope import downsample_for_coupling
from podcast_mcp.engines.debleed_hybrid import HybridDebleedConfig, apply_hybrid_debleed
from podcast_mcp.engines.debleed_roomtone import (
    OffSpeakerRoomToneConfig,
    OffSpeakerRoomToneSpan,
    WordTiming,
    apply_off_speaker_room_tone_replacement,
)
from podcast_mcp.util.dsp import db_to_amplitude


@dataclass(frozen=True)
class _Replaced:
    tracks: dict[str, np.ndarray]
    spans: tuple[OffSpeakerRoomToneSpan, ...]


def _replace_room_tone(tracks: dict[str, np.ndarray], words: dict, **kwargs) -> _Replaced:
    """Run the in-place replacement on copies, detecting on the untouched ``tracks``."""
    out = {tid: arr.copy() for tid, arr in tracks.items()}
    spans = apply_off_speaker_room_tone_replacement(out, words, SR, raw_tracks=tracks, **kwargs)
    return _Replaced(out, spans)


def _rms(a: np.ndarray) -> float:
    return math.sqrt(float(np.mean(np.asarray(a, dtype=np.float64) ** 2)))


def _load_speech_pair() -> tuple[np.ndarray, np.ndarray]:
    ref_full = load_mono_window(
        ALIGNED_DIR / "raw" / "reference.wav", start_sec=0.0, duration_sec=14.0, sample_rate=SR
    )
    gst_full = load_mono_window(
        ALIGNED_DIR / "raw" / "guest.wav", start_sec=0.0, duration_sec=14.0, sample_rate=SR
    )
    return ref_full[round(2.0 * SR) : round(8.0 * SR)], gst_full[round(8.0 * SR) : round(14.0 * SR)]


def test_default_hybrid_config_uses_promoted_double_talk_tuning() -> None:
    """Default ``HybridDebleedConfig`` carries the promoted #5695 double-talk parameters."""
    cfg = HybridDebleedConfig()
    assert cfg.residual_expander.double_talk.retention_engage_percentile == 20.0
    assert cfg.residual_expander.double_talk.retention_mid_gain_db == -3.5
    assert cfg.residual_expander.double_talk.retention_span_db == 1.5
    assert cfg.remote_expander.double_talk.retention_engage_percentile == 20.0


def test_refined_agc_surge_eliminates_brief_breakthroughs() -> None:
    """Fast ±8 dB Zoom AGC surges (0.45 s and 0.70 s) over -8 dB codec bleed stay suppressed."""
    ref_utt, gst_utt = _load_speech_pair()
    n = round(18.0 * SR)
    peer = np.zeros(n, dtype=np.float32)
    guest = np.zeros(n, dtype=np.float32)
    peer[round(0.5 * SR) : round(0.5 * SR) + ref_utt.size] += ref_utt
    peer[round(6.5 * SR) : round(6.5 * SR) + ref_utt.size] += ref_utt
    guest[round(12.5 * SR) : round(12.5 * SR) + round(5.0 * SR)] += gst_utt[: round(5.0 * SR)]

    codec = _phase_scramble_codec_copy(peer, SR, rolloff_hz=4500.0, seed=101)
    agc = np.full(n, db_to_amplitude(-8.0), dtype=np.float64)
    agc[round(3.0 * SR) : round(3.45 * SR)] = db_to_amplitude(0.0)
    agc[round(7.0 * SR) : round(7.7 * SR)] = db_to_amplitude(0.0)
    tracks = {
        "peer": (peer + _room_noise(n, rms=0.0012, seed=102)).astype(np.float32),
        "victim": (
            guest
            + _room_noise(n, rms=0.0012, seed=103)
            + _delayed((codec * agc).astype(np.float32), 4.0, 0.0, SR)
        ).astype(np.float32),
    }

    out_v1 = apply_hybrid_debleed(tracks, SR).tracks["victim"]
    for label, t0, t1, min_drop_db in (
        ("base", 1.0, 2.8, 22.0),
        ("surge1", 3.0, 3.45, 16.0),
        ("surge2", 7.0, 7.7, 22.0),
    ):
        sl = slice(round(t0 * SR), round(t1 * SR))
        drop_db = 20.0 * math.log10(_rms(tracks["victim"][sl]) / max(_rms(out_v1[sl]), 1e-12))
        assert drop_db >= min_drop_db, f"{label} dropped only {drop_db:.2f} dB"

    solo_sl = slice(round(13.0 * SR), round(17.0 * SR))
    solo_delta = 20.0 * math.log10(
        max(_rms(out_v1[solo_sl]), 1e-12) / max(_rms(tracks["victim"][solo_sl]), 1e-12)
    )
    assert abs(solo_delta) <= 0.5


def test_zero_db_combined_overlap_preserves_host_words_and_cleans_peer() -> None:
    """Promoted default hybrid preserves overlapping host speech on 0 dB combined calls."""
    ref_utt, gst_utt = _load_speech_pair()
    total_n = round(20.0 * SR)
    clean_peer = np.zeros(total_n, dtype=np.float32)
    host_solo = np.zeros(total_n, dtype=np.float32)
    clean_peer[round(0.5 * SR) : round(0.5 * SR) + ref_utt.size] += ref_utt
    clean_peer[round(7.5 * SR) : round(7.5 * SR) + ref_utt.size] += ref_utt
    clean_peer[round(13.5 * SR) : round(13.5 * SR) + ref_utt.size] += ref_utt
    host_solo[round(7.0 * SR) : round(7.0 * SR) + gst_utt.size] += gst_utt

    peer_copy = _delayed(
        _phase_scramble_codec_copy(clean_peer, SR, rolloff_hz=4500.0, seed=111), 3.0, 0.0, SR
    )
    clean_host = (host_solo + _room_noise(total_n, rms=0.0012, seed=113)).astype(np.float32)
    tracks = {
        "combined": (clean_host + peer_copy).astype(np.float32),
        "clean_mic": (clean_peer + _room_noise(total_n, rms=0.0012, seed=112)).astype(np.float32),
    }

    out = apply_hybrid_debleed(tracks, SR).tracks["combined"]
    step = round(0.1 * SR)
    win_indices = [
        s
        for s in range(round(7.5 * SR), round(12.8 * SR), step)
        if _rms(clean_host[s : s + step]) > 0.01
    ]
    deltas = [
        20.0 * math.log10(max(_rms(out[s : s + step]), 1e-12) / _rms(clean_host[s : s + step]))
        for s in win_indices
    ]
    assert float(np.mean(deltas)) >= -4.5
    assert float(np.percentile(deltas, 10)) >= -8.5
    assert float(np.min(deltas)) >= -21.0

    peer_sl = slice(round(1.0 * SR), round(6.0 * SR))
    peer_drop = 20.0 * math.log10(
        _rms(tracks["combined"][peer_sl]) / max(_rms(out[peer_sl]), 1e-12)
    )
    assert peer_drop >= 24.0


def test_refined_quiet_codec_bleed_under_heavy_crosstalk_is_detected_and_removed() -> None:
    """Variant 1 detects -18 dB codec bleed even when guest overlaps >75% of host's turn."""
    ref_utt, gst_utt = _load_speech_pair()
    n = round(18.0 * SR)
    peer = np.zeros(n, dtype=np.float32)
    gst = np.zeros(n, dtype=np.float32)
    peer[round(0.5 * SR) : round(0.5 * SR) + ref_utt.size] += ref_utt
    peer[round(6.5 * SR) : round(6.5 * SR) + ref_utt.size] += ref_utt
    gst[round(3.0 * SR) : round(3.0 * SR) + gst_utt.size] += gst_utt
    gst[round(8.5 * SR) : round(8.5 * SR) + gst_utt.size] += gst_utt

    bleed = _delayed(
        _phase_scramble_codec_copy(peer, SR, rolloff_hz=4500.0, seed=121), 4.0, -18.0, SR
    )
    clean_guest = (gst + _room_noise(n, rms=0.0012, seed=123)).astype(np.float32)
    tracks = {
        "peer": (peer + _room_noise(n, rms=0.0012, seed=122)).astype(np.float32),
        "victim": (clean_guest + bleed).astype(np.float32),
    }

    res = apply_hybrid_debleed(tracks, SR)
    cpl = res.couplings[("victim", "peer")]
    assert cpl.coherent
    assert cpl.envelope_ncc >= 0.55

    sl_peer_only = slice(round(0.7 * SR), round(2.8 * SR))
    drop_db = 20.0 * math.log10(
        _rms(tracks["victim"][sl_peer_only]) / max(_rms(res.tracks["victim"][sl_peer_only]), 1e-12)
    )
    assert drop_db >= 14.0


def test_refined_peer_laughter_suppressed_while_victim_laughter_preserved() -> None:
    """Broadband staccato peer laughter bleed drops cleanly while victim laughter stays intact."""
    ref_utt, gst_utt = _load_speech_pair()
    n = round(18.0 * SR)
    rng = np.random.default_rng(77)
    peer = np.zeros(n, dtype=np.float32)
    peer[round(0.5 * SR) : round(0.5 * SR) + ref_utt.size] += ref_utt
    for k in range(10):
        t_b = 7.5 + k * 0.28
        i0, i1 = round(t_b * SR), round((t_b + 0.13) * SR)
        bp = np.convolve(
            rng.standard_normal(i1 - i0), np.array([0.2, 0.3, -0.3, -0.2]), mode="same"
        )
        peer[i0:i1] += (bp * np.hanning(i1 - i0) * 0.25).astype(np.float32)

    guest = np.zeros(n, dtype=np.float32)
    guest[round(12.0 * SR) : round(12.0 * SR) + round(1.8 * SR)] += gst_utt[: round(1.8 * SR)]
    v_laugh = np.zeros(n, dtype=np.float32)
    for k in range(5):
        t_b = 14.2 + k * 0.28
        i0, i1 = round(t_b * SR), round((t_b + 0.13) * SR)
        v_laugh[i0:i1] += (rng.standard_normal(i1 - i0) * np.hanning(i1 - i0) * 0.08).astype(
            np.float32
        )

    bleed = _delayed(
        _phase_scramble_codec_copy(peer, SR, rolloff_hz=4500.0, seed=131), 4.0, -8.0, SR
    )
    tracks = {
        "peer": (peer + _room_noise(n, rms=0.0012, seed=132)).astype(np.float32),
        "victim": (guest + v_laugh + _room_noise(n, rms=0.0012, seed=133) + bleed).astype(
            np.float32
        ),
    }

    out = apply_hybrid_debleed(tracks, SR).tracks["victim"]
    p_laugh_sl = slice(round(7.5 * SR), round(10.3 * SR))
    v_laugh_sl = slice(round(14.2 * SR), round(15.5 * SR))
    peer_laugh_drop = 20.0 * math.log10(
        _rms(tracks["victim"][p_laugh_sl]) / max(_rms(out[p_laugh_sl]), 1e-12)
    )
    victim_laugh_delta = 20.0 * math.log10(
        max(_rms(out[v_laugh_sl]), 1e-12) / _rms(tracks["victim"][v_laugh_sl])
    )
    assert peer_laugh_drop >= 20.0
    assert abs(victim_laugh_delta) <= 0.25


@pytest.mark.parametrize("gain_db", [-12.0, -24.0])
def test_refined_hybrid_debleed_is_j1_gain_invariant(gain_db: float) -> None:
    """Variant 1 output scales linearly under J1 -12/-24 dB single-mic gain shifts."""
    ref_utt, gst_utt = _load_speech_pair()
    n = round(14.0 * SR)
    peer = np.zeros(n, dtype=np.float32)
    guest = np.zeros(n, dtype=np.float32)
    peer[round(0.5 * SR) : round(0.5 * SR) + ref_utt.size] += ref_utt
    guest[round(7.5 * SR) : round(7.5 * SR) + gst_utt.size] += gst_utt
    tracks_0 = {
        "peer": (peer + _room_noise(n, rms=0.0012, seed=201)).astype(np.float32),
        "victim": (
            guest + _room_noise(n, rms=0.0015, seed=202) + _delayed(peer, 8.0, -10.0, SR)
        ).astype(np.float32),
    }
    scale = float(db_to_amplitude(gain_db))
    tracks_s = {
        "peer": tracks_0["peer"].copy(),
        "victim": (tracks_0["victim"] * scale).astype(np.float32),
    }
    out_0 = apply_hybrid_debleed(tracks_0, SR).tracks["victim"]
    out_s = apply_hybrid_debleed(tracks_s, SR).tracks["victim"]
    expected = out_0 * scale
    diff_rms = _rms(expected - out_s)
    rel_err_db = 20.0 * math.log10(max(diff_rms, 1e-12) / max(_rms(expected), 1e-12))
    assert rel_err_db <= -85.0


@pytest.mark.parametrize("gated_victim", [False, True])
def test_post_asr_room_tone_replacement_safety_fills_and_j1_invariance(
    gated_victim: bool,
) -> None:
    """Variant 2 fills multi-second off-speaker bleed while protecting words, laughs, and gain."""
    ref_utt, gst_utt = _load_speech_pair()
    n = round(16.0 * SR)
    peer = np.zeros(n, dtype=np.float32)
    peer[round(0.5 * SR) : round(0.5 * SR) + ref_utt.size] += ref_utt
    peer[round(6.0 * SR) : round(6.0 * SR) + round(3.0 * SR)] += ref_utt[: round(3.0 * SR)]

    victim_own = np.zeros(n, dtype=np.float32)
    victim_own[round(10.0 * SR) : round(10.0 * SR) + round(4.5 * SR)] += gst_utt[: round(4.5 * SR)]
    # Victim un-transcribed laugh burst during peer's turn (must NEVER be erased!).
    rng = np.random.default_rng(303)
    laugh_i0, laugh_i1 = round(4.3 * SR), round(4.8 * SR)
    victim_own[laugh_i0:laugh_i1] += (
        rng.standard_normal(laugh_i1 - laugh_i0) * np.hanning(laugh_i1 - laugh_i0) * 0.04
    ).astype(np.float32)

    room_bed = _room_noise(round(3.0 * SR), rms=0.0018, seed=304)
    v_floor = (
        np.zeros(n, dtype=np.float32) if gated_victim else _room_noise(n, rms=0.0018, seed=305)
    )
    bleed = _delayed(
        _phase_scramble_codec_copy(peer, SR, rolloff_hz=4500.0, seed=306), 4.0, -10.0, SR
    )
    raw_tracks = {
        "peer": (peer + _room_noise(n, rms=0.0015, seed=307)).astype(np.float32),
        "victim": (victim_own + v_floor + bleed).astype(np.float32),
    }
    words = {
        "peer": [WordTiming(0.6 + 0.4 * k, 0.95 + 0.4 * k) for k in range(20)],
        "victim": [
            WordTiming(1.2, 1.8, suppressed=True),  # bleed-suppressed text must NOT block fill
            WordTiming(10.1, 14.3, suppressed=False),
        ],
    }

    res = _replace_room_tone(
        raw_tracks,
        words,
        room_tone_beds=None if gated_victim else {"victim": room_bed},
        config=OffSpeakerRoomToneConfig(min_span_sec=1.5),
    )
    victim_spans = [s for s in res.spans if s.track_id == "victim"]
    assert victim_spans
    expected_mode = "silence" if gated_victim else "room_tone"
    assert all(s.mode == expected_mode for s in victim_spans)

    out_v = res.tracks["victim"]
    # Interior of replaced off-speaker stretch drops cleanly to digital silence or room floor.
    span0 = victim_spans[0]
    assert span0.end_sec - span0.start_sec >= 1.5
    fill_sl = slice(round((span0.start_sec + 0.08) * SR), round((span0.end_sec - 0.08) * SR))
    if gated_victim:
        assert _rms(out_v[fill_sl]) <= 1e-6
    else:
        assert _rms(out_v[fill_sl]) <= _rms(room_bed) * 1.4

    # Victim's un-transcribed laugh (4.3..4.8s) and recognized own speech (10.1..14.3s) stay intact.
    assert (
        abs(
            20.0
            * math.log10(
                _rms(out_v[laugh_i0:laugh_i1]) / _rms(raw_tracks["victim"][laugh_i0:laugh_i1])
            )
        )
        <= 0.1
    )
    own_sl = slice(round(10.1 * SR), round(14.3 * SR))
    assert abs(20.0 * math.log10(_rms(out_v[own_sl]) / _rms(raw_tracks["victim"][own_sl]))) <= 0.05

    # J1 -24 dB gain invariance on Variant 2 spans & output.
    scale = float(db_to_amplitude(-24.0))
    scaled_tracks = {
        "peer": raw_tracks["peer"].copy(),
        "victim": (raw_tracks["victim"] * scale).astype(np.float32),
    }
    res_s = _replace_room_tone(
        scaled_tracks,
        words,
        room_tone_beds=None if gated_victim else {"victim": (room_bed * scale).astype(np.float32)},
        config=OffSpeakerRoomToneConfig(min_span_sec=1.5),
    )
    assert [(s.start_sec, s.end_sec, s.mode) for s in res_s.spans] == [
        (s.start_sec, s.end_sec, s.mode) for s in res.spans
    ]
    diff_db = 20.0 * math.log10(
        max(_rms((out_v * scale) - res_s.tracks["victim"]), 1e-12) / max(_rms(out_v * scale), 1e-12)
    )
    assert diff_db <= -85.0


def test_refined_avoids_false_double_talk_lock_on_real_lab_bleed_session() -> None:
    """Variant 1 preserves >=10 dB bleed suppression across concatenated lab_bleed speech."""
    clips = [
        ("audra_only_intro-caleb.flac", "audra_only_intro-audra.flac", 2.7),
        ("caleb_direct-caleb.flac", "caleb_direct-audra.flac", 3.0),
        ("audra_lana_overlap-caleb.flac", "audra_lana_overlap-audra.flac", 4.6),
    ]
    v_parts = [
        load_mono_window(LAB_BLEED_DIR / vf, start_sec=0.0, duration_sec=dur, sample_rate=SR)
        for vf, _, dur in clips
    ]
    p_parts = [
        load_mono_window(LAB_BLEED_DIR / pf, start_sec=0.0, duration_sec=dur, sample_rate=SR)
        for _, pf, dur in clips
    ]
    lens = [min(v.size, p.size) for v, p in zip(v_parts, p_parts, strict=True)]
    v_sess = np.concatenate([v[:m] for v, m in zip(v_parts, lens, strict=True)])
    p_sess = np.concatenate([p[:m] for p, m in zip(p_parts, lens, strict=True)])

    res_v1 = apply_hybrid_debleed({"caleb": v_sess, "audra": p_sess}, SR)
    rv, sr8 = downsample_for_coupling(v_sess, SR)
    pv, _ = downsample_for_coupling(res_v1.tracks["caleb"], SR)
    rp, _ = downsample_for_coupling(p_sess, SR)
    diag = diagnose_bleed_pair(
        rv, pv, rp, sample_rate=sr8, victim_track_id="caleb", peer_track_id="audra"
    )
    assert diag.reduction_db is not None and diag.reduction_db >= 10.0
    assert diag.own_speech_preservation_score >= 0.88


def test_post_asr_room_tone_leaves_clean_isolated_and_reverse_mics_untouched() -> None:
    """Isolated tracks and clean mics paired with a combined track keep zero V2 spans."""
    ref_utt, gst_utt = _load_speech_pair()
    n = round(14.0 * SR)
    host = np.zeros(n, dtype=np.float32)
    guest = np.zeros(n, dtype=np.float32)
    host[round(0.5 * SR) : round(0.5 * SR) + ref_utt.size] += ref_utt
    guest[round(7.5 * SR) : round(7.5 * SR) + gst_utt.size] += gst_utt
    isolated = {
        "host": (host + _room_noise(n, rms=0.0018, seed=501)).astype(np.float32),
        "guest": (guest + _room_noise(n, rms=0.0018, seed=502)).astype(np.float32),
    }
    words = {
        "host": [WordTiming(0.6 + 0.4 * k, 0.95 + 0.4 * k) for k in range(14)],
        "guest": [WordTiming(7.6 + 0.4 * k, 7.95 + 0.4 * k) for k in range(14)],
    }
    iso_res = _replace_room_tone(isolated, words, config=OffSpeakerRoomToneConfig(min_span_sec=1.5))
    assert iso_res.spans == ()
    assert np.allclose(iso_res.tracks["host"], isolated["host"])
    assert np.allclose(iso_res.tracks["guest"], isolated["guest"])

    # Clean mic paired with a combined call track keeps clean_mic 100% untouched.
    combined_pair = {
        "clean_mic": isolated["host"],
        "combined": (
            isolated["guest"]
            + _delayed(
                _phase_scramble_codec_copy(host, SR, rolloff_hz=4500.0, seed=503), 3.0, 0.0, SR
            )
        ).astype(np.float32),
    }
    rev_res = _replace_room_tone(
        combined_pair,
        {"clean_mic": words["host"], "combined": words["guest"]},
        config=OffSpeakerRoomToneConfig(min_span_sec=1.5),
    )
    assert all(s.track_id == "combined" for s in rev_res.spans)
    assert np.allclose(rev_res.tracks["clean_mic"], combined_pair["clean_mic"])


def test_post_asr_room_tone_ignores_out_of_media_zero_padding() -> None:
    """Out-of-media zero padding on offset tracks must never become V2 replacement room tone."""
    ref_utt, gst_utt = _load_speech_pair()
    pad_sec = 8.0
    pad_n = round(pad_sec * SR)
    total_n = round(22.0 * SR)
    peer = np.zeros(total_n, dtype=np.float32)
    peer[pad_n + round(0.5 * SR) : pad_n + round(0.5 * SR) + ref_utt.size] += ref_utt
    victim_live = np.zeros(total_n - pad_n, dtype=np.float32)
    victim_live[round(8.0 * SR) : round(8.0 * SR) + round(4.5 * SR)] += gst_utt[: round(4.5 * SR)]
    victim_live = (
        victim_live
        + _room_noise(victim_live.size, rms=0.0020, seed=601)
        + _delayed(
            _phase_scramble_codec_copy(peer[pad_n:], SR, rolloff_hz=4500.0, seed=602),
            4.0,
            -10.0,
            SR,
        )
    ).astype(np.float32)
    victim_padded = np.r_[np.zeros(pad_n, dtype=np.float32), victim_live]
    tracks = {
        "peer": (peer + _room_noise(total_n, rms=0.0015, seed=603)).astype(np.float32),
        "victim": victim_padded,
    }
    words = {
        "peer": [WordTiming(pad_sec + 0.6 + 0.4 * k, pad_sec + 0.95 + 0.4 * k) for k in range(14)],
        "victim": [WordTiming(pad_sec + 8.1, pad_sec + 12.3, suppressed=False)],
    }
    from podcast_mcp.engines.debleed_envelope import resolve_profiles

    live_profs = resolve_profiles({"peer": tracks["peer"], "victim": victim_live}, SR)
    res = _replace_room_tone(
        tracks,
        words,
        profiles=live_profs,
        active_ranges_samples={"peer": (0, total_n), "victim": (pad_n, total_n)},
        config=OffSpeakerRoomToneConfig(min_span_sec=1.5),
    )
    assert np.allclose(res.tracks["victim"][:pad_n], 0.0)
    for span in res.spans:
        assert span.track_id == "victim"
        assert span.start_sec >= pad_sec - 1e-6
        sl = slice(round((span.start_sec + 0.08) * SR), round((span.end_sec - 0.08) * SR))
        assert _rms(res.tracks["victim"][sl]) >= 0.0008

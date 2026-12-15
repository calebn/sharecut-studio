"""Unit, fixture, and J1 gain-invariance tests for #5631 pre-compression de-bleed candidates."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.engines.align import load_mono_window
from podcast_mcp.engines.bleed_diagnose import diagnose_bleed_pair
from podcast_mcp.engines.debleed_envelope import downsample_for_coupling
from podcast_mcp.engines.debleed_expander import apply_lag_compensated_expander
from podcast_mcp.engines.debleed_hybrid import apply_hybrid_debleed
from podcast_mcp.engines.debleed_spectral import apply_spectral_debleed
from podcast_mcp.util.dsp import db_to_amplitude

ROOT = Path(__file__).resolve().parents[1]
ALIGNED_DIR = ROOT / "tests" / "fixtures" / "aligned_dialogue"
AMI_BLEED_DIR = ROOT / "tests" / "fixtures" / "ami_bleed_60s"
LAB_BLEED_DIR = ROOT / "tests" / "fixtures" / "lab_bleed"
SR = 16000


def _room_noise(n: int, *, rms: float = 0.002, seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    raw = rng.standard_normal(n)
    raw = np.convolve(raw, np.array([0.25, 0.5, 0.25]), mode="same")
    cur = max(float(np.sqrt(np.mean(raw * raw))), 1e-12)
    return (raw * (rms / cur)).astype(np.float32)


def _delayed(signal: np.ndarray, delay_ms: float, gain_db: float, sample_rate: int) -> np.ndarray:
    gain = db_to_amplitude(gain_db)
    shift = round((delay_ms / 1000.0) * sample_rate)
    out = np.zeros_like(signal, dtype=np.float32)
    if shift >= 0 and shift < signal.size:
        out[shift:] = signal[: signal.size - shift] * gain
    elif shift < 0 and -shift < signal.size:
        out[:shift] = signal[-shift:] * gain
    return out


def _load_human_turn_pair(
    *, lag_ms: float, bleed_gain_db: float = -10.0, two_way: bool = False, overlap: bool = False
) -> tuple[dict[str, np.ndarray], np.ndarray, np.ndarray | None]:
    """Build realistic human-speech multitrack scene from committed LibriSpeech aligned_dialogue."""
    ref_full = load_mono_window(
        ALIGNED_DIR / "raw" / "reference.wav", start_sec=0.0, duration_sec=20.0, sample_rate=SR
    )
    gst_full = load_mono_window(
        ALIGNED_DIR / "raw" / "guest.wav", start_sec=0.0, duration_sec=20.0, sample_rate=SR
    )
    n = round(18.0 * SR)
    ref_utt = ref_full[round(2.0 * SR) : round(7.5 * SR)]
    gst_utt = gst_full[round(8.0 * SR) : round(13.5 * SR)]

    ref_sig = np.zeros(n, dtype=np.float32)
    gst_sig = np.zeros(n, dtype=np.float32)
    ref_sig[round(0.5 * SR) : round(0.5 * SR) + ref_utt.size] += ref_utt
    gst_sig[round(6.5 * SR) : round(6.5 * SR) + gst_utt.size] += gst_utt
    overlap_mask: np.ndarray | None = None
    if overlap:
        ov0 = round(12.2 * SR)
        k = min(ref_utt.size, gst_utt.size, n - ov0)
        ref_sig[ov0 : ov0 + k] += ref_utt[:k]
        gst_sig[ov0 : ov0 + k] += gst_utt[:k]
        overlap_mask = np.zeros(n, dtype=bool)
        overlap_mask[ov0 : ov0 + k] = True

    ref_room = _room_noise(n, rms=0.0018, seed=11)
    gst_room = _room_noise(n, rms=0.0020, seed=22)
    bleed_r_to_g = _delayed(ref_sig, lag_ms, bleed_gain_db, SR)
    bleed_g_to_r = _delayed(gst_sig, lag_ms, bleed_gain_db - 2.0, SR) if two_way else 0.0

    ref_track = (ref_sig + ref_room + bleed_g_to_r).astype(np.float32)
    gst_track = (gst_sig + gst_room + bleed_r_to_g).astype(np.float32)
    clean_guest = (gst_sig + gst_room).astype(np.float32)
    return {"reference": ref_track, "guest": gst_track}, clean_guest, overlap_mask


def _diagnose_8k(raw_v: np.ndarray, proc_v: np.ndarray, raw_p: np.ndarray, sr: int = SR):
    rv, sr8 = downsample_for_coupling(raw_v, sr)
    pv, _ = downsample_for_coupling(proc_v, sr)
    rp, _ = downsample_for_coupling(raw_p, sr)
    return diagnose_bleed_pair(
        rv, pv, rp, sample_rate=sr8, victim_track_id="guest", peer_track_id="reference"
    )


def test_lag_expander_reduces_remote_high_lag_bleed_without_transcripts() -> None:
    tracks, _, _ = _load_human_turn_pair(lag_ms=95.0, bleed_gain_db=-10.0, two_way=False)
    res = apply_lag_compensated_expander(tracks, SR)
    cpl = res.couplings[("guest", "reference")]
    assert cpl.coherent
    assert cpl.lag_ms is not None and abs(cpl.lag_ms - 95.0) <= 5.0
    diag = _diagnose_8k(tracks["guest"], res.tracks["guest"], tracks["reference"])
    assert diag.reduction_db is not None and diag.reduction_db >= 10.0
    assert diag.dropout_fraction == 0.0
    assert diag.own_speech_preservation_score >= 0.88


def test_spectral_debleed_cancels_simultaneous_crosstalk_and_protects_two_way_own_speech() -> None:
    tracks, clean_guest, overlap_mask = _load_human_turn_pair(
        lag_ms=6.0, bleed_gain_db=-9.0, two_way=True, overlap=True
    )
    assert overlap_mask is not None
    res = apply_spectral_debleed(tracks, SR)
    diag = _diagnose_8k(tracks["guest"], res.tracks["guest"], tracks["reference"])
    assert diag.reduction_db is not None and diag.reduction_db >= 10.0
    assert diag.ncc_after < 0.15
    assert diag.own_speech_preservation_score >= 0.95

    # Ground-truth simultaneous overlap bleed reduction (impossible for pure time-domain gating).
    err_before = tracks["guest"][overlap_mask].astype(np.float64) - clean_guest[
        overlap_mask
    ].astype(np.float64)
    err_after = res.tracks["guest"][overlap_mask].astype(np.float64) - clean_guest[
        overlap_mask
    ].astype(np.float64)
    ov_red_db = 10.0 * math.log10(
        float(np.mean(err_before**2)) / max(float(np.mean(err_after**2)), 1e-12)
    )
    assert ov_red_db >= 6.0


def test_hybrid_debleed_combines_overlap_cancellation_with_residual_cleanup() -> None:
    tracks, clean_guest, overlap_mask = _load_human_turn_pair(
        lag_ms=6.0, bleed_gain_db=-9.0, two_way=True, overlap=True
    )
    assert overlap_mask is not None
    res = apply_hybrid_debleed(tracks, SR)
    assert res.stage2_regime == "spectral_plus_residual_expander"
    diag = _diagnose_8k(tracks["guest"], res.tracks["guest"], tracks["reference"])
    assert diag.reduction_db is not None and diag.reduction_db >= 10.0
    assert diag.ncc_after < 0.15
    assert diag.own_speech_preservation_score >= 0.925

    err_before = tracks["guest"][overlap_mask].astype(np.float64) - clean_guest[
        overlap_mask
    ].astype(np.float64)
    err_after = res.tracks["guest"][overlap_mask].astype(np.float64) - clean_guest[
        overlap_mask
    ].astype(np.float64)
    ov_red_db = 10.0 * math.log10(
        float(np.mean(err_before**2)) / max(float(np.mean(err_after**2)), 1e-12)
    )
    assert ov_red_db >= 4.5


@pytest.mark.parametrize("gain_db", [-12.0, -24.0])
@pytest.mark.parametrize(
    "engine_fn",
    [
        apply_lag_compensated_expander,
        apply_spectral_debleed,
        apply_hybrid_debleed,
    ],
)
def test_all_debleed_candidates_are_j1_gain_invariant(gain_db: float, engine_fn) -> None:
    tracks_0, _, _ = _load_human_turn_pair(lag_ms=4.0, bleed_gain_db=-10.0, two_way=True)
    scale = db_to_amplitude(gain_db)
    tracks_scaled = {
        "reference": tracks_0["reference"].copy(),
        "guest": (tracks_0["guest"] * scale).astype(np.float32),
    }
    out_0 = engine_fn(tracks_0, SR).tracks["guest"]
    out_scaled = engine_fn(tracks_scaled, SR).tracks["guest"]
    expected = out_0 * scale
    diff_rms = float(np.sqrt(np.mean((expected - out_scaled) ** 2)))
    ref_rms = max(float(np.sqrt(np.mean(expected**2))), 1e-12)
    rel_err_db = 20.0 * math.log10(max(diff_rms, 1e-12) / ref_rms)
    assert rel_err_db <= -90.0


def test_uncorrelated_and_silent_tracks_fail_closed_safely() -> None:
    n = 4 * SR
    a = _room_noise(n, rms=0.05, seed=101)
    b = _room_noise(n, rms=0.05, seed=202)
    silent = np.zeros(n, dtype=np.float32)

    exp_res = apply_lag_compensated_expander({"a": a, "b": b}, SR)
    spec_res = apply_spectral_debleed({"a": a, "b": b}, SR)
    assert np.allclose(exp_res.tracks["a"], a)
    assert np.allclose(spec_res.tracks["a"], a)

    for fn in (
        apply_lag_compensated_expander,
        apply_spectral_debleed,
        apply_hybrid_debleed,
    ):
        res = fn({"a": a, "b": silent}, SR)
        assert np.allclose(res.tracks["a"], a)
        assert np.allclose(res.tracks["b"], silent)


def test_committed_ami_bleed_60s_and_lab_bleed_fixtures_improve_cleanly() -> None:
    sr_ami = 16000
    host = load_mono_window(
        AMI_BLEED_DIR / "raw" / "host.wav", start_sec=0.0, duration_sec=60.0, sample_rate=sr_ami
    )
    guest = load_mono_window(
        AMI_BLEED_DIR / "raw" / "guest.wav", start_sec=0.0, duration_sec=60.0, sample_rate=sr_ami
    )
    n = min(host.size, guest.size)
    ami_tracks = {"host": host[:n], "guest": guest[:n]}

    ami_spec = apply_spectral_debleed(ami_tracks, sr_ami)
    ami_diag = _diagnose_8k(
        ami_tracks["host"], ami_spec.tracks["host"], ami_tracks["guest"], sr=sr_ami
    )
    assert ami_diag.reduction_db is not None and ami_diag.reduction_db >= 15.0
    assert ami_diag.ncc_after < 0.15

    # Real Zoom/studio lab_bleed excerpt (audra_only_intro: Audra bleeds into Caleb at ~-130 ms).
    a_lab = load_mono_window(
        LAB_BLEED_DIR / "audra_only_intro-audra.flac",
        start_sec=0.0,
        duration_sec=2.7,
        sample_rate=SR,
    )
    c_lab = load_mono_window(
        LAB_BLEED_DIR / "audra_only_intro-caleb.flac",
        start_sec=0.0,
        duration_sec=2.7,
        sample_rate=SR,
    )
    m = min(a_lab.size, c_lab.size)
    lab_res = apply_hybrid_debleed({"audra": a_lab[:m], "caleb": c_lab[:m]}, SR)
    assert lab_res.couplings[("caleb", "audra")].coherent
    assert lab_res.tracks["caleb"].size == m


def test_mid_episode_speaker_to_headphone_shift_adapts_without_inverted_bleed() -> None:
    """First half: loud full-band speaker bleed (+18 ms, -8 dB); second half: quiet high-passed
    headphone bleed (+5 ms, -22 dB) or clean headphones. Windowed adaptation must clean both
    halves and NEVER inject inverted speaker bleed after headphones are plugged in (#5631).
    """
    ref_full = load_mono_window(
        ALIGNED_DIR / "raw" / "reference.wav", start_sec=0.0, duration_sec=16.0, sample_rate=SR
    )
    gst_full = load_mono_window(
        ALIGNED_DIR / "raw" / "guest.wav", start_sec=0.0, duration_sec=16.0, sample_rate=SR
    )
    ref_utt = ref_full[round(2.0 * SR) : round(8.0 * SR)]
    gst_utt = gst_full[round(8.0 * SR) : round(14.0 * SR)]

    # 48 s timeline: 0..24 s speaker half, 24..48 s headphone half (triggers 24 s windowed blocks).
    half_n = round(24.0 * SR)
    total_n = 2 * half_n
    ref_sig = np.zeros(total_n, dtype=np.float32)
    gst_sig = np.zeros(total_n, dtype=np.float32)
    for base in (0.0, 24.0):
        b = round(base * SR)
        ref_sig[b + round(1.0 * SR) : b + round(1.0 * SR) + ref_utt.size] += ref_utt
        ref_sig[b + round(14.0 * SR) : b + round(14.0 * SR) + ref_utt.size] += ref_utt
        gst_sig[b + round(7.5 * SR) : b + round(7.5 * SR) + gst_utt.size] += gst_utt

    ref_room = _room_noise(total_n, rms=0.0018, seed=71)
    gst_room = _room_noise(total_n, rms=0.0018, seed=72)

    bleed = np.zeros(total_n, dtype=np.float32)
    bleed[:half_n] = _delayed(ref_sig[:half_n], 18.0, -8.0, SR)
    hp_peer = np.diff(ref_sig[half_n:], prepend=0.0).astype(np.float32)
    hp_rms = max(float(np.sqrt(np.mean(hp_peer**2))), 1e-12)
    ref_rms = max(float(np.sqrt(np.mean(ref_sig[half_n:] ** 2))), 1e-12)
    hp_peer = hp_peer * (ref_rms / hp_rms)
    bleed[half_n:] = _delayed(hp_peer, 5.0, -22.0, SR)

    tracks = {
        "reference": (ref_sig + ref_room).astype(np.float32),
        "guest": (gst_sig + gst_room + bleed).astype(np.float32),
    }
    clean_guest = (gst_sig + gst_room).astype(np.float32)

    for fn in (apply_spectral_debleed, apply_hybrid_debleed):
        out = fn(tracks, SR).tracks["guest"]
        d1 = _diagnose_8k(tracks["guest"][:half_n], out[:half_n], tracks["reference"][:half_n])
        assert d1.reduction_db is not None and d1.reduction_db >= 12.0
        assert d1.ncc_after < 0.30
        assert d1.own_speech_preservation_score >= 0.94

        tail_slice = slice(half_n + round(14.0 * SR), half_n + round(20.0 * SR))
        err_before = float(np.mean((tracks["guest"][tail_slice] - clean_guest[tail_slice]) ** 2))
        err_after = float(np.mean((out[tail_slice] - clean_guest[tail_slice]) ** 2))
        assert err_after <= err_before * 0.90

    # Zero-bleed second half (perfect closed-back headphones): ZERO inverted speaker bleed injected!
    bleed_zero_second = bleed.copy()
    bleed_zero_second[half_n:] = 0.0
    tracks_clean_hp = {
        "reference": (ref_sig + ref_room).astype(np.float32),
        "guest": (gst_sig + gst_room + bleed_zero_second).astype(np.float32),
    }
    out_clean_hp = apply_hybrid_debleed(tracks_clean_hp, SR).tracks["guest"]
    late_slice = slice(half_n + round(14.0 * SR), half_n + round(20.0 * SR))
    injected_rms = float(
        np.sqrt(np.mean((out_clean_hp[late_slice] - clean_guest[late_slice]) ** 2))
    )
    room_rms = float(np.sqrt(np.mean(gst_room[late_slice] ** 2)))
    assert injected_rms <= room_rms * 0.25


def _phase_scramble_codec_copy(
    samples: np.ndarray, sample_rate: int, *, rolloff_hz: float = 4800.0, seed: int = 91
) -> np.ndarray:
    """Simulate a lossy codec / speakerphone bleed copy: scrambled phase + HF rolloff."""
    arr = np.asarray(samples, dtype=np.float64).reshape(-1)
    n_fft = 1024
    hop = 256
    window = np.hanning(n_fft + 1)[:-1]
    pad = n_fft // 2
    padded = np.pad(arr, (pad, pad), mode="reflect")
    n_frames = 1 + max(0, (padded.size - n_fft) // hop)
    total = (n_frames - 1) * hop + n_fft
    if total > padded.size:
        padded = np.pad(padded, (0, total - padded.size), mode="constant")
    frames = np.lib.stride_tricks.sliding_window_view(padded, n_fft)[::hop][:n_frames]
    spec = np.fft.rfft(frames * window[None, :], axis=1)
    freqs = np.fft.rfftfreq(n_fft, 1.0 / sample_rate)
    # Smooth low-pass rolloff (typical of lossy speech codec / speakerphone path).
    lp_gain = 1.0 / np.sqrt(1.0 + (freqs / rolloff_hz) ** 4)
    rng = np.random.default_rng(seed)
    # Time-varying phase drift destroys waveform phase coherence while keeping band envelopes.
    phase_drift = np.cumsum(rng.uniform(-0.85, 0.85, size=spec.shape), axis=0)
    spec_out = spec * lp_gain[None, :] * np.exp(1j * phase_drift)
    time_frames = np.fft.irfft(spec_out, n=n_fft, axis=1) * window[None, :]
    win_sq = window * window
    out = np.zeros(total, dtype=np.float64)
    norm = np.zeros(total, dtype=np.float64)
    for i in range(n_frames):
        s = i * hop
        out[s : s + n_fft] += time_frames[i]
        norm[s : s + n_fft] += win_sq
    out[norm > 1e-12] /= norm[norm > 1e-12]
    res = out[pad : pad + arr.size]
    # Preserve broadband RMS of input before caller scales by bleed gain.
    in_rms = max(float(np.sqrt(np.mean(arr * arr))), 1e-12)
    out_rms = max(float(np.sqrt(np.mean(res * res))), 1e-12)
    return (res * (in_rms / out_rms)).astype(np.float32)


def test_agc_pumped_phase_scrambled_bleed_has_no_gate_breakthroughs() -> None:
    """Mid-utterance ±6 dB Zoom AGC pumping on phase-scrambled bleed must never pop open (#5631)."""
    ref_full = load_mono_window(
        ALIGNED_DIR / "raw" / "reference.wav", start_sec=0.0, duration_sec=14.0, sample_rate=SR
    )
    gst_full = load_mono_window(
        ALIGNED_DIR / "raw" / "guest.wav", start_sec=0.0, duration_sec=14.0, sample_rate=SR
    )
    ref_utt = ref_full[round(2.0 * SR) : round(8.0 * SR)]
    gst_utt = gst_full[round(8.0 * SR) : round(14.0 * SR)]

    total_n = round(18.0 * SR)
    peer_sig = np.zeros(total_n, dtype=np.float32)
    victim_sig = np.zeros(total_n, dtype=np.float32)
    # Peer speaks 0.5..6.5 s and 6.5..12.5 s (12 s continuous speech); victim solo speaks 12.5..18 s.
    peer_sig[round(0.5 * SR) : round(0.5 * SR) + ref_utt.size] += ref_utt
    peer_sig[round(6.5 * SR) : round(6.5 * SR) + ref_utt.size] += ref_utt
    victim_sig[round(12.0 * SR) : round(12.0 * SR) + gst_utt.size] += gst_utt

    codec_bleed = _phase_scramble_codec_copy(peer_sig, SR, rolloff_hz=4500.0, seed=101)
    # Pump AGC gain +6 dB during t=4..9 s right in the middle of peer speech!
    agc_env = np.full(total_n, db_to_amplitude(-6.0), dtype=np.float64)
    agc_env[round(4.0 * SR) : round(9.0 * SR)] = db_to_amplitude(0.0)
    bleed = _delayed((codec_bleed * agc_env).astype(np.float32), 4.0, 0.0, SR)

    p_room = _room_noise(total_n, rms=0.0012, seed=102)
    v_room = _room_noise(total_n, rms=0.0012, seed=103)
    tracks = {
        "peer": (peer_sig + p_room).astype(np.float32),
        "victim": (victim_sig + v_room + bleed).astype(np.float32),
    }

    res = apply_hybrid_debleed(tracks, SR)
    v_out = res.tracks["victim"]
    p_out = res.tracks["peer"]

    # Every 1 s sub-window across the +6 dB AGC-pumped region (t=4..9 s) stays strongly suppressed
    # with zero gate breakthroughs!
    for sec in range(4, 9):
        sl = slice(round(sec * SR), round((sec + 1) * SR))
        raw_rms = float(np.sqrt(np.mean(tracks["victim"][sl].astype(np.float64) ** 2)))
        out_rms = float(np.sqrt(np.mean(v_out[sl].astype(np.float64) ** 2)))
        if raw_rms > 0.008:
            drop_db = 20.0 * math.log10(raw_rms / max(out_rms, 1e-12))
            assert drop_db >= 14.0, f"AGC breakthrough at t={sec}s: only {drop_db:.1f} dB drop"

    # Victim's own solo speech (13.0..17.5 s, clear of peer's 12.5 s tail) stays untouched.
    solo_sl = slice(round(13.0 * SR), round(17.5 * SR))
    solo_raw = float(np.sqrt(np.mean(tracks["victim"][solo_sl].astype(np.float64) ** 2)))
    solo_out = float(np.sqrt(np.mean(v_out[solo_sl].astype(np.float64) ** 2)))
    assert abs(20.0 * math.log10(max(solo_out, 1e-12) / max(solo_raw, 1e-12))) <= 0.5

    # Clean peer track must NEVER be attenuated.
    peer_raw = float(np.sqrt(np.mean(tracks["peer"].astype(np.float64) ** 2)))
    peer_out = float(np.sqrt(np.mean(p_out.astype(np.float64) ** 2)))
    assert abs(20.0 * math.log10(max(peer_out, 1e-12) / max(peer_raw, 1e-12))) <= 0.25


def test_zero_db_combined_call_and_clean_local_mic_symmetry_guard() -> None:
    """0 dB combined call + clean local mic suppresses peer on combined only, never clean mic (#5631)."""
    ref_full = load_mono_window(
        ALIGNED_DIR / "raw" / "reference.wav", start_sec=0.0, duration_sec=14.0, sample_rate=SR
    )
    gst_full = load_mono_window(
        ALIGNED_DIR / "raw" / "guest.wav", start_sec=0.0, duration_sec=14.0, sample_rate=SR
    )
    peer_utt = ref_full[round(2.0 * SR) : round(8.0 * SR)]
    host_utt = gst_full[round(8.0 * SR) : round(14.0 * SR)]

    total_n = round(20.0 * SR)
    clean_peer = np.zeros(total_n, dtype=np.float32)
    host_solo = np.zeros(total_n, dtype=np.float32)
    clean_peer[round(0.5 * SR) : round(0.5 * SR) + peer_utt.size] += peer_utt
    clean_peer[round(13.0 * SR) : round(13.0 * SR) + peer_utt.size] += peer_utt
    host_solo[round(7.0 * SR) : round(7.0 * SR) + host_utt.size] += host_utt

    # Combined call carries 0 dB normalized codec-scrambled peer copy (+3 ms lag) + host's own voice.
    peer_copy = _delayed(
        _phase_scramble_codec_copy(clean_peer, SR, rolloff_hz=4500.0, seed=111), 3.0, 0.0, SR
    )
    p_room = _room_noise(total_n, rms=0.0012, seed=112)
    c_room = _room_noise(total_n, rms=0.0012, seed=113)
    tracks = {
        "combined": (host_solo + peer_copy + c_room).astype(np.float32),
        "clean_mic": (clean_peer + p_room).astype(np.float32),
    }

    res = apply_hybrid_debleed(tracks, SR)
    comb_out = res.tracks["combined"]
    clean_out = res.tracks["clean_mic"]

    # 1) Clean local mic MUST stay completely untouched (symmetry guard!).
    clean_diff = float(np.max(np.abs(clean_out - tracks["clean_mic"])))
    assert clean_diff <= 1e-4, f"clean local mic was modified: max_abs={clean_diff}"

    # 2) Peer's 0 dB copy inside combined track is strongly suppressed during peer-only turns.
    for t0, t1 in ((1.0, 6.0), (13.5, 18.5)):
        sl = slice(round(t0 * SR), round(t1 * SR))
        raw_rms = float(np.sqrt(np.mean(tracks["combined"][sl].astype(np.float64) ** 2)))
        out_rms = float(np.sqrt(np.mean(comb_out[sl].astype(np.float64) ** 2)))
        drop_db = 20.0 * math.log10(raw_rms / max(out_rms, 1e-12))
        assert drop_db >= 18.0, (
            f"combined peer copy under-suppressed ({t0}-{t1}s): {drop_db:.1f} dB"
        )

    # 3) Host's own solo speech inside combined track stays intact.
    host_sl = slice(round(7.5 * SR), round(12.5 * SR))
    host_raw = float(np.sqrt(np.mean(tracks["combined"][host_sl].astype(np.float64) ** 2)))
    host_out = float(np.sqrt(np.mean(comb_out[host_sl].astype(np.float64) ** 2)))
    assert abs(20.0 * math.log10(max(host_out, 1e-12) / max(host_raw, 1e-12))) <= 0.5

    # 4) J1 -12/-24 dB single-mic gain invariance on combined-call + power-domain path.
    for gain_db in (-12.0, -24.0):
        scale = float(db_to_amplitude(gain_db))
        scaled_tracks = {
            "combined": (tracks["combined"] * scale).astype(np.float32),
            "clean_mic": tracks["clean_mic"].copy(),
        }
        scaled_out = apply_hybrid_debleed(scaled_tracks, SR).tracks["combined"]
        max_abs = float(
            np.max(np.abs(comb_out.astype(np.float64) - scaled_out.astype(np.float64) / scale))
        )
        diff_db = 20.0 * math.log10(max(max_abs, 1e-12))
        assert diff_db <= -80.0, (
            f"J1 combined-call invariance drift at {gain_db} dB: {diff_db:.1f} dB"
        )

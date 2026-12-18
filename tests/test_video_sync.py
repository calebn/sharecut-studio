"""Deterministic unit and DSP tests for the VID-06 multi-method camera sync engine."""

from __future__ import annotations

import math

import numpy as np
import pytest

from podcast_mcp.engines.video_sync import (
    DEFAULT_MAX_OFFSET_SEC,
    DEFAULT_STEP_THRESHOLD_SEC,
    MAX_LINEAR_DRIFT_PPM,
    SYNC_CONFIDENCE_GATE,
    AudioSyncEvidence,
    CameraSyncMeasurement,
    ClapFlashEvidence,
    LedgerAnchor,
    SyncStep,
    TimecodeInfo,
    confirm_manual_sync,
    detect_audio_clap_peaks,
    detect_brightness_flash_peaks,
    estimate_drift_and_steps,
    map_media_to_lead_sec,
    measure_camera_sync,
    parse_smpte_timecode,
    sync_from_audio_gcc_phat,
    sync_from_clap_or_flash,
    sync_from_ledger,
    sync_from_timecode,
)
from podcast_mcp.util.coded_error import CodedValueError


def _speech_like_signal(n_samples: int, sample_rate: int, seed: int) -> np.ndarray:
    """Generate deterministic bandlimited (100-4000 Hz) speech-like broadband audio."""
    rng = np.random.default_rng(seed)
    raw = rng.standard_normal(n_samples)
    spec = np.fft.rfft(raw)
    freqs = np.fft.rfftfreq(n_samples, 1.0 / sample_rate)
    spec[(freqs < 100.0) | (freqs > 4000.0)] *= 0.05
    return np.fft.irfft(spec, n=n_samples)


def _pink_noise(n_samples: int, sample_rate: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    raw = rng.standard_normal(n_samples)
    freqs = np.maximum(np.fft.rfftfreq(n_samples, 1.0 / sample_rate), 20.0)
    return np.fft.irfft(np.fft.rfft(raw) / np.sqrt(freqs), n=n_samples)


def _sample_at(signal: np.ndarray, times_sec: np.ndarray, sample_rate: int) -> np.ndarray:
    return np.interp(times_sec * sample_rate, np.arange(signal.size, dtype=np.float64), signal)


def _make_shifted_pair(
    offset_sec: float,
    *,
    duration_sec: float = 10.0,
    sample_rate: int = 16000,
    snr_db: float | None = None,
    seed: int = 42,
    drift_ppm: float = 0.0,
    step: SyncStep | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Synthesize ``(lead_pcm, cam_pcm)`` obeying the VID-06 sign convention."""
    n = round(duration_sec * sample_rate)
    margin_sec = abs(offset_sec) + 3.0
    base = _speech_like_signal(n + round(2.0 * margin_sec * sample_rate), sample_rate, seed)
    t = np.arange(n, dtype=np.float64) / sample_rate
    lead_t = t + margin_sec
    cam_lead_t = t + offset_sec + (drift_ppm * 1e-6) * t
    if step is not None:
        cam_lead_t = cam_lead_t + np.where(t >= step.at_sec, step.delta_sec, 0.0)
    lead = _sample_at(base, lead_t, sample_rate)
    cam = _sample_at(base, cam_lead_t + margin_sec, sample_rate)
    if snr_db is not None:
        rng = np.random.default_rng(seed + 999)
        sig_scale = float(np.sqrt(np.mean(cam * cam)))
        noise_scale = sig_scale * (10.0 ** (-snr_db / 20.0))
        cam = cam + rng.standard_normal(n) * noise_scale
    return lead, cam


def test_sign_convention_map_and_serialization() -> None:
    assert SYNC_CONFIDENCE_GATE == 3.0
    assert DEFAULT_MAX_OFFSET_SEC == 30.0
    assert DEFAULT_STEP_THRESHOLD_SEC == 0.020
    assert MAX_LINEAR_DRIFT_PPM == 1000.0

    late_cam = CameraSyncMeasurement(
        media_id="cam_a",
        lead_source_id="lead_1",
        offset_sec=2.0,
        drift_ppm=50.0,
        steps=(SyncStep(at_sec=10.0, delta_sec=0.05), SyncStep(at_sec=20.0, delta_sec=-0.02)),
        lip_offset_ms=12.5,
        method="ledger",
        confidence=10.0,
        confirmed=False,
        status="synced",
        detail="ok",
    )
    assert late_cam.director_eligible is True
    assert map_media_to_lead_sec(0.0, late_cam) == pytest.approx(2.0)
    assert map_media_to_lead_sec(9.999, late_cam) == pytest.approx(9.999 + 2.0 + 50e-6 * 9.999)
    assert map_media_to_lead_sec(10.0, late_cam) == pytest.approx(10.0 + 2.0 + 50e-6 * 10.0 + 0.05)
    assert map_media_to_lead_sec(25.0, late_cam) == pytest.approx(25.0 + 2.0 + 50e-6 * 25.0 + 0.03)

    early_cam = CameraSyncMeasurement("cam_b", "lead_1", offset_sec=-1.5, status="unsynced")
    assert early_cam.director_eligible is False
    assert map_media_to_lead_sec(1.5, early_cam) == pytest.approx(0.0)
    assert map_media_to_lead_sec(0.0, early_cam) == pytest.approx(-1.5)

    payload = late_cam.to_dict()
    assert payload["media_id"] == "cam_a"
    assert payload["director_eligible"] is True
    assert payload["lip_offset_ms"] == 12.5
    assert payload["steps"] == [
        {"at_sec": 10.0, "delta_sec": 0.05},
        {"at_sec": 20.0, "delta_sec": -0.02},
    ]

    with pytest.raises(CodedValueError) as exc_info:
        map_media_to_lead_sec(float("nan"), late_cam)
    assert exc_info.value.code == "invalid_arguments"


def test_sync_from_ledger_single_drift_step_and_noisy_rejection() -> None:
    assert sync_from_ledger([], media_id="c1", lead_source_id="l1") is None

    single = sync_from_ledger(
        [LedgerAnchor(media_pts_sec=1.0, lead_sec=3.25)],
        media_id="c1",
        lead_source_id="l1",
        lip_offset_ms=8.0,
    )
    assert single is not None
    assert single.method == "ledger"
    assert single.offset_sec == pytest.approx(2.25)
    assert single.drift_ppm == 0.0
    assert single.steps == ()
    assert single.lip_offset_ms == 8.0
    assert single.confidence >= 10.0
    assert single.status == "synced"
    assert single.director_eligible is True

    # Unsorted anchors with +50 ppm linear drift AND a +50 ms step discontinuity at t=20s
    anchors = [
        LedgerAnchor(30.0, 30.0 + 1.0 + 50e-6 * 30.0 + 0.05),
        LedgerAnchor(0.0, 1.0),
        LedgerAnchor(20.0, 20.0 + 1.0 + 50e-6 * 20.0 + 0.05),
        LedgerAnchor(10.0, 10.0 + 1.0 + 50e-6 * 10.0),
    ]
    stepped = sync_from_ledger(anchors, media_id="c1", lead_source_id="l1")
    assert stepped is not None
    assert stepped.status == "synced"
    assert stepped.confidence >= 10.0
    assert stepped.offset_sec == pytest.approx(1.0, abs=1e-6)
    assert stepped.drift_ppm == pytest.approx(50.0, abs=0.1)
    assert len(stepped.steps) == 1
    assert stepped.steps[0].at_sec == pytest.approx(20.0)
    assert stepped.steps[0].delta_sec == pytest.approx(0.05, abs=1e-6)
    for anchor in anchors:
        assert map_media_to_lead_sec(anchor.media_pts_sec, stepped) == pytest.approx(
            anchor.lead_sec, abs=1e-5
        )

    # Moderate ~4 ms jitter stays synced with scaled confidence < 10
    jittery = sync_from_ledger(
        [
            LedgerAnchor(0.0, 2.000),
            LedgerAnchor(10.0, 12.004),
            LedgerAnchor(20.0, 21.996),
            LedgerAnchor(30.0, 32.004),
        ],
        media_id="c1",
        lead_source_id="l1",
    )
    assert jittery is not None
    assert 3.0 <= jittery.confidence < 10.0
    assert jittery.status == "synced"

    # Wildly noisy / inconsistent anchors must drop below gate -> unsynced (no fabricated steps)
    noisy = sync_from_ledger(
        [
            LedgerAnchor(0.0, 2.00),
            LedgerAnchor(10.0, 12.06),
            LedgerAnchor(20.0, 21.93),
            LedgerAnchor(30.0, 32.09),
            LedgerAnchor(40.0, 41.91),
        ],
        media_id="c1",
        lead_source_id="l1",
    )
    assert noisy is not None
    assert noisy.steps == ()
    assert noisy.confidence < SYNC_CONFIDENCE_GATE
    assert noisy.status == "unsynced"
    assert noisy.director_eligible is False

    # Conflicting anchors at identical PTS cannot form a step and fail confidence gate
    same_pts = sync_from_ledger(
        [LedgerAnchor(5.0, 7.0), LedgerAnchor(5.0, 7.08), LedgerAnchor(5.0, 6.94)],
        media_id="c1",
        lead_source_id="l1",
    )
    assert same_pts is not None
    assert same_pts.steps == ()
    assert same_pts.status == "unsynced"

    # Single corrupted leading/trailing anchor is NOT corroborated -> no fake SyncStep
    for corrupt in (
        [LedgerAnchor(0.0, 1.0), LedgerAnchor(10.0, 11.0), LedgerAnchor(20.0, 99.0)],
        [LedgerAnchor(0.0, 99.0), LedgerAnchor(10.0, 11.0), LedgerAnchor(20.0, 21.0)],
    ):
        bad_end = sync_from_ledger(corrupt, media_id="c1", lead_source_id="l1")
        assert bad_end is not None
        assert bad_end.steps == ()
        assert bad_end.status == "unsynced"


@pytest.mark.parametrize("true_offset", [1.2345, -0.7891])
@pytest.mark.parametrize("snr_db", [0.0, -12.0, -24.0])
def test_audio_gcc_phat_subsample_accuracy_and_snr(true_offset: float, snr_db: float) -> None:
    lead, cam = _make_shifted_pair(true_offset, duration_sec=10.0, sample_rate=16000, snr_db=snr_db)
    result = sync_from_audio_gcc_phat(
        lead,
        cam,
        16000,
        media_id="cam_a",
        lead_source_id="lead_1",
        max_offset_sec=5.0,
        lip_offset_ms=-4.0,
    )
    assert result.method == "audio"
    assert result.status == "synced"
    assert result.director_eligible is True
    assert result.confidence >= SYNC_CONFIDENCE_GATE
    assert result.lip_offset_ms == -4.0
    assert abs(result.offset_sec - true_offset) < 0.0005
    assert map_media_to_lead_sec(0.0, result) == pytest.approx(true_offset, abs=0.0005)


def test_audio_gcc_phat_gain_and_polarity_invariance() -> None:
    lead, cam = _make_shifted_pair(0.4567, duration_sec=6.0, sample_rate=16000, snr_db=-6.0)
    base = sync_from_audio_gcc_phat(
        lead, cam, 16000, media_id="c", lead_source_id="l", max_offset_sec=3.0
    )
    for scale in (1e-4, 1e3, -1.0):
        scaled = sync_from_audio_gcc_phat(
            lead, cam * scale, 16000, media_id="c", lead_source_id="l", max_offset_sec=3.0
        )
        assert scaled.status == "synced"
        assert scaled.offset_sec == pytest.approx(base.offset_sec, abs=1e-4)
        assert scaled.confidence == pytest.approx(base.confidence, rel=1e-4)

    # Unequal-length clip (10s lead, 4s b-cam at +6.5s) with default 30s max_offset -> zero wrap aliasing
    sr = 16000
    long_lead = _speech_like_signal(sr * 10, sr, seed=31)
    short_cam = long_lead[round(6.5 * sr) : round(9.5 * sr)].copy()
    unequal = sync_from_audio_gcc_phat(
        long_lead, short_cam, sr, media_id="bcam", lead_source_id="lead"
    )
    assert unequal.status == "synced"
    assert unequal.confidence >= SYNC_CONFIDENCE_GATE
    assert unequal.offset_sec == pytest.approx(6.5, abs=0.0005)


def test_audio_gcc_phat_rejects_uncorrelated_white_pink_silent_and_pure_tone() -> None:
    sr = 16000
    n = sr * 5
    for seed in range(20):
        rng = np.random.default_rng(seed)
        w_lead = rng.standard_normal(n)
        w_cam = rng.standard_normal(n)
        res_w = sync_from_audio_gcc_phat(
            w_lead, w_cam, sr, media_id="c", lead_source_id="l", max_offset_sec=3.0
        )
        assert res_w.confidence < SYNC_CONFIDENCE_GATE
        assert res_w.status == "unsynced"
        assert res_w.director_eligible is False

        p_lead = _pink_noise(n, sr, seed=100 + seed)
        p_cam = _pink_noise(n, sr, seed=200 + seed)
        res_p = sync_from_audio_gcc_phat(
            p_lead, p_cam, sr, media_id="c", lead_source_id="l", max_offset_sec=3.0
        )
        assert res_p.confidence < SYNC_CONFIDENCE_GATE
        assert res_p.status == "unsynced"

    # Silent / constant DC / sub-50ms short clips (incl. 4..16 sample noise) -> unsynced
    rng_short = np.random.default_rng(1)
    for bad_cam in (np.zeros(sr), np.full(sr, 0.25), np.array([1.0])):
        res = sync_from_audio_gcc_phat(
            rng_short.standard_normal(sr), bad_cam, sr, media_id="c", lead_source_id="l"
        )
        assert res.status == "unsynced"
        assert res.confidence == 0.0
    for n_short in (4, 10, 16, 400):
        for seed in range(25):
            r_s = np.random.default_rng(1000 + n_short * 31 + seed)
            short_res = sync_from_audio_gcc_phat(
                r_s.standard_normal(n_short),
                r_s.standard_normal(n_short),
                sr,
                media_id="c",
                lead_source_id="l",
            )
            assert short_res.status == "unsynced"
            assert short_res.confidence == 0.0

    # Tapered & untapered periodic tones, disjoint-frequency tones, and >4.5 kHz noise -> unsynced
    t = np.arange(sr * 3, dtype=np.float64) / sr
    taper = np.hanning(sr * 3)
    tone_lead = np.sin(2.0 * math.pi * 440.0 * t) * taper
    tone_cam = np.sin(2.0 * math.pi * 440.0 * (t + 0.123)) * taper
    res_tone = sync_from_audio_gcc_phat(
        tone_lead, tone_cam, sr, media_id="c", lead_source_id="l", max_offset_sec=1.0
    )
    assert res_tone.status == "unsynced"
    assert res_tone.confidence < SYNC_CONFIDENCE_GATE

    disjoint_res = sync_from_audio_gcc_phat(
        np.sin(2.0 * math.pi * 440.0 * t),
        np.sin(2.0 * math.pi * 1000.0 * t),
        sr,
        media_id="c",
        lead_source_id="l",
        max_offset_sec=1.0,
    )
    assert disjoint_res.status == "unsynced"
    assert disjoint_res.confidence < SYNC_CONFIDENCE_GATE

    # High-frequency-only uncorrelated hiss (>4.5 kHz) and 6 kHz tone -> unsynced
    hf_rng = np.random.default_rng(91)
    freqs_hf = np.fft.rfftfreq(sr * 3, 1.0 / sr)
    hf_a = np.fft.irfft(
        np.where(freqs_hf >= 4500.0, np.fft.rfft(hf_rng.standard_normal(sr * 3)), 0.0)
    )
    hf_b = np.fft.irfft(
        np.where(freqs_hf >= 4500.0, np.fft.rfft(hf_rng.standard_normal(sr * 3)), 0.0)
    )
    res_hf = sync_from_audio_gcc_phat(
        hf_a, hf_b, sr, media_id="c", lead_source_id="l", max_offset_sec=1.0
    )
    assert res_hf.status == "unsynced"
    assert res_hf.confidence < SYNC_CONFIDENCE_GATE
    res_6k = sync_from_audio_gcc_phat(
        np.sin(2.0 * math.pi * 6000.0 * t),
        np.sin(2.0 * math.pi * 6000.0 * (t + 0.05)),
        sr,
        media_id="c",
        lead_source_id="l",
        max_offset_sec=1.0,
    )
    assert res_6k.status == "unsynced"
    assert res_6k.confidence < SYNC_CONFIDENCE_GATE


def test_audio_drift_and_step_estimation() -> None:
    sr = 16000
    # 1. Linear drift (+75 ppm over 60 s)
    lead_d, cam_d = _make_shifted_pair(
        0.65, duration_sec=60.0, sample_rate=sr, drift_ppm=75.0, seed=11
    )
    res_d = sync_from_audio_gcc_phat(
        lead_d,
        cam_d,
        sr,
        media_id="cam_drift",
        lead_source_id="lead_1",
        max_offset_sec=5.0,
        estimate_drift=True,
    )
    assert res_d.status == "synced"
    assert res_d.steps == ()
    assert abs(res_d.offset_sec - 0.65) < 0.001
    assert abs(res_d.drift_ppm - 75.0) < 6.0

    # 2. Negative drift (-120 ppm over 60 s)
    lead_n, cam_n = _make_shifted_pair(
        -0.40, duration_sec=60.0, sample_rate=sr, drift_ppm=-120.0, seed=12
    )
    off_n, ppm_n, steps_n = estimate_drift_and_steps(lead_n, cam_n, sr, initial_offset_sec=-0.40)
    assert steps_n == ()
    assert abs(off_n - (-0.40)) < 0.001
    assert abs(ppm_n - (-120.0)) < 6.0

    # 3. Mid-clip step jump (+65 ms at t=30 s) recovered end-to-end
    lead_s, cam_s = _make_shifted_pair(
        0.65,
        duration_sec=60.0,
        sample_rate=sr,
        step=SyncStep(at_sec=30.0, delta_sec=0.065),
        seed=13,
    )
    res_s = sync_from_audio_gcc_phat(
        lead_s,
        cam_s,
        sr,
        media_id="cam_step",
        lead_source_id="lead_1",
        max_offset_sec=5.0,
        estimate_drift=True,
    )
    assert res_s.status == "synced"
    assert abs(res_s.offset_sec - 0.65) < 0.001
    assert abs(res_s.drift_ppm) < 5.0
    assert len(res_s.steps) == 1
    assert res_s.steps[0].at_sec == pytest.approx(30.0, abs=0.5)
    assert res_s.steps[0].delta_sec == pytest.approx(0.065, abs=0.001)

    # 4. High drift (±200 ppm) at 48 kHz (bandlimited PHAT avoids HF phase cancellation)
    for drift_48 in (200.0, -200.0):
        l48, c48 = _make_shifted_pair(
            0.65, duration_sec=60.0, sample_rate=48000, drift_ppm=drift_48, seed=19
        )
        res_48 = sync_from_audio_gcc_phat(
            l48,
            c48,
            48000,
            media_id="cam_48k",
            lead_source_id="lead_1",
            max_offset_sec=5.0,
            estimate_drift=True,
        )
        assert res_48.status == "synced"
        assert res_48.steps == ()
        assert abs(res_48.offset_sec - 0.65) < 0.002
        assert abs(res_48.drift_ppm - drift_48) < 10.0

    # 5. Negative-offset (-22s) mid-overlap step (+65ms at t=41s) & ±15s step stability
    l_neg, c_neg = _make_shifted_pair(
        -22.0, duration_sec=60.0, sample_rate=sr, step=SyncStep(41.0, 0.065), seed=29
    )
    res_neg = sync_from_audio_gcc_phat(
        l_neg,
        c_neg,
        sr,
        media_id="cam_neg",
        lead_source_id="lead_1",
        max_offset_sec=30.0,
        estimate_drift=True,
    )
    assert res_neg.status == "synced"
    assert abs(res_neg.offset_sec - (-22.0)) < 0.002
    assert abs(res_neg.drift_ppm) < 10.0
    assert len(res_neg.steps) == 1
    assert res_neg.steps[0].delta_sec == pytest.approx(0.065, abs=0.002)

    # 6. Unequal-length cam >> lead (120s cam vs 30s lead at offset=-20s) with +200ppm drift & step
    l_long, c_long = _make_shifted_pair(
        -20.0, duration_sec=120.0, sample_rate=sr, drift_ppm=200.0, seed=41
    )
    res_unequal_d = sync_from_audio_gcc_phat(
        l_long[: sr * 30],
        c_long,
        sr,
        media_id="cam_long",
        lead_source_id="lead_short",
        max_offset_sec=30.0,
        estimate_drift=True,
    )
    assert res_unequal_d.status == "synced"
    assert abs(res_unequal_d.offset_sec - (-20.0)) < 0.002
    assert abs(res_unequal_d.drift_ppm - 200.0) < 12.0

    l_step_l, c_step_l = _make_shifted_pair(
        -20.0, duration_sec=120.0, sample_rate=sr, step=SyncStep(35.0, 0.065), seed=43
    )
    res_unequal_s = sync_from_audio_gcc_phat(
        l_step_l[: sr * 30],
        c_step_l,
        sr,
        media_id="cam_long_step",
        lead_source_id="lead_short",
        max_offset_sec=30.0,
        estimate_drift=True,
    )
    assert res_unequal_s.status == "synced"
    assert abs(res_unequal_s.offset_sec - (-20.0)) < 0.002
    assert len(res_unequal_s.steps) == 1
    assert res_unequal_s.steps[0].delta_sec == pytest.approx(0.065, abs=0.002)

    # 7. Short overlap (< 2 * window_sec) and uncorrelated windows return initial offset cleanly
    short_l, short_c = _make_shifted_pair(0.5, duration_sec=12.0, sample_rate=sr, seed=14)
    assert estimate_drift_and_steps(short_l, short_c, sr, initial_offset_sec=0.5) == (0.5, 0.0, ())
    noise_rng = np.random.default_rng(77)
    assert estimate_drift_and_steps(
        noise_rng.standard_normal(sr * 25),
        noise_rng.standard_normal(sr * 25),
        sr,
        initial_offset_sec=0.0,
    ) == (0.0, 0.0, ())


def test_clap_and_flash_peak_detectors_and_silent_bcam_sync() -> None:
    sr = 16000
    rng = np.random.default_rng(7)
    lead_pcm = rng.standard_normal(sr * 8) * 0.005
    # Insert two sharp claps at t=2.5s and t=5.2s on lead audio
    for t_clap in (2.5, 5.2):
        idx = round(t_clap * sr)
        lead_pcm[idx : idx + 160] += rng.standard_normal(160) * 0.5

    lead_peaks = detect_audio_clap_peaks(lead_pcm, sr)
    assert len(lead_peaks) == 2
    assert lead_peaks[0] == pytest.approx(2.5, abs=0.015)
    assert lead_peaks[1] == pytest.approx(5.2, abs=0.015)

    # Gain invariance on clap detector
    assert detect_audio_clap_peaks(lead_pcm * 1e-4, sr) == lead_peaks
    assert detect_audio_clap_peaks(lead_pcm * 1e3, sr) == lead_peaks
    assert detect_audio_clap_peaks(np.zeros(sr), sr) == ()
    assert detect_audio_clap_peaks([], sr) == ()
    assert detect_audio_clap_peaks(rng.standard_normal(sr * 3), sr) == ()

    # Silent b-cam with ONLY brightness flashes at cam PTS = 1.0s and 3.7s (offset = +1.5s)
    fps = 30.0
    luma = np.full(round(fps * 6), 40.0) + rng.uniform(-0.5, 0.5, round(fps * 6))
    for t_flash in (1.0, 3.7):
        frame = round(t_flash * fps)
        luma[frame] += 180.0
        luma[frame + 1] += 60.0

    flash_peaks = detect_brightness_flash_peaks(luma, fps)
    assert len(flash_peaks) == 2
    assert flash_peaks[0] == pytest.approx(1.0, abs=1.0 / fps)
    assert flash_peaks[1] == pytest.approx(3.7, abs=1.0 / fps)
    assert detect_brightness_flash_peaks(np.linspace(10.0, 50.0, 100), fps) == ()
    assert detect_brightness_flash_peaks([10.0, 20.0], fps) == ()

    silent_bcam = sync_from_clap_or_flash(
        ClapFlashEvidence(lead_audio_peaks_sec=lead_peaks, cam_flash_peaks_sec=flash_peaks),
        media_id="bcam",
        lead_source_id="lead_1",
    )
    assert silent_bcam is not None
    assert silent_bcam.method == "clap"
    assert silent_bcam.status == "synced"
    assert silent_bcam.offset_sec == pytest.approx(1.5, abs=0.025)

    # Combined audio + flash agreement boosts confidence above single-source
    audio_only = sync_from_clap_or_flash(
        ClapFlashEvidence(lead_audio_peaks_sec=(2.0, 5.0), cam_audio_peaks_sec=(1.0, 4.0)),
        media_id="bcam",
        lead_source_id="lead_1",
    )
    combined = sync_from_clap_or_flash(
        ClapFlashEvidence(
            lead_audio_peaks_sec=(2.0, 5.0),
            cam_audio_peaks_sec=(1.0, 4.0),
            cam_flash_peaks_sec=(1.005, 4.002),
        ),
        media_id="bcam",
        lead_source_id="lead_1",
    )
    assert audio_only is not None and combined is not None
    assert combined.status == "synced"
    assert combined.offset_sec == pytest.approx(1.0, abs=0.01)
    assert combined.confidence > audio_only.confidence >= SYNC_CONFIDENCE_GATE

    # Respects max_peaks limit on clap detector
    assert len(detect_audio_clap_peaks(lead_pcm, sr, max_peaks=1)) == 1

    # Single clean pair aligns directly; audio+flash agreement boosts confidence
    single = sync_from_clap_or_flash(
        ClapFlashEvidence(lead_audio_peaks_sec=(4.0,), cam_audio_peaks_sec=(5.25,)),
        media_id="bcam",
        lead_source_id="lead_1",
    )
    assert single is not None
    assert single.status == "synced"
    assert single.offset_sec == pytest.approx(-1.25)

    # Echo / double-peak within 25 ms on the same clap does not create a phantom runner-up tie
    echo_clap = sync_from_clap_or_flash(
        ClapFlashEvidence(lead_audio_peaks_sec=(10.0,), cam_audio_peaks_sec=(8.0, 8.010)),
        media_id="bcam",
        lead_source_id="lead_1",
    )
    assert echo_clap is not None
    assert echo_clap.status == "synced"
    assert echo_clap.offset_sec == pytest.approx(1.995, abs=0.01)

    # Ambiguous multi-peak tie -> unsynced
    ambiguous = sync_from_clap_or_flash(
        ClapFlashEvidence(lead_audio_peaks_sec=(5.0,), cam_audio_peaks_sec=(2.0, 4.0)),
        media_id="bcam",
        lead_source_id="lead_1",
    )
    assert ambiguous is not None
    assert ambiguous.status == "unsynced"
    assert ambiguous.confidence < SYNC_CONFIDENCE_GATE

    # Out-of-range pairs -> unsynced, missing side -> None
    oob = sync_from_clap_or_flash(
        ClapFlashEvidence(lead_audio_peaks_sec=(50.0,), cam_audio_peaks_sec=(1.0,)),
        media_id="bcam",
        lead_source_id="lead_1",
        max_offset_sec=10.0,
    )
    assert oob is not None and oob.status == "unsynced" and oob.confidence == 0.0
    assert (
        sync_from_clap_or_flash(
            ClapFlashEvidence(lead_audio_peaks_sec=(1.0,)), media_id="b", lead_source_id="l"
        )
        is None
    )


def test_smpte_timecode_ndf_df_and_sync_sign() -> None:
    assert parse_smpte_timecode("01:00:00:00", 24.0) == pytest.approx(3600.0)
    assert parse_smpte_timecode("01:00:00:00", 25.0) == pytest.approx(3600.0)
    assert parse_smpte_timecode("01:00:00:00", 30.0) == pytest.approx(3600.0)
    assert parse_smpte_timecode("01:00:00:00", 30000.0 / 1001.0) == pytest.approx(3603.6)

    # Exact 29.97 DF math (drop 2 frames/min except every 10th minute)
    fps_2997 = 30000.0 / 1001.0
    assert parse_smpte_timecode("01:00:00;00", fps_2997) == pytest.approx(3599.9964, abs=1e-7)
    t_before = parse_smpte_timecode("00:00:59;29", fps_2997)
    t_after = parse_smpte_timecode("00:01:00;02", fps_2997)
    assert t_after - t_before == pytest.approx(1001.0 / 30000.0, abs=1e-9)
    assert parse_smpte_timecode("00:10:00;00", fps_2997) > 0.0

    # Exact 59.94 DF math (drop 4 frames/min except every 10th minute)
    fps_5994 = 60000.0 / 1001.0
    t_59_pre = parse_smpte_timecode("00:00:59;59", fps_5994)
    t_59_post = parse_smpte_timecode("00:01:00;04", fps_5994)
    assert t_59_post - t_59_pre == pytest.approx(1001.0 / 60000.0, abs=1e-9)
    assert parse_smpte_timecode("00:10:00;00", fps_5994) > 0.0

    # Explicit drop_frame override
    assert parse_smpte_timecode("01:00:00:00", fps_2997, drop_frame=True) == pytest.approx(
        3599.9964, abs=1e-7
    )
    assert parse_smpte_timecode("01:00:00;00", fps_2997, drop_frame=False) == pytest.approx(3603.6)

    # Sign convention: cam starts at 01:00:02:00 (2s after lead at 01:00:00:00) -> offset = +2.0
    late = sync_from_timecode(
        TimecodeInfo(lead_tc="01:00:00:00", cam_tc="01:00:02:00", fps=30.0),
        media_id="cam_tc",
        lead_source_id="lead_1",
        lip_offset_ms=5.0,
    )
    assert late.method == "timecode"
    assert late.offset_sec == pytest.approx(2.0)
    assert late.status == "synced"
    assert map_media_to_lead_sec(0.0, late) == pytest.approx(2.0)

    early = sync_from_timecode(
        TimecodeInfo(lead_tc="01:00:02:00", cam_tc="01:00:00:00", fps=30.0),
        media_id="cam_tc",
        lead_source_id="lead_1",
        confidence=2.0,
    )
    assert early.offset_sec == pytest.approx(-2.0)
    assert early.status == "unsynced"

    # Invalid SMPTE inputs raise CodedValueError(code="invalid_arguments")
    invalid_cases = [
        ("bad", 30.0, None),
        ("24:00:00:00", 30.0, None),
        ("00:60:00:00", 30.0, None),
        ("00:00:60:00", 30.0, None),
        ("00:00:00:24", 24.0, None),
        ("00:01:00;00", 24.0, None),
        ("00:01:00;00", fps_2997, None),
        ("00:01:00;01", fps_2997, None),
        ("00:01:00;03", fps_5994, None),
        ("01:00:00:00\n", 30.0, None),
    ]
    for bad_tc, bad_fps, df_flag in invalid_cases:
        with pytest.raises(CodedValueError) as exc_info:
            parse_smpte_timecode(bad_tc, bad_fps, drop_frame=df_flag)
        assert exc_info.value.code == "invalid_arguments"


def test_manual_confirmation_and_waterfall_precedence() -> None:
    manual = confirm_manual_sync(
        media_id="cam_m",
        lead_source_id="lead_1",
        offset_sec=-0.75,
        drift_ppm=15.0,
        steps=(SyncStep(20.0, 0.03), SyncStep(10.0, 0.01)),
        lip_offset_ms=-10.0,
        detail="Manual nudge",
    )
    assert manual.method == "manual"
    assert manual.confirmed is True
    assert manual.status == "synced"
    assert manual.director_eligible is True
    assert manual.steps == (SyncStep(10.0, 0.01), SyncStep(20.0, 0.03))
    assert manual.lip_offset_ms == -10.0

    # Prepare fixtures for waterfall precedence: ledger > audio > clap > timecode > manual
    lead_pcm, cam_pcm = _make_shifted_pair(0.85, duration_sec=6.0, sample_rate=16000)
    rng = np.random.default_rng(55)
    noise_audio = AudioSyncEvidence(
        lead_pcm=rng.standard_normal(16000 * 4),
        cam_pcm=rng.standard_normal(16000 * 4),
        sample_rate=16000,
        estimate_drift=False,
    )
    good_audio = AudioSyncEvidence(lead_pcm, cam_pcm, 16000, estimate_drift=False)
    noisy_ledger = [
        LedgerAnchor(0.0, 1.0),
        LedgerAnchor(10.0, 11.08),
        LedgerAnchor(20.0, 20.91),
        LedgerAnchor(30.0, 31.09),
    ]
    good_ledger = [LedgerAnchor(0.0, 3.0)]
    bad_clap = ClapFlashEvidence(lead_audio_peaks_sec=(5.0,), cam_audio_peaks_sec=(1.0, 3.0))
    good_clap = ClapFlashEvidence(lead_audio_peaks_sec=(5.0,), cam_flash_peaks_sec=(3.5,))
    good_tc = TimecodeInfo("01:00:00:00", "01:00:04:00", 30.0)

    # 1. Ledger wins when synced
    r1 = measure_camera_sync(
        media_id="c1",
        lead_source_id="l1",
        ledger_anchors=good_ledger,
        audio=good_audio,
        clap_evidence=good_clap,
        timecode=good_tc,
        manual_offset_sec=9.0,
        lip_offset_ms=6.0,
    )
    assert r1.method == "ledger" and r1.offset_sec == pytest.approx(3.0) and r1.lip_offset_ms == 6.0

    # 2. Failed ledger falls through to synced audio
    r2 = measure_camera_sync(
        media_id="c1",
        lead_source_id="l1",
        ledger_anchors=noisy_ledger,
        audio=good_audio,
        clap_evidence=good_clap,
        timecode=good_tc,
    )
    assert r2.method == "audio" and r2.offset_sec == pytest.approx(0.85, abs=0.001)

    # 3. Failed audio falls through to synced clap/flash
    r3 = measure_camera_sync(
        media_id="c1",
        lead_source_id="l1",
        audio=noise_audio,
        clap_evidence=good_clap,
        timecode=good_tc,
    )
    assert r3.method == "clap" and r3.offset_sec == pytest.approx(1.5)

    # 4. Failed audio + ambiguous clap falls through to timecode
    r4 = measure_camera_sync(
        media_id="c1",
        lead_source_id="l1",
        audio=noise_audio,
        clap_evidence=bad_clap,
        timecode=good_tc,
    )
    assert r4.method == "timecode" and r4.offset_sec == pytest.approx(4.0)

    # 5. All automated methods fail -> manual confirms
    r5 = measure_camera_sync(
        media_id="c1",
        lead_source_id="l1",
        audio=noise_audio,
        clap_evidence=bad_clap,
        timecode=good_tc,
        manual_offset_sec=-2.25,
        confidence_gate=5.0,
        lip_offset_ms=3.5,
    )
    assert r5.method == "manual" and r5.confirmed is True and r5.director_eligible is True
    assert r5.offset_sec == pytest.approx(-2.25) and r5.lip_offset_ms == 3.5

    # 6. All automated methods fail and no manual -> returns best unsynced attempt
    r6 = measure_camera_sync(
        media_id="c1",
        lead_source_id="l1",
        ledger_anchors=noisy_ledger,
        audio=noise_audio,
        clap_evidence=bad_clap,
        lip_offset_ms=7.0,
    )
    assert r6.status == "unsynced" and r6.director_eligible is False and r6.confirmed is False
    assert r6.lip_offset_ms == 7.0
    assert r6.confidence > 0.0

    # 7. No evidence at all -> explicit unsynced
    r7 = measure_camera_sync(media_id="c1", lead_source_id="l1", lip_offset_ms=2.0)
    assert r7.status == "unsynced" and r7.confidence == 0.0 and r7.lip_offset_ms == 2.0


def test_validation_rejects_bad_inputs_with_coded_error() -> None:
    with pytest.raises(CodedValueError) as e1:
        sync_from_ledger([], media_id=" ", lead_source_id="l1")
    assert e1.value.code == "invalid_arguments"

    with pytest.raises(CodedValueError) as e2:
        sync_from_ledger([], media_id="c1", lead_source_id="")
    assert e2.value.code == "invalid_arguments"

    with pytest.raises(CodedValueError) as e3:
        sync_from_audio_gcc_phat(
            np.zeros((2, 10)), np.zeros(10), 16000, media_id="c1", lead_source_id="l1"
        )
    assert e3.value.code == "invalid_arguments"

    with pytest.raises(CodedValueError) as e4:
        sync_from_audio_gcc_phat(
            [0.0, float("inf")], [0.0, 1.0], 16000, media_id="c1", lead_source_id="l1"
        )
    assert e4.value.code == "invalid_arguments"

    with pytest.raises(CodedValueError) as e5:
        sync_from_audio_gcc_phat([0.0, 1.0], [0.0, 1.0], 0, media_id="c1", lead_source_id="l1")
    assert e5.value.code == "invalid_arguments"

    with pytest.raises(CodedValueError) as e6:
        sync_from_audio_gcc_phat(
            [0.0, 1.0], [0.0, 1.0], 16000, media_id="c1", lead_source_id="l1", max_offset_sec=-1.0
        )
    assert e6.value.code == "invalid_arguments"

    with pytest.raises(CodedValueError) as e7:
        sync_from_timecode(
            TimecodeInfo("00:00:00:00", "00:00:01:00", 30.0),
            media_id="c1",
            lead_source_id="l1",
            confidence=-0.5,
        )
    assert e7.value.code == "invalid_arguments"

    with pytest.raises(CodedValueError) as e8:
        detect_audio_clap_peaks([0.0, 1.0], True)
    assert e8.value.code == "invalid_arguments"

    with pytest.raises(CodedValueError) as e9:
        sync_from_ledger([], media_id="c1", lead_source_id="l1", lip_offset_ms=True)
    assert e9.value.code == "invalid_arguments"

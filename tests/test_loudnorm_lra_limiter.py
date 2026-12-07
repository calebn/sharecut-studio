"""Acceptance and unit tests for #5586: loudnorm LRA linear preservation,
dynamic-fallback QC warning, 150 ms limiter release, and unmeasured premix safety limiting.
"""

from __future__ import annotations

import json
import math
import wave
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.mastering import (
    LIMITER_ATTACK_MS,
    LIMITER_OVERSAMPLE,
    LIMITER_RELEASE_MS,
    MAX_LOUDNORM_LRA,
    LoudnormPlan,
    MasterQcLimits,
    MasterResult,
    MasterTarget,
    effective_loudnorm_lra,
    limiter_af,
    master_qc_issues,
)
from podcast_mcp.engines.play_audit import (
    premix_path,
    read_premix_trim_db,
    write_stem_hash,
)
from podcast_mcp.models import Track, save_project
from podcast_mcp.pipeline import steps
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EpisodeService


def _write_mono_wav(path: Path, samples: np.ndarray, sample_rate: int = 48000) -> Path:
    clipped = np.clip(samples, -1.0, 1.0)
    pcm = np.rint(clipped * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as stream:
        stream.setnchannels(1)
        stream.setsampwidth(2)
        stream.setframerate(sample_rate)
        stream.writeframes(pcm.tobytes())
    return path


def _read_mono_wav(path: Path) -> tuple[np.ndarray, int]:
    with wave.open(str(path), "rb") as stream:
        rate = stream.getframerate()
        channels = stream.getnchannels()
        raw = stream.readframes(stream.getnframes())
    data = np.frombuffer(raw, dtype="<i2").astype(np.float64) / 32768.0
    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return data, rate


def _rms_db(samples: np.ndarray) -> float:
    rms = float(np.sqrt(np.mean(samples**2)))
    return 20.0 * math.log10(max(rms, 1e-12))


def _speech_like(n_samples: int, sample_rate: int, rms_db: float) -> np.ndarray:
    t = np.arange(n_samples, dtype=np.float64) / sample_rate
    raw = (
        0.55 * np.sin(2 * np.pi * 220.0 * t)
        + 0.30 * np.sin(2 * np.pi * 440.0 * t + 0.4)
        + 0.15 * np.sin(2 * np.pi * 880.0 * t + 1.1)
    )
    current_rms = float(np.sqrt(np.mean(raw**2)))
    target_rms = 10.0 ** (rms_db / 20.0)
    return raw * (target_rms / current_rms)


@pytest.fixture
def eng() -> FFmpegEngine:
    engine = FFmpegEngine()
    if not engine.check_available()[0]:
        pytest.skip("ffmpeg not available")
    return engine


@pytest.mark.parametrize(
    ("configured_lra", "input_lra", "expected"),
    [
        (11.0, None, 11.0),
        (11.0, float("nan"), 11.0),
        (11.0, float("inf"), 11.0),
        (11.0, 0.0, 11.0),
        (11.0, -3.0, 11.0),
        (11.0, 8.5, 11.0),
        (11.0, 11.0, 11.0),
        (11.0, 15.2, 16.0),
        (11.0, 20.0, 20.0),
        (11.0, 24.0, MAX_LOUDNORM_LRA),
        (25.0, 24.0, 25.0),
    ],
)
def test_effective_loudnorm_lra_cases(
    configured_lra: float, input_lra: float | None, expected: float
) -> None:
    assert effective_loudnorm_lra(configured_lra, input_lra) == expected


@pytest.mark.parametrize(
    ("normalization_type", "plan", "expect_warning"),
    [
        ("dynamic", None, True),
        ("dynamic", "loudnorm", True),
        ("linear", None, False),
        ("linear", "loudnorm", False),
        ("dynamic", "limit", False),
        (None, "limit", False),
    ],
)
def test_master_qc_issues_flags_dynamic_loudnorm_fallback(
    normalization_type: str | None, plan: str | None, expect_warning: bool
) -> None:
    issues = master_qc_issues(
        {"integrated_lufs": -16.0, "true_peak_db": -2.0},
        MasterTarget(),
        MasterQcLimits(),
        None,
        normalization_type=normalization_type,
        plan=plan,
    )
    has_warning = any("dynamic mode" in issue for issue in issues)
    assert has_warning is expect_warning


def test_no_silent_dynamic_pumping_on_natural_multi_guest_lra(
    eng: FFmpegEngine, tmp_path: Path
) -> None:
    """Acceptance Test 1: ~15 LU multi-guest premix stays strictly linear without pause pumping."""
    sr = 48000
    rng = np.random.default_rng(5586)

    def _room_tone(sec: float) -> np.ndarray:
        noise = rng.standard_normal(int(sec * sr))
        noise /= float(np.sqrt(np.mean(noise**2)))
        return noise * (10.0 ** (-48.0 / 20.0))

    # 30 s total: pauses at -48 dBFS, quiet speaker (-35 dBFS), loud speaker/laugh (-19 dBFS)
    # -> ebur128 LRA ~15 LU, integrated ~-22 LUFS, true peak ~-14 dBFS (headroom for linear gain).
    segments = [
        _room_tone(2.5),
        _speech_like(int(10.0 * sr), sr, rms_db=-35.0),
        _room_tone(2.5),  # pause window [12.5 s, 15.0 s]
        _speech_like(int(12.5 * sr), sr, rms_db=-19.0),
        _room_tone(2.5),
    ]
    premix = _write_mono_wav(tmp_path / "premix_15lu.wav", np.concatenate(segments), sr)
    stats = eng.loudnorm_input_stats(premix)
    assert stats is not None
    assert 13.0 <= stats["input_lra"] <= 18.0, f"unexpected fixture LRA: {stats}"

    mastered = tmp_path / "mastered.wav"
    result = eng.master_loudness(
        premix, mastered, integrated_lufs=-16.0, true_peak_db=-1.5, lra=11.0
    )

    assert result.plan == LoudnormPlan(two_pass=True)
    assert result.normalization_type == "linear"
    assert result.limiter is None

    measured = eng.measure_loudness_full(mastered)
    assert measured is not None
    assert measured["integrated_lufs"] == pytest.approx(-16.0, abs=0.5)
    assert measured["true_peak_db"] is not None
    assert measured["true_peak_db"] <= -1.5

    # Verify pause room tone rose by the exact linear gain offset (no +6..+10 dB dynamic pumping).
    in_audio, _ = _read_mono_wav(premix)
    out_audio, _ = _read_mono_wav(mastered)
    p0, p1 = int(13.0 * sr), int(14.5 * sr)
    actual_pause_delta = _rms_db(out_audio[p0:p1]) - _rms_db(in_audio[p0:p1])
    expected_linear_gain = -16.0 - stats["input_i"]
    assert actual_pause_delta == pytest.approx(expected_linear_gain, abs=0.5)


def test_master_loudness_step_writes_dynamic_fallback_warning_to_master_qc(
    minimal_project: Path, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Acceptance Test 2: dynamic fallback logs a warning and is recorded as a QC issue."""
    sr = 48000
    premix_wav = _write_mono_wav(
        tmp_path / "source.wav", _speech_like(int(2.0 * sr), sr, rms_db=-20.0), sr
    )
    ws = ProjectWorkspace.open(minimal_project)
    project = ws.project
    project.tracks.append(Track(id="host", label="Host", role="dialogue"))
    save_project(project)
    premix = premix_path(project)
    premix.parent.mkdir(parents=True, exist_ok=True)
    premix.write_bytes(premix_wav.read_bytes())

    defaults = load_defaults()
    dynamic_stats = {
        "input_i": -22.0,
        "input_tp": -10.0,
        "input_lra": 24.0,
        "input_thresh": -32.0,
        "target_offset": 0.0,
    }

    with (
        patch.object(steps, "ensure_current_premix", return_value=False),
        patch.object(FFmpegEngine, "loudnorm_input_stats", return_value=dynamic_stats),
        patch.object(
            FFmpegEngine,
            "master_loudness",
            side_effect=lambda _src, dst, **_kw: (
                dst.write_bytes(premix_wav.read_bytes()),
                MasterResult(dst, LoudnormPlan(two_pass=True), dynamic_stats, "dynamic", None),
            )[1],
        ),
        patch.object(
            FFmpegEngine,
            "measure_loudness_full",
            return_value={"integrated_lufs": -16.0, "true_peak_db": -2.0, "lra": 12.0},
        ),
    ):
        steps.master_loudness(project, defaults)

    qc_path = project.artifacts_dir() / "master_qc.json"
    qc = json.loads(qc_path.read_text(encoding="utf-8"))
    assert qc["plan"] == "loudnorm"
    assert qc["normalization_type"] == "dynamic"
    assert qc["within_tolerance"] is False
    assert any("dynamic mode" in issue for issue in qc["issues"])

    # Also verify FFmpegEngine.master_loudness emits a warning when two-pass loudnorm falls back.
    eng = FFmpegEngine()
    with (
        patch.object(eng, "loudnorm_input_stats", return_value=dynamic_stats),
        patch.object(
            eng,
            "_render_af",
            return_value='[Parsed_loudnorm_0 @ 0x1]\n{"normalization_type": "dynamic"}\n',
        ),
        caplog.at_level("WARNING", logger="podcast_mcp.engines.ffmpeg"),
    ):
        eng.master_loudness(premix_wav, tmp_path / "warn_master.wav")
    assert "fell back to dynamic mode" in caplog.text


def test_limiter_release_150ms_reduces_low_frequency_harmonic_distortion(
    eng: FFmpegEngine, tmp_path: Path
) -> None:
    """Acceptance Test 3: 150 ms limiter release produces strictly lower low-frequency
    out-of-band modulation/distortion than 50 ms on a 90 Hz + 270 Hz speech-like burst
    requiring 4 dB peak reduction, while holding true peak <= -1.5 dBTP.
    """
    assert LIMITER_RELEASE_MS == 150.0
    sr = 48000
    duration_sec = 1.5
    t = np.arange(int(duration_sec * sr), dtype=np.float64) / sr
    carrier = 0.7 * np.sin(2 * np.pi * 90.0 * t) + 0.3 * np.sin(2 * np.pi * 270.0 * t)
    carrier /= float(np.max(np.abs(carrier)))

    # Speech-like syllable bursts: 20 ms plosive peaks at -2 dBFS (+4 dB over -2 dB limit after
    # +4 dB drive => 4 dB peak reduction) every 100 ms over a sustained 90 Hz + 270 Hz vowel
    # at -8 dBFS (-4 dBFS after +4 dB drive, below the limiter ceiling).
    base_amp = 10.0 ** (-8.0 / 20.0)
    burst_amp = 10.0 ** (-2.0 / 20.0)
    env = np.full_like(t, base_amp)
    tr = int(0.005 * sr)
    for start_ms in range(100, 1400, 100):
        i0 = int(start_ms * sr / 1000)
        i1 = int((start_ms + 20) * sr / 1000)
        env[i0:i1] = burst_amp
        env[i0 - tr : i0] = np.linspace(base_amp, burst_amp, tr)
        env[i1 : i1 + tr] = np.linspace(burst_amp, base_amp, tr)
    signal = carrier * env

    src = _write_mono_wav(tmp_path / "lowfreq_burst.wav", signal, sr)
    out_150 = tmp_path / "limited_150ms.wav"
    out_50 = tmp_path / "limited_50ms.wav"

    drive_db = 4.0
    limit_db = -2.0
    af_150 = limiter_af(drive_db, limit_db, sr)
    limit_linear = 10.0 ** (limit_db / 20.0)
    af_50 = (
        f"volume={drive_db}dB,"
        f"aresample={sr * LIMITER_OVERSAMPLE},"
        f"alimiter=limit={limit_linear:.6f}:attack={LIMITER_ATTACK_MS}:release=50.0"
        ":level=disabled:latency=1,"
        f"aresample={sr}"
    )

    eng._render_af(
        src, out_150, af_150, "-ar", str(sr), "-ac", "1", total_sec=duration_sec, on_progress=None
    )
    eng._render_af(
        src, out_50, af_50, "-ar", str(sr), "-ac", "1", total_sec=duration_sec, on_progress=None
    )

    def _vowel_out_of_band_ratio(path: Path) -> float:
        audio, rate = _read_mono_wav(path)
        ratios: list[float] = []
        for start_ms in range(200, 1200, 100):
            # Pure 90 Hz + 270 Hz vowel tail between consecutive bursts where limiter releases.
            seg = audio[int((start_ms + 26) * rate / 1000) : int((start_ms + 94) * rate / 1000)]
            spec = np.abs(np.fft.rfft(seg * np.hanning(len(seg)))) ** 2
            freqs = np.fft.rfftfreq(len(seg), d=1.0 / rate)
            fundamental_mask = (np.abs(freqs - 90.0) <= 25.0) | (np.abs(freqs - 270.0) <= 25.0)
            oob_mask = (~fundamental_mask) & (freqs >= 10.0)
            ratios.append(
                float(np.sum(spec[oob_mask]) / max(float(np.sum(spec[fundamental_mask])), 1e-18))
            )
        return float(np.mean(ratios))

    thd_150 = _vowel_out_of_band_ratio(out_150)
    thd_50 = _vowel_out_of_band_ratio(out_50)
    assert thd_150 < thd_50, f"expected 150 ms OOB ({thd_150:.6g}) < 50 ms OOB ({thd_50:.6g})"

    measured_150 = eng.measure_loudness_full(out_150)
    assert measured_150 is not None
    assert measured_150["true_peak_db"] is not None
    assert measured_150["true_peak_db"] <= -1.5


def test_unmeasured_premix_safety_limiter_prevents_hard_clipping(
    eng: FFmpegEngine,
    minimal_project: Path,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Acceptance Test 4: when mix_peak_db returns None on hot -2 dBFS tracks (sum +4 dBFS),
    both FFmpegEngine.mix_tracks and steps.mix_with_music apply safety limiting, warn,
    prevent hard clipping, and keep premix trim_db as None so it is not reused.
    """
    sr = 48000
    t = np.arange(sr, dtype=np.float64) / sr
    hot_sine = np.sin(2.0 * np.pi * 440.0 * t) * (10.0 ** (-2.0 / 20.0))
    wav_a = _write_mono_wav(tmp_path / "hot_a.wav", hot_sine, sr)
    wav_b = _write_mono_wav(tmp_path / "hot_b.wav", hot_sine, sr)

    # 1) Direct FFmpegEngine.mix_tracks(..., peak_ceiling_db=-1.0) with mix_peak_db -> None.
    direct_out = tmp_path / "direct_mix.wav"
    with (
        patch.object(eng, "mix_peak_db", return_value=None),
        caplog.at_level("WARNING", logger="podcast_mcp.engines.ffmpeg"),
    ):
        eng.mix_tracks([(wav_a, 0.0), (wav_b, 0.0)], direct_out, peak_ceiling_db=-1.0)

    assert "true peak not measured" in caplog.text
    direct_measured = eng.measure_loudness_full(direct_out)
    assert direct_measured is not None
    assert direct_measured["true_peak_db"] is not None
    assert direct_measured["true_peak_db"] <= -0.9
    direct_samples, _ = _read_mono_wav(direct_out)
    assert float(np.max(np.abs(direct_samples))) < 0.99

    # 2) Pipeline steps.mix_with_music with mix_peak_db -> None on a real workspace.
    ws = ProjectWorkspace.open(minimal_project)
    ep = EpisodeService(ws)
    ep.add_track("host", str(wav_a), role="dialogue")
    ep.add_track("guest", str(wav_b), role="dialogue")
    project = ws.project
    stems_dir = project.artifacts_dir() / "tracks"
    stems_dir.mkdir(parents=True, exist_ok=True)
    host_stem = stems_dir / "host.wav"
    guest_stem = stems_dir / "guest.wav"
    host_stem.write_bytes(wav_a.read_bytes())
    guest_stem.write_bytes(wav_b.read_bytes())
    defaults = load_defaults()
    write_stem_hash(project, "host", defaults=defaults)
    write_stem_hash(project, "guest", defaults=defaults)
    (project.artifacts_dir() / "track_outputs.json").write_text(
        json.dumps({"host": str(host_stem), "guest": str(guest_stem)}),
        encoding="utf-8",
    )

    caplog.clear()
    with (
        patch.object(steps, "ffmpeg", return_value=eng),
        patch.object(eng, "mix_peak_db", return_value=None),
        caplog.at_level("WARNING", logger="podcast_mcp.engines.ffmpeg"),
    ):
        steps.mix_with_music(project, defaults)

    assert "true peak not measured" in caplog.text
    assert read_premix_trim_db(project) is None
    premix = premix_path(project)
    step_measured = eng.measure_loudness_full(premix)
    assert step_measured is not None
    assert step_measured["true_peak_db"] is not None
    assert step_measured["true_peak_db"] <= -0.9
    step_samples, _ = _read_mono_wav(premix)
    assert float(np.max(np.abs(step_samples))) < 0.99

"""Real-FFmpeg acceptance and unit tests for acompressor makeup_db and dynamics calibration."""

from __future__ import annotations

import json
import math
import subprocess
import wave
from pathlib import Path

import numpy as np
import pytest

from ffmpeg_in_process_support import desktop_ffmpeg
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import prosody_profile as pp
from podcast_mcp.effects.presets import (
    apply_preset_to_chain,
    calibrate_preset_specs,
    fit_preset_to_recording,
    get_preset,
)
from podcast_mcp.engines.dynamics_calibration import (
    calibrated_compressor_params,
    calibrated_denoise_params,
    calibrated_gate_params,
    calibrated_highpass_hz,
    estimate_f0_p10_hz,
    f0_p10_from_prosody_segments,
    file_f0_p10_hz,
)
from podcast_mcp.engines.effect_filters import format_effect
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.level_profile import LevelProfile, file_level_profile, track_profile
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    load_project,
    save_project,
)
from podcast_mcp.pipeline import steps
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.effects import EffectsService
from podcast_mcp.util.binaries import resolve_ffmpeg
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.fingerprint import file_stamp

_SR = 48_000


def _write_f32_wav(path: Path, samples: np.ndarray, sample_rate: int = _SR) -> Path:
    """Write an uncompressed IEEE float32 mono WAV (zero clipping/quantization floor)."""
    data = np.asarray(samples, dtype="<f4").tobytes()
    n_bytes = len(data)
    with path.open("wb") as handle:
        handle.write(b"RIFF")
        handle.write((36 + n_bytes).to_bytes(4, "little"))
        handle.write(b"WAVE")
        handle.write(b"fmt ")
        handle.write((16).to_bytes(4, "little"))
        handle.write((3).to_bytes(2, "little"))  # IEEE float
        handle.write((1).to_bytes(2, "little"))
        handle.write(sample_rate.to_bytes(4, "little"))
        handle.write((sample_rate * 4).to_bytes(4, "little"))
        handle.write((4).to_bytes(2, "little"))
        handle.write((32).to_bytes(2, "little"))
        handle.write(b"data")
        handle.write(n_bytes.to_bytes(4, "little"))
        handle.write(data)
    return path


def _write_pcm16_wav(path: Path, samples: np.ndarray, sample_rate: int = _SR) -> Path:
    pcm = np.clip(np.rint(samples * 32767.0), -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setparams((1, 2, sample_rate, 0, "NONE", "not compressed"))
        handle.writeframes(pcm.tobytes())
    return path


def _apply_af(src: Path, dst: Path, af: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [
            resolve_ffmpeg(),
            "-y",
            "-i",
            str(src),
            "-af",
            af,
            "-c:a",
            "pcm_f32le",
            str(dst),
        ],
        check=True,
        capture_output=True,
    )


def _decode_f32(path: Path) -> tuple[int, np.ndarray]:
    sr, _ch, chunks = FFmpegEngine().stream_pcm_f32(path)
    return sr, np.concatenate(list(chunks)).reshape(-1).astype(np.float64)


def _rms_db(samples: np.ndarray) -> float:
    return 20.0 * math.log10(max(1e-12, float(np.sqrt(np.mean(samples**2)))))


def _tone_power_db(samples: np.ndarray, sample_rate: int, freq_hz: float) -> float:
    """Narrowband DFT power (dBFS) centered at ``freq_hz`` over a Hann-windowed slice."""
    n = samples.size
    window = np.hanning(n)
    spec = np.fft.rfft(samples * window)
    freqs = np.fft.rfftfreq(n, d=1.0 / sample_rate)
    band = np.abs(freqs - freq_hz) <= 3.0
    power = float(np.sum(np.abs(spec[band]) ** 2)) / max(1e-18, float(np.sum(window) ** 2))
    return 10.0 * math.log10(max(1e-24, 2.0 * power))


def _synthesize_dynamic_speech(
    *,
    duration_sec: float = 6.0,
    sample_rate: int = _SR,
    room_ratio: float = 0.014,
    f0_hz: float = 150.0,
    seed: int = 5580,
) -> tuple[np.ndarray, list[tuple[float, float, str]]]:
    """Synthetic speech-like harmonic bursts with quiet, normal, and stressed syllables + room."""
    rng = np.random.default_rng(seed)
    n = int(duration_sec * sample_rate)
    t = np.arange(n, dtype=np.float64) / sample_rate
    voice = (
        0.55 * np.sin(2.0 * math.pi * f0_hz * t)
        + 0.35 * np.sin(2.0 * math.pi * 2.0 * f0_hz * t + 0.3)
        + 0.22 * np.sin(2.0 * math.pi * 3.0 * f0_hz * t + 0.9)
        + 0.14 * np.sin(2.0 * math.pi * 5.0 * f0_hz * t + 1.7)
    )
    voice /= max(1e-9, float(np.sqrt(np.mean(voice**2))))
    env = np.zeros(n, dtype=np.float64)
    spans: list[tuple[float, float, str]] = [
        (0.35, 0.70, "quiet"),
        (0.75, 1.10, "normal"),
        (1.15, 1.50, "loud"),
        (1.55, 1.90, "normal"),
        (2.30, 2.65, "quiet"),
        (2.70, 3.05, "loud"),
        (3.10, 3.45, "normal"),
        (3.50, 3.85, "quiet"),
        (4.25, 4.60, "normal"),
        (4.65, 5.00, "loud"),
        (5.05, 5.40, "normal"),
        (5.45, 5.75, "quiet"),
    ]
    amps = {"quiet": 0.38, "normal": 0.78, "loud": 1.45}
    for s, e, kind in spans:
        i0, i1 = int(s * sample_rate), int(e * sample_rate)
        env[i0:i1] = amps[kind] * (np.hanning(i1 - i0) ** 0.5)
    room = rng.normal(0.0, room_ratio, n)
    return (voice * env + room).astype(np.float64), spans


def _single_track_project(workspace: Path, wav_path: Path, duration_sec: float) -> EpisodeProject:
    proj = EpisodeProject.create("dsp_test", str(workspace))
    proj.ensure_dirs()
    raw_dir = workspace / "raw"
    raw_dir.mkdir(exist_ok=True)
    dest = raw_dir / "host.wav"
    dest.write_bytes(wav_path.read_bytes())
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=duration_sec, sample_rate=_SR),
        )
    ]
    proj.clips = [
        Clip(
            id="host-main",
            track_id="host",
            source_start=0.0,
            source_end=duration_sec,
            timeline_start=0.0,
        )
    ]
    proj.timeline.duration_sec = duration_sec
    saved = save_project(proj)
    return load_project(saved)


@desktop_ffmpeg("renders real acompressor filter with makeup_db converted to linear")
def test_acompressor_makeup_db_tracks_real_ffmpeg_gain_in_db(tmp_path: Path) -> None:
    """Acceptance 1: makeup_db=0.5 exits 0 and 0.5/3.0/6.0 dB match measured delta within ±0.5 dB."""
    t = np.arange(_SR * 2, dtype=np.float64) / _SR
    # -20 dBFS RMS sine wave sits below the -18 dB threshold, isolating pure makeup gain.
    amp = (10.0 ** (-20.0 / 20.0)) * math.sqrt(2.0)
    src = _write_pcm16_wav(tmp_path / "sine_m20.wav", amp * np.sin(2.0 * math.pi * 440.0 * t))

    af_zero = format_effect("acompressor", {"threshold_db": -18, "ratio": 3, "makeup_db": 0.0})
    assert af_zero is not None and "makeup=" not in af_zero
    out_zero = tmp_path / "out_0.wav"
    _apply_af(src, out_zero, af_zero)
    sr, zero_samples = _decode_f32(out_zero)
    base_db = _rms_db(zero_samples[int(0.3 * sr) : int(1.7 * sr)])

    for makeup_db in (0.5, 3.0, 6.0):
        af = format_effect("acompressor", {"threshold_db": -18, "ratio": 3, "makeup_db": makeup_db})
        assert af is not None and "makeup=" in af
        out = tmp_path / f"out_{makeup_db}.wav"
        proc = _apply_af(src, out, af)
        assert proc.returncode == 0
        _, samples = _decode_f32(out)
        delta_db = _rms_db(samples[int(0.3 * sr) : int(1.7 * sr)]) - base_db
        assert abs(delta_db - makeup_db) <= 0.5, (
            f"makeup_db={makeup_db} measured delta {delta_db:+.3f} dB (expected {makeup_db:+.1f} ±0.5)"
        )


@desktop_ffmpeg("renders cleanup, compression, and balance at -30 and -12 LUFS")
def test_level_invariance_cleanup_compression_and_balance(tmp_path: Path) -> None:
    """Acceptance 2: -30 LUFS and -12 LUFS copies get identical 3-6 dB GR, crest, LUFS, no chop."""
    eng = FFmpegEngine()
    base_sig, spans = _synthesize_dynamic_speech(room_ratio=0.025)
    probe_wav = _write_f32_wav(tmp_path / "base.wav", base_sig * 0.2)
    base_lufs = eng.measure_loudness(probe_wav)
    assert base_lufs is not None

    results: dict[float, dict[str, float]] = {}
    defaults = load_defaults()

    for target_lufs in (-30.0, -12.0):
        scale = 10.0 ** ((target_lufs - base_lufs) / 20.0)
        in_wav = _write_f32_wav(tmp_path / f"in_{int(target_lufs)}.wav", base_sig * 0.2 * scale)
        ws = tmp_path / f"ws_{int(target_lufs)}"
        ws.mkdir()
        proj = _single_track_project(ws, in_wav, duration_sec=6.0)

        # Include explicit gate preset so clean_audio calibrates it to LevelProfile too.
        apply_preset_to_chain(proj, "host", "gate", defaults=defaults)
        steps.clean_audio(proj, defaults)
        steps.compress_tracks(proj, defaults)
        steps.balance_tracks(proj, defaults)

        chain = next(c for c in proj.processing_chains if c.track_id == "host")
        effects = {fx.effect: fx.params for fx in chain.effects}
        assert {"highpass", "agate", "acompressor"} <= set(effects)

        # Render full FX chain (pre-balance) to measure true gain reduction and crest factor.
        af = eng.build_track_filter(chain, None)
        fx_out = ws / "fx_out.wav"
        _apply_af(ws / "raw" / "host.wav", fx_out, af)

        sr_in, x_in = _decode_f32(ws / "raw" / "host.wav")
        sr_out, x_out = _decode_f32(fx_out)
        assert sr_in == sr_out == _SR
        in_prof = track_profile(x_in, sr_in)
        out_prof = track_profile(x_out, sr_out)

        # Peak gain reduction on loud speech frames (99th percentile).
        gr_db = in_prof.loud_db - out_prof.loud_db
        assert 3.0 <= gr_db <= 6.0, f"{target_lufs} LUFS GR={gr_db:.2f} dB outside 3-6 dB"

        # Crest factor on voiced speech spans.
        speech_mask = np.zeros(x_out.size, dtype=bool)
        for s, e, _kind in spans:
            speech_mask[int((s + 0.05) * _SR) : int((e - 0.05) * _SR)] = True
        peak_db = 20.0 * math.log10(max(1e-12, float(np.max(np.abs(x_out[speech_mask])))))
        body_rms_db = _rms_db(x_out[speech_mask])
        crest_db = peak_db - body_rms_db

        # Quiet words must NOT be chopped by the calibrated agate.
        quiet_in = np.concatenate(
            [
                x_in[int((s + 0.06) * _SR) : int((e - 0.06) * _SR)]
                for s, e, k in spans
                if k == "quiet"
            ]
        )
        quiet_out = np.concatenate(
            [
                x_out[int((s + 0.06) * _SR) : int((e - 0.06) * _SR)]
                for s, e, k in spans
                if k == "quiet"
            ]
        )
        quiet_loss_db = _rms_db(quiet_in) - _rms_db(quiet_out)
        assert quiet_loss_db < 1.5, (
            f"quiet words chopped at {target_lufs} LUFS: -{quiet_loss_db:.2f} dB"
        )

        # Render post-balance output (FX + balance_tracks gain_db) and check final LUFS.
        host_track = proj.track_by_id("host")
        assert host_track is not None
        balanced_out = ws / "balanced.wav"
        _apply_af(fx_out, balanced_out, f"volume={host_track.gain_db:.2f}dB")
        out_lufs = eng.measure_loudness(balanced_out)
        assert out_lufs is not None

        results[target_lufs] = {
            "gr_db": gr_db,
            "crest_db": crest_db,
            "out_lufs": out_lufs,
            "quiet_loss_db": quiet_loss_db,
        }

    assert abs(results[-30.0]["crest_db"] - results[-12.0]["crest_db"]) <= 1.5
    assert abs(results[-30.0]["out_lufs"] - results[-12.0]["out_lufs"]) <= 1.0
    assert abs(results[-30.0]["out_lufs"] - (-20.0)) <= 1.0
    assert abs(results[-12.0]["out_lufs"] - (-20.0)) <= 1.0


@desktop_ffmpeg("renders F0-adaptive highpass on baritone and high voice with 60 Hz rumble")
def test_f0_adaptive_highpass_preserves_baritone_and_cuts_rumble(tmp_path: Path) -> None:
    """Acceptance 3: 75 Hz baritone loses < 1.5 dB; 60 Hz rumble under 220 Hz voice loses >= 6 dB."""
    t = np.arange(_SR * 2, dtype=np.float64) / _SR
    interior = slice(int(0.35 * _SR), int(1.65 * _SR))

    # 1. Baritone 75 Hz fundamental.
    baritone = 0.25 * np.sin(2.0 * math.pi * 75.0 * t)
    bar_in = _write_pcm16_wav(tmp_path / "baritone_75.wav", baritone)
    f0_bar = file_f0_p10_hz(bar_in)
    assert f0_bar is not None and abs(f0_bar - 75.0) <= 2.0
    hpf_bar = calibrated_highpass_hz(f0_bar)
    assert 58 <= hpf_bar <= 60
    bar_out = tmp_path / "baritone_out.wav"
    _apply_af(bar_in, bar_out, format_effect("highpass", {"frequency": hpf_bar}) or "anull")
    _, bar_in_pcm = _decode_f32(bar_in)
    _, bar_out_pcm = _decode_f32(bar_out)
    bar_loss_db = _rms_db(bar_in_pcm[interior]) - _rms_db(bar_out_pcm[interior])
    assert bar_loss_db < 1.5, f"75 Hz baritone lost {bar_loss_db:.3f} dB (limit < 1.5 dB)"

    # 2. Higher voice (220 Hz + harmonics) with 60 Hz rumble underneath.
    voice_rumble = (
        0.25 * np.sin(2.0 * math.pi * 220.0 * t)
        + 0.12 * np.sin(2.0 * math.pi * 440.0 * t)
        + 0.08 * np.sin(2.0 * math.pi * 60.0 * t)
    )
    vr_in = _write_pcm16_wav(tmp_path / "voice220_rumble60.wav", voice_rumble)
    f0_high = file_f0_p10_hz(vr_in)
    assert f0_high is not None and abs(f0_high - 220.0) <= 4.0
    hpf_high = calibrated_highpass_hz(f0_high)
    assert hpf_high == 110
    vr_out = tmp_path / "voice220_out.wav"
    _apply_af(vr_in, vr_out, format_effect("highpass", {"frequency": hpf_high}) or "anull")
    _, vr_in_pcm = _decode_f32(vr_in)
    _, vr_out_pcm = _decode_f32(vr_out)
    rumble_loss_db = _tone_power_db(vr_in_pcm[interior], _SR, 60.0) - _tone_power_db(
        vr_out_pcm[interior], _SR, 60.0
    )
    voice_loss_db = _tone_power_db(vr_in_pcm[interior], _SR, 220.0) - _tone_power_db(
        vr_out_pcm[interior], _SR, 220.0
    )
    assert rumble_loss_db >= 6.0, f"60 Hz rumble attenuated only {rumble_loss_db:.2f} dB"
    assert voice_loss_db < 1.0, f"220 Hz voice attenuated {voice_loss_db:.2f} dB"


@desktop_ffmpeg("renders clean-room NR guard vs noisy calibrated afftdn")
def test_clean_room_nr_guard_skips_clean_and_calibrates_noisy(tmp_path: Path) -> None:
    """Acceptance 4: SNR > 35 dB skips afftdn; ~15-20 dB SNR engages afftdn with nf ~= room_db."""
    defaults = load_defaults()

    # High-SNR clean track (~45 dB SNR).
    clean_sig, _ = _synthesize_dynamic_speech(room_ratio=0.003, seed=101)
    clean_wav = _write_f32_wav(tmp_path / "clean_snr.wav", clean_sig * 0.25)
    clean_prof = file_level_profile(clean_wav)
    assert clean_prof.voice_db - clean_prof.room_db > 35.0
    assert calibrated_denoise_params(clean_prof) is None

    clean_ws = tmp_path / "clean_ws"
    clean_ws.mkdir()
    clean_proj = _single_track_project(clean_ws, clean_wav, duration_sec=6.0)
    # 1) Direct preset calibration skips afftdn.
    chain_direct = apply_preset_to_chain(
        clean_proj, "host", "noise_reduction", defaults=defaults, profile=clean_prof
    )
    assert not any(fx.effect == "afftdn" for fx in chain_direct.effects)
    # 2) Uncalibrated preset followed by clean_audio also drops afftdn via clean-room guard.
    apply_preset_to_chain(clean_proj, "host", "noise_reduction", defaults=defaults)
    steps.clean_audio(clean_proj, defaults)
    clean_chain = next(c for c in clean_proj.processing_chains if c.track_id == "host")
    assert not any(fx.effect == "afftdn" for fx in clean_chain.effects)

    # Noisy track (~18 dB SNR).
    noisy_sig, spans = _synthesize_dynamic_speech(room_ratio=0.20, seed=202)
    noisy_wav = _write_f32_wav(tmp_path / "noisy_snr.wav", noisy_sig * 0.25)
    noisy_prof = file_level_profile(noisy_wav)
    noisy_snr = noisy_prof.voice_db - noisy_prof.room_db
    assert 13.0 <= noisy_snr <= 22.0, f"expected 15-20 dB SNR, got {noisy_snr:.1f} dB"

    noisy_ws = tmp_path / "noisy_ws"
    noisy_ws.mkdir()
    noisy_proj = _single_track_project(noisy_ws, noisy_wav, duration_sec=6.0)
    apply_preset_to_chain(noisy_proj, "host", "noise_reduction", defaults=defaults)
    steps.clean_audio(noisy_proj, defaults)
    noisy_chain = next(c for c in noisy_proj.processing_chains if c.track_id == "host")
    afftdn = next(fx for fx in noisy_chain.effects if fx.effect == "afftdn")
    assert abs(float(afftdn.params["nf"]) - noisy_prof.room_db) <= 0.5

    # Verify real FFmpeg render succeeds and actually lowers noise floor in a quiet gap.
    af = FFmpegEngine().build_track_filter(noisy_chain, None)
    noisy_out = noisy_ws / "denoised.wav"
    _apply_af(noisy_ws / "raw" / "host.wav", noisy_out, af)
    _, raw_pcm = _decode_f32(noisy_ws / "raw" / "host.wav")
    _, out_pcm = _decode_f32(noisy_out)
    gap = slice(int(1.95 * _SR), int(2.25 * _SR))
    assert _rms_db(out_pcm[gap]) < _rms_db(raw_pcm[gap]) - 2.0
    speech_s, speech_e, _ = spans[2]
    word = slice(int((speech_s + 0.05) * _SR), int((speech_e - 0.05) * _SR))
    assert abs(_rms_db(out_pcm[word]) - _rms_db(raw_pcm[word])) < 3.0


def test_calibration_edge_cases_and_explicit_overrides(tmp_path: Path) -> None:
    """Unit coverage: low contrast skips gate, explicit threshold_db honored, legacy prosody p10."""
    # Low-contrast profile skips gate and denoise safely.
    flat = LevelProfile(room_db=-24.0, speech_db=-20.0, loud_db=-19.0)
    assert calibrated_gate_params(flat) is None
    assert calibrated_denoise_params(flat) is None

    # Encroaching room floor skips gate safely.
    noisy = LevelProfile(room_db=-26.0, speech_db=-16.0, loud_db=-11.0)
    assert calibrated_gate_params(noisy) is None

    # Compressor ratio <= 1 clamps cleanly to loud_db.
    unit_comp = calibrated_compressor_params(
        LevelProfile(room_db=-60.0, speech_db=-24.0, loud_db=-18.0),
        {"ratio": 1.0, "attack_ms": 15, "release_ms": 150, "makeup_db": 0},
    )
    assert unit_comp["threshold_db"] == -18.0

    # HPF defaults to 80 Hz on None / non-positive / non-finite F0.
    assert calibrated_highpass_hz(None) == 80
    assert calibrated_highpass_hz(0.0) == 80
    assert calibrated_highpass_hz(math.nan) == 80

    # Preset spec calibration preserves unrelated effects and updates highpass/compressor.
    specs = [
        {"effect": "highpass", "params": {"frequency": 80}},
        {"effect": "acompressor", "params": {"threshold_db": -18, "ratio": 3}},
        {"effect": "equalizer", "params": {"f": 250, "t": "q", "w": 1, "g": -2}},
    ]
    prof = LevelProfile(room_db=-65.0, speech_db=-32.0, loud_db=-26.0)
    calibrated = calibrate_preset_specs(specs, profile=prof, f0_p10_hz=75.0)
    assert calibrated[0]["params"]["frequency"] == 58
    assert calibrated[1]["params"]["threshold_db"] == -30.5
    assert calibrated[2]["params"]["g"] == -2

    # Explicit user threshold_db override in compress_tracks is honored verbatim.
    sig, _ = _synthesize_dynamic_speech(room_ratio=0.05)
    wav = _write_f32_wav(tmp_path / "override.wav", sig * 0.25)
    ws = tmp_path / "ws_override"
    ws.mkdir()
    proj = _single_track_project(ws, wav, duration_sec=6.0)
    custom = load_defaults()
    custom["compression"]["threshold_db"] = -27.5
    steps.compress_tracks(proj, custom)
    comp = next(
        fx
        for c in proj.processing_chains
        if c.track_id == "host"
        for fx in c.effects
        if fx.effect == "acompressor"
    )
    assert comp.params["threshold_db"] == -27.5

    # Prosody segment F0 extraction handles both new p10_hz and legacy median_hz-only profiles.
    assert f0_p10_from_prosody_segments(
        [{"f0": {"p10_hz": 82.0, "median_hz": 110.0}}, {"f0": {"p10_hz": 86.0, "median_hz": 115.0}}]
    ) == pytest.approx(84.0)
    assert f0_p10_from_prosody_segments(
        [{"f0": {"median_hz": 90.0}}, {"f0": {"median_hz": 140.0}}]
    ) == pytest.approx(95.0)
    assert f0_p10_from_prosody_segments([{"f0": {"median_hz": 0.0}}]) is None

    # Pure-numpy F0 returns None on silence / white noise.
    assert estimate_f0_p10_hz(np.zeros(16_000, dtype=np.float32), 16_000) is None
    rng = np.random.default_rng(1)
    assert estimate_f0_p10_hz(rng.normal(0.0, 0.1, 16_000).astype(np.float32), 16_000) is None


def test_track_f0_p10_hz_prefers_fresh_cached_prosody_profile(tmp_path: Path) -> None:
    """Cached fresh ProsodyProfile supplies p10_hz without invoking audio F0 decoding."""
    t = np.arange(16_000, dtype=np.float64) / 16_000
    wav = _write_pcm16_wav(tmp_path / "host.wav", 0.2 * np.sin(2.0 * math.pi * 200.0 * t), 16_000)
    ws = tmp_path / "ws_cached_f0"
    ws.mkdir()
    proj = _single_track_project(ws, wav, duration_sec=1.0)
    media = ws / "raw" / "host.wav"
    stamp = file_stamp(media)
    cache_dir = pp.prosody_dir(proj)
    cache_dir.mkdir(parents=True, exist_ok=True)
    profile = pp.ProsodyProfile(
        track_id="host",
        audio_sha256="a" * 64,
        audio_size=stamp.size,
        audio_mtime_ns=stamp.mtime_ns,
        words_fingerprint=pp.track_words_fingerprint(proj, "host"),
        algorithm_version=pp.ALGORITHM_VERSION,
        params={},
        engine={"backend": "parselmouth", "version": pp.parselmouth_version()},
        segments=[
            {"start": 0.0, "end": 1.0, "f0": {"mean_hz": 100.0, "median_hz": 95.0, "p10_hz": 78.0}}
        ],
    )
    cache_file = cache_dir / f"host_{'a' * 16}_{'b' * 16}.json"
    cache_file.write_text(json.dumps(profile.to_json()), encoding="utf-8")

    # Audio is 200 Hz, cached prosody says 78 Hz — cached profile must win.
    assert pp.track_f0_p10_hz(proj, "host") == pytest.approx(78.0)


@desktop_ffmpeg("measures a quiet recording and gates it")
@pytest.mark.parametrize(("preset", "loss_db"), [("gate", 0.5), ("noise_reduction", 1.5)])
def test_a_preset_leaves_the_voice_of_a_quiet_recording(
    tmp_path: Path, preset: str, loss_db: float
) -> None:
    quiet, spans = _synthesize_dynamic_speech(room_ratio=0.1)
    wav = _write_f32_wav(tmp_path / "quiet.wav", quiet * 0.01)
    ws = tmp_path / "ws"
    ws.mkdir()
    workspace = ProjectWorkspace.open(_single_track_project(ws, wav, 6.0).workspace_path())
    with write_grant(WriteGrantKind.DISPATCHER):
        EffectsService(workspace).add_effect(track_id="host", preset=preset)
    [chain] = workspace.project.processing_chains
    af = FFmpegEngine().build_track_filter(chain, None)
    _apply_af(wav, tmp_path / "out.wav", af)
    _, before = _decode_f32(wav)
    _, after = _decode_f32(tmp_path / "out.wav")
    start, end = (int(at * _SR) for at in spans[0][:2])
    assert _rms_db(after[start:end]) > _rms_db(before[start:end]) - loss_db


def _service(tmp_path: Path) -> EffectsService:
    wav = _write_f32_wav(tmp_path / "a.wav", np.zeros(_SR))
    (tmp_path / "ws").mkdir()
    project = _single_track_project(tmp_path / "ws", wav, 1.0)
    return EffectsService(ProjectWorkspace.open(project.workspace_path()))


def _measured(monkeypatch: pytest.MonkeyPatch, room: float, speech: float, loud: float) -> None:
    profile = LevelProfile(room_db=room, speech_db=speech, loud_db=loud)
    where = "podcast_mcp.services.document.effects.track_level_profile"
    monkeypatch.setattr(where, lambda *_args: profile)


@pytest.mark.parametrize(
    ("levels", "preset", "why"),
    [
        ((-80.0, -20.0, -15.0), "noise_reduction", "almost no noise"),
        ((-22.0, -20.0, -15.0), "gate", "too close to the noise"),
        ((-80.0, -60.0, -55.0), "gate", "too quiet"),
    ],
)
def test_a_preset_that_would_only_harm_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, levels, preset: str, why: str
) -> None:
    _measured(monkeypatch, *levels)
    with pytest.raises(CodedValueError, match=why) as refused:
        _service(tmp_path).add_effect(track_id="host", preset=preset)
    assert refused.value.code == "effect_would_harm"


@pytest.mark.parametrize(
    ("levels", "floor"),
    [((-200.0, -20.0, -15.0), -32.0), ((-50.0, -47.0, -46.0), -59.0), ((-9.0, -8.0, -7.0), -25)],
)
def test_noise_that_cannot_be_measured_is_reduced_under_the_voice(levels, floor) -> None:
    room, speech, loud = levels
    profile = LevelProfile(room_db=room, speech_db=speech, loud_db=loud)
    specs = get_preset("noise_reduction", defaults=load_defaults())
    [fitted] = fit_preset_to_recording(specs, profile)
    assert fitted["params"] == {"nr": 12, "nf": floor}


def test_a_level_that_somebody_chose_or_a_levelled_track_keeps_the_preset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _measured(monkeypatch, -22.0, -20.0, -15.0)
    service = _service(tmp_path)
    own = {"effects": {"gate": [{"effect": "agate", "params": {"threshold_db": -36}}]}}
    with write_grant(WriteGrantKind.DISPATCHER):
        monkeypatch.setattr(service.ws, "effective_config", lambda: {**load_defaults(), **own})
        [mine] = service.add_effect(track_id="host", preset="gate").effects
        monkeypatch.undo()
        _measured(monkeypatch, -22.0, -20.0, -15.0)
        service.add_effect(track_id="host", preset="podcast_standard")
        assert service.ws.project.processing_chains[0].effects[-1].effect == "loudnorm"
        last = service.add_effect(track_id="host", preset="gate").effects[-1]
    assert mine["params"]["threshold_db"] == -36
    assert last["params"]["threshold_db"] == -30

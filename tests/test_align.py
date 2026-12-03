from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from podcast_mcp.engines.align import (
    AudioWindowUnavailableError,
    cross_speaker_offsets,
    estimate_offset_sec,
    load_mono_window,
)
from podcast_mcp.ingest.consolidate import alignment_report, consolidate_speakers
from podcast_mcp.ingest.manifest import IngestManifest


def _delayed_copy(src: Path, dst: Path, delay_sec: float) -> None:
    ms = int(delay_sec * 1000)
    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(src),
        "-af",
        f"adelay={ms}|{ms}",
        str(dst),
    ]
    subprocess.run(cmd, check=True, capture_output=True)


def _nonperiodic_wav(dst: Path, *, duration_sec: float = 2.0) -> None:
    """Write a non-periodic mono chirp so correlation has a unique peak.

    A pure sine (used by ``sample_wav``) is a poor alignment fixture: many lag
    peaks look equally good and CI/ffmpeg versions can pick a spurious offset.
    """
    import math
    import struct
    import wave

    sr = 16000
    n = int(sr * duration_sec)
    with wave.open(str(dst), "w") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        for i in range(n):
            t = i / sr
            # Decaying chirp + dither so the waveform is unique in time.
            env = math.exp(-1.5 * t)
            chirp = math.sin(2 * math.pi * (200 + 400 * t) * t)
            dither = ((i * 1103515245 + 12345) & 0x7FFF) / 0x7FFF - 0.5
            sample = int(12000 * env * (chirp + 0.15 * dither))
            sample = max(-32767, min(32767, sample))
            w.writeframes(struct.pack("<h", sample))


@pytest.mark.parametrize("width", [3, 4])
def test_read_open_wav_mono_window_normalizes_integer_pcm(tmp_path: Path, width: int) -> None:
    import wave

    import numpy as np

    from podcast_mcp.engines.align import read_open_wav_mono_window

    scale = 1 << (8 * width - 1)
    values = [0, scale // 2, -scale // 2, scale - 1]
    raw = b"".join(value.to_bytes(width, "little", signed=True) for value in values)
    path = tmp_path / f"pcm{width * 8}.wav"
    with wave.open(str(path), "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(width)
        writer.setframerate(10)
        writer.writeframes(raw)
    with wave.open(str(path), "rb") as reader:
        samples, bytes_read = read_open_wav_mono_window(reader, duration_sec=0.4, out_rate=10)
    assert bytes_read == 4 * width
    assert samples.dtype == np.float64
    np.testing.assert_array_equal(samples, [0.0, 0.5, -0.5, 1.0 - 1.0 / scale])


def test_estimate_offset_finds_delay(tmp_path: Path) -> None:
    ref = tmp_path / "ref.wav"
    late = tmp_path / "late.wav"
    _nonperiodic_wav(ref, duration_sec=2.0)
    _delayed_copy(ref, late, 0.5)
    result = estimate_offset_sec(
        ref,
        late,
        max_lag_sec=2.0,
        analysis_start_sec=0.0,
        analysis_duration_sec=1.5,
    )
    assert 0.35 <= result.offset_sec <= 0.65


def test_cross_speaker_offsets_detects_delay(tmp_path: Path) -> None:
    audio_dir = tmp_path / "xs"
    audio_dir.mkdir()
    ref = audio_dir / "ref.wav"
    late = audio_dir / "late.wav"
    _nonperiodic_wav(ref, duration_sec=2.0)
    _delayed_copy(ref, late, 0.5)
    results = cross_speaker_offsets(
        [("Ref", [ref]), ("Late", [late])],
        analysis_start_sec=0.0,
        analysis_duration_sec=1.5,
    )
    assert results["Ref"].offset_sec == 0.0
    assert 0.35 <= results["Late"].offset_sec <= 0.65


def test_cross_speaker_offsets_ignores_weak_peak(tmp_path: Path) -> None:
    audio_dir = tmp_path / "xs"
    audio_dir.mkdir()
    ref = audio_dir / "ref.wav"
    late = audio_dir / "late.wav"
    _nonperiodic_wav(ref, duration_sec=2.0)
    _delayed_copy(ref, late, 0.5)
    results = cross_speaker_offsets(
        [("Ref", [ref]), ("Late", [late])],
        analysis_start_sec=0.0,
        analysis_duration_sec=1.5,
        min_correlation_peak=2.0,
    )
    assert results["Late"].offset_sec == 0.0


def test_consolidate_two_speaker_manifest(sample_wav: Path, tmp_path: Path) -> None:
    audio_dir = tmp_path / "audio"
    audio_dir.mkdir()
    host_a = audio_dir / "host_a.wav"
    host_b = audio_dir / "host_b.wav"
    guest_a = audio_dir / "guest_a.wav"
    host_a.write_bytes(sample_wav.read_bytes())
    host_b.write_bytes(sample_wav.read_bytes())
    guest_a.write_bytes(sample_wav.read_bytes())

    manifest_path = tmp_path / "ingest.yaml"
    manifest_path.write_text(
        """
speakers:
  - name: Host
    sources: [host_a.wav, host_b.wav]
  - name: Guest
    sources: [guest_a.wav]
""",
        encoding="utf-8",
    )
    manifest = IngestManifest.load(manifest_path)
    out_dir = tmp_path / "raw"
    result = consolidate_speakers(
        manifest,
        audio_dir,
        out_dir,
        analysis_start_sec=0.0,
        analysis_duration_sec=1.5,
        extract_start_sec=0.0,
        extract_duration_sec=1.0,
    )
    assert len(result.speaker_tracks) == 2
    assert len(result.alignments[0].sources) == 2
    assert result.ignored_sources == []
    assert all(p.is_file() for p in result.speaker_tracks.values())
    rows = alignment_report(manifest, audio_dir, analysis_start_sec=0.0, analysis_duration_sec=1.5)
    assert len(rows) == 2
    assert rows[0]["ignored_sources"]


def test_xcorr_lag_window_matches_full_correlate() -> None:
    import numpy as np

    from podcast_mcp.engines.align import _xcorr_lag_window

    rng = np.random.default_rng(0)
    ref = rng.normal(size=800).astype(np.float64)
    src = np.roll(ref, 7)
    max_lag = 40
    window, center = _xcorr_lag_window(ref, src, max_lag)
    full = np.correlate(ref, src, mode="full")
    expected_center = len(src) - 1
    expected = full[expected_center - max_lag : expected_center + max_lag + 1]
    assert center == max_lag
    assert np.allclose(window, expected, atol=1e-6)


def test_cross_speaker_offsets_short_file_is_zero_peak(tmp_path: Path) -> None:
    ref = tmp_path / "ref.wav"
    other = tmp_path / "other.wav"
    _nonperiodic_wav(ref, duration_sec=2.0)
    _nonperiodic_wav(other, duration_sec=2.0)
    results = cross_speaker_offsets(
        [("Ref", [ref]), ("Guest", [other])],
        analysis_start_sec=60.0,
        analysis_duration_sec=5.0,
    )
    assert results["Guest"].correlation_peak == 0.0
    assert results["Guest"].offset_sec == 0.0


def test_load_mono_window_past_eof_raises_typed_error(tmp_path: Path) -> None:
    wav = tmp_path / "short.wav"
    _nonperiodic_wav(wav, duration_sec=2.0)
    with pytest.raises(AudioWindowUnavailableError):
        load_mono_window(wav, start_sec=60.0, duration_sec=5.0)


def test_cross_speaker_offsets_propagates_other_value_errors(tmp_path: Path) -> None:
    with (
        patch("podcast_mcp.engines.align.estimate_offset_sec", side_effect=ValueError("boom")),
        pytest.raises(ValueError, match="boom"),
    ):
        cross_speaker_offsets(
            [("Ref", [tmp_path / "a.wav"]), ("Guest", [tmp_path / "b.wav"])],
            analysis_start_sec=0.0,
        )


def _window_oracle(
    wf: Any, *, start_sec: float, duration_sec: float, out_rate: int, antialias: bool
) -> tuple[Any, int]:
    """Frozen copy of the window math before decode_integer_pcm_mono (develop 90ae2bc5)."""
    import numpy as np

    from podcast_mcp.engines.align import _antialias_margin, _lowpass
    from podcast_mcp.util.wav_pcm import decode_integer_pcm

    in_rate = wf.getframerate()
    channels = wf.getnchannels()
    width = wf.getsampwidth()
    nframes = wf.getnframes()
    start = min(nframes, round(max(0.0, start_sec) * in_rate))
    count = min(nframes - start, round(max(0.0, duration_sec) * in_rate))
    if count <= 0:
        return np.zeros(0, dtype=np.float64), 0
    filtered = antialias and in_rate > out_rate
    margin = _antialias_margin(in_rate, out_rate) if filtered else 0
    lead = min(margin, start)
    tail = min(margin, nframes - start - count)
    wf.setpos(start - lead)
    raw = wf.readframes(lead + count + tail)
    bytes_read = len(raw)
    pcm = decode_integer_pcm(raw, width=width, channels=channels, dtype="float64")
    samples = pcm.mean(axis=1)
    if filtered and samples.size:
        core = slice(lead, samples.size - tail)
        samples = (
            _lowpass(samples, in_rate, out_rate, margin)[core]
            if samples[core].any()
            else np.zeros_like(samples[core])
        )
    if in_rate != out_rate and samples.size:
        n_out = max(1, round(samples.size * out_rate / in_rate))
        x = np.linspace(0.0, 1.0, samples.size, endpoint=False)
        xi = np.linspace(0.0, 1.0, n_out, endpoint=False)
        samples = np.interp(xi, x, samples)
    return samples, bytes_read


def _window_wav(mode: str, *, width: int, channels: int, rate: int, seed: int) -> bytes:
    import io
    import wave

    import numpy as np

    scale = 1 << (8 * width - 1)
    frames = round(rate * 0.15)
    rng = np.random.default_rng(seed)
    if mode == "random":
        values = rng.integers(-scale, scale, size=(frames, channels), dtype=np.int64)
    elif mode == "extremes":
        picks = np.array([-scale, scale - 1, 0, 1, -1], dtype=np.int64)
        values = rng.choice(picks, size=(frames, channels))
    elif mode == "cancelling":
        half = rng.integers(-scale + 1, scale, size=(frames, 1), dtype=np.int64)
        values = np.zeros((frames, channels), dtype=np.int64)
        values[:, 0] = half[:, 0]
        if channels > 1:
            values[:, 1] = -half[:, 0]
    elif mode == "silent_stretch":
        values = rng.integers(-scale, scale, size=(frames, channels), dtype=np.int64)
        values[frames // 3 : 2 * frames // 3] = 0
    else:
        values = np.round(rng.normal(0.0, scale * 0.01, size=(frames, channels))).astype(np.int64)
    flat = values.reshape(-1)
    if width == 1:
        raw = (flat + 128).astype(np.uint8).tobytes()
    elif width == 3:
        octets = np.stack([(flat >> shift) & 0xFF for shift in (0, 8, 16)], axis=1)
        raw = octets.astype(np.uint8).tobytes()
    else:
        raw = flat.astype(f"<i{width}").tobytes()
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(channels)
        writer.setsampwidth(width)
        writer.setframerate(rate)
        writer.writeframes(raw)
    return buffer.getvalue()


@pytest.mark.parametrize("channels", range(1, 9))
@pytest.mark.parametrize("width", [1, 2, 3, 4])
def test_read_open_wav_mono_window_matches_the_float_mean_oracle(width: int, channels: int) -> None:
    import io
    import wave

    from podcast_mcp.engines.align import read_open_wav_mono_window

    modes = ["random", "extremes", "cancelling", "silent_stretch", "gaussian"]
    for index, in_rate in enumerate([8000, 22050, 44100, 48000, 96000]):
        mode = modes[(index + width + channels) % len(modes)]
        data = _window_wav(mode, width=width, channels=channels, rate=in_rate, seed=index)
        total = 0.15
        windows = [
            (0.0, 0.05),
            (0.07, 0.04),
            (total - 0.03, 0.02),
            (total + 1.0, 0.05),
            (0.0, 0.001),
            (0.0, total * 3),
        ]
        for out_rate in (8000, 16000, in_rate):
            for antialias in (False, True):
                for start_sec, duration_sec in windows:
                    kwargs: dict[str, Any] = {
                        "start_sec": start_sec,
                        "duration_sec": duration_sec,
                        "out_rate": out_rate,
                        "antialias": antialias,
                    }
                    with wave.open(io.BytesIO(data), "rb") as reader:
                        actual, actual_bytes = read_open_wav_mono_window(reader, **kwargs)
                    with wave.open(io.BytesIO(data), "rb") as reader:
                        expected, expected_bytes = _window_oracle(reader, **kwargs)
                    label = (mode, in_rate, kwargs)
                    assert actual.dtype == expected.dtype, label
                    assert actual.shape == expected.shape, label
                    assert actual.tobytes() == expected.tobytes(), label
                    assert actual_bytes == expected_bytes, label

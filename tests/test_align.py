from __future__ import annotations

import os
import subprocess
import wave
from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np
import pytest

from podcast_mcp.engines import align
from podcast_mcp.engines.align import (
    AudioWindowUnavailableError,
    MonoWindowReader,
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
    _noise_wav(ref, np.random.default_rng(5).standard_normal(62 * 8000) * 0.1)
    _delayed_copy(ref, late, 0.5)
    results = cross_speaker_offsets(
        [("Ref", [ref]), ("Late", [late])],
        analysis_start_sec=0.0,
        analysis_duration_sec=align.CROSS_SPEAKER_MIN_LIVE_SEC + 1.0,
    )
    assert results["Ref"].offset_sec == 0.0
    assert 0.35 <= results["Late"].offset_sec <= 0.65


def _noise_wav(dst: Path, samples: np.ndarray, sample_rate: int = 8000) -> None:
    pcm = np.clip(samples, -1.0, 1.0)
    with wave.open(str(dst), "w") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes((pcm * 32767).astype("<i2").tobytes())


def _unrelated_pair_with_one_shared_click() -> tuple[np.ndarray, np.ndarray]:
    """Two independent 62 s noise beds; the same 20 ms click lands 5 s into one, 8 s into the
    other."""
    sr = 8000
    rng = np.random.default_rng(3)
    click = rng.standard_normal(int(0.02 * sr)) * 0.8
    a = rng.standard_normal(62 * sr) * 0.02
    b = rng.standard_normal(62 * sr) * 0.02
    a[5 * sr : 5 * sr + click.size] += click
    b[8 * sr : 8 * sr + click.size] += click
    return a, b


def test_one_shared_click_carries_an_unclipped_correlation_but_not_a_clipped_one() -> None:
    a, b = _unrelated_pair_with_one_shared_click()
    kw: dict[str, Any] = {
        "max_lag_sec": 180.0,
        "sample_rate": 8000,
        "reference": Path("a.wav"),
        "source": Path("b.wav"),
    }
    plain = align.estimate_offset_from_arrays(a, b, **kw)
    clipped = align.estimate_offset_from_arrays(a, b, clip_sigma=align.ROBUST_CLIP_SIGMA, **kw)
    assert plain.offset_sec == pytest.approx(3.0)
    assert (plain.peak_z or 0.0) > 100.0
    assert (clipped.peak_z or 0.0) < 6.0


def test_cross_speaker_offsets_rejects_unrelated_tracks_sharing_a_click(tmp_path: Path) -> None:
    a, b = _unrelated_pair_with_one_shared_click()
    ref, other = tmp_path / "ref.wav", tmp_path / "other.wav"
    _noise_wav(ref, a)
    _noise_wav(other, b)
    results = cross_speaker_offsets(
        [("Ref", [ref]), ("Guest", [other])],
        analysis_start_sec=0.0,
        analysis_duration_sec=61.0,
    )
    guest = results["Guest"]
    assert guest.offset_sec == 0.0
    assert guest.peak_z is not None and guest.peak_z < align.CROSS_SPEAKER_MIN_PEAK_Z
    assert not align.cross_speaker_confirmed(guest)


def test_cross_speaker_offsets_finds_quiet_bleed_under_its_own_speech(tmp_path: Path) -> None:
    sr = 8000
    rng = np.random.default_rng(4)
    a = rng.standard_normal(62 * sr) * 0.02
    leak = np.concatenate([np.zeros(sr // 2), a])[: a.size] * 0.1  # -20 dB, 0.5 s late
    ref, other = tmp_path / "ref.wav", tmp_path / "other.wav"
    _noise_wav(ref, a)
    _noise_wav(other, rng.standard_normal(a.size) * 0.02 + leak)
    guest = cross_speaker_offsets(
        [("Ref", [ref]), ("Guest", [other])],
        analysis_start_sec=0.0,
        analysis_duration_sec=61.0,
    )["Guest"]
    assert guest.offset_sec == pytest.approx(0.5, abs=0.002)
    assert align.cross_speaker_confirmed(guest)


def test_cross_speaker_confirmed_needs_a_finite_score_over_the_bar_with_enough_live_audio() -> None:
    shortest = align.CROSS_SPEAKER_MIN_LIVE_SEC

    def scored(z: float | None, live: float | None = shortest) -> align.AlignmentResult:
        return align.AlignmentResult(Path("a"), Path("b"), 0.1, 0.02, peak_z=z, live_sec=live)

    bar = align.CROSS_SPEAKER_MIN_PEAK_Z
    assert align.cross_speaker_confirmed(scored(bar))
    assert not align.cross_speaker_confirmed(scored(bar - 0.01))
    assert not align.cross_speaker_confirmed(scored(None))
    assert not align.cross_speaker_confirmed(scored(float("nan")))
    assert not align.cross_speaker_confirmed(scored(50.0, shortest - 0.01))
    assert not align.cross_speaker_confirmed(scored(50.0, None))


def _late_joiner(tmp_path: Path, *live: tuple[int, int, float]) -> tuple[Path, Path]:
    """A 420 s host and a guest mic that is digital silence outside the ``live`` spans
    (start s, end s, lag s), where it carries its own noise and the host's bleed at -20 dB
    that many seconds late."""
    sr = 8000
    rng = np.random.default_rng(6)
    host = rng.standard_normal(420 * sr) * 0.02
    own = rng.standard_normal(host.size) * 0.02
    guest = np.zeros(host.size)
    for start, end, lag in live:
        leak = np.concatenate([np.zeros(round(lag * sr)), host])[: host.size] * 0.1
        on = slice(start * sr, end * sr)
        guest[on] = own[on] + leak[on]
    ref, other = tmp_path / "host.wav", tmp_path / "guest.wav"
    _noise_wav(ref, host)
    _noise_wav(other, guest)
    return ref, other


def test_cross_speaker_offsets_finds_a_speaker_silent_until_180_s(tmp_path: Path) -> None:
    """The 60 to 150 s window holds none of the guest; later windows that agree find them."""
    ref, other = _late_joiner(tmp_path, (180, 420, 1.25))
    results = cross_speaker_offsets([("Host", [ref]), ("Guest", [other])], analysis_start_sec=60.0)
    guest = results["Guest"]
    assert guest.offset_sec == pytest.approx(1.25, abs=0.002)
    assert guest.window_shift_sec in (180.0, 270.0)
    assert align.cross_speaker_confirmed(guest)


def test_cross_speaker_offsets_rejects_later_windows_that_disagree(tmp_path: Path) -> None:
    """Two later windows confirm lags 150 ms apart: neither is used."""
    ref, other = _late_joiner(tmp_path, (160, 240, 1.25), (240, 330, 1.4))
    results = cross_speaker_offsets([("Host", [ref]), ("Guest", [other])], analysis_start_sec=60.0)
    assert results["Guest"].offset_sec == 0.0


def test_cross_speaker_offsets_wants_two_later_windows_to_agree(tmp_path: Path) -> None:
    """Only the 150 to 240 s window holds enough of the guest: one later window is not enough."""
    ref, other = _late_joiner(tmp_path, (160, 250, 1.25))
    results = cross_speaker_offsets([("Host", [ref]), ("Guest", [other])], analysis_start_sec=60.0)
    guest = results["Guest"]
    assert guest.offset_sec == 0.0
    assert not align.cross_speaker_confirmed(guest)


def _gated(rng: np.random.Generator, x: np.ndarray, sample_rate: int = 8000) -> np.ndarray:
    """Zero about two thirds of ``x`` in 0.5 to 3 s runs, as a gated mic leaves it."""
    out = x.copy()
    t = 0
    while t < out.size:
        run = int(rng.uniform(0.5, 3.0) * sample_rate)
        if rng.random() < 0.66:
            out[t : t + run] = 0.0
        t += run
    return out


def test_clipping_keeps_bleed_between_gated_tracks_that_are_mostly_silent() -> None:
    sr = 8000
    rng = np.random.default_rng(7)
    a = _gated(rng, rng.standard_normal(240 * sr) * 0.05)
    leak = np.concatenate([np.zeros(sr // 2), a])[: a.size] * 0.1
    b = _gated(rng, rng.standard_normal(a.size) * 0.05 + leak)
    assert np.mean(a == 0) > 0.5 and np.mean(b == 0) > 0.5
    guest = align.estimate_offset_from_arrays(
        a,
        b,
        max_lag_sec=180.0,
        sample_rate=sr,
        reference=Path("a"),
        source=Path("b"),
        clip_sigma=align.ROBUST_CLIP_SIGMA,
    )
    assert guest.offset_sec == pytest.approx(0.5, abs=0.002)
    assert (guest.peak_z or 0.0) > 20.0
    assert align.cross_speaker_confirmed(guest)


def test_cross_speaker_offsets_reads_past_one_wav_read_s_cap(tmp_path: Path) -> None:
    """At 96 kHz 24-bit stereo one capped read holds 29 s; the 60 s gate needs the rest."""
    rate = 96000
    rng = np.random.default_rng(2)
    base = rng.integers(-(2**22), 2**22, size=63 * rate).astype("<i4")
    late = np.concatenate([np.zeros(rate // 2, dtype="<i4"), base])[: base.size]

    def write(path: Path, mono: np.ndarray) -> None:
        stereo = np.repeat(mono[:, None], 2, axis=1).reshape(-1)
        with wave.open(str(path), "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(3)
            w.setframerate(rate)
            w.writeframes(stereo.view(np.uint8).reshape(-1, 4)[:, :3].tobytes())

    ref, other = tmp_path / "ref.wav", tmp_path / "late.wav"
    write(ref, base)
    write(other, late)
    guest = cross_speaker_offsets(
        [("Ref", [ref]), ("Late", [other])],
        analysis_start_sec=0.0,
        analysis_duration_sec=62.0,
    )["Late"]
    assert guest.live_sec == pytest.approx(61.5)
    assert guest.offset_sec == pytest.approx(0.5, abs=0.002)


def test_cross_speaker_offsets_does_not_trust_a_short_window(tmp_path: Path) -> None:
    sr = 8000
    rng = np.random.default_rng(4)
    a = rng.standard_normal(30 * sr) * 0.02
    leak = np.concatenate([np.zeros(sr // 2), a])[: a.size] * 0.1
    ref, other = tmp_path / "ref.wav", tmp_path / "other.wav"
    _noise_wav(ref, a)
    _noise_wav(other, rng.standard_normal(a.size) * 0.02 + leak)
    guest = cross_speaker_offsets(
        [("Ref", [ref]), ("Guest", [other])],
        analysis_start_sec=0.0,
        analysis_duration_sec=60.0,
    )["Guest"]
    assert guest.live_sec == pytest.approx(30.0, abs=0.1)
    assert (guest.peak_z or 0.0) > align.CROSS_SPEAKER_MIN_PEAK_Z
    assert guest.offset_sec == 0.0


def test_live_audio_sec_counts_frames_not_samples() -> None:
    sr = 8000
    rng = np.random.default_rng(5)
    speech = rng.standard_normal(10 * sr)
    speech[rng.random(speech.size) < 0.05] = 0.0  # zero crossings and quiet floor
    leak = np.zeros(10 * sr)
    leak[rng.random(leak.size) < 0.01] = 7e-5  # a codec's stray samples in a closed gate
    assert align.live_audio_sec(np.concatenate([speech, leak]), sr) == pytest.approx(10.0)
    assert align.live_audio_sec(np.zeros(sr // 2 + 3), sr) == 0.0
    assert align.live_audio_sec(np.ones(sr // 2 + 3), sr) == pytest.approx((sr // 2 + 3) / sr)


def test_cross_speaker_offsets_confirms_a_60_s_window_of_quiet_16_bit_pcm(
    tmp_path: Path,
) -> None:
    """Quiet 16-bit audio has exact zeros at every level; they are not digital silence."""
    rate = 48000
    rng = np.random.default_rng(6)
    host = rng.standard_normal(65 * rate) * 0.003
    bleed = np.concatenate([np.zeros(rate // 10), host])[: host.size] * 0.1
    ref, other = tmp_path / "host.wav", tmp_path / "guest.wav"
    _noise_wav(ref, host, rate)
    _noise_wav(other, rng.standard_normal(host.size) * 0.003 + bleed, rate)
    guest = cross_speaker_offsets(
        [("Host", [ref]), ("Guest", [other])],
        analysis_start_sec=0.0,
        analysis_duration_sec=align.CROSS_SPEAKER_MIN_LIVE_SEC,
    )["Guest"]
    assert guest.live_sec == pytest.approx(align.CROSS_SPEAKER_MIN_LIVE_SEC)
    assert guest.offset_sec == pytest.approx(0.1, abs=0.002)


def test_cross_speaker_offsets_stops_a_wav_window_at_the_file_end_without_ffmpeg(
    tmp_path: Path,
) -> None:
    sr = 8000
    rng = np.random.default_rng(7)
    host = rng.standard_normal(125 * sr) * 0.05
    bleed = np.concatenate([np.zeros(sr // 10), host])[: host.size] * 0.1
    ref, other = tmp_path / "host.wav", tmp_path / "guest.wav"
    _noise_wav(ref, host)
    _noise_wav(other, rng.standard_normal(host.size) * 0.05 + bleed)
    with patch.object(align, "run", side_effect=AssertionError("ffmpeg ran")):
        guest = cross_speaker_offsets(
            [("Host", [ref]), ("Guest", [other])],
            analysis_start_sec=60.0,
            analysis_duration_sec=90.0,
        )["Guest"]
    assert guest.live_sec == pytest.approx(65.0)
    assert guest.offset_sec == pytest.approx(0.1, abs=0.002)


def test_cross_speaker_offsets_skips_a_wav_that_ends_before_the_window_without_ffmpeg(
    tmp_path: Path,
) -> None:
    sr = 8000
    rng = np.random.default_rng(8)
    host = rng.standard_normal(160 * sr) * 0.05
    bleed = np.concatenate([np.zeros(sr // 10), host])[: host.size] * 0.1
    ref, short, other = tmp_path / "host.wav", tmp_path / "short.wav", tmp_path / "guest.wav"
    _noise_wav(ref, host)
    _noise_wav(short, rng.standard_normal(30 * sr) * 0.05)
    _noise_wav(other, rng.standard_normal(host.size) * 0.05 + bleed)
    with patch.object(align, "run", side_effect=FileNotFoundError("ffmpeg")):
        results = cross_speaker_offsets(
            [("Host", [ref]), ("Short", [short]), ("Guest", [other])],
            analysis_start_sec=60.0,
        )
    assert results["Short"].offset_sec == 0.0
    assert results["Short"].correlation_peak == 0.0
    assert results["Guest"].offset_sec == pytest.approx(0.1, abs=0.002)


@pytest.mark.parametrize("header", ["cut_off_copy", "data_size_past_the_riff_end"])
def test_cross_speaker_offsets_stops_at_the_real_end_of_a_wav_that_claims_more(
    tmp_path: Path, header: str
) -> None:
    sr = 8000
    rng = np.random.default_rng(9)
    host = rng.standard_normal(160 * sr) * 0.05
    bleed = np.concatenate([np.zeros(sr // 10), host])[: host.size] * 0.1
    ref, other = tmp_path / "host.wav", tmp_path / "guest.wav"
    _noise_wav(ref, host)
    _noise_wav(other, rng.standard_normal(host.size) * 0.05 + bleed)
    # 110 s of the 160 s claimed: the first window holds 50 s, under the live-audio bar, so the
    # later windows start past the real end.
    data = bytearray(other.read_bytes())[: 44 + 110 * sr * 2]
    assert data[36:40] == b"data"
    if header == "data_size_past_the_riff_end":  # RIFF size patched, data size left unset
        data[4:8] = (len(data) - 8).to_bytes(4, "little")
        data[40:44] = b"\xff\xff\xff\xff"
    other.write_bytes(bytes(data))
    with patch.object(align, "run", side_effect=AssertionError("ffmpeg ran")):
        guest = cross_speaker_offsets(
            [("Host", [ref]), ("Guest", [other])],
            analysis_start_sec=60.0,
            analysis_duration_sec=90.0,
        )["Guest"]
    assert guest.live_sec == pytest.approx(50.0)
    assert guest.peak_z is not None and guest.peak_z >= align.CROSS_SPEAKER_MIN_PEAK_Z
    assert guest.offset_sec == 0.0  # held: too little live audio to take the lag


@pytest.mark.parametrize(
    ("name", "cut"),
    [("guest.wav", n) for n in (0, 4, 8, 11, 12, 16, 20, 30, 36, 43)]
    + [("guest.mp3", 0), ("guest.m4a", 0)],
)
def test_cross_speaker_offsets_holds_an_empty_or_cut_off_file_without_ffmpeg(
    tmp_path: Path, name: str, cut: int
) -> None:
    """``wave`` raises EOFError or ``wave.Error`` depending on where the header stops; every
    cut before the data chunk is held, as is an empty file of another container."""
    sr = 8000
    ref, other = tmp_path / "host.wav", tmp_path / name
    _noise_wav(ref, np.random.default_rng(10).standard_normal(160 * sr) * 0.05)
    _noise_wav(other, np.zeros(sr))
    other.write_bytes(other.read_bytes()[:cut])
    with patch.object(align, "run", side_effect=AssertionError("ffmpeg ran")):
        guest = cross_speaker_offsets(
            [("Host", [ref]), ("Guest", [other])], analysis_start_sec=60.0
        )["Guest"]
    assert (guest.offset_sec, guest.correlation_peak) == (0.0, 0.0)


def test_cross_speaker_offsets_holds_a_wav_whose_chunk_runs_past_the_riff_end(
    tmp_path: Path,
) -> None:
    """``wave`` raises RuntimeError opening a WAV whose chunk before ``data`` claims more than
    the RIFF chunk holds; ffmpeg finds no data either, so the speaker is held."""
    sr = 8000
    ref, other = tmp_path / "host.wav", tmp_path / "guest.wav"
    _noise_wav(ref, np.random.default_rng(11).standard_normal(160 * sr) * 0.05)
    _noise_wav(other, np.random.default_rng(12).standard_normal(160 * sr) * 0.05)
    data = other.read_bytes()
    junk = b"JUNK" + (0xFFFFFFF0).to_bytes(4, "little")
    other.write_bytes(data[:12] + junk + data[12:])
    with patch.object(align, "run", side_effect=AssertionError("ffmpeg ran")):
        guest = cross_speaker_offsets(
            [("Host", [ref]), ("Guest", [other])], analysis_start_sec=60.0
        )["Guest"]
    assert (guest.offset_sec, guest.correlation_peak) == (0.0, 0.0)


def test_a_wav_with_a_complete_header_is_not_cut_off(tmp_path: Path) -> None:
    whole, float_wav = tmp_path / "whole.wav", tmp_path / "float.wav"
    _noise_wav(whole, np.zeros(10))
    float_wav.write_bytes(whole.read_bytes().replace(b"\x01\x00\x01\x00", b"\x03\x00\x01\x00", 1))
    assert not align.cut_off_audio(whole)
    assert not align.cut_off_audio(float_wav)  # wave refuses it; ffmpeg decodes it
    assert align.cut_off_audio(Path(str(whole) + ".missing")) is False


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


def _stereo_wav(path: Path, seed: int, *, secs: float = 4.0, channels: int = 2) -> None:
    rate = 16000
    x = (np.random.default_rng(seed).standard_normal(int(secs * rate)) * 3000).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(np.repeat(x[:, None], channels, axis=1).tobytes())


def _same_array(a: np.ndarray, b: np.ndarray) -> bool:
    return a.dtype == b.dtype and a.tobytes() == b.tobytes()


def test_reader_matches_load_mono_window_with_one_open(tmp_path: Path) -> None:
    wav = tmp_path / "a.wav"
    _stereo_wav(wav, 1)
    windows = [(0.0, 1.0), (2.5, 1.0), (0.7, 0.25), (3.5, 2.0)]
    with patch.object(align, "open_wav", wraps=align.open_wav) as opened:
        with MonoWindowReader(wav) as reader:
            got = [
                load_mono_window(wav, start_sec=s, duration_sec=d, reader=reader)
                for s, d in windows
            ]
    assert opened.call_count == 1
    for (s, d), arr in zip(windows, got, strict=True):
        assert _same_array(arr, load_mono_window(wav, start_sec=s, duration_sec=d))


def test_reader_reopens_a_replaced_file(tmp_path: Path) -> None:
    wav, other = tmp_path / "a.wav", tmp_path / "b.wav"
    _stereo_wav(wav, 1)
    _stereo_wav(other, 2, channels=1)
    with MonoWindowReader(wav) as reader:
        load_mono_window(wav, duration_sec=1.0, reader=reader)
        os.replace(other, wav)
        got = load_mono_window(wav, duration_sec=1.0, reader=reader)
    assert _same_array(got, load_mono_window(wav, duration_sec=1.0))


def test_reader_missing_and_rejected_files_read_empty(tmp_path: Path) -> None:
    junk = tmp_path / "junk.wav"
    junk.write_bytes(b"not a wav file" * 10)
    with MonoWindowReader(tmp_path / "missing.wav") as missing, MonoWindowReader(junk) as bad:
        for reader in (missing, bad):
            for _ in range(2):
                samples, n = reader.read(duration_sec=1.0, out_rate=8000)
                assert samples.size == 0 and n == 0
            assert reader._wf is None


def test_reader_eof_error_propagates_like_develop(tmp_path: Path) -> None:
    empty = tmp_path / "empty.wav"
    empty.write_bytes(b"")
    with pytest.raises(EOFError):
        load_mono_window(empty, duration_sec=1.0)
    with MonoWindowReader(empty) as reader, pytest.raises(EOFError):
        load_mono_window(empty, duration_sec=1.0, reader=reader)


def test_reader_for_another_path_is_rejected(tmp_path: Path) -> None:
    first, second = tmp_path / "a.wav", tmp_path / "b.wav"
    _stereo_wav(first, 1)
    _stereo_wav(second, 2)
    with MonoWindowReader(first) as reader, pytest.raises(TypeError):
        load_mono_window(second, duration_sec=1.0, reader=reader)

from __future__ import annotations

import contextlib
import dataclasses
import logging
import os
import secrets
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path
from typing import ClassVar
from unittest.mock import MagicMock, patch

import numpy as np
import pytest
from filelock import Timeout as FileLockTimeout

from podcast_mcp.engines import waveform_pyramid as wp
from podcast_mcp.engines.ffmpeg import (
    PCM_STREAM_TIMEOUT_SEC,
    PCM_WINDOW_TIMEOUT_SEC,
    AudioProbe,
    FFmpegEngine,
)
from podcast_mcp.engines.mono_downmix import channel_mean_pan_filter
from podcast_mcp.engines.waveform_levels import spool_levels
from podcast_mcp.engines.waveform_pyramid import (
    BIN_BYTES,
    HEADER_BYTES,
    HEADER_STRUCT,
    LEVEL_STRUCT,
    MAGIC,
    build_pyramid,
    decode_media,
    media_key,
    prune_ref_pyramids,
    pyramid_build_failed,
    pyramid_build_pending,
    pyramid_path,
    read_bins,
    read_meta,
    read_pcm_minmax,
    ref_slug,
    reuse_existing_pyramid,
    schedule_pyramid_build,
    wait_pyramid_jobs,
    write_pyramid,
    write_synthetic_pyramid,
)
from podcast_mcp.util.hardware import cpu_only_profile, use_hardware_profile
from podcast_mcp.util.process import run


def _selected_ffmpeg_available() -> bool:
    from podcast_mcp.util.binaries import resolve_ffmpeg

    return shutil.which(resolve_ffmpeg()) is not None


needs_ffmpeg = pytest.mark.skipif(not _selected_ffmpeg_available(), reason="ffmpeg not available")


def test_selected_ffmpeg_availability_accepts_executable_outside_path(monkeypatch, tmp_path):
    from podcast_mcp.util import binaries

    selected = tmp_path / "cache" / "ffmpeg"
    selected.parent.mkdir()
    selected.write_bytes(b"selected executable")
    monkeypatch.setattr(binaries, "resolve_ffmpeg", lambda: str(selected))
    monkeypatch.setenv("PATH", "")
    selected.chmod(0o755)
    monkeypatch.setattr(
        shutil, "which", lambda command: str(selected) if command == str(selected) else None
    )
    assert _selected_ffmpeg_available() is True


FULL = 32767


# --- Helpers ----------------------------------------------------------------------


def _key() -> str:
    return secrets.token_hex(10)


def _reference_levels(
    data: np.ndarray, *, base_spp: int, factor: int, bins_per_tile: int
) -> list[np.ndarray]:
    """Brute-force per-bin min/max/RMS straight from the samples (float64)."""
    total = len(data)
    if total == 0:
        return [np.zeros((0, 3), dtype=np.int16)]
    levels: list[np.ndarray] = []
    spp = base_spp
    while True:
        n = -(-total // spp)
        out = np.zeros((n, 3), dtype=np.int16)
        for i in range(n):
            seg = data[i * spp : min((i + 1) * spp, total)].astype(np.float64).ravel()
            out[i, 0] = np.clip(np.floor(seg.min() * FULL), -FULL, FULL)
            out[i, 1] = np.clip(np.ceil(seg.max() * FULL), -FULL, FULL)
            out[i, 2] = np.clip(np.round(np.sqrt(np.mean(seg**2)) * FULL), 0, FULL)
        levels.append(out)
        if n <= bins_per_tile:
            return levels
        spp *= factor


def _split(data: np.ndarray, rng: np.random.Generator) -> list[np.ndarray]:
    """Random chunk boundaries so the level-0 carry is exercised."""
    if len(data) < 2:
        return [data]
    cuts = np.sort(rng.integers(1, len(data), size=min(6, len(data) - 1)))
    return [c for c in np.split(data, cuts)]


def _write_int_wav(path: Path, ints: np.ndarray, *, width: int, sr: int = 8000) -> None:
    """Write integer PCM with the stdlib (8-bit stored unsigned, 24-bit packed)."""
    ch = ints.shape[1]
    flat = ints.reshape(-1).astype(np.int64)
    if width == 1:
        raw = (flat + 128).astype(np.uint8).tobytes()
    elif width == 3:
        u = flat & 0xFFFFFF
        raw = np.stack([u & 0xFF, (u >> 8) & 0xFF, (u >> 16) & 0xFF], axis=1).astype(np.uint8)
        raw = raw.tobytes()
    else:
        raw = flat.astype(f"<i{width}").tobytes()
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(ch)
        wf.setsampwidth(width)
        wf.setframerate(sr)
        wf.writeframes(raw)


_GUID_TAIL = bytes.fromhex("000000001000800000aa00389b71")


def _write_raw_wav(
    path: Path,
    data: bytes,
    *,
    channels: int,
    sr: int,
    bits: int,
    fmt_tag: int = 1,
    extensible_sub: int | None = None,
) -> None:
    """Hand-built RIFF/WAVE (float and WAVE_FORMAT_EXTENSIBLE headers)."""
    block = channels * bits // 8
    if extensible_sub is None:
        fmt = struct.pack("<HHIIHH", fmt_tag, channels, sr, sr * block, block, bits)
    else:
        fmt = struct.pack("<HHIIHH", 0xFFFE, channels, sr, sr * block, block, bits)
        guid = struct.pack("<H", extensible_sub) + _GUID_TAIL
        fmt += struct.pack("<HHI", 22, bits, (1 << channels) - 1) + guid
    body = b"WAVE" + b"fmt " + struct.pack("<I", len(fmt)) + fmt
    body += b"data" + struct.pack("<I", len(data)) + data
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)


def _float_wav(tmp_path: Path, frames: int = 3000, ch: int = 2, sr: int = 8000) -> np.ndarray:
    rng = np.random.default_rng(7)
    data = rng.uniform(-0.9, 0.9, size=(frames, ch)).astype(np.float32)
    _write_raw_wav(
        tmp_path / "float.wav", data.astype("<f4").tobytes(), channels=ch, sr=sr, bits=32, fmt_tag=3
    )
    return data


def build_levels(chunks, *, sample_rate: int, channels: int, **knobs: int):
    with tempfile.TemporaryDirectory() as tmp:
        with spool_levels(
            chunks, sample_rate=sample_rate, channels=channels, spool_dir=Path(tmp), **knobs
        ) as spool:
            out = write_pyramid(Path(tmp) / "levels.wfpk", spool, sample_rate=sample_rate)
        meta = read_meta(out)
        levels = [
            np.frombuffer(read_bins(out, meta, idx, 0, lv.bins), dtype="<i2").reshape(-1, 3)
            for idx, lv in enumerate(meta.levels)
        ]
    return meta.total_frames, levels


# --- Format constants -----------------------------------------------------------------


def test_header_and_level_structs_have_spec_sizes():
    assert HEADER_STRUCT.size == 64 == HEADER_BYTES
    assert LEVEL_STRUCT.size == 16
    assert BIN_BYTES == 6
    assert MAGIC == b"WFPK"


# --- build_levels ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("frames", "channels", "scale"),
    [
        (64 * 37 + 13, 3, 0.8),  # partial tail, multichannel
        (64 * 40, 2, 0.5),  # multiple-of-64 boundary
        (64 * 25 + 1, 1, 3.0),  # values above 1.0 clip
        (1, 2, 0.4),
        (17, 1, 0.9),
        (63, 2, 0.7),
    ],
)
def test_build_levels_matches_brute_force(frames, channels, scale):
    rng = np.random.default_rng(frames * 31 + channels)
    data = (rng.standard_normal((frames, channels)) * scale).astype(np.float32)
    total, levels = build_levels(
        _split(data, rng),
        sample_rate=8000,
        channels=channels,
        base_spp=64,
        factor=4,
        bins_per_tile=4,
    )
    ref = _reference_levels(data, base_spp=64, factor=4, bins_per_tile=4)
    assert total == frames
    assert len(levels) == len(ref)
    for got, want in zip(levels, ref, strict=True):
        assert got.dtype == np.int16
        np.testing.assert_array_equal(got[:, :2], want[:, :2])
        assert np.max(np.abs(got[:, 2].astype(int) - want[:, 2].astype(int))) <= 1


def test_build_levels_never_under_reports():
    rng = np.random.default_rng(3)
    data = (rng.standard_normal((64 * 90 + 5, 2)) * 0.3).astype(np.float32)
    _, levels = build_levels([data], sample_rate=8000, channels=2, base_spp=64, bins_per_tile=8)
    spp = 64
    for level in levels:
        for i, (lo, hi, _rms) in enumerate(level):
            seg = data[i * spp : (i + 1) * spp]
            assert lo / FULL <= max(-1.0, float(seg.min()))
            assert hi / FULL >= min(1.0, float(seg.max()))
        spp *= 4


def test_minmax_int16_treats_nan_as_zero_and_inf_as_full_scale():
    data = np.array([[np.nan, 0.5], [-0.25, np.nan], [np.inf, -np.inf]], dtype=np.float32)
    full = wp.INT16_FULL_SCALE
    with np.errstate(invalid="raise"):
        out = wp._minmax_int16(data)
    assert out.tolist() == [[0, 16384], [-8192, 0], [-full, full]]


def test_build_levels_silence_and_nan_are_zero():
    silent = np.zeros((64 * 5 + 3, 2), dtype=np.float32)
    nan = np.full((10, 2), np.nan, dtype=np.float32)
    _, levels = build_levels([silent, nan], sample_rate=8000, channels=2)
    assert not levels[0].any()


def test_build_levels_default_knobs_add_levels_past_one_tile():
    frames = 64 * 4096 + 1
    total, levels = build_levels(
        [np.zeros(frames, dtype=np.float32)], sample_rate=48000, channels=1
    )
    assert total == frames
    assert [len(lv) for lv in levels] == [4097, 1025]


def test_build_levels_empty_gives_one_empty_level():
    total, levels = build_levels([np.zeros((0, 2), dtype=np.float32)], sample_rate=8000, channels=2)
    assert total == 0
    assert len(levels) == 1
    assert levels[0].shape == (0, 3)


def test_build_levels_rejects_bad_input():
    with pytest.raises(ValueError):
        build_levels([], sample_rate=0, channels=1)
    with pytest.raises(ValueError):
        build_levels([np.zeros((4, 3), dtype=np.float32)], sample_rate=8000, channels=2)
    with pytest.raises(ValueError):
        build_levels([], sample_rate=8000, channels=1, factor=1)


# --- write / read --------------------------------------------------------------------------


def _small_pyramid(tmp_path: Path, name: str = "p.wfpk") -> tuple[Path, np.ndarray, list]:
    rng = np.random.default_rng(11)
    data = (rng.standard_normal((64 * 50 + 9, 2)) * 0.4).astype(np.float32)
    with spool_levels(
        [data], sample_rate=16000, channels=2, spool_dir=tmp_path, bins_per_tile=4
    ) as spool:
        out = write_pyramid(tmp_path / name, spool, sample_rate=16000)
    _, levels = build_levels([data], sample_rate=16000, channels=2, bins_per_tile=4)
    return out, data, levels


def test_write_read_round_trip(tmp_path):
    out, data, levels = _small_pyramid(tmp_path)
    meta = read_meta(out)
    assert meta.version == 1
    assert meta.sample_rate == 16000
    assert meta.channels == 2
    assert meta.total_frames == len(data)
    assert meta.base_spp == 64
    assert meta.level_factor == 4
    assert meta.bins_per_tile == 4
    assert meta.header_bytes == 64 + 16 * len(levels)
    assert [lv.spp for lv in meta.levels] == [64 * 4**i for i in range(len(levels))]
    assert [lv.bins for lv in meta.levels] == [len(lv) for lv in levels]
    for idx, level in enumerate(levels):
        raw = read_bins(out, meta, idx, 0, len(level))
        got = np.frombuffer(raw, dtype="<i2").reshape(-1, 3)
        np.testing.assert_array_equal(got, level)
    tail = read_bins(out, meta, 0, len(levels[0]) - 2, 100)
    assert len(tail) == 2 * BIN_BYTES
    assert read_bins(out, meta, 0, len(levels[0]) + 5, 3) == b""
    with pytest.raises(ValueError):
        read_bins(out, meta, len(levels), 0, 1)
    with pytest.raises(ValueError):
        read_bins(out, meta, 0, -1, 1)


def test_write_is_byte_identical_across_runs(tmp_path):
    a, _, _ = _small_pyramid(tmp_path, "a.wfpk")
    b, _, _ = _small_pyramid(tmp_path, "b.wfpk")
    assert a.read_bytes() == b.read_bytes()


def test_empty_pyramid_round_trip(tmp_path):
    with spool_levels([], sample_rate=8000, channels=1, spool_dir=tmp_path) as spool:
        out = write_pyramid(tmp_path / "e.wfpk", spool, sample_rate=8000)
    meta = read_meta(out)
    assert meta.total_frames == 0
    assert [(lv.spp, lv.bins) for lv in meta.levels] == [(64, 0)]
    assert read_bins(out, meta, 0, 0, 16) == b""


def _patch_header(blob: bytearray, field: int, value) -> None:
    fields = list(HEADER_STRUCT.unpack_from(blob, 0))
    fields[field] = value
    blob[:64] = HEADER_STRUCT.pack(*fields)


def _patch_level(blob: bytearray, idx: int, field: int, value) -> None:
    fields = list(LEVEL_STRUCT.unpack_from(blob, 64 + 16 * idx))
    fields[field] = value
    blob[64 + 16 * idx : 80 + 16 * idx] = LEVEL_STRUCT.pack(*fields)


@pytest.mark.parametrize(
    "corrupt",
    [
        pytest.param(lambda b: b.__setitem__(slice(0, 4), b"NOPE"), id="magic"),
        pytest.param(lambda b: _patch_header(b, 1, 2), id="version"),
        pytest.param(lambda b: _patch_header(b, 2, 70), id="header-bytes"),
        pytest.param(lambda b: _patch_header(b, 8, 0), id="level-count"),
        pytest.param(lambda b: _patch_header(b, 10, 8), id="bin-bytes"),
        pytest.param(lambda b: _patch_header(b, 3, 0), id="sample-rate"),
        pytest.param(lambda b: _patch_header(b, 6, 128), id="base-spp"),
        pytest.param(lambda b: _patch_level(b, 1, 0, 64), id="spp-not-monotonic"),
        pytest.param(lambda b: _patch_level(b, 0, 1, 7), id="bins-mismatch"),
        pytest.param(lambda b: _patch_level(b, 0, 2, 10), id="offset-in-header"),
        pytest.param(lambda b: b.__delitem__(slice(len(b) - 6, len(b))), id="truncated-data"),
        pytest.param(lambda b: b.__delitem__(slice(70, len(b))), id="truncated-table"),
        pytest.param(lambda b: b.__delitem__(slice(40, len(b))), id="truncated-header"),
    ],
)
def test_read_meta_rejects_corrupt_files(tmp_path, corrupt):
    out, _, _ = _small_pyramid(tmp_path)
    blob = bytearray(out.read_bytes())
    corrupt(blob)
    out.write_bytes(bytes(blob))
    with pytest.raises(ValueError):
        read_meta(out)


# --- Decode --------------------------------------------------------------------------------


@pytest.mark.parametrize("width", [1, 2, 3, 4])
def test_decode_media_int_wav_widths(tmp_path, width):
    bits = 8 * width
    lo, hi = -(1 << (bits - 1)), (1 << (bits - 1)) - 1
    ints = np.array([[lo, hi], [0, -1], [1, lo + 1], [hi, 0]] * 40, dtype=np.int64)
    path = tmp_path / f"w{width}.wav"
    _write_int_wav(path, ints, width=width, sr=11025)
    sr, ch, chunks = decode_media(path)
    assert (sr, ch) == (11025, 2)
    data = np.concatenate(list(chunks))
    expected = ints.astype(np.float64) / float(1 << (bits - 1))
    np.testing.assert_allclose(data, expected, atol=1e-7)
    assert data.dtype == np.float32
    assert data.min() == -1.0


def test_iter_wav_exact_chunk_multiple(tmp_path):
    path = tmp_path / "w.wav"
    _write_int_wav(path, np.arange(256, dtype=np.int64).reshape(128, 2), width=2)
    info = wp._wav_info(path)
    assert info is not None
    chunks = list(wp._iter_wav(path, info, 64))
    assert [len(c) for c in chunks] == [64, 64]


def test_wav_info_rejects_unsupported_widths(tmp_path):
    path = tmp_path / "s64.wav"
    _write_raw_wav(path, b"\0" * 64, channels=1, sr=8000, bits=64)
    assert wp._wav_info(path) is None
    junk = tmp_path / "junk.wav"
    junk.write_bytes(b"not a riff file")
    assert wp._wav_info(junk) is None


def test_probe_pcm_source_picks_the_read_path_once(tmp_path, monkeypatch):
    wav = tmp_path / "ok.wav"
    _write_int_wav(wav, np.ones((32, 1), dtype=np.int64), width=2)
    source = wp.probe_pcm_source(wav)
    assert source.needs_decode is False
    other = tmp_path / "x.mp3"
    other.write_bytes(b"ID3 not a riff file")
    assert wp.probe_pcm_source(other).needs_decode is True
    with pytest.raises(OSError):
        wp.probe_pcm_source(tmp_path / "missing.m4a")
    expected = read_pcm_minmax(wav, 0, 32)

    def no_reprobe(_path):
        raise AssertionError("WAV header parsed twice")

    monkeypatch.setattr(wp, "_wav_info", no_reprobe)
    np.testing.assert_array_equal(read_pcm_minmax(wav, 0, 32, source=source), expected)
    with pytest.raises(ValueError):
        read_pcm_minmax(other, 0, 32, source=source)


@pytest.mark.parametrize("declared", [0, 0xFFFFFFFF, 4 * 200 + 8])
def test_wav_info_rejects_a_data_size_the_file_does_not_hold(tmp_path, declared):
    path = tmp_path / "bad.wav"
    _write_int_wav(path, np.ones((200, 2), dtype=np.int64), width=2)
    good = wp._wav_info(path)
    assert good is not None and good.frames == 200
    blob = bytearray(path.read_bytes())
    assert blob[36:40] == b"data"
    blob[40:44] = struct.pack("<I", declared)
    path.write_bytes(bytes(blob))
    assert wp._wav_info(path) is None
    eng = MagicMock()
    decode_media(path, engine=eng)
    eng.stream_pcm_f32.assert_called_once()


def test_decode_media_hands_a_timeout_to_the_engine_stream(tmp_path):
    path = tmp_path / "x.mp3"
    path.write_bytes(b"\xff\xfb")
    eng = MagicMock()
    decode_media(path, engine=eng, timeout_sec=60.0)
    eng.stream_pcm_f32.assert_called_once_with(path, timeout_sec=60.0)


def test_wav_info_keeps_an_empty_wav_on_the_fast_path(tmp_path):
    path = tmp_path / "empty.wav"
    _write_int_wav(path, np.zeros((0, 1), dtype=np.int64), width=2)
    info = wp._wav_info(path)
    assert info is not None and info.frames == 0


def test_wav_info_keeps_an_empty_wav_with_trailing_chunks_on_the_fast_path(tmp_path):
    path = tmp_path / "empty-list.wav"
    _write_int_wav(path, np.zeros((0, 2), dtype=np.int64), width=2)
    with path.open("ab") as fh:
        fh.write(b"LIST" + struct.pack("<I", 5) + b"INFOx" + b"\0")  # odd size + pad
        fh.write(b"id3 " + struct.pack("<I", 3) + b"abc")  # odd size, pad missing
    info = wp._wav_info(path)
    assert info is not None and info.frames == 0
    eng = MagicMock()
    _, _, chunks = decode_media(path, engine=eng)
    assert list(chunks) == []
    eng.stream_pcm_f32.assert_not_called()


@pytest.mark.parametrize(
    "tail",
    [
        b"LIST" + struct.pack("<I", 1000) + b"INFO",  # chunk overruns the file
        (b"JUNK" + struct.pack("<I", 0)) * 17,  # more chunks than the walk allows
        b"LIST" + struct.pack("<I", 0) + b"\x01\x00",  # stray bytes after a chunk
    ],
)
def test_wav_info_sends_an_empty_header_with_non_chunk_bytes_to_ffmpeg(tmp_path, tail):
    path = tmp_path / "odd.wav"
    _write_int_wav(path, np.zeros((0, 2), dtype=np.int64), width=2)
    with path.open("ab") as fh:
        fh.write(tail)
    assert wp._wav_info(path) is None


def test_wav_info_rejects_unknown_printable_chunk_after_empty_data(tmp_path):
    path = tmp_path / "false-metadata.wav"
    _write_int_wav(path, np.zeros((0, 1), dtype=np.int64), width=2)
    with path.open("ab") as fh:
        fh.write(b"ABCD" + struct.pack("<I", 4) + b"1234")
    assert wp._wav_info(path) is None


@needs_ffmpeg
def test_decode_media_extensible_wav_falls_back_to_ffmpeg(tmp_path):
    # Python 3.12+ ``wave`` reads extensible *PCM*, so use the float subformat,
    # which every supported version rejects.
    rng = np.random.default_rng(5)
    samples = rng.uniform(-0.9, 0.9, size=(2500, 2)).astype(np.float32)
    path = tmp_path / "ext.wav"
    _write_raw_wav(
        path, samples.astype("<f4").tobytes(), channels=2, sr=8000, bits=32, extensible_sub=3
    )
    assert wp._wav_info(path) is None
    eng = FFmpegEngine()
    with patch.object(eng, "stream_pcm_f32", wraps=eng.stream_pcm_f32) as spy:
        sr, ch, chunks = decode_media(path, engine=eng)
        data = np.concatenate(list(chunks))
    spy.assert_called_once()
    assert (sr, ch) == (8000, 2)
    np.testing.assert_array_equal(data, samples)


@needs_ffmpeg
def test_decode_media_float_wav_and_stream_chunks(tmp_path):
    data = _float_wav(tmp_path)
    sr, ch, chunks = FFmpegEngine().stream_pcm_f32(tmp_path / "float.wav", chunk_frames=1000)
    parts = list(chunks)
    assert (sr, ch) == (8000, 2)
    assert [len(p) for p in parts] == [1000, 1000, 1000]
    np.testing.assert_array_equal(np.concatenate(parts), data)
    sr, ch, chunks = decode_media(tmp_path / "float.wav")
    np.testing.assert_array_equal(np.concatenate(list(chunks)), data)
    with pytest.raises(ValueError):
        FFmpegEngine().stream_pcm_f32(tmp_path / "float.wav", chunk_frames=0)


@needs_ffmpeg
def test_stream_mono_f32_matches_load_mono_full(tmp_path):
    from podcast_mcp.engines.ungated_audio import load_mono_full

    _float_wav(tmp_path)
    path = tmp_path / "float.wav"

    parts = list(FFmpegEngine().stream_mono_f32(path, sample_rate=16000, chunk_frames=1000))

    for part in parts[:-1]:
        assert part.ndim == 1
        assert len(part) == 1000
    assert parts[-1].ndim == 1
    np.testing.assert_array_equal(np.concatenate(parts), load_mono_full(path, sample_rate=16000))


def test_stream_mono_f32_validates_eagerly(tmp_path):
    eng = FFmpegEngine()
    with pytest.raises(ValueError):
        eng.stream_mono_f32(tmp_path / "missing.wav", sample_rate=16000, chunk_frames=0)
    with pytest.raises(ValueError):
        eng.stream_mono_f32(tmp_path / "missing.wav", sample_rate=0, chunk_frames=1000)


@needs_ffmpeg
def test_decode_and_build_mp3(tmp_path):
    eng = FFmpegEngine()
    mp3 = tmp_path / "tone.mp3"
    run(
        [
            eng.ffmpeg,
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1",
            "-ac",
            "2",
            "-ar",
            "44100",
            str(mp3),
        ],
        check=True,
        timeout=60,
    )
    sr, ch, chunks = decode_media(mp3, engine=eng)
    total, levels = build_levels(chunks, sample_rate=sr, channels=ch)
    assert (sr, ch) == (44100, 2)
    assert 44100 <= total <= 44100 + 4096
    assert levels[0][:, 1].max() > 0.05 * FULL
    assert levels[0][:, 0].min() < -0.05 * FULL


@needs_ffmpeg
def test_truncated_mp3_does_not_publish_a_short_pyramid(tmp_path):
    eng = FFmpegEngine()
    full = tmp_path / "full.mp3"
    run(
        [
            eng.ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=4",
            "-q:a",
            "4",
            "-y",
            str(full),
        ],
        check=True,
        timeout=60,
    )
    truncated = tmp_path / "truncated.mp3"
    data = full.read_bytes()
    truncated.write_bytes(data[: len(data) // 2])
    probe = eng.probe(truncated)
    assert probe.duration_sec > 3.9
    key = media_key(truncated.name, truncated.stat().st_size, truncated.stat().st_mtime_ns)
    out = pyramid_path(tmp_path, "track-short", key)
    with pytest.raises(RuntimeError, match="short"):
        build_pyramid("track:short", key, truncated, out)
    assert not out.exists()


@needs_ffmpeg
@pytest.mark.parametrize("offset", [0, 3])
def test_timestamp_gapped_audio_keeps_packed_pcm_waveform(tmp_path, offset):
    eng = FFmpegEngine()
    audio = tmp_path / "gapped.m4a"
    run(
        [
            eng.ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=4",
            "-af",
            f"aselect='not(between(t,1,2))',asetpts=PTS+{offset}/TB",
            "-c:a",
            "aac",
            "-y",
            str(audio),
        ],
        check=True,
        timeout=60,
    )
    probe = eng.probe(audio)
    assert probe.audio_duration_sec is not None
    assert 3.9 < probe.audio_duration_sec < 4.1
    raw = run(
        [eng.ffmpeg, "-v", "error", "-i", str(audio), "-f", "f32le", "pipe:1"],
        capture_output=True,
        check=True,
        timeout=60,
    ).stdout
    expected_frames = len(raw) // (4 * probe.channels)
    assert 2.9 < expected_frames / probe.sample_rate < 3.1
    key = media_key(audio.name, audio.stat().st_size, audio.stat().st_mtime_ns)
    out = pyramid_path(tmp_path, "track-gap", key)
    build_pyramid("track:gap", key, audio, out)
    meta = read_meta(out)
    assert meta.total_frames == expected_frames
    samples = np.frombuffer(raw, dtype="<f4").reshape(-1, probe.channels)
    _, expected_levels = build_levels(
        [samples], sample_rate=probe.sample_rate, channels=probe.channels
    )
    assert read_bins(out, meta, 0, 0, meta.levels[0].bins) == expected_levels[0].tobytes()


@needs_ffmpeg
def test_estimated_vbr_mp3_remains_buildable(tmp_path):
    eng = FFmpegEngine()
    audio = tmp_path / "estimated.mp3"
    run(
        [
            eng.ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=44100:cl=mono:d=3",
            "-f",
            "lavfi",
            "-i",
            "anoisesrc=d=1:r=44100:seed=3",
            "-filter_complex",
            "[0:a][1:a]concat=n=2:v=0:a=1",
            "-q:a",
            "4",
            "-write_xing",
            "0",
            "-y",
            str(audio),
        ],
        check=True,
        timeout=60,
    )
    probe = eng.probe(audio)
    assert probe.duration_estimated is False
    assert probe.audio_duration_sec is None
    assert 3.9 < probe.duration_sec < 4.2
    key = media_key(audio.name, audio.stat().st_size, audio.stat().st_mtime_ns)
    out = pyramid_path(tmp_path, "track-estimated", key)
    build_pyramid("track:estimated", key, audio, out)
    meta = read_meta(out)
    assert 3.9 < meta.total_frames / meta.sample_rate < 4.2


@needs_ffmpeg
def test_audio_shorter_than_video_uses_audio_duration_for_decode_check(tmp_path):
    eng = FFmpegEngine()
    audio = tmp_path / "video-with-short-audio.mp4"
    run(
        [
            eng.ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=16x16:r=1:d=8",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=4",
            "-c:v",
            "mpeg4",
            "-c:a",
            "aac",
            "-y",
            str(audio),
        ],
        check=True,
        timeout=60,
    )
    probe = eng.probe(audio)
    assert 3.9 < probe.duration_sec < 4.2
    assert probe.audio_duration_sec is not None
    assert 3.9 < probe.audio_duration_sec < 4.2
    key = media_key(audio.name, audio.stat().st_size, audio.stat().st_mtime_ns)
    out = pyramid_path(tmp_path, "track-video", key)
    build_pyramid("track:video", key, audio, out)
    assert 3.9 < read_meta(out).total_frames / read_meta(out).sample_rate < 4.2


@needs_ffmpeg
@pytest.mark.parametrize("truncate", [False, True])
def test_audio_offset_with_video_does_not_mask_a_short_decode(tmp_path, truncate):
    eng = FFmpegEngine()
    full = tmp_path / "offset-video.mp4"
    run(
        [
            eng.ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=c=black:s=16x16:r=1:d=8",
            "-itsoffset",
            "3",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=4",
            "-c:v",
            "mpeg4",
            "-c:a",
            "aac",
            "-movflags",
            "faststart",
            "-y",
            str(full),
        ],
        check=True,
        timeout=60,
    )
    audio = full
    if truncate:
        audio = tmp_path / "short-offset-video.mp4"
        data = full.read_bytes()
        audio.write_bytes(data[: len(data) * 7 // 10])
    probe = eng.probe(audio)
    assert probe.audio_duration_sec is not None
    assert 3.9 < probe.audio_duration_sec < 4.2
    raw = run(
        [eng.ffmpeg, "-v", "error", "-i", str(audio), "-f", "f32le", "pipe:1"],
        capture_output=True,
        check=True,
        timeout=60,
    ).stdout
    expected_frames = len(raw) // (4 * probe.channels)
    key = media_key(audio.name, audio.stat().st_size, audio.stat().st_mtime_ns)
    out = pyramid_path(tmp_path, "track-offset-video", key)
    if truncate:
        assert expected_frames / probe.sample_rate < 3
        with pytest.raises(RuntimeError, match="short"):
            build_pyramid("track:offset-video", key, audio, out)
        assert not out.exists()
    else:
        build_pyramid("track:offset-video", key, audio, out)
        assert read_meta(out).total_frames == expected_frames


@needs_ffmpeg
@pytest.mark.parametrize("declared_padding_sec", [None, 0.152])
def test_low_rate_mp3_encoder_padding_is_not_a_short_decode(tmp_path, declared_padding_sec):
    eng = FFmpegEngine()
    audio = tmp_path / "low-rate.mp3"
    run(
        [
            eng.ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1",
            "-ar",
            "8000",
            "-q:a",
            "4",
            "-y",
            str(audio),
        ],
        check=True,
        timeout=60,
    )
    probe = eng.probe(audio)
    raw = run(
        [eng.ffmpeg, "-v", "error", "-i", str(audio), "-f", "f32le", "pipe:1"],
        capture_output=True,
        check=True,
        timeout=60,
    ).stdout
    expected_frames = len(raw) // (4 * probe.channels)
    assert expected_frames == probe.sample_rate
    samples = np.frombuffer(raw, dtype="<f4").reshape(-1, probe.channels)
    _, expected_levels = build_levels(
        [samples], sample_rate=probe.sample_rate, channels=probe.channels
    )
    key = media_key(audio.name, audio.stat().st_size, audio.stat().st_mtime_ns)
    out = pyramid_path(tmp_path, "track-low", key)
    if declared_padding_sec is None:
        build_pyramid("track:low", key, audio, out)
    else:
        padded_duration = expected_frames / probe.sample_rate + declared_padding_sec
        padded_probe = AudioProbe(
            duration_sec=padded_duration,
            sample_rate=probe.sample_rate,
            channels=probe.channels,
            audio_duration_sec=padded_duration,
            audio_start_sec=0.0,
            rebases_audio_reads=False,
        )
        with patch.object(FFmpegEngine, "probe", return_value=padded_probe):
            build_pyramid("track:low", key, audio, out)
    meta = read_meta(out)
    assert meta.total_frames == expected_frames
    assert read_bins(out, meta, 0, 0, meta.levels[0].bins) == expected_levels[0].tobytes()


@needs_ffmpeg
def test_audio_start_offset_without_stream_duration_is_accepted(tmp_path):
    eng = FFmpegEngine()
    audio = tmp_path / "offset.mka"
    run(
        [
            eng.ffmpeg,
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=4",
            "-af",
            "asetpts=PTS+3/TB",
            "-c:a",
            "flac",
            "-y",
            str(audio),
        ],
        check=True,
        timeout=60,
    )
    probe = eng.probe(audio)
    assert 3.9 < probe.duration_sec < 4.2
    assert probe.audio_duration_sec is None
    key = media_key(audio.name, audio.stat().st_size, audio.stat().st_mtime_ns)
    out = pyramid_path(tmp_path, "track-offset", key)
    build_pyramid("track:offset", key, audio, out)
    assert 3.9 < read_meta(out).total_frames / read_meta(out).sample_rate < 4.1


# --- read_pcm_minmax -----------------------------------------------------------------------


def test_read_pcm_minmax_wav_edges(tmp_path):
    rng = np.random.default_rng(9)
    ints = rng.integers(-30000, 30000, size=(500, 2), dtype=np.int64)
    path = tmp_path / "m.wav"
    _write_int_wav(path, ints, width=2)
    f = ints.astype(np.float64) / 32768.0
    want_lo = np.floor(f.min(axis=1) * FULL)
    want_hi = np.ceil(f.max(axis=1) * FULL)

    head = read_pcm_minmax(path, 0, 10)
    assert head.dtype == np.int16
    np.testing.assert_array_equal(head[:, 0], want_lo[:10])
    np.testing.assert_array_equal(head[:, 1], want_hi[:10])
    tail = read_pcm_minmax(path, 495, 100)
    assert tail.shape == (5, 2)
    np.testing.assert_array_equal(tail[:, 1], want_hi[495:])
    assert read_pcm_minmax(path, 900, 10).shape == (0, 2)
    with pytest.raises(ValueError):
        read_pcm_minmax(path, -1, 10)
    cap = wp.PCM_WINDOW_MAX_BLOCKS * 65536
    assert read_pcm_minmax(path, 0, cap).shape == (500, 2)
    with pytest.raises(ValueError, match="exceeds"):
        read_pcm_minmax(path, 0, cap + 1)


@needs_ffmpeg
def test_read_pcm_minmax_ffmpeg_window(tmp_path):
    data = _float_wav(tmp_path)
    path = tmp_path / "float.wav"
    f = data.astype(np.float64)
    lo = np.floor(f.min(axis=1) * FULL)
    hi = np.ceil(f.max(axis=1) * FULL)

    mid = read_pcm_minmax(path, 1000, 500, sample_rate=8000, channels=2)
    np.testing.assert_array_equal(mid[:, 0], lo[1000:1500])
    np.testing.assert_array_equal(mid[:, 1], hi[1000:1500])
    head = read_pcm_minmax(path, 0, 7)  # probes sample rate / channels
    np.testing.assert_array_equal(head[:, 1], hi[:7])
    tail = read_pcm_minmax(path, 2990, 100, sample_rate=8000, channels=2)
    assert tail.shape == (10, 2)
    np.testing.assert_array_equal(tail[:, 0], lo[2990:])


def test_decode_window_f32_validates_and_short_circuits(tmp_path):
    eng = FFmpegEngine()
    assert eng.decode_window_f32(tmp_path / "x.wav", 0, 0, 8000, 2).shape == (0, 2)
    with pytest.raises(ValueError):
        eng.decode_window_f32(tmp_path / "x.wav", -1, 10, 8000, 2)


# --- ffmpeg process lifecycle (mocked) ------------------------------------------------------


class _FakeProc:
    """popen stand-in whose stdout blocks until killed (or serves canned bytes)."""

    def __init__(self, payload: bytes | None = None, code: int = 0) -> None:
        self.killed = threading.Event()
        self._payload = payload
        self._code = code
        self.stdout = MagicMock()
        self.stdout.read.side_effect = self._read
        self.kill = MagicMock(side_effect=self.killed.set)

    def _read(self, n: int) -> bytes:
        if self._payload is None:
            self.killed.wait(timeout=5)
            return b""
        out, self._payload = self._payload[:n], self._payload[n:]
        return out

    def poll(self):
        return -9 if self.killed.is_set() else (self._code if self._payload == b"" else None)

    def wait(self):
        return -9 if self.killed.is_set() else self._code


class _ImmediateTimer:
    instances: ClassVar[list[_ImmediateTimer]] = []

    def __init__(self, interval, fn):
        self.interval = interval
        self.fn = fn
        self.cancelled = False
        self.daemon = False
        _ImmediateTimer.instances.append(self)

    def start(self):
        self.fn()

    def cancel(self):
        self.cancelled = True


def _probe(*_a, **_k):
    return AudioProbe(
        duration_sec=0.0,
        sample_rate=8000,
        channels=1,
        audio_start_sec=0.0,
        rebases_audio_reads=False,
    )


@pytest.mark.parametrize(
    "progress",
    [
        b"",
        b"out_time_us=invalid\nprogress=end\n",
        b"out_time_us=2000000\nprogress=continue\n",
        b"out_time_us=2000000\nprogress=continue\nout_time_us=invalid\nprogress=end\n",
    ],
)
def test_complete_decode_requires_final_timestamp_evidence(tmp_path, progress):
    proc = _FakeProc(np.ones(16000, dtype="<f4").tobytes())
    proc.wait = MagicMock(wraps=proc.wait)
    eng = FFmpegEngine()

    def spawn(_argv, *, stdout, stderr):
        stderr.write(progress)
        stderr.flush()
        return proc

    with (
        patch.object(
            eng,
            "probe",
            return_value=AudioProbe(
                duration_sec=2,
                sample_rate=8000,
                channels=1,
                audio_duration_sec=2,
                audio_start_sec=0.0,
                rebases_audio_reads=False,
            ),
        ),
        patch("podcast_mcp.engines.ffmpeg.runtime.popen", side_effect=spawn),
    ):
        _, _, chunks = eng.stream_pcm_f32(tmp_path / "tone.m4a")
        with pytest.raises(RuntimeError, match="timestamp"):
            list(chunks)
    assert proc.wait.call_count >= 2
    assert proc.poll() == 0


def test_stream_timeout_sec_overrides_the_default_watchdog(tmp_path):
    proc = _FakeProc()
    _ImmediateTimer.instances.clear()
    eng = FFmpegEngine()
    with (
        patch.object(FFmpegEngine, "probe", side_effect=_probe),
        patch("podcast_mcp.engines.ffmpeg.runtime.popen", return_value=proc),
        patch("podcast_mcp.engines.ffmpeg.threading.Timer", _ImmediateTimer),
    ):
        _, _, chunks = eng.stream_pcm_f32(tmp_path / "stuck.wav", timeout_sec=60.0)
        with pytest.raises(RuntimeError, match=r"killed by the 60 s watchdog"):
            list(chunks)
    assert _ImmediateTimer.instances[0].interval == 60.0


def test_stream_timer_kills_stuck_process(tmp_path):
    proc = _FakeProc()
    _ImmediateTimer.instances.clear()
    eng = FFmpegEngine()
    with (
        patch.object(FFmpegEngine, "probe", side_effect=_probe),
        patch("podcast_mcp.engines.ffmpeg.runtime.popen", return_value=proc) as popen,
        patch("podcast_mcp.engines.ffmpeg.threading.Timer", _ImmediateTimer),
    ):
        _, _, chunks = eng.stream_pcm_f32(tmp_path / "stuck.wav")
        with pytest.raises(RuntimeError, match=r"exit -9\); killed by the 600 s watchdog"):
            list(chunks)
    proc.kill.assert_called()
    timer = _ImmediateTimer.instances[0]
    assert timer.interval == PCM_STREAM_TIMEOUT_SEC == 600.0
    assert timer.cancelled
    argv = popen.call_args[0][0]
    assert argv[:9] == [
        eng.ffmpeg,
        "-nostdin",
        "-hide_banner",
        "-v",
        "error",
        "-protocol_whitelist",
        "file,crypto,data",
        "-threads",
        "1",
    ]
    assert argv[-7:] == ["-f", "f32le", "-ac", "1", "-ar", "8000", "pipe:1"]


def _write_dual_mono_wav(path: Path, rate: int = 8000) -> None:
    t = np.linspace(0, 1, rate, endpoint=False)
    sig = (0.25 * np.sin(2 * np.pi * 440 * t)).astype(np.float32)
    stereo = np.column_stack([sig, sig])
    with wave.open(str(path), "w") as w:
        w.setnchannels(2)
        w.setsampwidth(2)
        w.setframerate(rate)
        pcm = (stereo * 32767).astype(np.int16)
        w.writeframes(pcm.tobytes())


def test_read_pcm_f32_chains_asetpts_onto_existing_af_filter(tmp_path):
    eng = FFmpegEngine()
    dual = tmp_path / "dual.wav"
    _write_dual_mono_wav(dual)
    argv = eng._pcm_f32_argv(dual, 8000, 1)
    proc = _FakeProc(b"")

    def spawn(captured_argv, *, stdout, stderr):
        stderr.write(b"out_time_us=2000000\nprogress=end\n")
        return proc

    with patch("podcast_mcp.engines.ffmpeg.runtime.popen", side_effect=spawn) as popen:
        list(
            FFmpegEngine._read_pcm_f32(
                argv,
                1,
                chunk_frames=100,
                timeout_sec=30.0,
                expected_duration_sec=2.0,
            )
        )

    final = popen.call_args[0][0]
    assert final.count("-af") == 1
    pan = channel_mean_pan_filter(2)
    assert final[final.index("-af") + 1] == f"{pan},asetpts=PTS-STARTPTS"
    assert "-progress" in final


def test_window_trims_by_timestamp_and_uses_short_timer(tmp_path):
    payload = np.arange(20, dtype="<f4").tobytes()
    proc = _FakeProc(payload)
    _ImmediateTimer.instances.clear()

    class _LazyTimer(_ImmediateTimer):
        def start(self):
            pass

    eng = FFmpegEngine()
    with (
        patch.object(FFmpegEngine, "audio_start_sec", return_value=0.0),
        patch("podcast_mcp.engines.ffmpeg.runtime.popen", return_value=proc) as popen,
        patch("podcast_mcp.engines.ffmpeg.threading.Timer", _LazyTimer),
    ):
        out = eng.decode_window_f32(tmp_path / "a.wav", 800, 4, 8000, 2)
    assert out.shape == (4, 2)
    np.testing.assert_array_equal(out.ravel(), np.arange(8, dtype=np.float32))
    argv = popen.call_args[0][0]
    # 0.1 s is inside the seek pre-roll, so the decode starts at 0 and trims by timestamp.
    assert argv.index("-ss") > argv.index("-i")
    assert argv[argv.index("-ss") + 1] == "0.100000"
    assert "-t" in argv
    assert _ImmediateTimer.instances[0].interval == PCM_WINDOW_TIMEOUT_SEC == 30.0
    proc.kill.assert_called_once()  # stopped once the window was full


def test_stream_close_kills_running_process(tmp_path):
    proc = _FakeProc(b"\0" * 4 * 10_000)

    class _LazyTimer(_ImmediateTimer):
        def start(self):
            pass

    eng = FFmpegEngine()
    with (
        patch.object(FFmpegEngine, "probe", side_effect=_probe),
        patch("podcast_mcp.engines.ffmpeg.runtime.popen", return_value=proc),
        patch("podcast_mcp.engines.ffmpeg.threading.Timer", _LazyTimer),
    ):
        _, _, chunks = eng.stream_pcm_f32(tmp_path / "a.wav", chunk_frames=100)
        assert len(next(chunks)) == 100
        chunks.close()
    proc.kill.assert_called_once()


def test_stream_watchdog_is_disarmed_while_the_consumer_holds_a_chunk(tmp_path):
    proc = _FakeProc(np.ones(250, dtype="<f4").tobytes())
    _ImmediateTimer.instances.clear()

    class _LazyTimer(_ImmediateTimer):
        def start(self):
            pass

    eng = FFmpegEngine()
    with (
        patch.object(FFmpegEngine, "probe", side_effect=_probe),
        patch("podcast_mcp.engines.ffmpeg.runtime.popen", return_value=proc),
        patch("podcast_mcp.engines.ffmpeg.threading.Timer", _LazyTimer),
    ):
        _, _, chunks = eng.stream_pcm_f32(tmp_path / "a.wav", chunk_frames=100)
        assert len(next(chunks)) == 100
        # One watchdog per chunk, already cancelled while the consumer works.
        assert len(_ImmediateTimer.instances) == 1
        assert _ImmediateTimer.instances[0].cancelled
        assert [len(c) for c in chunks] == [100, 50]
    assert len(_ImmediateTimer.instances) == 3
    assert all(t.cancelled for t in _ImmediateTimer.instances)
    assert all(t.interval == PCM_STREAM_TIMEOUT_SEC for t in _ImmediateTimer.instances)


@pytest.mark.parametrize("code", [0, 1])
def test_stream_watchdog_that_fires_after_the_read_is_ignored(tmp_path, code):
    proc = _FakeProc(np.ones(250, dtype="<f4").tobytes(), code=code)
    _ImmediateTimer.instances.clear()

    class _LateTimer(_ImmediateTimer):
        """Fires in the gap between the read finishing and ``cancel()``."""

        def start(self):
            pass

        def cancel(self):
            self.fn()
            super().cancel()

    eng = FFmpegEngine()
    with (
        patch.object(FFmpegEngine, "probe", side_effect=_probe),
        patch("podcast_mcp.engines.ffmpeg.runtime.popen", return_value=proc),
        patch("podcast_mcp.engines.ffmpeg.threading.Timer", _LateTimer),
    ):
        _, _, chunks = eng.stream_pcm_f32(tmp_path / "a.wav", chunk_frames=100)
        if code == 0:
            assert [len(c) for c in chunks] == [100, 100, 50]
        else:
            with pytest.raises(RuntimeError, match=r"exit 1\)") as err:
                list(chunks)
            assert "watchdog" not in str(err.value)
    proc.kill.assert_not_called()


def test_stream_stale_watchdog_after_the_next_arm_is_ignored(tmp_path):
    proc = _FakeProc(np.ones(250, dtype="<f4").tobytes())
    _ImmediateTimer.instances.clear()

    class _StaleTimer(_ImmediateTimer):
        """Arming a chunk first runs the previous chunk's late callback."""

        def start(self):
            if len(_ImmediateTimer.instances) > 1:
                _ImmediateTimer.instances[-2].fn()

    eng = FFmpegEngine()
    with (
        patch.object(FFmpegEngine, "probe", side_effect=_probe),
        patch("podcast_mcp.engines.ffmpeg.runtime.popen", return_value=proc),
        patch("podcast_mcp.engines.ffmpeg.threading.Timer", _StaleTimer),
    ):
        _, _, chunks = eng.stream_pcm_f32(tmp_path / "a.wav", chunk_frames=100)
        assert [len(c) for c in chunks] == [100, 100, 50]
    assert len(_ImmediateTimer.instances) == 3
    proc.kill.assert_not_called()


def test_stream_failure_reports_the_stderr_tail(tmp_path):
    def _popen(argv, *, stdout, stderr):
        stderr.write(b"x" * 5000 + b"\nmoov atom not found\n")
        return _FakeProc(b"", code=1)

    class _LazyTimer(_ImmediateTimer):
        def start(self):
            pass

    eng = FFmpegEngine()
    with (
        patch.object(FFmpegEngine, "probe", side_effect=_probe),
        patch("podcast_mcp.engines.ffmpeg.runtime.popen", side_effect=_popen),
        patch("podcast_mcp.engines.ffmpeg.threading.Timer", _LazyTimer),
    ):
        _, _, chunks = eng.stream_pcm_f32(tmp_path / "a.wav")
        with pytest.raises(RuntimeError, match=r"exit 1\)") as exc:
            list(chunks)
    msg = str(exc.value)
    assert msg.endswith("moov atom not found")
    assert "watchdog" not in msg
    assert len(msg) < 2200  # only the last PCM_STDERR_TAIL_BYTES


def test_stream_clean_eof_and_missing_pipe(tmp_path):
    proc = _FakeProc(np.ones(150, dtype="<f4").tobytes())
    empty = _FakeProc(b"")

    class _LazyTimer(_ImmediateTimer):
        def start(self):
            pass

    eng = FFmpegEngine()
    with (
        patch.object(FFmpegEngine, "probe", side_effect=_probe),
        patch.object(FFmpegEngine, "audio_start_sec", return_value=0.0),
        patch("podcast_mcp.engines.ffmpeg.threading.Timer", _LazyTimer),
    ):
        with patch("podcast_mcp.engines.ffmpeg.runtime.popen", return_value=proc):
            _, _, chunks = eng.stream_pcm_f32(tmp_path / "a.wav", chunk_frames=100)
            assert [len(c) for c in chunks] == [100, 50]
        proc.kill.assert_not_called()
        with patch("podcast_mcp.engines.ffmpeg.runtime.popen", return_value=empty):
            assert eng.decode_window_f32(tmp_path / "a.wav", 0, 10, 8000, 1).shape == (0, 1)
        empty.stdout = None
        with patch("podcast_mcp.engines.ffmpeg.runtime.popen", return_value=empty):
            _, _, chunks = eng.stream_pcm_f32(tmp_path / "a.wav")
            with pytest.raises(RuntimeError, match="stdout"):
                list(chunks)


# --- Keys, paths, prune, reuse -----------------------------------------------------------


def test_media_key_is_20_hex_and_tracks_path_size_mtime():
    key = media_key("raw/host.wav", 100, 5)
    assert len(key) == 20
    assert int(key, 16) >= 0
    assert key == media_key("raw/host.wav", 100, 5)
    assert key != media_key("raw/host.wav", 101, 5)
    assert key != media_key("raw/host.wav", 100, 6)
    assert key != media_key("raw/guest.wav", 100, 5)


def test_media_key_invalidates_pyramids_from_the_old_build_policy():
    old = wp.hashlib.sha256(b"1|raw/host.wav|100|5").hexdigest()[:20]
    key = media_key("raw/host.wav", 100, 5)
    assert len(key) == 20
    assert int(key, 16) >= 0
    assert key != old


def test_ref_slug_and_pyramid_path(tmp_path):
    assert ref_slug("track", "host_1") == "track-host_1"
    hashed = ref_slug("source", "../weird id")
    assert hashed.startswith("source-h")
    assert len(hashed) == len("source-h") + 12
    key = _key()
    path = pyramid_path(tmp_path, hashed, key)
    assert path == (tmp_path / f"{hashed}.{key}.wfpk").resolve()
    with pytest.raises(ValueError):
        pyramid_path(tmp_path, "../evil", key)
    with pytest.raises(ValueError):
        pyramid_path(tmp_path, "track-a", "NOTAKEY")


def test_prune_keeps_live_and_previous_and_old_tmp(tmp_path):
    live, prev, old = _key(), _key(), _key()
    now = time.time()
    files = {}
    for key, age in ((live, 300), (prev, 100), (old, 200)):
        p = tmp_path / f"track-a.{key}.wfpk"
        p.write_bytes(b"x")
        os.utime(p, (now - age, now - age))
        files[key] = p
    other = tmp_path / f"track-b.{old}.wfpk"
    other.write_bytes(b"x")
    odd = tmp_path / "track-a.notakey.wfpk"
    odd.write_bytes(b"x")
    stale_tmp = tmp_path / ".track-a.x.wfpk.abc.tmp"
    stale_tmp.write_bytes(b"")
    os.utime(stale_tmp, (now - 2 * 86400, now - 2 * 86400))
    fresh_tmp = tmp_path / ".track-a.y.wfpk.def.tmp"
    fresh_tmp.write_bytes(b"")

    prune_ref_pyramids(tmp_path, "track-a", live)

    assert files[live].exists()
    assert files[prev].exists()
    assert not files[old].exists()
    assert other.exists()
    assert odd.exists()
    assert not stale_tmp.exists()
    assert fresh_tmp.exists()


def test_reuse_existing_pyramid_links_or_copies(tmp_path):
    out_src, _, _ = _small_pyramid(tmp_path)
    key = _key()
    src = tmp_path / f"track-a.{key}.wfpk"
    out_src.rename(src)
    out = tmp_path / f"source-s1.{key}.wfpk"
    assert reuse_existing_pyramid(tmp_path, _key(), tmp_path / "none.wfpk") is False
    assert reuse_existing_pyramid(tmp_path, key, out) is True
    assert out.stat().st_ino == src.stat().st_ino
    assert reuse_existing_pyramid(tmp_path, key, out) is True  # already there

    copied = tmp_path / f"stem-t1.{key}.wfpk"
    with patch("podcast_mcp.engines.waveform_pyramid.os.link", side_effect=OSError("xdev")):
        assert reuse_existing_pyramid(tmp_path, key, copied) is True
    assert copied.read_bytes() == src.read_bytes()
    assert copied.stat().st_ino != src.stat().st_ino


def test_reuse_replaces_a_corrupt_target_and_skips_corrupt_candidates(tmp_path):
    src, _, _ = _small_pyramid(tmp_path)
    key = _key()
    good = tmp_path / f"track-a.{key}.wfpk"
    src.rename(good)
    out = tmp_path / f"source-s1.{key}.wfpk"
    out.write_bytes(b"torn")
    assert reuse_existing_pyramid(tmp_path, key, out) is True
    assert out.read_bytes() == good.read_bytes()
    assert out.stat().st_ino != good.stat().st_ino  # replaced by an atomic copy, not linked
    read_meta(out)

    bad_key = _key()
    (tmp_path / f"track-b.{bad_key}.wfpk").write_bytes(b"junk")
    target = tmp_path / f"source-s2.{bad_key}.wfpk"
    assert reuse_existing_pyramid(tmp_path, bad_key, target) is False
    assert not target.exists()

    stuck = tmp_path / f"source-s3.{bad_key}.wfpk"
    stuck.write_bytes(b"torn")
    assert reuse_existing_pyramid(tmp_path, bad_key, stuck) is False
    assert stuck.read_bytes() == b"torn"  # left for the rebuild to replace

    raced = tmp_path / f"track-z.{key}.wfpk"
    with patch("podcast_mcp.engines.waveform_pyramid.os.link", side_effect=FileExistsError()):
        assert reuse_existing_pyramid(tmp_path, key, raced) is True

    failed = tmp_path / f"track-y.{key}.wfpk"
    with (
        patch("podcast_mcp.engines.waveform_pyramid.os.link", side_effect=OSError("xdev")),
        patch("podcast_mcp.engines.waveform_pyramid._copy_into", side_effect=OSError("io")),
    ):
        assert reuse_existing_pyramid(tmp_path, key, failed) is False
    assert not failed.exists()


# --- Synthetic pyramids ------------------------------------------------------------------------


def test_reuse_never_unlinks_a_target_published_mid_check(tmp_path):
    src, _, _ = _small_pyramid(tmp_path)
    good_bytes = src.read_bytes()
    src.unlink()
    key = _key()
    out = tmp_path / f"source-s1.{key}.wfpk"
    out.write_bytes(b"torn")
    real_valid = wp._valid_pyramid

    def _racing(path):
        ok = real_valid(path)
        if path == out and not ok:
            out.write_bytes(good_bytes)  # another build publishes a valid file now
        return ok

    with patch.object(wp, "_valid_pyramid", side_effect=_racing):
        assert reuse_existing_pyramid(tmp_path, key, out) is False  # caller rebuilds over it
    assert out.read_bytes() == good_bytes  # the published file was not unlinked
    read_meta(out)


def test_write_synthetic_pyramid_is_deterministic_and_speech_like(tmp_path):
    a = write_synthetic_pyramid(
        tmp_path / "a.wfpk", sample_rate=48000, total_frames=48000 * 60, seed=4
    )
    b = write_synthetic_pyramid(
        tmp_path / "b.wfpk", sample_rate=48000, total_frames=48000 * 60, seed=4
    )
    c = write_synthetic_pyramid(
        tmp_path / "c.wfpk", sample_rate=48000, total_frames=48000 * 60, seed=5
    )
    assert a.read_bytes() == b.read_bytes()
    assert a.read_bytes() != c.read_bytes()
    meta = read_meta(a)
    assert meta.channels == 1
    assert [lv.bins for lv in meta.levels] == [45000, 11250, 2813]
    bins = np.frombuffer(read_bins(a, meta, 0, 0, 45000), dtype="<i2").reshape(-1, 3)
    peak = bins[:, 1].astype(int)
    assert peak.max() > 0.1 * FULL
    assert (peak < 0.01 * FULL).mean() > 0.05  # pauses between phrases
    assert (bins[:, 0] <= 0).all()
    assert (bins[:, 2] <= bins[:, 1]).all()


def test_write_synthetic_pyramid_silent_and_empty(tmp_path):
    silent = write_synthetic_pyramid(
        tmp_path / "s.wfpk", sample_rate=8000, total_frames=8000, seed=1, silent=True
    )
    meta = read_meta(silent)
    assert not any(read_bins(silent, meta, 0, 0, meta.levels[0].bins))
    empty = write_synthetic_pyramid(tmp_path / "e.wfpk", sample_rate=8000, total_frames=0, seed=1)
    assert read_meta(empty).levels[0].bins == 0
    with pytest.raises(ValueError):
        write_synthetic_pyramid(tmp_path / "x.wfpk", sample_rate=0, total_frames=1, seed=1)


# --- build_pyramid and the job pool -------------------------------------------------------


def _wav_media(tmp_path: Path) -> Path:
    rng = np.random.default_rng(2)
    path = tmp_path / "raw" / "host.wav"
    path.parent.mkdir()
    _write_int_wav(path, rng.integers(-9000, 9000, size=(64 * 300, 1)), width=2, sr=8000)
    return path


def test_build_pyramid_writes_prunes_and_reuses(tmp_path):
    audio = _wav_media(tmp_path)
    peaks = tmp_path / "artifacts" / "peaks"
    peaks.mkdir(parents=True)
    old_key, key = _key(), _key()
    (peaks / f"track-host.{old_key}.wfpk").write_bytes(b"old")
    out = pyramid_path(peaks, "track-host", key)
    assert build_pyramid("track:host", key, audio, out) == out
    meta = read_meta(out)
    assert meta.total_frames == 64 * 300
    assert (peaks / f"track-host.{old_key}.wfpk").exists()  # previous key kept

    other = pyramid_path(peaks, "source-s1", key)
    with patch("podcast_mcp.engines.waveform_pyramid.decode_media") as decode:
        build_pyramid("source:s1", key, audio, other)
    decode.assert_not_called()
    assert other.read_bytes() == out.read_bytes()
    with pytest.raises(ValueError):
        build_pyramid("track:host", key, audio, peaks / "wrong-name.wfpk")


def test_stale_finisher_preserves_current_key_even_with_older_hardlink_mtime(tmp_path):
    from podcast_mcp.engines.waveform_media import MediaEntry, current_key

    audio = _wav_media(tmp_path)
    entry = MediaEntry("raw", audio, "raw/host.wav")
    old = current_key(entry)
    st = audio.stat()
    os.utime(audio, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    live = current_key(entry)
    peaks = tmp_path / "artifacts" / "peaks"
    source = write_synthetic_pyramid(
        peaks / "source.wfpk", sample_rate=8000, total_frames=8000, seed=1
    )
    current = pyramid_path(peaks, "track-host", live)
    os.link(source, current)
    other = pyramid_path(peaks, "track-host", _key())
    write_synthetic_pyramid(other, sample_rate=8000, total_frames=8000, seed=2)
    os.utime(current, (10, 10))
    os.utime(other, (30, 30))
    out = pyramid_path(peaks, "track-host", old)

    build_pyramid("track:host", old, audio, out, current_key=lambda: current_key(entry))

    assert read_meta(current).total_frames == 8000
    assert read_meta(out).total_frames == 64 * 300


def test_build_uses_the_cross_process_lock_before_reusing(tmp_path, monkeypatch):
    audio = _wav_media(tmp_path)
    peaks = tmp_path / "artifacts" / "peaks"
    key = _key()
    source = pyramid_path(peaks, "track-host", key)
    write_synthetic_pyramid(source, sample_rate=8000, total_frames=8000, seed=1)
    out = pyramid_path(peaks, "source-host", key)
    script = (
        "import sys; from filelock import FileLock; "
        "lock = FileLock(sys.argv[1]); "
        "lock.acquire(); print('held', flush=True); "
        "sys.stdin.readline(); lock.release()"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", script, str(peaks / ".waveform.lock")],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None and proc.stdout.readline().strip() == "held"
        monkeypatch.setattr(wp, "PYRAMID_LOCK_TIMEOUT_SEC", 0)
        with pytest.raises(FileLockTimeout):
            build_pyramid("source:host", key, audio, out)
        assert not out.exists()
    finally:
        if proc.stdin is not None:
            with contextlib.suppress(BrokenPipeError, OSError):
                proc.stdin.write("release\n")
                proc.stdin.flush()
            with contextlib.suppress(OSError):
                proc.stdin.close()
        with contextlib.suppress(subprocess.TimeoutExpired, OSError):
            proc.wait(timeout=5)
        if proc.poll() is None:
            with contextlib.suppress(OSError):
                proc.kill()
            with contextlib.suppress(subprocess.TimeoutExpired, OSError):
                proc.wait(timeout=5)
        if proc.stdout is not None:
            with contextlib.suppress(OSError):
                proc.stdout.close()
    build_pyramid("source:host", key, audio, out)
    assert read_meta(out).total_frames == 8000


def test_schedule_dedupes_pending_jobs(tmp_path):
    audio = _wav_media(tmp_path)
    peaks = tmp_path / "peaks"
    key = _key()
    out = pyramid_path(peaks, "track-host", key)
    release = threading.Event()
    calls: list[int] = []
    real_decode = wp.decode_media

    def _blocked(path, **kw):
        calls.append(1)
        release.wait(timeout=5)
        return real_decode(path, **kw)

    with patch("podcast_mcp.engines.waveform_pyramid.decode_media", side_effect=_blocked):
        try:
            assert pyramid_build_pending(out) is False
            assert schedule_pyramid_build("track:host", key, audio, out) is True
            assert schedule_pyramid_build("track:host", key, audio, out) is True
            assert pyramid_build_pending(out) is True
            assert not out.exists()
        finally:
            release.set()
            wait_pyramid_jobs()
    assert len(calls) == 1
    assert pyramid_build_pending(out) is False
    assert out.exists()  # not pending implies the file is in place (#421)
    assert pyramid_build_failed(peaks, key) is False


def test_schedule_remembers_failed_keys(tmp_path):
    audio = _wav_media(tmp_path)
    peaks = tmp_path / "peaks"
    key = _key()
    out = pyramid_path(peaks, "track-host", key)
    with patch("podcast_mcp.engines.waveform_pyramid.decode_media", side_effect=RuntimeError("x")):
        assert schedule_pyramid_build("track:host", key, audio, out) is True
        wait_pyramid_jobs()
    assert pyramid_build_failed(peaks, key) is True
    assert pyramid_build_pending(out) is False
    with patch("podcast_mcp.engines.waveform_pyramid.decode_media") as decode:
        assert schedule_pyramid_build("track:host", key, audio, out) is False
    decode.assert_not_called()
    fresh = _key()  # changed media -> new key -> retried
    assert schedule_pyramid_build(
        "track:host", fresh, audio, pyramid_path(peaks, "track-host", fresh)
    )
    wait_pyramid_jobs()
    assert pyramid_build_failed(peaks, fresh) is False


def test_failed_key_memory_is_bounded(tmp_path, monkeypatch):
    monkeypatch.setattr(wp, "_FAILED_MAX", 3)
    keys = [_key() for _ in range(5)]
    for key in keys:
        wp._remember_failed(tmp_path, key)
    assert [pyramid_build_failed(tmp_path, k) for k in keys] == [False, False, True, True, True]
    for key in keys:
        wp._FAILED.pop((tmp_path, key), None)


def test_failure_count_resets_after_a_long_idle_period(tmp_path):
    key = _key()
    wp._FAILED[(tmp_path, key)] = (time.monotonic() - 7200, 5)
    try:
        failures, window = wp._remember_failed(tmp_path, key)
        assert (failures, window) == (1, 300.0)
    finally:
        wp._FAILED.pop((tmp_path, key), None)


def test_failed_key_is_logged_and_retried_after_the_window(tmp_path, caplog):
    audio = _wav_media(tmp_path)
    key = _key()
    out = pyramid_path(tmp_path / "peaks", "track-host", key)
    with (
        caplog.at_level(logging.WARNING, logger="podcast_mcp.engines.waveform_pyramid"),
        patch("podcast_mcp.engines.waveform_pyramid.decode_media", side_effect=OSError("ENOSPC")),
    ):
        assert schedule_pyramid_build("track:host", key, audio, out) is True
        wait_pyramid_jobs()
    assert "waveform pyramid build failed for track:host" in caplog.text
    assert "ENOSPC" in caplog.text
    assert pyramid_build_failed(out.parent, key) is True
    assert wp._FAILED[(out.parent, key)][0] > 0
    assert wp._FAILED[(out.parent, key)][1] == 1
    wp._FAILED[(out.parent, key)] = (0.0, 1)  # retry window elapsed
    assert pyramid_build_failed(out.parent, key) is False
    assert wp._FAILED[(out.parent, key)] == (0.0, 1)  # count kept for the next window
    assert schedule_pyramid_build("track:host", key, audio, out) is True
    wait_pyramid_jobs()
    assert out.exists()
    assert pyramid_build_failed(out.parent, key) is False
    assert (out.parent, key) not in wp._FAILED  # a success forgets the key


def test_repeated_failures_back_off_and_log_at_debug(tmp_path, caplog):
    audio = _wav_media(tmp_path)
    key = _key()
    out = pyramid_path(tmp_path / "peaks", "track-host", key)
    windows = []
    with (
        caplog.at_level(logging.DEBUG, logger="podcast_mcp.engines.waveform_pyramid"),
        patch("podcast_mcp.engines.waveform_pyramid.decode_media", side_effect=OSError("bad")),
    ):
        for n in range(1, 7):
            before = time.monotonic()
            assert schedule_pyramid_build("track:host", key, audio, out) is True
            wait_pyramid_jobs()
            retry_at, failures = wp._FAILED[(out.parent, key)]
            assert failures == n
            assert pyramid_build_failed(out.parent, key) is True
            windows.append(retry_at - before)
            wp._FAILED[(out.parent, key)] = (time.monotonic() - 1, failures)
    for got, want in zip(windows, [300, 600, 1200, 2400, 3600, 3600], strict=True):
        assert want <= got < want + 5
    records = [r for r in caplog.records if "waveform pyramid build failed" in r.getMessage()]
    assert [r.levelno for r in records] == [logging.WARNING] + [logging.DEBUG] * 5
    wp._FAILED.pop((out.parent, key), None)


def test_schedule_submit_failure_clears_pending(tmp_path):
    key = _key()
    out = pyramid_path(tmp_path, "track-host", key)
    pool = MagicMock()
    pool.submit.side_effect = RuntimeError("shutdown")
    with (
        patch("podcast_mcp.engines.waveform_pyramid._pyramid_pool", return_value=pool),
        pytest.raises(RuntimeError),
    ):
        schedule_pyramid_build("track:host", key, tmp_path / "a.wav", out)
    assert pyramid_build_pending(out) is False


def test_shutdown_pool_then_reschedule(tmp_path):
    audio = _wav_media(tmp_path)
    wp._shutdown_pyramid_pool()
    wp._shutdown_pyramid_pool()  # idle: nothing to shut down
    assert wp._POOL is None
    key = _key()
    out = pyramid_path(tmp_path / "peaks", "track-host", key)
    assert schedule_pyramid_build("track:host", key, audio, out) is True
    wp._shutdown_pyramid_pool()
    assert out.exists()
    assert wp._POOL is None


def test_pyramid_peak_reads_the_coarsest_level_within_max_spp(tmp_path):
    out = write_synthetic_pyramid(
        tmp_path / "p.wfpk", sample_rate=48000, total_frames=48000 * 60, seed=9
    )
    meta = read_meta(out)
    assert [lv.spp for lv in meta.levels] == [64, 256, 1024]

    def brute(level: int, start_sec: float, end_sec: float) -> float:
        spp = meta.levels[level].spp
        first = int(start_sec * 48000) // spp
        last = -(-int(end_sec * 48000) // spp)
        raw = read_bins(out, meta, level, first, last - first)
        bins = np.frombuffer(raw, dtype="<i2").reshape(-1, 3).astype(int)
        return float(np.abs(bins[:, :2]).max()) / FULL

    assert wp.pyramid_peak(out, meta, 10.0, 12.5, max_spp=3000) == brute(2, 10.0, 12.5)
    assert wp.pyramid_peak(out, meta, 10.0, 12.5, max_spp=300) == brute(1, 10.0, 12.5)
    assert wp.pyramid_peak(out, meta, 10.0, 12.5, max_spp=10) == brute(0, 10.0, 12.5)
    assert wp.pyramid_peak(out, meta, 61.0, 62.0, max_spp=3000) is None


def test_a_pyramid_job_keeps_the_callers_niceness_but_not_its_context():
    from contextvars import ContextVar

    from podcast_mcp.engines import waveform_pyramid
    from podcast_mcp.util.process import current_niceness, low_priority

    marker: ContextVar[str] = ContextVar("marker", default="unset")
    seen: list[tuple[int, str]] = []

    def job(*_args):
        seen.append((current_niceness(), marker.get()))

    original = waveform_pyramid._run_pyramid_job
    waveform_pyramid._run_pyramid_job = job  # type: ignore[assignment]
    try:
        marker.set("caller")
        with low_priority(7):
            waveform_pyramid._pyramid_pool().submit(
                waveform_pyramid._run_at_niceness, current_niceness(), 1
            ).result()
        waveform_pyramid._pyramid_pool().submit(
            waveform_pyramid._run_at_niceness, current_niceness(), 1
        ).result()
    finally:
        waveform_pyramid._run_pyramid_job = original  # type: ignore[assignment]
    assert seen == [(7, "unset"), (0, "unset")]


def test_wait_pyramid_jobs_bounds_blocked_jobs_and_shutdown(tmp_path):
    audio = _wav_media(tmp_path)
    peaks = tmp_path / "peaks"
    key = _key()
    out = pyramid_path(peaks, "track-host", key)
    entered = threading.Event()
    release = threading.Event()

    def _blocked(_path, **_kw):
        entered.set()
        release.wait(timeout=5)
        raise RuntimeError("released")

    with patch("podcast_mcp.engines.waveform_pyramid.decode_media", side_effect=_blocked):
        try:
            assert schedule_pyramid_build("track:host", key, audio, out) is True
            assert entered.wait(timeout=5)
            started = time.monotonic()
            wait_pyramid_jobs(timeout=0.05)
            assert time.monotonic() - started < 1.0
            assert wp._JOBS  # still-running worker stays tracked for later wait/shutdown
        finally:
            release.set()
            wp._shutdown_pyramid_pool()
    assert not wp._JOBS
    assert wp._POOL is None


def test_pyramid_pool_exit_cancels_queued_jobs_before_python_exit(tmp_path):
    ran_marker = tmp_path / "queued_ran.flag"
    script = (
        "import dataclasses, sys, threading, time\n"
        "from pathlib import Path\n"
        "from unittest.mock import patch\n"
        "from podcast_mcp.engines import waveform_pyramid as wp\n"
        "from podcast_mcp.util import hardware\n"
        "floor = dataclasses.replace(hardware.cpu_only_profile(4), effective_cores=4)\n"
        "pinned = hardware.use_hardware_profile(floor)  # kept: collecting it undoes the pin\n"
        "pinned.__enter__()  # two workers, so job 3 queues\n"
        "root = Path(sys.argv[1])\n"
        "entered = threading.Event()\n"
        "def record(_ref, key, _audio, out, **_kw):\n"
        "    if key.endswith('3'):\n"
        "        Path(out).parent.joinpath('queued_ran.flag').write_text('ran')\n"
        "    entered.set()\n"
        "    time.sleep(0.5)\n"
        "with patch('podcast_mcp.engines.waveform_pyramid.build_pyramid', side_effect=record):\n"
        "    for i in range(1, 4):\n"
        "        k = f'{i:020d}'\n"
        "        wp.schedule_pyramid_build('track:host', k, Path('a.wav'), wp.pyramid_path(root, 'track-host', k))\n"
        "    assert entered.wait(5)\n"
    )
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path))
    started = time.monotonic()
    res = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert res.returncode == 0, res.stderr
    assert time.monotonic() - started < 5.0
    assert not ran_marker.exists()


def test_pyramid_pool_runs_two_builds_on_the_floor_machine_and_more_with_more_cores():
    sizes = {}
    for cores in (4, 12):
        profile = dataclasses.replace(cpu_only_profile(cores), effective_cores=cores)
        wp._shutdown_pyramid_pool()
        with use_hardware_profile(profile):
            sizes[cores] = wp._pyramid_pool()._max_workers
        wp._shutdown_pyramid_pool()
    assert sizes == {4: 2, 12: 6}

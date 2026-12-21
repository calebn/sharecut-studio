"""The streamed de-bleed restore writes the bytes the whole-decode blend wrote (#6502)."""

from __future__ import annotations

import math
import wave
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pytest

from podcast_mcp.engines import debleed_audio_io
from podcast_mcp.engines.debleed_audio_io import (
    write_pcm16_mono_wav,
    write_restored_debleed_wav,
)
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.ungated_audio import load_mono_full
from podcast_mcp.util.binaries import resolve_ffmpeg
from podcast_mcp.util.process import run

RATE = 16_000
BLOCK = 1000


def _signal(n: int, seed: int) -> np.ndarray:
    rng = np.random.default_rng(seed)
    t = np.arange(n) / RATE
    return 0.3 * np.sin(2 * np.pi * (180.0 + seed) * t) + 0.02 * rng.standard_normal(n)


def _wav(path: Path, samples: np.ndarray) -> Path:
    pcm = np.clip(np.round(samples * 32767), -32768, 32767).astype("<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(RATE)
        handle.writeframes(pcm.tobytes())
    return path


def _flac(wav: Path) -> Path:
    out = wav.with_suffix(".flac")
    run([resolve_ffmpeg(), "-y", "-v", "error", "-i", str(wav), str(out)], check=True)
    return out


def _frozen_mask(n: int, regions: list[tuple[float, float]], fade_sec: float) -> np.ndarray:
    mask = np.zeros(n, dtype=np.float64)
    fade_n = max(0, round(fade_sec * RATE))
    for start_s, end_s in regions:
        lo = max(0, min(n, round(start_s * RATE)))
        hi = max(lo, min(n, round(end_s * RATE)))
        if hi <= lo:
            continue
        w = min(fade_n, (hi - lo) // 2)
        region_w = np.ones(hi - lo, dtype=np.float64)
        if w > 0:
            ramp = 0.5 - 0.5 * np.cos(np.linspace(0.0, math.pi, w))
            region_w[:w] = ramp
            region_w[-w:] = ramp[::-1]
        mask[lo:hi] = np.maximum(mask[lo:hi], region_w)
    return mask


def _reference_bytes(
    deb: Path, raw: Path, regions: list[tuple[float, float]], fade_sec: float, tmp: Path
) -> bytes:
    deb_arr = load_mono_full(deb, sample_rate=RATE)
    raw_arr = load_mono_full(raw, sample_rate=RATE)
    n = min(deb_arr.size, raw_arr.size)
    mask = _frozen_mask(n, regions, fade_sec)
    blended = (
        deb_arr[:n].astype(np.float64).copy() * (1.0 - mask) + raw_arr[:n].astype(np.float64) * mask
    )
    out = tmp / "reference.wav"
    write_pcm16_mono_wav(out, blended, RATE)
    return out.read_bytes()


@pytest.fixture(autouse=True)
def _small_blocks() -> Iterator[None]:
    with patch.object(debleed_audio_io, "PCM_STREAM_CHUNK_FRAMES", BLOCK):
        yield


@pytest.mark.parametrize(
    ("deb_n", "raw_n", "regions"),
    [
        (5000, 5000, [(0.05, 0.2)]),
        (5000, 5000, [(0.1 * 999 / 1000, 0.2)]),
        (5000, 5000, [(0.25, 9.0)]),
        (5000, 5000, [(0.05, 0.15), (0.1, 0.25), (0.24, 0.3)]),
        (5000, 4321, [(0.05, 0.2), (0.2, 0.3)]),
        (4321, 5000, [(0.0, 9.0)]),
        (5000, 5000, []),
        (5000, 5000, [(0.2, 0.2), (0.3, 0.1)]),
    ],
)
def test_streamed_restore_bytes_equal_the_whole_decode_blend(
    tmp_path: Path, deb_n: int, raw_n: int, regions: list[tuple[float, float]]
) -> None:
    deb = _flac(_wav(tmp_path / "deb.wav", 0.1 * _signal(deb_n, 1)))
    raw = _flac(_wav(tmp_path / "raw.wav", _signal(raw_n, 2)))
    out = tmp_path / "out.wav"
    write_restored_debleed_wav(deb, raw, regions, out, fade_sec=0.02)
    assert out.read_bytes() == _reference_bytes(deb, raw, regions, 0.02, tmp_path)


def test_a_fade_straddling_a_block_edge_is_unchanged(tmp_path: Path) -> None:
    deb = _flac(_wav(tmp_path / "deb.wav", 0.1 * _signal(6000, 1)))
    raw = _flac(_wav(tmp_path / "raw.wav", _signal(6000, 2)))
    edge = BLOCK / RATE
    regions = [(edge - 0.01, edge + 0.04)]
    out = tmp_path / "out.wav"
    write_restored_debleed_wav(deb, raw, regions, out, fade_sec=0.02)
    assert out.read_bytes() == _reference_bytes(deb, raw, regions, 0.02, tmp_path)


def test_restore_mask_slices_equal_the_whole_mask() -> None:
    regions = [(0.05, 0.15), (0.1, 0.25), (0.3, 99.0)]
    total = 4999
    whole = _frozen_mask(total, regions, 0.02)
    parts = [
        debleed_audio_io._restore_mask(at, min(777, total - at), total, RATE, regions, 0.02)
        for at in range(0, total, 777)
    ]
    assert np.array_equal(np.concatenate(parts), whole)


def test_a_failure_part_way_leaves_no_output(tmp_path: Path) -> None:
    deb = _flac(_wav(tmp_path / "deb.wav", 0.1 * _signal(5000, 1)))
    raw = _flac(_wav(tmp_path / "raw.wav", _signal(5000, 2)))
    out = tmp_path / "sub" / "out.wav"
    real = debleed_audio_io._restore_mask
    calls: list[int] = []

    def flaky(*args: object) -> np.ndarray:
        calls.append(1)
        if len(calls) == 3:
            raise RuntimeError("boom")
        return real(*args)  # type: ignore[arg-type]

    with (
        patch.object(debleed_audio_io, "_restore_mask", flaky),
        pytest.raises(RuntimeError, match="boom"),
    ):
        write_restored_debleed_wav(deb, raw, [(0.0, 1.0)], out)
    assert list(out.parent.iterdir()) == []


def test_the_stream_path_decodes_nothing_whole(tmp_path: Path) -> None:
    deb = _flac(_wav(tmp_path / "deb.wav", 0.1 * _signal(5000, 1)))
    raw = _flac(_wav(tmp_path / "raw.wav", _signal(5000, 2)))
    with patch.object(FFmpegEngine, "decode_full_f32", side_effect=AssertionError("whole")):
        write_restored_debleed_wav(deb, raw, [(0.05, 0.2)], tmp_path / "out.wav")


def test_a_whole_file_region_builds_only_the_requested_slice() -> None:
    import tracemalloc

    total = 4_000_000
    tracemalloc.start()
    mask = debleed_audio_io._restore_mask(2_000_000, 1000, total, RATE, [(0.0, 1e9)], 0.02)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert np.array_equal(mask, np.ones(1000))
    assert peak < 200_000


def test_a_whole_file_region_over_many_blocks_stays_bounded_and_byte_equal(
    tmp_path: Path,
) -> None:
    import tracemalloc

    # The old path built a whole-file float64 mask (n * 8 = 32 MB); a block path holds a few
    # block-sized arrays whatever n is. Bound it at ~100 block-sized float64 arrays: far below
    # the whole-file mask yet many times the measured peak, so allocator noise cannot trip it.
    n, block = 4_000_000, 20_000
    real = FFmpegEngine.stream_mono_f32
    deb = _flac(_wav(tmp_path / "deb.wav", 0.1 * _signal(n, 1)))
    raw = _flac(_wav(tmp_path / "raw.wav", _signal(n, 2)))
    regions = [(0.0, 1e9)]
    out = tmp_path / "out.wav"
    tracemalloc.start()
    with (
        patch.object(debleed_audio_io, "PCM_STREAM_CHUNK_FRAMES", block),
        patch.object(
            FFmpegEngine,
            "stream_mono_f32",
            lambda self, path, *, sample_rate: real(
                self, path, sample_rate=sample_rate, chunk_frames=block
            ),
        ),
    ):
        write_restored_debleed_wav(deb, raw, regions, out, fade_sec=0.02)
    _, peak = tracemalloc.get_traced_memory()
    tracemalloc.stop()
    assert out.read_bytes() == _reference_bytes(deb, raw, regions, 0.02, tmp_path)
    assert peak < 100 * block * 8
    assert peak < n * 8 // 2

"""Byte identity and memory behaviour of the ``.wfpk`` level build."""

from __future__ import annotations

import contextlib
import errno
import hashlib
import shutil
import tempfile
import threading
import tracemalloc
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import IO

import numpy as np
import pytest
from filelock import Timeout

from podcast_mcp.engines import waveform_levels as wl
from podcast_mcp.engines import waveform_pyramid as wp
from podcast_mcp.engines.waveform_levels import FOLD_BINS, SPOOL_RAM_BYTES, spool_levels
from podcast_mcp.engines.waveform_pyramid import (
    build_pyramid,
    pyramid_path,
    read_meta,
    write_pyramid,
)

SMALL = {"base_spp": 4, "factor": 2, "bins_per_tile": 3}
FACTOR_THREE = {"base_spp": 5, "factor": 3, "bins_per_tile": 7}


def _samples(frames: int, channels: int) -> np.ndarray:
    """Integer values over 32768, so float64 sums of squares are exact on every CPU."""
    i = np.arange(frames, dtype=np.int64)[:, None]
    c = np.arange(channels, dtype=np.int64)[None, :]
    ints = (i * 7919 + c * 3571 + (i // 977) * 1237) % 60013 - 30006
    ints = ints * (1 + (i // 4099) % 7) // 7
    return (ints / 32768.0).astype(np.float32)


def _chunks(data: np.ndarray, sizes: list[int]) -> Iterator[np.ndarray]:
    pos = turn = 0
    while pos < len(data):
        size = sizes[turn % len(sizes)]
        yield data[pos : pos + size]
        pos += size
        turn += 1


def _build_file(out: Path, data: np.ndarray, sizes: list[int], **knobs: int) -> Path:
    with spool_levels(
        _chunks(data, sizes),
        sample_rate=48000,
        channels=data.shape[1],
        spool_dir=out.parent,
        **knobs,
    ) as spool:
        return write_pyramid(out, spool, sample_rate=48000)


@pytest.mark.parametrize(
    ("frames", "channels", "sizes", "knobs", "digest"),
    [
        pytest.param(
            64 * 100 + 13,
            1,
            [1, 7, 13, 101],
            {},
            "0859c2e5b9c686b3788f1700d9f86f4b849ea053d35d31c77bd306ed3021897b",
            id="odd-carry",
        ),
        pytest.param(
            64 * 5 + 1,
            1,
            [64],
            {},
            "2063dd75b73117d4118fd5f6e0fe2528451d13945ddeef1956ef4ce799131055",
            id="short-tail",
        ),
        pytest.param(
            64 * 5000 + 31,
            2,
            [48_001, 3, 65_537],
            {},
            "50dd05a15d7b78897b0f1d914684b4f784dd3a3c486aede8d19facee9416f14b",
            id="stereo",
        ),
        pytest.param(
            64 * 4096,
            1,
            [10_000],
            {},
            "a2db9a5a14739a70f753946e8900200bb8a9ff811f2a6d1fdcdaff20c0e44ec3",
            id="4096-bins",
        ),
        pytest.param(
            64 * 4097,
            1,
            [10_000],
            {},
            "a6812d4247ace9ce459781fe4a7b90bfbb9a0267bdde30980fc9b76b41d491d3",
            id="4097-bins",
        ),
        pytest.param(
            64 * 16385,
            1,
            [100_000],
            {},
            "1ffcb57c7ae9e139d42b507645d9a1be71cc5f46b5c3e9679b9a87eff8a9c8de",
            id="16385-bins",
        ),
        pytest.param(
            10_007,
            3,
            [97],
            SMALL,
            "20c2cbc07227fd7bec78bff9bfc62516c096d9ad759528705589da0979a88df6",
            id="small-knobs",
        ),
        pytest.param(
            200_003,
            2,
            [4_099],
            FACTOR_THREE,
            "68757a46ed9c280866e3bc97ee3e9b039b3161e28d423df8a0b9bf3d4767e19a",
            id="factor-3",
        ),
    ],
)
def test_pyramid_bytes_are_golden(tmp_path, frames, channels, sizes, knobs, digest):
    out = _build_file(tmp_path / "g.wfpk", _samples(frames, channels), sizes, **knobs)
    assert hashlib.sha256(out.read_bytes()).hexdigest() == digest


KEY = "0" * 20
LOCK = ".waveform.lock"


@pytest.mark.parametrize(
    ("frames", "channels", "base_spp"),
    [
        pytest.param(5_000, 2, 64, id="default-knobs"),
        pytest.param(200_003, 1, 1, id="past-fold-batch-and-spool-ram"),
    ],
)
def test_chunking_does_not_change_the_file(tmp_path, frames, channels, base_spp):
    if base_spp == 1:
        assert frames > FOLD_BINS and frames * wp.BIN_BYTES > SPOOL_RAM_BYTES
    data = _samples(frames, channels)
    whole = _build_file(tmp_path / "whole", data, [frames], base_spp=base_spp).read_bytes()
    for sizes in ([1], [7, 1, 4_099, 65_537]):
        split = _build_file(tmp_path / "split", data, sizes, base_spp=base_spp)
        assert split.read_bytes() == whole


def _peak_bytes(out: Path, chunk: np.ndarray, count: int) -> int:
    tracemalloc.start()
    try:
        chunks = (chunk for _ in range(count))
        with spool_levels(
            chunks, sample_rate=48000, channels=1, spool_dir=out.parent, base_spp=1
        ) as spool:
            write_pyramid(out, spool, sample_rate=48000)
        return tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()


def test_build_memory_does_not_grow_with_length(tmp_path):
    chunk = _samples(65_536, 1)
    one_million_bins = _peak_bytes(tmp_path / "short", chunk, 16)
    four_million_bins = _peak_bytes(tmp_path / "long", chunk, 64)
    assert abs(four_million_bins - one_million_bins) < 4 * 2**20


def _noise_chunks(count: int = 4, frames: int = 64 * 100) -> Iterator[np.ndarray]:
    for _ in range(count):
        yield _samples(frames, 1)


def _fake_decode(monkeypatch, chunks: Iterable[np.ndarray]) -> None:
    monkeypatch.setattr(wp, "decode_media", lambda audio: (8000, 1, chunks))


def _peaks(tmp_path: Path) -> tuple[Path, Path]:
    peaks = tmp_path / "artifacts" / "peaks"
    peaks.mkdir(parents=True)
    return peaks, pyramid_path(peaks, "track-host", KEY)


def _names(directory: Path) -> set[str]:
    return {path.name for path in directory.iterdir()}


def _disk_full(*_args: object) -> None:
    raise OSError(errno.ENOSPC, "No space left on device")


@pytest.mark.parametrize("stage", ["spooling", "copying"])
def test_disk_full_publishes_nothing_and_a_retry_succeeds(tmp_path, monkeypatch, stage):
    peaks, out = _peaks(tmp_path)
    out.write_bytes(b"not a pyramid")
    monkeypatch.setattr(wl, "SPOOL_RAM_BYTES", 64)
    with monkeypatch.context() as full:
        if stage == "spooling":
            full.setattr(tempfile.SpooledTemporaryFile, "rollover", _disk_full)
        else:
            full.setattr(shutil, "copyfileobj", _disk_full)
        _fake_decode(full, _noise_chunks())
        with pytest.raises(OSError, match="No space left"):
            build_pyramid("track:host", KEY, tmp_path / "a.wav", out)
    assert out.read_bytes() == b"not a pyramid"
    assert _names(peaks) == {out.name, LOCK}
    _fake_decode(monkeypatch, _noise_chunks())
    build_pyramid("track:host", KEY, tmp_path / "a.wav", out)
    assert read_meta(out).total_frames == 4 * 64 * 100


def test_decode_failure_after_rollover_leaves_no_file(tmp_path, monkeypatch):
    peaks, out = _peaks(tmp_path)
    monkeypatch.setattr(wl, "SPOOL_RAM_BYTES", 64)
    monkeypatch.setattr(wl, "FOLD_BINS", 1)
    closed = []

    def chunks() -> Iterator[np.ndarray]:
        try:
            yield from _noise_chunks(2)
            raise RuntimeError("decoder died")
        finally:
            closed.append(True)

    _fake_decode(monkeypatch, chunks())
    with pytest.raises(RuntimeError, match="decoder died"):
        build_pyramid("track:host", KEY, tmp_path / "a.wav", out)
    assert closed == [True]
    assert _names(peaks) == {LOCK}


def test_spools_stay_out_of_the_system_temp_directory(tmp_path, monkeypatch):
    _, out = _peaks(tmp_path)
    monkeypatch.setattr(wl, "SPOOL_RAM_BYTES", 64)
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "no-system-temp"))
    _fake_decode(monkeypatch, _noise_chunks())
    build_pyramid("track:host", KEY, tmp_path / "a.wav", out)
    assert read_meta(out).total_frames == 4 * 64 * 100


def test_two_threads_building_one_key_publish_one_file(tmp_path, monkeypatch):
    peaks, out = _peaks(tmp_path)
    monkeypatch.setattr(wl, "SPOOL_RAM_BYTES", 64)
    both_decoding = threading.Barrier(2, timeout=10)

    def decode(audio: Path) -> tuple[int, int, Iterator[np.ndarray]]:
        both_decoding.wait()
        return 8000, 1, _noise_chunks()

    monkeypatch.setattr(wp, "decode_media", decode)
    results: list[Path] = []
    threads = [
        threading.Thread(
            target=lambda: results.append(build_pyramid("track:host", KEY, tmp_path / "a.wav", out))
        )
        for _ in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert results == [out, out]
    assert read_meta(out).total_frames == 4 * 64 * 100
    assert _names(peaks) == {out.name, LOCK}


@pytest.mark.parametrize("ending", ["built", "decode error", "lock timeout"])
def test_every_ending_closes_the_spools(tmp_path, monkeypatch, ending):
    _, out = _peaks(tmp_path)
    spools: list[IO[bytes]] = []
    make_spool = wl._spool_file

    def recording_spool(spool_dir: Path) -> IO[bytes]:
        spools.append(make_spool(spool_dir))
        return spools[-1]

    monkeypatch.setattr(wl, "_spool_file", recording_spool)
    monkeypatch.setattr(wl, "SPOOL_RAM_BYTES", 64)
    monkeypatch.setattr(wl, "FOLD_BINS", 1)

    def chunks() -> Iterator[np.ndarray]:
        yield from _noise_chunks()
        if ending == "decode error":
            raise RuntimeError("decoder died")
        if ending == "lock timeout":
            monkeypatch.setattr(wp, "hold_shared_file_lock", _lock_timeout)

    _fake_decode(monkeypatch, chunks())
    expected = {
        "built": contextlib.nullcontext(),
        "decode error": pytest.raises(RuntimeError, match="decoder died"),
        "lock timeout": pytest.raises(Timeout),
    }[ending]
    with expected:
        build_pyramid("track:host", KEY, tmp_path / "a.wav", out)
    assert spools
    assert all(spool.closed for spool in spools)


def _lock_timeout(path: Path, **_kwargs: object) -> None:
    raise Timeout(str(path))

"""Byte identity and memory behaviour of the ``.wfpk`` level build."""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.engines.waveform_pyramid import build_levels, write_pyramid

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
    channels = data.shape[1]
    total, levels = build_levels(
        _chunks(data, sizes), sample_rate=48000, channels=channels, **knobs
    )
    return write_pyramid(
        out,
        sample_rate=48000,
        channels=channels,
        total_frames=total,
        levels=levels,
        **knobs,
    )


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

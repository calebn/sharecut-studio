from __future__ import annotations

import numpy as np
import pytest
from numpy.typing import NDArray

from podcast_mcp.util.wav_pcm import decode_integer_pcm, decode_integer_pcm_mono


@pytest.mark.parametrize("width", [1, 2, 3, 4])
@pytest.mark.parametrize("dtype", ["float32", "float64"])
def test_integer_pcm_normalizes_complete_stereo_frames(width: int, dtype: str) -> None:
    scale = 1 << (8 * width - 1)
    values = [0, scale // 2, -scale // 2, scale - 1]
    signed = width != 1
    raw = b"".join(
        (value + (128 if width == 1 else 0)).to_bytes(width, "little", signed=signed)
        for value in values
    )
    result = decode_integer_pcm(raw + b"\xff", width=width, channels=2, dtype=dtype)
    assert result.shape == (2, 2)
    assert result.dtype == np.dtype(dtype)
    expected = np.array([[0.0, 0.5], [-0.5, 1.0 - 1.0 / scale]], dtype=np.float64)
    np.testing.assert_array_equal(result, expected.astype(dtype))


@pytest.mark.parametrize("width,channels", [(0, 1), (5, 1), (2, 0)])
def test_integer_pcm_rejects_invalid_frame_shape(width: int, channels: int) -> None:
    with pytest.raises(ValueError):
        decode_integer_pcm(b"", width=width, channels=channels, dtype="float64")


def _pcm_bytes(values: NDArray[np.int64], width: int) -> bytes:
    if width == 1:
        return (values + 128).astype(np.uint8).tobytes()
    if width == 3:
        octets = np.stack([(values >> shift) & 0xFF for shift in (0, 8, 16)], axis=1)
        return octets.astype(np.uint8).tobytes()
    return values.astype(f"<i{width}").tobytes()


@pytest.mark.parametrize("channels", range(1, 9))
@pytest.mark.parametrize("width", [1, 2, 3, 4])
def test_decode_integer_pcm_mono_is_the_float64_channel_mean(width: int, channels: int) -> None:
    scale = 1 << (8 * width - 1)
    rng = np.random.default_rng(width * 100 + channels)
    random = rng.integers(-scale, scale, size=(257, channels), dtype=np.int64)
    extremes = np.tile(np.array([-scale, scale - 1, 0, 1, -1], dtype=np.int64), channels * 3)
    cases = [
        _pcm_bytes(random.reshape(-1), width),
        _pcm_bytes(extremes, width),
        _pcm_bytes(np.full(4 * channels, -scale, dtype=np.int64), width),
        _pcm_bytes(np.full(4 * channels, scale - 1, dtype=np.int64), width),
        b"",
        b"\x01" * (width * channels - 1),
        _pcm_bytes(random.reshape(-1), width) + b"\xff" * (width * channels - 1),
    ]
    for raw in cases:
        expected = decode_integer_pcm(raw, width=width, channels=channels, dtype="float64").mean(
            axis=1
        )
        actual = decode_integer_pcm_mono(raw, width=width, channels=channels)
        assert actual.dtype == expected.dtype
        assert actual.shape == expected.shape
        assert actual.tobytes() == expected.tobytes()


@pytest.mark.parametrize("width,channels", [(0, 1), (5, 1), (2, 0)])
def test_decode_integer_pcm_mono_rejects_invalid_frame_shape(width: int, channels: int) -> None:
    with pytest.raises(ValueError):
        decode_integer_pcm_mono(b"", width=width, channels=channels)

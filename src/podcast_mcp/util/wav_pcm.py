from __future__ import annotations

from typing import Literal

import numpy as np
from numpy.typing import NDArray


def decode_integer_pcm(
    raw: bytes | bytearray,
    *,
    width: int,
    channels: int,
    dtype: Literal["float32", "float64"],
) -> NDArray[np.float32] | NDArray[np.float64]:
    """Return complete `(frames, channels)` samples normalized by integer full scale."""
    if width not in (1, 2, 3, 4) or channels < 1:
        raise ValueError("PCM width must be 1..4 bytes and channels must be positive")
    if dtype not in ("float32", "float64"):
        raise ValueError("dtype must be float32 or float64")
    ints, offset = _pcm_integers(raw, width, channels)
    values = ints.astype(np.float64) - offset
    normalized = (values / float(1 << (8 * width - 1))).reshape(-1, channels)
    if dtype == "float32":
        return normalized.astype(np.float32)
    return normalized


def decode_integer_pcm_mono(
    raw: bytes | bytearray, *, width: int, channels: int
) -> NDArray[np.float64]:
    """Return complete frames as float64 mono: the channel mean of :func:`decode_integer_pcm`.

    Bit-identical to ``decode_integer_pcm(..., dtype="float64").mean(axis=1)`` for any
    summation order: every sample is an integer over a power-of-two full scale, so with the
    at most 65535 channels a WAV header allows (the exactness bound is 2**22 at width 4) each partial
    sum is an integer below 2**53 over that scale and every add is exact. Only the final
    divide by ``channels`` rounds, as in ``mean``. Summing channel columns of the integer
    samples skips numpy's slow reduce over a short inner axis.
    """
    ints, offset = _pcm_integers(raw, width, channels)
    frames = ints.reshape(-1, channels)
    total = frames[:, 0].astype(np.float64)
    for ch in range(1, channels):
        total += frames[:, ch]
    total -= offset * channels
    total /= float(1 << (8 * width - 1))
    total /= channels
    return total


def _pcm_integers(
    raw: bytes | bytearray, width: int, channels: int
) -> tuple[NDArray[np.integer], float]:
    """Complete frames of ``raw`` as integers, plus the offset 8-bit PCM is stored with."""
    if width not in (1, 2, 3, 4) or channels < 1:
        raise ValueError("PCM width must be 1..4 bytes and channels must be positive")
    frame_bytes = width * channels
    usable = len(raw) - len(raw) % frame_bytes
    data = memoryview(raw)[:usable]
    if width == 1:
        return np.frombuffer(data, dtype=np.uint8), 128.0
    if width == 3:
        octets = np.frombuffer(data, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        packed = octets[:, 0] | (octets[:, 1] << 8) | (octets[:, 2] << 16)
        return (packed ^ 0x800000) - 0x800000, 0.0
    return np.frombuffer(data, dtype=f"<i{width}"), 0.0

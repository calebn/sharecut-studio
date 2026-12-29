"""BS.1770 integrated loudness from ebur128 momentary blocks, optionally speech-gated.

ebur128's per-100 ms ``M`` value is the loudness of the 400 ms window ending at
``t``: exactly the BS.1770 gating block. Gating a subset of blocks (a speaker's
own words) gives that speaker's loudness without bleed or silence.
"""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Sequence
from dataclasses import dataclass

from podcast_mcp.util.intervals import merge_intervals

ABS_GATE_LUFS = -70.0
REL_GATE_LU = 10.0
BLOCK_SEC = 0.4
MIN_SPEECH_BLOCKS = 30  # 3 s of 100 ms steps; below this fall back to ungated


@dataclass(frozen=True)
class GatedLoudness:
    lufs: float | None
    speech_gated: bool


def _power(lufs: float) -> float:
    return 10.0 ** ((lufs + 0.691) / 10.0)


def _lufs(power: float) -> float:
    return -0.691 + 10.0 * math.log10(power)


def integrated_lufs_from_blocks(momentary: Sequence[float]) -> float | None:
    """Absolute (-70 LUFS) then relative (-10 LU) gated mean of block powers, 2 dp."""
    loud = [m for m in momentary if math.isfinite(m) and m > ABS_GATE_LUFS]
    if not loud:
        return None
    rel = _lufs(sum(map(_power, loud)) / len(loud)) - REL_GATE_LU
    kept = [m for m in loud if m > rel]
    return round(_lufs(sum(map(_power, kept)) / len(kept)), 2)


def blocks_within(
    blocks: Sequence[tuple[float, float]], intervals: Sequence[tuple[float, float]]
) -> list[tuple[float, float]]:
    """The blocks whose window centre (t - 0.2 s) lies inside an interval."""
    merged = merge_intervals(intervals)
    starts = [s for s, _e in merged]
    chosen: list[tuple[float, float]] = []
    for t, m in blocks:
        centre = t - BLOCK_SEC / 2
        i = bisect_right(starts, centre) - 1
        if i >= 0 and centre < merged[i][1]:
            chosen.append((t, m))
    return chosen


def speech_gated_lufs(
    blocks: Sequence[tuple[float, float]], intervals: Sequence[tuple[float, float]]
) -> GatedLoudness:
    """Speech-gated loudness; falls back to ungated with too little speech."""
    return pooled_speech_lufs([(blocks, intervals)])


def pooled_speech_lufs(
    recordings: Sequence[tuple[Sequence[tuple[float, float]], Sequence[tuple[float, float]]]],
) -> GatedLoudness:
    """:func:`speech_gated_lufs` of several recordings as one, each with its own clock."""
    spoken = [
        m
        for blocks, intervals in recordings
        if intervals
        for _t, m in blocks_within(blocks, intervals)
    ]
    if len(spoken) >= MIN_SPEECH_BLOCKS:
        lufs = integrated_lufs_from_blocks(spoken)
        if lufs is not None:
            return GatedLoudness(lufs, True)
    # Too little speech to gate on. It still says how loud the speaker is, where the rest of a
    # long recording may be the others' bleed: the louder of the two raises neither too far.
    every = [m for blocks, _intervals in recordings for _t, m in blocks]
    heard = [integrated_lufs_from_blocks(spoken), integrated_lufs_from_blocks(every)]
    return GatedLoudness(max((lufs for lufs in heard if lufs is not None), default=None), False)

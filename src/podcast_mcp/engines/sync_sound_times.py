"""When a recorded camera's file plays its sync sound (#6040).

A decoder gives the sound in one go, and that is not when the file plays it. It drops the lead-in
that the file's header names (up to 80 ms with Opus) without a word about it, and where the browser
lost sound the file has a gap that isn't in what is decoded. The picture goes by the file's times, so
the sound has to as well.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import NamedTuple

import numpy as np
from numpy.typing import NDArray

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.ffmpeg.sound_pieces import SoundPiece, read_sound_pieces
from podcast_mcp.engines.video_sync import FloatArray

#: A browser says when each piece came, a few milliseconds off. Over half a second that evens out.
_EVEN_SEC = 0.5
#: Less can't be told from that, and no one sees it.
_GAP_SEC = 0.015
#: An Opus encoder's own delay. A browser's times are those of the sound that went into it.
_OPUS_DELAY_SEC = 312 / 48_000


class SoundRun(NamedTuple):
    """The decoded sound from *from_sec* on is played *later_sec* later than it is decoded."""

    from_sec: float
    later_sec: float


@dataclass(frozen=True)
class SyncSoundTimes:
    runs: tuple[SoundRun, ...]
    decoded_sec: float

    def lay(self, decoded: FloatArray, sample_rate: int, seconds: float) -> NDArray[np.float32]:
        """The first *seconds* as the file plays them, with silence where it has no sound."""
        out = np.zeros(round(seconds * sample_rate), dtype=np.float32)
        ends = [*(run.from_sec for run in self.runs[1:]), self.decoded_sec]
        for run, end_sec in zip(self.runs, ends, strict=True):
            first = round(run.from_sec * sample_rate)
            piece = decoded[first : round(end_sec * sample_rate)]
            at = first + round(run.later_sec * sample_rate)
            low, high = max(0, at), min(out.size, at + piece.size)
            if high > low:
                out[low:high] = piece[low - at : high - at]
        return out


def sound_runs(pieces: Sequence[SoundPiece]) -> tuple[SoundRun, ...]:
    """Split the sound where the file plays it later, or earlier, for good."""
    lengths = np.array([piece.length_sec for piece in pieces])
    begins = np.cumsum(lengths) - lengths
    later = np.array([piece.at_sec for piece in pieces]) - begins
    count = max(5, round(_EVEN_SEC / float(np.median(lengths))))
    changes = np.array(
        [
            abs(float(np.median(later[k : k + count]) - np.median(later[max(0, k - count) : k])))
            for k in range(1, len(pieces))
        ]
    )
    starts = [0]
    k = 1
    while k < len(pieces):
        beside = k
        while beside < len(pieces) and changes[beside - 1] > _GAP_SEC:
            beside += 1
        if beside > k:
            starts.append(k + int(np.argmax(np.abs(np.diff(later[k - 1 : beside])))))
        k = beside + 1
    return tuple(
        SoundRun(float(begins[low]), float(np.median(later[low:high])))
        for low, high in zip(starts, [*starts[1:], len(pieces)], strict=True)
    )


def sync_sound_times(path: Path, clock_sec: float) -> SyncSoundTimes:
    """The times of the sound of *path*, from *clock_sec*, where the clock in the file starts."""
    codec, pieces = read_sound_pieces(FFmpegEngine().ffprobe, path)
    runs = sound_runs(pieces)
    # Where the file allows for it, its sound starts at zero already.
    delay = min(_OPUS_DELAY_SEC, max(0.0, runs[0].later_sec)) if codec == "opus" else 0.0
    return SyncSoundTimes(
        tuple(run._replace(later_sec=run.later_sec - clock_sec - delay) for run in runs),
        sum(piece.length_sec for piece in pieces),
    )


__all__ = ["SoundRun", "SyncSoundTimes", "sound_runs", "sync_sound_times"]

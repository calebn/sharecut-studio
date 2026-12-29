"""Repairs a stereo recording whose two sides cancel each other out.

A balanced microphone on a stereo input records its voice twice, the second time upside down.
It sounds hollow on headphones. On one speaker, and in every mono read (the transcript, levels,
Strip silence), it is gone. So an import keeps the louder side of such a file only.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.util.pcm_stream import PcmDecodeError

_LOG = logging.getLogger(__name__)

_RATE = 8000
# Half a second, a few words.
_PIECE = _RATE // 2
# Where a voice is. Hum from the mains lies under it, and is the same on both sides.
_VOICE_HZ = (150.0, 3000.0)
# A piece counts within this much of the loudest hundredth: a voice, not a pause.
_LOUD_DB = 12.0
_LOUDEST = 0.99
# A piece is lost when mono has this much less of it than its louder side. A voice on one side
# alone loses 6 dB.
_LOST_DB = 10.0
_SHARE_LOST = 0.9
# One microphone keeps the two sides at one ratio. Two people who take turns on a widened
# recording are each upside down on the other side, and quieter there.
_RATIO_SPAN_DB = 6.0
# Pieces after which an ordinary recording is known for one, five minutes.
_ENOUGH = 600


@dataclass(frozen=True)
class OneSide:
    """One side of a stereo file, to use in its place."""

    source: Path
    channel: int
    #: Its samples can go past full scale, which only a WAV holds.
    is_float: bool

    @property
    def name(self) -> str:
        return f"{self.source.stem}{'.wav' if self.is_float else '.flac'}"

    def write(self, dest: Path) -> None:
        """Write it to *dest*, which ends as :attr:`name` does. Whole numbers have up to 24 bits."""
        # FFmpeg leaves out what is damaged. Silence in its place keeps the rest where it was.
        # The clock of a healthy Ogg file can be off by 14 ms for one frame.
        held = "aresample=async=1:min_hard_comp=0.03"
        FFmpegEngine().export_audio(
            self.source,
            dest,
            codec="pcm_f32le" if self.is_float else "flac",
            extra_args=[
                *("-map", "0:a:0", "-af", f"{held},pan=mono|c0=c{self.channel}"),
                *(("-rf64", "auto") if self.is_float else ()),
            ],
        )


def side_to_keep(path: Path) -> OneSide | None:
    """The louder side of the stereo file *path* when nearly all it says is lost in mono.

    A damaged file that stops FFmpeg comes in as it is.
    """
    engine = FFmpegEngine()
    probe = engine.probe(path, untrusted=True)
    if probe.channels != 2:
        return None
    measured: list[tuple[float, float, float]] = []
    try:
        with closing(engine.stream_sides_f32(path, sample_rate=_RATE)) as chunks:
            for piece in _pieces(chunks):
                measured.append(_measure(piece))
                if len(measured) == _ENOUGH and _lost(measured)[0] < 0.5:
                    return None
    except PcmDecodeError:
        _LOG.info("The sides of %s were not compared", path.name, exc_info=True)
        return None
    share, span_db, channel = _lost(measured)
    if share < _SHARE_LOST or span_db > _RATIO_SPAN_DB:
        return None
    return OneSide(path, channel, (probe.sample_fmt or "").startswith(("flt", "dbl")))


def _lost(measured: list[tuple[float, float, float]]) -> tuple[float, float, int]:
    """Of the loud pieces: the share that mono loses, how far the ratio of the two sides moves in
    dB, and the louder side."""
    pieces = np.array(measured or [(0.0, 0.0, 0.0)])
    # A float file can hold a sample that is no number, or too large for one.
    left, right, mono = np.where(np.isfinite(pieces).all(axis=1, keepdims=True), pieces, 0.0).T
    power = left + right
    loudest = float(np.quantile(power, _LOUDEST))
    if loudest <= 0:
        return 0.0, 0.0, 0
    loud = power >= loudest * 10 ** (-_LOUD_DB / 10)
    left, right, mono = left[loud], right[loud], mono[loud]
    lost = mono < np.maximum(left, right) * 10 ** (-_LOST_DB / 10)
    tiny = loudest * 1e-9
    low, high = np.quantile(10 * np.log10((left + tiny) / (right + tiny)), (0.05, 0.95))
    return float(np.mean(lost)), float(high - low), int(right.sum() > left.sum())


def _pieces(chunks: Iterable[np.ndarray]) -> Iterator[np.ndarray]:
    """The whole pieces in *chunks*, and what is left at the end."""
    left = np.zeros((0, 2), dtype=np.float32)
    for chunk in chunks:
        left = np.concatenate([left, chunk])
        whole = len(left) // _PIECE * _PIECE
        yield from left[:whole].reshape(-1, _PIECE, 2)
        left = left[whole:]
    if len(left):
        yield left


def _measure(piece: np.ndarray) -> tuple[float, float, float]:
    """The power of each side of *piece*, and of the two in mono, in the range of a voice."""
    low, high = (round(hz * len(piece) / _RATE) for hz in _VOICE_HZ)
    with np.errstate(invalid="ignore", over="ignore"):
        left, right = np.fft.rfft(piece, axis=0)[low : high + 1].T
        powers = (np.vdot(side, side).real for side in (left, right, (left + right) / 2))
        return float(next(powers)), float(next(powers)), float(next(powers))

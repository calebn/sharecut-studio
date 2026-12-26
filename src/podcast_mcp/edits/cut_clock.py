"""Where each second of a recording plays after cuts, without the clips themselves."""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Iterable, Iterator, Sequence
from itertools import islice, pairwise
from typing import NamedTuple

from podcast_mcp.engines.ranges import SPAN_EPS_S
from podcast_mcp.models import Clip, ReinsertPad

EPS = 1e-3
ZERO = 10_000.0
"""Where a clock has its first second, so that a cut may begin before that."""

_FOREVER = 1e6
_HAIR = 1e-9


class Cut(NamedTuple):
    """A cut of the edit log: ``start`` is on the clock of its moment, after the cuts before it."""

    record_id: str
    start: float
    duration: float
    pad: ReinsertPad | None


class Stretch(NamedTuple):
    """Seconds of the recording that play one after the other, ``shift`` later than there."""

    first: float
    last: float
    shift: float

    @property
    def begins(self) -> float:
        return self.first + self.shift

    @property
    def ends(self) -> float:
        return self.last + self.shift


class Clock:
    """What plays after each cut. It cuts and opens as the engine does with clips.

    Following hundreds of cuts takes hundreds of passes over all that plays, so it keeps
    numbers and not clips.
    """

    def __init__(self, stretches: Iterable[Stretch] = (Stretch(0.0, _FOREVER, ZERO),)) -> None:
        """Without *stretches*, a recording that has no end."""
        self._stretches = sorted(stretches, key=lambda s: s.begins)

    def __iter__(self) -> Iterator[Stretch]:
        return iter(self._stretches)

    def make(self, cut: Cut) -> None:
        """Make *cut* and its gap."""
        start, end = cut.start, cut.start + cut.duration
        if end <= start:
            return
        out = []
        for stretch in self._stretches:
            first, last, shift = stretch
            begins, ends = first + shift, last + shift
            if ends <= start + _HAIR:
                out.append(stretch)
            elif begins >= end - _HAIR:
                out.append(Stretch(first, last, shift - cut.duration))
            elif begins < start - _HAIR or ends > end + _HAIR:
                if begins < start - SPAN_EPS_S:
                    out.append(Stretch(first, start - shift, shift))
                if ends > end + _HAIR:
                    out.append(Stretch(end - shift, last, shift - cut.duration))
        self._stretches = out
        if cut.pad is not None:
            self.open(start + cut.pad.offset_from_seam, cut.pad.sec)

    def open(self, at: float, sec: float) -> None:
        """Move everything from *at* on *sec* later."""
        out = []
        for stretch in self._stretches:
            first, last, shift = stretch
            begins, ends = first + shift, last + shift
            if begins >= at - _HAIR:
                out.append(Stretch(first, last, shift + sec))
            elif begins + SPAN_EPS_S < at < ends - SPAN_EPS_S:
                out.append(Stretch(first, at - shift, shift))
                out.append(Stretch(at - shift, last, shift + sec))
            else:
                out.append(stretch)
        self._stretches = out

    def between(self, start: float, end: float) -> Iterator[tuple[float, float]]:
        """The seconds of one recording that play from *start* to *end* now."""
        at = bisect_right(self._stretches, start, key=lambda s: s.begins) - 1
        for first, last, shift in islice(self._stretches, max(at, 0), None):
            if first + shift >= end:
                return
            yield max(first, start - shift), min(last, end - shift)

    def place(self, sec: float) -> float | None:
        """Where second *sec* of one recording is now; None when a cut took it out."""
        at = bisect_right(self._stretches, sec + EPS, key=lambda s: s.first) - 1
        if at < 0 or sec >= self._stretches[at].last - EPS:
            return None
        return sec + self._stretches[at].shift


def lags_behind(clips: Sequence[Clip], clock: Clock) -> list[tuple[float, float]]:
    """How much later than on *clock* each of *clips* plays, with its length."""
    lags: list[tuple[float, float]] = []
    for clip in clips:
        length = clip.source_end - clip.source_start
        middle = clip.source_start + length / 2
        if (at := clock.place(middle)) is not None:
            lags.append((clip.timeline_start + length / 2 - at, length))
    return sorted(lags)


def share_at(lag: float, clips: Sequence[Clip], clock: Clock, *, within: float = EPS) -> float:
    """The share of *clips* that plays *lag* later than on *clock*."""
    total = sum(clip.source_end - clip.source_start for clip in clips)
    lags = lags_behind(clips, clock)
    agreeing = sum(length for other, length in lags if abs(other - lag) <= within)
    return agreeing / total if total else 0.0


def lag_behind(clips: Sequence[Clip], clock: Clock) -> tuple[float, float]:
    """How much later than on *clock* most of *clips* plays, and the share that does."""
    total = sum(clip.source_end - clip.source_start for clip in clips)
    lag, passed = 0.0, 0.0
    for other, length in lags_behind(clips, clock):
        if passed < total / 2:
            lag = other
        passed += length
    return lag, share_at(lag, clips, clock)


def in_order(spans: Sequence[tuple[float, float]]) -> list[int]:
    """The most of *spans*, which are in timeline order, that is still in recorded order.

    What it leaves out was moved, or is a copy, like a teaser.
    """
    if all(end <= start + EPS for (_, end), (start, _) in pairwise(spans)):
        return list(range(len(spans)))
    best: list[tuple[float, int | None]] = []
    for index, (start, end) in enumerate(spans):
        ahead = [(best[i][0], i) for i in range(index) if spans[i][1] <= start + EPS]
        weight, before = max(ahead, default=(0.0, None))
        best.append((weight + end - start, before))
    kept: list[int] = []
    at: int | None = max(range(len(best)), key=lambda i: best[i][0])
    while at is not None:
        kept.append(at)
        at = best[at][1]
    return kept[::-1]

"""Where name titles go that share a spot of the frame at the same moment."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

#: Titles meet only when both are up for longer than this: a moved one can end a rounding step late.
_MEET_SEC = 0.001


@dataclass(frozen=True, slots=True)
class TitleBox:
    """The box around a title at its usual place, and when it is up. *top* counts down."""

    start_sec: float
    end_sec: float
    left: int
    right: int
    top: int
    bottom: int


def stacked_lifts(boxes: Sequence[TitleBox], *, gap: int, ceiling: int) -> tuple[int, ...]:
    """How far up each box goes to stay *gap* clear of the ones that are up with it.

    The first on screen keeps its place, and a title keeps its own for all of its time. One that
    would pass *ceiling* stays at its usual place.
    """
    lifts = [0] * len(boxes)
    placed: list[tuple[TitleBox, int, int]] = []
    for index in sorted(range(len(boxes)), key=lambda i: (boxes[i].start_sec, i)):
        box = boxes[index]
        height = box.bottom - box.top
        met = sorted(
            (
                (top, bottom)
                for other, top, bottom in placed
                if other.start_sec < box.end_sec - _MEET_SEC
                and other.end_sec > box.start_sec + _MEET_SEC
                and other.left < box.right
                and other.right > box.left
            ),
            key=lambda span: -span[1],
        )
        bottom = box.bottom
        for other_top, other_bottom in met:
            if other_bottom > bottom - height - gap and other_top < bottom + gap:
                bottom = min(bottom, other_top - gap)
        if bottom - height < ceiling:
            bottom = box.bottom
        lifts[index] = box.bottom - bottom
        placed.append((box, bottom - height, bottom))
    return tuple(lifts)

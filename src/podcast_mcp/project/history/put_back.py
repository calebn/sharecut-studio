"""What moved when a cut was made and its Restore put the same audio back later.

A time inside the cut would stop at the cut, and never be put back. So the two are taken out of
the moves between them, as if the cut had never been made.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from podcast_mcp.edits.timeline_moves import CutOut, Opened, TimelineMove

_EPS = 1e-6

_Moves = tuple[TimelineMove, ...]


@dataclass(frozen=True)
class PutBack(Opened):
    """What Restore opened for the audio of an earlier cut."""


def without_restored_cuts(moves: Sequence[TimelineMove]) -> _Moves:
    """*moves* without each cut that a :class:`PutBack` among them restores."""
    kept: _Moves = ()
    for move in moves:
        if isinstance(move, PutBack):
            uncut = _uncut(kept, move)
            kept = (*kept, Opened(move.at, move.duration)) if uncut is None else uncut
        else:
            kept = (*kept, move)
    return kept


def _uncut(moves: _Moves, back: PutBack) -> _Moves | None:
    """*moves* without the cut that *back* restores, or None when it is not one of them."""
    for index in range(len(moves) - 1, -1, -1):
        cut = moves[index]
        if not isinstance(cut, CutOut):
            continue
        for span in cut.spans:
            if abs(span[1] - span[0] - back.duration) > _EPS:
                continue
            others = tuple(other for other in cut.spans if other != span)
            seam = span[0] - sum(end - start for start, end in others if end <= span[0])
            for in_front in (False, True):
                later = _with_audio(moves[index + 1 :], seam, back, in_front=in_front)
                if later is not None:
                    cuts = (CutOut(others),) if others else ()
                    return (*moves[:index], *cuts, *later)
    return None


def _with_audio(moves: _Moves, seam: float, back: PutBack, *, in_front: bool) -> _Moves | None:
    """*moves* on a clock that still has the audio of *back*, at *seam* before them.

    None when they don't lead to the place where Restore put it. What was opened right at the
    seam went in front of that audio, or behind it.
    """
    long = back.duration
    out: list[TimelineMove] = []
    for move in moves:
        if isinstance(move, CutOut):
            spans: list[tuple[float, float]] = []
            gone = 0.0
            for start, end in sorted(move.spans):
                if end <= seam + _EPS:
                    spans.append((start, end))
                    gone += end - start
                elif start >= seam - _EPS:
                    spans.append((start + long, end + long))
                else:
                    return None  # A cut over both sides of another one: that has no Restore.
            out.append(CutOut(tuple(spans)))
            seam -= gone
        elif isinstance(move, Opened) and move.duration > 0:
            if move.at < seam - _EPS or (in_front and move.at <= seam + _EPS):
                out.append(Opened(move.at, move.duration))
                seam += move.duration
            else:
                out.append(Opened(move.at + long, move.duration))
        else:
            return None
    return tuple(out) if abs(seam - back.at) <= _EPS else None

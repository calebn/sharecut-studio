"""What moved when a cut was made and its Restore, or an Undo, put the same audio back later.

A time inside the cut would stop at the cut, and never be put back. So the two are taken out of
the moves between them, as if the cut had never been made.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace

from podcast_mcp.edits.timeline_moves import CutOut, Opened, TimelineMove, undone

_EPS = 1e-6

_Moves = tuple[TimelineMove, ...]


@dataclass(frozen=True)
class PutBack(Opened):
    """What a Restore, or the Undo of a cut, opened for the audio of an earlier cut."""


@dataclass(frozen=True)
class GapClosed(CutOut):
    """What the Undo of a gap or an insert closed: nothing that is put back can be from there."""


def taken_back(moves: Sequence[TimelineMove]) -> _Moves:
    """The moves that an Undo of *moves* makes, with what they put back marked as such."""
    out: list[TimelineMove] = []
    for move in reversed(moves):
        for back in undone([move]):
            if isinstance(back, Opened) and type(move) is CutOut:
                back = PutBack(back.at, back.duration)
            elif isinstance(back, CutOut) and type(move) is Opened:
                back = GapClosed(back.spans)
            out.append(back)
    return tuple(out)


def plain(moves: Sequence[TimelineMove]) -> _Moves:
    """*moves* without the marks, which mean nothing outside History."""
    return tuple(
        Opened(move.at, move.duration)
        if isinstance(move, PutBack)
        else CutOut(move.spans)
        if isinstance(move, GapClosed)
        else move
        for move in moves
    )


def without_restored_cuts(moves: Sequence[TimelineMove]) -> _Moves:
    """*moves* without each cut that a :class:`PutBack` among them restores."""
    kept: _Moves = ()
    for move in moves:
        if isinstance(move, PutBack):
            uncut = _uncut(kept, move)
            kept = (*kept, move) if uncut is None else uncut
        else:
            kept = (*kept, move)
    return kept


def _uncut(moves: _Moves, back: PutBack) -> _Moves | None:
    """*moves* without the cut that *back* restores, or None when it is not one of them."""
    for index in range(len(moves) - 1, -1, -1):
        cut = moves[index]
        if not isinstance(cut, CutOut) or isinstance(cut, GapClosed):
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


def _with_audio(
    moves: Sequence[TimelineMove], seam: float, back: PutBack, *, in_front: bool
) -> _Moves | None:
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
            out.append(replace(move, spans=tuple(spans)))
            seam -= gone
        elif isinstance(move, Opened) and move.duration > 0:
            if move.at < seam - _EPS or (in_front and move.at <= seam + _EPS):
                out.append(move)
                seam += move.duration
            else:
                out.append(replace(move, at=move.at + long))
        else:
            return None
    return tuple(out) if abs(seam - back.at) <= _EPS else None

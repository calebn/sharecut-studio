"""Where a moment goes in many edits in a row: the quick way and one edit at a time agree."""

from __future__ import annotations

import random

import pytest

from podcast_mcp.edits import move_places
from podcast_mcp.edits.move_places import Chain
from podcast_mcp.edits.timeline_moves import CutOut, Moved, Opened, Swapped, TimelineMove


def _one_at_a_time(moves: list[TimelineMove]) -> list[move_places.Move]:
    out = []
    for move in moves:
        if isinstance(move, CutOut):
            out += [move_places.cut(*span) for span in sorted(move.spans, reverse=True)]
        elif isinstance(move, Opened):
            out.append(move_places.opened(move.at, move.duration))
        elif isinstance(move, Moved):
            out.append(move_places.carried(move.start, move.end, move.insert_at))
        else:
            out.append(move_places.replaced(move.start, move.end, move.new_length))
    return out


def _random_moves(rng: random.Random) -> list[TimelineMove]:
    """Cuts from the end to the start, some with a pad, and now and then anything anywhere."""
    moves: list[TimelineMove] = []
    at = 100.0
    while at > 2.0 and len(moves) < 40:
        start = round(max(0.0, at - rng.choice([0.0, 0.5, 3.0, 7.0])), 1)
        length = rng.choice([0.2, 1.0, 2.5])
        moves.append(CutOut(((start, start + length),)))
        if rng.random() < 0.4:
            moves.append(Opened(start + rng.choice([-0.1, 0.0, 0.1]), 0.3))
        if rng.random() < 0.1:
            moves.append(CutOut(((50.0, 51.0), (20.0, 20.5))))
        if rng.random() < 0.1:
            moves.append(Opened(rng.uniform(1.0, 90.0), rng.choice([2.0, -0.7])))
        if rng.random() < 0.05:
            moves.append(Swapped(30.0, 33.0, rng.choice([1.0, 5.0])))
        if rng.random() < 0.05:
            moves.append(Moved(40.0, 45.0, rng.choice([10.0, 41.0, 60.0])))
        at = start
    return moves


def test_a_chain_moves_everything_as_its_edits_one_after_another_do() -> None:
    rng = random.Random(6033)
    for _ in range(150):
        moves = _random_moves(rng)
        steps, chain = _one_at_a_time(moves), Chain(moves)
        for _ in range(60):
            start = rng.choice([round(rng.uniform(0, 100), 1), rng.uniform(0, 100)])
            end = start + rng.choice([0.1, 0.2, 1.0, 5.0, 40.0])
            point: float = start
            span: tuple[float, float] | None = (start, end)
            changed = False
            for step in steps:
                point = step.point(point)
                if span is not None:
                    changed = changed or step.changes(*span)
                    span = step.span(*span)
            assert chain.point(start) == pytest.approx(point, abs=1e-9)
            assert chain.span(start, end) == (None if span is None else pytest.approx(span))
            assert chain.changes(start, end) == (changed or span is None)


def test_cuts_from_the_end_to_the_start_are_looked_at_together() -> None:
    cuts: list[TimelineMove] = [CutOut(((k * 10.0, k * 10.0 + 1.0),)) for k in range(500, 0, -1)]
    padded = [m for c in cuts for m in (c, Opened(c.spans[0][0], 0.2))]  # type: ignore[union-attr]
    for moves in (cuts, padded):
        [run] = move_places._runs(moves)
        assert len(run) == 500

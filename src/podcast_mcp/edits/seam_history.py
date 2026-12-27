"""Where a cut of the edit log is now, going by what History knows was moved since."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime

from podcast_mcp.edits.timeline_moves import (
    CutOut,
    Opened,
    TimelineMove,
    moves_from_stored,
    time_after,
)
from podcast_mcp.models import AppliedEditRecord, EpisodeProject
from podcast_mcp.models.history import MOVES_PARAM, HistoryEntry

_EPS = 1e-3
_Moves = tuple[TimelineMove, ...]


class SeamHistory:
    """The steps of History that ``project`` has gone through, read once for all its cuts."""

    def __init__(self, project: EpisodeProject) -> None:
        history = project.history
        self._steps = [
            (_moment(step.created_at), _moves_of(step))
            for step in history.entries[: history.cursor + 1]
        ]
        # What this edit moved so far, as when it restores several cuts.
        known = project._step_moves is not None
        now = (*(project._step_moves or ()), *(project._timeline_moves or ()))
        self._steps.append((None, now if known else None))

    def seam(self, record: AppliedEditRecord) -> tuple[float, ...]:
        """The seconds at which the cut of ``record`` can be now, after any pad of its own.

        More than one when something was opened right there since: that can be on either side.
        None at all when History doesn't tell: the step is gone, was made by an older version, or
        someone went back to an earlier one since.
        """
        made = _moment(record.applied_at)
        if record.timeline_start is None or made is None:
            return ()
        for index, (when, moves) in enumerate(self._steps):
            if when is None or when < made:
                continue
            if moves is None:
                return ()
            own = _own_cut(moves, record.timeline_start)
            if own is None:
                continue
            at = _after((record.timeline_start,), moves[own + 1 :])
            for _, later in self._steps[index + 1 :]:
                if later is None:
                    return ()
                at = _after(at, later)
            return at
        return ()


def _after(times: tuple[float, ...], moves: _Moves) -> tuple[float, ...]:
    for move in moves:
        there = [time_after(at, (move,)) for at in times]
        if isinstance(move, Opened) and move.duration > 0:
            there += [at for at in times if abs(at - move.at) <= _EPS]
        times = tuple(there) if len(there) == 1 else tuple(sorted(set(there)))
    return times


def _moment(stamp: str) -> datetime | None:
    try:
        moment = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def _moves_of(step: HistoryEntry) -> _Moves | None:
    rows = (step.params or {}).get(MOVES_PARAM)
    if rows is None or step.operation == "restore_history":
        return None
    return moves_from_stored(rows)


def _own_cut(moves: Sequence[TimelineMove], start: float) -> int | None:
    return next(
        (
            index
            for index, move in enumerate(moves)
            if isinstance(move, CutOut)
            and len(move.spans) == 1
            and abs(move.spans[0][0] - start) <= _EPS
        ),
        None,
    )

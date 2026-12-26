"""What moved on the timeline between two steps of History.

Every step keeps the moves that its edit made (``edits/timeline_moves.py``), so a time that was
read at one step can be found again at another: an overlay whose file took minutes to copy, or a
live switch during which someone cut.
"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import pairwise
from typing import Any

from podcast_mcp.edits.timeline_moves import (
    TimelineMove,
    moves_from_stored,
    stored_moves,
    undone,
)
from podcast_mcp.models.history import (
    HISTORY_ROOT_ID,
    MOVES_PARAM,
    UNDONE_PARAM,
    HistoryEntry,
    ProjectHistory,
    baseline_entry_id,
)

#: How often steps can be undone and done differently at one place before the oldest is forgotten.
_UNDONE_KEPT = 50

_Moves = tuple[TimelineMove, ...]


def with_moves(
    params: dict[str, Any] | None, moves: _Moves | None, replaced: Sequence[HistoryEntry]
) -> dict[str, Any]:
    """*params* of a new step with what it moved, and the undone steps that it takes the place of.

    A time read at one of those is as good as any other: someone started a copy, and then took
    back their last cut and made another.
    """
    kept: dict[str, Any] = {MOVES_PARAM: _stored(moves)}
    if replaced:
        rows = [[entry.id, (entry.params or {}).get(MOVES_PARAM)] for entry in replaced]
        earlier = (replaced[0].params or {}).get(UNDONE_PARAM, [])
        kept[UNDONE_PARAM] = [*earlier, rows][-_UNDONE_KEPT:]
    return {**(params or {}), **kept}


def _stored(moves: _Moves | None) -> list[list[Any]] | None:
    return None if moves is None else stored_moves(moves)


class _Unknown(Exception):
    pass


def _read(rows: Any) -> _Moves:
    if rows is None:
        raise _Unknown
    return moves_from_stored(rows)


def _made_by(entries: Sequence[HistoryEntry]) -> _Moves:
    return tuple(m for e in entries for m in _read((e.params or {}).get(MOVES_PARAM)))


def _place(history: ProjectHistory, step_id: str) -> tuple[int, _Moves]:
    """Where a step is among the entries, and what moved from there to it when it was undone."""
    entries = history.entries
    if step_id == HISTORY_ROOT_ID and (not entries or baseline_entry_id(entries) is not None):
        return -1, ()
    for index, entry in enumerate(entries):
        if entry.id == step_id:
            return index, ()
        for steps in (entry.params or {}).get(UNDONE_PARAM, []):
            ids = [row[0] for row in steps]
            if step_id in ids:
                made = steps[: ids.index(step_id) + 1]
                return index - 1, tuple(m for _, rows in made for m in _read(rows))
    raise _Unknown


def moves_between(history: ProjectHistory, start_id: str, end_id: str) -> _Moves | None:
    """What moved from one step to another, over Undo and Redo too; None when that is not known."""
    if start_id == end_id:
        return ()
    try:
        first, out = _place(history, start_id)
        last, into = _place(history, end_id)
        if last >= first:
            way = _made_by(history.entries[first + 1 : last + 1])
        else:
            way = undone(_made_by(history.entries[last + 1 : first + 1]))
        return (*undone(out), *way, *into)
    except _Unknown:
        return None


def joined_moves(
    joined: ProjectHistory,
    base_id: str,
    ours: ProjectHistory,
    theirs: ProjectHistory,
    unrecorded: _Moves | None,
) -> _Moves | None:
    """Make the steps of two sides fit in one row, and say what moves from the last one to now.

    Both went on from the step *base_id* without each other's edits, so where a step of one
    comes after a step of the other, it takes those back (mutates *joined*). The project now has
    the edits of both, with what *ours* moved since its last step (*unrecorded*).
    """

    def since_base(side: ProjectHistory, step_id: str) -> _Moves | None:
        return moves_between(side, base_id, step_id)

    side_of = {entry.id: side for side in (theirs, ours) for entry in side.entries}
    follows = {
        entry.id: before.id for side in (theirs, ours) for before, entry in pairwise(side.entries)
    }
    for before, entry in pairwise(joined.entries):
        if follows.get(entry.id) != before.id:
            moved = _way(
                since_base(side_of[before.id], before.id), since_base(side_of[entry.id], entry.id)
            )
            # The step of the other side took the place of the same undone ones, and keeps them.
            entry.params = {**(entry.asked or {}), MOVES_PARAM: _stored(moved)}
    last = joined.head_id()
    return _way(
        since_base(side_of.get(last, ours), last),
        _of_both(
            _then(since_base(ours, ours.head_id()), unrecorded),
            since_base(theirs, theirs.head_id()),
        ),
    )


def _then(first: _Moves | None, second: _Moves | None) -> _Moves | None:
    return None if first is None or second is None else (*first, *second)


def _way(start: _Moves | None, end: _Moves | None) -> _Moves | None:
    """From one place to another, from what moved to each of them since the same step."""
    return _then(None if start is None else undone(start), end)


def _of_both(ours: _Moves | None, theirs: _Moves | None) -> _Moves | None:
    """What two sides moved; when both did, nobody knows how one's moves go after the other's."""
    return None if ours and theirs else _then(ours, theirs)

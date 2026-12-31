"""What moved on the timeline between two steps of History.

Every step keeps the moves that its edit made (``edits/timeline_moves.py``), so a time that was
read at one step can be found again at another: an overlay whose file took minutes to copy, or a
live switch during which someone cut.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from itertools import pairwise
from typing import Any

from podcast_mcp.edits.timeline_moves import (
    Opened,
    TimelineMove,
    moves_from_stored,
    stored_moves,
    undone,
)
from podcast_mcp.models.history import (
    CARRIED_CLIPS_PARAM,
    EXPORTED_PARAM,
    HISTORY_ROOT_ID,
    LEFT_OUT_PARAM,
    LINK_WRITER_PARAM,
    MOVES_PARAM,
    UNDONE_PARAM,
    HistoryEntry,
    ProjectHistory,
    baseline_entry_id,
)
from podcast_mcp.project.history.put_back import (
    PutBack,
    plain,
    taken_back,
    without_restored_cuts,
)

_RESTORE_OP = "restore_history"
_RESTORE_CUT_OP = "revert_applied_edit"
_START_TITLE = "the start of the episode"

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
    """The moves of a step. What a damaged file or a newer version wrote is as good as unknown."""
    if rows is None:
        raise _Unknown
    try:
        times = [
            t for _, *at in rows for part in at for t in (part if type(part) is list else [part])
        ]
        if all(math.isfinite(t) for t in times):
            return moves_from_stored(rows)
    except (KeyError, TypeError, ValueError) as exc:
        raise _Unknown from exc
    raise _Unknown


def _made_by(entries: Sequence[HistoryEntry]) -> _Moves:
    return tuple(m for e in entries for m in _moves_of(e))


def _moves_of(entry: HistoryEntry) -> _Moves:
    moves = _read((entry.params or {}).get(MOVES_PARAM))
    return _restored(moves) if entry.operation == _RESTORE_CUT_OP else moves


def _restored(moves: _Moves) -> _Moves:
    return tuple(PutBack(m.at, m.duration) if isinstance(m, Opened) else m for m in moves)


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


def _restore_target_id(history: ProjectHistory, entry: HistoryEntry) -> str | None:
    if entry.operation != _RESTORE_OP or not entry.params:
        return None
    if "to_entry_id" in entry.params:
        target = entry.params["to_entry_id"]
        return HISTORY_ROOT_ID if target is None else str(target)
    if "snapshot_id" in entry.params:
        snap_id = entry.params["snapshot_id"]
        saved = next((s for s in history.snapshots if s.id == snap_id), None)
        return saved.entry_id if saved is not None else None
    if entry.params.get("to_label") == _START_TITLE:
        return HISTORY_ROOT_ID
    return None


def _step_moves(history: ProjectHistory, first: int, last: int) -> _Moves:
    return without_restored_cuts(_all_moves(history, first, last))


def _all_moves(history: ProjectHistory, first: int, last: int) -> _Moves:
    if first == last:
        return ()
    if last < first:
        return taken_back(_step_moves(history, last, first))
    entries = history.entries
    for r in range(last, first, -1):
        target_id = _restore_target_id(history, entries[r])
        if target_id is None:
            continue
        try:
            t_idx, into = _place(history, target_id)
        except _Unknown:
            continue
        if not into and t_idx < r:
            # Keep older-version missing-moves refusal across any restored step.
            _made_by(entries[min(first, t_idx) + 1 : r + 1])
            return (*_step_moves(history, first, t_idx), *_made_by(entries[r + 1 : last + 1]))
    return _made_by(entries[first + 1 : last + 1])


def moves_between(history: ProjectHistory, start_id: str, end_id: str) -> _Moves | None:
    """What moved from one step to another, over Undo and Redo too; None when that is not known."""
    if start_id == end_id:
        return ()
    try:
        first, out = _place(history, start_id)
        last, into = _place(history, end_id)
        # Nothing tells whether an undone step was a Restore. Taking a gap for one as well
        # matters only to a time in the gap itself.
        back = taken_back(_restored(out))
        return plain(without_restored_cuts((*back, *_all_moves(history, first, last), *into)))
    except _Unknown:
        return None


def steps_near_undone(history: ProjectHistory, step_id: str) -> list[str]:
    """The steps that may play what *step_id* played, which was undone, the likeliest first.

    Audio that it had put back isn't in the last step before it. It is in the show now when it
    was put back again, and in the one from before its cut. There are none for a step that
    History still has, or knows nothing of.
    """
    if any(entry.id == step_id for entry in history.entries):
        return []
    try:
        index, _ = _place(history, step_id)
    except _Unknown:
        return []
    before = [HISTORY_ROOT_ID, *(entry.id for entry in history.entries[: index + 1])]
    return [before.pop(), history.head_id(), *reversed(before)]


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
            files = (LEFT_OUT_PARAM, EXPORTED_PARAM, CARRIED_CLIPS_PARAM, LINK_WRITER_PARAM)
            kept = {k: v for k, v in (entry.params or {}).items() if k in files}
            entry.params = {**(entry.asked or {}), **kept, MOVES_PARAM: _stored(moved)}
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

"""A cut whose audio is back is taken out of the moves of a show."""

from __future__ import annotations

from podcast_mcp.edits.timeline_moves import CutOut, Opened, TimelineMove
from podcast_mcp.models import HistoryEntry, ProjectHistory
from podcast_mcp.project.history.moves import moves_between, with_moves


def _history(*steps: tuple[str, TimelineMove]) -> ProjectHistory:
    entries = [HistoryEntry(id="start", label="initial", snapshot_file="s.json")]
    entries += [
        HistoryEntry(
            id=f"step{n}",
            label=operation,
            operation=operation,
            snapshot_file="s.json",
            params=with_moves(None, (move,), []),
        )
        for n, (operation, move) in enumerate(steps)
    ]
    return ProjectHistory(cursor=len(entries) - 1, entries=entries)


CUT = ("cut", CutOut(((60.0, 64.0),)))


def test_going_back_over_a_restore_and_its_cut_moves_nothing() -> None:
    history = _history(CUT, ("revert_applied_edit", Opened(60.0, 4.0)))
    assert moves_between(history, "step1", "start") == ()
    assert moves_between(history, "start", "step1") == ()


def test_a_pause_is_not_the_audio_of_a_cut_in_its_place() -> None:
    history = _history(CUT, ("insert_gap", Opened(60.0, 4.0)))
    back = moves_between(history, "step1", "start")
    assert back == (CutOut(((60.0, 64.0),)), Opened(60.0, 4.0))
    assert moves_between(history, "start", "step1") == back

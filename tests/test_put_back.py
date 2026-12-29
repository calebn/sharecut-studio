"""A cut whose audio is back is taken out of the moves of a show."""

from __future__ import annotations

import pytest

from podcast_mcp.edits.timeline_moves import CutOut, Opened, TimelineMove
from podcast_mcp.models import HistoryEntry, ProjectHistory
from podcast_mcp.models.history import MOVES_PARAM
from podcast_mcp.project.history import put_back
from podcast_mcp.project.history.moves import moves_between, with_moves
from podcast_mcp.project.history.put_back import PutBack, without_restored_cuts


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


def test_a_pause_tried_and_cut_out_again_many_times_stays_quick() -> None:
    history = _history(*[("insert_gap", Opened(60.0, 4.0)), CUT] * 200)
    places = put_back._places_before
    longest = 0

    def counted(move, at):
        nonlocal longest
        before = places(move, at)
        longest = max(longest, len(before))
        return before

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(put_back, "_places_before", counted)
        assert moves_between(history, "step399", "start") is not None
    assert 0 < longest <= 2


@pytest.mark.parametrize(
    "rows",
    [[["zzz", 1]], [["cut", [1]]], [["open", None, 2]], [["open", 1]], 5, "abc"],
    ids=["a newer kind", "one end", "no number", "too short", "a number", "a word"],
)
def test_what_a_damaged_step_moved_is_unknown(rows) -> None:
    history = _history(CUT, ("insert_gap", Opened(70.0, 1.0)))
    history.entries[-1].params = {MOVES_PARAM: rows}
    assert moves_between(history, "start", "step1") is None
    assert moves_between(history, "start", "step0") == (CUT[1],)


@pytest.mark.parametrize("newest_first", [True, False])
def test_many_equal_cuts_restored_one_by_one_are_each_found_at_once(
    monkeypatch, newest_first
) -> None:
    count, tried = 200, 0
    plain = put_back._with_audio

    def counted(*args, **kwargs):
        nonlocal tried
        tried += 1
        return plain(*args, **kwargs)

    monkeypatch.setattr(put_back, "_with_audio", counted)
    cuts = [CutOut(((9.0 * n, 9.0 * n + 1.0),)) for n in range(count)]
    order = reversed(range(count)) if newest_first else range(count)
    backs = [PutBack(9.0 * n if newest_first else 10.0 * n, 1.0) for n in order]
    moves = [*cuts, *backs]
    assert without_restored_cuts(moves) == ()
    assert tried == count
    assert len(without_restored_cuts(moves[:-1])) == 1

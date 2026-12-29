"""Entries that move together: one Undo takes back a whole recorded take's video (#6534)."""

from __future__ import annotations

from typing import Any

import pytest

from podcast_mcp.models.history import EXPORT_FACTS_OPERATION, HistoryEntry, ProjectHistory

LAND = "land_video_segment"
TAKE_0 = {"session_id": "s", "take_index": 0}
TAKE_1 = {"session_id": "s", "take_index": 1}


def _entry(
    operation: str | None, params: dict[str, Any] | None = None, author: str = "system"
) -> HistoryEntry:
    return HistoryEntry(
        id="x", label="x", snapshot_file="x", operation=operation, params=params, author=author
    )


BASE = _entry(None)
A = _entry(LAND, TAKE_0)
B = _entry(LAND, TAKE_1)
CUT = _entry("cut", TAKE_0)
PREVIEW = _entry("render_preview")
FACTS = _entry(EXPORT_FACTS_OPERATION)


def _moves(cursor: int, *entries: HistoryEntry) -> tuple[int | None, int | None]:
    """Where the cursor lands after Undo and after Redo."""
    move = ProjectHistory(cursor=cursor, entries=list(entries)).navigation()
    return (None if move.undo_origin is None else move.undo_origin - 1), move.redo_index


@pytest.mark.parametrize(
    ("cursor", "entries", "undo_to", "redo_to"),
    [
        pytest.param(3, (BASE, A, A, A), 0, None, id="whole_take_back"),
        pytest.param(0, (BASE, A, A, A), None, 3, id="whole_take_again"),
        pytest.param(2, (BASE, A, A, A), 0, 3, id="from_the_middle"),
        pytest.param(3, (BASE, A, PREVIEW, A), 0, None, id="across_a_preview"),
        pytest.param(0, (BASE, A, PREVIEW, A, PREVIEW, CUT), None, 3, id="again_across_a_preview"),
        pytest.param(3, (BASE, A, CUT, A), 2, None, id="an_edit_between_splits"),
        pytest.param(0, (BASE, A, CUT, A), None, 1, id="redo_stops_at_the_edit"),
        pytest.param(3, (BASE, A, B, B), 1, None, id="another_take_stays"),
        pytest.param(2, (BASE, A, _entry(LAND, TAKE_0, "host")), 1, None, id="another_author"),
        pytest.param(2, (BASE, CUT, CUT), 1, None, id="other_operations_move_alone"),
        pytest.param(2, (BASE, _entry(LAND), _entry(LAND)), 1, None, id="no_params_move_alone"),
        pytest.param(2, (A, A, A), 0, None, id="first_entry_is_never_taken_back"),
        pytest.param(0, (BASE, PREVIEW, A, A), None, 1, id="redo_still_lands_on_a_preview"),
        pytest.param(2, (BASE, CUT, FACTS), 0, None, id="undo_goes_past_what_an_export_noted"),
        pytest.param(2, (BASE, CUT, FACTS, CUT), 0, 3, id="and_so_does_the_undo_after_it"),
        pytest.param(1, (BASE, CUT, FACTS, CUT), 0, 3, id="redo_goes_past_it_too"),
        pytest.param(0, (BASE, CUT, FACTS, CUT), None, 2, id="redo_brings_it_back_with_the_edit"),
        pytest.param(1, (BASE, FACTS), None, None, id="an_export_alone_is_nothing_to_undo"),
        pytest.param(3, (BASE, A, FACTS, A), 0, None, id="a_take_across_an_export"),
    ],
)
def test_what_one_undo_and_one_redo_move(
    cursor: int, entries: tuple[HistoryEntry, ...], undo_to: int | None, redo_to: int | None
) -> None:
    assert _moves(cursor, *entries) == (undo_to, redo_to)

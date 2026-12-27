"""Moving, duplicating, pasting or cutting a part at times that are not in the show."""

from __future__ import annotations

import math
from pathlib import Path

import pytest

from late_view import Show
from podcast_mcp.services.document.timeline import TimelineService
from podcast_mcp.util.coded_error import CodedError
from test_held_times import _layout


@pytest.fixture
def show(minimal_project: Path) -> Show:
    """It ends at 145 s, with the music."""
    return Show(minimal_project)


@pytest.mark.parametrize("command", ["MoveSegment", "DuplicateSegment"])
@pytest.mark.parametrize(
    ("start", "end", "at"),
    [
        (10, 16, -3),
        (10, 16, 500),
        (10, 16, math.nan),
        (-5, 6, 20),
        (300, 320, 5),
        (10, math.inf, 5),
    ],
)
def test_times_outside_the_show_are_refused_and_nothing_changes(
    show: Show, command: str, start: float, end: float, at: float
) -> None:
    before = _layout(show, "host")
    with pytest.raises(CodedError) as refused:
        show.send(command, {"source_start": start, "source_end": end, "insert_at": at})
    assert refused.value.code == "out_of_range"
    assert _layout(show, "host") == before


def test_a_part_reaching_past_the_end_stops_there(show: Show) -> None:
    show.send("DuplicateSegment", {"source_start": 100, "source_end": 200, "insert_at": 0})
    assert _layout(show, "host")[:2] == [(0, 100, 105), (45, 0, 30)]


def test_a_part_can_go_to_the_very_end(show: Show) -> None:
    show.send("DuplicateSegment", {"source_start": 10, "source_end": 16, "insert_at": 145})
    assert _layout(show, "host")[-1] == (145, 10, 16)
    # A hair past the end, as a rounded time can be, leaves no hole.
    show.send("DuplicateSegment", {"source_start": 10, "source_end": 16, "insert_at": 151.0009})
    assert _layout(show, "host")[-1] == (151, 10, 16)


def test_the_end_that_a_refusal_names_is_accepted(show: Show) -> None:
    """The show ends between two milliseconds."""
    part = {"source_start": 10, "source_end": 10 + 2 / 3}
    show.send("DuplicateSegment", {**part, "insert_at": 145})
    with pytest.raises(CodedError, match=r"ends at 145\.667 s") as refused:
        show.send("DuplicateSegment", {**part, "insert_at": 200})
    assert refused.value.code == "out_of_range"
    show.send("DuplicateSegment", {**part, "insert_at": 145.667})


@pytest.mark.parametrize("at", [-3, math.nan])
@pytest.mark.parametrize("mode", ["ripple", "gap"])
def test_a_paste_before_the_start_is_refused(show: Show, mode: str, at: float) -> None:
    held = TimelineService(show.sync.ws).copy_segment(10, 16, ["host", "guest"]).model_dump()
    with pytest.raises(CodedError) as refused:
        show.send("PasteSegment", {**held, "insert_at": at, "mode": mode})
    assert refused.value.code == "out_of_range"


@pytest.mark.parametrize("mode", ["ripple", "gap"])
def test_a_cut_after_the_end_is_refused_and_leaves_no_step(show: Show, mode: str) -> None:
    head = show.sync.ws.project.history.head_id()
    cut = {"mode": mode, "track_ids": ["host"], "override_audio_checks": True}
    with pytest.raises(CodedError, match="runs from 0 to 145 s") as refused:
        show.send("CutRange", {"start": 150, "end": 155, **cut})
    assert refused.value.code == "out_of_range"
    assert show.sync.ws.project.history.head_id() == head
    show.send("CutRange", {"start": 104, "end": 155, **cut})
    assert _layout(show, "host")[-1] == (100, 100, 104)

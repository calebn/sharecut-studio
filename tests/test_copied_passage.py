"""What a copied passage takes along: the music in it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from late_view import Show
from podcast_mcp.edits.timeline_ops import PasteRejectedError
from podcast_mcp.services.document.timeline import TimelineService
from test_held_times import _layout


@pytest.fixture
def show(minimal_project: Path) -> Show:
    """With music under both speakers from the start."""
    show = Show(minimal_project)
    show.send("MoveClips", {"clips": [{"clip_id": "m", "track_id": "music", "timeline_start": 0}]})
    return show


def _paste(
    show: Show, start: float, end: float, at: float, *, tracks: list[str] | None = None, **how: Any
) -> None:
    held = TimelineService(show.sync.ws).copy_segment(start, end, tracks).model_dump()
    show.send("PasteSegment", {"insert_at": at, "mode": "ripple", **held, **how})


def test_a_passage_brings_its_music_and_makes_room_for_it(show: Show) -> None:
    _paste(show, 10, 14, 20)
    around = [(0, 0, 20), (20, 10, 14), (24, 20, 30)]
    assert _layout(show, "music") == around
    assert _layout(show, "guest") == around


def test_the_speakers_alone_leave_the_music_where_it_is(show: Show) -> None:
    _paste(show, 10, 14, 20, tracks=["host", "guest"])
    assert _layout(show, "music") == [(0, 0, 30)]
    assert _layout(show, "guest") == [(0, 0, 20), (20, 10, 14), (24, 20, 30)]


def test_music_alone_goes_over_the_show_and_never_moves_it(show: Show) -> None:
    before = _layout(show, "host")
    with pytest.raises(PasteRejectedError, match="mode gap") as refused:
        _paste(show, 10, 14, 40, tracks=["music"])
    assert refused.value.code == "paste_unknown_track"
    _paste(show, 10, 14, 40, tracks=["music"], mode="gap")
    assert _layout(show, "music") == [(0, 0, 30), (40, 10, 14)]
    assert _layout(show, "host") == before

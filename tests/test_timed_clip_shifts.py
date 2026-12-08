"""Readers that took one shift for a whole clip now follow a timing map piece by piece (#2956)."""

from __future__ import annotations

from podcast_mcp.edits.verdict_cache import _heard
from podcast_mcp.models import Clip
from test_timed_clip_consumers import _clip


def test_the_heard_key_of_an_untimed_clip_is_unchanged() -> None:
    clip = Clip(
        id="a", track_id="host", source_id="s", source_start=10, source_end=40, timeline_start=100
    )
    assert _heard(clip, 90, 120) == [
        "host",
        "s",
        90.0,
        10.0,
        30.0,
        100.0,
        120,
        0,
        None,
        "fade",
        [],
        None,
    ]


def test_two_step_maps_with_the_same_window_hear_differently() -> None:
    first = _clip(source_id="s")
    second = _clip(source_id="s", timing={"steps": [{"at": 20, "delta_sec": 3}]})
    assert _heard(first, 90, 140) != _heard(second, 90, 140)

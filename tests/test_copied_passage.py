"""What a copied passage takes along: the music in it and its volume changes."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path
from typing import Any

import pytest

from actors import HOST_AGENT
from late_view import Show
from podcast_mcp.edits.envelope_ripple import level_after
from podcast_mcp.edits.timeline_ops import PasteRejectedError
from podcast_mcp.engines.ducking import DuckingParams, EnvPoint, plan_envelope
from podcast_mcp.engines.music_mix import compose_music_envelope
from podcast_mcp.models import AutomationEnvelope, AutomationPoint
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.document.timeline import TimelineService
from podcast_mcp.services.document_sync.commands import DocumentCommand
from test_held_times import _layout

pytestmark = pytest.mark.agent_review_required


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


# The guest is turned down over a cough at 12-14 s.
COUGH = [(11.9, 1.0), (12.0, 0.0), (14.0, 0.0), (14.1, 1.0)]


def _draw(show: Show, track: str, points: list[tuple[float, float]]) -> None:
    drawn = [{"id": f"{track}{at}", "time": at, "value": value} for at, value in points]
    show.send("SetEnvelope", {"track_id": track, "points": drawn, "expected_points": []})


def _curve(show: Show, track: str) -> list[EnvPoint]:
    envelopes = show.sync.ws.project.mix.automation_envelopes
    return [
        EnvPoint(p.id, p.time, p.value)
        for env in envelopes
        if env.track_id == track
        for p in env.points
    ]


def _levels(show: Show, track: str, *times: float) -> list[float]:
    curve = _curve(show, track)
    return [round(level_after(curve, time), 2) for time in times]


def _duplicate(show: Show, start: float, end: float, at: float) -> None:
    show.send("DuplicateSegment", {"source_start": start, "source_end": end, "insert_at": at})


@pytest.mark.parametrize("how", ["duplicate", "ripple", "gap"])
def test_a_part_turned_down_is_turned_down_in_the_copy(show: Show, how: str) -> None:
    _draw(show, "guest", COUGH)
    if how == "duplicate":
        _duplicate(show, 10, 16, 0)
    else:
        _paste(show, 10, 16, 0, tracks=["host", "guest"], mode=how)
    assert _levels(show, "guest", 1, 3, 5) == [1, 0, 1]
    later = 0 if how == "gap" else 6
    assert _levels(show, "guest", later + 10, later + 13, later + 15) == [1, 0, 1]


def test_a_cut_part_keeps_its_volume_where_it_is_pasted(show: Show) -> None:
    _draw(show, "guest", COUGH)
    held = TimelineService(show.sync.ws).copy_segment(10, 16, ["host", "guest"]).model_dump()
    show.cut(10, 16)
    show.send("PasteSegment", {"insert_at": 2, "mode": "ripple", **held})
    assert _levels(show, "guest", 1, 3, 5, 7, 12) == [1, 1, 0, 1, 1]


@pytest.mark.parametrize("how", ["duplicate", "ripple", "gap"])
def test_a_copy_put_in_a_quiet_part_is_as_loud_as_it_was(show: Show, how: str) -> None:
    _draw(show, "host", [(19.9, 1.0), (20.0, 0.0), (28.0, 0.0), (28.1, 1.0)])
    if how == "duplicate":
        _duplicate(show, 2, 5, 23)
    else:
        _paste(show, 2, 5, 23, tracks=["host", "guest"], mode=how)
    end = 30 if how == "gap" else 33
    assert _levels(show, "host", 22, 24.5, 26.5, end) == [0, 1, 0, 1]


def test_a_paste_without_levels_takes_those_of_its_place(show: Show) -> None:
    """As an older clipboard, or an assistant's, holds none."""
    _draw(show, "host", [(19.9, 1.0), (20.0, 0.25)])
    _paste(show, 2, 5, 23, tracks=["host", "guest"], levels=None)
    assert _levels(show, "host", 22, 24.5, 28) == [0.25, 0.25, 0.25]


def test_a_volume_change_that_waits_is_approved_after_a_copy(show: Show) -> None:
    _draw(show, "guest", COUGH)
    waiting = show.sync.submit(
        DocumentCommand(
            type="ProposeEnvelope",
            payload={
                "track_id": "guest",
                "points": [
                    {"id": "a", "time": 11, "value": 1},
                    {"id": "b", "time": 15, "value": 0.5},
                ],
                "expected_points": [p._asdict() for p in _curve(show, "guest")],
            },
            client_id="agent",
            client_seq=None,
            role="viewer",
        ),
        actor=HOST_AGENT,
    )
    assert waiting["ok"]
    _duplicate(show, 10, 16, 0)
    ids = [e.id for e in show.sync.ws.project.edit_decisions if not e.applied]
    assert len(ids) == 1
    result = show.send("ApproveEdits", {"ids": ids, "hold_blocked": True})
    assert result["review_result"]["held"] == []
    assert _levels(show, "guest", 3, 5.5, 13, 21.5, 30) == [0.75, 0.5, 1, 0.5, 0.5]


def test_a_copy_of_a_track_nobody_drew_on_stays_at_full_volume(show: Show) -> None:
    _draw(show, "guest", COUGH)
    held = TimelineService(show.sync.ws).copy_segment(2, 5, ["host", "guest"]).model_dump()
    _draw(show, "host", [(19.9, 1.0), (20.0, 0.25)])
    show.send("PasteSegment", {"insert_at": 23, "mode": "ripple", **held})
    assert _levels(show, "host", 22, 24.5, 28) == [0.25, 1, 0.25]


def _mix_music(show: Show) -> None:
    """What the next mix makes of the music's curve: 2 s fades at the ends of its audio."""
    project = show.sync.ws.project
    end = max(clip.timeline_end for clip in project.clips if clip.track_id == "music")
    drawn = _curve(show, "music")
    mixed = compose_music_envelope(
        drawn, end, 2.0, 2.0, speech_spans=[], duck_db=-12.0, has_dialogue=True
    )[0]
    _save_music(show, mixed)


def _save_music(show: Show, points: Iterable[EnvPoint]) -> None:
    saved = [AutomationPoint(id=p.id, time=p.time, value=p.value) for p in points]
    env = AutomationEnvelope(track_id="music", points=saved)
    with write_grant(WriteGrantKind.DISPATCHER):
        show.sync.ws.mutate("b", "a", lambda p: setattr(p.mix, "automation_envelopes", [env]))


def test_a_mix_fade_stays_at_the_end_of_the_music(show: Show) -> None:
    _mix_music(show)
    _paste(show, 0, 6, 20)
    assert _levels(show, "music", 0, 20, 24, 36) == [0, 1, 1, 0]
    assert len(_curve(show, "music")) == 4


@pytest.mark.parametrize("mode", ["ripple", "gap"])
def test_music_and_its_copy_keep_their_levels_through_the_next_mix(show: Show, mode: str) -> None:
    _draw(show, "music", [(12, 1.0), (13, 0.2), (16, 0.2), (17, 1.0)])
    _mix_music(show)
    _paste(show, 13, 16, 29, mode=mode)
    assert _levels(show, "music", 14.5, 20, 25, 29.5) == [0.2, 1, 1, 0.2]
    _mix_music(show)
    assert _levels(show, "music", 14.5, 20, 25, 29.5) == [0.2, 1, 1, 0.2]


def test_a_mix_after_apply_ducking_keeps_music_beside_a_copy_at_its_fade(show: Show) -> None:
    _mix_music(show)
    ducked = plan_envelope(
        [(9, 12)], _curve(show, "music"), DuckingParams(depth_db=-12), 30, 10_000
    ).points
    _save_music(show, ducked)
    _paste(show, 20, 24, 29, tracks=["music"], mode="gap")
    _mix_music(show)
    assert _levels(show, "music", 20, 27, 28.9, 31) == [1, 1, 1, 1]


def test_apply_ducking_after_a_paste_leaves_the_copied_music_audible(show: Show) -> None:
    def duck(end: float) -> None:
        curve = _curve(show, "music")
        params = DuckingParams(depth_db=-12)
        _save_music(show, plan_envelope([(9, 12)], curve, params, end, 10_000).points)

    _mix_music(show)
    duck(30)
    _paste(show, 6, 10, 30, tracks=["music"], mode="gap")
    duck(34)
    assert _levels(show, "music", 30.5, 32, 33.5) == [1, 1, 1]


def test_a_copy_keeps_a_level_that_only_the_fades_still_hold(show: Show) -> None:
    _draw(show, "music", [(8, 0.3)])
    _mix_music(show)
    span = {"start": 5, "end": 10, "track_ids": ["host", "guest", "music"], "mode": "ripple"}
    show.send("CutRange", {**span, "use_inaudible_opt": False, "override_audio_checks": True})
    assert _levels(show, "music", 15) == [0.3]
    _paste(show, 14, 17, 40, mode="gap")
    assert _levels(show, "music", 41) == [0.3]


def test_looping_music_leaves_no_points_behind(show: Show) -> None:
    _mix_music(show)
    for at in (30, 34, 38):
        _paste(show, 10, 14, at, tracks=["music"], mode="gap")
        _mix_music(show)
    assert len(_curve(show, "music")) == 4


def test_a_copy_has_the_level_of_a_line_that_starts_at_a_fade(show: Show) -> None:
    _mix_music(show)
    faded = [*_curve(show, "music"), EnvPoint("p", 28.0, 0.1)]
    show.send(
        "SetEnvelope",
        {
            "track_id": "music",
            "points": [p._asdict() for p in sorted(faded, key=lambda p: p.time)],
            "expected_points": [p._asdict() for p in _curve(show, "music")],
        },
    )
    heard = _levels(show, "music", 5, 9)
    _paste(show, 4, 10, 40, mode="gap")
    assert _levels(show, "music", 41, 45) == heard

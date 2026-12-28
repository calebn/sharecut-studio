"""Restore puts a cut back where it was made, also when that part was copied or moved since."""

from __future__ import annotations

from typing import Any

import pytest

from actors import HOST_PERSON
from late_view import Show
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.edit_log import restore_state
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.actor import acting_as
from podcast_mcp.models.history import MOVES_PARAM
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.document.boundary import TrimBoundaryTarget, boundary_context
from podcast_mcp.services.document.timeline import TimelineService
from test_held_times import _layout
from test_late_recording import _cut


@pytest.fixture
def show(minimal_project) -> Show:
    return Show(minimal_project)


def _cuts(show: Show) -> list[str]:
    return [record.id for record in show.sync.ws.project.editorial.edit_log]


def _restore(show: Show, *record_ids: str) -> list[dict[str, Any]]:
    result = show.send("RestoreAppliedEdit", {"ids": list(record_ids)})
    return result.get("restore_conflicts") or []


def _copy(show: Show, start: float, end: float, at: float) -> None:
    show.send("DuplicateSegment", {"source_start": start, "source_end": end, "insert_at": at})


def _forget_moves(show: Show) -> None:
    """History as an older version of the app wrote it."""
    for entry in show.sync.ws.project.history.entries:
        (entry.params or {}).pop(MOVES_PARAM, None)


def _tighten(show: Show, start: float, end: float) -> None:
    def cut(project: EpisodeProject) -> None:
        _cut(project, "pause", start, end, gap=0.5)

    with write_grant(WriteGrantKind.DISPATCHER), acting_as(HOST_PERSON):
        show.sync.ws.mutate("before", "after", cut)


@pytest.mark.parametrize("known", [True, False], ids=["history", "no history"])
def test_a_cut_goes_back_to_its_place_and_not_into_the_teaser(show, known) -> None:
    show.cut(10, 12)
    _copy(show, 8, 14, 0)
    before = _layout(show, "host")[:3]
    if not known:
        _forget_moves(show)
    assert _restore(show, *_cuts(show)) == []
    layout = _layout(show, "host")
    assert layout[:3] == before
    assert [clip[1:] for clip in layout[2:5]] == [(0, 10), (10, 12), (12, 30)]


@pytest.mark.parametrize("which", [0, 1], ids=["teaser", "passage"])
def test_the_same_words_cut_in_both_places_go_back_one_by_one(show, which) -> None:
    _copy(show, 8, 14, 0)
    show.cut(2, 4)
    show.cut(14, 16)
    other = _cuts(show)[1 - which]
    assert _restore(show, _cuts(show)[which]) == []
    back = next(at for at, start, _end in _layout(show, "host") if start == 10)
    assert back == [2, 14][which]
    assert _cuts(show) == [other]


def test_the_same_words_cut_in_both_places_are_not_guessed_at(show) -> None:
    _copy(show, 8, 14, 0)
    show.cut(2, 4)
    show.cut(14, 16)
    _forget_moves(show)
    before = _layout(show, "host")
    assert [c["code"] for c in _restore(show, _cuts(show)[0])] == ["seam_copied"]
    assert _layout(show, "host") == before


def test_the_ending_goes_back_to_the_end(show) -> None:
    show.cut(102, 105)
    _copy(show, 98, 102, 0)
    assert _restore(show, *_cuts(show)) == []
    assert _layout(show, "host")[-1] == (106, 102, 105)


def test_a_teaser_is_left_alone_when_the_cut_can_not_go_back(show) -> None:
    show.cut(10, 12)
    _copy(show, 8, 14, 0)
    show.send("InsertGap", {"at_time": 16, "duration_sec": 1.0})
    before = _layout(show, "host")
    assert [c["code"] for c in _restore(show, _cuts(show)[0])] == ["seam_copied"]
    assert _layout(show, "host") == before


def test_a_tightened_pause_goes_back_after_its_part_was_moved(show) -> None:
    _tighten(show, 20, 22)
    show.send("MoveSegment", {"source_start": 18, "source_end": 24, "insert_at": 5})
    assert _restore(show, *_cuts(show)) == []
    assert (7, 20, 22) in _layout(show, "host")


def test_a_tightened_pause_goes_back_beside_its_copy(show) -> None:
    _tighten(show, 20, 22)
    _copy(show, 18, 24, 0)
    assert _restore(show, *_cuts(show)) == []
    assert [at for at, start, _end in _layout(show, "host") if start == 20] == [26]


def test_a_move_to_where_it_is_changes_nothing(show) -> None:
    show.send("AddSocialClip", {"track_id": "host", "start": 8.0, "end": 12.0})
    before = show.sync.ws.project.model_dump(include={"timeline", "social"})
    show.send("MoveSegment", {"source_start": 10, "source_end": 16, "insert_at": 14})
    assert show.sync.ws.project.model_dump(include={"timeline", "social"}) == before


@pytest.mark.parametrize("stamp", ["", "2024-01-01", "2024-01-01T00:00:00"])
def test_a_cut_with_an_odd_time_is_still_listed(show, stamp) -> None:
    show.cut(10, 12)
    _copy(show, 8, 14, 0)
    project = show.sync.ws.project
    (record,) = project.editorial.edit_log
    record.applied_at = stamp
    assert restore_state(project, record).state == "ready"


def test_a_teaser_is_left_alone_when_it_is_all_that_has_the_cut_s_sides(show) -> None:
    show.cut(10, 12)
    _copy(show, 8, 14, 0)
    show.cut(14, 18)
    before = _layout(show, "host")
    conflicts = _restore(show, _cuts(show)[0])
    assert [c["code"] for c in conflicts] == ["seam_gone"]
    assert conflicts[0]["blocked_by"] == [_cuts(show)[1]]
    assert _layout(show, "host") == before
    assert _restore(show, _cuts(show)[1]) == []
    assert _restore(show, _cuts(show)[0]) == []
    assert _layout(show, "host")[2:5] == [(6, 0, 8), (14, 8, 10), (16, 10, 12)]


def test_a_cut_beside_one_that_was_restored_goes_back_to_its_place(show) -> None:
    _copy(show, 8, 14, 0)
    show.cut(2, 4)
    show.cut(14, 16)
    before = _layout(show, "host")
    show.cut(14, 15)
    assert _restore(show, _cuts(show)[2]) == []
    assert _restore(show, _cuts(show)[1]) == []
    assert _layout(show, "host")[:2] == before[:2]
    assert [at for at, start, _end in _layout(show, "host") if start == 10] == [14]


def test_a_cut_that_can_be_in_either_of_two_copies_is_not_guessed_at(show) -> None:
    _copy(show, 8, 14, 8)
    show.cut(10, 12)
    show.cut(14, 16)
    show.cut(10, 14)
    assert _restore(show, _cuts(show)[2]) == []
    before = _layout(show, "host")
    assert [c["code"] for c in _restore(show, _cuts(show)[0])] == ["seam_copied"]
    assert _layout(show, "host") == before


@pytest.mark.parametrize("known", [True, False], ids=["history", "no history"])
@pytest.mark.parametrize(
    ("copied", "then"), [((8, 14), (14, 18)), ((0, 14), (22, 30))], ids=["teaser", "whole start"]
)
def test_a_copy_that_is_all_that_is_left_is_left_alone(show, copied, then, known) -> None:
    show.cut(10, 12)
    _copy(show, *copied, 0)
    show.cut(*then)
    if not known:
        _forget_moves(show)
    before = _layout(show, "host")
    conflicts = _restore(show, _cuts(show)[0])
    assert [(c["code"], c["blocked_by"]) for c in conflicts] == [("seam_gone", [_cuts(show)[1]])]
    assert _layout(show, "host") == before


def test_a_cut_in_a_part_that_moved_goes_back_without_history(show) -> None:
    show.cut(10, 12)
    show.send("MoveSegment", {"source_start": 8, "source_end": 14, "insert_at": 60})
    _forget_moves(show)
    assert _restore(show, *_cuts(show)) == []
    assert (56, 10, 12) in _layout(show, "host")


def _go_back(show: Show) -> None:
    """One more edit, and back in History to the step before it: moves tell no place then."""
    head = show.sync.ws.project.history.head_id()
    show.send("SetTrackFader", {"track_id": "guest", "fader_db": -3.0})
    now = show.sync.ws.project.history.head_id()
    show.send("RestoreHistory", {"target": {"entry_id": head}, "expected_head_id": now})


def test_two_cuts_in_a_row_in_a_part_that_moved_go_back(show) -> None:
    show.cut(10, 12)
    show.cut(10, 12)
    show.send("MoveSegment", {"source_start": 8, "source_end": 12, "insert_at": 55})
    _go_back(show)
    older, newer = _cuts(show)
    assert _restore(show, newer) == []
    assert _restore(show, older) == []
    layout = _layout(show, "host")
    assert (10, 12) in [(start, end) for _at, start, end in layout]
    assert (12, 14) in [(start, end) for _at, start, end in layout]


def test_a_cut_in_audio_that_a_trim_brought_back_goes_back(show) -> None:
    show.cut(5, 10)
    project = show.sync.ws.project
    clip = next(c for c in project.clips if c.track_id == "host" and c.source_start == 10)
    target = TrimBoundaryTarget(clip_id=clip.id, edge="in")
    trim = {"clip_id": clip.id, "edge": "in", "source_sec": 8.0, "mode": "ripple"}
    trim["expected_token"] = boundary_context(project, target, defaults=load_defaults()).token
    show.send("TrimClipEdge", {**trim, "override_audio_checks": True})
    before = _layout(show, "host")
    show.cut(7, 9)
    _go_back(show)
    assert _restore(show, _cuts(show)[-1]) == []
    assert sum(e - s for _a, s, e in _layout(show, "host")) == sum(e - s for _a, s, e in before)


def test_a_cut_beside_a_copy_that_was_cut_before_goes_back(show) -> None:
    _copy(show, 8, 16, 0)
    show.cut(5, 7)
    show.cut(16, 20)
    _copy(show, 14, 18, 0)
    _forget_moves(show)
    assert _restore(show, _cuts(show)[1]) == []
    assert 20 in [at for at, _start, _end in _layout(show, "host")]


@pytest.mark.parametrize("around", [(58, 67), (32, 37)], ids=["a whole line", "only silence"])
def test_a_cut_with_silence_on_both_sides_goes_back(show, around) -> None:
    before = _layout(show, "host")
    show.cut(*around)
    [cut] = _cuts(show)
    show.send("InsertGap", {"at_time": 31, "duration_sec": 1})
    assert _restore(show, cut) == []
    show.cut(31, 32)
    assert _layout(show, "host") == before


def test_a_cut_with_silence_on_both_sides_needs_history(show) -> None:
    show.cut(58, 67)
    _forget_moves(show)
    assert [found["code"] for found in _restore(show, _cuts(show)[0])] == ["seam_not_found"]


def test_a_cut_with_silence_on_both_sides_is_not_put_into_later_audio(show) -> None:
    show.cut(40, 45)
    copied = TimelineService(show.sync.ws).copy_segment(0, 10, ["host"]).model_dump()
    show.send("PasteSegment", {"insert_at": 35, "mode": "gap", **copied})
    before = _layout(show, "host")
    assert [found["code"] for found in _restore(show, _cuts(show)[0])] == ["seam_not_found"]
    assert _layout(show, "host") == before


def test_two_whole_lines_go_back_together(show) -> None:
    _copy(show, 60, 65, 85)
    before = _layout(show, "host")
    show.cut(84, 92)
    show.cut(58, 67)
    for ids in (_cuts(show), _cuts(show)[::-1]):
        planned = show.send("RestoreAppliedEdit", {"ids": ids, "dry_run": True})
        assert not planned.get("restore_conflicts")
    result = show.send("RestoreAppliedEdit", {"ids": _cuts(show)})
    assert not result.get("restore_conflicts")
    assert _layout(show, "host") == before


def test_a_cut_does_not_tear_music_that_was_put_across_it_since(show) -> None:
    tracks = ["host", "guest", "music"]
    cut = {"start": 103, "end": 104, "mode": "ripple", "track_ids": tracks}
    show.send("CutRange", {**cut, "use_inaudible_opt": False, "override_audio_checks": True})
    show.send("MoveClips", {"clips": [{"clip_id": "m", "track_id": "music", "timeline_start": 90}]})

    [conflict] = _restore(show, _cuts(show)[0])
    assert conflict["code"] == "seam_misaligned"
    assert _layout(show, "music") == [(90, 0, 30)]

    show.send(
        "MoveClips", {"clips": [{"clip_id": "m", "track_id": "music", "timeline_start": 103}]}
    )
    assert _restore(show, _cuts(show)[0]) == []
    assert _layout(show, "music") == [(104, 0, 30)]


def _place_music(show: Show, at: float, length: float) -> None:
    def place(project: EpisodeProject) -> None:
        [music] = [clip for clip in project.clips if clip.track_id == "music"]
        music.timeline_start, music.source_end = at, music.source_start + length

    with write_grant(WriteGrantKind.DISPATCHER), acting_as(HOST_PERSON):
        show.sync.ws.mutate("before", "after", place)


def _shift_music(show: Show, by: float) -> None:
    clips = [clip for clip in show.sync.ws.project.clips if clip.track_id == "music"]
    moved = [
        {"clip_id": c.id, "track_id": "music", "timeline_start": c.timeline_start + by}
        for c in clips
    ]
    show.send("MoveClips", {"clips": moved})


def _cut_all(show: Show, start: float, end: float) -> None:
    cut = {"start": start, "end": end, "mode": "ripple", "track_ids": ["host", "guest", "music"]}
    show.send("CutRange", {**cut, "use_inaudible_opt": False, "override_audio_checks": True})


def test_restore_says_how_far_the_talk_moved_against_the_music(show) -> None:
    _place_music(show, 10, 30)
    _cut_all(show, 20, 22)
    [cut] = _cuts(show)
    show.send("InsertGap", {"at_time": 5, "duration_sec": 1.5})

    [conflict] = _restore(show, cut)
    assert conflict["code"] == "seam_misaligned"
    assert "track music since" in conflict["message"]
    assert "1.50 s later" in conflict["message"]
    _shift_music(show, 1.5)
    assert _restore(show, cut) == []
    _shift_music(show, -1.5)
    assert _layout(show, "music") == [(10, 0, 10), (20, 10, 12), (22, 12, 30)]


@pytest.mark.parametrize("sting", [22.2, 18.0, 1.0], ids=["behind", "before", "far off"])
def test_restore_does_not_put_a_sting_out_of_step(show, sting) -> None:
    """The cut took the time out of the music's lane too, where nothing played."""
    _place_music(show, sting, 1)
    _cut_all(show, 20, 22)
    [cut] = _cuts(show)
    if sting > 20:
        show.send("InsertGap", {"at_time": 5, "duration_sec": 2})
    else:
        show.cut(5, 7)
    before = _layout(show, "music")
    codes = [found["code"] for found in _restore(show, cut)]
    assert codes == ([] if sting == 1 else ["seam_misaligned"])
    assert _layout(show, "music") == before


@pytest.mark.parametrize("newest_first", [True, False])
def test_cuts_restored_together_put_a_sting_back_whatever_their_order(show, newest_first) -> None:
    _place_music(show, 22.2, 0.4)
    before = _layout(show, "music")
    show.cut(10, 11)
    _cut_all(show, 20, 22)
    cuts = _cuts(show)

    assert _restore(show, *(cuts[::-1] if newest_first else cuts)) == []

    assert _layout(show, "music") == before


@pytest.mark.parametrize(("sting", "after"), [(22.2, 24.2), (19.5, 21.5)], ids=["behind", "before"])
def test_restore_keeps_step_with_music_that_was_moved_by_hand(show, sting, after) -> None:
    _place_music(show, sting, 0.4)
    _cut_all(show, 20, 22)
    [cut] = _cuts(show)
    show.send("InsertGap", {"at_time": 5, "duration_sec": 2})
    _shift_music(show, 2)

    assert _restore(show, cut) == []

    assert _layout(show, "music")[0][0] == pytest.approx(after)

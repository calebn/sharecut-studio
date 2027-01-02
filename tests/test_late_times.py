"""A window that somebody else's edit hasn't reached yet sends times of the show it still shows."""

from __future__ import annotations

import shutil
from typing import Any

import pytest

from actors import HOST_AGENT, HOST_PERSON
from late_view import Show
from podcast_mcp.edits.envelopes import volume_envelope_baseline
from podcast_mcp.services.document.timeline import TimelineService
from podcast_mcp.util.coded_error import CodedError
from test_held_times import CUT, _approve, _layout, _submit, _suggest

pytestmark = pytest.mark.agent_review_required


def _points(*rows: tuple[float, float]) -> list[dict[str, Any]]:
    return [{"id": f"p{at}", "time": at, "value": value} for at, value in rows]


QUIET = _points((61.0, 1.0), (61.1, 0.0), (63.0, 0.0), (63.1, 1.0))

COMMANDS = [
    pytest.param(
        "SplitAtTime",
        {"at_time": 61.0, "extra_at_times": [64.0], "track_ids": ["host"]},
        id="split",
    ),
    pytest.param(
        "DuplicateSegment", {"source_start": 61, "source_end": 63, "insert_at": 101}, id="copy"
    ),
    pytest.param(
        "MoveSegment", {"source_start": 61, "source_end": 63, "insert_at": 102}, id="move"
    ),
    pytest.param("PasteSegment", {"insert_at": 62, "mode": "ripple"}, id="paste"),
    pytest.param("PasteSegment", {"insert_at": 62, "mode": "gap"}, id="paste-over"),
    pytest.param("AddChapter", {"time": 62, "title": "Later"}, id="chapter"),
    pytest.param(
        "AddSocialClip", {"track_id": "host", "start": 61, "end": 64, "title": "It"}, id="clip"
    ),
    pytest.param(
        "SetEnvelope", {"track_id": "host", "points": QUIET, "expected_points": []}, id="volume"
    ),
]


@pytest.fixture
def show(minimal_project) -> Show:
    return Show(minimal_project)


def _send(show: Show, kind: str, payload: dict[str, Any], head: str | None) -> None:
    if kind == "PasteSegment":
        copied = TimelineService(show.sync.ws).copy_segment(2, 4, ["host"]).model_dump()
        payload = {**copied, **payload}
    _submit(show, kind, {**payload, "times_head_id": head}, HOST_PERSON)


def _volume(show: Show, track_id: str = "host") -> list[tuple[float, float]]:
    return [
        (round(p.time, 3), p.value)
        for env in show.sync.ws.project.mix.automation_envelopes
        if env.track_id == track_id
        for p in env.points
    ]


def _all(show: Show) -> tuple[Any, ...]:
    project = show.sync.ws.project
    return (
        _layout(show),
        _layout(show, "guest"),
        [(c.title, round(c.time, 2)) for c in project.editorial.chapters],
        [(round(c.start, 2), round(c.end, 2)) for c in project.social_clip_candidates],
        _volume(show),
    )


@pytest.mark.parametrize(("kind", "payload"), COMMANDS)
def test_a_command_sent_late_does_what_it_would_have_done_in_time(
    minimal_project, tmp_path, kind, payload
) -> None:
    ends = []
    for late in (False, True):
        root = tmp_path / f"late-{late}"
        shutil.copytree(minimal_project.parent, root)
        show = Show(root / minimal_project.name)
        head = show.sync.ws.project.history.head_id()
        if late:
            show.cut(40, 50)
        before = _all(show)
        _send(show, kind, payload, head)
        assert _all(show) != before
        if not late:
            show.cut(40, 50)
        ends.append(_all(show))
    assert ends[1] == ends[0]


@pytest.mark.parametrize(
    ("kind", "payload"),
    [
        ("DuplicateSegment", {"source_start": 61, "source_end": 63, "insert_at": 2}),
        ("PasteSegment", {"insert_at": 61, "mode": "gap"}),
        ("SetEnvelope", {"track_id": "host", "points": QUIET, "expected_points": []}),
    ],
)
def test_a_part_that_was_cut_meanwhile_is_not_edited(show, kind, payload) -> None:
    head = show.sync.ws.project.history.head_id()
    show.cut(60, 64)
    before = _all(show)
    with pytest.raises(CodedError) as refused:
        _send(show, kind, payload, head)
    assert refused.value.code == "times_cut"
    assert _all(show) == before


def test_a_pause_as_long_as_the_cut_does_not_bring_its_words_back(show) -> None:
    head = show.sync.ws.project.history.head_id()
    show.cut(60, 64)
    show.send("InsertGap", {"at_time": 60.0, "duration_sec": 4.0})
    with pytest.raises(CodedError) as refused:
        _draw(show, QUIET, [], head)
    assert refused.value.code == "times_cut"
    assert _volume(show) == []


def test_without_a_step_the_times_are_those_of_now(show) -> None:
    show.cut(40, 50)
    _send(show, "AddChapter", {"time": 62, "title": "Here"}, None)
    assert [c.time for c in show.sync.ws.project.editorial.chapters] == [62]


def test_volume_on_music_stays_put_when_the_speech_moves(show) -> None:
    head = show.sync.ws.project.history.head_id()
    show.cut(40, 50)
    loud = _points((120.0, 1.0), (121.0, 0.5))
    _send(show, "SetEnvelope", {"track_id": "music", "points": loud, "expected_points": []}, head)
    assert _volume(show, "music") == [(120.0, 1.0), (121.0, 0.5)]


def test_a_waiting_volume_change_keeps_its_words(show) -> None:
    payload = {"track_id": "host", "points": QUIET, "expected_points": []}
    first, second = (_suggest(show, "SetEnvelope", **payload) for _ in range(2))
    assert first == second  # the same one, not twice
    show.cut(40, 50)
    assert _approve(show, first) == {}
    assert _volume(show) == [(51.0, 1.0), (51.1, 0.0), (53.0, 0.0), (53.1, 1.0)]


def _saved(show: Show) -> list[dict[str, Any]]:
    return volume_envelope_baseline(show.sync.ws.project, "host")


def _draw(show: Show, points: list[dict[str, Any]], old: list[Any], head: str | None) -> None:
    payload = {"track_id": "host", "points": points, "expected_points": old}
    _send(show, "SetEnvelope", payload, head)


SLOPE = _points((5, 1.0), (50, 0.5), (102, 1.0))
STEP = _points((61, 1.0), (61.0, 0.2))
STEP[1]["id"] = "below"
EDITS = {
    "cut": ("CutRange", {"start": 40, "end": 50, **CUT}),
    "cut-in-it": ("CutRange", {"start": 50, "end": 60, **CUT}),
    "cut-its-end": ("CutRange", {"start": 62, "end": 64, **CUT}),
    "gap": ("InsertGap", {"at_time": 20, "duration_sec": 2}),
    "gap-in-it": ("InsertGap", {"at_time": 62, "duration_sec": 2}),
    "move": ("MoveSegment", {"source_start": 60, "source_end": 65, "insert_at": 5}),
    "restored": ("CutRange", {"start": 45, "end": 62, **CUT}),
    "restored-around-it": ("CutRange", {"start": 60.5, "end": 64.5, **CUT}),
}


def _edit(show: Show, name: str) -> None:
    _submit(show, *EDITS[name], HOST_PERSON)
    if name.startswith("restored"):
        (cut,) = show.sync.ws.project.editorial.edit_log
        ack = _submit(show, "RestoreAppliedEdit", {"ids": [cut.id]}, HOST_PERSON)
        assert ack["command"]["payload"]["result"]["status"] == "restored"


def _with(points: list[dict[str, Any]], at: int, **change: Any) -> list[dict[str, Any]]:
    return [{**p, **change} if i == at else p for i, p in enumerate(points)]


@pytest.mark.parametrize("waits", [False, True], ids=["late", "waiting"])
@pytest.mark.parametrize("edit", EDITS)
@pytest.mark.parametrize(
    ("old", "new"),
    [
        pytest.param([], _points((0, 1.0), (62, 0.4), (145, 1.0)), id="first-point"),
        pytest.param([], QUIET, id="silence"),
        pytest.param(SLOPE, _with(SLOPE, 1, value=0.2), id="level"),
        pytest.param(SLOPE, _with(SLOPE, 1, time=63), id="drag"),
        pytest.param(SLOPE, [*SLOPE[:2], *QUIET, *SLOPE[2:]], id="silence-on-a-slope"),
        pytest.param(SLOPE, [], id="clear"),
        pytest.param(STEP, _with(STEP, 1, value=0.5), id="step"),
    ],
)
def test_volume_drawn_late_plays_as_if_drawn_in_time(
    minimal_project, tmp_path, old, new, edit, waits
) -> None:
    ends = []
    for late in (False, True):
        root = tmp_path / f"late-{late}"
        shutil.copytree(minimal_project.parent, root)
        show = Show(root / minimal_project.name)
        _draw(show, old, [], None)
        payload = {"track_id": "host", "points": new, "expected_points": _saved(show)}
        head = show.sync.ws.project.history.head_id()
        item = _suggest(show, "SetEnvelope", **payload) if late and waits else None
        if late:
            _edit(show, edit)
        if item is not None:
            if held := _approve(show, item):
                assert edit in ("gap-in-it", "move")  # something else plays in it now
                assert held == {item: "held_times_changed"}
                return
        else:
            _send(show, "SetEnvelope", payload, head)
        if not late:
            _edit(show, edit)
        # A late point past the end of the show is put at its end.
        ends.append([(min(at, 145.0), value) for at, value in _volume(show)])
    assert ends[1] == ends[0]


RESTORED_IN_A_ROW = {
    "then-a-gap-there": [(61, 64), (21, 25), "back", "back", (61, 3.0)],
    "one-cut-stays": [(61, 64), (21, 25), (5, 8), "back", "back", (21, 4.0)],
    "the-same-cut-twice": [(61, 64), "back", (61, 64), "back"],
    "the-first-of-two-after": [(61, 64), (21, 25), "first back"],
    "the-first-of-two-before": [(61, 64), (71, 75), "first back"],
}


@pytest.mark.parametrize("edits", RESTORED_IN_A_ROW.values(), ids=RESTORED_IN_A_ROW)
def test_volume_drawn_before_several_restored_cuts(minimal_project, tmp_path, edits) -> None:
    ends = []
    for late in (False, True):
        root = tmp_path / f"late-{late}"
        shutil.copytree(minimal_project.parent, root)
        show = Show(root / minimal_project.name)
        payload = {"track_id": "host", "points": QUIET, "expected_points": []}
        head = show.sync.ws.project.history.head_id()
        if not late:
            _send(show, "SetEnvelope", payload, head)
        made: list[str] = []
        for edit in edits:
            if edit in ("back", "first back"):
                back = {"ids": [made.pop(0 if edit == "first back" else -1)]}
                ack = _submit(show, "RestoreAppliedEdit", back, HOST_PERSON)
                assert ack["command"]["payload"]["result"]["status"] == "restored"
            elif isinstance(edit[1], float):
                gap = {"at_time": edit[0], "duration_sec": edit[1]}
                _submit(show, "InsertGap", gap, HOST_PERSON)
            else:
                _submit(show, "CutRange", {"start": edit[0], "end": edit[1], **CUT}, HOST_PERSON)
                made.append(show.sync.ws.project.editorial.edit_log[-1].id)
        if late:
            _send(show, "SetEnvelope", payload, head)
        ends.append(_volume(show))
    assert ends[1] == ends[0]


def test_two_volume_changes_drawn_offline_both_arrive(show) -> None:
    head = show.sync.ws.project.history.head_id()
    show.cut(40, 50)
    _draw(show, QUIET, [], head)
    _draw(show, [*QUIET[:1], *QUIET[2:]], QUIET, head)
    assert _volume(show) == [(51.0, 1.0), (53.0, 0.0), (53.1, 1.0)]


def test_volume_that_somebody_else_changed_there_is_not_overwritten(show) -> None:
    _draw(show, QUIET, [], None)
    seen, head = _saved(show), show.sync.ws.project.history.head_id()
    show.cut(40, 50)
    moved = _saved(show)
    louder = [{**p, "value": 0.5} if p["value"] == 0 else p for p in moved]
    _draw(show, louder, moved, None)
    with pytest.raises(CodedError) as refused:
        _draw(show, [], seen, head)
    assert refused.value.code == "times_cut"
    assert _volume(show)[1] == (51.1, 0.5)


def test_a_waiting_volume_change_stays_when_its_words_are_gone(show) -> None:
    payload = {"track_id": "host", "points": QUIET, "expected_points": []}
    item = _suggest(show, "SetEnvelope", **payload)
    show.cut(60, 64)
    assert _approve(show, item) == {item: "held_times_changed"}
    assert _volume(show) == []


def test_an_assistant_can_name_the_step_that_it_read(show) -> None:
    head = show.sync.ws.project.history.head_id()
    show.cut(40, 50)
    payload = {"source_start": 61, "source_end": 63, "insert_at": 0, "times_head_id": head}
    result = _submit(show, "DuplicateSegment", payload, HOST_AGENT)
    item = result["command"]["payload"]["result"]["decision_id"]
    show.cut(20, 25)
    assert _approve(show, item) == {}
    assert _layout(show)[0] == (0, 61, 63)


@pytest.mark.parametrize(
    ("kind", "payload"),
    [
        ("DuplicateSegment", {"source_start": 71, "source_end": 73, "insert_at": 0}),
        ("PasteSegment", {"insert_at": 71, "mode": "gap"}),
        ("SetEnvelope", {"track_id": "host", "points": _points((71, 0.0)), "expected_points": []}),
    ],
)
@pytest.mark.parametrize("cut", [False, True])
def test_an_edit_of_a_clip_that_you_just_moved_goes_through(show, kind, payload, cut) -> None:
    """Studio shows your own move at once, before it has a step of its own."""
    head = show.sync.ws.project.history.head_id()
    if cut:
        show.cut(40, 50)
    moved = [{"clip_id": "c", "timeline_start": 70.0, "track_id": "host"}]
    _submit(show, "MoveClips", {"clips": moved, "times_head_id": head}, HOST_PERSON)
    before = _all(show)
    _send(show, kind, payload, head)
    assert _all(show) != before


def test_a_late_split_of_music_stays_where_it_was_put(show) -> None:
    head = show.sync.ws.project.history.head_id()
    show.cut(40, 50)
    _send(show, "SplitAtTime", {"at_time": 130, "track_ids": ["music"]}, head)
    assert [row[0] for row in _layout(show, "music")] == [115, 130]


def test_a_cleared_curve_is_clear_also_after_a_cut(show) -> None:
    _draw(show, _points((5, 0.5), (45, 0.2), (62, 0.4)), [], None)
    seen, head = _saved(show), show.sync.ws.project.history.head_id()
    show.cut(40, 50)
    _draw(show, [], seen, head)
    assert _volume(show) == []


def test_a_step_that_history_does_not_know_is_refused(show) -> None:
    with pytest.raises(CodedError) as refused:
        _send(show, "AddChapter", {"time": 62, "title": "Lost"}, "nope")
    assert refused.value.code == "times_unknown"


def test_the_same_late_wish_of_an_assistant_waits_once(show) -> None:
    head = show.sync.ws.project.history.head_id()
    show.cut(40, 50)
    late = {"source_start": 61, "source_end": 63, "insert_at": 0, "times_head_id": head}
    assert _suggest(show, "DuplicateSegment", **late) == _suggest(show, "DuplicateSegment", **late)

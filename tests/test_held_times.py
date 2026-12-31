"""A held command goes to the part of the show that it was suggested for, however late."""

from __future__ import annotations

import io
import shutil
import uuid
import zipfile
from typing import Any

import pytest

from actors import HOST_AGENT, HOST_PERSON
from hold_support import host
from late_view import Show
from podcast_mcp.mcp.tools.timeline import set_effect_bypass_tool
from podcast_mcp.models.actor import SubmitActor, acting_as
from podcast_mcp.project.archive import project_archive
from podcast_mcp.project.io import copy_relocated_workspace
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    EditService,
    ReviewTriageService,
    map_pending_edits_to_timeline,
)
from podcast_mcp.services.document_sync.command_summary import (
    describe_remove_effect,
    describe_set_effect_bypass,
)
from podcast_mcp.services.document_sync.commands import DocumentCommand
from podcast_mcp.services.document_sync.errors import DocumentConflictError
from podcast_mcp.services.document_sync.held import HeldForHost
from podcast_mcp.services.document_sync.service import DocumentSyncService

pytestmark = pytest.mark.agent_review_required

CUT = {"mode": "ripple", "use_inaudible_opt": False, "override_audio_checks": True}


@pytest.fixture
def show(minimal_project) -> Show:
    return Show(minimal_project)


def _submit(show: Show, kind: str, payload: dict[str, Any], actor: SubmitActor) -> dict[str, Any]:
    command = DocumentCommand(
        type=kind,
        payload=payload,
        client_id="late",
        client_seq=None,
        command_id=uuid.uuid4().hex,
        role="viewer",
    )
    return dict(show.sync.submit(command, actor=actor))


def _suggest(show: Show, kind: str, **payload: Any) -> str:
    result = _submit(show, kind, payload, HOST_AGENT)["command"]["payload"]["result"]
    return str(result["decision_id"])


def _suggest_cut(show: Show, start: float, end: float, *track_ids: str, **more: Any) -> str:
    tracks = list(track_ids or ("host", "guest"))
    return _suggest(show, "CutRange", start=start, end=end, track_ids=tracks, **{**CUT, **more})


def _approve(show: Show, *ids: str) -> dict[str, str]:
    """Approve *ids*; what stays pending, with its code."""
    payload = {"ids": list(ids), "hold_blocked": True}
    result = _submit(show, "ApproveEdits", payload, HOST_PERSON)["review_result"]
    return {row["id"]: row["code"] for row in result["held"]}


def _layout(show: Show, track_id: str = "host") -> list[tuple[float, float, float]]:
    """Where *track_id* plays which part of its recording."""
    clips = [c for c in show.sync.ws.project.clips if c.track_id == track_id]
    return sorted(
        (round(c.timeline_start, 2), round(c.source_start, 2), round(c.source_end, 2))
        for c in clips
    )


COMMANDS = [
    pytest.param("CutRange", {"start": 61.0, "end": 64.0, **CUT}, id="ripple-cut"),
    pytest.param(
        "CutRange",
        {"start": 61.0, "end": 64.0, "track_ids": ["host"], **CUT, "mode": "gap"},
        id="cut-to-silence",
    ),
    pytest.param("InsertGap", {"at_time": 62.0, "duration_sec": 2.0}, id="gap"),
    pytest.param(
        "DuplicateSegment",
        {"source_start": 61.0, "source_end": 63.0, "insert_at": 101.0},
        id="copy",
    ),
    pytest.param(
        "MoveSegment",
        {"source_start": 61.0, "source_end": 63.0, "insert_at": 102.0},
        id="move",
    ),
    pytest.param("AddChapter", {"time": 62.0, "title": "Later"}, id="chapter"),
    pytest.param(
        "FillRoomTone",
        {"track_id": "host", "start_sec": 70.0, "end_sec": 72.0},
        id="room-tone",
    ),
]


@pytest.mark.parametrize(("kind", "payload"), COMMANDS)
def test_an_edit_before_the_approval_changes_nothing(
    minimal_project, tmp_path, kind, payload
) -> None:
    ends = []
    for late in (False, True):
        root = tmp_path / f"late-{late}"
        shutil.copytree(minimal_project.parent, root)
        show = Show(root / minimal_project.name)
        untouched = _layout(show)
        item = _suggest(show, kind, **payload)
        if late:
            show.cut(40, 50)
        assert _approve(show, item) == {}
        if not late:
            assert kind == "AddChapter" or _layout(show) != untouched
            show.cut(40, 50)
        project = show.sync.ws.project
        chapters = [(c.title, round(c.time, 2)) for c in project.editorial.chapters]
        ends.append((_layout(show), _layout(show, "guest"), chapters))
    assert ends[1] == ends[0]


def test_cuts_approved_together_each_remove_their_own_words(show) -> None:
    items = [_suggest_cut(show, *span) for span in ((10, 15), (61, 63), (63, 64), (101, 103))]
    assert _approve(show, *items) == {}
    assert _layout(show) == [
        (0, 0, 10),
        (10, 15, 30),
        (55, 60, 61),
        (56, 64, 65),
        (92, 100, 101),
        (93, 103, 105),
    ]


def test_a_cut_suggested_after_another_edit_is_read_in_the_show_of_then(show) -> None:
    show.cut(40, 50)
    item = _suggest_cut(show, 51, 54)
    show.cut(35, 40)
    assert _approve(show, item) == {}
    assert _layout(show)[1:3] == [(45, 60, 61), (46, 64, 65)]


def test_a_cut_of_words_that_are_gone_stays_pending(show) -> None:
    item = _suggest_cut(show, 61, 63)
    show.cut(60.5, 64)
    before = _layout(show)
    assert _approve(show, item) == {item: "held_times_changed"}
    assert _layout(show) == before
    assert [e.id for e in show.sync.ws.project.edit_decisions] == [item]


def test_what_is_left_of_it_is_cut(show) -> None:
    item = _suggest_cut(show, 61, 64)
    show.cut(62, 65)
    assert _approve(show, item) == {}
    assert (50 + 10, 60, 61) in _layout(show)
    assert not any(start >= 61 and start < 65 for _at, start, _end in _layout(show))


@pytest.mark.parametrize(
    ("kind", "payload"),
    [
        ("InsertGap", {"at_time": 62.5, "duration_sec": 1.0}),
        (
            "DuplicateSegment",
            {"source_start": 101.0, "source_end": 102.0, "insert_at": 62.5},
        ),
        ("MoveSegment", {"source_start": 62.5, "source_end": 64.5, "insert_at": 20.0}),
        (
            "MoveClips",
            {"clips": [{"clip_id": "g", "timeline_start": 50.0, "track_id": "guest"}]},
        ),
    ],
    ids=["gap", "copy", "part-moved", "voice-dragged"],
)
def test_a_cut_never_takes_what_was_not_there(show, kind, payload) -> None:
    item = _suggest_cut(show, 61, 64)
    show.send(kind, payload)
    before = _layout(show), _layout(show, "guest")
    left = _approve(show, item)
    if kind == "InsertGap":  # silence is nothing to lose
        assert left == {}
        assert (62, 100, 105) not in _layout(show)
        return
    assert left == {item: "held_times_changed"}
    assert (_layout(show), _layout(show, "guest")) == before


def test_undo_of_the_edit_between_puts_it_back(show) -> None:
    item = _suggest_cut(show, 61, 64)
    show.cut(40, 50)
    head = show.sync.ws.project.history.head_id()
    show.send("UndoHistory", {"expected_head_id": head})
    assert _approve(show, item) == {}
    assert _layout(show)[1:3] == [(60, 60, 61), (61, 64, 65)]


def _row(show: Show, item: str) -> dict[str, Any]:
    project = show.sync.ws.project
    rows = map_pending_edits_to_timeline(project, project.edit_decisions)
    return next(dict(row) for row in rows if row["id"] == item)


def test_the_review_list_shows_where_it_is_now(show) -> None:
    item = _suggest_cut(show, 61, 64)
    was = _row(show, item)
    assert (was["timeline_start"], was["timeline_end"]) == (61, 64)
    show.cut(40, 50)
    row = _row(show, item)
    assert (row["timeline_start"], row["timeline_end"]) == (51, 54)
    assert row["label"] == was["label"].replace("61.0", "51.0").replace("64.0", "54.0")
    assert row["changes_since"] == 1


def test_the_same_suggestion_is_the_one_for_the_same_words(show) -> None:
    item = _suggest_cut(show, 61, 64)
    assert _suggest_cut(show, 61, 64) == item
    show.cut(40, 50)
    assert _suggest_cut(show, 51, 54) == item
    assert _suggest_cut(show, 61, 64) != item


def _move(show: Show, clip_id: str, track_id: str, to: float) -> None:
    clip = {"clip_id": clip_id, "track_id": track_id, "timeline_start": to}
    show.send("MoveClips", {"clips": [clip]})


PASTED = {"track_id": "host", "source_start": 300.0, "source_end": 303.0, "relative_start": 0.0}


@pytest.mark.parametrize(("at", "cut"), [(61.0, (62, 64)), (70.0, (71, 100))])
def test_a_paste_over_a_part_that_shrank_stays_pending(show, at, cut) -> None:
    item = _suggest(show, "PasteSegment", insert_at=at, duration=3.0, extracts=[PASTED], mode="gap")
    show.cut(*cut)
    before = _layout(show)
    assert _approve(show, item) == {item: "held_times_changed"}
    assert _layout(show) == before


def test_a_paste_over_a_part_goes_with_it(show) -> None:
    item = _suggest(
        show, "PasteSegment", insert_at=61.0, duration=3.0, extracts=[PASTED], mode="gap"
    )
    show.cut(40, 50)
    assert _approve(show, item) == {}
    assert _layout(show)[1:4] == [(50, 60, 61), (51, 300, 303), (54, 64, 65)]


def test_a_cut_does_not_close_the_gap_that_its_words_left(show) -> None:
    item = _suggest_cut(show, 61, 64)
    _move(show, "c", "host", 70.0)
    before = _layout(show)
    assert _approve(show, item) == {item: "held_times_changed"}
    assert _layout(show) == before


def test_music_counts_only_for_a_cut_that_takes_it(show) -> None:
    voices = _suggest_cut(show, 61, 64)
    all_of_it = _suggest_cut(show, 61, 64, "host", "guest", "music")
    _move(show, "m", "music", 50.0)
    assert _approve(show, all_of_it) == {all_of_it: "held_times_changed"}
    assert _approve(show, voices) == {}


def test_a_cut_of_silence_is_one_with_music_put_under_it_too(show) -> None:
    item = _suggest_cut(show, 35, 45)
    _move(show, "m", "music", 30.0)
    assert _approve(show, item) == {}
    assert (50, 60, 65) in _layout(show)


def test_room_tone_is_nobodys_words(show) -> None:
    tone = _suggest(show, "FillRoomTone", track_id="host", start_sec=66.0, end_sec=69.0)
    item = _suggest_cut(show, 64, 72)
    assert _approve(show, tone, item) == {}
    assert _layout(show)[1:] == [(60, 60, 64), (92, 100, 105)]


def test_a_suggestion_that_can_no_longer_be_approved_can_be_made_again(show) -> None:
    item = _suggest_cut(show, 100, 102)
    _move(show, "e", "host", 95.0)
    again = _suggest_cut(show, 100, 102)
    assert again != item
    assert _approve(show, item, again) == {item: "held_times_changed"}


def test_the_seconds_shown_are_round(show) -> None:
    item = _suggest_cut(show, 61.3, 64.7)
    show.cut(10.1, 20.3)
    row = _row(show, item)
    assert (row["timeline_start"], row["timeline_end"]) == (51.1, 54.5)
    assert "start 51.1, end 54.5" in row["label"]
    assert _suggest_cut(show, 51.1, 54.5) == item
    [listed] = EditService(show.sync.ws).list_decision_rows()
    assert (listed["start"], listed["end"], listed["reason"]) == (51.1, 54.5, row["label"])
    bundle, _clips = ReviewTriageService(show.sync.ws).triage()
    [triaged] = bundle["items"]
    assert (triaged["start_sec"], triaged["end_sec"]) == (51.1, 54.5)


def test_a_duplicated_project_can_use_what_waits_in_it(show, tmp_path) -> None:
    cut = _suggest_cut(show, 61, 64)
    chapter = _suggest(show, "AddChapter", time=62.0, title="Later")
    move = {"clip_id": "e", "timeline_start": 95.0, "track_id": "host"}
    moved = _suggest(show, "MoveClips", clips=[move])
    gone = _suggest_cut(show, 41, 45)
    show.cut(40, 50)
    source = show.sync.ws
    with write_grant(WriteGrantKind.DISPATCHER):
        copied = copy_relocated_workspace(source.path, tmp_path / "copy", name="Copy")
        copy = object.__new__(Show)
        copy.sync = DocumentSyncService(ProjectWorkspace.open(copied))
    row = _row(copy, cut)
    assert (row["timeline_start"], row["timeline_end"], row["changes_since"]) == (51, 54, 0)
    for one in (show, copy):
        assert _approve(one, moved, cut, chapter, gone) == {gone: "held_times_changed"}
        assert _layout(one) == [(0, 0, 30), (50, 60, 61), (51, 64, 65), (82, 100, 105)]
        assert [c.time for c in one.sync.ws.project.editorial.chapters] == [51]


def test_the_effect_an_assistant_meant_is_switched_after_the_chain_changed(show) -> None:
    for name in ("deesser", "agate", "afftdn"):
        _submit(show, "AddEffect", {"track_id": "host", "effect": name}, HOST_PERSON)

    def chain() -> dict[str, bool]:
        [found] = show.sync.ws.project.mix.processing_chains
        return {effect.effect: effect.bypass for effect in found.effects}

    with acting_as(HOST_AGENT), pytest.raises(HeldForHost):
        set_effect_bypass_tool(str(show.sync.ws.path), 1, True, track_id="host")
    show.sync.ws.reload()
    [waiting] = show.sync.ws.project.edit_decisions
    assert _row(show, waiting.id)["label"].startswith("Turn off agate")
    _submit(show, "RemoveEffect", {"track_id": "host", "effect": "deesser"}, HOST_PERSON)
    assert _approve(show, waiting.id) == {}
    assert chain() == {"agate": True, "afftdn": False}

    _submit(show, "RemoveEffect", {"track_id": "host", "effect": "agate"}, HOST_PERSON)
    late = {"track_id": "host", "effect_index": 0, "bypass": False, "effect": "agate"}
    with pytest.raises(DocumentConflictError) as gone:
        _submit(show, "SetEffectBypass", late, HOST_PERSON)
    assert gone.value.code == "effect_changed"
    assert chain() == {"afftdn": False}


def test_the_right_one_of_two_equalizers_is_switched_after_the_chain_changed(show) -> None:
    def add(effect: str, **params: float) -> None:
        payload = {"track_id": "host", "effect": effect, "params": params}
        _submit(show, "AddEffect", payload, HOST_PERSON)

    add("highpass", frequency=80)
    add("equalizer", f=250, g=-3)
    add("equalizer", f=4000, g=2)
    for bypass in (True, False):
        with acting_as(HOST_AGENT), pytest.raises(HeldForHost):
            set_effect_bypass_tool(str(show.sync.ws.path), 1, bypass, track_id="host")
    show.sync.ws.reload()
    first, second = show.sync.ws.project.edit_decisions
    label = _row(show, first.id)["label"]
    assert label == "Turn off equalizer (f 250, g -3) on track host"

    _submit(show, "RemoveEffect", {"track_id": "host", "effect": "highpass"}, HOST_PERSON)
    assert _approve(show, first.id) == {}
    [chain] = show.sync.ws.project.mix.processing_chains
    assert [(row.params["f"], row.bypass) for row in chain.effects] == [(250, True), (4000, False)]

    for f, g in ((250, -3), (4000, 2)):
        picked = {"effect": "equalizer", "effect_index": 0, "effect_params": {"f": f, "g": g}}
        _submit(show, "RemoveEffect", {"track_id": "host", **picked}, HOST_PERSON)
    add("equalizer", f=4000, g=2)
    assert _approve(show, second.id) == {second.id: "effect_changed"}


def test_an_effect_label_leaves_out_where_a_model_is_on_the_hosts_disk() -> None:
    picked = {"effect": "arnndn", "effect_params": {"model": "/Users/host/m.rnnn", "mix": 0.5}}
    said = describe_set_effect_bypass({"track_id": "host", "bypass": False, **picked})
    assert said.text == "Turn on arnndn (mix 0.5) on track host"
    said = describe_set_effect_bypass({"track_id": "host", "bypass": True, "effect_index": 1})
    assert said.text == "Turn off effect 1 on track host"
    assert (
        describe_remove_effect({"track_id": "host"}).text == "Remove every effect from track host"
    )


def test_a_suggestion_still_fits_after_download_and_open(show, tmp_path) -> None:
    move = {"clip_id": "e", "timeline_start": 95.0, "track_id": "host"}
    ids = [
        _suggest(show, "MoveClips", clips=[move]),
        _suggest(show, "AddChapter", time=62.0, title="Later"),
    ]
    show.cut(40, 50)
    data, _ = project_archive(show.sync.ws.path)
    with zipfile.ZipFile(io.BytesIO(data)) as packed:
        packed.extractall(tmp_path / "opened")

    with write_grant(WriteGrantKind.DISPATCHER):
        sync = DocumentSyncService(ProjectWorkspace.open(tmp_path / "opened/episode.sharecut"))
        host(sync, "ApproveEdits", ids=ids)

    project = sync.ws.project
    assert next(c for c in project.clips if c.id == "e").timeline_start == pytest.approx(85.0)
    assert [(c.title, c.time) for c in project.chapters] == [("Later", pytest.approx(52.0))]

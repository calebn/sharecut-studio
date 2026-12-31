"""A comment posted with times of a view that an edit has changed since."""

from __future__ import annotations

import json
import shutil
import zlib
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient

from late_view import Show
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import TimelineComment
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.remote_mcp.context import (
    clear_remote_mcp_context,
    resolve_remote_mcp_context,
    set_remote_mcp_context,
)
from podcast_mcp.services.remote_mcp.tools import call_tool
from test_record_replace_accept import _stage_replace

Edit = Callable[[Show], None]


@pytest.fixture
def show(minimal_project) -> Show:
    return Show(minimal_project)


def _comment(show: Show, start: float, end: float | None = None, **more: Any) -> TimelineComment:
    there = {c.id for c in show.sync.ws.project.comments}
    show.send(
        "AddComment",
        {
            "body": "Too long",
            "author": "Ana",
            "timeline_start": start,
            "timeline_end": end,
            "times_head_id": show.seen,
            **more,
        },
    )
    [comment] = [c for c in show.sync.ws.project.comments if c.id not in there]
    return comment


def _place(comment: TimelineComment) -> tuple[Any, ...]:
    return (
        round(comment.timeline_start, 2),
        None if comment.timeline_end is None else round(comment.timeline_end, 2),
        [(round(s.start, 2), round(s.end, 2)) for s in comment.timeline_spans],
        comment.audio_removed,
        [
            (m.original_text, round(m.timeline_sec, 2), m.audio_removed)
            for m in comment.time_mentions
        ],
    )


@pytest.mark.parametrize(
    ("cut", "start", "end", "place"),
    [
        pytest.param((40, 50), 61, None, (51, None), id="point-after-the-cut"),
        pytest.param((40, 50), 61, 64, (51, 54), id="span-after-the-cut"),
        pytest.param((70, 80), 61, 64, (61, 64), id="cut-after-it"),
        pytest.param((10, 12), 9, 20, (9, 18), id="cut-inside-it"),
        pytest.param((10, 20), 15, 25, (10, 15), id="its-start-was-cut"),
    ],
)
def test_a_late_comment_lands_on_the_words_it_was_about(show, cut, start, end, place) -> None:
    show.cut(*cut)

    comment = _comment(show, start, end)

    assert (comment.timeline_start, comment.timeline_end) == pytest.approx(place)
    assert not comment.audio_removed


def test_the_audio_it_names_goes_with_it(show) -> None:
    show.cut(40, 50)
    assert [(a.track_id, a.source_start) for a in _comment(show, 61).source_anchors] == [
        ("host", pytest.approx(61))
    ]


def test_a_comment_on_words_that_were_cut_is_kept_at_the_cut(show) -> None:
    show.cut(10, 20)
    assert _place(_comment(show, 12, 15)) == (10, None, [], True, [])


def test_the_times_typed_in_it_are_those_of_its_view(show) -> None:
    show.cut(10, 20)
    comment = _comment(show, 61, body="Same joke as at 0:25, unlike 0:12")
    assert [(m.original_text, m.timeline_sec, m.audio_removed) for m in comment.time_mentions] == [
        ("0:25", pytest.approx(15), False),
        ("0:12", pytest.approx(10), True),
    ]


def _reply(show: Show, body: str, **more: Any) -> list[tuple[str, float, bool]]:
    comment_id = show.sync.ws.project.comments[-1].id
    reply = {"comment_id": comment_id, "body": body, "author": "Ben"}
    show.send("AddReply", {**reply, "times_head_id": show.seen, **more})
    [comment] = [c for c in show.sync.ws.project.comments if c.id == comment_id]
    return [
        (m.original_text, round(m.timeline_sec, 2), m.audio_removed)
        for m in comment.time_mentions
        if m.reply_id is not None
    ]


def test_the_times_typed_in_a_reply_are_those_of_its_view(show) -> None:
    show.cut(10, 20)
    _comment(show, 61)
    assert _reply(show, "Like 0:25, unlike 0:12") == [("0:25", 15, False), ("0:12", 10, True)]


def test_a_reply_with_no_known_step_is_taken_as_it_is(show) -> None:
    show.cut(10, 20)
    _comment(show, 61)
    assert _reply(show, "Like 0:15", times_head_id="no-such-step") == [("0:15", 15, False)]


def test_a_new_word_in_a_comment_leaves_its_times_at_their_audio(show) -> None:
    [first, second] = ["Same joke as at 0:25", "The same joke as at 0:25, and 0:05"]
    comment = _comment(show, 61, body=first, times_head_id=None)
    show.cut(10, 20)
    show.send("UpdateComment", {"comment_id": comment.id, "body": second})
    [comment] = show.sync.ws.project.comments
    assert [(m.original_text, round(m.timeline_sec, 2)) for m in comment.time_mentions] == [
        ("0:25", 15),
        ("0:05", 5),
    ]
    assert all(second[m.char_start : m.char_end] == m.original_text for m in comment.time_mentions)


def test_every_part_of_a_picked_range_moves(show) -> None:
    show.cut(10, 12)
    spans = [{"start": 5, "end": 8}, {"start": 20, "end": 25}]
    comment = _comment(show, 5, 25, timeline_spans=spans)
    assert _place(comment)[:3] == (5, 23, [(5, 8), (18, 23)])


def test_a_comment_with_no_known_step_is_taken_as_it_is(show) -> None:
    show.cut(40, 50)
    assert _comment(show, 61, times_head_id="no-such-step").timeline_start == 61


@pytest.mark.parametrize("timeline", ["not a timeline", {"clips": [{"track_id": "host"}]}])
def test_a_step_that_cannot_be_read_does_not_refuse_the_comment(show, timeline) -> None:
    project = show.sync.ws.project
    [entry] = [e for e in project.history.entries if e.id == show.seen]
    show.cut(40, 50)
    path = project.workspace_path() / entry.snapshot_file
    kept = json.loads(zlib.decompress(path.read_bytes()))
    assert "timeline" in kept
    path.write_bytes(zlib.compress(json.dumps(kept | {"timeline": timeline}).encode()))
    comment = _comment(show, 61)
    assert _place(comment)[:4] == (61, None, [], False)


def _record_again(show: Show) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        line = _stage_replace(show.sync.ws, 20.0, 26.0, {0: [("host", 0.0, 3.0)]})
    show.send(
        "AcceptSessionSuggestion",
        {"suggestion_id": line, "take_index": 0, "override_audio_checks": True},
    )


def _gap(show: Show) -> None:
    show.send("InsertGap", {"at_time": 20.0, "duration_sec": 4.0})


def _segment_to(insert_at: float) -> Edit:
    def move(show: Show) -> None:
        show.send("MoveSegment", {"source_start": 10.0, "source_end": 20.0, "insert_at": insert_at})

    return move


def _undone_step(show: Show, edit: Edit) -> str:
    edit(show)
    head = show.sync.ws.project.history.head_id()
    show.send("UndoHistory", {"expected_head_id": head})
    return head


@pytest.mark.parametrize(
    "edit",
    [
        pytest.param(lambda show: show.cut(10, 20), id="cut"),
        pytest.param(_gap, id="gap"),
        pytest.param(_segment_to(50.0), id="moved-on"),
        pytest.param(_segment_to(0.0), id="moved-to-the-front"),
        pytest.param(_record_again, id="recorded-again"),
    ],
)
def test_a_comment_begun_at_an_undone_step_goes_where_one_from_a_kept_step_goes(show, edit) -> None:
    kept = show.sync.ws.project.history.head_id()
    undone = _undone_step(show, lambda s: s.cut(100, 101))
    edit(show)
    for start, end in [(5, 10), (5, 15), (12, 25), (15, 20), (20, 26), (24, 30), (12, None)]:
        one, other = (
            _place(_comment(show, start, end, track_ids=["host"], times_head_id=step))
            for step in (kept, undone)
        )
        assert one == other, (start, end)


def test_a_range_begun_after_an_undone_cut_leaves_out_what_was_cut(show) -> None:
    undone = _undone_step(show, lambda s: s.cut(10, 15))
    show.cut(60, 61)
    ends, begins, across = (
        _place(_comment(show, start, end, times_head_id=undone))[:3]
        for start, end in [(5, 10), (10, 12), (8, 12)]
    )
    assert ends == (5, 10, [])
    assert begins == (15, 17, [])
    assert across == (8, 17, [(8, 10), (15, 17)])


def test_a_comment_begun_at_an_undone_step_that_moved_nothing(show) -> None:
    undone = _undone_step(show, lambda s: _comment(s, 1))
    show.cut(10, 20)
    assert _place(_comment(show, 25, times_head_id=undone))[0] == 15


def test_a_comment_on_words_that_were_recorded_again_is_about_the_old_ones(show) -> None:
    _record_again(show)
    comment = _comment(show, 21, 23, track_ids=["host"])
    assert comment.audio_removed
    assert 20 <= comment.timeline_start <= 23


def test_music_that_no_cut_moves_keeps_its_comments(show) -> None:
    show.cut(10, 20)
    comment = _comment(show, 130, body="Fade out from 2:12")
    assert _place(comment) == (130, None, [], False, [("2:12", 132, False)])


def test_a_comment_on_words_put_back_since_is_on_them(show) -> None:
    show.cut(10, 20)
    [edit] = show.sync.ws.project.editorial.edit_log
    show.send("RestoreAppliedEdit", {"ids": [edit.id]})
    assert _place(_comment(show, 12, 15))[:4] == (12, 15, [], False)


def _cut(*span: float) -> Edit:
    return lambda show: show.cut(*span)


def _send(kind: str, **payload: Any) -> Edit:
    return lambda show: show.send(kind, payload)


def _drag_guest(by: float) -> Edit:
    def edit(show: Show) -> None:
        [clip] = [c for c in show.sync.ws.project.clips if c.track_id == "guest"]
        to = clip.timeline_start + by
        moved = {"clip_id": clip.id, "timeline_start": to, "track_id": "guest"}
        show.send("MoveClips", {"clips": [moved]})

    return edit


@pytest.mark.parametrize(
    "edits",
    [
        pytest.param([_cut(10, 12), _cut(40, 50)], id="cuts"),
        pytest.param([_cut(0, 5)], id="cut-at-the-start"),
        pytest.param([_cut(12, 27), _cut(3, 4)], id="long-cut"),
        pytest.param([_send("InsertGap", at_time=22.0, duration_sec=4.0)], id="gap"),
        pytest.param(
            [_send("MoveSegment", source_start=60.0, source_end=65.0, insert_at=22.0)], id="move"
        ),
        pytest.param(
            [
                _send(
                    "MoveClips",
                    clips=[{"clip_id": "c", "timeline_start": 80.0, "track_id": "host"}],
                )
            ],
            id="drag",
        ),
        pytest.param(
            [
                _send(
                    "MoveClips",
                    clips=[{"clip_id": "d", "timeline_start": 30.5, "track_id": "host"}],
                )
            ],
            id="one-voice-dragged-away",
        ),
        pytest.param(
            [_send("InsertGap", at_time=0.0, duration_sec=20.0), _drag_guest(-3.0)],
            id="intro-then-one-voice-dragged-back",
        ),
        pytest.param([_cut(0, 5), _drag_guest(3.0)], id="cut-then-one-voice-dragged-on"),
        pytest.param(
            [
                _send(
                    "CutRange",
                    start=61.0,
                    end=64.5,
                    mode="gap",
                    track_ids=["host"],
                    override_audio_checks=True,
                )
            ],
            id="cut-to-silence",
        ),
    ],
)
@pytest.mark.parametrize("times", [(25, None), (20, 26), (61, 64), (13, 14), (130, 135)], ids=str)
def test_late_or_in_time_a_comment_ends_up_in_one_place(
    minimal_project, tmp_path, edits, times
) -> None:
    places = []
    for late in (False, True):
        root = tmp_path / f"late-{late}"
        shutil.copytree(minimal_project.parent, root)
        show = Show(root / minimal_project.name)
        if not late:
            _comment(show, *times, body="As at 0:21")
        for edit in edits:
            edit(show)
        if late:
            _comment(show, *times, body="As at 0:21")
        [comment] = show.sync.ws.project.comments
        places.append(_place(comment))
    assert places[1] == places[0]


def test_a_guests_kept_posts_go_with_the_cuts_made_while_it_waited(
    minimal_project, sample_wav
) -> None:
    premix = minimal_project.parent / "artifacts" / "premix.wav"
    premix.parent.mkdir(parents=True, exist_ok=True)
    premix.write_bytes(sample_wav.read_bytes())
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(minimal_project)
        version = ReviewService(ws).publish(label="live")
        link = ShareService(ws).create(
            review_version_id=version["id"],
            capabilities=["play", "view", "comment"],
            follow_latest=True,
        )
    show = Show(minimal_project)
    client = TestClient(create_app())
    view = client.get(f"/api/review/{link['token']}/daw/project")
    assert view.status_code == 200, view.text
    head = view.json()["history"]["head_id"]
    show.cut(40, 50)

    sent = client.post(
        f"/api/review/{link['token']}/comments",
        json={"body": "Hm", "author": "Ana", "timeline_start": 61.0, "times_head_id": head},
    )

    assert sent.status_code == 200, sent.text
    assert sent.json()["comment"]["timeline_start"] == pytest.approx(51)
    reply = client.post(
        f"/api/review/{link['token']}/comments/{sent.json()['comment']['id']}/replies",
        json={"body": "Or 1:02", "author": "Ana", "times_head_id": head},
    )
    assert reply.status_code == 200, reply.text
    assert [m["timeline_sec"] for m in reply.json()["time_mentions"]] == [pytest.approx(52)]


@pytest.mark.parametrize("pause", [False, True], ids=["live", "paused"])
def test_an_assistant_on_a_link_names_the_step_it_read(minimal_project, sample_wav, pause) -> None:
    premix = minimal_project.parent / "artifacts" / "premix.wav"
    premix.parent.mkdir(parents=True, exist_ok=True)
    premix.write_bytes(sample_wav.read_bytes())
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.open(minimal_project)
        version = ReviewService(ws).publish(label="live")
        link = ShareService(ws).create(
            review_version_id=version["id"],
            capabilities=["play", "view", "comment", "mcp"],
            follow_latest=True,
        )
    show = Show(minimal_project)
    if pause:
        with write_grant(WriteGrantKind.DISPATCHER):
            ShareService(ProjectWorkspace.open(minimal_project)).set_paused(
                link["token"], paused=True
            )
    set_remote_mcp_context(resolve_remote_mcp_context(link["token"]))
    try:
        head = call_tool("guest_get_project")["history"]["head_id"]
        show.cut(40, 50)
        post = {"body": "Hm", "author": "Ana", "timeline_start": 61.0, "times_head_id": head}
        comment = call_tool("guest_add_comment", post)["comment"]
        reply = {"comment_id": comment["id"], "body": "Or 1:02", "author": "Ana"}
        replied = call_tool("guest_add_reply", {**reply, "times_head_id": head})
    finally:
        clear_remote_mcp_context()

    [stored] = ProjectWorkspace.open(minimal_project).project.comments
    assert stored.timeline_start == pytest.approx(51)
    assert [m.timeline_sec for m in stored.time_mentions] == [pytest.approx(52)]
    assert comment["timeline_start"] == pytest.approx(61 if pause else 51)
    assert [m["timeline_sec"] for m in replied["time_mentions"]] == [
        pytest.approx(62 if pause else 52)
    ]


def _restore(show: Show) -> None:
    first = show.sync.ws.project.editorial.edit_log[0]
    reply = show.send("RestoreAppliedEdit", {"ids": [first.id]})
    assert reply["command"]["payload"]["result"]["status"] == "restored"


def _turn_down(show: Show) -> None:
    show.send("SetTrackFader", {"track_id": "guest", "fader_db": -7.0})


def _go_back_before_the_cut(show: Show) -> None:
    head = show.sync.ws.project.history.head_id()
    show.send("RestoreHistory", {"target": {"entry_id": show.seen}, "expected_head_id": head})


@pytest.fixture
def put_back(show) -> str:
    """A step at which a cut had been restored. It was undone, so the words are cut again."""
    show.cut(60, 64)
    return _undone_step(show, _restore)


@pytest.mark.parametrize(
    ("edits", "start"),
    [
        pytest.param([_restore], 61, id="restored-again"),
        pytest.param([_turn_down, _restore], 61, id="restored-again-later"),
        pytest.param([_go_back_before_the_cut], 61, id="gone-back"),
        pytest.param([_cut(10, 15), _restore], 56, id="restored-again-after-a-cut"),
        pytest.param([_segment_to(50.0), _restore], 61, id="restored-again-after-a-move"),
    ],
)
def test_a_comment_begun_on_words_put_back_twice_is_on_them(show, put_back, edits, start) -> None:
    for edit in edits:
        edit(show)
    comment = _comment(show, 61, 63, body="see 1:02", times_head_id=put_back)
    assert _place(comment) == (start, start + 2, [], False, [("1:02", start + 1, False)])
    assert _place(_comment(show, 61, times_head_id=put_back))[:4] == (start, None, [], False)
    assert _reply(show, "Or 1:03", times_head_id=put_back) == [("1:03", start + 2, False)]


def test_a_comment_begun_on_words_put_back_and_cut_again_says_so(show, put_back) -> None:
    _turn_down(show)
    for start, end in [(61, 63), (61, None)]:
        gone = _comment(show, start, end, body="see 1:02", times_head_id=put_back)
        assert _place(gone) == (60, None, [], True, [("1:02", 60, True)])
    across = _comment(show, 62, 65, body="see 1:04", times_head_id=put_back)
    assert _place(across) == (60, 61, [], False, [("1:04", 60, False)])
    assert _reply(show, "Or 1:03", times_head_id=put_back) == [("1:03", 60, True)]

    _restore(show)
    places = [_place(c)[:4] for c in show.sync.ws.project.comments]
    assert places == [(61, 63, [], False), (61, None, [], False), (62, 65, [], False)]


def test_a_comment_begun_in_a_pause_that_was_taken_back_says_that_it_is_gone(show) -> None:
    step = _undone_step(show, _send("InsertGap", at_time=62.0, duration_sec=4.0))
    _turn_down(show)
    gone = _comment(show, 63, 65, body="see 1:04", times_head_id=step)
    assert _place(gone) == (62, None, [], True, [("1:04", 62, True)])

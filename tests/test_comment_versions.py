"""A comment on a published or paused version belongs to the audio that guest hears."""

from __future__ import annotations

import json

import pytest

from aligned_share_world import AlignedShareWorld, build_aligned_share_world
from podcast_mcp.edits.comment_anchors import (
    anchor_interval_to_sources,
    resolve_comment_from_anchors,
)
from podcast_mcp.edits.comment_versions import (
    CommentMap,
    Version,
    anchor_to_heard,
    comments_in_version,
    heard_episode,
)
from podcast_mcp.edits.comments import add_comment
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import (
    Clip,
    CommentSourceAnchor,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    TimelineComment,
    Track,
    TrackRole,
    load_project,
)
from podcast_mcp.models.clip_timing import ClipTiming
from podcast_mcp.pipeline import runner
from podcast_mcp.project.store import WriteGrantKind, save_project, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.pipeline import PipelineService
from ripple_helpers import ripple_cut
from test_share_frozen_timeline import _api, _is_document, _project


@pytest.fixture
def world(tmp_path, tmp_workspace) -> AlignedShareWorld:
    return build_aligned_share_world(
        tmp_path,
        {
            "pinned": capabilities_for_role("commenter"),
            "live": capabilities_for_role("commenter"),
        },
        unpinned={"live"},
    )


def _cut_ten_to_twenty(world: AlignedShareWorld) -> None:
    res = world.host(
        "CutRange", {"start": 10.0, "end": 20.0, "mode": "ripple", "use_inaudible_opt": False}
    )
    assert res.status_code == 200, res.text


def _pause(world: AlignedShareWorld, paused: bool = True) -> None:
    res = world.client.post(
        f"/api/shares/{world.tokens['live']}/pause",
        json={"path": str(world.path), "paused": paused},
    )
    assert res.status_code == 200, res.text


def _post(world: AlignedShareWorld, link: str, start: float, body: str = "note", **extra) -> dict:
    res = world.client.post(
        _api(world, link, "comments"),
        json={"body": body, "author": "Ana", "timeline_start": start, **extra},
    )
    assert res.status_code == 200, res.text
    return res.json()["comment"]


def _stored(world: AlignedShareWorld, comment_id: str):
    return next(c for c in load_project(world.path).comments if c.id == comment_id)


def _seen(world: AlignedShareWorld, link: str, comment_id: str, phase: str = "comments") -> dict:
    return next(c for c in _project(world, link, phase)["comments"] if c["id"] == comment_id)


@pytest.mark.parametrize("link", ["pinned", "live"])
def test_a_comment_on_an_older_version_lands_on_the_words_the_guest_heard(world, link) -> None:
    if link == "live":
        _pause(world)
    _cut_ten_to_twenty(world)

    posted = _post(world, link, 30.0)

    stored = _stored(world, posted["id"])
    assert stored.timeline_start == pytest.approx(20.0, abs=1e-3)
    assert {a.source_start for a in stored.source_anchors} == {30.0}
    assert posted["timeline_start"] == pytest.approx(30.0, abs=1e-3)
    for phase in ("full", "shell", "comments"):
        assert _seen(world, link, posted["id"], phase)["timeline_start"] == pytest.approx(
            30.0, abs=1e-3
        )
    boot = world.client.get(f"/api/review/{world.tokens[link]}/project").json()
    assert [c["timeline_start"] for c in boot["comments"]] == [pytest.approx(30.0, abs=1e-3)]
    state = world.client.get(_api(world, link, "daw/document/state?phase=shell")).json()
    assert state["project"]["comments"][0]["timeline_start"] == pytest.approx(30.0, abs=1e-3)


def test_a_resumed_link_shows_the_comment_at_the_live_second(world) -> None:
    _pause(world)
    _cut_ten_to_twenty(world)
    posted = _post(world, "live", 30.0)
    _pause(world, paused=False)
    assert _seen(world, "live", posted["id"])["timeline_start"] == pytest.approx(20.0, abs=1e-3)


def _step(world: AlignedShareWorld) -> str:
    """The step of History that the live link's page has for the times it shows."""
    [head] = {
        _project(world, "live", "shell")["history"]["head_id"],
        world.client.get(_api(world, "live", "daw/document/state?phase=shell")).json()["project"][
            "history"
        ]["head_id"],
    }
    return head


def _cut_while_paused(world: AlignedShareWorld) -> str:
    _pause(world)
    _cut_ten_to_twenty(world)
    return _step(world)


def _resumed(world: AlignedShareWorld) -> str:
    read_at = _cut_while_paused(world)
    _pause(world, paused=False)
    assert _step(world) != read_at
    return read_at


def _paused_again(world: AlignedShareWorld) -> str:
    read_at = _resumed(world)
    _pause(world)
    return read_at


def _paused_after_the_cut(world: AlignedShareWorld) -> str:
    read_at = _step(world)
    _cut_ten_to_twenty(world)
    _pause(world)
    return read_at


_SENT_LATE = pytest.mark.parametrize(
    "begun", [_cut_while_paused, _resumed, _paused_again, _paused_after_the_cut]
)


@_SENT_LATE
def test_a_comment_sent_after_a_pause_or_resume_is_on_the_words_it_was_begun_on(
    world, begun
) -> None:
    read_at = begun(world)
    late = _post(world, "live", 30.0, body="see 0:40", times_head_id=read_at)
    gone = _post(world, "live", 15.0, times_head_id=read_at)

    stored = _stored(world, late["id"])
    assert (stored.timeline_start, stored.audio_removed) == (pytest.approx(20.0, abs=2e-3), False)
    assert [m.timeline_sec for m in stored.time_mentions] == pytest.approx([30.0], abs=2e-3)
    cut = _stored(world, gone["id"])
    assert (cut.timeline_start, cut.audio_removed) == (pytest.approx(10.0, abs=2e-3), True)


@_SENT_LATE
def test_a_time_in_a_reply_means_the_show_that_the_reply_was_begun_in(world, begun) -> None:
    posted = _post(world, "live", 5.0)
    read_at = begun(world)
    reply = world.client.post(
        _api(world, "live", f"comments/{posted['id']}/replies"),
        json={"body": "or 0:50", "author": "Ana", "times_head_id": read_at},
    )
    assert reply.status_code == 200, reply.text
    [mention] = _stored(world, posted["id"]).time_mentions
    assert mention.timeline_sec == pytest.approx(40.0, abs=2e-3)


def _undone_and_cut_elsewhere(world: AlignedShareWorld) -> str:
    """A step whose clips History no longer has: the host took it back and made another."""
    _cut_ten_to_twenty(world)
    _pause(world)
    read_at = _step(world)
    head = load_project(world.path).history.head_id()
    assert world.host("UndoHistory", {"expected_head_id": head}).status_code == 200
    res = world.host(
        "CutRange", {"start": 50.0, "end": 52.0, "mode": "ripple", "use_inaudible_opt": False}
    )
    assert res.status_code == 200, res.text
    _pause(world, paused=False)
    return read_at


def test_a_comment_begun_at_a_step_that_was_undone_is_on_the_words_it_was_begun_on(world) -> None:
    before = _post(world, "live", 5.0)
    read_at = _undone_and_cut_elsewhere(world)
    late = _post(world, "live", 30.0, body="see 0:35", times_head_id=read_at)
    long = _post(world, "live", 30.0, timeline_end=45.0, times_head_id=read_at)
    gone = _post(world, "live", 41.0, times_head_id=read_at)
    reply = world.client.post(
        _api(world, "live", f"comments/{before['id']}/replies"),
        json={"body": "or 0:50", "author": "Ana", "times_head_id": read_at},
    )
    assert reply.status_code == 200, reply.text

    stored = _stored(world, late["id"])
    assert (stored.timeline_start, stored.audio_removed) == (pytest.approx(40.0, abs=2e-3), False)
    assert [m.timeline_sec for m in stored.time_mentions] == pytest.approx([45.0], abs=2e-3)
    across = _stored(world, long["id"])
    assert (across.timeline_start, across.timeline_end) == pytest.approx((40.0, 53.0), abs=2e-3)
    cut = _stored(world, gone["id"])
    assert (cut.timeline_start, cut.audio_removed) == (pytest.approx(50.0, abs=2e-3), True)
    [mention] = _stored(world, before["id"]).time_mentions
    assert mention.timeline_sec == pytest.approx(58.0, abs=2e-3)


def test_a_paused_page_keeps_its_step_when_the_host_goes_on_editing(world) -> None:
    before = _step(world)
    _pause(world)
    with world.client.websocket_connect(_api(world, "live", "daw/ws")) as ws:
        first = _until(ws, _is_document)
        _cut_ten_to_twenty(world)
        posted = _post(world, "live", 30.0)
        later = _until(
            ws,
            lambda frame: any(
                c["id"] == posted["id"] for c in (frame.get("snapshot") or {}).get("comments", [])
            ),
        )
    assert first["snapshot"]["project"]["history"]["head_id"] == before
    assert later["snapshot"]["history"]["head_id"] == before


def test_a_link_paused_by_an_earlier_version_still_takes_comments_at_its_seconds(world) -> None:
    _pause(world)
    [saved] = world.path.parent.glob("artifacts/review/paused/*/timeline.json")
    snapshot = json.loads(saved.read_text())
    del snapshot["head"]
    saved.write_text(json.dumps(snapshot))
    _cut_ten_to_twenty(world)
    posted = _post(world, "live", 30.0, times_head_id=_step(world))
    assert _stored(world, posted["id"]).timeline_start == pytest.approx(20.0, abs=2e-3)


def test_a_range_across_a_later_cut_covers_what_is_left(world) -> None:
    _cut_ten_to_twenty(world)
    posted = _post(world, "pinned", 5.0, timeline_end=25.0)

    stored = _stored(world, posted["id"])
    assert (stored.timeline_start, stored.timeline_end) == pytest.approx((5.0, 15.0), abs=1e-3)
    assert (posted["timeline_start"], posted["timeline_end"]) == pytest.approx(
        (5.0, 25.0), abs=1e-3
    )


def test_a_comment_on_audio_the_host_has_cut_is_marked_so_for_the_host_only(world) -> None:
    _cut_ten_to_twenty(world)
    posted = _post(world, "pinned", 15.0)

    stored = _stored(world, posted["id"])
    assert stored.audio_removed
    assert stored.timeline_start == pytest.approx(10.0, abs=2e-3)
    assert posted["timeline_start"] == pytest.approx(15.0, abs=1e-3)
    assert not posted.get("audio_removed")
    assert {a.source_start for a in stored.source_anchors} == {15.0}


def test_a_time_typed_in_a_comment_or_reply_means_the_version_it_was_typed_on(world) -> None:
    _cut_ten_to_twenty(world)
    posted = _post(world, "pinned", 30.0, body="cut to 0:40 please")
    reply = world.client.post(
        _api(world, "pinned", f"comments/{posted['id']}/replies"),
        json={"body": "or 0:50", "author": "Ana"},
    )
    assert reply.status_code == 200, reply.text

    stored = _stored(world, posted["id"])
    assert [m.timeline_sec for m in stored.time_mentions] == pytest.approx([30.0, 40.0], abs=1e-3)
    assert [m["timeline_sec"] for m in reply.json()["time_mentions"]] == pytest.approx(
        [50.0], abs=1e-3
    )
    seen = _seen(world, "pinned", posted["id"])
    assert [m["timeline_sec"] for m in seen["time_mentions"]] == pytest.approx(
        [40.0, 50.0], abs=1e-3
    )


def test_a_host_comment_shows_at_its_words_on_the_older_version(world) -> None:
    _cut_ten_to_twenty(world)
    res = world.host("AddComment", {"body": "host", "author": "Host", "timeline_start": 20.0})
    assert res.status_code == 200, res.text

    [seen] = _project(world, "pinned", "comments")["comments"]
    assert seen["timeline_start"] == pytest.approx(30.0, abs=1e-3)


def test_a_live_update_shows_new_comments_at_the_seconds_of_the_older_version(world) -> None:
    _cut_ten_to_twenty(world)
    with world.client.websocket_connect(_api(world, "pinned", "daw/ws")) as ws:
        _until(ws, lambda frame: _is_document(frame))
        posted = _post(world, "live", 20.0, body="from the live link")
        frame = _until(
            ws,
            lambda frame: any(
                c["id"] == posted["id"] for c in (frame.get("snapshot") or {}).get("comments", [])
            ),
        )
    [seen] = frame["snapshot"]["comments"]
    assert seen["timeline_start"] == pytest.approx(30.0, abs=1e-3)


def test_a_comment_on_a_track_removed_since_is_kept(world) -> None:
    res = world.host("RemoveTrack", {"track_id": "guest"})
    assert res.status_code == 200, res.text
    posted = _post(world, "pinned", 30.0, track_ids=["guest"])
    assert _stored(world, posted["id"]).timeline_start == pytest.approx(30.0, abs=1e-3)


def _drag_away_and_back(world: AlignedShareWorld, start: float) -> None:
    """Move the guest's clip at *start* to another track and back."""
    clip = next(
        c
        for c in load_project(world.path).clips
        if c.track_id == "guest" and c.timeline_start == pytest.approx(start)
    )
    for track_id, second in (("reference", 100.0), ("guest", clip.timeline_start)):
        res = world.host(
            "MoveClips",
            {"clips": [{"clip_id": clip.id, "timeline_start": second, "track_id": track_id}]},
        )
        assert res.status_code == 200, res.text


@pytest.mark.parametrize("named", [False, True])
def test_a_clip_dragged_away_and_back_keeps_its_comments(world, named: bool) -> None:
    before = _post(world, "live", 30.0, track_ids=["guest"])
    _cut_ten_to_twenty(world)
    _drag_away_and_back(world, 10.0)
    if named:  # as an older version left it
        with write_grant(WriteGrantKind.DISPATCHER):
            project = load_project(world.path)
            [source] = [s for s in project.sources if s.id.startswith("src_")]
            guest = [c for c in project.clips if c.track_id == "guest"]
            [clip] = [c for c in guest if c.timeline_start == pytest.approx(10.0)]
            clip.source_id = source.id
            save_project(project)
    after = _post(world, "pinned", 5.0, timeline_end=35.0, track_ids=["guest"], body="see 0:30")
    names = {c.source_id for c in load_project(world.path).clips if c.track_id == "guest"}
    assert len(names) == (2 if named else 1)

    seen = _seen(world, "live", before["id"])
    assert (seen["timeline_start"], seen.get("audio_removed")) == (pytest.approx(20.0), None)
    seen = _seen(world, "live", after["id"])
    assert (seen["timeline_start"], seen["timeline_end"]) == pytest.approx((5.0, 25.0), abs=1e-3)
    assert seen["time_mentions"][0]["timeline_sec"] == pytest.approx(20.0, abs=1e-3)
    seen = _seen(world, "pinned", before["id"])
    assert (seen["timeline_start"], seen.get("audio_removed")) == (pytest.approx(30.0), None)


def test_a_comment_on_a_removed_ending_is_at_the_new_end(world) -> None:
    res = world.host(
        "CutRange", {"start": 35.0, "end": 60.0, "mode": "ripple", "use_inaudible_opt": False}
    )
    assert res.status_code == 200, res.text
    stored = _stored(world, _post(world, "pinned", 50.0)["id"])
    assert (stored.timeline_start, stored.audio_removed) == (pytest.approx(35.0, abs=2e-3), True)


def test_a_passage_only_a_removed_track_played_is_marked_removed(world) -> None:
    for track_id in ("guest", "reference"):
        res = world.host("RemoveTrack", {"track_id": track_id})
        assert res.status_code == 200, res.text
    posted = _post(world, "pinned", 30.0)
    assert posted["timeline_start"] == pytest.approx(30.0, abs=1e-3)
    assert _stored(world, posted["id"]).audio_removed


@pytest.mark.parametrize("last_first", [True, False])
def test_restore_puts_back_what_was_posted_on_either_version_while_a_step_cut(
    world, monkeypatch, last_first
) -> None:
    _cut_ten_to_twenty(world)
    posted: dict[tuple[str, float], str] = {}

    def step(project: EpisodeProject, _defaults: dict) -> str:
        for link, second in (("live", 28.0), ("pinned", 37.0), ("pinned", 15.0), ("live", 40.0)):
            posted[link, second] = _post(world, link, second)["id"]
        ripple_cut(project, 25.0, 30.0, use_inaudible_opt=False)
        return "cut"

    monkeypatch.setitem(runner._STEP_MAP, "tighten_from_transcript", step)
    with write_grant(WriteGrantKind.DISPATCHER):
        PipelineService(ProjectWorkspace.open(world.path)).run(only_step="tighten_from_transcript")

    def places() -> list[tuple[float, bool]]:
        rows = [_stored(world, comment_id) for comment_id in posted.values()]
        return [(round(row.timeline_start, 2), row.audio_removed) for row in rows]

    assert places() == [(25.0, True), (25.0, True), (10.0, True), (35.0, False)]
    records = [record.id for record in load_project(world.path).editorial.edit_log]
    assert len(records) == 2
    for record_id in reversed(records) if last_first else records:
        res = world.host("RestoreAppliedEdit", {"ids": [record_id]})
        assert res.status_code == 200, res.text
    assert places() == [(38.0, False), (37.0, False), (15.0, False), (50.0, False)]


def _until(ws, wanted) -> dict:
    for _ in range(40):
        frame = ws.receive_json()
        if wanted(frame):
            return frame
    raise AssertionError("the frame never came")


# The map between two cuts, on clips alone.


def _clip(name: str, start: float, end: float, at: float, **extra) -> Clip:
    return Clip(
        id=name, track_id="host", source_start=start, source_end=end, timeline_start=at, **extra
    )


def _with(project: EpisodeProject, *clips: Clip) -> EpisodeProject:
    return project.model_copy(
        update={"timeline": project.timeline.model_copy(update={"clips": list(clips)})}
    )


def _map(project: EpisodeProject, here: list[Clip], there: list[Clip]) -> CommentMap:
    return CommentMap(_with(project, *here), _with(project, *there))


@pytest.fixture
def project(minimal_project) -> EpisodeProject:
    loaded = load_project(minimal_project)
    loaded.tracks = [Track(id="host", label="Host", role=TrackRole.DIALOGUE)]
    return loaded


def test_a_passage_that_plays_twice_keeps_the_play_it_was_on(project) -> None:
    teaser = [_clip("t", 40.0, 50.0, 0.0), _clip("a", 0.0, 60.0, 10.0)]
    later = [
        _clip("t", 40.0, 50.0, 0.0),
        _clip("ad", 100.0, 200.0, 10.0),
        _clip("a", 0.0, 60.0, 110.0),
    ]
    places = _map(project, teaser, later)
    assert places.second(5.0) == pytest.approx(5.0)
    assert places.second(55.0) == pytest.approx(155.0)


def _two_voices(moved: str = "", by: float = 0.0) -> list[Clip]:
    """The host talks all the time, the guest three of every four seconds. *moved* went *by*."""
    return [
        Clip(
            id=f"{voice}{n}",
            track_id=voice,
            source_start=n * every,
            source_end=n * every + long,
            timeline_start=n * every + (by if voice == moved else 0.0),
        )
        for voice, every, long in (("host", 7.0, 7.0), ("guest", 4.0, 3.0))
        for n in range(int(210 / every))
    ]


@pytest.mark.parametrize("moved", ["host", "guest"])
@pytest.mark.parametrize("by", [-3.0, 0.4, 3.0])
def test_comments_stay_with_the_voice_that_was_not_moved(project, moved, by) -> None:
    project.tracks = [
        Track(id=voice, label=voice, role=TrackRole.DIALOGUE) for voice in ("host", "guest")
    ]
    places = _map(project, _two_voices(), _two_voices(moved, by))
    both_talk = [4.0 * n + 1.3 for n in range(2, 50)]
    assert [places.second(at) for at in both_talk] == pytest.approx(both_talk, abs=2e-3)


def test_a_pause_keeps_its_distance_to_the_audio_beside_it(project) -> None:
    here = [_clip("a", 0.0, 10.0, 0.0), _clip("b", 10.0, 20.0, 15.0)]
    there = [_clip("a", 0.0, 10.0, 5.0), _clip("b", 10.0, 20.0, 20.0)]
    assert _map(project, here, there).second(11.0) == pytest.approx(16.0, abs=2e-3)


def test_nothing_in_common_leaves_the_second_as_it_is(project) -> None:
    here, there = [_clip("a", 0.0, 10.0, 0.0)], [_clip("b", 50.0, 60.0, 0.0)]
    assert _map(project, here, there).second(4.0) == 4.0
    assert _map(project, [], []).second(4.0) == 4.0


def _view(*clips: Clip, tracks: tuple[str, ...] = ("host",)) -> dict:
    """What a published version keeps of *clips*."""
    rows = [
        {
            **clip.model_dump(include=set(_ROW)),
            **({"timing": clip.timing.row_payload(10)} if clip.timing else {}),
        }
        for clip in clips
    ]
    return {
        "tracks": [{"id": tid, "label": tid, "role": "dialogue"} for tid in tracks],
        "clips": {"tracks": {tid: [r for r in rows if r["track_id"] == tid] for tid in tracks}},
    }


_ROW = ("id", "track_id", "source_id", "source_start", "source_end", "timeline_start")


@pytest.mark.parametrize("step", [0.5, -0.5])
def test_a_published_view_keeps_the_clock_correction_of_its_clips(project, step) -> None:
    quiet = {"start_s": 19.0, "end_s": 21.0}
    timing = ClipTiming.model_validate(
        {"steps": [{"at": 20.0, "delta_sec": step, "quiet": quiet}], "drift_ppm": 100.0}
    )
    clip = _clip("a", 0.0, 40.0, 3.0, timing=timing)
    [heard] = heard_episode(project, _view(clip)).clips
    assert heard.timeline_end == clip.timeline_end
    assert heard.source_to_timeline(30.0) == clip.source_to_timeline(30.0)


def test_a_clip_that_cannot_be_read_leaves_the_others(project) -> None:
    view = _view(_clip("a", 0.0, 10.0, 0.0), _clip("b", 10.0, 20.0, 10.0))
    del view["clips"]["tracks"]["host"][0]["source_end"]
    assert [clip.id for clip in heard_episode(project, view).clips] == ["b"]


def test_a_pause_the_host_has_closed_gives_the_place_where_it_was(project) -> None:
    here = [_clip("a", 0.0, 20.0, 0.0), _clip("b", 20.0, 60.0, 40.0)]
    there = [_clip("a", 0.0, 60.0, 0.0)]
    for second in (25.0, 30.0, 35.0):
        assert _map(project, here, there).second(second) == pytest.approx(20.0, abs=2e-3)


def test_a_removed_track_does_not_send_its_comments_to_other_words(project) -> None:
    ad = _clip("ad", 0.0, 20.0, 20.0).model_copy(update={"track_id": "ad"})
    heard = heard_episode(
        project,
        _view(
            _clip("a", 0.0, 20.0, 0.0),
            ad,
            _clip("b", 20.0, 60.0, 40.0),
            tracks=("host", "ad"),
        ),
    )
    assert CommentMap(heard, _with(project, _clip("a", 0.0, 60.0, 0.0))).second(
        35.0
    ) == pytest.approx(20.0, abs=2e-3)


def _comment(start: float, *anchors: CommentSourceAnchor) -> TimelineComment:
    return TimelineComment(
        id="c",
        body="b",
        author="a",
        created_at="",
        timeline_start=start,
        source_anchors=list(anchors),
    )


def _post_on(live: EpisodeProject, view: dict, start: float) -> TimelineComment:
    live.review = live.review.model_copy(update={"comments": []})
    comment = add_comment(live, body="b", author="a", timeline_start=start)
    return anchor_to_heard(live, comment, [Version(lambda: heard_episode(live, view))])


@pytest.mark.parametrize("copied", [True, False])
def test_only_a_cleaned_copy_of_a_recording_keeps_the_comments_on_it(project, copied) -> None:
    project.tracks[0].media = MediaAsset(path="raw/cleaned.wav", duration_sec=60.0)
    # A cleaned copy keeps the clips it plays in. Another recording gets a clip of its own.
    name = "a" if copied else "full"
    live = _with(project, _clip(name, 0.0, 10.0, 0.0), _clip("b", 20.0, 60.0, 10.0))
    placed = _post_on(live, _view(_clip("a", 0.0, 60.0, 0.0, source_id="src_old")), 50.0)
    assert placed.audio_removed is not copied
    if copied:
        assert placed.timeline_start == pytest.approx(40.0)


def test_a_clip_of_another_speaker_is_not_taken_for_a_cleaned_copy(project) -> None:
    # The other speaker's track and the clip it lent are gone, so nothing knows that name.
    project.tracks[0].media = MediaAsset(path="raw/host.wav", duration_sec=60.0)
    live = _with(project, _clip("a", 0.0, 60.0, 0.0))
    view = _view(_clip("a", 0.0, 60.0, 0.0), _clip("g", 0.0, 60.0, 60.0, source_id="src_guest"))
    placed = _post_on(live, view, 85.0)
    assert (placed.timeline_start, placed.audio_removed) == (pytest.approx(60.0, abs=2e-3), True)


@pytest.mark.parametrize(("then", "now"), [(None, "src_own"), ("src_own", None)])
def test_a_clip_that_names_its_own_recording_is_the_same_audio(project, then, now) -> None:
    # Dragging a clip to another track and back names its recording.
    project.tracks[0].media = MediaAsset(path="raw/host.wav", duration_sec=60.0)
    project.sources = [SourceRecording(id="src_own", path="raw/host.wav", duration_sec=60.0)]
    live = _with(
        project,
        _clip("a", 0.0, 10.0, 0.0, source_id=now),
        _clip("b", 20.0, 60.0, 10.0, source_id=now),
    )
    view = _view(_clip("a", 0.0, 60.0, 0.0, source_id=then))

    placed = _post_on(live, view, 50.0)
    assert (placed.timeline_start, placed.audio_removed) == (pytest.approx(40.0), False)
    # What is stored follows later edits by itself.
    assert not resolve_comment_from_anchors(live, placed).audio_removed
    [seen] = comments_in_version(live, [placed], view)
    assert (seen.timeline_start, seen.audio_removed) == (pytest.approx(50.0), False)


def test_a_comment_on_a_passage_recorded_again_stays_in_it(project) -> None:
    def cut(voice: str) -> EpisodeProject:
        return _with(
            project,
            _clip("intro", 0.0, 5.0, 0.0, source_id="music"),
            _clip("v", 0.0, 50.0, 5.0, source_id=voice),
            _clip("outro", 5.0, 10.0, 55.0, source_id="music"),
        )

    places = CommentMap(cut("take_1"), cut("take_2"))
    for second in (12.0, 30.0, 45.0):
        assert places.second(second) == pytest.approx(second, abs=2e-3)


def _tightened(cuts: int, at: float = 0.0) -> list[Clip]:
    """A second of every two, *cuts* times."""
    return [_clip(f"c{n}", 2.0 * n, 2.0 * n + 1.0, at + n) for n in range(cuts)]


@pytest.mark.parametrize("live_clips", [600, 0])
def test_a_long_range_on_a_tightened_version_can_be_saved(project, live_clips) -> None:
    live = _with(project, *(_tightened(live_clips) or [_clip("all", 0.0, 1200.0, 0.0)]))
    live.review = live.review.model_copy(update={"comments": []})
    comment = add_comment(
        live, body="all of this", author="Ana", timeline_start=0.0, timeline_end=600.0
    )
    placed = anchor_to_heard(
        live, comment, [Version(lambda: heard_episode(live, _view(*_tightened(600))))]
    )

    assert len(placed.source_anchors) <= 256
    assert TimelineComment.model_validate(placed.model_dump()) == placed
    assert placed.timeline_start == 0.0
    assert placed.timeline_end == pytest.approx(600.0 if live_clips else 1199.0)


def test_a_comment_over_more_pauses_than_it_can_hold_closes_the_shortest(project) -> None:
    spread = [_clip(f"c{n}", n, n + 0.5, float(n) + n * n * 1e-4) for n in range(1500)]
    anchor = CommentSourceAnchor(track_id="host", source_id=None, source_start=0.0, source_end=1500)
    comment = _comment(0.0, anchor).model_copy(update={"timeline_end": 1.0})
    placed = resolve_comment_from_anchors(_with(project, *spread), comment)
    assert len(placed.timeline_spans) == 1000
    assert placed.timeline_end == pytest.approx(spread[-1].timeline_end)


def test_many_comments_on_a_long_tightened_episode_are_placed_quickly(project) -> None:
    clips = _tightened(1500)
    live = _with(project, *clips[:700], *_tightened(1500)[701:])
    comments = [
        TimelineComment(
            id=f"c{n}",
            body="b",
            author="a",
            created_at="",
            timeline_start=7.0 * n,
            timeline_end=7.0 * n + 5.0,
            source_anchors=anchor_interval_to_sources(live, 7.0 * n, 7.0 * n + 5.0),
        )
        for n in range(200)
    ]
    view = _view(*clips)
    lookups = 0
    plain = SessionTimeline.lane_clip_spans

    def counted(self, track_id):
        nonlocal lookups
        lookups += 1
        return plain(self, track_id)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(SessionTimeline, "lane_clip_spans", counted)
        assert len(comments_in_version(live, comments, view)) == 200
    # A list of every clip once per timeline, not once per comment.
    assert lookups <= 4


def test_each_edge_is_looked_up_once_for_all_comments(project) -> None:
    music = [_clip(f"m{n}", 2.0 * n, 2.0 * n + 1.0, 2.0 * n, source_id="music") for n in range(300)]
    voice = [_clip("v", 0.0, 600.0, 0.0, source_id=take) for take in ("one", "two")]
    places = CommentMap(_with(project, *music, voice[0]), _with(project, *music, voice[1]))
    asked = []
    plain = places._same_play

    def counted(anchor, sec):
        asked.append(sec)
        return plain(anchor, sec)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(places, "_same_play", counted)
        for n in range(200):
            places.second(3.0 * n + 0.5)
    assert len(asked) == len(set(asked))

"""Comments go with the clip they are on: to another track, or to the seam when it is cut."""

from __future__ import annotations

import pytest

from aligned_share_world import AlignedShareWorld, build_aligned_share_world
from late_view import Show
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.comment_anchor_points import anchor_interval_to_sources
from podcast_mcp.edits.timeline_ops import move_clips
from podcast_mcp.models import (
    Clip,
    CommentTimeMention,
    EpisodeProject,
    MediaAsset,
    TimelineComment,
    Track,
    TrackRole,
    load_project,
)
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role


def _clip(name: str, start: float, end: float, at: float) -> Clip:
    return Clip(id=name, track_id="host", source_start=start, source_end=end, timeline_start=at)


def _show(*clips: Clip) -> EpisodeProject:
    project = EpisodeProject.create("lanes", "/tmp/comment_lanes")
    project.tracks = [
        Track(
            id=name,
            label=name,
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path=f"raw/{name}.wav", duration_sec=60.0),
        )
        for name in ("host", "guest")
    ]
    guest = Clip(id="g", track_id="guest", source_start=0, source_end=1, timeline_start=100.0)
    project.clips = [*clips, guest]
    project.timeline.duration_sec = 120.0
    return project


def _comment(project: EpisodeProject, start: float, end: float | None = None) -> TimelineComment:
    anchors = anchor_interval_to_sources(project, start, end)
    return TimelineComment(
        id=f"c{len(project.review.comments)}",
        body="0:12",
        author="Ana",
        created_at="t",
        timeline_start=start,
        timeline_end=end,
        track_ids=["host"],
        source_anchors=anchors,
    )


def _move(project: EpisodeProject, clip: str, at: float, track: str = "guest") -> None:
    move = {"clip_id": clip, "timeline_start": at, "track_id": track}
    move_clips(project, [move], defaults=load_defaults())


@pytest.mark.parametrize("start", [10.0, 14.0, 20.0])
def test_a_moment_follows_its_clip_and_comes_back(start: float) -> None:
    project = _show(_clip("a", 0, 10, 0), _clip("b", 10, 20, 10))
    project.review.comments = [_comment(project, start)]
    _move(project, "b", 40.0)
    [moved] = project.review.comments
    assert (moved.timeline_start, moved.audio_removed) == (pytest.approx(start + 30.0), False)
    assert moved.track_ids == ["guest"]
    _move(project, "b", 10.0, "host")
    [back] = project.review.comments
    assert (back.timeline_start, back.track_ids) == (pytest.approx(start), ["host"])


def test_a_moment_at_the_start_of_the_next_clip_stays_with_that_clip() -> None:
    project = _show(_clip("a", 0, 10, 0), _clip("b", 10, 20, 10))
    project.review.comments = [_comment(project, 10.0)]
    _move(project, "a", 40.0)
    [stays] = project.review.comments
    assert (stays.timeline_start, stays.track_ids) == (10.0, ["host"])


def test_a_part_of_a_range_moves_and_the_rest_stays() -> None:
    project = _show(_clip("a", 0, 10, 0), _clip("b", 10, 20, 10))
    project.review.comments = [_comment(project, 5.0, 15.0)]
    _move(project, "b", 40.0)
    [comment] = project.review.comments
    spans = [(span.start, span.end) for span in comment.timeline_spans]
    assert spans == [(5.0, 10.0), (40.0, 45.0)]
    assert comment.track_ids == ["host", "guest"]


def test_a_comment_on_another_copy_of_the_audio_stays() -> None:
    project = _show(_clip("a", 0, 10, 0), _clip("copy", 0, 10, 20))
    project.review.comments = [_comment(project, 4.0), _comment(project, 24.0, 26.0)]
    _move(project, "copy", 40.0)
    assert [(c.timeline_start, c.track_ids) for c in project.review.comments] == [
        (4.0, ["host"]),
        (44.0, ["guest"]),
    ]


def test_a_time_typed_in_a_comment_follows_too() -> None:
    project = _show(_clip("a", 0, 10, 0), _clip("b", 10, 20, 10))
    comment = _comment(project, 2.0)
    mention = CommentTimeMention(
        char_start=0,
        char_end=4,
        original_text="0:12",
        timeline_sec=12.0,
        source_anchors=anchor_interval_to_sources(project, 12.0, None),
    )
    project.review.comments = [comment.model_copy(update={"time_mentions": [mention]})]
    _move(project, "b", 40.0)
    [comment] = project.review.comments
    assert comment.timeline_start == 2.0
    [typed] = comment.time_mentions
    assert (typed.timeline_sec, typed.audio_removed) == (pytest.approx(42.0), False)


def test_a_comment_on_a_silence_stays_when_the_silence_is_cut(tmp_path, tmp_workspace) -> None:
    world: AlignedShareWorld = build_aligned_share_world(
        tmp_path, {"live": capabilities_for_role("commenter")}, unpinned={"live"}
    )

    def host(name: str, payload: dict) -> None:
        res = world.host(name, payload)
        assert res.status_code == 200, res.text

    host("InsertGap", {"at_time": 20.0, "duration_sec": 4.0})
    res = world.client.post(
        f"/api/review/{world.tokens['live']}/comments",
        json={"body": "Music here?", "author": "Ana", "timeline_start": 22.0},
    )
    assert res.status_code == 200, res.text
    comment_id = res.json()["comment"]["id"]
    host("AddReply", {"comment_id": comment_id, "body": "Yes", "author": "Host"})
    host("CutRange", {"start": 20.0, "end": 24.0, "mode": "ripple", "use_inaudible_opt": False})
    [comment] = load_project(world.path).comments
    assert [reply.body for reply in comment.replies] == ["Yes"]
    assert (comment.timeline_start, comment.audio_removed) == (pytest.approx(20.0), True)


@pytest.mark.parametrize("ends_in_gap", [True, False])
def test_restoring_the_cut_puts_a_comment_on_a_silence_back(minimal_project, ends_in_gap) -> None:
    show = Show(minimal_project)
    show.send("InsertGap", {"at_time": 20.0, "duration_sec": 4.0})
    end = 23.0 if ends_in_gap else None
    show.send(
        "AddComment",
        {"body": "Music?", "author": "Ana", "timeline_start": 22.0, "timeline_end": end},
    )
    show.cut(18.0, 26.0)
    [comment] = show.sync.ws.project.comments
    assert (comment.timeline_start, comment.audio_removed) == (pytest.approx(18.0), True)
    show.send("AddReply", {"comment_id": comment.id, "body": "Yes", "author": "Host"})
    record = next(r for r in show.sync.ws.project.editorial.edit_log if r.inverse is not None)
    show.send("RestoreAppliedEdit", {"ids": [record.id]})
    [comment] = show.sync.ws.project.comments
    assert (comment.timeline_start, comment.timeline_end) == (pytest.approx(22.0), end)
    assert (comment.audio_removed, len(comment.replies)) == (False, 1)


def test_a_time_typed_in_a_restored_comment_stays_with_its_audio(minimal_project) -> None:
    show = Show(minimal_project)
    show.send("InsertGap", {"at_time": 20.0, "duration_sec": 4.0})
    show.send("AddComment", {"body": "see 1:06", "author": "Ana", "timeline_start": 22.0})
    show.cut(18.0, 26.0)
    [comment] = show.sync.ws.project.comments
    [typed] = comment.time_mentions
    lanes = {a.track_id for a in typed.source_anchors}
    clip = next(
        c
        for c in show.sync.ws.project.clips
        if c.track_id == "host" and c.timeline_start <= typed.timeline_sec < c.timeline_end
    )
    assert "host" in lanes
    move = {"clip_id": clip.id, "track_id": "guest", "timeline_start": clip.timeline_start}
    show.send("MoveClips", {"clips": [move]})
    record = next(r for r in show.sync.ws.project.editorial.edit_log if r.inverse is not None)
    show.send("RestoreAppliedEdit", {"ids": [record.id]})
    [comment] = show.sync.ws.project.comments
    assert comment.timeline_start == pytest.approx(22.0)
    [typed] = comment.time_mentions
    assert (typed.timeline_sec, typed.audio_removed) == (pytest.approx(66.0), False)
    assert "guest" in {a.track_id for a in typed.source_anchors}

"""An edit made on a track that was removed since is restored on the track its clips went to."""

from __future__ import annotations

from pathlib import Path

import pytest

from late_view import Show
from podcast_mcp.edits.cut_application import approve_edits
from podcast_mcp.edits.cut_replay import log_seams
from podcast_mcp.edits.edit_log import apply_restores, plan_restores
from podcast_mcp.edits.handed_restore import follow_dragged_clips
from podcast_mcp.edits.timeline_ops import move_clips
from podcast_mcp.edits.track_removal import forget_track
from podcast_mcp.models import (
    AppliedEditRecord,
    Clip,
    EpisodeProject,
    MediaAsset,
    ReinsertClips,
    SourceEdge,
    SourceRecording,
    Track,
    TrackRole,
    TrackSeam,
)
from test_dragged_between_lanes import _drag
from test_dragged_between_lanes import show as show  # the talk of two people, with their words
from test_moved_clips import _change, _mute, _mute_range, _muted, _restore
from test_split_lane_cuts import ANA, BEN, DEFAULTS, SECONDS, _recording, _split, _waiting


@pytest.fixture(autouse=True)
def _another_track(show: Show) -> None:
    show.send("AddTrack", {"track_id": "extra", "label": "Extra", "role": "dialogue"})


def _project(show: Show) -> EpisodeProject:
    return show.sync.ws.project


def _cut(show: Show, start: float, end: float) -> str:
    show.send(
        "CutRange",
        {
            "start": start,
            "end": end,
            "mode": "ripple",
            "use_inaudible_opt": False,
            "override_audio_checks": True,
        },
    )
    return _project(show).editorial.edit_log[-1].id


def _gap(show: Show, start: float, end: float) -> None:
    """Cut the guest alone and leave the gap."""
    cut = {"start": start, "end": end, "mode": "gap", "track_ids": ["guest"]}
    show.send("CutRange", {**cut, "use_inaudible_opt": False, "override_audio_checks": True})


def _spans(show: Show, track: str, until: float = 50.0) -> list[tuple[float, float, float]]:
    """Each clip's start in the episode, and what it plays of its recording."""
    return sorted(
        (round(c.timeline_start, 3), round(c.source_start, 3), round(c.source_end, 3))
        for c in _project(show).clips
        if c.track_id == track and c.timeline_start < until
    )


def _guest_clips(show: Show) -> list[str]:
    clips = [c for c in _project(show).clips if c.track_id == "guest"]
    return [c.id for c in sorted(clips, key=lambda c: c.timeline_start)]


def _move(show: Show, clip_id: str, track: str, by: float = 0.0) -> None:
    [clip] = [c for c in _project(show).clips if c.id == clip_id]
    _drag(show, clip_id, track, clip.timeline_start + by)


def _remove_guest(show: Show) -> None:
    show.send("RemoveTrack", {"track_id": "guest"})


def test_a_cut_comes_back_for_everyone(show: Show) -> None:
    before = _spans(show, "host")
    record = _cut(show, 12.0, 17.0)
    for clip in _guest_clips(show):
        _move(show, clip, "extra")
    _remove_guest(show)
    result = _restore(show, record)
    assert result["status"] == "restored", result["conflicts"]
    whole = [(0.0, 0.0, 12.0), (12.0, 12.0, 17.0), (17.0, 17.0, 30.0)]
    assert before[0] == (0.0, 0.0, 30.0)
    assert _spans(show, "host") == whole
    assert _spans(show, "extra") == whole
    [said] = [t for t in _project(show).transcripts if t.track_id == "extra"]
    assert [w.text for w in said.words] == [f"guest{at}" for at in range(0, 30, 5)]


def test_two_cuts_side_by_side_come_back_in_turn(show: Show) -> None:
    first = _cut(show, 12.0, 17.0)
    second = _cut(show, 10.0, 14.0)
    for clip in _guest_clips(show):
        _move(show, clip, "extra")
    _remove_guest(show)
    refused = _restore(show, first)
    assert refused["status"] == "conflict"
    assert refused["conflicts"][0]["blocked_by"] == [second]
    assert _restore(show, second)["status"] == "restored"
    assert _restore(show, first)["status"] == "restored"
    assert _spans(show, "extra") == _spans(show, "host")
    assert sum(end - start for _, start, end in _spans(show, "extra")) == pytest.approx(30.0)


def test_a_cut_comes_back_beside_the_one_side_that_was_kept(show: Show) -> None:
    record = _cut(show, 12.0, 17.0)
    _move(show, _guest_clips(show)[0], "extra")
    _remove_guest(show)
    assert _restore(show, record)["status"] == "restored"
    assert _spans(show, "extra") == [(0.0, 0.0, 12.0), (12.0, 12.0, 17.0)]


def test_a_cut_whose_sides_went_to_two_tracks_is_refused(show: Show) -> None:
    show.send("AddTrack", {"track_id": "other", "label": "Other", "role": "dialogue"})
    record = _cut(show, 12.0, 17.0)
    left, right = _guest_clips(show)
    _move(show, left, "extra")
    _move(show, right, "other")
    _remove_guest(show)
    before = _spans(show, "host")
    assert _restore(show, record)["status"] == "conflict"
    assert _spans(show, "host") == before


def test_a_cut_on_a_track_that_took_nothing_from_it_still_comes_back(show: Show) -> None:
    show.send("SplitAtTime", {"at_time": 25.0, "track_ids": ["guest"]})
    record = _cut(show, 12.0, 17.0)
    _move(show, _guest_clips(show)[-1], "extra", by=100.0)
    _remove_guest(show)
    assert _restore(show, record)["status"] == "restored"
    assert _spans(show, "host") == [(0.0, 0.0, 12.0), (12.0, 12.0, 17.0), (17.0, 17.0, 30.0)]
    assert len([c for c in _project(show).clips if c.track_id == "extra"]) == 1


def test_a_mute_is_taken_back_where_its_clip_went(show: Show) -> None:
    [clip] = _guest_clips(show)
    record = _mute(show, "s1", "guest", 10.2, 10.8)
    _move(show, clip, "extra")
    _remove_guest(show)
    assert _muted(show, clip)
    result = _restore(show, record)
    assert result["status"] == "restored", result["conflicts"]
    assert not _muted(show, clip)


def _audio(show: Show, track: str) -> float:
    """How many seconds of its recording a track plays, wherever they are."""
    return sum(c.source_end - c.source_start for c in _project(show).clips if c.track_id == track)


def _move_guest(show: Show, track: str = "extra") -> None:
    for clip in _guest_clips(show):
        _move(show, clip, track)


def test_a_cut_comes_back_once_the_one_after_it_did(show: Show) -> None:
    first = _cut(show, 12.0, 17.0)
    _move_guest(show)
    second = _cut(show, 10.0, 14.0)
    _remove_guest(show)
    assert _restore(show, first)["conflicts"][0]["blocked_by"] == [second]
    assert _restore(show, second)["status"] == "restored"
    assert _restore(show, first)["status"] == "restored"
    assert _audio(show, "extra") == pytest.approx(30.0)


@pytest.mark.parametrize("words", [True, False])
def test_a_cut_comes_back_after_two_moves(show: Show, words: bool) -> None:
    if not words:
        _change(show, lambda p: setattr(p, "transcripts", []))
    show.send("AddTrack", {"track_id": "third", "label": "Third", "role": "dialogue"})
    record = _cut(show, 12.0, 17.0)
    _move_guest(show)
    _remove_guest(show)
    for clip in [c.id for c in _project(show).clips if c.track_id == "extra"]:
        _move(show, clip, "third")
    show.send("RemoveTrack", {"track_id": "extra"})
    assert _restore(show, record)["status"] == "restored"
    assert _spans(show, "third") == _spans(show, "host")


def test_a_cut_comes_back_when_it_took_a_whole_clip(show: Show) -> None:
    for at in (10.0, 12.0, 14.0, 16.0):
        show.send("SplitAtTime", {"at_time": at, "track_ids": ["guest"]})
    for start, end in ((10.0, 12.0), (14.0, 16.0)):
        _gap(show, start, end)
    record = _cut(show, 11.0, 15.0)
    _move_guest(show)
    _remove_guest(show)
    assert _restore(show, record)["status"] == "restored"
    assert _spans(show, "extra") == [(0.0, 0.0, 10.0), (12.0, 12.0, 14.0), (16.0, 16.0, 30.0)]


@pytest.mark.parametrize("trimmed_after", [False, True])
def test_a_side_that_moved_and_was_trimmed_is_not_forgotten(
    show: Show, trimmed_after: bool
) -> None:
    """The side before the cut left with the track, and the one after it is no longer whole."""
    record = _cut(show, 12.0, 17.0)
    if not trimmed_after:
        _gap(show, 11.9, 12.5)
    _move(show, _guest_clips(show)[-1], "extra")
    if trimmed_after:

        def trim(project: EpisodeProject) -> None:
            [clip] = [c for c in project.clips if c.track_id == "extra"]
            clip.source_start += 0.25
            clip.timeline_start += 0.25

        _change(show, trim)
    _remove_guest(show)
    before = _spans(show, "host")
    assert _restore(show, record)["status"] == "conflict"
    assert _spans(show, "host") == before


def test_a_cut_beside_a_later_one_is_not_forgotten(show: Show) -> None:
    first = _cut(show, 12.0, 17.0)
    second = _cut(show, 12.0, 13.0)
    _move(show, _guest_clips(show)[-1], "extra")
    _remove_guest(show)
    assert _restore(show, second)["status"] == "restored"
    assert _restore(show, first)["status"] == "restored"
    assert _spans(show, "extra") == [(12.0, 12.0, 17.0), (17.0, 17.0, 18.0), (18.0, 18.0, 30.0)]


def test_a_part_of_a_removed_track_never_goes_to_a_new_one_with_its_name(show: Show) -> None:
    show.send("AddTrack", {"track_id": "other", "label": "Other", "role": "dialogue"})
    for at in (10.0, 12.0, 14.0, 16.0):
        show.send("SplitAtTime", {"at_time": at, "track_ids": ["guest"]})
    for start, end in ((10.0, 12.0), (14.0, 16.0)):
        _gap(show, start, end)
    record = _cut(show, 11.0, 15.0)
    left, right = _guest_clips(show)
    _move(show, left, "extra")
    _move(show, right, "other")
    _remove_guest(show)
    show.send("AddTrack", {"track_id": "guest", "label": "Somebody", "role": "dialogue"})
    media = MediaAsset(path="raw/new.wav", duration_sec=400.0)
    _change(show, lambda p: setattr(p.track_by_id("guest"), "media", media))
    [conflict] = _restore(show, record)["conflicts"]
    assert conflict["code"] == "track_missing"
    assert conflict["message"] == "Track guest is no longer in the project."
    assert conflict["track_id"] == "guest"
    assert _spans(show, "guest") == []


@pytest.mark.parametrize("by", [0.0, 40.0])
def test_a_split_speaker_on_the_others_lane_stays_themselves(tmp_path: Path, by: float) -> None:
    project = _split(_recording(tmp_path))
    project.edit_decisions = [_waiting(ANA, 14.0, 15.0)]
    approve_edits(project, ["cut"], defaults=DEFAULTS)
    record = project.editorial.edit_log[-1].id
    moves = [
        {"clip_id": c.id, "track_id": ANA, "timeline_start": c.timeline_start + by}
        for c in project.clips
        if c.track_id == BEN
    ]
    move_clips(project, moves, defaults=DEFAULTS)
    forget_track(project, BEN, kept=follow_dragged_clips(project, BEN))
    project.tracks = [t for t in project.tracks if t.id != BEN]
    plans, conflicts = plan_restores(project, [record], defaults=DEFAULTS)
    if by:
        assert [c.code for c in conflicts] == ["seam_misaligned"]
        return
    assert not conflicts
    apply_restores(project, plans, defaults=DEFAULTS)
    bens = [c for c in project.clips if c.source_id is not None]
    assert sum(c.source_end - c.source_start for c in bens) == pytest.approx(SECONDS)


@pytest.mark.parametrize("first_covered", [False, True])
def test_mutes_that_overlap_stay_together(show: Show, first_covered: bool) -> None:
    """One that can't be placed still mutes its part, so the other may not open it."""
    records = [
        _mute(show, "s1", "guest", 10.0, 11.0),
        _mute(show, "s2", "guest", 10.5, 12.0),
    ]
    _mute_range(show, "guest", *((9.5, 10.2) if first_covered else (11.5, 12.5)))
    _move_guest(show)
    _remove_guest(show)

    def muted() -> list[tuple[float, float]]:
        [clip] = [c for c in _project(show).clips if c.track_id == "extra"]
        return [(m.start_s, m.end_s) for m in clip.mute_regions]

    before = muted()
    assert [_restore(show, record)["status"] for record in records] == ["conflict", "conflict"]
    assert muted() == before


def test_a_mute_of_two_people_is_refused_when_one_has_another_on_top(show: Show) -> None:
    record = _mute_range(show, "host", 10.2, 10.8, "guest")
    _move_guest(show)
    _mute_range(show, "extra", 10.5, 11.2)
    _remove_guest(show)
    assert _restore(show, record)["status"] == "conflict"
    assert _muted(show, next(c.id for c in _project(show).clips if c.track_id == "host"))


@pytest.mark.parametrize(("by", "status"), [(0.0, "restored"), (150.0, "conflict")])
def test_a_cut_comes_back_on_a_track_that_was_cut_too(show: Show, by: float, status: str) -> None:
    record = _cut(show, 12.0, 17.0)
    for clip in _guest_clips(show):
        _move(show, clip, "host", by=by)
    _remove_guest(show)
    before = _spans(show, "host", until=500.0)
    assert _restore(show, record)["status"] == status
    if status == "conflict":
        assert _spans(show, "host", until=500.0) == before
    else:
        whole = [(0.0, 0.0, 12.0), (12.0, 12.0, 17.0), (17.0, 17.0, 30.0)]
        assert _spans(show, "host") == sorted(whole * 2)


def test_a_cut_whose_sides_were_trimmed_since_is_refused(show: Show) -> None:
    record = _cut(show, 12.0, 17.0)
    _gap(show, 11.5, 12.5)
    _move_guest(show)
    _remove_guest(show)
    before = _spans(show, "host")
    assert _restore(show, record)["status"] == "conflict"
    assert _spans(show, "host") == before


def test_a_copy_that_went_elsewhere_is_not_where_the_cut_was(show: Show) -> None:
    record = _cut(show, 12.0, 17.0)
    show.send("DuplicateSegment", {"source_start": 10.0, "source_end": 20.0, "insert_at": 70.0})
    for clip in _guest_clips(show)[-2:]:
        _move(show, clip, "extra")
    copied = _audio(show, "extra")
    _remove_guest(show)
    assert _restore(show, record)["status"] == "restored"
    assert _spans(show, "host")[:3] == [(0.0, 0.0, 12.0), (12.0, 12.0, 17.0), (17.0, 17.0, 30.0)]
    assert _audio(show, "extra") == pytest.approx(copied)


@pytest.mark.parametrize("all_of_it", [True, False])
def test_a_cut_through_a_second_take_never_leaves_a_hole(show: Show, all_of_it: bool) -> None:
    show.send("SplitAtTime", {"at_time": 14.0, "track_ids": ["guest"]})

    def another_take(project: EpisodeProject) -> None:
        take = SourceRecording(id="take1", path="raw/take1.wav", duration_sec=60.0)
        project.sources.append(take)
        for clip in project.clips:
            if clip.track_id == "guest" and clip.source_start == 14.0:
                clip.source_id = "take1"

    _change(show, another_take)
    record = _cut(show, 12.0, 17.0)
    clips = _guest_clips(show)
    for clip in clips if all_of_it else clips[-1:]:
        _move(show, clip, "extra")
    _remove_guest(show)
    result = _restore(show, record)
    if all_of_it:
        assert result["status"] == "restored"
        assert _audio(show, "extra") == pytest.approx(30.0)
    else:
        assert result["status"] == "conflict"


@pytest.mark.parametrize("lane", [ANA, BEN])
def test_a_cut_of_a_split_speaker_comes_back(tmp_path: Path, lane: str) -> None:
    """Both speakers play one file, so the cut has the same edges on each lane."""
    project = _split(_recording(tmp_path))
    project.tracks.append(Track(id="extra", label="Extra", role=TrackRole.DIALOGUE))
    before = [(c.source_start, c.source_end) for c in project.clips if c.track_id == lane]
    project.edit_decisions = [_waiting(ANA, 14.0, 15.0)]
    approve_edits(project, ["cut"], defaults=DEFAULTS)
    record = project.editorial.edit_log[-1].id
    moves = [
        {"clip_id": c.id, "track_id": "extra", "timeline_start": c.timeline_start}
        for c in project.clips
        if c.track_id == lane
    ]
    move_clips(project, moves, defaults=DEFAULTS)
    name = next(t.speaker for t in project.tracks if t.id == lane)
    forget_track(project, lane, kept=follow_dragged_clips(project, lane))
    project.tracks = [t for t in project.tracks if t.id != lane]
    plans, conflicts = plan_restores(project, [record], defaults=DEFAULTS)
    assert not conflicts
    apply_restores(project, plans, defaults=DEFAULTS)
    there = [c for c in project.clips if c.track_id == "extra"]
    assert sum(c.source_end - c.source_start for c in there) == pytest.approx(
        sum(end - start for start, end in before)
    )
    assert next(t.speaker for t in project.tracks if t.id == "extra") == name


def test_a_mute_waits_for_the_cut_that_took_its_clip(show: Show) -> None:
    mute = _mute(show, "s1", "guest", 12.2, 12.8)
    cut = _cut(show, 12.0, 17.0)
    _move_guest(show)
    _remove_guest(show)
    assert _restore(show, mute)["conflicts"][0]["blocked_by"] == [cut]
    assert _restore(show, cut)["status"] == "restored"
    assert any(c.mute_regions for c in _project(show).clips)
    assert _restore(show, mute)["status"] == "restored"
    assert not any(c.mute_regions for c in _project(show).clips)


def test_a_mute_under_one_that_only_history_takes_back_is_refused(show: Show) -> None:
    record = _mute(show, "s1", "guest", 10.2, 10.8)
    _mute_range(show, "guest", 10.5, 11.2)
    _move_guest(show)
    _remove_guest(show)
    [clip] = [c for c in _project(show).clips if c.track_id == "extra"]
    before = clip.model_dump()["mute_regions"]
    assert _restore(show, record)["status"] == "conflict"
    [clip] = [c for c in _project(show).clips if c.track_id == "extra"]
    assert clip.model_dump()["mute_regions"] == before


def test_a_split_is_joined_where_its_halves_went(show: Show) -> None:
    show.send("SplitAtTime", {"at_time": 12.0, "track_ids": ["guest"]})
    record = _project(show).editorial.edit_log[-1].id
    for clip in _guest_clips(show):
        _move(show, clip, "extra")
    _remove_guest(show)
    result = _restore(show, record)
    assert result["status"] == "restored", result["conflicts"]
    assert _spans(show, "extra") == [(0.0, 0.0, 30.0)]


@pytest.mark.parametrize("named", [None, "Maria"])
def test_the_person_keeps_their_name_on_a_track_without_one(show: Show, named: str | None) -> None:
    show.send("SetTrackMeta", {"track_id": "guest", "speaker": "Benjamin"})
    if named:
        show.send("SetTrackMeta", {"track_id": "extra", "speaker": named})
    _move(show, _guest_clips(show)[0], "extra")
    _remove_guest(show)
    track = _project(show).track_by_id("extra")
    assert track is not None and track.speaker == (named or "Benjamin")


def test_a_track_with_a_voice_of_its_own_keeps_its_name(show: Show, tmp_path: Path) -> None:
    show.send("SetTrackMeta", {"track_id": "guest", "speaker": "Benjamin"})
    _move(show, _guest_clips(show)[0], "host", by=200.0)
    _remove_guest(show)
    track = _project(show).track_by_id("host")
    assert track is not None and track.speaker != "Benjamin"


def test_a_late_recording_leaves_both_parts_of_a_track_alone(show: Show) -> None:
    """A track can have its own part in a cut, and that of a removed track whose clips it has."""

    def seam(track_id: str, source_id: str | None) -> TrackSeam:
        edge = SourceEdge(source_id=source_id, sec=12.0)
        times = {"source_start": 12.0, "source_end": 13.0, "timeline_start": 0.0}
        piece = Clip(id="cut away", track_id=track_id, source_id=source_id, **times)
        return TrackSeam(track_id=track_id, pre=edge, removed=[piece])

    project = _project(show)
    both = [seam("host", None), seam("host", "src_guest")]
    project.editorial.edit_log = [
        AppliedEditRecord(
            id="cut",
            applied_at="2026-01-01T00:00:00+00:00",
            operation="ripple_delete",
            track_ids=["host"],
            inverse=ReinsertClips(duration_sec=1.0, tracks=both),
        )
    ]
    log_seams(project, "late", {"cut": ([seam("late", None)], [])})
    [record] = project.editorial.edit_log
    assert isinstance(record.inverse, ReinsertClips)
    assert record.inverse.tracks == [*both, seam("late", None)]

"""Removing a track takes its waiting suggestions along and leaves earlier cuts restorable."""

from __future__ import annotations

import pytest

from hold_support import hold, host
from late_view import Show
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.audio_replacement import replace_track_audio
from podcast_mcp.edits.edit_log import RestoreConflict, apply_restores, plan_restore, plan_restores
from podcast_mcp.edits.handed_words import hand_words_on
from podcast_mcp.edits.range_edits import edit_selected_range
from podcast_mcp.edits.range_target import build_range_target
from podcast_mcp.edits.timeline_ops import move_clips
from podcast_mcp.edits.track_removal import forget_track
from podcast_mcp.engines.clips_ops import pin_clip_source_id
from podcast_mcp.engines.transcript_sync import all_words, archive_unplayed_words, set_all_words
from podcast_mcp.export.transcript import timeline_word_runs
from podcast_mcp.models import (
    AppliedEditRecord,
    ChapterMarker,
    EditDecision,
    EditDecisionType,
    EditMode,
    EpisodeProject,
    MediaAsset,
    ReinsertClips,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.models.editorial import (
    CommandProposal,
    CutIntent,
    CutSpeech,
    CutSpeechTrack,
    RangeInterval,
    SourceEdge,
    TrackSeam,
    UnmuteSource,
)
from podcast_mcp.models.pending_ops import DuckingProposal
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.document import EditService, EpisodeService, HistoryService
from podcast_mcp.services.document_sync import DocumentSyncService
from ripple_restore_helpers import build, cut, workspace
from test_speaker_split_restore import _split
from test_speaker_split_restore import project as room

pytestmark = pytest.mark.agent_review_required

__all__ = ["room"]


@pytest.fixture(autouse=True)
def dispatcher_grant():
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def _waiting(kind: EditDecisionType, *tracks: str, **fields: object) -> EditDecision:
    return EditDecision(
        id=kind.value,
        track_id=tracks[0],
        track_ids=list(tracks),
        type=kind,
        start=1.0,
        end=2.0,
        applied=False,
        review_required=True,
        **fields,
    )


def _cut_everybody(project: EpisodeProject, start: float, end: float) -> None:
    target = build_range_target(project, [RangeInterval(start=start, end=end)], ["host", "guest"])
    edit_selected_range(
        project,
        [target],
        "cut",
        mode=EditMode.RIPPLE,
        propose=False,
        reason="host:range",
        action_id=f"cut-{start}-{end}",
        boundary_intent=CutIntent.HUMAN_BOUNDARIES,
        defaults=load_defaults(),
    )


def _drop(project: EpisodeProject, track_id: str) -> None:
    forget_track(project, track_id)
    project.tracks = [t for t in project.tracks if t.id != track_id]
    project.clips = [c for c in project.clips if c.track_id != track_id]


def _host_sound(project: EpisodeProject) -> list[list[float]]:
    """What the host plays, as ``[from, to, at]`` with clips that run on joined."""
    runs: list[list[float]] = []
    for clip in sorted(project.clips, key=lambda c: c.timeline_start):
        if clip.track_id != "host":
            continue
        if runs and clip.source_start == pytest.approx(runs[-1][1]):
            assert clip.timeline_start == pytest.approx(runs[-1][2] + runs[-1][1] - runs[-1][0])
            runs[-1][1] = clip.source_end
        else:
            runs.append([clip.source_start, clip.source_end, clip.timeline_start])
    return runs


@pytest.mark.parametrize("pad_mode", ["silence", "room_tone"])
@pytest.mark.parametrize("gap", [None, 0.3], ids=["closed", "padded"])
def test_a_cut_restores_after_another_track_is_removed(tmp_path, monkeypatch, gap, pad_mode):
    project = build(tmp_path)
    project.edit_decisions.append(cut("x", 1.0, 1.9, gap=gap))
    ws = workspace(project, monkeypatch, tmp_path, pad_mode=pad_mode)
    edits = EditService(ws)
    assert edits.approve(["x"]) == 1
    [record] = ws.project.editorial.edit_log
    assert set(record.track_ids) == {"host", "guest"}

    EpisodeService(ws).remove_track("guest")

    assert edits.list_applied_edits()["records"][0]["restore"]["state"] == "ready"
    assert edits.revert_applied([record.id])["status"] == "restored"
    assert _host_sound(ws.project) == [pytest.approx([0.0, 12.0, 0.0])]
    assert ws.project.timeline.duration_sec == pytest.approx(12.0)
    assert [c.title for c in ws.project.editorial.chapters] == ["intro", "inside", "later"]
    assert [w.text for w in ws.project.transcripts[0].words][:3] == ["alpha", "um", "beta"]


def _applied(record_id: str, inverse: ReinsertClips | UnmuteSource) -> AppliedEditRecord:
    return AppliedEditRecord(
        id=record_id,
        applied_at="2026-01-01T00:00:00+00:00",
        operation="approve_edits",
        track_ids=["host", "guest"],
        inverse=inverse,
    )


def test_a_cut_that_took_nothing_from_the_tracks_left_stays_blocked(tmp_path):
    project = build(tmp_path)
    guest = next(c for c in project.clips if c.track_id == "guest")
    edge = SourceEdge(sec=12.0)
    seams = [
        TrackSeam(track_id="host", pre=edge),
        TrackSeam(track_id="guest", pre=edge, removed=[guest]),
    ]
    record = _applied("end", ReinsertClips(duration_sec=1.0, tracks=seams))
    project.editorial.edit_log = [record]
    forget_track(project, "guest")
    project.tracks = [t for t in project.tracks if t.id != "guest"]
    [kept] = project.editorial.edit_log
    assert kept.track_ids == record.track_ids
    assert isinstance(kept.inverse, ReinsertClips)
    assert [len(seam.removed) for seam in kept.inverse.tracks] == [0, 1]
    refused = plan_restore(project, kept)
    assert isinstance(refused, RestoreConflict)
    assert (refused.code, refused.track_id) == ("track_missing", "guest")


def test_a_mute_of_two_tracks_restores_on_the_one_left(tmp_path):
    project = build(tmp_path)
    spans = [{"track_id": t, "start": 1.0, "end": 2.0} for t in ("host", "guest")]
    project.editorial.edit_log = [_applied("mute", UnmuteSource(spans=spans))]
    forget_track(project, "guest")
    [left] = project.editorial.edit_log
    assert left.track_ids == ["host"]
    assert [s.track_id for s in left.inverse.spans] == ["host"]


def test_a_chapter_goes_home_when_its_audio_plays_twice(tmp_path):
    project = build(tmp_path)
    host, guest = (next(c for c in project.clips if c.track_id == t) for t in ("host", "guest"))
    project.clips = [
        clip.model_copy(update=place | {"id": f"{clip.id}-{n}", "timing": None})
        for clip in (host, guest)
        for n, place in enumerate(
            (
                {"source_start": 0.0, "source_end": 4.0, "timeline_start": 0.0},
                {"source_start": 0.0, "source_end": 12.0, "timeline_start": 4.0},
            )
        )
    ]
    project.timeline.duration_sec = 16.0
    project.editorial.chapters = [ChapterMarker(time=t, title=str(t)) for t in (4.25, 5.7)]
    for start, end in ((0.0, 0.84), (0.0, 1.32), (2.13, 2.88)):
        _cut_everybody(project, start, end)
    _drop(project, "guest")
    defaults = load_defaults()
    for record_id in [r.id for r in reversed(project.editorial.edit_log)]:
        plans, conflicts = plan_restores(project, [record_id], defaults=defaults)
        assert not conflicts
        apply_restores(project, plans, defaults=defaults)
    assert [(c.title, c.time) for c in project.editorial.chapters] == [
        ("4.25", pytest.approx(4.25)),
        ("5.7", pytest.approx(5.7)),
    ]


def test_a_cut_whose_own_pad_was_deleted_stays_refused(tmp_path, monkeypatch):
    project = build(tmp_path)
    project.edit_decisions.append(cut("x", 0.0, 0.9, gap=0.3))
    ws = workspace(project, monkeypatch, tmp_path)
    assert EditService(ws).approve(["x"]) == 1
    [record] = ws.project.editorial.edit_log
    _cut_everybody(ws.project, 0.0, 0.3)
    ws.save()
    EpisodeService(ws).remove_track("guest")
    refused = EditService(ws).revert_applied([record.id])
    assert refused["conflicts"][0]["code"] == "pad_changed"


def test_both_cuts_restore_when_the_later_one_took_the_pad_of_the_first(tmp_path, monkeypatch):
    project = build(tmp_path)
    project.edit_decisions.append(cut("x", 1.0, 1.9, gap=0.3))
    ws = workspace(project, monkeypatch, tmp_path)
    assert EditService(ws).approve(["x"]) == 1
    _cut_everybody(ws.project, 0.8, 1.6)
    ws.save()
    EpisodeService(ws).remove_track("guest")
    for record in reversed(list(ws.project.editorial.edit_log)):
        assert EditService(ws).revert_applied([record.id])["status"] == "restored"
    assert _host_sound(ws.project) == [pytest.approx([0.0, 12.0, 0.0])]


def test_a_chapter_that_sat_on_the_removed_track_comes_back(tmp_path, monkeypatch):
    project = build(tmp_path)
    host = next(c for c in project.clips if c.track_id == "host")
    before = host.model_copy(update={"id": "host-1", "source_end": 1.5})
    after = host.model_copy(update={"source_start": 2.25, "timeline_start": 2.25})
    project.clips = [before, after, next(c for c in project.clips if c.track_id == "guest")]
    project.editorial.chapters = [ChapterMarker(time=t, title=str(t)) for t in (2.1, 4.6)]
    ws = workspace(project, monkeypatch, tmp_path)
    _cut_everybody(ws.project, 2.3, 4.5)  # the chapters now share a second, so the first goes
    _cut_everybody(ws.project, 1.7, 2.2)  # takes the guest's audio alone, where that chapter sat
    ws.save()
    [first, second] = [record.id for record in ws.project.editorial.edit_log]
    EpisodeService(ws).remove_track("guest")
    assert EditService(ws).revert_applied([first])["status"] == "restored"
    assert [c.title for c in ws.project.editorial.chapters] == ["2.1", "4.6"]
    refused = EditService(ws).revert_applied([second])
    assert refused["conflicts"][0]["code"] == "track_missing"


def test_only_what_is_about_the_removed_track_leaves_the_queue(tmp_path, monkeypatch):
    project = build(tmp_path)
    peer = CutSpeech(
        spans=[RangeInterval(start=1.0, end=1.9)],
        tracks=[CutSpeechTrack(track_id="guest", speaker="Guest")],
    )
    project.edit_decisions = [
        cut("guest", 3.0, 3.5).model_copy(update={"track_id": "guest"}),
        cut("host", 1.0, 1.9).model_copy(update={"cut_speech": peer}),
    ]
    ws = workspace(project, monkeypatch, tmp_path)
    EpisodeService(ws).remove_track("guest")
    [left] = ws.project.edit_decisions
    assert (left.id, left.cut_speech) == ("host", None)
    assert EditService(ws).approve(["host"]) == 1

    HistoryService(ws).undo()
    HistoryService(ws).undo()
    assert [e.id for e in ws.project.edit_decisions] == ["guest", "host"]


def test_a_suggested_range_goes_on_with_the_tracks_left(tmp_path, monkeypatch):
    project = build(tmp_path)
    target = build_range_target(project, [RangeInterval(start=6.0, end=7.0)], ["host", "guest"])
    edit_selected_range(
        project,
        [target],
        "cut",
        mode=EditMode.RIPPLE,
        propose=True,
        reason="host:range",
        action_id="range",
        defaults=load_defaults(),
    )
    ws = workspace(project, monkeypatch, tmp_path)
    [waiting] = ws.project.edit_decisions
    EpisodeService(ws).remove_track("guest")
    assert EditService(ws).approve([waiting.id], allow_exact=True) == 1
    assert ws.project.timeline.duration_sec == pytest.approx(11.0)


def _held(command_type: str, **payload: object) -> EditDecision:
    return EditDecision(
        id=command_type,
        type=EditDecisionType.COMMAND,
        start=0.0,
        end=0.0,
        applied=False,
        review_required=True,
        command_proposal=CommandProposal(
            command_type=command_type,
            payload=payload,
            proposed_command_id=command_type,
            base_head_id="b",
            summary="s",
        ),
    )


@pytest.mark.parametrize(
    "payload",
    [
        {"track_id": "guest"},
        {"from_lane": "guest", "to_lane": "host"},
        {"track_ids": ["host"], "dialogue_track_ids": ["host", "guest"]},
        {"clip_id": "guest"},  # the clip has the track's name in these fixtures
        {"targets": [{"track_ids": ["host", "guest"]}]},
    ],
)
def test_a_held_command_that_acts_on_the_track_leaves_with_it(tmp_path, payload):
    project = build(tmp_path)
    project.edit_decisions = [_held("Anything", **payload)]
    forget_track(project, "guest")
    assert project.edit_decisions == []


def test_other_held_commands_stay(tmp_path):
    project = build(tmp_path)
    held = [
        _held("SetTrackMeta", track_id="host", label="guest"),
        _held("RemoveTrack", track_id="guest"),  # the approval that removes it settles this one
        _held("AddTrack", track_id="guest"),  # the track to add
    ]
    project.edit_decisions = list(held)
    forget_track(project, "guest")
    assert project.edit_decisions == held


def test_operations_on_several_tracks_keep_the_ones_left(tmp_path):
    project = build(tmp_path)
    project.edit_decisions = [
        _waiting(EditDecisionType.SPLIT, "guest", "host"),
        _waiting(
            EditDecisionType.APPLY_DUCKING,
            "music",
            ducking_proposal=DuckingProposal(
                track_ids=["music"], dialogue_track_ids=["host", "guest"]
            ),
        ),
    ]
    forget_track(project, "guest")
    split, ducking = project.edit_decisions
    assert (split.track_id, split.track_ids) == ("host", ["host"])
    assert ducking.ducking_proposal.track_ids == ["music"]
    assert ducking.ducking_proposal.dialogue_track_ids == ["host"]

    forget_track(project, "host")  # nobody left to duck under
    assert project.edit_decisions == []


def test_approving_the_removal_with_other_items_reports_only_what_ran(tmp_path, monkeypatch):
    project = build(tmp_path)
    ws = workspace(project, monkeypatch, tmp_path)
    svc = DocumentSyncService(ws)
    removal = hold(svc, "RemoveTrack", track_id="guest")
    mute = hold(svc, "SetTrackMute", track_id="guest", muted=True)
    add = hold(svc, "AddTrack", track_id="guest", label="Guest take 2", role="dialogue")
    ws.project.edit_decisions += [
        cut("guest-cut", 3.0, 3.5).model_copy(update={"track_id": "guest"}),
        cut("host-cut", 1.0, 1.9),
    ]
    ws.save()
    ids = [removal, mute, add, "guest-cut", "host-cut"]
    result = host(svc, "ApproveEdits", ids=ids, hold_blocked=True)
    assert set(result["approved_ids"]) == {removal, add, "host-cut"}
    assert (result["count"], result["held"]) == (3, [])
    assert mute not in {e.id for e in ws.project.edit_decisions}
    assert [t.id for t in ws.project.tracks] == ["host", "guest"]


def test_cuts_that_an_earlier_item_applied_count_as_approved(tmp_path, monkeypatch):
    project = build(tmp_path)
    ws = workspace(project, monkeypatch, tmp_path)
    svc = DocumentSyncService(ws)
    auto = hold(svc, "ApplyAutoEdits")
    ws.project.edit_decisions.append(cut("host-cut", 3.0, 3.5))
    ws.save()
    result = host(svc, "ApproveEdits", ids=[auto, "host-cut"], hold_blocked=True)
    assert set(result["approved_ids"]) == {auto, "host-cut"}


def _talking(minimal_project) -> Show:
    """Host says a word in each of three clips; ``extra`` is an empty lane."""
    show = Show(minimal_project)
    show.send("AddTrack", {"track_id": "extra", "label": "Extra", "role": "dialogue"})
    said = [("one", 2.0), ("two", 8.0), ("cee", 62.0), ("eee", 102.0)]

    def talk(project: EpisodeProject) -> None:
        words = [TranscriptWord(text=text, start=at, end=at + 0.4) for text, at in said]
        project.transcripts = [Transcript(track_id="host", words=words)]

    show.sync.ws.mutate("before talk", "after talk", talk)
    return show


def _drag(show: Show, clip_id: str, lane: str) -> None:
    clip = next(clip for clip in show.sync.ws.project.clips if clip.id == clip_id)
    move = {"clip_id": clip_id, "timeline_start": clip.timeline_start, "track_id": lane}
    show.send("MoveClips", {"clips": [move]})


def _heard(project: EpisodeProject) -> list[tuple[str, str]]:
    return [(lane, word.text) for lane, words in timeline_word_runs(project) for word in words]


@pytest.mark.parametrize("gone", ["removed", "given another recording"])
@pytest.mark.parametrize(
    "lanes",
    [{"d": "extra"}, {"c": "extra"}, {"d": "guest", "c": "extra"}, {"d": "extra", "c": "extra"}],
)
def test_dragged_clips_keep_their_words_without_their_old_lane(
    minimal_project, lanes: dict[str, str], gone: str
) -> None:
    show = _talking(minimal_project)
    for clip_id, lane in lanes.items():
        _drag(show, clip_id, lane)
    before = _heard(show.sync.ws.project)
    if gone == "removed":
        show.send("RemoveTrack", {"track_id": "host"})
    else:
        other = MediaAsset(path="raw/other.wav", duration_sec=30.0)

        def replace(project: EpisodeProject) -> None:
            project.transcripts[0].archived_words = []
            replace_track_audio(project, project.track_by_id("host"), other)
            project.transcripts = [t for t in project.transcripts if t.track_id != "host"]

        show.sync.ws.mutate("before replace", "after replace", replace)
    project = show.sync.ws.project
    said = {"d": ["one", "two"], "c": ["cee"], "e": ["eee"]}
    expected = [
        (lane, text)
        for clip_id, lane in sorted(lanes.items(), reverse=True)
        for text in said[clip_id]
    ]
    assert _heard(project) == expected
    assert [pair[1] for pair in before if pair[1] in {text for _, text in expected}] == [
        text for _, text in expected
    ]
    kept = {(t.track_id, word.text) for t in project.transcripts for word in t.words}
    assert kept == set(expected)


def _replace(show: Show, path: str, sec: float) -> None:
    def replace(project: EpisodeProject) -> None:
        host = project.track_by_id("host")
        assert host is not None
        replace_track_audio(project, host, MediaAsset(path=path, duration_sec=sec))

    show.sync.ws.mutate("before replace", "after replace", replace)


def test_a_handed_clip_dragged_on_says_its_words_once(minimal_project) -> None:
    show = _talking(minimal_project)
    show.send("AddTrack", {"track_id": "third", "label": "Third", "role": "dialogue"})
    _drag(show, "d", "guest")
    _drag(show, "c", "extra")
    show.send("RemoveTrack", {"track_id": "host"})
    _drag(show, "c", "third")
    assert [text for _, text in _heard(show.sync.ws.project)] == ["one", "two", "cee"]


def test_a_corrected_word_goes_along_with_its_clip(minimal_project) -> None:
    show = _talking(minimal_project)
    show.send("AddTrack", {"track_id": "third", "label": "Third", "role": "dialogue"})
    _drag(show, "c", "extra")
    _drag(show, "d", "guest")
    show.send("RemoveTrack", {"track_id": "host"})
    for transcript in show.sync.ws.project.transcripts:
        if transcript.track_id == "guest":
            transcript.words[0].text = "Wazzu"
    _drag(show, "d", "third")
    project = show.sync.ws.project
    assert _heard(project) == [("third", "Wazzu"), ("third", "two"), ("extra", "cee")]
    assert [w.text for t in project.transcripts for w in t.words] == ["cee", "Wazzu", "two"]


def _handed(minimal_project) -> Show:
    """One and two are heard on guest, cee on extra, and host, where they were said, is gone."""
    show = _talking(minimal_project)
    show.send("AddTrack", {"track_id": "third", "label": "Third", "role": "dialogue"})
    _drag(show, "c", "extra")
    _drag(show, "d", "guest")
    show.send("RemoveTrack", {"track_id": "host"})
    return show


def _touch_up(show: Show, lane: str, text: str) -> None:
    """Correct and mute a word where it's heard."""

    def touch_up(project: EpisodeProject) -> None:
        said = next(t for t in project.transcripts if t.track_id == lane)
        word = next(word for word in said.words if word.text == text)
        word.text, word.ignored = f"{text}!", True

    show.sync.ws.mutate("before touch up", "after touch up", touch_up)


def _touched(show: Show) -> set[tuple[str, str]]:
    project = show.sync.ws.project
    words = [(t.track_id, w) for t in project.transcripts for w in t.words]
    assert sorted(w.text.strip("!") for _, w in words) == ["cee", "one", "two"]
    assert all(w.ignored == w.text.endswith("!") for _, w in words)
    return {(lane, w.text) for lane, w in words if w.ignored}


def test_a_touched_up_word_replaces_the_copy_where_its_clip_goes(minimal_project) -> None:
    show = _handed(minimal_project)
    _touch_up(show, "extra", "cee")
    _drag(show, "c", "guest")
    assert _touched(show) == {("guest", "cee!")}
    _drag(show, "d", "third")
    _touch_up(show, "third", "one")
    _drag(show, "d", "guest")
    assert _touched(show) == {("guest", "cee!"), ("guest", "one!")}


@pytest.mark.parametrize("lanes", [{"c": "third", "d": "third"}, {"c": "guest", "d": "extra"}])
def test_touched_up_words_go_along_when_clips_move_together(
    minimal_project, lanes: dict[str, str]
) -> None:
    show = _handed(minimal_project)
    _touch_up(show, "extra", "cee")
    _touch_up(show, "guest", "one")
    at = {clip.id: clip.timeline_start for clip in show.sync.ws.project.clips}
    moves = [{"clip_id": c, "timeline_start": at[c], "track_id": t} for c, t in lanes.items()]
    show.send("MoveClips", {"clips": moves})
    assert _touched(show) == {(lanes["c"], "cee!"), (lanes["d"], "one!")}


@pytest.mark.parametrize("swap", [False, True])
def test_two_copies_that_move_together_keep_their_own_words(minimal_project, swap: bool) -> None:
    show = _handed(minimal_project)
    show.send("AddTrack", {"track_id": "fourth", "label": "Fourth", "role": "dialogue"})
    show.send("DuplicateSegment", {"source_start": 60.0, "source_end": 65.0, "insert_at": 130.0})
    clips = show.sync.ws.project.clips
    copy = next(clip for clip in clips if clip.track_id == "extra" and clip.id != "c")
    _drag(show, copy.id, "third")
    _touch_up(show, "extra", "cee")
    at = {clip.id: clip.timeline_start for clip in show.sync.ws.project.clips}
    lanes = {"c": "third", copy.id: "extra" if swap else "fourth"}
    moves = [{"clip_id": c, "timeline_start": at[c], "track_id": t} for c, t in lanes.items()]
    show.send("MoveClips", {"clips": moves})
    said = {t.track_id: [w.text for w in t.words] for t in show.sync.ws.project.transcripts}
    assert said["third"] == ["cee!"]
    assert said[lanes[copy.id]] == ["cee"]


def test_a_trimmed_word_survives_another_speakers_clip_on_its_lane(room) -> None:
    _split(room)
    for lane in ("extra", "third"):
        room.tracks.append(Track(id=lane, label=lane, role=TrackRole.DIALOGUE))
    ids = {clip.track_id: clip.id for clip in room.clips}

    def drag(clip_id: str, lane: str, at: float) -> None:
        move = {"clip_id": clip_id, "track_id": lane, "timeline_start": at}
        move_clips(room, [move], defaults=load_defaults())

    for lane, to in {"room": "extra", "room_ben": "third"}.items():
        drag(ids[lane], to, 0.0)
        handed = hand_words_on(room, lane)
        forget_track(room, lane)
        room.tracks = [track for track in room.tracks if track.id != lane]
        room.transcripts = [t for t in room.transcripts if t.track_id != lane]
        archive_unplayed_words(room, handed)
    ann = next(t for t in room.transcripts if t.track_id == "extra")
    set_all_words(ann, [(word, word.text == "ate") for word in ann.words if word.text[0] == "a"])
    clip = next(clip for clip in room.clips if clip.id == ids["room"])
    ate = ann.archived_words[0].word
    clip.source_end = ate.start - 0.1
    drag(ids["room_ben"], "extra", 40.0)
    drag(ids["room_ben"], "third", 0.0)
    assert "ate" in [word.text for word, _ in all_words(ann)]


def test_a_handed_clip_keeps_its_words_on_a_music_lane(minimal_project) -> None:
    show = _handed(minimal_project)
    show.send("AddTrack", {"track_id": "bed", "label": "Bed", "role": "music"})
    _drag(show, "c", "bed")
    assert sorted(text for _, text in _heard(show.sync.ws.project)) == ["cee", "one", "two"]


def test_a_clip_keeps_its_words_when_its_recording_comes_back_untranscribed(
    minimal_project,
) -> None:
    show = _talking(minimal_project)
    show.send("AddTrack", {"track_id": "third", "label": "Third", "role": "dialogue"})
    _drag(show, "c", "extra")
    show.send("RemoveTrack", {"track_id": "host"})
    media = MediaAsset(path="raw/host.wav", duration_sec=400.0)
    show.sync.ws.project.tracks.append(
        Track(id="again", label="Again", role=TrackRole.DIALOGUE, media=media)
    )
    _drag(show, "c", "third")
    assert [text for _, text in _heard(show.sync.ws.project)] == ["cee"]


def test_words_are_said_once_after_a_cleaned_copy_and_back(minimal_project) -> None:
    show = _talking(minimal_project)
    _drag(show, "c", "extra")
    said = [("host", "one"), ("host", "two"), ("extra", "cee"), ("host", "eee")]
    for path in ("raw/clean.wav", "raw/host.wav"):
        _replace(show, path, 400.0)
        project = show.sync.ws.project
        assert _heard(project) == said
        assert [w.text for t in project.transcripts for w in t.words].count("cee") == 1


def test_two_split_speakers_on_one_lane_both_keep_their_words(room) -> None:
    _split(room)
    room.tracks.append(Track(id="extra", label="Extra", role=TrackRole.DIALOGUE))
    texts = ["ann", "ate", "ben", "bit"]
    for lane in ("room", "room_ben"):
        clip = next(clip for clip in room.clips if clip.track_id == lane)
        pin_clip_source_id(room, clip)
        clip.track_id = "extra"
    for lane in ("room", "room_ben"):
        handed = hand_words_on(room, lane)
        assert handed == {("extra", room.clips[0].source_id)}
        forget_track(room, lane)
        room.tracks = [track for track in room.tracks if track.id != lane]
        room.transcripts = [t for t in room.transcripts if t.track_id != lane]
    (left,) = room.transcripts
    assert [word.text for word in left.words] == texts


def test_a_track_name_is_one_line(minimal_project) -> None:
    show = Show(minimal_project)
    show.send("SetTrackMeta", {"track_id": "guest", "speaker": " Ann\nMary ", "label": " \t"})
    guest = show.sync.ws.project.track_by_id("guest")
    assert guest is not None
    assert (guest.speaker, guest.label) == ("Ann Mary", "")

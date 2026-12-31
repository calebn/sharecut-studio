"""Cuts and mutes made before a speaker split come back on the lane of whoever is talking (#1449)."""

from __future__ import annotations

from pathlib import Path

import pytest

from edit_wire_helpers import write_wav
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.edit_log import apply_restores, plan_restores
from podcast_mcp.edits.range_edits import edit_selected_range
from podcast_mcp.edits.range_target import build_range_target
from podcast_mcp.edits.speaker_split import (
    LaneSpanMove,
    SplitMediaIdentity,
    move_lane_span,
    split_track_by_speaker,
)
from podcast_mcp.engines.speaker_split import SpeakerAttribution, SpeakerTurn
from podcast_mcp.engines.transcript_sync import words_follow_clips
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.models.editorial import CutIntent, EditMode, RangeInterval
from podcast_mcp.project.invariants import project_invariant_violations
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.document import EditService
from ripple_restore_helpers import build as ripple_project
from ripple_restore_helpers import cut, workspace
from test_timeline_follow import _ripple_cut as ripple_cut

DEFAULTS = load_defaults()
# Ana talks until 4 s, then Ben. Each says two words.
WORDS = [("ann", 1.0), ("ate", 3.5), ("ben", 4.5), ("bit", 8.0)]
LANES = {"room": ["ann", "ate"], "room_ben": ["ben", "bit"]}


@pytest.fixture
def project(tmp_path: Path) -> EpisodeProject:
    write_wav(tmp_path / "raw" / "room.wav", 10.0)
    words = [TranscriptWord(text=text, start=at, end=at + 0.3) for text, at in WORDS]
    made = EpisodeProject.create("split_restore", str(tmp_path))
    made.tracks = [
        Track(
            id="room",
            label="Room",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/room.wav", duration_sec=10.0),
        )
    ]
    made.clips = [
        Clip(id="room", track_id="room", source_start=0.0, source_end=10.0, timeline_start=0.0)
    ]
    made.transcripts = [Transcript(track_id="room", words=words)]
    return made


def _edit(
    project: EpisodeProject, action: str, start: float, end: float, track_id: str = "room"
) -> None:
    edit_selected_range(
        project,
        [build_range_target(project, [RangeInterval(start=start, end=end)], [track_id])],
        action,
        mode=EditMode.RIPPLE,
        propose=False,
        reason="x",
        action_id="",
        boundary_intent=CutIntent.HUMAN_BOUNDARIES,
        defaults=DEFAULTS,
    )


def _split(project: EpisodeProject, track_id: str = "room", end: float = 10.0) -> None:
    track = project.track_by_id(track_id)
    assert track is not None and track.media is not None
    turns = (SpeakerTurn(0.0, 4.0, (0,), 0.9), SpeakerTurn(4.0, end, (1,), 0.9))
    split_track_by_speaker(
        project,
        track_id,
        SpeakerAttribution(2, end, turns, "test", "cluster"),
        media_identity=SplitMediaIdentity.capture(track.media),
        names=["Ana", "Ben"],
    )


def _restore(project: EpisodeProject) -> None:
    ids = [record.id for record in project.editorial.edit_log if record.inverse is not None]
    plans, conflicts = plan_restores(project, ids, defaults=DEFAULTS)
    assert conflicts == []
    apply_restores(project, plans, defaults=DEFAULTS)


def _words(project: EpisodeProject) -> dict[str, list[str]]:
    return {t.track_id: [word.text for word in t.words] for t in project.transcripts}


def _heard(project: EpisodeProject) -> dict[str, list[float]]:
    """The seconds of the recording each lane plays, at the times it plays them."""
    heard: dict[str, list[float]] = {track.id: [] for track in project.tracks}
    for clip in project.clips:
        for tick in range(40):
            at = tick / 4 + 0.1
            if clip.source_start <= at < clip.source_end and not any(
                region.start_s <= at < region.end_s for region in clip.mute_regions
            ):
                assert at - clip.source_start + clip.timeline_start == pytest.approx(at)
                heard[clip.track_id].append(at)
    return {lane: sorted(times) for lane, times in heard.items()}


@pytest.mark.parametrize(
    "edits",
    [
        [("cut", 3.0, 5.0)],
        [("mute", 3.0, 5.0)],
        [("mute", 4.4, 5.0), ("cut", 7.5, 9.0)],
        [("cut", 0.5, 2.0), ("cut", 2.2, 4.0)],
    ],
)
def test_restore_after_a_split_equals_a_split_after_restore(
    project: EpisodeProject, edits: list[tuple[str, float, float]]
) -> None:
    for action, start, end in edits:
        _edit(project, action, start, end)
    _split(project)
    _restore(project)
    assert _words(project) == LANES
    assert _heard(project) == {
        "room": [t / 4 + 0.1 for t in range(16)],
        "room_ben": [t / 4 + 0.1 for t in range(16, 40)],
    }


def test_a_later_mute_without_restore_still_protects_the_other_lane(
    project: EpisodeProject,
) -> None:
    _edit(project, "mute", 5.0, 6.0)
    _edit(project, "mute", 5.5, 6.5)
    first, second = project.editorial.edit_log
    assert second.inverse is None
    _split(project)
    _, [conflict] = plan_restores(project, [first.id], defaults=DEFAULTS)
    assert conflict.code == "overlapped_by_unrestorable_mute"


def test_a_mute_of_the_other_lane_blocks_nothing(project: EpisodeProject) -> None:
    _split(project)
    _edit(project, "mute", 2.0, 2.4)
    _edit(project, "mute", 5.0, 5.5, "room_ben")
    _edit(project, "mute", 1.0, 6.0, "room_ben")
    first, _, last = project.editorial.edit_log
    assert last.inverse is None
    _, conflicts = plan_restores(project, [first.id], defaults=DEFAULTS)
    assert conflicts == []


@pytest.mark.parametrize("muted", [False, True])
def test_another_recording_comes_back_once(project: EpisodeProject, muted: bool) -> None:
    [clip] = project.clips
    project.sources = [SourceRecording(id="ad", path="raw/ad.wav", duration_sec=30.0)]
    project.clips = [
        clip.model_copy(update={"id": "a", "source_end": 5.0}),
        clip.model_copy(
            update={"id": "ad", "source_id": "ad", "source_start": 20.0, "source_end": 21.0}
            | {"timeline_start": 5.0}
        ),
        clip.model_copy(update={"id": "b", "source_start": 6.0, "timeline_start": 6.0}),
    ]
    if muted:
        _edit(project, "mute", 5.2, 5.6)
    _edit(project, "cut", 5.0, 6.0)
    _split(project)
    _restore(project)
    assert not any(c.mute_regions for c in project.clips if c.source_id == "ad")
    assert [(c.track_id, c.timeline_start) for c in project.clips if c.source_id == "ad"] == [
        ("room", 5.0)
    ]
    assert project_invariant_violations(project) == []


@pytest.mark.refine_gate
@pytest.mark.parametrize("together", [True, False])
def test_a_cut_over_the_pad_of_an_earlier_cut_restores(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, together: bool
) -> None:
    project = ripple_project(tmp_path)
    project.edit_decisions = [cut("padded", 2.0, 2.9, gap=0.25)]
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = workspace(project, monkeypatch, tmp_path, pad_mode="room_tone")
        assert EditService(ws).approve(["padded"]) == 1
        ws.mutate("before", "after", lambda p: ripple_cut(p, 1.5, 3.0))
        first, second = [record.id for record in ws.project.editorial.edit_log]
        ws.mutate("before", "after", lambda p: _split(p, "host", 12.0))
        for ids in [[first, second]] if together else [[second], [first]]:
            assert EditService(ws).revert_applied(ids)["status"] == "restored"


def test_a_move_keeps_what_the_other_lane_cannot_play(project: EpisodeProject) -> None:
    """A project split before splits shared their cuts: only the first lane has the cut."""
    _edit(project, "cut", 3.2, 4.0)
    [record] = project.editorial.edit_log
    alone, tracks = record.inverse, list(record.track_ids)
    alone = alone.model_copy(deep=True)
    _split(project)
    record.inverse, record.track_ids = alone, tracks
    move_lane_span(project, LaneSpanMove("room", "room_ben", 3.0, 5.0), defaults=DEFAULTS)
    _restore(project)
    assert _words(project)["room"] == ["ann", "ate"]
    [clip] = [c for c in project.clips if c.track_id == "room" and c.source_start == 3.2]
    assert not any(region.start_s < 4.0 for region in clip.mute_regions)


@pytest.mark.parametrize("action", ["cut", "mute"])
def test_a_span_moved_to_another_lane_comes_back_there(
    project: EpisodeProject, action: str
) -> None:
    _edit(project, action, 3.0, 5.0)
    _split(project)
    move_lane_span(project, LaneSpanMove("room", "room_ben", 3.4, 4.0), defaults=DEFAULTS)
    _restore(project)
    assert _words(project) == {"room": ["ann"], "room_ben": ["ate", "ben", "bit"]}
    heard = _heard(project)
    assert max(heard["room"]) == 3.35
    assert min(heard["room_ben"]) == 3.6


def test_a_dragged_edge_brings_a_cut_word_back_on_its_own_lane(project: EpisodeProject) -> None:
    _edit(project, "cut", 7.5, 10.0)
    _split(project)
    assert _words(project) == {"room": ["ann", "ate"], "room_ben": ["ben"]}
    for lane, expected in LANES.items():
        [clip] = [clip for clip in project.clips if clip.track_id == lane]
        with words_follow_clips(project, {lane}):
            clip.source_end = 10.0
        assert _words(project)[lane] == expected

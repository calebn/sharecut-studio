"""Giving a line of a speaker split to another lane changes who says it, and nothing you hear."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest

from pause_policy_public_helpers import RATE, room, voice, write_wav
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.comments import add_comment
from podcast_mcp.edits.cut_application import approve_edits
from podcast_mcp.edits.edit_log import apply_restores, plan_restores
from podcast_mcp.edits.lane_ranges import move_lane_range
from podcast_mcp.edits.range_edits import edit_selected_range
from podcast_mcp.edits.range_target import build_range_target, range_is_current
from podcast_mcp.edits.speaker_split import (
    LaneSpanMove,
    SplitMediaIdentity,
    move_lane_span,
    split_track_by_speaker,
)
from podcast_mcp.edits.timeline_ops import move_clips, split_clips_at
from podcast_mcp.engines.mute_regions import mute_regions_overlapping
from podcast_mcp.engines.speaker_split import SpeakerAttribution, SpeakerTurn
from podcast_mcp.engines.timeline_render import render_track_from_timeline
from podcast_mcp.engines.transcript_sync import words_follow_clips
from podcast_mcp.engines.ungated_audio import load_mono_full
from podcast_mcp.models import (
    AutomationEnvelope,
    AutomationPoint,
    Clip,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    save_project,
)
from podcast_mcp.models.editorial import CutIntent, EditMode, RangeInterval
from podcast_mcp.project.invariants import project_invariant_violations
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import HistoryService
from podcast_mcp.services.media.speaker import SpeakerService
from podcast_mcp.util.coded_error import CodedValueError

DEFAULTS = load_defaults()
SECONDS = 12.0
ANA, BEN = "room", "room_ben"
# Ana says one word a second until 4 s and after 8 s, Ben in between: "w4" starts at 4.2 s.
LINE = (4.1, 7.9)
QUIET_DB = -60.0


@pytest.fixture
def episode(tmp_path: Path) -> EpisodeProject:
    audio = room(SECONDS)
    words = [
        TranscriptWord(text=f"w{second}", start=second + 0.2, end=second + 0.8)
        for second in range(int(SECONDS))
    ]
    for word in words:
        voice(audio, word.start, word.end)
    write_wav(tmp_path / "raw" / "room.wav", audio)
    project = EpisodeProject.create("split lane lines", str(tmp_path))
    media = MediaAsset(path="raw/room.wav", duration_sec=SECONDS, sample_rate=RATE, channels=1)
    project.tracks = [Track(id=ANA, label="Room", role=TrackRole.DIALOGUE, media=media)]
    project.clips = [
        Clip(id=ANA, track_id=ANA, source_start=0.0, source_end=SECONDS, timeline_start=0.0)
    ]
    project.timeline.duration_sec = SECONDS
    project.transcripts = [Transcript(track_id=ANA, words=words)]
    return project


def _split(project: EpisodeProject) -> EpisodeProject:
    media = project.tracks[0].media
    assert media is not None
    turns = [(0.0, 4.0, 0), (4.0, 8.0, 1), (8.0, SECONDS, 0)]
    split_track_by_speaker(
        project,
        ANA,
        SpeakerAttribution(
            2, SECONDS, tuple(SpeakerTurn(a, b, (who,), 0.9) for a, b, who in turns), "t", "cluster"
        ),
        media_identity=SplitMediaIdentity.capture(media),
        names=["Ana", "Ben"],
    )
    return project


def _edit(
    project: EpisodeProject,
    action: Any,
    start: float,
    end: float,
    tracks: list[str],
    mode: EditMode = EditMode.RIPPLE,
    propose: bool = False,
) -> None:
    edit_selected_range(
        project,
        [build_range_target(project, [RangeInterval(start=start, end=end)], tracks)],
        action,
        mode=mode,
        propose=propose,
        reason="x",
        action_id="",
        boundary_intent=CutIntent.HUMAN_BOUNDARIES,
        defaults=DEFAULTS,
    )


def _move(project: EpisodeProject, source: str, target: str, span: tuple[float, float]) -> None:
    move_lane_span(project, LaneSpanMove(source, target, *span), defaults=DEFAULTS)


def _lanes(project: EpisodeProject) -> dict[str, np.ndarray]:
    found: dict[str, np.ndarray] = {}
    for track in project.tracks:
        out = project.workspace_path() / f"{track.id}.out.wav"
        render_track_from_timeline(project, track, out, DEFAULTS)
        found[track.id] = load_mono_full(out, sample_rate=RATE)
    return found


def _db(audio: np.ndarray, start: float, end: float) -> float:
    part = audio[round(start * RATE) : round(end * RATE)]
    return float(20 * np.log10(np.sqrt(np.mean(part**2)) + 1e-9))


def _mix(project: EpisodeProject) -> np.ndarray:
    lanes = _lanes(project).values()
    return np.sum([lane[: min(map(len, lanes))] for lane in lanes], axis=0)


def _same_sound(before: np.ndarray, after: np.ndarray) -> None:
    """The loudness of every 20 ms is the same, but for what is too soft to hear."""
    size = RATE // 50
    levels = [
        np.sqrt(np.mean(mix[: len(mix) // size * size].reshape(-1, size) ** 2, axis=1))
        for mix in (before, after)
    ]
    assert len(levels[0]) == len(levels[1])
    assert np.max(np.abs(levels[0] - levels[1])) < 0.004


def _state(project: EpisodeProject) -> dict[str, Any]:
    clips = sorted(project.clips, key=lambda c: (c.track_id, c.timeline_start))
    return {
        "clips": [clip.model_dump(exclude={"id", "mute_regions"}) for clip in clips],
        "mutes": [
            mute_regions_overlapping(clip.mute_regions, clip.source_start, clip.source_end)
            for clip in clips
        ],
        "words": {
            t.track_id: ([w.text for w in t.words], [a.word.text for a in t.archived_words])
            for t in project.transcripts
        },
        "log": [
            (r.track_ids, r.inverse and r.inverse.model_dump()) for r in project.editorial.edit_log
        ],
        "turns": [turn.model_dump() for turn in project.editorial.speaker_splits[0].turns],
        "comments": [comment.model_dump() for comment in project.review.comments],
    }


def _words(project: EpisodeProject, lane: str) -> list[str]:
    transcript = project.transcript_for_track(lane)
    return [word.text for word in transcript.words] if transcript else []


def _restore_all(project: EpisodeProject) -> None:
    ids = [record.id for record in project.editorial.edit_log if record.inverse is not None]
    plans, conflicts = plan_restores(project, ids, defaults=DEFAULTS)
    assert conflicts == []
    apply_restores(project, plans, defaults=DEFAULTS)


@pytest.mark.parametrize("muted", [(5.1, 5.9), (3.5, 4.9)])
def test_a_muted_word_stays_muted_and_is_restored_on_the_new_lane(
    episode: EpisodeProject, muted: tuple[float, float]
) -> None:
    _split(episode)
    _edit(episode, "mute", *muted, [BEN])
    first, before = _state(episode), _mix(episode)
    silent = (max(muted[0], 4.0) + 0.2, muted[1] - 0.2)
    assert _db(before, *silent) < QUIET_DB
    _move(episode, BEN, ANA, LINE)
    _same_sound(before, _mix(episode))

    there = episode.model_copy(deep=True)
    if muted[0] > 4.0:  # The other one reaches into Ana's words, where Ben was silent already.
        _restore_all(there)
        lanes = _lanes(there)
        assert _db(lanes[ANA], *silent) > -25 and _db(lanes[BEN], *silent) < QUIET_DB

    _move(episode, ANA, BEN, LINE)
    if muted[0] > 4.0:
        assert _state(episode) == first
    _same_sound(before, _mix(episode))


@pytest.mark.parametrize("line", [(6.1, 7.8), (7.2, 7.9)])
def test_a_word_at_the_edge_of_a_moved_line_comes_back_as_loud(
    episode: EpisodeProject, line: tuple[float, float]
) -> None:
    _split(episode)
    before = _mix(episode)
    mute = {"type": EditDecisionType.MUTE, "start": 7.2, "end": 7.8, "scope": "track"}
    episode.edit_decisions = [EditDecision(id="w7", track_id=BEN, applied=False, **mute)]
    human = CutIntent.HUMAN_BOUNDARIES
    approve_edits(episode, ["w7"], defaults=DEFAULTS, application_intent=human)
    _move(episode, BEN, ANA, line)
    assert _db(_mix(episode), 7.35, 7.65) < QUIET_DB
    _restore_all(episode)
    _same_sound(before, _mix(episode))


def test_a_gap_on_one_lane_goes_along(episode: EpisodeProject) -> None:
    _split(episode)
    with words_follow_clips(episode, {BEN}):
        _edit(episode, "cut", 5.1, 5.9, [BEN], EditMode.GAP)
    first, before = _state(episode), _mix(episode)
    assert _db(before, 5.2, 5.8) < QUIET_DB
    _move(episode, BEN, ANA, LINE)
    _same_sound(before, _mix(episode))
    assert "w5" not in _words(episode, ANA)
    transcript = episode.transcript_for_track(ANA)
    assert transcript is not None and [a.word.text for a in transcript.archived_words] == ["w5"]
    [record] = episode.editorial.edit_log
    assert record.track_ids == record.params["exact_range"]["track_ids"] == [ANA]
    assert project_invariant_violations(episode) == []
    _move(episode, ANA, BEN, LINE)
    assert _state(episode) == first


@pytest.mark.parametrize("pad", [False, True])
def test_a_line_with_a_cut_inside_moves_whole_and_restores_there(
    episode: EpisodeProject, pad: bool
) -> None:
    _split(episode)
    if pad:
        episode.edit_decisions = [
            EditDecision(
                id="cut", track_id=BEN, start=5.1, end=5.9, applied=False, replace_gap_sec=0.3
            )
        ]
        assert approve_edits(episode, ["cut"], defaults=DEFAULTS) == 1
    else:
        _edit(episode, "cut", 5.1, 5.9, [ANA, BEN])
    before = _mix(episode)
    result = move_lane_range(episode, BEN, ANA, 4.1, 7.0, defaults=DEFAULTS)
    assert result["words_moved"] == 3
    assert (result["source_start"], result["source_end"]) == pytest.approx(
        (4.1, 7.5 if pad else 7.8)
    )
    _same_sound(before, _mix(episode))
    _restore_all(episode)
    assert _words(episode, ANA) == [f"w{n}" for n in range(12)]
    lanes = _lanes(episode)
    assert _db(lanes[ANA], 5.3, 5.7) > -25 and _db(lanes[BEN], 5.3, 5.7) < QUIET_DB


def test_a_louder_clip_that_was_cut_comes_back_as_loud(episode: EpisodeProject) -> None:
    _split(episode)
    [ben] = [clip for clip in episode.clips if clip.track_id == BEN]
    ben.gain_db = 9.0
    whole = _mix(episode)
    _edit(episode, "cut", 5.1, 5.9, [ANA, BEN])
    _move(episode, BEN, ANA, LINE)
    _restore_all(episode)
    assert _db(_lanes(episode)[ANA], 5.3, 5.7) == pytest.approx(_db(whole, 5.3, 5.7), abs=0.2)
    _same_sound(whole, _mix(episode))


@pytest.mark.parametrize("gain_db", [9.0, -18.0])
@pytest.mark.parametrize("line", [(5.0, 7.0), (4.0, 8.0), (5.5, 6.5)])
def test_a_clips_own_level_goes_along(
    episode: EpisodeProject, gain_db: float, line: tuple[float, float]
) -> None:
    _split(episode)
    for at in (5.0, 7.0):
        split_clips_at(episode, at, [BEN], defaults=DEFAULTS)
    [loud] = [c for c in episode.clips if c.track_id == BEN and c.timeline_start == 5.0]
    loud.gain_db = gain_db
    first, before = _state(episode), _mix(episode)
    _move(episode, BEN, ANA, line)
    after = _lanes(episode)
    assert _db(after[ANA], 5.6, 5.75) == pytest.approx(_db(before, 5.6, 5.75), abs=0.2)
    _same_sound(before, _mix(episode))
    _move(episode, ANA, BEN, line)
    assert _state(episode) == first
    for clip in episode.clips:
        clip.gain_db = 0.0
    _restore_all(episode)  # The two splits still find their clips.
    assert len(episode.clips) == 2


def test_a_drawn_fade_and_volume_points_go_along(episode: EpisodeProject) -> None:
    _split(episode)
    split_clips_at(episode, 5.0, [BEN], defaults=DEFAULTS)
    [faded] = [c for c in episode.clips if c.track_id == BEN and c.timeline_start == 5.0]
    faded.fade_in_ms = 700
    curve = [(0.0, 1.0), (6.0, 1.0), (6.1, 0.3), (6.9, 0.3), (7.0, 1.0)]
    points = [AutomationPoint(id=f"p{n}", time=t, value=v) for n, (t, v) in enumerate(curve)]
    episode.automation_envelopes = [AutomationEnvelope(track_id=BEN, points=points)]
    before = _mix(episode)
    for span in ((5.2, 7.9), (4.1, 5.1)):  # Both cut the fade in two.
        _move(episode, BEN, ANA, span)
        _same_sound(before, _mix(episode))
    assert _words(episode, BEN) == []


def test_a_line_that_was_nudged_plays_where_it_did(episode: EpisodeProject) -> None:
    _split(episode)
    [ben] = [clip for clip in episode.clips if clip.track_id == BEN]
    nudge = {"clip_id": ben.id, "track_id": BEN, "timeline_start": 0.3}
    move_clips(episode, [nudge], defaults=DEFAULTS)
    before, whole = _mix(episode), episode.model_dump()
    _move(episode, BEN, ANA, (4.1, 6.9))
    _same_sound(before, _mix(episode))
    # Ana's next word is where the end of Ben's last one is.
    late = EpisodeProject.model_validate(whole)
    move_clips(late, [{**nudge, "timeline_start": 1.0}], defaults=DEFAULTS)
    with pytest.raises(CodedValueError) as refused:
        _move(late, BEN, ANA, LINE)
    assert refused.value.code == "speaker_move_lane_span_overlap"


def test_a_line_over_another_speakers_words_takes_only_its_own(episode: EpisodeProject) -> None:
    _split(episode)
    before = _mix(episode)
    _move(episode, ANA, BEN, (2.1, 9.9))
    assert _words(episode, ANA) == ["w0", "w1", "w10", "w11"]
    _same_sound(before, _mix(episode))
    with pytest.raises(CodedValueError) as refused:  # Ana has nothing left to give there.
        _move(episode, ANA, BEN, (4.1, 6.9))
    assert refused.value.code == "speaker_move_lane_span_timeline"


@pytest.mark.parametrize("move_first", [False, True])
@pytest.mark.parametrize(
    ("action", "mode"),
    [("cut", EditMode.RIPPLE), ("cut", EditMode.GAP), ("mute", EditMode.RIPPLE)],
)
def test_a_suggestion_on_a_chosen_range_still_does_what_it_said(
    episode: EpisodeProject, action: str, mode: EditMode, move_first: bool
) -> None:
    alone = episode.model_copy(deep=True)
    _edit(alone, action, 5.1, 5.9, [ANA], mode)
    if move_first:
        _split(episode)
        _edit(episode, action, 5.1, 5.9, [BEN], mode, propose=True)
        _move(episode, BEN, ANA, LINE)
    else:
        _edit(episode, action, 5.1, 5.9, [ANA], mode, propose=True)
        _split(episode)
    [edit] = episode.edit_decisions
    assert edit.track_ids == [ANA if move_first else BEN]
    approve_edits(episode, [edit.id], defaults=DEFAULTS)
    _same_sound(_mix(alone), _mix(episode))


def test_a_waiting_mute_does_not_grow_over_the_new_lanes_own_words(
    episode: EpisodeProject,
) -> None:
    _split(episode)
    _edit(episode, "mute", 2.1, 5.9, [BEN], propose=True)
    _move(episode, BEN, ANA, (4.1, 5.9))
    ids = [edit.id for edit in episode.edit_decisions]
    approve_edits(episode, ids, defaults=DEFAULTS)
    mix = _mix(episode)
    assert _db(mix, 3.3, 3.7) > -25  # Ana's own word was never suggested.
    assert _db(mix, 4.3, 4.7) < QUIET_DB and _db(mix, 5.3, 5.7) < QUIET_DB


def test_a_suggestion_whose_audio_changed_before_still_asks_to_select_again(
    episode: EpisodeProject,
) -> None:
    _edit(episode, "mute", 5.1, 5.9, [ANA], propose=True)
    episode.clips[0].gain_db = 3.0
    _split(episode)
    [edit] = episode.edit_decisions
    assert edit.track_ids == [ANA]
    assert edit.exact_range is not None and not range_is_current(episode, edit.exact_range)


def test_comments_go_to_who_says_the_words(episode: EpisodeProject) -> None:
    def on() -> list[list[str]]:
        for comment in episode.review.comments:
            assert {anchor.track_id for anchor in comment.source_anchors} == set(comment.track_ids)
        return [comment.track_ids for comment in episode.review.comments]

    for start, end in ((3.0, 5.0), (3.9, 4.9), (5.0, 6.0), (5.4, None)):
        add_comment(
            episode,
            body="see 0:05",
            author="Me",
            timeline_start=start,
            timeline_end=end,
            track_ids=[ANA],
        )
    _split(episode)
    assert on() == [[ANA, BEN], [BEN], [BEN], [BEN]]
    first = _state(episode)["comments"]
    _move(episode, BEN, ANA, LINE)
    assert on() == [[ANA]] * 4
    mentions = [m for c in episode.review.comments for m in c.time_mentions]
    assert mentions and {a.track_id for m in mentions for a in m.source_anchors} == {ANA}
    _move(episode, ANA, BEN, LINE)
    assert _state(episode)["comments"] == first


@pytest.mark.unscoped_ok
def test_a_range_moves_in_one_undo_step_or_says_why_not(episode: EpisodeProject) -> None:
    _split(episode)
    _edit(episode, "cut", 5.1, 5.9, [ANA, BEN])
    write_wav(episode.raw_dir() / "ad.wav", room(2.0))
    episode.sources.append(SourceRecording(id="ad", path="raw/ad.wav", duration_sec=2.0))
    ad = Clip(
        id="ad", track_id=BEN, source_id="ad", source_start=0, source_end=1, timeline_start=20
    )
    episode.clips.append(ad)
    save_project(episode)
    ws = ProjectWorkspace.open(episode.workspace_path() / "episode.sharecut")
    first = _state(ws.project)
    SpeakerService(ws).move_lane_span(BEN, ANA, timeline_start=4.1, timeline_end=7.0)
    moved = _state(ws.project)
    assert _words(ws.project, BEN) == []
    HistoryService(ws).undo()
    assert _state(ws.project) == first
    HistoryService(ws).redo()
    assert _state(ws.project) == moved
    for start, end, code in (
        (15.0, 16.0, "speaker_move_lane_span_timeline"),
        (20.0, 20.5, "speaker_move_lane_span_other_audio"),
    ):
        with pytest.raises(CodedValueError) as refused:
            SpeakerService(ws).move_lane_span(BEN, ANA, timeline_start=start, timeline_end=end)
        assert refused.value.code == code
    assert _state(ws.project) == moved

"""Transcribing and levelling the lanes that a speaker split makes of one recording (#1449)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from model_pin_helpers import plant_pinned_word_aligner
from pause_policy_public_helpers import RATE, room, voice, write_wav
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.audio_replacement import replace_track_audio
from podcast_mcp.edits.reinsert import apply_reinsert
from podcast_mcp.edits.ripple import RippleRemoval, TrackExtent
from podcast_mcp.edits.speaker_split import (
    LaneSpanMove,
    SplitMediaIdentity,
    ensure_splittable,
    move_lane_span,
    split_track_by_speaker,
)
from podcast_mcp.edits.suggested_actions import is_decided_sound, record_sound_action
from podcast_mcp.edits.timeline_ops import _write_ripple_delete
from podcast_mcp.edits.track_removal import forget_track
from podcast_mcp.edits.transcript_reuse import plan_transcription, run_transcribe_plan
from podcast_mcp.engines.balance import balance_status
from podcast_mcp.engines.ctc_forced_align import RetimeStats
from podcast_mcp.engines.models.word_aligner import word_aligner_model
from podcast_mcp.engines.mute_regions import add_source_mute
from podcast_mcp.engines.speaker_split import SpeakerAttribution, SpeakerTurn
from podcast_mcp.engines.split_lanes import given_spans
from podcast_mcp.engines.transcribe import (
    TranscribeJob,
    TranscriptionEngine,
    dialogue_transcribe_jobs,
    track_transcribe_job,
)
from podcast_mcp.engines.word_align import WordAlignResult
from podcast_mcp.models import (
    Clip,
    ClipMuteRegion,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    SessionSuggestion,
    SourceRecording,
    SpeakerSplitCrosstalk,
    StagedTake,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    save_project,
)
from podcast_mcp.models.editorial import ReinsertClips
from podcast_mcp.pipeline.steps import balance_tracks, transcribe_tracks
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.speaker import SpeakerService
from podcast_mcp.services.pipeline.config import transcribe_run_config
from podcast_mcp.util.coded_error import CodedValueError

SECONDS = 8.0
ANA, BEN = "room", "room_ben"
HEARD = [("hello", 0.5, 1.2), ("there", 1.5, 2.2), ("both", 3.6, 4.2), ("hi", 5.0, 5.6)]
HEARD_BY = {ANA: ["hello", "there"], BEN: ["both", "hi"]}


@pytest.fixture
def asr() -> Iterator[Mock]:
    """Speech recognition that hears everybody, as it does on the shared recording."""

    def hear(*_args: object, **_kwargs: object) -> Transcript:
        words = [TranscriptWord(text=text, start=lo, end=hi) for text, lo, hi in HEARD]
        return Transcript(track_id="", words=words)

    with patch.object(TranscriptionEngine, "transcribe_file", side_effect=hear) as fake:
        yield fake


@pytest.fixture
def recording(tmp_path: Path) -> EpisodeProject:
    audio = room(SECONDS)
    for text, start, end in HEARD:
        voice(audio, start, end, -20 if text in HEARD_BY[ANA] else -34)
    write_wav(tmp_path / "raw" / "room.wav", audio)
    project = EpisodeProject.create("split transcribe", str(tmp_path))
    media = MediaAsset(path="raw/room.wav", duration_sec=SECONDS, sample_rate=RATE, channels=1)
    project.tracks = [Track(id=ANA, label="Room", role=TrackRole.DIALOGUE, media=media)]
    project.clips = [
        Clip(id=ANA, track_id=ANA, source_start=0.0, source_end=SECONDS, timeline_start=0.0)
    ]
    project.timeline.duration_sec = SECONDS
    return project


def _split(project: EpisodeProject, mode: SpeakerSplitCrosstalk = "owner") -> None:
    media = project.tracks[0].media
    assert media is not None
    turns = (
        SpeakerTurn(0.0, 3.0, (0,), 0.9),
        SpeakerTurn(3.0, 4.5, (1, 0), 0.9),
        SpeakerTurn(4.5, SECONDS, (1,), 0.9),
    )
    split_track_by_speaker(
        project,
        ANA,
        SpeakerAttribution(2, SECONDS, turns, backend="test", method="cluster"),
        media_identity=SplitMediaIdentity.capture(media),
        names=["Ana", "Ben"],
        crosstalk_mode=mode,
    )


def _transcribe(
    project: EpisodeProject, jobs: list[TranscribeJob] | None = None, *, use_cache: bool = True
) -> None:
    jobs = dialogue_transcribe_jobs(project) if jobs is None else jobs
    plan = plan_transcription(project, jobs, overwrite=True, unattended=False)
    engine = TranscriptionEngine(defaults=load_defaults())
    run_transcribe_plan(project, plan, lambda: engine, use_cache=use_cache, language="en")


def _give(project: EpisodeProject, lane: str, name: str, seconds: float) -> None:
    """Replace a lane's audio with another file."""
    write_wav(project.workspace_path() / "raw" / f"{name}.wav", room(seconds, seed=9))
    media = MediaAsset(path=f"raw/{name}.wav", duration_sec=seconds, sample_rate=RATE, channels=1)
    track = project.track_by_id(lane)
    assert track is not None
    replace_track_audio(project, track, media)


def _remove(project: EpisodeProject, lane: str) -> None:
    forget_track(project, lane)
    project.tracks = [track for track in project.tracks if track.id != lane]
    project.clips = [clip for clip in project.clips if clip.track_id != lane]


def _three_speakers(tmp_path: Path) -> EpisodeProject:
    write_wav(tmp_path / "raw" / "room.wav", room(SECONDS))
    project = EpisodeProject.create("three", str(tmp_path))
    media = MediaAsset(path="raw/room.wav", duration_sec=SECONDS, sample_rate=RATE, channels=1)
    project.tracks = [Track(id=ANA, label="Room", role=TrackRole.DIALOGUE, media=media)]
    project.clips = [
        Clip(id=ANA, track_id=ANA, source_start=0.0, source_end=SECONDS, timeline_start=0.0)
    ]
    turns = tuple(
        SpeakerTurn(lo, hi, (who,), 0.9)
        for lo, hi, who in ((0.0, 2.0, 0), (2.0, 4.0, 2), (4.0, 6.0, 0), (6.0, SECONDS, 1))
    )
    split_track_by_speaker(
        project,
        ANA,
        SpeakerAttribution(3, SECONDS, turns, backend="test", method="cluster"),
        media_identity=SplitMediaIdentity.capture(media),
        names=["Ana", "Ben", "Cy"],
        crosstalk_mode="owner",
    )
    return project


def _words(project: EpisodeProject) -> dict[str, list[str]]:
    return {t.track_id: [word.text for word in t.words] for t in project.transcripts if t.words}


@pytest.mark.parametrize("mode", ["owner", "both", "lane"])
def test_each_word_goes_to_one_lane_when_the_split_comes_first(
    recording: EpisodeProject, asr: Mock, mode: SpeakerSplitCrosstalk
) -> None:
    _split(recording, mode)
    _transcribe(recording, use_cache=False)
    assert _words(recording) == HEARD_BY
    assert asr.call_count == 1


def test_transcribing_again_gives_the_same_words_as_the_split(
    recording: EpisodeProject, asr: Mock
) -> None:
    _transcribe(recording)
    _split(recording)
    split_words = _words(recording)
    _transcribe(recording)
    assert _words(recording) == split_words == HEARD_BY
    assert asr.call_count == 1  # The stored result of the whole recording serves every lane.


def test_restoring_a_cut_after_a_new_transcription_gives_each_lane_its_own_words(
    recording: EpisodeProject, asr: Mock
) -> None:
    _split(recording)
    removal = RippleRemoval.of([TrackExtent(lane, 1.3, 4.4) for lane in (ANA, BEN)])
    _write_ripple_delete(recording, removal, defaults=load_defaults())
    defaults = load_defaults()
    defaults["transcribe"]["overwrite"] = True
    transcribe_tracks(recording, defaults)
    assert _words(recording) == {ANA: ["hello"], BEN: ["hi"]}

    record = recording.editorial.edit_log[-1]
    assert isinstance(record.inverse, ReinsertClips)
    apply_reinsert(recording, record, record.inverse, defaults=load_defaults())
    assert _words(recording) == HEARD_BY


def test_transcribing_one_lane_leaves_the_other_alone(recording: EpisodeProject, asr: Mock) -> None:
    _transcribe(recording)
    _split(recording)
    for transcript in recording.transcripts:
        for word in transcript.words:
            word.text = word.text.upper()
    _transcribe(recording, [track_transcribe_job(recording, BEN)])
    assert _words(recording) == {ANA: ["HELLO", "THERE"], BEN: HEARD_BY[BEN]}
    assert asr.call_count == 1


@pytest.mark.parametrize("stale", [False, True])
def test_a_moved_line_is_transcribed_on_its_new_lane(
    recording: EpisodeProject, asr: Mock, stale: bool
) -> None:
    _split(recording)
    split = recording.editorial.speaker_splits[0]
    before = [turn.model_copy(deep=True) for turn in split.turns]
    move_lane_span(recording, LaneSpanMove(ANA, BEN, 1.35, 2.5), defaults=load_defaults())
    if stale:  # Older versions moved a line and left the turns as they were.
        split.turns = before
    _transcribe(recording)
    assert _words(recording) == {ANA: ["hello"], BEN: ["there", "both", "hi"]}


def test_another_recording_on_a_lane_keeps_all_its_words(
    recording: EpisodeProject, asr: Mock
) -> None:
    _split(recording)
    audio = room(SECONDS, seed=7)
    for _text, start, end in HEARD:
        voice(audio, start, end)
    path = recording.workspace_path() / "raw" / "pickup.wav"
    write_wav(path, audio)
    _transcribe(recording, [TranscribeJob(BEN, "pickup", path)])
    assert _words(recording) == {BEN: [text for text, _lo, _hi in HEARD]}


def test_a_lane_given_its_own_file_keeps_all_the_words_of_it(
    recording: EpisodeProject, asr: Mock
) -> None:
    _split(recording)
    _give(recording, BEN, "ben", SECONDS + 5)
    _transcribe(recording)
    assert _words(recording) == {ANA: HEARD_BY[ANA], BEN: [text for text, _lo, _hi in HEARD]}

    line = LaneSpanMove(ANA, BEN, 1.5, 2.2)
    with pytest.raises(CodedValueError, match="same speaker split"):
        move_lane_span(recording, line, defaults=load_defaults())
    assert ensure_splittable(recording, BEN)[1] == "raw/ben.wav"


@pytest.mark.parametrize("gone", ["replaced", "removed"])
def test_the_lane_left_in_a_split_knows_what_it_gave_away(
    recording: EpisodeProject, gone: str
) -> None:
    _split(recording)
    given = given_spans(recording, ANA)
    assert given
    if gone == "replaced":
        _give(recording, BEN, "ben", SECONDS + 5)
    else:
        _remove(recording, BEN)
    assert given_spans(recording, ANA) == given


def test_a_short_mute_does_not_make_a_recording_of_its_own_a_copy(
    recording: EpisodeProject, asr: Mock
) -> None:
    """A lane that got its own file before lanes left their split is still listed in it."""
    _split(recording)
    split = recording.editorial.speaker_splits[0].model_copy(deep=True)
    _give(recording, BEN, "ben", SECONDS + 5)
    recording.editorial.speaker_splits = [split]
    [clip] = [clip for clip in recording.clips if clip.track_id == BEN]
    add_source_mute(clip, ClipMuteRegion(start_s=2.5, end_s=2.7))
    _transcribe(recording)
    assert _words(recording)[BEN] == [text for text, _lo, _hi in HEARD]


def test_a_waiting_suggestion_goes_to_no_lane_that_left(tmp_path: Path) -> None:
    project = _three_speakers(tmp_path)
    ana, ben, cy = project.editorial.speaker_splits[0].lanes
    project.edit_decisions = [
        EditDecision(id="pause", track_id=ana, start=1.3, end=4.9, applied=False, scope="track")
    ]
    _remove(project, cy)
    move_lane_span(project, LaneSpanMove(ana, ben, 0.2, 1.8), defaults=load_defaults())
    assert {edit.track_id for edit in project.edit_decisions} <= {ana, ben}


@pytest.mark.parametrize("cleaned", [[BEN], [ANA, BEN]])
def test_a_cleaned_copy_on_a_split_lane_still_gives_it_its_own_words(
    recording: EpisodeProject, asr: Mock, cleaned: list[str]
) -> None:
    _split(recording)
    for lane in cleaned:
        _give(recording, lane, f"clean_{lane}", SECONDS)
    _transcribe(recording)
    assert _words(recording) == HEARD_BY


def test_a_line_does_not_move_to_a_lane_that_was_removed(recording: EpisodeProject) -> None:
    _split(recording)
    _remove(recording, BEN)
    before = recording.model_dump()
    with pytest.raises(CodedValueError, match="same speaker split"):
        move_lane_span(recording, LaneSpanMove(ANA, BEN, 1.5, 2.2), defaults=load_defaults())
    assert recording.model_dump() == before


def test_the_lane_left_after_a_removal_takes_over_no_words(
    recording: EpisodeProject, asr: Mock
) -> None:
    _split(recording)
    _remove(recording, BEN)
    _transcribe(recording)
    assert _words(recording) == {ANA: HEARD_BY[ANA]}


def test_timing_the_words_again_reports_every_lane(
    recording: EpisodeProject, asr: Mock, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    plant_pinned_word_aligner(monkeypatch, tmp_path)
    _transcribe(recording)
    _split(recording)
    later = [(start + 0.05, end) for _text, start, end in HEARD]
    aligner = Mock(model=word_aligner_model())
    aligner.supports_language.return_value = True
    aligner.cache_identity.return_value = {"model": "stub"}
    aligner.align.return_value = WordAlignResult(later, RetimeStats(4, 0, 1, 0), 0.01, (0.9,) * 4)
    defaults = transcribe_run_config(load_defaults(), force=False, retime_words=True)
    with patch("podcast_mcp.engines.word_align.WordAligner.load", return_value=aligner):
        transcribe_tracks(recording, defaults)
    report = json.loads((recording.artifacts_dir() / "transcript_timing.json").read_text())
    retime = report["forced_alignment"]["retime"]
    assert (len(retime["retimed"]), retime["failed"]) == (2, [])
    starts = {t.track_id: [word.start for word in t.words] for t in recording.transcripts}
    assert starts == {ANA: [0.55, 1.55], BEN: [3.65, 5.05]}


@pytest.mark.parametrize("transcribed", [True, False])
def test_a_quiet_speaker_is_balanced_by_their_own_part(
    recording: EpisodeProject, asr: Mock, transcribed: bool
) -> None:
    """Ben talks for less than the three seconds that a level from words alone needs."""
    if transcribed:
        _transcribe(recording)
    _split(recording)
    balance_tracks(recording, load_defaults())
    gains = {track.id: track.gain_db for track in recording.tracks}
    assert gains[BEN] - gains[ANA] == pytest.approx(14.0, abs=1.0)


def test_moving_a_line_makes_a_lanes_level_stale(recording: EpisodeProject) -> None:
    _split(recording)
    balance_tracks(recording, load_defaults())
    move_lane_span(recording, LaneSpanMove(ANA, BEN, 1.35, 2.5), defaults=load_defaults())
    assert [balance_status(recording, track)["stale"] for track in recording.tracks] == [True, True]


def _laugh(track_id: str) -> EditDecision:
    return EditDecision(
        id=f"laugh_{track_id}",
        track_id=track_id,
        type=EditDecisionType.REMOVE,
        start=3.62,
        end=4.2,
        reason="filler:acoustic:likely_laugh",
        applied=False,
    )


@pytest.mark.parametrize("mode", ["owner", "both", "lane"])
def test_a_laugh_you_kept_stays_decided_for_whoever_gets_it(
    recording: EpisodeProject, mode: SpeakerSplitCrosstalk
) -> None:
    record_sound_action(recording, _laugh(ANA), "leave")
    _split(recording, mode)
    lanes = [track.id for track in recording.tracks]
    assert len(lanes) == (3 if mode == "lane" else 2)
    assert all(is_decided_sound(recording, _laugh(lane)) for lane in lanes)

    # The other person still has it when one of the two is removed.
    recording.editorial.sound_actions = [
        row for row in recording.editorial.sound_actions if row.track_id != ANA
    ]
    assert is_decided_sound(recording, _laugh(BEN))


def test_a_lowered_laugh_stays_lowered_when_it_moves_to_the_other_person(
    recording: EpisodeProject,
) -> None:
    _split(recording)
    clips = {clip.track_id: clip for clip in recording.clips}
    lowered = ClipMuteRegion(start_s=3.62, end_s=4.2, fade_out_ms=40, fade_in_ms=40, gain_db=-12.0)
    assert add_source_mute(clips[BEN], lowered)
    record_sound_action(recording, _laugh(BEN), "lower")
    record_sound_action(
        recording, _laugh(BEN).model_copy(update={"start": 6.0, "end": 7.0}), "leave"
    )

    move_lane_span(recording, LaneSpanMove(BEN, ANA, 3.4, 4.4), defaults=load_defaults())
    soft = [region for region in clips[ANA].mute_regions if region.gain_db is not None]
    assert [(region.start_s, region.end_s, region.gain_db) for region in soft] == [
        (3.62, 4.2, -12.0)
    ]
    moved = [r for r in recording.editorial.sound_actions if r.track_id == ANA]
    assert [(row.start_s, row.action) for row in moved] == [(3.62, "lower")]


def test_a_cut_laugh_comes_back_lowered_for_the_person_it_moved_to(
    recording: EpisodeProject,
) -> None:
    _split(recording)
    lowered = ClipMuteRegion(start_s=3.62, end_s=4.2, fade_out_ms=40, fade_in_ms=40, gain_db=-12.0)
    for clip in recording.clips:
        if clip.track_id == BEN:
            assert add_source_mute(clip, lowered)
    removal = RippleRemoval.of([TrackExtent(lane, 3.5, 4.3) for lane in (ANA, BEN)])
    _write_ripple_delete(recording, removal, defaults=load_defaults())
    move_lane_span(recording, LaneSpanMove(BEN, ANA, 3.4, 4.4), defaults=load_defaults())
    record = recording.editorial.edit_log[-1]
    assert isinstance(record.inverse, ReinsertClips)
    apply_reinsert(recording, record, record.inverse, defaults=load_defaults())
    soft = {
        (region.start_s, region.end_s, region.gain_db)
        for clip in recording.clips
        if clip.track_id == ANA
        for region in clip.mute_regions
        if region.gain_db is not None
    }
    assert soft == {(3.62, 4.2, -12.0)}


def test_a_laugh_lowered_after_an_earlier_cut_does_not_lower_what_the_cut_brings_back(
    recording: EpisodeProject,
) -> None:
    _split(recording)
    removal = RippleRemoval.of([TrackExtent(lane, 3.5, 4.3) for lane in (ANA, BEN)])
    _write_ripple_delete(recording, removal, defaults=load_defaults())
    lowered = ClipMuteRegion(start_s=5.0, end_s=5.6, fade_out_ms=40, fade_in_ms=40, gain_db=-12.0)
    for clip in recording.clips:
        if clip.track_id == BEN:
            add_source_mute(clip, lowered)
    move_lane_span(recording, LaneSpanMove(BEN, ANA, 3.4, 6.0), defaults=load_defaults())
    record = recording.editorial.edit_log[-1]
    assert isinstance(record.inverse, ReinsertClips)
    cut = [clip for seam in record.inverse.tracks for clip in seam.removed]
    assert cut and all(region.gain_db is None for clip in cut for region in clip.mute_regions)
    kept = [r for c in recording.clips if c.track_id == ANA for r in c.mute_regions if r.gain_db]
    assert {(region.start_s, region.end_s) for region in kept} == {(5.0, 5.6)}


def test_audio_that_joins_a_lowered_laugh_leaves_it_lowered(recording: EpisodeProject) -> None:
    _split(recording, "both")
    clips = {clip.track_id: clip for clip in recording.clips}
    lowered = ClipMuteRegion(start_s=3.62, end_s=4.2, fade_out_ms=40, fade_in_ms=40, gain_db=-12.0)
    assert add_source_mute(clips[BEN], lowered)
    move_lane_span(recording, LaneSpanMove(ANA, BEN, 3.4, 4.4), defaults=load_defaults())
    soft = [region for region in clips[BEN].mute_regions if region.gain_db is not None]
    assert [(region.start_s, region.end_s) for region in soft] == [(3.62, 4.2)]


@pytest.mark.unscoped_ok
def test_a_take_added_to_a_split_lane_is_left_out_of_a_moved_turn(
    recording: EpisodeProject,
) -> None:
    _split(recording)
    write_wav(recording.raw_dir() / "take.wav", room(6.0, seed=5))
    recording.sources.append(SourceRecording(id="take", path="raw/take.wav", duration_sec=6.0))
    take = Clip(
        id="take",
        track_id=ANA,
        source_id="take",
        source_start=0.0,
        source_end=6.0,
        timeline_start=SECONDS,
    )
    cough = ClipMuteRegion(start_s=0.6, end_s=0.9)
    theirs = take.model_copy(
        update={"id": "theirs", "track_id": BEN, "timeline_start": 14.0, "mute_regions": [cough]}
    )
    tone = take.model_copy(
        update={"id": "tone", "source_id": "tone", "source_end": 1.0, "timeline_start": 20.0}
    )
    recording.sources.append(SourceRecording(id="tone", path="raw/take.wav", duration_sec=6.0))
    recording.clips += [take, theirs, tone]
    recording.editorial.session_suggestions.append(
        SessionSuggestion(
            id="ss-1",
            kind="insert",
            session_id="1",
            session_number=1,
            at_sec=SECONDS,
            status="accepted",
            takes=[
                StagedTake(
                    take_index=1,
                    segment_index=0,
                    track_id=ANA,
                    track_label="Ana",
                    source_id="take",
                    offset_s=0.0,
                    duration_s=6.0,
                )
            ],
        )
    )
    save_project(recording)
    ws = ProjectWorkspace.open(recording.workspace_path() / "episode.sharecut")
    speakers = SpeakerService(ws)

    speakers.move_lane_span(ANA, BEN, timeline_start=0.5, timeline_end=1.2)

    clips = {clip.id: clip for clip in ws.project.clips}
    assert (clips["take"], clips["theirs"], clips["tone"]) == (take, theirs, tone)
    assert any(region.start_s <= 0.5 < region.end_s for region in clips[ANA].mute_regions)
    before = ws.project.model_dump()
    for start, end, code in (
        (9.0, 9.7, "speaker_move_lane_span_take"),
        (7.5, 9.0, "speaker_move_lane_span_take"),
        (20.2, 20.8, "speaker_move_lane_span_other_audio"),
    ):
        with pytest.raises(CodedValueError) as refused:
            speakers.move_lane_span(ANA, BEN, timeline_start=start, timeline_end=end)
        assert refused.value.code == code
    assert ws.project.model_dump() == before


def test_a_cut_word_stays_cut_when_its_turn_moves_to_a_lane_with_a_take(
    recording: EpisodeProject, asr: Mock
) -> None:
    _split(recording)
    _transcribe(recording)
    removal = RippleRemoval.of([TrackExtent(lane, 0.4, 1.3) for lane in (ANA, BEN)])
    _write_ripple_delete(recording, removal, defaults=load_defaults())
    recording.sources.append(SourceRecording(id="take", path="raw/take.wav", duration_sec=6.0))
    recording.clips.append(
        Clip(
            id="take",
            track_id=BEN,
            source_id="take",
            source_start=0.0,
            source_end=6.0,
            timeline_start=20.0,
        )
    )
    move_lane_span(recording, LaneSpanMove(ANA, BEN, 0.4, 2.3), defaults=load_defaults())
    assert _words(recording) == {BEN: ["there", "both", "hi"]}

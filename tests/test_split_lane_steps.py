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
from podcast_mcp.edits.reinsert import apply_reinsert
from podcast_mcp.edits.ripple import RippleRemoval, TrackExtent
from podcast_mcp.edits.speaker_split import (
    LaneSpanMove,
    SplitMediaIdentity,
    move_lane_span,
    split_track_by_speaker,
)
from podcast_mcp.edits.timeline_ops import _write_ripple_delete
from podcast_mcp.edits.transcript_reuse import plan_transcription, run_transcribe_plan
from podcast_mcp.engines.balance import balance_status
from podcast_mcp.engines.ctc_forced_align import RetimeStats
from podcast_mcp.engines.models.word_aligner import word_aligner_model
from podcast_mcp.engines.speaker_split import SpeakerAttribution, SpeakerTurn
from podcast_mcp.engines.transcribe import (
    TranscribeJob,
    TranscriptionEngine,
    dialogue_transcribe_jobs,
    track_transcribe_job,
)
from podcast_mcp.engines.word_align import WordAlignResult
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    SpeakerSplitCrosstalk,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.models.editorial import ReinsertClips
from podcast_mcp.pipeline.steps import balance_tracks, transcribe_tracks
from podcast_mcp.services.pipeline.config import transcribe_run_config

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
    move_lane_span(recording, LaneSpanMove(ANA, BEN, 1.35, 2.5))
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
    write_wav(recording.workspace_path() / "raw" / "ben.wav", room(SECONDS, seed=9))
    ben = recording.track_by_id(BEN)
    assert ben is not None
    assert ben.media is not None
    ben.media = ben.media.model_copy(update={"path": "raw/ben.wav"})
    _transcribe(recording)
    assert _words(recording) == {ANA: HEARD_BY[ANA], BEN: [text for text, _lo, _hi in HEARD]}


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
    move_lane_span(recording, LaneSpanMove(ANA, BEN, 1.35, 2.5))
    assert [balance_status(recording, track)["stale"] for track in recording.tracks] == [True, True]

"""Speaker roles in an audition window score the lane's speech on the recording that plays."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pytest

from podcast_mcp.edits import audition_speaker_roles
from podcast_mcp.edits.audition_speaker_roles import ScoringSpan, scoring_span
from podcast_mcp.engines.speaker_id import WindowScore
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
from podcast_mcp.util.wav import pcm_wav_header

RATE = 16000


def _wav(path: Path, seconds: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    frames = int(seconds * RATE)
    path.write_bytes(
        pcm_wav_header(frames * 2, sample_rate=RATE) + np.zeros(frames, dtype="<i2").tobytes()
    )


def _word(text: str, start: float, end: float) -> TranscriptWord:
    return TranscriptWord(text=text, start=start, end=end, confidence=0.9)


def _project(tmp_path: Path) -> EpisodeProject:
    """A guest lane playing its first recording, then a later take from timeline 2 s."""
    _wav(tmp_path / "raw" / "guest.wav", 10.0)
    _wav(tmp_path / "raw" / "guest_take2.wav", 10.0)
    project = EpisodeProject.create("roles", str(tmp_path))
    project.tracks = [
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/guest.wav", duration_sec=10.0),
        )
    ]
    project.sources = [SourceRecording(id="take2", path="raw/guest_take2.wav", duration_sec=10.0)]
    project.clips = [
        Clip(id="first", track_id="guest", source_start=0.0, source_end=2.0, timeline_start=0.0),
        Clip(
            id="later",
            track_id="guest",
            source_id="take2",
            source_start=5.0,
            source_end=9.0,
            timeline_start=2.0,
        ),
    ]
    project.transcripts = [
        Transcript(track_id="guest", words=[_word("early", 0.2, 0.6)]),
        Transcript(
            track_id="guest",
            source_id="take2",
            words=[_word("later", 5.5, 6.0), _word("take", 6.1, 6.6)],
        ),
    ]
    return project


def test_a_later_take_is_scored_on_its_own_recording(tmp_path: Path) -> None:
    # Window 1-4 s: the take plays from 2 s, and its words sit at timeline 2.5-3.6 s.
    assert scoring_span(_project(tmp_path), "guest", 1.0, 4.0) == ScoringSpan("take2", 5.5, 6.6)


def test_the_phrase_is_scored_when_the_window_midpoint_is_a_pause(tmp_path: Path) -> None:
    project = _project(tmp_path)
    project.transcripts[1].words = [
        _word("one", 5.1, 5.4),
        _word("long", 7.2, 7.6),
        _word("phrase", 7.7, 8.2),
        _word("here", 8.3, 8.8),
    ]
    # Window 2-6 s, midpoint 4 s (take 7.0 s), falls in the pause before the phrase.
    assert scoring_span(project, "guest", 2.0, 6.0) == ScoringSpan("take2", 7.2, 8.8)


def test_a_window_without_words_scores_the_middle_of_its_widest_piece(tmp_path: Path) -> None:
    project = _project(tmp_path)
    project.transcripts = []
    # Window 0-3 s: 2 s of the first recording and 1 s of the take.
    span = scoring_span(project, "guest", 0.0, 3.0)
    assert span == ScoringSpan(None, 0.5, 1.5)


def test_a_lane_with_nothing_in_the_window_is_left_out(tmp_path: Path) -> None:
    project = _project(tmp_path)
    assert scoring_span(project, "guest", 7.0, 9.0) is None


def test_ignored_words_are_not_speech(tmp_path: Path) -> None:
    project = _project(tmp_path)
    for word in project.transcripts[1].words:
        word.ignored = True
    # Only the later take plays in 3-5 s, so its middle is scored.
    assert scoring_span(project, "guest", 3.0, 5.0) == ScoringSpan("take2", 6.5, 7.5)


def test_roles_pass_the_take_to_the_scorer(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[dict[str, Any]] = []

    def score_window(
        project: Any, track_id: str, start: float, end: float, *_a: Any, **kw: Any
    ) -> WindowScore:
        calls.append({"track_id": track_id, "start": start, "end": end, **kw})
        return WindowScore(
            track_id=track_id,
            start_sec=start,
            end_sec=end,
            scores={track_id: 0.9},
            best_track_id=track_id,
            best_identity=track_id,
            margin=0.5,
        )

    monkeypatch.setattr(
        "podcast_mcp.engines.speaker_id.load_all_profiles", lambda _p: {"guest": object()}
    )
    monkeypatch.setattr("podcast_mcp.engines.speaker_id.score_window", score_window)
    monkeypatch.setattr("podcast_mcp.engines.speaker_id.resolve_speaker_backend", lambda: object())
    roles = audition_speaker_roles.speaker_roles_for_window(_project(tmp_path), ["guest"], 1.0, 4.0)
    assert roles is not None and roles["guest"]["role"] == "own"
    assert [(c["start"], c["end"], c["source_id"]) for c in calls] == [(5.5, 6.6, "take2")]


def test_a_lane_without_stored_clips_still_plays_its_recording(tmp_path: Path) -> None:
    project = _project(tmp_path)
    _wav(tmp_path / "raw" / "other.wav", 10.0)
    project.tracks.append(
        Track(
            id="other",
            label="Other",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/other.wav", duration_sec=10.0),
        )
    )
    # Only the guest's take is stored, moved to another lane; the guest lane plays its
    # whole first recording from timeline 0.
    project.clips = [
        project.clips[1].model_copy(update={"track_id": "other", "timeline_start": 5.0})
    ]
    project.transcripts[0].words = [_word("own", 1.1, 1.8)]
    assert scoring_span(project, "guest", 1.0, 2.0) == ScoringSpan(None, 1.1, 1.8)


def test_an_edge_fragment_of_a_word_does_not_outrank_a_wider_piece(tmp_path: Path) -> None:
    project = _project(tmp_path)
    project.transcripts[0].words = [_word("cut", 1.0, 2.05)]
    project.transcripts[1].words = []
    # Window 1.98-6 s: 0.02 s of the word on the first recording, 4 s of the take.
    assert scoring_span(project, "guest", 1.98, 6.0) == ScoringSpan("take2", 6.0, 8.0)


def test_overlapping_words_count_their_shared_time_once() -> None:
    from podcast_mcp.edits.audition_speaker_roles import _longest_phrase

    phrase = _longest_phrase([(0.5, 1.5), (0.0, 1.0), (0.2, 0.8)])
    assert phrase == pytest.approx((1.5, 0.0, 1.5))

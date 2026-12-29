"""One gain plays all of a speaker's takes, so balance_tracks hears them all."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from podcast_mcp.edits.pipeline_restorers import (
    apply_restore_track_levels,
    plan_restore_track_levels,
)
from podcast_mcp.engines.balance import balance_basis_digest, balance_status
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.models import Clip, EpisodeProject, SourceRecording, Transcript, TranscriptWord
from podcast_mcp.pipeline import steps
from podcast_mcp.util.loudness import speech_gated_lufs
from test_balance_reuse import _defaults, _Measure, proj  # noqa: F401

pytestmark = pytest.mark.unscoped_ok

LEVELS = {"host": -50.0, "guest": -23.0, "take2": -22.0, "music": -5.0}


def _take(
    project: EpisodeProject,
    source_id: str = "rec-2",
    *,
    lane: str = "host",
    words: str | None = "host",
) -> None:
    """Another recording, six seconds long, after the first one on ``lane``."""
    raw = project.workspace_path() / "raw"
    (raw / "take2.wav").write_bytes((raw / "host.wav").read_bytes())
    project.sources.append(SourceRecording(id=source_id, path="raw/take2.wav"))
    project.clips.append(
        Clip(
            id="c-take2",
            track_id=lane,
            source_id=source_id,
            source_start=0.0,
            source_end=6.0,
            timeline_start=20.0,
        )
    )
    if words is not None:
        project.transcripts.append(
            Transcript(
                track_id=words,
                source_id=source_id,
                words=[TranscriptWord(text="hi", start=0.0, end=5.5)],
            )
        )


def _balance(project: EpisodeProject) -> _Measure:
    measure = _Measure(LEVELS)
    with patch.object(FFmpegEngine, "measure_loudness_blocks", measure):
        steps.balance_tracks(project, _defaults(-20.0))
    return measure


def _gain(project: EpisodeProject, track_id: str = "host") -> float:
    return project.track_by_id(track_id).gain_db


def test_a_quiet_first_take_does_not_boost_the_next_one(proj) -> None:  # noqa: F811
    _take(proj)
    measure = _balance(proj)
    assert sorted(measure.paths) == ["guest", "host", "take2"]
    assert _gain(proj) == pytest.approx(2.0, abs=0.1)
    assert _balance(proj).paths == []


def test_the_first_take_counts_only_while_something_plays_it(proj) -> None:  # noqa: F811
    _take(proj)
    proj.clips = [c for c in proj.clips if c.id != "clip_host"]
    assert sorted(_balance(proj).paths) == ["guest", "take2"]


def test_a_take_without_a_transcript_counts_when_the_other_says_too_little(proj) -> None:  # noqa: F811
    _take(proj, words=None)
    proj.transcript_data.per_track = []
    _balance(proj)
    assert _gain(proj) == pytest.approx(2.0, abs=0.1)
    assert proj.track_by_id("host").balance_basis.speech_gated is False


def test_a_file_outside_the_project_on_another_track_does_not_stop_this_one(
    proj,  # noqa: F811
    tmp_path_factory,
) -> None:
    _take(proj, words=None)
    guest = proj.track_by_id("guest").media
    outside = tmp_path_factory.mktemp("elsewhere") / "guest.wav"
    outside.write_bytes((proj.workspace_path() / guest.path).read_bytes())
    guest.path = str(outside)
    assert "take2" in _balance(proj).paths


@pytest.mark.parametrize(
    ("source_id", "words"), [("rec-2", "guest"), ("seg_ad", None), ("room-tone-1", None)]
)
def test_what_the_speaker_did_not_say_does_not_count(proj, source_id, words) -> None:  # noqa: F811
    before = balance_basis_digest(proj, "host")
    _take(proj, source_id, words=words)
    assert balance_basis_digest(proj, "host") == before
    _balance(proj)
    assert _gain(proj) == pytest.approx(30.0, abs=0.1)


def test_a_new_take_makes_the_level_stale(proj) -> None:  # noqa: F811
    _balance(proj)
    host = proj.track_by_id("host")
    assert balance_status(proj, host)["stale"] is False
    _take(proj)
    assert balance_status(proj, host)["stale"] is True
    _balance(proj)
    assert balance_status(proj, host)["stale"] is False
    (proj.workspace_path() / "raw/take2.wav").unlink()
    assert balance_status(proj, host)["stale"] is True


@pytest.mark.parametrize("heard", ["nothing", "only what is marked as bleed"])
def test_a_person_who_says_nothing_keeps_their_gain(proj, heard) -> None:  # noqa: F811
    guest = next(t for t in proj.transcripts if t.track_id == "guest")
    if heard == "nothing":
        guest.words = []
    for word in guest.words:
        word.suppressed = True
    with patch.object(FFmpegEngine, "measure_loudness_blocks", _Measure({**LEVELS, "guest": -58})):
        summary = steps.balance_tracks(proj, _defaults(-20.0))
    assert _gain(proj, "guest") == 0.0
    assert "not measured, gain kept: guest" in summary


@pytest.mark.parametrize(
    ("voice", "rest", "lufs"), [(-20.0, -52.0, -20.0), (-60.0, -30.0, -30.0), (-20.0, -20.0, -20.0)]
)
def test_a_few_words_are_not_raised_to_the_level_of_the_bleed_around_them(
    voice: float, rest: float, lufs: float
) -> None:
    blocks = [(i / 10, voice if 600 <= i < 620 else rest) for i in range(1, 18_000)]
    found = speech_gated_lufs(blocks, [(59.8, 61.8)])
    assert found.lufs == pytest.approx(lufs, abs=0.5)
    assert found.speech_gated is False


def test_a_silent_person_that_was_raised_goes_back_to_their_own_level(proj) -> None:  # noqa: F811
    _balance(proj)
    assert _gain(proj, "guest") == pytest.approx(3.0, abs=0.1)
    for word in next(t for t in proj.transcripts if t.track_id == "guest").words:
        word.suppressed = True
    with patch.object(FFmpegEngine, "measure_loudness_blocks", _Measure(LEVELS)):
        assert "back to 0 dB: guest" in steps.balance_tracks(proj, _defaults(-20.0))
    guest = proj.track_by_id("guest")
    assert (guest.gain_db, guest.balance_basis) == (0.0, None)
    inverse = proj.editorial.edit_log[-1].inverse
    assert plan_restore_track_levels(proj, inverse) is None
    apply_restore_track_levels(proj, inverse)
    assert _gain(proj, "guest") == pytest.approx(3.0, abs=0.1)


def test_a_failed_measurement_keeps_the_gain(proj) -> None:  # noqa: F811
    _balance(proj)
    proj.transcripts = [t for t in proj.transcripts if t.track_id != "guest"]
    with patch.object(FFmpegEngine, "measure_loudness_blocks", lambda *_a, **_kw: []):
        summary = steps.balance_tracks(proj, _defaults(-20.0))
    assert "not measured, gain kept: guest" in summary
    assert _gain(proj, "guest") == pytest.approx(3.0, abs=0.1)

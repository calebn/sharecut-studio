"""A transcription that runs after cuts leaves the words of the cut parts out of the Script."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.align_plan import AlignResult, ClipAlignPlan
from podcast_mcp.edits.conversation_align import run_conversation_align
from podcast_mcp.edits.reinsert import apply_reinsert
from podcast_mcp.edits.ripple import RippleRemoval, TrackExtent
from podcast_mcp.edits.timeline_ops import _write_ripple_delete, move_clips
from podcast_mcp.engines.transcript_sync import archive_unplayed_words
from podcast_mcp.models import (
    EpisodeProject,
    SourceRecording,
    Transcript,
    TranscriptWord,
    save_project,
)
from podcast_mcp.models.editorial import ReinsertClips
from podcast_mcp.pipeline import steps
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import TranscriptService
from ripple_restore_helpers import build

ALIGN = "podcast_mcp.edits.conversation_align"
LATER = [f"w{i}" for i in range(5, 12)]


def _heard_everything() -> list[Transcript]:
    """What the engine returns: a word in every second of the whole recording."""
    return [
        Transcript(
            track_id=track_id,
            words=[TranscriptWord(text=f"w{i}", start=i + 0.2, end=i + 0.8) for i in range(12)],
        )
        for track_id in ("host", "guest")
    ]


def _by_service(project: EpisodeProject) -> EpisodeProject:
    ws = ProjectWorkspace.open(save_project(project))
    module = "podcast_mcp.services.document.transcript"
    with patch(f"{module}.TranscriptionEngine") as engine, patch(f"{module}.require_model"):
        engine.return_value.transcribe_all_dialogue.return_value = _heard_everything()
        TranscriptService(ws).transcribe()
    return ws.project


def _by_pipeline(project: EpisodeProject) -> EpisodeProject:
    defaults = load_defaults()
    defaults["transcribe"]["overwrite"] = True
    with patch("podcast_mcp.pipeline.steps.TranscriptionEngine") as engine:
        engine.return_value.transcribe_all_dialogue.return_value = _heard_everything()
        steps.transcribe_tracks(project, defaults)
    return project


def _texts(project: EpisodeProject) -> dict[str, list[str]]:
    return {tr.track_id: [w.text for w in tr.words] for tr in project.transcripts}


@pytest.mark.unscoped_ok
@pytest.mark.parametrize("transcribe", [_by_service, _by_pipeline])
@pytest.mark.parametrize("before", [False, True])
def test_words_of_a_cut_part_stay_out_until_it_is_restored(tmp_path: Path, transcribe, before):
    project = build(tmp_path)
    if before:
        project = transcribe(project)
    removal = RippleRemoval.of([TrackExtent("host", 4.0, 7.0), TrackExtent("guest", 4.0, 7.0)])
    _write_ripple_delete(project, removal, defaults=load_defaults())

    project = transcribe(project)

    left = [f"w{i}" for i in range(12) if not 4 <= i < 7]
    assert _texts(project) == {"host": left, "guest": left}

    record = project.editorial.edit_log[-1]
    assert isinstance(record.inverse, ReinsertClips)
    apply_reinsert(project, record, record.inverse, defaults=load_defaults())
    whole = [f"w{i}" for i in range(12)]
    assert _texts(project) == {"host": whole, "guest": whole}


def test_a_recording_that_no_clip_plays_yet_keeps_its_words(tmp_path: Path) -> None:
    project = build(tmp_path)
    project.clips = [c for c in project.clips if c.track_id != "guest"]

    assert _texts(_by_pipeline(project))["guest"] == [f"w{i}" for i in range(12)]


def test_a_word_timed_past_the_end_of_an_uncut_file_stays(tmp_path: Path) -> None:
    project = build(tmp_path)
    tail = [
        TranscriptWord(text="tail", start=11.8, end=12.4),
        TranscriptWord(text="last", start=12.0, end=12.0),
    ]
    project.transcripts = [Transcript(track_id="host", words=tail)]

    archive_unplayed_words(project, {("host", None)})

    assert _texts(project) == {"host": ["tail", "last"]}


@pytest.fixture
def trimmed(tmp_path: Path) -> EpisodeProject:
    """The guest's first five seconds don't play, and Line up is about to play them again."""
    project = build(tmp_path)
    [guest] = [c for c in project.clips if c.track_id == "guest"]
    guest.source_start = 5.0
    guest.timing = None
    project = _by_pipeline(project)
    assert _texts(project)["guest"] == LATER
    plan = ClipAlignPlan("guest", guest.id, 1.0, "speech")
    result = AlignResult(plans=[plan], reference_track_id="host")
    with patch(f"{ALIGN}.plan_with_steadier_reference", return_value=result):
        yield project


def test_line_up_brings_back_the_words_of_what_it_plays_again(trimmed: EpisodeProject) -> None:
    run_conversation_align(trimmed, defaults=load_defaults())

    assert _texts(trimmed)["guest"] == [f"w{i}" for i in range(12)]


@pytest.mark.parametrize(
    "fails",
    [
        f"{ALIGN}.write_alignment_artifact",
        "podcast_mcp.edits.clipped_onsets.flag_clipped_word_starts",
    ],
)
def test_a_line_up_that_fails_brings_no_words_back(trimmed: EpisodeProject, fails: str) -> None:
    with patch(fails, side_effect=OSError("disk full")), pytest.raises(OSError, match="disk full"):
        steps.align_tracks(trimmed, load_defaults())

    assert [c.source_start for c in trimmed.clips if c.track_id == "guest"] == [5.0]
    assert _texts(trimmed)["guest"] == LATER


def test_a_piece_moved_to_another_lane_and_back_has_its_words(tmp_path: Path) -> None:
    project = build(tmp_path)
    [guest] = [c for c in project.clips if c.track_id == "guest"]
    guest.timing = None
    guest.source_end = 6.0
    source = SourceRecording(id="g1", path="raw/guest.wav", duration_sec=12.0)
    project.sources = [source]
    piece = guest.model_copy(
        update={"id": "piece", "source_start": 6.0, "source_end": 12.0, "timeline_start": 12.0}
    )
    project.clips = [
        *project.clips,
        piece.model_copy(update={"track_id": "host", "source_id": "g1"}),
    ]
    archive_unplayed_words(_heard(project), {("guest", None)})
    assert _texts(project)["guest"] == [f"w{i}" for i in range(12)]

    move = {"clip_id": "piece", "track_id": "guest", "timeline_start": 6.0}
    move_clips(project, [move], defaults=load_defaults())

    assert _texts(project)["guest"] == [f"w{i}" for i in range(12)]


def test_a_lane_that_was_cut_away_stays_without_words(tmp_path: Path) -> None:
    project = build(tmp_path)
    project.clips = [c for c in project.clips if c.track_id != "guest"]
    [guest] = [t for t in project.tracks if t.id == "guest"]
    guest.timeline_empty = True

    assert _texts(_by_pipeline(project))["guest"] == []


def _heard(project: EpisodeProject) -> EpisodeProject:
    project.transcripts = _heard_everything()
    return project

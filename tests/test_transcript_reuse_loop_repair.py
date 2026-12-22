from __future__ import annotations

import json
import logging
from unittest.mock import patch

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines import TranscriptionEngine as Engine
from podcast_mcp.models import (
    ArchivedTranscriptWord,
    CombinedTranscript,
    CombinedUtterance,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.models.words_revision import words_revision
from podcast_mcp.pipeline import steps
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.services.document import HistoryService
from podcast_mcp.services.pipeline import PipelineService
from podcast_mcp.util.hashing import sha256_file

CLEAN = 20
LOOPED = 221


def _words() -> list[TranscriptWord]:
    words = [
        TranscriptWord(text=f"word{i}", start=294.0 + i * 0.3, end=294.2 + i * 0.3)
        for i in range(CLEAN)
    ]
    words += [
        TranscriptWord(text=t, start=299.84 + i * 0.0005, end=299.8405 + i * 0.0005)
        for i, t in enumerate((["And", "I", "know", "that"] * 56)[:LOOPED])
    ]
    return words


def _clean_words() -> list[TranscriptWord]:
    return _words()[:CLEAN]


def _project(minimal_project, sample_wav, tmp_workspace, words, **fields):
    proj = load_project(minimal_project)
    (tmp_workspace / "raw").mkdir(exist_ok=True)
    audio = tmp_workspace / "raw" / "host.wav"
    audio.write_bytes(sample_wav.read_bytes())
    proj.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav"),
        )
    ]
    proj.transcripts = [
        Transcript(track_id="host", words=words, audio_sha256=sha256_file(audio), **fields)
    ]
    save_project(proj, minimal_project)
    return load_project(minimal_project)


def _run(proj):
    with patch.object(
        Engine, "transcribe_file", side_effect=AssertionError("Whisper must not run")
    ):
        summary = steps.transcribe_tracks(proj, load_defaults()).summary
    timing = json.loads((proj.artifacts_dir() / "transcript_timing.json").read_text("utf-8"))
    return summary, timing["asr_loops"]


def test_a_stored_unedited_loop_is_repaired_on_a_plain_rerun(
    minimal_project, sample_wav, tmp_workspace, caplog
):
    proj = _project(minimal_project, sample_wav, tmp_workspace, _words())
    with caplog.at_level(logging.WARNING):
        summary, loops = _run(proj)
    assert len(proj.transcripts[0].words) == CLEAN
    assert "1 reused" in summary
    assert "dropped 221 looped word(s) at 299.84-299.95s on host" in summary
    assert len(loops) == 1
    assert loops[0]["label"] == "Track host"
    assert loops[0]["track_id"] == "host"
    assert loops[0]["dropped"] == LOOPED
    assert set(loops[0]) == {
        "label",
        "track_id",
        "dropped",
        "start",
        "end",
        "dense_words",
        "looped_segments",
    }
    assert sum("dropped 221 looped" in r.getMessage() for r in caplog.records) == 1


def test_a_second_run_changes_nothing_and_reports_nothing(
    minimal_project, sample_wav, tmp_workspace, caplog
):
    proj = _project(minimal_project, sample_wav, tmp_workspace, _words())
    _run(proj)
    revision = words_revision()
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        summary, loops = _run(proj)
    assert loops == []
    assert "looped" not in summary
    assert "looped" not in caplog.text
    assert len(proj.transcripts[0].words) == CLEAN
    assert words_revision() == revision


def test_an_edited_transcript_keeps_its_loop_and_says_so(
    minimal_project, sample_wav, tmp_workspace, caplog
):
    proj = _project(minimal_project, sample_wav, tmp_workspace, _words(), user_edited=True)
    with caplog.at_level(logging.WARNING):
        summary, loops = _run(proj)
    assert len(proj.transcripts[0].words) == CLEAN + LOOPED
    assert loops == []
    assert "looped" not in summary
    assert sum("kept a loop in" in r.getMessage() for r in caplog.records) == 1


@pytest.mark.parametrize("edit", ["user_edited", "audibility_locked"])
def test_an_edited_transcript_without_a_loop_stays_quiet(
    minimal_project, sample_wav, tmp_workspace, caplog, edit
):
    words = _clean_words()
    fields = {}
    if edit == "user_edited":
        fields["user_edited"] = True
    else:
        words[3].audibility_locked = True
    proj = _project(minimal_project, sample_wav, tmp_workspace, words, **fields)
    with caplog.at_level(logging.WARNING):
        _run(proj)
    assert "kept a loop" not in caplog.text


@pytest.mark.parametrize("flag", ["audibility_locked", "ignored", "timing_edited"])
def test_a_person_decision_inside_a_loop_leaves_the_transcript_alone(
    minimal_project, sample_wav, tmp_workspace, flag
):
    words = _words()
    setattr(words[CLEAN + 10], flag, True)
    proj = _project(minimal_project, sample_wav, tmp_workspace, words)
    revision = words_revision()
    summary, loops = _run(proj)
    assert len(proj.transcripts[0].words) == CLEAN + LOOPED
    assert getattr(proj.transcripts[0].words[CLEAN + 10], flag)
    assert loops == []
    assert "looped" not in summary
    assert words_revision() == revision


@pytest.mark.parametrize("source", ["person", "agent", "unknown"])
def test_a_deliberate_word_inside_a_loop_leaves_an_unflagged_transcript_alone(
    minimal_project, sample_wav, tmp_workspace, source
):
    words = _words()
    words[CLEAN + 10].text_source = source
    proj = _project(minimal_project, sample_wav, tmp_workspace, words)
    assert not proj.transcripts[0].user_edited
    summary, loops = _run(proj)
    assert len(proj.transcripts[0].words) == CLEAN + LOOPED
    assert loops == []
    assert "looped" not in summary


def test_an_older_files_unknown_word_outside_the_loop_does_not_stop_the_repair(
    minimal_project, sample_wav, tmp_workspace
):
    words = _words()
    words[5].text_source = "unknown"
    proj = _project(minimal_project, sample_wav, tmp_workspace, words)
    summary, loops = _run(proj)
    assert len(proj.transcripts[0].words) == CLEAN
    assert len(loops) == 1
    assert loops[0]["dropped"] == LOOPED
    assert "looped" in summary
    assert proj.transcripts[0].words[5].text_source == "unknown"


@pytest.mark.parametrize("source", ["person", "agent"])
def test_a_person_or_agent_word_outside_the_loop_still_leaves_the_transcript_alone(
    minimal_project, sample_wav, tmp_workspace, caplog, source
):
    words = _words()
    words[5].text_source = source
    proj = _project(minimal_project, sample_wav, tmp_workspace, words)
    with caplog.at_level(logging.WARNING):
        summary, loops = _run(proj)
    assert len(proj.transcripts[0].words) == CLEAN + LOOPED
    assert loops == []
    assert "looped" not in summary
    assert sum("kept a loop in" in r.getMessage() for r in caplog.records) == 1


def test_a_2_24_file_with_one_full_confidence_word_still_loses_its_stored_loop(
    minimal_project, sample_wav, tmp_workspace
):
    words = _words()
    words[5].confidence = 1.0
    _project(minimal_project, sample_wav, tmp_workspace, words)
    path = minimal_project
    # The model dump carries words inline, as a 2.24 build saved them.
    document = load_project(path).model_dump(mode="json", by_alias=True)
    document["version"] = "2.24"
    for transcript in document["transcripts"]["per_track"]:
        for word in transcript["words"]:
            word.pop("text_source", None)
    path.write_text(json.dumps(document), encoding="utf-8")
    proj = load_project(minimal_project)
    assert proj.transcripts[0].words[5].text_source == "unknown"
    _, loops = _run(proj)
    assert len(proj.transcripts[0].words) == CLEAN
    assert loops[0]["dropped"] == LOOPED


def test_a_clean_transcript_is_a_no_op(minimal_project, sample_wav, tmp_workspace):
    proj = _project(minimal_project, sample_wav, tmp_workspace, _clean_words())
    revision = words_revision()
    summary, loops = _run(proj)
    assert loops == []
    assert "looped" not in summary
    assert words_revision() == revision


def test_archived_words_keep_their_place_around_a_repair(
    minimal_project, sample_wav, tmp_workspace
):
    total = CLEAN + LOOPED
    archived = [
        ArchivedTranscriptWord(ordinal=o, word=TranscriptWord(text="gone", start=1.0, end=1.2))
        for o in (0, 5, total + 2)
    ]
    proj = _project(minimal_project, sample_wav, tmp_workspace, _words(), archived_words=archived)
    _, loops = _run(proj)
    transcript = proj.transcripts[0]
    assert len(transcript.words) == CLEAN
    assert [e.ordinal for e in transcript.archived_words] == [0, 5, CLEAN + 2]
    assert len(transcript.active_words_with_ordinals()) == CLEAN
    assert loops[0]["dropped"] == LOOPED


def test_slots_sharing_an_ordinal_become_distinct(minimal_project, sample_wav, tmp_workspace):
    total = CLEAN + LOOPED
    archived = [
        ArchivedTranscriptWord(ordinal=o, word=TranscriptWord(text="gone", start=1.0, end=1.2))
        for o in (3, 3, total + 2)
    ]
    proj = _project(minimal_project, sample_wav, tmp_workspace, _words(), archived_words=archived)
    _run(proj)
    assert [e.ordinal for e in proj.transcripts[0].archived_words] == [3, 4, CLEAN + 2]


def test_a_repair_entry_joins_the_engine_entries(minimal_project, sample_wav, tmp_workspace):
    proj = _project(minimal_project, sample_wav, tmp_workspace, _words())
    engine_entry = {
        "label": "Track other",
        "track_id": "other",
        "dropped": 5,
        "start": 1.0,
        "end": 2.0,
        "dense_words": 0,
        "looped_segments": 0,
    }

    def run_plan(project, plan, make_engine, **_):
        make_engine()
        return []

    with (
        patch("podcast_mcp.pipeline.steps.TranscriptionEngine") as eng_cls,
        patch("podcast_mcp.edits.transcript_reuse.run_transcribe_plan", run_plan),
    ):
        eng_cls.return_value.asr_loop_drops = [engine_entry]
        summary = steps.transcribe_tracks(proj, load_defaults()).summary
    timing = json.loads((proj.artifacts_dir() / "transcript_timing.json").read_text("utf-8"))
    assert [e["dropped"] for e in timing["asr_loops"]] == [5, LOOPED]
    assert "dropped 221 looped word(s)" in summary
    assert "dropped 5 looped word(s)" in summary


@pytest.fixture
def no_model_gate(monkeypatch):
    from podcast_mcp.services.pipeline import config

    monkeypatch.setattr(config, "ensure_whisper_cached_for_run", lambda **_: None)
    monkeypatch.setattr(config, "ensure_word_aligner_for_run", lambda *_, **__: None)


def test_undo_through_the_service_restores_the_looped_words(
    minimal_project, sample_wav, tmp_workspace, no_model_gate
):
    _project(minimal_project, sample_wav, tmp_workspace, _words())
    ws = ProjectWorkspace.open(minimal_project)
    with patch.object(
        Engine, "transcribe_file", side_effect=AssertionError("Whisper must not run")
    ):
        with write_grant(WriteGrantKind.DISPATCHER):
            PipelineService(ws).run(only_step="transcribe_tracks")
    assert len(load_project(minimal_project).transcripts[0].words) == CLEAN
    with write_grant(WriteGrantKind.DISPATCHER):
        HistoryService(ws).undo()
    assert len(load_project(minimal_project).transcripts[0].words) == CLEAN + LOOPED


def test_a_repair_leaves_the_combined_transcript_to_the_step_hook(
    minimal_project, sample_wav, tmp_workspace, no_model_gate
):
    proj = _project(minimal_project, sample_wav, tmp_workspace, _words())
    proj.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(track_id="host", speaker="Host", start=299.0, end=300.0, text="x")
        ]
    )
    save_project(proj, minimal_project)
    _run(proj)
    assert [u.text for u in proj.combined_transcript.utterances] == ["x"]
    ws = ProjectWorkspace.open(minimal_project)
    with patch.object(
        Engine, "transcribe_file", side_effect=AssertionError("Whisper must not run")
    ):
        with write_grant(WriteGrantKind.DISPATCHER):
            PipelineService(ws).run(only_step="transcribe_tracks")
    text = " ".join(u.text for u in ws.project.combined_transcript.utterances)
    assert "And I know that" not in text
    assert "word0" in text


def test_redo_reapplies_the_repair(minimal_project, sample_wav, tmp_workspace, no_model_gate):
    _project(minimal_project, sample_wav, tmp_workspace, _words())
    ws = ProjectWorkspace.open(minimal_project)
    with patch.object(
        Engine, "transcribe_file", side_effect=AssertionError("Whisper must not run")
    ):
        with write_grant(WriteGrantKind.DISPATCHER):
            PipelineService(ws).run(only_step="transcribe_tracks")
    with write_grant(WriteGrantKind.DISPATCHER):
        HistoryService(ws).undo()
    assert len(load_project(minimal_project).transcripts[0].words) == CLEAN + LOOPED
    with write_grant(WriteGrantKind.DISPATCHER):
        HistoryService(ws).redo()
    assert len(load_project(minimal_project).transcripts[0].words) == CLEAN

from __future__ import annotations

import copy
import json
import random
import shutil
import subprocess
from pathlib import Path

import jsonschema
import pytest

from history_helpers import snapshot_document
from podcast_mcp.models import EpisodeProject, TranscriptWord, load_project, save_project
from podcast_mcp.models.episode import EPISODE_PROJECT_FILENAME
from podcast_mcp.models.project_format import STEPS
from podcast_mcp.models.project_steps import add_word_text_source, migrate_snapshot_dict
from podcast_mcp.models.timeline import Clip, MediaAsset, Track, TrackRole
from podcast_mcp.models.transcript import ArchivedTranscriptWord, Transcript
from podcast_mcp.project.merge import merged_project, project_merge_data
from podcast_mcp.project.snapshot_objects import read_snapshot_file
from podcast_mcp.project.store import (
    HistoryMatch,
    history_index_path,
    history_snapshot_matches,
    match_history_to_project,
    read_history_index,
    read_history_snapshot,
)
from podcast_mcp.project.transcript_objects import hydrate_section
from podcast_mcp.project.upgrade import upgrade_workspace
from podcast_mcp.services.app import ProjectWorkspace
from script_loader import load_script

pytestmark = pytest.mark.unscoped_ok

ROOT = Path(__file__).resolve().parents[1]
compat = load_script("project_compat", register=True)
FROZEN_IDS = {"develop-2-24": "2.24", "develop-2-25": "2.25"}
SCHEMA = json.loads((ROOT / "schemas" / "episode.project.schema.json").read_text(encoding="utf-8"))
SOURCES = ["asr", "person", "agent", "auto", "unknown"]


def _word(text: str = "w", **fields) -> TranscriptWord:
    return TranscriptWord(text=text, start=0.0, end=0.1, **fields)


def _project_with(tmp_path: Path, words: list[TranscriptWord]) -> ProjectWorkspace:
    ws = ProjectWorkspace.create(tmp_path / "ws")
    project = ws.project
    project.tracks.append(
        Track(
            id="host",
            label="host",
            role=TrackRole.DIALOGUE,
            speaker="host",
            media=MediaAsset(path="raw/host.wav", duration_sec=10.0),
        )
    )
    project.clips.append(
        Clip(id="clip_host", track_id="host", source_start=0.0, source_end=10.0, timeline_start=0.0)
    )
    project.transcripts.append(Transcript(track_id="host", words=words))
    ws.save()
    return ws


def _stored_words(path: Path) -> list[dict]:
    words = load_project(path).transcript_data.per_track[0].words
    return [word.model_dump(mode="json") for word in words]


def _doc(*confidences, archived=()) -> dict:
    return {
        "transcripts": {
            "per_track": [
                {
                    "words": [{"text": "w", "confidence": c} for c in confidences],
                    "archived_words": [
                        {"ordinal": i, "word": {"text": "w", "confidence": c}}
                        for i, c in enumerate(archived)
                    ],
                }
            ]
        }
    }


def _sources(doc: dict) -> list[str | None]:
    track = doc["transcripts"]["per_track"][0]
    return [w.get("text_source") for w in track["words"]]


def test_an_asr_word_below_full_confidence_writes_no_text_source() -> None:
    assert "text_source" not in _word(confidence=0.8).model_dump(mode="json")
    assert "text_source" not in _word(confidence=None).model_dump(mode="json")


def test_an_asr_word_at_full_confidence_writes_asr() -> None:
    assert _word(confidence=1.0).model_dump(mode="json")["text_source"] == "asr"


@pytest.mark.parametrize("source", SOURCES)
@pytest.mark.parametrize("confidence", [0.8, 1.0])
def test_every_source_round_trips_through_save_and_load_byte_equal(
    tmp_path: Path, source: str, confidence: float
) -> None:
    ws = _project_with(tmp_path, [_word(confidence=confidence, text_source=source)])
    first = ws.path.read_bytes()
    loaded = load_project(ws.path)
    assert loaded.transcripts[0].words[0].text_source == source
    save_project(loaded, ws.path)
    assert ws.path.read_bytes() == first


@pytest.mark.parametrize("source", SOURCES)
def test_the_schema_accepts_each_source_and_rejects_others(source: str) -> None:
    word_schema = {"$ref": "#/$defs/TranscriptWord", "$defs": SCHEMA["$defs"]}
    base = {"text": "w", "start": 0.0, "end": 0.1}
    jsonschema.validate({**base, "text_source": source}, word_schema)
    with pytest.raises(jsonschema.ValidationError):
        jsonschema.validate({**base, "text_source": "robot"}, word_schema)


def test_the_step_marks_only_full_confidence_words_unknown() -> None:
    doc = _doc(0.8, None, 1.0, 1, True, 0.99, "1.0", 1.0000001)
    add_word_text_source(doc)
    assert _sources(doc) == [None, None, "unknown", "unknown", None, None, None, None]


def test_the_step_leaves_a_word_that_already_has_the_key() -> None:
    doc = _doc(1.0, 1.0)
    doc["transcripts"]["per_track"][0]["words"][0]["text_source"] = "person"
    add_word_text_source(doc)
    assert _sources(doc) == ["person", "unknown"]


def test_the_step_marks_archived_words_and_tolerates_junk() -> None:
    doc = _doc(archived=(1.0, 0.5))
    add_word_text_source(doc)
    archived = doc["transcripts"]["per_track"][0]["archived_words"]
    assert [a["word"].get("text_source") for a in archived] == ["unknown", None]
    for junk in ({}, {"transcripts": None}, {"transcripts": {"per_track": [1, {"words": "x"}]}}):
        add_word_text_source(junk)
    odd = {
        "transcripts": {
            "per_track": [
                {"words": [None, 3, {"confidence": 1.0}], "archived_words": [None, {"word": 1}]}
            ]
        }
    }
    add_word_text_source(odd)
    assert odd["transcripts"]["per_track"][0]["words"][2]["text_source"] == "unknown"


def test_the_step_run_on_its_own_output_changes_nothing() -> None:
    doc = _doc(1.0, 0.4, 1, archived=(1.0,))
    add_word_text_source(doc)
    once = copy.deepcopy(doc)
    add_word_text_source(doc)
    migrate_snapshot_dict(doc)
    assert doc == once


def test_every_full_confidence_word_ends_protected_and_every_other_asr() -> None:
    rng = random.Random(7)
    pool = [1.0, 1, 0.0, 0.5, 0.9999, None, 0.95, 1.0]
    values = [rng.choice(pool) for _ in range(200)]
    doc = _doc(*values)
    add_word_text_source(doc)
    for value, source in zip(values, _sources(doc), strict=True):
        assert source == ("unknown" if value == 1.0 else None)


def _snapshot_words(snapshot):
    section = hydrate_section(snapshot.transcripts, snapshot.object_reader())
    return [list(transcript.words) for transcript in section.per_track]


def test_the_step_table_ends_at_the_current_version() -> None:
    assert STEPS["2.25"] == ("2.26", add_word_text_source)


def test_an_asr_word_at_full_confidence_keeps_its_history_equal_to_the_project(
    tmp_path: Path,
) -> None:
    ws = _project_with(tmp_path, [_word(confidence=1.0), _word("two", confidence=0.7)])
    ws.mutate("touch", "touched", lambda p: setattr(p.transcripts[0].words[1], "text", "Two"))
    reopened = ProjectWorkspace.open(ws.path)
    project = reopened.project
    history = read_history_index(history_index_path(project))
    assert history is not None
    entry = history.entries[history.cursor]
    snapshot = read_history_snapshot(project, entry)
    assert _snapshot_words(snapshot)[0][0].text_source == "asr"
    assert match_history_to_project(project, history) is HistoryMatch.MATCHES
    reopened.undo()
    reopened.redo()
    assert reopened.project.transcripts[0].words[0].text_source == "asr"
    stored = _stored_words(ws.path)
    assert stored[0]["text_source"] == "asr"
    assert "text_source" not in stored[1]


def test_a_noop_record_adds_no_history_entry_for_an_asr_word_at_full_confidence(
    tmp_path: Path,
) -> None:
    ws = _project_with(tmp_path, [_word(confidence=1.0)])
    ws.mutate("touch", "touched", lambda p: None)
    project = ws.project
    history = read_history_index(history_index_path(project))
    assert history is not None
    entry = history.entries[history.cursor]
    assert history_snapshot_matches(project, entry, read_history_snapshot(project, entry))


def _committed_fixture_documents() -> list[Path]:
    listing = subprocess.check_output(
        ["git", "ls-files", "tests/fixtures/*.sharecut"], cwd=ROOT, text=True
    )
    return [ROOT / path for path in listing.split() if "/released/" not in path]


def test_no_committed_fixture_at_the_current_format_has_an_unmarked_full_confidence_word() -> None:
    checked = 0
    for path in _committed_fixture_documents():
        if json.loads(path.read_text(encoding="utf-8")).get("version") != (
            compat.SUPPORTED_PROJECT_VERSION
        ):
            continue
        checked += 1
        for track in load_project(path).transcript_data.per_track:
            words = [*track.words, *(entry.word for entry in track.archived_words)]
            for word in words:
                if word.confidence == 1.0:
                    assert "text_source" in word.model_fields_set, path
    assert checked


@pytest.fixture(params=sorted(FROZEN_IDS))
def frozen(request: pytest.FixtureRequest) -> Path:
    return ROOT / compat.CORPUS / "released" / request.param


def _frozen_copy(frozen: Path, tmp_path: Path) -> Path:
    shutil.copytree(frozen, tmp_path / "ws")
    return tmp_path / "ws" / EPISODE_PROJECT_FILENAME


def _words_by_text(project: EpisodeProject) -> dict[str, TranscriptWord]:
    return {
        w.text: w
        for t in project.transcripts
        for w in [*t.words, *(a.word for a in t.archived_words)]
    }


def test_the_frozen_captures_upgrade_through_the_cli(frozen: Path) -> None:
    assert compat.read_json(frozen / compat.PROJECT)["version"] == FROZEN_IDS[frozen.name]
    compat.assert_upgrade(frozen)


def test_the_frozen_captures_mark_every_full_confidence_word_unknown(
    frozen: Path, tmp_path: Path
) -> None:
    project = load_project(_frozen_copy(frozen, tmp_path))
    words = _words_by_text(project)
    assert words["alpha"].text_source == "asr"
    assert words["there"].text_source == "asr"
    for text in ("bravo", "charlie", "Delta", "Echo", "Foxtrot", "golf", "hotel", "india"):
        assert words[text].text_source == "unknown", text
    for text in ("Juliet", "Kilo", "Hello"):
        assert words[text].text_source == "unknown", text
    assert all(
        w.text_source == "unknown" for w in _words_by_text(project).values() if w.confidence == 1.0
    )


def test_the_frozen_history_snapshots_are_migrated_when_read(frozen: Path, tmp_path: Path) -> None:
    project = load_project(_frozen_copy(frozen, tmp_path))
    history = read_history_index(history_index_path(project))
    assert history is not None
    seen = set()
    for entry in history.entries:
        snapshot = read_history_snapshot(project, entry)
        for words in _snapshot_words(snapshot):
            for word in words:
                if word.confidence == 1.0:
                    assert word.text_source == "unknown"
                    seen.add(word.text)
    assert {"bravo", "charlie", "Delta"} <= seen


def test_the_frozen_upgrade_rewrites_copied_snapshots(frozen: Path, tmp_path: Path) -> None:
    source = tmp_path / "source"
    shutil.copytree(frozen, source)
    output = tmp_path / "upgraded" / EPISODE_PROJECT_FILENAME
    result = upgrade_workspace(source / EPISODE_PROJECT_FILENAME, output.parent)
    assert result.to_version == compat.SUPPORTED_PROJECT_VERSION
    marked = 0
    for file in sorted((output.parent / "history" / "snapshots").glob("*.json")):
        stored = read_snapshot_file(file, output.parent, file.name)
        assert snapshot_document(file)["version"] == compat.SUPPORTED_PROJECT_VERSION
        for words in _snapshot_words(stored):
            for word in words:
                if word.confidence == 1.0:
                    assert word.text_source == "unknown"
                    marked += 1
    assert marked


def test_the_frozen_history_matches_its_project_after_load(frozen: Path, tmp_path: Path) -> None:
    project = load_project(_frozen_copy(frozen, tmp_path))
    history = read_history_index(history_index_path(project))
    assert history is not None
    assert match_history_to_project(project, history) is HistoryMatch.MATCHES


def test_an_unrelated_concurrent_edit_merges_with_no_transcript_conflict(
    frozen: Path, tmp_path: Path
) -> None:
    base = load_project(_frozen_copy(frozen, tmp_path))
    ours = base.model_copy(deep=True)
    theirs = base.model_copy(deep=True)
    ours.meta.name = "ours"
    theirs.transcripts[0].archived_words.append(
        ArchivedTranscriptWord(ordinal=99, word=_word("extra", confidence=1.0))
    )
    merged = merged_project(
        project_merge_data(base), project_merge_data(ours), project_merge_data(theirs)
    )
    assert merged.meta.name == "ours"
    assert len(merged.transcripts[0].archived_words) == len(base.transcripts[0].archived_words) + 1
    assert [w.text_source for w in merged.transcripts[0].words] == [
        w.text_source for w in base.transcripts[0].words
    ]

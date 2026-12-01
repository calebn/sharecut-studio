from __future__ import annotations

import shutil
from collections import Counter
from contextlib import ExitStack
from unittest.mock import patch

import pytest
from pydantic import BaseModel

from podcast_mcp.models import (
    ArchivedTranscriptWord,
    CombinedTranscript,
    CombinedUtterance,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.project.store import ProjectStore

pytestmark = pytest.mark.unscoped_ok

TRACKS = ("host", "guest", "cohost")
WORDS_PER_TRACK = 40


def _primed(minimal_project):
    store = ProjectStore(minimal_project)
    project = store.load()
    project.transcripts = [
        Transcript(
            track_id=track_id,
            words=[
                TranscriptWord(text=f"{track_id}{i}", start=i, end=i + 0.5)
                for i in range(WORDS_PER_TRACK)
            ],
        )
        for track_id in TRACKS
    ]
    project.transcript_data.combined = CombinedTranscript(
        utterances=[CombinedUtterance(track_id="host", speaker="A", start=0, end=1, text="hi")]
    )
    store.commit(project)
    return store, project


def _files(project) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in project.transcripts_dir().glob("*.json")}


def _stamps(project) -> dict[str, tuple[int, int]]:
    return {
        path.name: (path.stat().st_ino, path.stat().st_mtime_ns)
        for path in project.transcripts_dir().glob("*.json")
    }


def _fresh_dump(project) -> dict[str, bytes]:
    dumped = {
        f"{t.track_id}.json": t.model_dump_json(indent=2, by_alias=True).encode("utf-8")
        for t in project.transcript_data.per_track
        if t.words
    }
    combined = project.transcript_data.combined
    if combined and combined.utterances:
        dumped["combined.json"] = combined.model_dump_json(indent=2, by_alias=True).encode("utf-8")
    return dumped


class _DumpSpy:
    def __init__(self) -> None:
        self.calls: Counter[str] = Counter()
        self.tracks: list[str] = []

    def reset(self) -> None:
        self.calls.clear()
        self.tracks.clear()


@pytest.fixture
def dump_spy():
    spy = _DumpSpy()
    original_track = Transcript.model_dump_json
    original_combined = CombinedTranscript.model_dump_json

    def track_dump(model, *args, **kwargs):
        spy.calls["track"] += 1
        spy.tracks.append(model.track_id)
        return original_track(model, *args, **kwargs)

    def combined_dump(model, *args, **kwargs):
        spy.calls["combined"] += 1
        return original_combined(model, *args, **kwargs)

    with ExitStack() as stack:
        stack.enter_context(patch.object(Transcript, "model_dump_json", track_dump))
        stack.enter_context(patch.object(CombinedTranscript, "model_dump_json", combined_dump))
        yield spy


def test_one_word_edit_does_not_deep_copy_transcript_data(minimal_project) -> None:
    store, project = _primed(minimal_project)
    deep_model_copies: list[str] = []
    word_deepcopies: list[int] = []
    original_model_copy = BaseModel.model_copy
    original_word_deepcopy = TranscriptWord.__deepcopy__

    def spy_model_copy(model, *, update=None, deep=False):
        if deep:
            deep_model_copies.append(type(model).__name__)
        return original_model_copy(model, update=update, deep=deep)

    def spy_word_deepcopy(word, memo=None):
        word_deepcopies.append(1)
        return original_word_deepcopy(word, memo)

    project.transcript_data.per_track[1].words[7].text = "edited"
    with (
        patch.object(BaseModel, "model_copy", spy_model_copy),
        patch.object(TranscriptWord, "__deepcopy__", spy_word_deepcopy),
    ):
        store.commit(project)
    assert "TranscriptsSection" not in deep_model_copies
    assert len(word_deepcopies) < WORDS_PER_TRACK


def test_one_word_edit_dumps_only_the_edited_track(minimal_project, dump_spy) -> None:
    store, project = _primed(minimal_project)
    dump_spy.reset()
    project.transcript_data.per_track[1].words[7].text = "edited"
    store.commit(project)
    assert dump_spy.tracks == ["guest"]
    assert dump_spy.calls["combined"] == 0


def test_one_flag_flip_dumps_only_the_edited_track(minimal_project, dump_spy) -> None:
    store, project = _primed(minimal_project)
    dump_spy.reset()
    project.transcript_data.per_track[2].words[0].ignored = True
    store.commit(project)
    assert dump_spy.tracks == ["cohost"]
    assert dump_spy.calls["combined"] == 0


def test_combined_edit_dumps_only_combined(minimal_project, dump_spy) -> None:
    store, project = _primed(minimal_project)
    dump_spy.reset()
    project.transcript_data.combined.utterances[0].text = "changed"
    store.commit(project)
    assert dump_spy.tracks == []
    assert dump_spy.calls["combined"] == 1
    assert b"changed" in _files(project)["combined.json"]


def test_unchanged_commit_dumps_nothing(minimal_project, dump_spy) -> None:
    store, project = _primed(minimal_project)
    store.commit(project)
    dump_spy.reset()
    store.commit(project)
    assert dump_spy.tracks == []
    assert dump_spy.calls["combined"] == 0


def test_repeated_edits_each_dump_only_their_track(minimal_project, dump_spy) -> None:
    store, project = _primed(minimal_project)
    for index, track in enumerate(project.transcript_data.per_track):
        dump_spy.reset()
        track.words[index].text = f"edit{index}"
        store.commit(project)
        assert dump_spy.tracks == [track.track_id]
        assert dump_spy.calls["combined"] == 0


def test_cache_bytes_equal_a_fresh_dump_after_an_edit(minimal_project) -> None:
    store, project = _primed(minimal_project)
    project.transcript_data.per_track[1].words[7].text = "edited"
    store.commit(project)
    assert _files(project) == _fresh_dump(project)


def test_edit_after_another_track_edit_is_not_lost(minimal_project) -> None:
    store, project = _primed(minimal_project)
    project.transcript_data.per_track[0].words[1].text = "first"
    store.commit(project)
    project.transcript_data.per_track[1].words[1].text = "second"
    store.commit(project)
    assert _files(project) == _fresh_dump(project)


def test_external_same_size_edit_is_restored(minimal_project) -> None:
    store, project = _primed(minimal_project)
    expected = _files(project)
    damaged = bytearray(expected["guest.json"])
    damaged[-3:] = b"xyz" if damaged[-3:] != b"xyz" else b"abc"
    (project.transcripts_dir() / "guest.json").write_bytes(bytes(damaged))
    store.commit(project)
    assert _files(project) == expected


def test_deleted_cache_file_is_restored(minimal_project) -> None:
    store, project = _primed(minimal_project)
    expected = _files(project)
    (project.transcripts_dir() / "cohost.json").unlink()
    store.commit(project)
    assert _files(project) == expected


def test_deleted_cache_directory_is_restored(minimal_project) -> None:
    store, project = _primed(minimal_project)
    expected = _files(project)
    shutil.rmtree(project.transcripts_dir())
    store.commit(project)
    assert _files(project) == expected


def test_archived_words_edit_rewrites_the_track_file(minimal_project, dump_spy) -> None:
    store, project = _primed(minimal_project)
    dump_spy.reset()
    track = project.transcript_data.per_track[0]
    track.archived_words.append(
        ArchivedTranscriptWord(ordinal=0, word=TranscriptWord(text="cut", start=0, end=1))
    )
    store.commit(project)
    assert dump_spy.tracks == ["host"]
    assert _files(project) == _fresh_dump(project)
    dump_spy.reset()
    track.archived_words[0].word.text = "cut again"
    store.commit(project)
    assert dump_spy.tracks == ["host"]
    assert _files(project) == _fresh_dump(project)


def test_language_edit_rewrites_the_track_file(minimal_project, dump_spy) -> None:
    store, project = _primed(minimal_project)
    dump_spy.reset()
    project.transcript_data.per_track[2].language = "de"
    store.commit(project)
    assert dump_spy.tracks == ["cohost"]
    assert b'"de"' in _files(project)["cohost.json"]


def test_new_store_instance_writes_nothing_when_bytes_match(minimal_project) -> None:
    _, project = _primed(minimal_project)
    before = _stamps(project)
    ProjectStore(minimal_project).commit(project)
    assert _stamps(project) == before


def test_stale_cache_file_stays_when_a_track_empties(minimal_project) -> None:
    store, project = _primed(minimal_project)
    stale = _files(project)["guest.json"]
    project.transcript_data.per_track[1].words.clear()
    store.commit(project)
    files = _files(project)
    assert files["guest.json"] == stale
    expected = _fresh_dump(project)
    assert {name: files[name] for name in expected} == expected

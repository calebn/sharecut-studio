from __future__ import annotations

import hashlib
import json
import wave
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.edits.review_triage import word_fingerprint
from podcast_mcp.mcp.server import resolve_triage_item_tool, triage_review_queue_tool
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.review_triage import ReviewTriageService
from podcast_mcp.util.coded_error import CodedValueError

SR = 16_000


@pytest.fixture(autouse=True)
def _dispatcher_grant():
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def _build(tmp_path: Path) -> Path:
    ws = tmp_path / "ep"
    (ws / "raw").mkdir(parents=True)
    noise = np.random.default_rng(1).normal(0, 0.001, SR * 6)
    with wave.open(str(ws / "raw" / "host.wav"), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((noise * 32767).astype("<i2").tobytes())
    project = EpisodeProject.create("word-ref", str(ws))
    project.tracks.append(
        Track(
            id="host",
            label="Host",
            speaker="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=6.0, sample_rate=SR, channels=1),
        )
    )
    project.clips.append(
        Clip(id="c", track_id="host", source_start=0.0, source_end=6.0, timeline_start=0.0)
    )
    project.transcripts.append(
        Transcript(
            track_id="host",
            language="en",
            words=[
                TranscriptWord(text="hello", start=0.2, end=0.7, confidence=0.95),
                TranscriptWord(text="grate", start=1.0, end=1.5, confidence=0.40),
                TranscriptWord(text="world", start=2.0, end=2.5, confidence=0.95),
            ],
        )
    )
    return save_project(project)


def _listed(path: Path) -> dict:
    bundle = json.loads(str(triage_review_queue_tool(str(path))))
    return next(i for i in bundle["items"] if i["text"] == "grate")


def _words(path: Path) -> list[tuple[str, bool]]:
    tr = load_project(path).transcript_for_track("host")
    assert tr is not None
    return [(w.text, w.suppressed) for w in tr.words]


def _edit_words(path: Path, fn) -> None:
    project = load_project(path)
    tr = project.transcript_for_track("host")
    assert tr is not None
    fn(tr)
    save_project(project)


def _resolve(path: Path, item_id: str, action: str = "suppress_word", **kw) -> dict:
    return json.loads(
        resolve_triage_item_tool(
            str(path), item_id=item_id, action=action, rationale="confirmed", **kw
        )
    )


def _insert_front(tr: Transcript) -> None:
    tr.words.insert(0, TranscriptWord(text="so", start=0.0, end=0.15, confidence=0.9))


def test_listing_carries_item_ref_and_keeps_item_id(tmp_path: Path) -> None:
    path = _build(tmp_path)
    item = _listed(path)
    assert item["item_id"] == "word:host:1"
    fingerprint = item["word_ref"]["fingerprint"]
    assert len(fingerprint) == 10
    assert item["item_ref"] == f"word:host:1#{fingerprint}"


@pytest.mark.parametrize(
    ("action", "extra"),
    [("keep_word", {}), ("suppress_word", {}), ("correct_word", {"replacement_text": "great"})],
)
def test_fresh_item_ref_resolves_and_reports_check(
    tmp_path: Path, action: str, extra: dict
) -> None:
    path = _build(tmp_path)
    res = _resolve(path, _listed(path)["item_ref"], action, **extra)
    assert res["fingerprint_checked"] is True
    assert res["word_index"] == 1


def _retime(tr: Transcript) -> None:
    tr.words[1] = tr.words[1].model_copy(update={"start": 1.2})


def _retext(tr: Transcript) -> None:
    tr.words[1] = tr.words[1].model_copy(update={"text": "great"})


def _drop_tail(tr: Transcript) -> None:
    del tr.words[1:]


@pytest.mark.parametrize("mutate", [_insert_front, _retime, _retext, _drop_tail])
def test_stale_item_ref_is_refused_and_transcript_unchanged(tmp_path: Path, mutate) -> None:
    path = _build(tmp_path)
    ref = _listed(path)["item_ref"]
    _edit_words(path, mutate)
    before = _words(path)
    with pytest.raises(CodedValueError) as exc_info:
        _resolve(path, ref)
    assert exc_info.value.code == "triage_item_stale"
    assert _words(path) == before


def test_bare_item_id_still_resolves_unchecked(tmp_path: Path) -> None:
    path = _build(tmp_path)
    res = _resolve(path, "word:host:1")
    assert res["fingerprint_checked"] is False
    assert res["text"] == "grate"


def test_bare_out_of_range_stays_not_found(tmp_path: Path) -> None:
    path = _build(tmp_path)
    with pytest.raises(CodedValueError) as exc_info:
        _resolve(path, "word:host:9")
    assert exc_info.value.code == "triage_item_not_found"


def test_expected_text_guards_bare_id(tmp_path: Path) -> None:
    path = _build(tmp_path)
    _edit_words(path, _insert_front)
    with pytest.raises(CodedValueError) as exc_info:
        _resolve(path, "word:host:1", expected_text="grate")
    assert exc_info.value.code == "triage_item_stale"
    assert ("hello", True) not in _words(path)


def test_expected_text_match_collapses_whitespace(tmp_path: Path) -> None:
    path = _build(tmp_path)
    res = _resolve(path, "word:host:1", expected_text="  grate ")
    assert res["fingerprint_checked"] is True


def test_malformed_fingerprint_is_invalid_arguments(tmp_path: Path) -> None:
    path = _build(tmp_path)
    with pytest.raises(CodedValueError) as exc_info:
        _resolve(path, "word:host:1#zz")
    assert exc_info.value.code == "invalid_arguments"


def test_audio_item_ids_accepts_item_ref(tmp_path: Path) -> None:
    path = _build(tmp_path)
    item = _listed(path)
    ws = ProjectWorkspace.open(str(path))
    bundle, clips = ReviewTriageService(ws).triage(
        limit=50, include_audio=True, audio_item_ids=[item["item_ref"]], max_audio_clips=1
    )
    assert len(clips) == 1
    assert bundle["audio_clips"][0]["item_id"] == "word:host:1"


@pytest.mark.parametrize("start", [float("nan"), float("inf"), float("-inf")])
def test_word_fingerprint_survives_a_non_finite_start(start: float) -> None:
    word = TranscriptWord(text="grate", start=start, end=1.5)
    assert len(word_fingerprint(word)) == 10
    assert word_fingerprint(word) == word_fingerprint(word)


def test_word_fingerprint_of_a_finite_start_is_unchanged() -> None:
    expected = hashlib.sha1(b"1000|grate", usedforsecurity=False).hexdigest()[:10]
    assert word_fingerprint(TranscriptWord(text="grate", start=1.0, end=1.5)) == expected

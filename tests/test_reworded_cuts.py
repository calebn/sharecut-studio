"""A waiting Tighten cut goes when the words it was found by change."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.reworded_cuts import dropping_reworded_cuts
from podcast_mcp.edits.transcript_correct import correct_phrase
from podcast_mcp.edits.transcript_precorrect import run_precorrect_transcript
from podcast_mcp.models import (
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.project.transcript_context import (
    ReplacementRule,
    SpeakerIdConfig,
    TranscriptContext,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import TranscriptService
from ripple_restore_helpers import build, workspace

pytestmark = pytest.mark.unscoped_ok

WORDS = [("so", 1.0), ("uh", 3.0), ("I", 4.0), ("I", 4.5), ("think", 5.0)]
REASONS = {
    "filler": ("filler:uh", 2.95, 3.35),
    "sound": ("filler:acoustic:possible_word", 6.0, 6.5),
    "pause": ("pause:1.60s", 1.5, 2.9),
    "twice": ("repetition:word:I", 3.95, 4.45),
    "restart": ("restart:phrase:so uh", 0.95, 3.35),
    "asked": ("nl:words", 2.95, 3.35),
}


def _words(*said: tuple[str, float]) -> list[TranscriptWord]:
    return [TranscriptWord(text=text, start=at, end=at + 0.3) for text, at in said]


@pytest.fixture
def project(tmp_path: Path) -> EpisodeProject:
    made = build(tmp_path)
    made.transcripts = [Transcript(track_id="host", words=_words(*WORDS))]
    made.edit_decisions = [
        EditDecision(
            id=name,
            type=EditDecisionType.REMOVE,
            track_id="host",
            start=start,
            end=end,
            reason=reason,
            applied=False,
        )
        for name, (reason, start, end) in REASONS.items()
    ]
    return made


def _again(ws: ProjectWorkspace, *said: tuple[str, float], muted: str | None = None) -> None:
    """Transcribe the track again, with an engine that hears *said*."""
    words = _words(*said)
    for word in words:
        word.suppressed = word.text == muted
    module = "podcast_mcp.services.document.transcript"
    with patch(f"{module}.TranscriptionEngine") as engine, patch(f"{module}.require_model"):
        engine.return_value.transcribe_all_dialogue.return_value = [
            Transcript(track_id="host", words=words)
        ]
        TranscriptService(ws).transcribe("host")


def _correct(ws: ProjectWorkspace, first: int, last: int, text: str) -> None:
    TranscriptService(ws).correct_phrase("host", first, last, text)


def _replace(ws: ProjectWorkspace) -> None:
    service = TranscriptService(ws)
    token = service.preview_transcript_replacement("uh", "huh").preview_token
    service.replace_transcript_matches("uh", "huh", token)


def _precorrect(ws: ProjectWorkspace) -> None:
    rules = TranscriptContext(
        replacements=[ReplacementRule("uh", "Uncle", "word")],
        speaker_id=SpeakerIdConfig(mode="never"),
    )
    ws.mutate(
        "before",
        "after",
        lambda p: run_precorrect_transcript(
            p, dry_run=False, context=rules, defaults=load_defaults()
        ),
    )


@pytest.mark.parametrize(
    ("change", "gone"),
    [
        (lambda ws: TranscriptService(ws).correct_word("host", 1, "Uncle"), {"filler"}),
        (lambda ws: TranscriptService(ws).correct_word("host", 1, "Uh,"), set()),
        (lambda ws: _correct(ws, 1, 2, "Uncle Ike"), {"filler", "twice"}),
        (_replace, {"filler"}),
        (_precorrect, {"filler"}),
        (lambda ws: _again(ws, *WORDS), set()),
        (lambda ws: _again(ws, *((text, at + 0.05) for text, at in WORDS)), set()),
        (lambda ws: _again(ws, WORDS[0], ("well", 2.0), *WORDS[1:]), {"pause"}),
        (lambda ws: _again(ws, WORDS[0], ("Thanks", 2.0), *WORDS[1:], muted="Thanks"), set()),
        (lambda ws: _again(ws, *WORDS, ("yes", 6.1)), {"sound"}),
    ],
)
def test_a_cut_goes_when_its_words_change(
    project: EpisodeProject,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    change: Callable[[ProjectWorkspace], None],
    gone: set[str],
) -> None:
    ws = workspace(project, monkeypatch, tmp_path)
    change(ws)
    assert {e.id for e in ws.project.edit_decisions} == set(REASONS) - gone


def test_a_word_that_was_cut_out_of_a_pause_does_not_come_back_for_it(
    project: EpisodeProject, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    [whole] = [c for c in project.clips if c.track_id == "host"]
    halves = [
        whole.model_copy(update={"source_end": 1.9}),
        whole.model_copy(update={"id": "h2", "source_start": 2.4, "timeline_start": 1.9}),
    ]
    project.timeline.clips = [*(c for c in project.clips if c is not whole), *halves]
    ws = workspace(project, monkeypatch, tmp_path)
    _again(ws, WORDS[0], ("hm", 2.0), *WORDS[1:])
    assert {e.id for e in ws.project.edit_decisions} == set(REASONS)


def test_an_applied_cut_and_another_track_keep_theirs(project: EpisodeProject) -> None:
    project.edit_decisions[0].applied = True
    project.edit_decisions[3].track_id = "guest"
    with dropping_reworded_cuts(project):
        correct_phrase(project, "host", 1, 2, "Uncle Ike")
    assert {e.id for e in project.edit_decisions} == set(REASONS)

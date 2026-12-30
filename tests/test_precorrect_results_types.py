from __future__ import annotations

import json
from pathlib import Path
from typing import get_type_hints

import pytest

from podcast_mcp.edits.transcript_precorrect import PrecorrectOutcome, PrecorrectResult
from podcast_mcp.project.store import TranscriptVocabularyRow, TranscriptVocabularyState
from podcast_mcp.project.transcript_context import (
    DEFAULT_PROMPT_PRIMER,
    AnalysisSettings,
    CrossTrackSettings,
    LearnedReplacement,
    LearnedRow,
    ReplacementRow,
    ReplacementRule,
    SkipSpan,
    SkipSpanRow,
    SpeakerIdSettings,
    TranscriptContext,
    TranscriptContextView,
    context_to_dict,
)
from podcast_mcp.services.media.transcript_precorrect import _vocabulary_response
from podcast_mcp.services.media.transcript_precorrect_results import TranscriptVocabularyView


def _keys(typed: type) -> list[str]:
    return list(get_type_hints(typed))


def test_typed_dicts_are_total():
    for typed in (
        TranscriptVocabularyView,
        TranscriptContextView,
        ReplacementRow,
        LearnedRow,
        SkipSpanRow,
        CrossTrackSettings,
        SpeakerIdSettings,
        AnalysisSettings,
        PrecorrectOutcome,
    ):
        assert typed.__optional_keys__ == frozenset()
        assert typed.__required_keys__ == frozenset(_keys(typed))


@pytest.mark.parametrize("enabled", [True, False])
def test_vocabulary_view_matches_the_wire_dict(enabled):
    ctx = TranscriptContext(
        terms=["Alpha"],
        guest_names=["Ada"],
        show_title="Show",
        vocabulary_revision="rev",
        transcribe={"initial_prompt": enabled, "initial_prompt_max_chars": 123},
    )
    state = TranscriptVocabularyState(
        workspace=Path("/nonexistent"),
        transcripts=(
            TranscriptVocabularyRow("host", "rev", True),
            TranscriptVocabularyRow("other", None, False),
        ),
        context={},
    )
    result = _vocabulary_response(ctx, state)
    assert type(result) is dict
    assert list(result) == _keys(TranscriptVocabularyView)
    assert result == {
        "terms": ["Alpha"],
        "guest_names": ["Ada"],
        "show_title": "Show",
        "prompt_limit": 123 if enabled else None,
        "prompt_primer": DEFAULT_PROMPT_PRIMER,
        "revision": "rev",
        "needs_retranscription": True,
        "edited_tracks": ["host"],
    }
    assert json.loads(json.dumps(result)) == result


def test_context_view_matches_context_to_dict():
    ctx = TranscriptContext(
        show_title="Show",
        terms=["Alpha"],
        replacements=[ReplacementRule(match="a", replace="b")],
        learned_replacements=[LearnedReplacement("id1", "c", "d", "word", "2026-01-01")],
        skip_spans=[SkipSpan(start_sec=1.0, end_sec=2.0)],
    )
    result = context_to_dict(ctx)
    assert type(result) is dict
    assert list(result) == _keys(TranscriptContextView)
    assert list(result["replacements"][0]) == _keys(ReplacementRow)
    assert list(result["learned_replacements"][0]) == _keys(LearnedRow)
    assert list(result["skip_spans"][0]) == _keys(SkipSpanRow)
    assert list(result["cross_track"]) == _keys(CrossTrackSettings)
    assert list(result["analysis"]) == _keys(AnalysisSettings)
    assert list(result["analysis"]["speaker_id"]) == _keys(SpeakerIdSettings)
    assert json.loads(json.dumps(result)) == result


def test_precorrect_outcome_matches_to_dict():
    result = PrecorrectResult(
        applied=True,
        glossary_applied=2,
        cross_track_applied=1,
        speaker_ran=False,
        speaker_skipped_reason="never",
        report_path=None,
        report={"rows": 3},
    ).to_dict()
    assert type(result) is dict
    assert list(result) == _keys(PrecorrectOutcome)
    assert result == {
        "applied": True,
        "glossary_applied": 2,
        "cross_track_applied": 1,
        "speaker_ran": False,
        "speaker_skipped_reason": "never",
        "report_path": None,
        "report": {"rows": 3},
    }
    assert json.loads(json.dumps(result)) == result

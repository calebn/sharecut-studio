from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any
from unittest.mock import patch

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.glossary_learn import learned_id
from podcast_mcp.edits.glossary_match import (
    TokenIndex,
    build_token_index,
    find_glossary_phrase_matches,
    find_glossary_word_matches,
)
from podcast_mcp.edits.glossary_plan import (
    apply_glossary_plan,
    count_glossary_hits,
    plan_glossary_fixes,
)
from podcast_mcp.edits.transcript_precorrect import (
    PrecorrectResult,
    _audibility_score,
    _bleed_stats,
    _pick_winner,
    _scan_garble_hits,
    _should_run_speaker,
    _text_similarity,
    run_cross_track_sync,
    run_glossary_pass,
    run_precorrect_transcript,
)
from podcast_mcp.engines.bleed_echo import EchoPairProfile
from podcast_mcp.models import EpisodeProject, Transcript, TranscriptWord
from podcast_mcp.project.transcript_context import (
    CrossTrackConfig,
    LearnedReplacement,
    ReplacementRule,
    SkipSpan,
    SpeakerIdConfig,
    TranscriptContext,
    replacement_match_key,
)


@dataclass
class RecordingProgress:
    events: list[dict[str, Any]] = field(default_factory=list)

    def start(self, task_id: str, label: str, total: int | None = None) -> None:
        self.events.append({"kind": "start", "task_id": task_id, "total": total})

    def update(
        self,
        task_id: str,
        current: int,
        *,
        total: int | None = None,
        message: str | None = None,
        phase: str | None = None,
    ) -> None:
        self.events.append(
            {
                "kind": "update",
                "task_id": task_id,
                "current": current,
                "message": message,
                "phase": phase,
            }
        )

    def message(self, task_id: str, text: str, *, phase: str | None = None) -> None:
        self.events.append({"kind": "message", "task_id": task_id, "text": text, "phase": phase})

    def end(self, task_id: str, *, message: str | None = None) -> None:
        self.events.append({"kind": "end", "task_id": task_id, "message": message})

    def fail(
        self,
        task_id: str,
        *,
        message: str | None = None,
        phase: str | None = None,
    ) -> None:
        self.events.append({"kind": "fail", "task_id": task_id, "message": message, "phase": phase})

    def cancel(self, task_id: str, *, message: str | None = None) -> None:
        self.events.append({"kind": "cancel", "task_id": task_id, "message": message})


def _bleed_path(source: str, bleed: str) -> EchoPairProfile:
    return EchoPairProfile(
        source_track_id=source,
        bleed_track_id=bleed,
        span_start=0.0,
        span_end=10.0,
        dominated_frames=100,
        copy_frames=40,
        consistent_frames=30,
        lag_ms=3.0,
        level_db=-18.0,
        examples=(1.0,),
        null_runs=8,
        null_copy_rate=0.05,
        null_consistent_rate=0.02,
    )


# Cross-track sync judges only pairs on a measured bleed pair (#774); the host/guest
# pairs these tests hand it sit on one.
_HOST_GUEST_MEASURED = patch(
    "podcast_mcp.engines.pcm_cache.TrackRmsCacheSet.echo_pairs",
    new=lambda self: [_bleed_path("guest", "host")],
)


def _ctx(**kwargs) -> TranscriptContext:
    base = TranscriptContext(
        replacements=[
            ReplacementRule("Pod Cast Name", "Podcast Name", "phrase"),
            ReplacementRule("teh", "the", "word"),
        ],
        preserve_tokens=["verdad"],
        filler_tokens=["um"],
        skip_spans=[SkipSpan(5.0, 10.0, "deferred")],
        speaker_id=SpeakerIdConfig(mode="never"),
    )
    for k, v in kwargs.items():
        setattr(base, k, v)
    return base


def test_glossary_pass_finds_phrase_and_word() -> None:
    p = EpisodeProject.create("precorrect", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="Pod", start=0.0, end=0.3),
                TranscriptWord(text="Cast", start=0.3, end=0.6),
                TranscriptWord(text="Name", start=0.6, end=1.0),
                TranscriptWord(text="teh", start=11.0, end=11.5),
                TranscriptWord(text="verdad", start=6.0, end=6.5),
            ],
        )
    ]
    report = run_glossary_pass(p, _ctx(), dry_run=True)
    assert report["count"] == 2
    kinds = {f["kind"] for f in report["fixes"]}
    assert kinds == {"phrase", "word"}


def test_glossary_ignores_empty_phrase_rule() -> None:
    p = EpisodeProject.create("precorrect", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="hello", start=0.0, end=0.5)],
        )
    ]
    ctx = _ctx(replacements=[ReplacementRule("", "ignored", "phrase")])
    report = run_glossary_pass(p, ctx, dry_run=True)
    assert report["count"] == 0


def test_glossary_homophone_phrase_replacement() -> None:
    p = EpisodeProject.create("precorrect", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="in", start=0.0, end=0.2),
                TranscriptWord(text="sight", start=0.2, end=0.5),
                TranscriptWord(text="fear", start=0.5, end=0.9),
            ],
        )
    ]
    ctx = _ctx(
        replacements=[
            ReplacementRule("in sight fear", "inciting fear", "phrase"),
        ]
    )
    report = run_glossary_pass(p, ctx, dry_run=False)
    assert report["count"] == 1
    assert p.transcripts[0].words[0].text == "inciting"
    assert p.transcripts[0].words[-1].text == "fear"


def test_glossary_skips_suppressed_words() -> None:
    p = EpisodeProject.create("precorrect", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(
                    text="teh",
                    start=11.0,
                    end=11.5,
                    suppressed=True,
                ),
            ],
        )
    ]
    report = run_glossary_pass(p, _ctx(), dry_run=True)
    assert report["count"] == 0


def test_glossary_skip_span_excludes_word() -> None:
    p = EpisodeProject.create("precorrect", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="teh", start=6.5, end=7.0)],
        )
    ]
    report = run_glossary_pass(p, _ctx(), dry_run=True)
    assert report["count"] == 0


def test_glossary_apply_mutates_transcript() -> None:
    p = EpisodeProject.create("precorrect", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="teh", start=11.0, end=11.5)],
        )
    ]
    run_glossary_pass(p, _ctx(), dry_run=False)
    assert p.transcripts[0].words[0].text == "the"


def test_text_similarity_substring() -> None:
    assert _text_similarity("truth", "of truth") >= 0.55


def test_text_similarity_rejects_short_char_substring() -> None:
    assert _text_similarity("I", "talking") < 0.55
    assert _text_similarity("talking", "I") < 0.55


def test_cross_track_sync_rejects_talking_to_i_lab_pair() -> None:
    """Regression: stretched guest 'talking' must not sync from host 'I'. The lab's
    caleb/lana pair has no measured bleed path, so the pair is two people talking:
    neither rewritten nor queued for review (#774)."""
    p = EpisodeProject.create("precorrect", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="caleb",
            words=[
                TranscriptWord(
                    text="I",
                    start=1606.74,
                    end=1607.32,
                    confidence=0.97,
                    audibility_status="audible",
                ),
            ],
        ),
        Transcript(
            track_id="lana",
            words=[
                TranscriptWord(
                    text="talking",
                    start=1595.94,
                    end=1606.16,
                    confidence=0.36,
                    audibility_status="audible",
                ),
            ],
        ),
    ]
    ctx = _ctx(cross_track=CrossTrackConfig(min_overlap_sec=0.1, min_similarity=0.55))
    pair = {
        "track_a": "caleb",
        "source_a": None,
        "word_index_a": 0,
        "text_a": "I",
        "start_a": 1606.74,
        "end_a": 1607.32,
        "status_a": "audible",
        "track_b": "lana",
        "source_b": None,
        "word_index_b": 0,
        "text_b": "talking",
        "start_b": 1595.94,
        "end_b": 1606.16,
        "status_b": "audible",
        "overlap_sec": 0.58,
        "text_match": False,
    }
    with patch(
        "podcast_mcp.edits.transcript_precorrect.overlap_duplicate_report",
        return_value={"pairs": [pair]},
    ):
        report = run_cross_track_sync(p, ctx, dry_run=False, defaults=load_defaults())

    assert report["count"] == 0
    assert p.transcripts[1].words[0].text == "talking"
    assert report["deferred_low_similarity"] == []


def test_speaker_gate_never() -> None:
    p = EpisodeProject.create("x", "/tmp")
    run, reason = _should_run_speaker(p, _ctx(), [])
    assert not run
    assert "never" in reason


def test_speaker_gate_auto_bleed() -> None:
    p = EpisodeProject.create("x", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="a",
            words=[
                TranscriptWord(
                    text="x",
                    start=float(i),
                    end=float(i) + 1,
                    audibility_status="bleed",
                )
                for i in range(60)
            ],
        )
    ]
    ctx = _ctx(speaker_id=SpeakerIdConfig(mode="auto", bleed_word_threshold=50))
    run, reason = _should_run_speaker(p, ctx, [])
    assert run
    assert reason == ""


def test_precorrect_dry_run_emits_progress(tmp_path) -> None:
    p = EpisodeProject.create("precorrect", str(tmp_path))
    p.ensure_dirs()
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="teh", start=1.0, end=1.5)],
        )
    ]
    ctx = _ctx()
    progress = RecordingProgress()
    result = run_precorrect_transcript(
        p,
        dry_run=True,
        context=ctx,
        progress=progress,
        defaults=load_defaults(),
    )
    task_ids = [e["task_id"] for e in progress.events if e["kind"] == "start"]
    assert "precorrect" in task_ids
    assert "precorrect-glossary" in task_ids
    assert any(e["kind"] == "message" for e in progress.events)
    assert result.report_path is not None


def test_precorrect_result_to_dict() -> None:
    result = PrecorrectResult(
        applied=True,
        glossary_applied=2,
        cross_track_applied=1,
        speaker_ran=True,
        report_path="/tmp/report.json",
    )
    data = result.to_dict()
    assert data["applied"] is True
    assert data["glossary_applied"] == 2
    assert data["report_path"] == "/tmp/report.json"


def test_text_similarity_edge_cases() -> None:
    assert _text_similarity("", "word") == 0.0
    assert _text_similarity("same", "same") == 1.0
    assert _text_similarity("cat", "dog") < 0.55


def test_audibility_score_and_pick_winner() -> None:
    assert _audibility_score("audible") == 3
    assert _audibility_score("deferred") == 2
    assert _audibility_score("bleed") == 1
    assert _audibility_score("inaudible") == 0
    assert _audibility_score(None) == 1

    pair = {
        "track_a": "host",
        "track_b": "guest",
        "status_a": "audible",
        "status_b": "bleed",
        "confidence_a": 0.9,
        "confidence_b": 0.9,
    }
    assert _pick_winner(pair, margin=0.15) == "host"

    tie = {
        "track_a": "host",
        "track_b": "guest",
        "status_a": "audible",
        "status_b": "audible",
        "confidence_a": 0.9,
        "confidence_b": 0.91,
    }
    assert _pick_winner(tie, margin=0.15) is None


def test_glossary_phrase_homophone_match_type() -> None:
    p = EpisodeProject.create("precorrect", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="logos", start=0.0, end=0.4),
                TranscriptWord(text="bible", start=0.4, end=0.8),
            ],
        )
    ]
    ctx = _ctx(
        replacements=[ReplacementRule("logos bible", "Logos Bible", "phrase")],
        preserve_tokens=[],
    )
    report = run_glossary_pass(p, ctx, dry_run=True)
    assert report["count"] == 1
    assert report["fixes"][0]["text"] == "Logos Bible"


def test_glossary_preserve_token_blocks_phrase_span() -> None:
    p = EpisodeProject.create("precorrect", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="keep", start=0.0, end=0.3),
                TranscriptWord(text="verdad", start=0.3, end=0.6),
                TranscriptWord(text="here", start=0.6, end=0.9),
            ],
        )
    ]
    ctx = _ctx(
        replacements=[ReplacementRule("keep verdad here", "kept", "phrase")],
        preserve_tokens=["verdad"],
    )
    report = run_glossary_pass(p, ctx, dry_run=True)
    assert report["count"] == 0


def test_glossary_pass_reports_progress_every_50_words() -> None:
    p = EpisodeProject.create("precorrect", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="word", start=float(i), end=float(i) + 0.1) for i in range(55)
            ],
        )
    ]
    progress = RecordingProgress()
    run_glossary_pass(p, _ctx(replacements=[]), dry_run=True, progress=progress)
    updates = [
        e
        for e in progress.events
        if e["kind"] == "update" and e["task_id"] == "precorrect-glossary"
    ]
    assert updates
    assert updates[-1]["current"] == 55


def test_scan_garble_hits_patterns() -> None:
    p = EpisodeProject.create("precorrect", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="@@@", start=0.0, end=0.3),
                TranscriptWord(text="ok", start=0.3, end=0.6),
                TranscriptWord(
                    text="@@@",
                    start=0.6,
                    end=0.9,
                    suppressed=True,
                ),
            ],
        )
    ]
    hits = _scan_garble_hits(p, ["[@#]+", "", "[", "ok"])
    texts = {h["text"] for h in hits}
    assert "@@@" in texts
    assert "ok" in texts
    assert len([h for h in hits if h["text"] == "@@@"]) == 1


def _two_track_words() -> tuple[EpisodeProject, TranscriptContext]:
    p = EpisodeProject.create("precorrect", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(
                    text="truth",
                    start=1.0,
                    end=1.5,
                    confidence=0.95,
                    audibility_status="audible",
                ),
            ],
        ),
        Transcript(
            track_id="guest",
            words=[
                TranscriptWord(
                    text="trooth",
                    start=1.1,
                    end=1.6,
                    confidence=0.4,
                    audibility_status="bleed",
                ),
            ],
        ),
    ]
    ctx = _ctx(cross_track=CrossTrackConfig(min_overlap_sec=0.1, min_similarity=0.55))
    return p, ctx


@_HOST_GUEST_MEASURED
def test_cross_track_sync_applies_winner_text() -> None:
    p, ctx = _two_track_words()
    pair = {
        "track_a": "host",
        "source_a": None,
        "word_index_a": 0,
        "text_a": "truth",
        "start_a": 1.0,
        "status_a": "audible",
        "track_b": "guest",
        "source_b": None,
        "word_index_b": 0,
        "text_b": "trooth",
        "start_b": 1.1,
        "status_b": "bleed",
        "overlap_sec": 0.4,
        "text_match": False,
    }
    with patch(
        "podcast_mcp.edits.transcript_precorrect.overlap_duplicate_report",
        return_value={"pairs": [pair]},
    ):
        report = run_cross_track_sync(p, ctx, dry_run=False, defaults=load_defaults())

    assert report["count"] == 1
    assert p.transcripts[1].words[0].text == "truth"
    assert report["fixes"][0]["winner_track"] == "host"


@_HOST_GUEST_MEASURED
def test_cross_track_sync_keeps_loser_evidence() -> None:
    p, ctx = _two_track_words()
    p.transcripts[1].words[0].alignment_score = 0.004
    p.transcripts[1].words[0].suspect_hallucination = True
    pair = {
        "track_a": "host",
        "source_a": None,
        "word_index_a": 0,
        "text_a": "truth",
        "start_a": 1.0,
        "status_a": "audible",
        "track_b": "guest",
        "source_b": None,
        "word_index_b": 0,
        "text_b": "trooth",
        "start_b": 1.1,
        "status_b": "bleed",
        "overlap_sec": 0.4,
        "text_match": False,
    }
    with patch(
        "podcast_mcp.edits.transcript_precorrect.overlap_duplicate_report",
        return_value={"pairs": [pair]},
    ):
        run_cross_track_sync(p, ctx, dry_run=False, defaults=load_defaults())

    w = p.transcripts[1].words[0]
    assert w.text == "truth"
    assert w.alignment_score == 0.004
    assert w.suspect_hallucination is True


def test_glossary_apply_keeps_evidence() -> None:
    p = EpisodeProject.create("precorrect", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(
                    text="teh",
                    start=11.0,
                    end=11.5,
                    alignment_score=0.004,
                    suspect_hallucination=True,
                )
            ],
        )
    ]
    run_glossary_pass(p, _ctx(), dry_run=False)
    word = p.transcripts[0].words[0]
    assert word.text == "the"
    assert word.alignment_score == 0.004
    assert word.suspect_hallucination is True


@_HOST_GUEST_MEASURED
def test_cross_track_sync_defers_low_similarity_bleed() -> None:
    p, ctx = _two_track_words()
    pair = {
        "track_a": "host",
        "source_a": None,
        "word_index_a": 0,
        "text_a": "alpha",
        "start_a": 1.0,
        "status_a": "audible",
        "track_b": "guest",
        "source_b": None,
        "word_index_b": 0,
        "text_b": "omega",
        "start_b": 1.1,
        "status_b": "bleed",
        "overlap_sec": 0.4,
        "text_match": False,
    }
    with patch(
        "podcast_mcp.edits.transcript_precorrect.overlap_duplicate_report",
        return_value={"pairs": [pair]},
    ):
        report = run_cross_track_sync(p, ctx, dry_run=True, defaults=load_defaults())

    assert report["count"] == 0
    assert len(report["deferred_low_similarity"]) == 1
    assert report["deferred_low_similarity"][0]["reason"] == "low_similarity"


@_HOST_GUEST_MEASURED
def test_cross_track_sync_defers_ambiguous_winner() -> None:
    p, ctx = _two_track_words()
    p.transcripts[0].words[0].confidence = 0.9
    p.transcripts[1].words[0].confidence = 0.91
    p.transcripts[1].words[0].audibility_status = "audible"
    pair = {
        "track_a": "host",
        "source_a": None,
        "word_index_a": 0,
        "text_a": "truth",
        "start_a": 1.0,
        "status_a": "audible",
        "track_b": "guest",
        "source_b": None,
        "word_index_b": 0,
        "text_b": "trooth",
        "start_b": 1.1,
        "status_b": "audible",
        "overlap_sec": 0.4,
        "text_match": False,
    }
    with patch(
        "podcast_mcp.edits.transcript_precorrect.overlap_duplicate_report",
        return_value={"pairs": [pair]},
    ):
        report = run_cross_track_sync(p, ctx, dry_run=True, defaults=load_defaults())

    assert report["count"] == 0
    assert report["deferred_low_similarity"][0]["reason"] == "ambiguous_audibility"


@_HOST_GUEST_MEASURED
def test_cross_track_sync_skips_filler_word() -> None:
    p, ctx = _two_track_words()
    p.transcripts[1].words[0].text = "um"
    ctx = _ctx(
        cross_track=CrossTrackConfig(min_overlap_sec=0.1),
        filler_tokens=["um"],
    )
    pair = {
        "track_a": "host",
        "source_a": None,
        "word_index_a": 0,
        "text_a": "truth",
        "start_a": 1.0,
        "status_a": "audible",
        "track_b": "guest",
        "source_b": None,
        "word_index_b": 0,
        "text_b": "trooth",
        "start_b": 1.1,
        "status_b": "bleed",
        "overlap_sec": 0.4,
        "text_match": False,
    }
    with patch(
        "podcast_mcp.edits.transcript_precorrect.overlap_duplicate_report",
        return_value={"pairs": [pair]},
    ):
        report = run_cross_track_sync(p, ctx, dry_run=True, defaults=load_defaults())

    assert report["count"] == 0
    assert report["deferred_low_similarity"] == []


def test_cross_track_sync_skips_skip_span() -> None:
    p, ctx = _two_track_words()
    ctx = _ctx(
        cross_track=CrossTrackConfig(min_overlap_sec=0.1),
        skip_spans=[SkipSpan(1.0, 2.0, "deferred")],
    )
    pair = {
        "track_a": "host",
        "source_a": None,
        "word_index_a": 0,
        "text_a": "truth",
        "start_a": 1.0,
        "status_a": "audible",
        "track_b": "guest",
        "source_b": None,
        "word_index_b": 0,
        "text_b": "trooth",
        "start_b": 1.1,
        "status_b": "bleed",
        "overlap_sec": 0.4,
        "text_match": False,
    }
    with patch(
        "podcast_mcp.edits.transcript_precorrect.overlap_duplicate_report",
        return_value={"pairs": [pair]},
    ):
        report = run_cross_track_sync(p, ctx, dry_run=True, defaults=load_defaults())

    assert report["count"] == 0
    assert report["deferred_low_similarity"] == []


def test_speaker_gate_always_and_ratio() -> None:
    p = EpisodeProject.create("x", "/tmp")
    run, reason = _should_run_speaker(p, _ctx(speaker_id=SpeakerIdConfig(mode="always")), [])
    assert run
    assert reason == ""

    p.transcripts = [
        Transcript(
            track_id="a",
            words=[
                TranscriptWord(
                    text="x",
                    start=float(i),
                    end=float(i) + 1,
                    audibility_status="bleed" if i == 0 else "audible",
                )
                for i in range(100)
            ],
        )
    ]
    ctx = _ctx(
        speaker_id=SpeakerIdConfig(
            mode="auto",
            bleed_word_threshold=200,
            bleed_ratio_threshold=0.01,
        )
    )
    run, reason = _should_run_speaker(p, ctx, [])
    assert run
    assert reason == ""

    run, reason = _should_run_speaker(
        p,
        _ctx(speaker_id=SpeakerIdConfig(mode="auto", bleed_word_threshold=200)),
        [{"reason": "low_similarity"}],
    )
    assert run
    assert reason == ""


def test_precorrect_builds_deferred_queue_and_garble_hits(tmp_path) -> None:
    p = EpisodeProject.create("precorrect", str(tmp_path))
    p.ensure_dirs()
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="@@@", start=1.0, end=1.5),
            ],
        ),
        Transcript(
            track_id="guest",
            words=[
                TranscriptWord(
                    text="trooth",
                    start=1.1,
                    end=1.6,
                    audibility_status="bleed",
                ),
            ],
        ),
    ]
    deferred_pair = {
        "track_a": "host",
        "track_b": "guest",
        "text_a": "alpha",
        "text_b": "omega",
        "start_a": 1.0,
        "similarity": 0.2,
        "reason": "low_similarity",
    }
    ctx = _ctx(
        garble_patterns=["[@#]+"],
        speaker_id=SpeakerIdConfig(mode="never"),
    )
    with patch(
        "podcast_mcp.edits.transcript_precorrect.run_cross_track_sync",
        return_value={"count": 0, "fixes": [], "deferred_low_similarity": [deferred_pair]},
    ):
        result = run_precorrect_transcript(p, dry_run=True, context=ctx, defaults=load_defaults())

    assert result.report["deferred_queue"]
    assert result.report["deferred_queue"][0]["kind"] == "low_similarity"
    assert result.report["garble_hits"][0]["text"] == "@@@"


def test_precorrect_enqueues_anomalous_word_duration(tmp_path) -> None:
    p = EpisodeProject.create("precorrect-timing", str(tmp_path))
    p.ensure_dirs()
    p.transcripts = [
        Transcript(
            track_id="lana",
            words=[
                TranscriptWord(text="don't", start=1.0, end=10.5),
            ],
        ),
    ]
    ctx = _ctx(speaker_id=SpeakerIdConfig(mode="never"))
    with patch(
        "podcast_mcp.edits.transcript_precorrect.run_cross_track_sync",
        return_value={"count": 0, "fixes": [], "deferred_low_similarity": []},
    ):
        result = run_precorrect_transcript(p, dry_run=True, context=ctx, defaults=load_defaults())

    kinds = [item["kind"] for item in result.report["deferred_queue"]]
    assert "anomalous_word_duration" in kinds
    item = next(
        x for x in result.report["deferred_queue"] if x["kind"] == "anomalous_word_duration"
    )
    assert item["text"] == "don't"
    assert item["duration_sec"] == 9.5
    assert item["end"] == 10.5
    assert p.transcripts[0].words[0].audibility_status is None


def test_precorrect_enqueues_an_overlong_word_for_refine(tmp_path) -> None:
    p = EpisodeProject.create("precorrect-overlong", str(tmp_path))
    p.ensure_dirs()
    p.transcripts = [
        Transcript(
            track_id="lana",
            words=[TranscriptWord(text="-huh.", start=1.0, end=2.5, overlong=True)],
        ),
    ]
    ctx = _ctx(speaker_id=SpeakerIdConfig(mode="never"))
    with patch(
        "podcast_mcp.edits.transcript_precorrect.run_cross_track_sync",
        return_value={"count": 0, "fixes": [], "deferred_low_similarity": []},
    ):
        result = run_precorrect_transcript(p, dry_run=True, context=ctx, defaults=load_defaults())

    assert [
        (x["kind"], x["text"], x["start"], x["end"]) for x in result.report["deferred_queue"]
    ] == [("anomalous_word_duration", "-huh.", 1.0, 2.5)]


def test_precorrect_apply_marks_anomalous_word_duration(tmp_path) -> None:
    p = EpisodeProject.create("precorrect-timing-apply", str(tmp_path))
    p.ensure_dirs()
    p.transcripts = [
        Transcript(
            track_id="lana",
            words=[
                TranscriptWord(text="don't", start=1.0, end=10.5),
            ],
        ),
    ]
    ctx = _ctx(speaker_id=SpeakerIdConfig(mode="never"))
    with patch(
        "podcast_mcp.edits.transcript_precorrect.run_cross_track_sync",
        return_value={"count": 0, "fixes": [], "deferred_low_similarity": []},
    ):
        result = run_precorrect_transcript(p, dry_run=False, context=ctx, defaults=load_defaults())

    kinds = [item["kind"] for item in result.report["deferred_queue"]]
    assert "anomalous_word_duration" in kinds
    assert p.transcripts[0].words[0].audibility_status == "deferred"


def test_cross_track_sync_skips_matching_text() -> None:
    p, ctx = _two_track_words()
    p.transcripts[1].words[0].text = "truth"
    pair = {
        "track_a": "host",
        "source_a": None,
        "word_index_a": 0,
        "text_a": "truth",
        "start_a": 1.0,
        "status_a": "audible",
        "track_b": "guest",
        "source_b": None,
        "word_index_b": 0,
        "text_b": "truth",
        "start_b": 1.1,
        "status_b": "bleed",
        "overlap_sec": 0.4,
        "text_match": False,
    }
    with patch(
        "podcast_mcp.edits.transcript_precorrect.overlap_duplicate_report",
        return_value={"pairs": [pair]},
    ):
        report = run_cross_track_sync(p, ctx, dry_run=True, defaults=load_defaults())

    assert report["count"] == 0


def test_precorrect_speaker_import_error(tmp_path) -> None:
    p = EpisodeProject.create("precorrect", str(tmp_path))
    p.ensure_dirs()
    p.transcripts = [
        Transcript(track_id="host", words=[TranscriptWord(text="hi", start=0.0, end=0.5)])
    ]
    ctx = _ctx(speaker_id=SpeakerIdConfig(mode="always"))
    with patch.dict("sys.modules", {"podcast_mcp.engines.speaker_id": None}):
        result = run_precorrect_transcript(p, dry_run=True, context=ctx, defaults=load_defaults())

    assert result.speaker_skipped_reason == "speaker recognition unavailable"
    assert (
        result.report["speaker_attribution"]["skipped_reason"] == "speaker recognition unavailable"
    )


def test_precorrect_speaker_model_missing_names_the_model_not_the_extra(tmp_path) -> None:
    from podcast_mcp.util.model_missing import ModelMissing

    p = EpisodeProject.create("precorrect", str(tmp_path))
    p.ensure_dirs()
    p.transcripts = [
        Transcript(track_id="host", words=[TranscriptWord(text="hi", start=0.0, end=0.5)])
    ]
    ctx = _ctx(speaker_id=SpeakerIdConfig(mode="always"))

    class _Missing(ModelMissing, ImportError):
        pass

    gone = _Missing(
        id="speaker-ecapa",
        model="speaker-ecapa",
        label="Speaker recognition",
        purpose="speaker recognition and split",
        size="~83 MB",
        size_bytes=None,
        command="podcast bootstrap --component speaker-ecapa",
        state="missing",
    )
    with patch("podcast_mcp.engines.speaker_id.run_speaker_attribution", side_effect=gone):
        result = run_precorrect_transcript(p, dry_run=True, context=ctx, defaults=load_defaults())

    assert result.speaker_ran is False
    assert result.speaker_skipped_reason == "speaker model not downloaded"
    assert result.report["speaker_attribution"]["skipped_reason"] == "speaker model not downloaded"


def test_precorrect_runs_speaker_attribution_when_available(tmp_path) -> None:
    p = EpisodeProject.create("precorrect", str(tmp_path))
    p.ensure_dirs()
    p.transcripts = [
        Transcript(track_id="host", words=[TranscriptWord(text="hi", start=0.0, end=0.5)])
    ]
    ctx = _ctx(speaker_id=SpeakerIdConfig(mode="always"))
    speaker_report = {"ran": True, "attributions_changed": 2, "skipped_reason": None}
    with patch(
        "podcast_mcp.engines.speaker_id.run_speaker_attribution",
        return_value=speaker_report,
    ):
        result = run_precorrect_transcript(p, dry_run=True, context=ctx, defaults=load_defaults())

    assert result.speaker_ran is True
    assert result.report["speaker_attribution"]["attributions_changed"] == 2


def test_precorrect_applied_flag_when_not_dry_run(tmp_path) -> None:
    p = EpisodeProject.create("precorrect", str(tmp_path))
    p.ensure_dirs()
    p.transcripts = [
        Transcript(track_id="host", words=[TranscriptWord(text="teh", start=11.0, end=11.5)])
    ]
    result = run_precorrect_transcript(p, dry_run=False, context=_ctx(), defaults=load_defaults())
    assert result.applied is True
    assert result.glossary_applied >= 1


def test_glossary_phrase_skips_suppressed_span() -> None:
    p = EpisodeProject.create("precorrect", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="Pod", start=0.0, end=0.3),
                TranscriptWord(text="Cast", start=0.3, end=0.6, suppressed=True),
                TranscriptWord(text="Name", start=0.6, end=1.0),
            ],
        )
    ]
    rule = ReplacementRule("Pod Cast Name", "Podcast Name", "phrase")
    hits = find_glossary_phrase_matches(p.transcripts[0].words, rule, set())
    assert hits == []


def test_glossary_homophone_match_type_normalizes() -> None:
    EpisodeProject.create("precorrect", "/tmp")
    words = [
        TranscriptWord(text="logos", start=0.0, end=0.4),
        TranscriptWord(text="bible", start=0.4, end=0.8),
    ]
    rule = ReplacementRule("logos bible", "Logos Bible", "homophone")
    hits = find_glossary_phrase_matches(words, rule, set())
    assert hits == [(0, 1, "Logos Bible")]


def test_glossary_word_finder_ignores_non_word_rules() -> None:
    words = [TranscriptWord(text="teh", start=0.0, end=0.5)]
    rule = ReplacementRule("teh", "the", "phrase")
    assert find_glossary_word_matches(words, rule, set()) == []


def test_bleed_stats_counts_reconciled_bleed_and_ignores_non_bleed_suppressed() -> None:
    p = EpisodeProject.create("x", "/tmp")
    assert _bleed_stats(p) == (0, 0.0)

    p.transcripts = [
        Transcript(
            track_id="a",
            words=[
                TranscriptWord(
                    text="inaudible_word",
                    start=0.0,
                    end=0.5,
                    suppressed=True,
                    audibility_status="inaudible",
                ),
                TranscriptWord(
                    text="ignored_bleed",
                    start=0.5,
                    end=1.0,
                    ignored=True,
                    suppressed=True,
                    audibility_status="bleed",
                ),
            ],
        )
    ]
    assert _bleed_stats(p) == (0, 0.0)

    p.transcripts[0].words.extend(
        [
            TranscriptWord(
                text="bleed_suppressed",
                start=1.0,
                end=1.5,
                suppressed=True,
                audibility_status="bleed",
            ),
            TranscriptWord(
                text="audible_word",
                start=1.5,
                end=2.0,
                suppressed=False,
                audibility_status="audible",
            ),
        ]
    )
    bleed_count, ratio = _bleed_stats(p)
    assert bleed_count == 1
    assert ratio == pytest.approx(0.5)


def test_speaker_gate_auto_counts_suppressed_reconciled_bleed() -> None:
    p = EpisodeProject.create("x", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(
                    text=f"b{i}",
                    start=float(i),
                    end=float(i) + 0.4,
                    suppressed=True,
                    audibility_status="bleed",
                )
                for i in range(5)
            ],
        )
    ]
    ctx = _ctx(
        speaker_id=SpeakerIdConfig(
            mode="auto",
            bleed_word_threshold=5,
            bleed_ratio_threshold=0.9,
        )
    )
    run, reason = _should_run_speaker(p, ctx, [])
    assert run is True
    assert reason == ""


def test_cross_track_sync_sees_suppressed_reconciled_bleed_words(tmp_path) -> None:
    from podcast_mcp.models import Clip, MediaAsset, Track, TrackRole

    p = EpisodeProject.create("x", str(tmp_path))
    p.ensure_dirs()
    (tmp_path / "raw").mkdir(exist_ok=True)
    for tid in ("host", "guest"):
        (tmp_path / "raw" / f"{tid}.wav").write_bytes(b"\x00" * 100)
        p.timeline.tracks.append(
            Track(
                id=tid,
                label=tid,
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=5.0),
            )
        )
        p.timeline.clips.append(
            Clip(id=f"c-{tid}", track_id=tid, source_start=0.0, source_end=5.0, timeline_start=0.0)
        )
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(
                    text="todae",
                    start=1.0,
                    end=1.5,
                    confidence=0.6,
                    suppressed=True,
                    audibility_status="bleed",
                ),
                TranscriptWord(
                    text="xyzzy",
                    start=2.0,
                    end=2.5,
                    confidence=0.6,
                    suppressed=True,
                    audibility_status="bleed",
                ),
            ],
        ),
        Transcript(
            track_id="guest",
            words=[
                TranscriptWord(
                    text="today",
                    start=1.0,
                    end=1.5,
                    confidence=0.95,
                    audibility_status="audible",
                ),
                TranscriptWord(
                    text="different",
                    start=2.0,
                    end=2.5,
                    confidence=0.95,
                    audibility_status="audible",
                ),
            ],
        ),
    ]
    rows = [
        {
            "track_id": "host",
            "source_id": None,
            "word_index": 0,
            "audibility_status": "bleed",
            "own_rms_db": -45.0,
        },
        {
            "track_id": "host",
            "source_id": None,
            "word_index": 1,
            "audibility_status": "bleed",
            "own_rms_db": -45.0,
        },
        {
            "track_id": "guest",
            "source_id": None,
            "word_index": 0,
            "audibility_status": "audible",
            "own_rms_db": -18.0,
        },
        {
            "track_id": "guest",
            "source_id": None,
            "word_index": 1,
            "audibility_status": "audible",
            "own_rms_db": -18.0,
        },
    ]
    with (
        _HOST_GUEST_MEASURED,
        patch(
            "podcast_mcp.edits.transcript_precorrect.compute_word_audibility_map",
            return_value=rows,
        ),
    ):
        report = run_cross_track_sync(p, _ctx(), dry_run=False, defaults=load_defaults())

    assert report["count"] == 1
    assert p.transcripts[0].words[0].text == "today"
    assert len(report["deferred_low_similarity"]) == 1
    assert report["deferred_low_similarity"][0]["reason"] == "low_similarity"


def test_speaker_gate_below_bleed_thresholds() -> None:
    p = EpisodeProject.create("x", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="a",
            words=[
                TranscriptWord(text="x", start=0.0, end=1.0, audibility_status="audible"),
            ],
        )
    ]
    ctx = _ctx(
        speaker_id=SpeakerIdConfig(
            mode="auto",
            bleed_word_threshold=50,
            bleed_ratio_threshold=0.5,
        )
    )
    run, reason = _should_run_speaker(p, ctx, [])
    assert not run
    assert "bleed below thresholds" in reason


def test_cross_track_sync_low_similarity_without_bleed_not_deferred() -> None:
    p, ctx = _two_track_words()
    pair = {
        "track_a": "host",
        "source_a": None,
        "word_index_a": 0,
        "text_a": "alpha",
        "start_a": 1.0,
        "status_a": "audible",
        "track_b": "guest",
        "source_b": None,
        "word_index_b": 0,
        "text_b": "omega",
        "start_b": 1.1,
        "status_b": "audible",
        "overlap_sec": 0.4,
        "text_match": False,
    }
    with patch(
        "podcast_mcp.edits.transcript_precorrect.overlap_duplicate_report",
        return_value={"pairs": [pair]},
    ):
        report = run_cross_track_sync(p, ctx, dry_run=True, defaults=load_defaults())

    assert report["count"] == 0
    assert report["deferred_low_similarity"] == []


@_HOST_GUEST_MEASURED
def test_cross_track_sync_guest_wins_and_mutates_host() -> None:
    p, ctx = _two_track_words()
    p.transcripts[0].words[0].text = "trooth"
    p.transcripts[0].words[0].audibility_status = "bleed"
    p.transcripts[0].words[0].confidence = 0.3
    p.transcripts[1].words[0].audibility_status = "audible"
    p.transcripts[1].words[0].confidence = 0.95
    pair = {
        "track_a": "host",
        "source_a": None,
        "word_index_a": 0,
        "text_a": "trooth",
        "start_a": 1.0,
        "status_a": "bleed",
        "track_b": "guest",
        "source_b": None,
        "word_index_b": 0,
        "text_b": "truth",
        "start_b": 1.1,
        "status_b": "audible",
        "overlap_sec": 0.4,
        "text_match": False,
    }
    with patch(
        "podcast_mcp.edits.transcript_precorrect.overlap_duplicate_report",
        return_value={"pairs": [pair]},
    ):
        report = run_cross_track_sync(p, ctx, dry_run=False, defaults=load_defaults())

    assert report["count"] == 1
    assert report["fixes"][0]["winner_track"] == "guest"
    assert p.transcripts[0].words[0].text == "truth"


def test_cross_track_sync_skips_invalid_loser_index() -> None:
    p, ctx = _two_track_words()
    pair = {
        "track_a": "host",
        "source_a": None,
        "word_index_a": 0,
        "text_a": "truth",
        "start_a": 1.0,
        "status_a": "audible",
        "track_b": "guest",
        "source_b": None,
        "word_index_b": 99,
        "text_b": "trooth",
        "start_b": 1.1,
        "status_b": "bleed",
        "overlap_sec": 0.4,
        "text_match": False,
    }
    with patch(
        "podcast_mcp.edits.transcript_precorrect.overlap_duplicate_report",
        return_value={"pairs": [pair]},
    ):
        report = run_cross_track_sync(p, ctx, dry_run=True, defaults=load_defaults())

    assert report["count"] == 0


@_HOST_GUEST_MEASURED
def test_cross_track_sync_reads_word_confidence_defaults() -> None:
    p, ctx = _two_track_words()
    p.transcripts[0].words[0].confidence = None
    p.transcripts[1].words[0].confidence = None
    pair = {
        "track_a": "host",
        "source_a": None,
        "word_index_a": 0,
        "text_a": "truth",
        "start_a": 1.0,
        "status_a": "audible",
        "track_b": "guest",
        "source_b": None,
        "word_index_b": 0,
        "text_b": "trooth",
        "start_b": 1.1,
        "status_b": "bleed",
        "overlap_sec": 0.4,
        "text_match": False,
    }
    with patch(
        "podcast_mcp.edits.transcript_precorrect.overlap_duplicate_report",
        return_value={"pairs": [pair]},
    ):
        report = run_cross_track_sync(p, ctx, dry_run=True, defaults=load_defaults())

    assert report["count"] == 1
    assert report["fixes"][0]["winner_track"] == "host"


def _overlap_pair(idx: int, *, low_sim: bool = False, ambiguous: bool = False) -> dict:
    text_a = "alpha" if low_sim else "truth"
    text_b = "omega" if low_sim else ("trooth" if not ambiguous else "truth")
    status_b = "audible" if ambiguous else "bleed"
    conf_b = 0.91 if ambiguous else 0.4
    return {
        "track_a": "host",
        "source_a": None,
        "word_index_a": 0,
        "text_a": text_a,
        "start_a": 1.0 + idx * 0.01,
        "status_a": "audible",
        "confidence_a": 0.9,
        "track_b": "guest",
        "source_b": None,
        "word_index_b": 0,
        "text_b": text_b,
        "start_b": 1.1 + idx * 0.01,
        "status_b": status_b,
        "confidence_b": conf_b,
        "overlap_sec": 0.4,
        "text_match": False,
    }


@_HOST_GUEST_MEASURED
def test_cross_track_sync_reports_progress_every_50_pairs() -> None:
    p, ctx = _two_track_words()
    pairs = [_overlap_pair(i) for i in range(50)]
    progress = RecordingProgress()
    with patch(
        "podcast_mcp.edits.transcript_precorrect.overlap_duplicate_report",
        return_value={"pairs": pairs},
    ):
        run_cross_track_sync(p, ctx, dry_run=True, progress=progress, defaults=load_defaults())

    updates = [
        e
        for e in progress.events
        if e["kind"] == "update" and e["task_id"] == "precorrect-cross-track"
    ]
    assert any(e["current"] == 50 for e in updates)


@_HOST_GUEST_MEASURED
def test_cross_track_sync_progress_on_low_similarity_batch() -> None:
    p, ctx = _two_track_words()
    pairs = [_overlap_pair(i, low_sim=True) for i in range(50)]
    progress = RecordingProgress()
    with patch(
        "podcast_mcp.edits.transcript_precorrect.overlap_duplicate_report",
        return_value={"pairs": pairs},
    ):
        run_cross_track_sync(p, ctx, dry_run=True, progress=progress, defaults=load_defaults())

    updates = [
        e
        for e in progress.events
        if e["kind"] == "update" and e["task_id"] == "precorrect-cross-track"
    ]
    assert any(e["current"] == 50 for e in updates)


def test_cross_track_sync_missing_track_skips_confidence() -> None:
    p, ctx = _two_track_words()
    p.transcripts = [p.transcripts[1]]
    pair = {
        "track_a": "host",
        "source_a": None,
        "word_index_a": 0,
        "text_a": "trooth",
        "start_a": 1.0,
        "status_a": "bleed",
        "track_b": "guest",
        "source_b": None,
        "word_index_b": 0,
        "text_b": "truth",
        "start_b": 1.1,
        "status_b": "audible",
        "overlap_sec": 0.4,
        "text_match": False,
    }
    with patch(
        "podcast_mcp.edits.transcript_precorrect.overlap_duplicate_report",
        return_value={"pairs": [pair]},
    ):
        report = run_cross_track_sync(p, ctx, dry_run=True, defaults=load_defaults())

    assert report["count"] == 0


@_HOST_GUEST_MEASURED
def test_cross_track_sync_progress_on_ambiguous_batch() -> None:
    p, ctx = _two_track_words()
    p.transcripts[0].words[0].confidence = 0.9
    p.transcripts[1].words[0].confidence = 0.91
    p.transcripts[1].words[0].audibility_status = "audible"
    pairs = []
    for i in range(50):
        pairs.append(
            {
                "track_a": "host",
                "source_a": None,
                "word_index_a": 0,
                "text_a": "truth",
                "start_a": 1.0 + i * 0.01,
                "status_a": "audible",
                "track_b": "guest",
                "source_b": None,
                "word_index_b": 0,
                "text_b": "trooth",
                "start_b": 1.1 + i * 0.01,
                "status_b": "audible",
                "overlap_sec": 0.4,
                "text_match": False,
            }
        )
    progress = RecordingProgress()
    with patch(
        "podcast_mcp.edits.transcript_precorrect.overlap_duplicate_report",
        return_value={"pairs": pairs},
    ):
        report = run_cross_track_sync(
            p, ctx, dry_run=True, progress=progress, defaults=load_defaults()
        )

    assert report["count"] == 0
    assert len(report["deferred_low_similarity"]) == 50
    updates = [
        e
        for e in progress.events
        if e["kind"] == "update" and e["task_id"] == "precorrect-cross-track"
    ]
    assert any(e["current"] == 50 for e in updates)


def test_glossary_homophone_mismatch_skipped() -> None:
    words = [
        TranscriptWord(text="hello", start=0.0, end=0.3),
        TranscriptWord(text="world", start=0.3, end=0.6),
    ]
    rule = ReplacementRule("goodbye earth", "farewell", "homophone")
    hits = find_glossary_phrase_matches(words, rule, set())
    assert hits == []


def _stretched_pair() -> dict:
    """Host 'I' (0.58 s) under a 10 s guest token: a duration mismatch with a stretched side."""
    return {
        "track_a": "host",
        "source_a": None,
        "word_index_a": 0,
        "text_a": "I",
        "start_a": 1606.74,
        "end_a": 1607.32,
        "status_a": "audible",
        "track_b": "guest",
        "source_b": None,
        "word_index_b": 0,
        "text_b": "talking",
        "start_b": 1595.94,
        "end_b": 1606.16,
        "status_b": "audible",
        "overlap_sec": 0.58,
        "text_match": False,
    }


def test_cross_track_sync_ignores_pairs_with_no_bleed_path() -> None:
    """The host/guest pair `test_cross_track_sync_applies_winner_text` fixes is left alone
    when no bleed path is measured between the two mics (#774)."""
    p, ctx = _two_track_words()
    pair = {
        "track_a": "host",
        "source_a": None,
        "word_index_a": 0,
        "text_a": "truth",
        "start_a": 1.0,
        "status_a": "audible",
        "track_b": "guest",
        "source_b": None,
        "word_index_b": 0,
        "text_b": "trooth",
        "start_b": 1.1,
        "status_b": "bleed",
        "overlap_sec": 0.4,
        "text_match": False,
    }
    with patch(
        "podcast_mcp.edits.transcript_precorrect.overlap_duplicate_report",
        return_value={"pairs": [pair]},
    ):
        report = run_cross_track_sync(p, ctx, dry_run=False, defaults=load_defaults())

    assert report == {"count": 0, "fixes": [], "deferred_low_similarity": []}
    assert p.transcripts[1].words[0].text == "trooth"


@_HOST_GUEST_MEASURED
def test_cross_track_sync_queues_a_stretched_word_once() -> None:
    """On a measured pair a stretched token is neither rewritten nor deferred per partner:
    `run_precorrect_transcript` queues it once as `anomalous_word_duration` (#774). A
    duration mismatch between two normal-length words is still deferred."""
    p, ctx = _two_track_words()
    normal = {
        **_stretched_pair(),
        "start_a": 1.0,
        "end_a": 2.2,
        "start_b": 1.9,
        "end_b": 2.1,
        "overlap_sec": 0.2,
    }
    with patch(
        "podcast_mcp.edits.transcript_precorrect.overlap_duplicate_report",
        return_value={"pairs": [_stretched_pair(), normal]},
    ):
        report = run_cross_track_sync(p, ctx, dry_run=True, defaults=load_defaults())

    assert report["count"] == 0
    assert [(d["reason"], d["start_a"]) for d in report["deferred_low_similarity"]] == [
        ("duration_mismatch", 1.0)
    ]


@_HOST_GUEST_MEASURED
def test_precorrect_queues_the_stretched_word_not_its_pairs(tmp_path) -> None:
    p = EpisodeProject.create("precorrect", str(tmp_path))
    p.ensure_dirs()
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="I", start=1606.74, end=1607.32, confidence=0.97)],
        ),
        Transcript(
            track_id="guest",
            words=[TranscriptWord(text="talking", start=1595.94, end=1606.16, confidence=0.36)],
        ),
    ]
    with patch(
        "podcast_mcp.edits.transcript_precorrect.overlap_duplicate_report",
        return_value={"pairs": [_stretched_pair()]},
    ):
        result = run_precorrect_transcript(
            p, dry_run=True, context=_ctx(), defaults=load_defaults()
        )

    assert result.report["deferred_queue"] == [
        {
            "kind": "anomalous_word_duration",
            "track_id": "guest",
            "word_index": 0,
            "text": "talking",
            "start": 1595.94,
            "end": 1606.16,
            "duration_sec": 10.22,
        }
    ]


def test_glossary_pass_fixes_the_take_that_holds_the_match() -> None:
    p = EpisodeProject.create("precorrect", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="host",
            source_id="take1",
            words=[TranscriptWord(text="hello", start=0.0, end=0.5)],
        ),
        Transcript(
            track_id="host",
            source_id="take2",
            words=[
                TranscriptWord(text="x", start=0.0, end=0.5),
                TranscriptWord(text="teh", start=11.0, end=11.5),
            ],
        ),
    ]
    report = run_glossary_pass(p, _ctx(), dry_run=False)
    assert report["count"] == 1
    assert [w.text for w in p.transcripts[0].words] == ["hello"]
    assert [w.text for w in p.transcripts[1].words] == ["x", "the"]


@_HOST_GUEST_MEASURED
def test_cross_track_sync_fixes_first_take_of_a_lane_with_only_explicit_takes() -> None:
    p, ctx = _two_track_words()
    guest = p.transcripts[1]
    guest.source_id = "takeA"
    p.transcripts.append(
        Transcript(
            track_id="guest",
            source_id="takeB",
            words=[TranscriptWord(text="other", start=40.0, end=40.4)],
        )
    )
    pair = {
        "track_a": "host",
        "source_a": None,
        "word_index_a": 0,
        "text_a": "truth",
        "start_a": 1.0,
        "status_a": "audible",
        "track_b": "guest",
        "source_b": "takeA",
        "word_index_b": 0,
        "text_b": "trooth",
        "start_b": 1.1,
        "status_b": "bleed",
        "overlap_sec": 0.4,
        "text_match": False,
    }
    with patch(
        "podcast_mcp.edits.transcript_precorrect.overlap_duplicate_report",
        return_value={"pairs": [pair]},
    ):
        report = run_cross_track_sync(p, ctx, dry_run=False, defaults=load_defaults())

    assert report["count"] == 1
    assert guest.words[0].text == "truth"
    assert p.transcripts[2].words[0].text == "other"


@pytest.mark.parametrize(
    "bad", ["a\x00b", "a\nb", "a\u200eb", "a\ufeffb", "a\u2060b", "a\U000e0001b"]
)
def test_set_vocabulary_rejects_control_newline_and_invisible_chars(
    minimal_project, bad: str
) -> None:
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.media.transcript_precorrect import TranscriptPrecorrectService
    from podcast_mcp.util.coded_error import CodedValueError

    svc = TranscriptPrecorrectService(ProjectWorkspace.open(minimal_project))
    with pytest.raises(CodedValueError):
        svc.set_vocabulary(terms=[bad], guest_names=[], base_revision=None)
    with pytest.raises(CodedValueError):
        svc.set_vocabulary(terms=[], guest_names=[bad], base_revision=None)


def test_set_vocabulary_preserves_zwj_and_zwnj(minimal_project) -> None:
    from podcast_mcp.services.app import ProjectWorkspace
    from podcast_mcp.services.media.transcript_precorrect import TranscriptPrecorrectService

    svc = TranscriptPrecorrectService(ProjectWorkspace.open(minimal_project))
    saved = svc.set_vocabulary(
        terms=["\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645"],
        guest_names=["\U0001f469\u200d\U0001f4bb"],
        base_revision=None,
    )
    assert saved["terms"] == ["\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645"]
    assert saved["guest_names"] == ["\U0001f469\u200d\U0001f4bb"]


def _glossary_project(*texts: str) -> EpisodeProject:
    p = EpisodeProject.create("precorrect", "/tmp")
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text=t, start=11.0 + i * 0.5, end=11.4 + i * 0.5)
                for i, t in enumerate(texts)
            ],
        )
    ]
    return p


def _glossary_ctx(*rules: ReplacementRule, preserve: list[str] | None = None) -> TranscriptContext:
    return _ctx(replacements=list(rules), preserve_tokens=preserve or [], skip_spans=[])


def test_glossary_word_rule_keeps_edge_punctuation() -> None:
    p = _glossary_project("the", "wazoo,", "said")
    ctx = _glossary_ctx(ReplacementRule("wazoo", "Wazzu", "word"))
    report = run_glossary_pass(p, ctx, dry_run=False)
    assert report["count"] == 1
    assert [w.text for w in p.transcripts[0].words] == ["the", "Wazzu,", "said"]


def test_glossary_word_rule_keeps_leading_and_trailing_punctuation() -> None:
    p = _glossary_project('"wazoo."')
    ctx = _glossary_ctx(ReplacementRule("wazoo", "Wazzu", "word"))
    run_glossary_pass(p, ctx, dry_run=False)
    assert p.transcripts[0].words[0].text == '"Wazzu."'


def test_glossary_replacement_with_own_punctuation_is_not_doubled() -> None:
    p = _glossary_project("teh,")
    ctx = _glossary_ctx(ReplacementRule("teh", "the.", "word"))
    run_glossary_pass(p, ctx, dry_run=False)
    assert p.transcripts[0].words[0].text == "the."


def test_glossary_phrase_rule_matches_punctuated_span() -> None:
    p = _glossary_project("in", "new", "york,", "today")
    ctx = _glossary_ctx(ReplacementRule("new york", "New York City", "phrase"))
    report = run_glossary_pass(p, ctx, dry_run=False)
    assert report["count"] == 1
    assert [w.text for w in p.transcripts[0].words] == ["in", "New", "York", "City,", "today"]


def test_glossary_phrase_rule_requires_interior_punctuation_to_match() -> None:
    p = _glossary_project("new,", "york")
    ctx = _glossary_ctx(ReplacementRule("new york", "New York", "phrase"))
    assert run_glossary_pass(p, ctx, dry_run=True)["count"] == 0


@pytest.mark.parametrize(
    ("match", "texts"),
    [("dr.", ["Dr."]), ("u.s.", ["U.S."]), ("new york.", ["new", "york."])],
)
def test_glossary_phrase_rule_with_edge_punctuation_in_match_still_matches(
    match: str, texts: list[str]
) -> None:
    p = _glossary_project("hi", *texts)
    ctx = _glossary_ctx(ReplacementRule(match, "X", "phrase"))
    assert run_glossary_pass(p, ctx, dry_run=True)["count"] == 1


def test_glossary_phrase_rule_with_edge_punctuation_in_match_keeps_interior_exact() -> None:
    p = _glossary_project("hi", "u", "s.")
    ctx = _glossary_ctx(ReplacementRule("u.s.", "X", "phrase"))
    assert run_glossary_pass(p, ctx, dry_run=True)["count"] == 0


def test_glossary_homophone_rule_matches_across_punctuation() -> None:
    p = _glossary_project("pie", "torch.")
    ctx = _glossary_ctx(ReplacementRule("pie torch", "PyTorch", "homophone"))
    run_glossary_pass(p, ctx, dry_run=False)
    assert [w.text for w in p.transcripts[0].words] == ["PyTorch."]


def test_glossary_noop_hit_is_not_proposed() -> None:
    p = _glossary_project("Wazzu,", "wazoo")
    ctx = _glossary_ctx(ReplacementRule("wazzu", "Wazzu", "word"))
    report = run_glossary_pass(p, ctx, dry_run=True)
    assert report["count"] == 0


def test_glossary_pass_converges_on_second_run() -> None:
    p = _glossary_project("wazoo,", "new", "york.")
    ctx = _glossary_ctx(
        ReplacementRule("wazoo", "Wazzu", "word"),
        ReplacementRule("new york", "New York", "phrase"),
    )
    assert run_glossary_pass(p, ctx, dry_run=False)["count"] == 2
    assert run_glossary_pass(p, ctx, dry_run=False)["count"] == 0
    assert [w.text for w in p.transcripts[0].words] == ["Wazzu,", "New", "York."]


def test_glossary_preserve_tokens_are_normalised() -> None:
    p = _glossary_project("wazoo,")
    ctx = _glossary_ctx(ReplacementRule("wazoo", "Wazzu", "word"), preserve=["Wazoo."])
    assert run_glossary_pass(p, ctx, dry_run=True)["count"] == 0


class _CountingList(list):
    """A list that tallies every element read from it, by index, slice or iteration."""

    def __init__(self, items: list[Any], reads: list[int]) -> None:
        super().__init__(items)
        self.reads = reads

    def __getitem__(self, key: Any) -> Any:
        got = super().__getitem__(key)
        self.reads[0] += len(got) if isinstance(key, slice) else 1
        return got

    def __iter__(self) -> Any:
        for item in super().__iter__():
            self.reads[0] += 1
            yield item


def test_glossary_many_rules_over_long_transcript_does_not_rescan_per_rule() -> None:
    # Counts reads of the words and their tokens instead of timing the pass, so runner
    # speed cannot fail it. Homophone rules are left out: they scan every start by design.
    p = _glossary_project(*(f"w{i % 500}" for i in range(50_000)))
    rules = [ReplacementRule(f"w{i}", f"W{i}", "word") for i in range(200)]
    rules += [ReplacementRule(f"w{i} w{i + 1}", f"P{i}", "phrase") for i in range(300, 400, 2)]
    reads = [0]
    words = _CountingList(p.transcripts[0].words, reads)
    # Plain assignment would copy into a new TranscriptWords and drop the counter.
    p.transcripts[0].__dict__["words"] = words

    def counting_index(words: list[TranscriptWord]) -> TokenIndex:
        index = build_token_index(words)
        return TokenIndex(_CountingList(index.tokens, reads), index.positions)

    with patch(
        "podcast_mcp.edits.transcript_precorrect.build_token_index", side_effect=counting_index
    ):
        report = run_glossary_pass(p, _glossary_ctx(*rules), dry_run=True)

    assert report["count"] == 200 * 100 + 50 * 100
    # One pass to index the words, then a few reads per hit. Rescanning per rule would
    # cost len(rules) * 50_000 = 12.5 million.
    assert 75_000 <= reads[0] < 500_000


_DIFFERENTIAL_CASES = [
    ("dr.", "Doctor", "phrase", ["Dr.", "Smith"], ["Doctor", "Smith"]),
    ("dr.", "Doctor", "phrase", ["Dr.,", "Smith"], ["Doctor,", "Smith"]),
    ("dr.", "Doctor", "word", ["Dr."], ["Doctor"]),
    ("u.s.", "US", "phrase", ["u.s."], ["US"]),
    ("new york.", "NYC", "phrase", ["new", "york."], ["NYC"]),
    ("new york.", "NYC", "phrase", ["new", "york,"], ["NYC,"]),
    ("new york.", "NYC", "phrase", ["new", "york.,"], ["NYC,"]),
    ("--", "X", "phrase", ["--"], ["X"]),
    ("--", "X", "word", ["--"], ["X"]),
    ("...", "X", "phrase", ["..."], ["X"]),
    ("(", "X", "phrase", ["("], ["X"]),
    ("(", "X", "word", ["("], ["X"]),
    ("--", "X", "phrase", ["..."], ["..."]),
    ("-- new", "N", "phrase", ["--", "new"], ["N"]),
    ("-- new", "N", "phrase", ["...", "new"], ["...", "new"]),
    ("wazoo", "Wazzu", "word", ["wazoo,"], ["Wazzu,"]),
    ("wazoo", "Wazzu", "word", ['"wazoo"'], ['"Wazzu"']),
    ("wazoo", "Wazzu", "word", ["(wazoo)"], ["(Wazzu)"]),
    ("wazoo", "Wazzu", "word", ["wazoo\u2014"], ["Wazzu\u2014"]),
    ("pie torch", "PyTorch", "homophone", ["pie", "torch."], ["PyTorch."]),
    ("wazoo", "Wazzu.", "word", ["wazoo,"], ["Wazzu."]),
    ("wazoo", "Wazzu", "word", ["wazoo"], ["Wazzu"]),
]


@pytest.mark.parametrize(("match", "repl", "kind", "texts", "expected"), _DIFFERENTIAL_CASES)
def test_glossary_edge_carry_differential(
    match: str, repl: str, kind: str, texts: list[str], expected: list[str]
) -> None:
    p = _glossary_project(*texts)
    run_glossary_pass(p, _glossary_ctx(ReplacementRule(match, repl, kind)), dry_run=False)
    assert [w.text for w in p.transcripts[0].words] == expected


def _learned_row(match: str, replace: str, match_type: str = "word") -> LearnedReplacement:
    return LearnedReplacement(
        learned_id(replacement_match_key(match), replace), match, replace, match_type, "2026-01-01"
    )


def _learned_ctx(*rows: LearnedReplacement, **kwargs: Any) -> TranscriptContext:
    return _ctx(learned_replacements=list(rows), skip_spans=[], **kwargs)


def test_learned_word_rule_fixes_and_marks_the_row() -> None:
    p = _glossary_project("the", "wazoo,", "said")
    report = run_glossary_pass(p, _learned_ctx(_learned_row("wazoo", "Wazzu")), dry_run=False)
    assert [w.text for w in p.transcripts[0].words] == ["the", "Wazzu,", "said"]
    assert report["fixes"][0]["learned"] is True


def test_hand_rule_rows_carry_no_learned_mark() -> None:
    p = _glossary_project("teh")
    report = run_glossary_pass(p, _ctx(skip_spans=[]), dry_run=True)
    assert "learned" not in report["fixes"][0]


def test_hand_rule_wins_over_learned_for_the_same_match() -> None:
    p = _glossary_project("wazoo")
    ctx = _learned_ctx(
        _learned_row("wazoo", "Wazzu"),
        replacements=[ReplacementRule("Wazoo", "Wazoo!", "word")],
    )
    report = run_glossary_pass(p, ctx, dry_run=False)
    assert [w.text for w in p.transcripts[0].words] == ["Wazoo!"]
    assert report["count"] == 1
    assert "learned" not in report["fixes"][0]


def test_learned_homophone_rule_matches_across_punctuation() -> None:
    p = _glossary_project("use", "pie", "torch.", "daily")
    ctx = _learned_ctx(_learned_row("pie torch", "PyTorch", "homophone"))
    report = run_glossary_pass(p, ctx, dry_run=False)
    assert report["fixes"][0]["learned"] is True
    assert [w.text for w in p.transcripts[0].words] == ["use", "PyTorch.", "daily"]


def test_learned_rule_skips_a_word_a_person_fixed() -> None:
    p = _glossary_project("wazoo", "wazoo", "wazoo")
    words = p.transcripts[0].words
    words[0].text_source = "person"
    words[1].confidence = 1.0
    words[1].alignment_score = 0.9
    words[2].confidence = 0.9
    report = run_glossary_pass(p, _learned_ctx(_learned_row("wazoo", "Wazzu")), dry_run=False)
    assert [w.text for w in words] == ["wazoo", "Wazzu", "Wazzu"]
    assert report["count"] == 2


def test_person_fix_guard_does_not_apply_to_hand_rules() -> None:
    p = _glossary_project("wazoo")
    p.transcripts[0].words[0].text_source = "person"
    run_glossary_pass(p, _glossary_ctx(ReplacementRule("wazoo", "Wazzu", "word")), dry_run=False)
    assert p.transcripts[0].words[0].text == "Wazzu"


def test_learned_phrase_hit_is_skipped_when_any_word_is_person_fixed() -> None:
    p = _glossary_project("pie", "torch")
    p.transcripts[0].words[1].text_source = "person"
    ctx = _learned_ctx(_learned_row("pie torch", "PyTorch", "homophone"))
    assert run_glossary_pass(p, ctx, dry_run=False)["count"] == 0


def test_learned_rule_second_run_finds_nothing() -> None:
    p = _glossary_project("the", "wazoo,", "pie", "torch")
    ctx = _learned_ctx(
        _learned_row("wazoo", "Wazzu"), _learned_row("pie torch", "PyTorch", "homophone")
    )
    assert run_glossary_pass(p, ctx, dry_run=False)["count"] == 2
    assert run_glossary_pass(p, ctx, dry_run=False)["count"] == 0


def test_normalised_preserve_token_blocks_a_learned_rule() -> None:
    p = _glossary_project("wazoo")
    ctx = _learned_ctx(_learned_row("wazoo", "Wazzu"), preserve_tokens=["Wazoo"])
    assert run_glossary_pass(p, ctx, dry_run=False)["count"] == 0


def test_glossary_rules_order_and_flags() -> None:
    ctx = TranscriptContext(
        replacements=[ReplacementRule("teh", "the", "word")],
        learned_replacements=[
            _learned_row("wazoo", "Wazzu"),
            _learned_row("pie torch", "PyTorch", "homophone"),
            _learned_row("TEH", "Teh"),
        ],
    )
    rules = ctx.glossary_rules()
    assert [(r.match, r.learned) for r in rules] == [
        ("pie torch", True),
        ("teh", False),
        ("wazoo", True),
    ]


def test_hand_rule_with_same_match_key_drops_learned_row() -> None:
    ctx = TranscriptContext(
        replacements=[ReplacementRule("wazoo", "Wazzu", "word")],
        learned_replacements=[
            _learned_row("wazoo", "Wazu"),
            _learned_row("Wazoo", "Wazuu"),
            _learned_row("pie torch", "PyTorch", "homophone"),
        ],
    )
    assert [(r.match, r.replace, r.learned) for r in ctx.glossary_rules()] == [
        ("pie torch", "PyTorch", True),
        ("wazoo", "Wazzu", False),
    ]


def test_overlapping_learned_homophones_do_not_delete_a_word() -> None:
    p = _glossary_project("use", "pie", "torch", "light", "daily")
    ctx = _learned_ctx(
        _learned_row("pie torch", "PyTorch", "homophone"),
        _learned_row("torch light", "Torchlight", "homophone"),
    )
    report = run_glossary_pass(p, ctx, dry_run=False)
    assert [w.text for w in p.transcripts[0].words] == ["use", "PyTorch", "light", "daily"]
    assert report["count"] == 1


def test_overlapping_phrase_and_word_rule_count_once() -> None:
    p = _glossary_project("pie", "torch,")
    ctx = _learned_ctx(
        _learned_row("pie torch", "PyTorch", "homophone"), _learned_row("torch", "Torch2")
    )
    report = run_glossary_pass(p, ctx, dry_run=False)
    assert [w.text for w in p.transcripts[0].words] == ["PyTorch,"]
    assert report["count"] == 1


def test_learned_row_cycling_with_a_hand_rule_is_inactive_and_runs_agree() -> None:
    ctx = _learned_ctx(
        _learned_row("wazoo", "Wazzu"),
        replacements=[ReplacementRule("wazzu", "Wazoo", "word")],
    )
    assert [(r.match, r.learned) for r in ctx.glossary_rules()] == [("wazzu", False)]
    p = _glossary_project("Wazzu")
    p.transcripts[0].words[0].alignment_score = 0.5
    texts = []
    for _ in range(2):
        run_glossary_pass(p, ctx, dry_run=False)
        texts.append(p.transcripts[0].words[0].text)
    assert texts[0] == texts[1]


def _texts(p: EpisodeProject, index: int = 0) -> list[str]:
    return [w.text for w in p.transcripts[index].words]


def test_plan_only_learned_writes_only_learned_hits() -> None:
    p = _glossary_project("teh", "wazoo", "again")
    ctx = _learned_ctx(
        _learned_row("wazoo", "Wazzu"), replacements=[ReplacementRule("teh", "the", "word")]
    )
    plan = plan_glossary_fixes(p, ctx, only_learned=True)
    assert plan.count == 1 and plan.held_back == 0
    apply_glossary_plan(plan)
    assert _texts(p) == ["teh", "Wazzu", "again"]


def test_plan_only_learned_lets_a_hand_span_block_an_overlapping_learned_hit() -> None:
    p = _glossary_project("pie", "torch")
    ctx = _learned_ctx(
        _learned_row("torch", "Torch2"),
        replacements=[ReplacementRule("pie torch", "PyTorch", "homophone")],
    )
    plan = plan_glossary_fixes(p, ctx, only_learned=True)
    assert plan.count == 0
    assert _texts(p) == ["pie", "torch"]


def _echo_project(
    visible: tuple[str, ...],
    twin: tuple[str, ...],
    *,
    dominant: str = "host",
    twin_offset: float = 0.0,
    ignored: bool = False,
) -> EpisodeProject:
    p = _glossary_project(*visible)
    p.transcripts.append(
        Transcript(
            track_id="guest",
            words=[
                TranscriptWord(
                    text=t,
                    start=11.0 + twin_offset + i * 0.5,
                    end=11.4 + twin_offset + i * 0.5,
                    suppressed=True,
                    audibility_status="bleed",
                    dominant_track=dominant,
                    audibility_locked=True,
                    ignored=ignored,
                )
                for i, t in enumerate(twin)
            ],
        )
    )
    return p


def test_a_suppressed_bleed_twin_is_rewritten_and_stays_suppressed_without_being_counted() -> None:
    p = _echo_project(("so", "wazoo,"), ("so", "Wazoo."))
    plan = plan_glossary_fixes(p, _learned_ctx(_learned_row("wazoo", "Wazzu")), only_learned=True)
    assert (plan.count, plan.bleed_count) == (1, 1)
    assert [t.transcript.track_id for t in plan.transcripts if t.count] == ["host"]
    apply_glossary_plan(plan)
    assert _texts(p, 0) == ["so", "Wazzu,"]
    assert _texts(p, 1) == ["so", "Wazzu."]
    twin = p.transcripts[1].words[1]
    assert (twin.suppressed, twin.audibility_status, twin.dominant_track) == (True, "bleed", "host")
    assert twin.audibility_locked is True


def test_a_bleed_twin_is_left_alone_when_it_is_not_this_speakers_bleed() -> None:
    ctx = _learned_ctx(_learned_row("wazoo", "Wazzu"))
    for project in (
        _echo_project(("wazoo",), ("wazoo",), dominant="third"),
        _echo_project(("wazoo",), ("wazoo",), twin_offset=5.0),
        _echo_project(("wazoo",), ("wazoo",), ignored=True),
    ):
        plan = plan_glossary_fixes(project, ctx, only_learned=True)
        apply_glossary_plan(plan)
        assert (plan.count, plan.bleed_count) == (1, 0)
        assert _texts(project, 1) == ["wazoo"]


def test_a_two_word_bleed_twin_of_a_phrase_hit_is_rebuilt_still_suppressed() -> None:
    p = _echo_project(("use", "pie", "torch"), ("pie", "torch"))
    p.transcripts[1].words[0].start = 11.5
    p.transcripts[1].words[0].end = 11.9
    p.transcripts[1].words[1].start = 12.0
    p.transcripts[1].words[1].end = 12.4
    ctx = _learned_ctx(_learned_row("pie torch", "PyTorch", "homophone"))
    plan = plan_glossary_fixes(p, ctx, only_learned=True)
    assert (plan.count, plan.bleed_count) == (1, 1)
    apply_glossary_plan(plan)
    assert _texts(p, 1) == ["PyTorch"]
    twin = p.transcripts[1].words[0]
    assert (twin.suppressed, twin.audibility_status, twin.dominant_track) == (True, "bleed", "host")
    assert (twin.start, twin.end) == (11.5, 12.4)


def test_a_bleed_twin_of_an_equal_length_phrase_keeps_each_words_timing() -> None:
    p = _echo_project(("pie", "torch"), ("pie", "torch"))
    ctx = _learned_ctx(_learned_row("pie torch", "Py Torch", "homophone"))
    apply_glossary_plan(plan_glossary_fixes(p, ctx, only_learned=True))
    assert _texts(p, 1) == ["Py", "Torch"]
    assert [(w.start, w.suppressed) for w in p.transcripts[1].words] == [(11.0, True), (11.5, True)]


def test_the_plan_token_changes_when_only_a_bleed_twin_changes() -> None:
    ctx = _learned_ctx(_learned_row("wazoo", "Wazzu"))
    with_twin = plan_glossary_fixes(_echo_project(("wazoo",), ("wazoo",)), ctx, only_learned=True)
    without = plan_glossary_fixes(_echo_project(("wazoo",), ("so",)), ctx, only_learned=True)
    assert with_twin.token != without.token


def test_the_glossary_pass_leaves_bleed_twins_to_cross_track_sync() -> None:
    p = _echo_project(("wazoo",), ("wazoo",))
    report = run_glossary_pass(p, _learned_ctx(_learned_row("wazoo", "Wazzu")), dry_run=False)
    assert [row["track_id"] for row in report["fixes"]] == ["host"]
    assert _texts(p, 1) == ["wazoo"]


def test_two_learned_rules_over_one_person_fixed_word_hold_back_one_place() -> None:
    p = _glossary_project("pie", "torch")
    p.transcripts[0].words[1].text_source = "person"
    ctx = _learned_ctx(
        _learned_row("torch", "Torch2"), _learned_row("pie torch", "PyTorch", "homophone")
    )
    assert plan_glossary_fixes(p, ctx, only_learned=True).held_back == 1


def test_two_separate_person_fixed_words_hold_back_two_places() -> None:
    p = _glossary_project("wazoo", "so", "wazoo")
    for i in (0, 2):
        p.transcripts[0].words[i].text_source = "person"
    plan = plan_glossary_fixes(p, _learned_ctx(_learned_row("wazoo", "Wazzu")), only_learned=True)
    assert plan.held_back == 2


def test_plan_counts_a_person_fix_as_held_back() -> None:
    p = _glossary_project("wazoo", "wazoo")
    p.transcripts[0].words[0].text_source = "person"
    plan = plan_glossary_fixes(p, _learned_ctx(_learned_row("wazoo", "Wazzu")), only_learned=True)
    assert (plan.count, plan.held_back) == (1, 1)


def test_plan_skips_suppressed_words_skip_spans_and_preserved_tokens() -> None:
    p = _glossary_project("wazoo", "wazoo", "wazoo", "wazoo")
    words = p.transcripts[0].words
    words[0].suppressed = True
    ctx = _ctx(
        learned_replacements=[_learned_row("wazoo", "Wazzu")],
        skip_spans=[SkipSpan(start_sec=words[1].start, end_sec=words[1].start + 0.1)],
    )
    plan = plan_glossary_fixes(p, ctx, only_learned=True)
    assert [item["word_index"] for item in plan.transcripts[0].word_fixes] == [2, 3]
    preserved = plan_glossary_fixes(
        p, _learned_ctx(_learned_row("wazoo", "Wazzu"), preserve_tokens=["wazoo"])
    )
    assert preserved.count == 0


def test_an_ignored_word_is_skipped_by_word_and_phrase_rules_and_counted_the_same() -> None:
    p = _glossary_project("wazoo", "wazoo", "pie", "torch")
    words = p.transcripts[0].words
    words[0].ignored = True
    words[3].ignored = True
    word_rule = ReplacementRule("wazoo", "Wazzu", "word", learned=True)
    phrase_rule = ReplacementRule("pie torch", "PyTorch", "homophone", learned=True)
    ctx = _learned_ctx(
        _learned_row("wazoo", "Wazzu"), _learned_row("pie torch", "PyTorch", "homophone")
    )
    plan = plan_glossary_fixes(p, ctx, only_learned=True)
    assert [item["word_index"] for item in plan.transcripts[0].word_fixes] == [1]
    assert plan.transcripts[0].phrases == []
    assert count_glossary_hits(p, ctx, word_rule) == 1
    assert count_glossary_hits(p, ctx, phrase_rule) == 0
    apply_glossary_plan(plan)
    assert _texts(p) == ["wazoo", "Wazzu", "pie", "torch"]
    assert words[0].ignored is True


def test_a_phrase_fix_keeps_the_audibility_lock_of_the_words_it_replaces() -> None:
    p = _glossary_project("use", "pie", "torch", "daily")
    p.transcripts[0].words[1].audibility_locked = True
    ctx = _learned_ctx(_learned_row("pie torch", "PyTorch", "homophone"))
    apply_glossary_plan(plan_glossary_fixes(p, ctx, only_learned=True))
    assert _texts(p) == ["use", "PyTorch", "daily"]
    assert p.transcripts[0].words[1].audibility_locked is True
    assert p.transcripts[0].words[0].audibility_locked is False


def test_a_second_plan_after_applying_finds_nothing() -> None:
    p = _glossary_project("the", "wazoo,", "pie", "torch")
    ctx = _learned_ctx(
        _learned_row("wazoo", "Wazzu"), _learned_row("pie torch", "PyTorch", "homophone")
    )
    first = plan_glossary_fixes(p, ctx, only_learned=True)
    assert first.count == 2
    apply_glossary_plan(first)
    second = plan_glossary_fixes(p, ctx, only_learned=True)
    assert second.count == 0
    assert second.token != first.token


def test_plan_token_changes_with_the_text_the_plan_would_change() -> None:
    ctx = _learned_ctx(_learned_row("wazoo", "Wazzu"))
    a = plan_glossary_fixes(_glossary_project("so", "wazoo"), ctx, only_learned=True)
    b = plan_glossary_fixes(_glossary_project("so", "wazoo"), ctx, only_learned=True)
    c = plan_glossary_fixes(_glossary_project("so", "wazoo", "wazoo"), ctx, only_learned=True)
    assert a.token == b.token != c.token


def test_plan_writes_to_the_take_it_scanned_on_a_lane_with_two_takes() -> None:
    p = _glossary_project("wazoo")
    p.transcripts = [
        Transcript(
            track_id="host",
            source_id=source_id,
            words=[TranscriptWord(text=text, start=0.0, end=0.4)],
        )
        for source_id, text in (("take-a", "so"), ("take-b", "wazoo"))
    ]
    plan = plan_glossary_fixes(p, _learned_ctx(_learned_row("wazoo", "Wazzu")), only_learned=True)
    apply_glossary_plan(plan)
    assert _texts(p, 0) == ["so"]
    assert _texts(p, 1) == ["Wazzu"]
    assert [row["source_id"] for row in plan.rows()] == ["take-b"]


def test_plan_applies_to_two_source_less_transcripts_on_one_lane() -> None:
    p = _glossary_project("wazoo")
    p.transcripts = [
        Transcript(track_id="host", words=[TranscriptWord(text="wazoo", start=0.0, end=0.4)]),
        Transcript(track_id="host", words=[TranscriptWord(text="wazoo", start=5.0, end=5.4)]),
    ]
    plan = plan_glossary_fixes(p, _learned_ctx(_learned_row("wazoo", "Wazzu")), only_learned=True)
    apply_glossary_plan(plan)
    assert _texts(p, 0) == ["Wazzu"] and _texts(p, 1) == ["Wazzu"]


def test_glossary_pass_fix_rows_carry_the_source_id() -> None:
    p = _glossary_project("wazoo")
    p.transcripts[0].source_id = "take-a"
    report = run_glossary_pass(p, _learned_ctx(_learned_row("wazoo", "Wazzu")), dry_run=True)
    assert report["fixes"][0]["source_id"] == "take-a"


def test_a_deliberate_bleed_twin_is_untouched_and_counted() -> None:
    p = _echo_project(("so", "wazoo,"), ("so", "Wazoo."))
    p.transcripts[1].words[1].text_source = "person"
    p.transcripts[1].words[1].confidence = 1.0
    plan = plan_glossary_fixes(p, _learned_ctx(_learned_row("wazoo", "Wazzu")), only_learned=True)
    assert (plan.count, plan.bleed_count, plan.held_back, plan.held_back_unknown) == (1, 0, 1, 0)
    apply_glossary_plan(plan)
    assert _texts(p, 1) == ["so", "Wazoo."]
    p = _echo_project(("so", "wazoo,"), ("so", "Wazoo."))
    p.transcripts[1].words[1].text_source = "unknown"
    plan = plan_glossary_fixes(p, _learned_ctx(_learned_row("wazoo", "Wazzu")), only_learned=True)
    assert (plan.held_back, plan.held_back_unknown) == (1, 1)


def test_count_glossary_hits_agrees_with_the_plan_on_deliberate_words() -> None:
    p = _glossary_project("wazoo", "wazoo", "wazoo", "wazoo")
    words = p.transcripts[0].words
    words[0].text_source = "person"
    words[1].text_source = "unknown"
    words[2].text_source = "auto"
    ctx = _learned_ctx(_learned_row("wazoo", "Wazzu"))
    plan = plan_glossary_fixes(p, ctx, only_learned=True)
    assert (
        count_glossary_hits(p, ctx, ReplacementRule("wazoo", "Wazzu", "word", learned=True))
        == plan.count
        == 2
    )
    assert plan.held_back == 2


def test_the_glossary_pass_marks_its_writes_auto_and_leaves_a_hand_rule_over_a_person_protected() -> (
    None
):
    p = _glossary_project("teh", "teh")
    p.transcripts[0].words[1].text_source = "person"
    run_glossary_pass(p, _glossary_ctx(ReplacementRule("teh", "the", "word")), dry_run=False)
    assert [(w.text, w.text_source) for w in p.transcripts[0].words] == [
        ("the", "auto"),
        ("the", "person"),
    ]


@_HOST_GUEST_MEASURED
def test_cross_track_sync_leaves_a_deliberate_loser_and_reports_it_deferred() -> None:
    p, ctx = _two_track_words()
    p.transcripts[1].words[0].text_source = "person"
    pair = {
        "track_a": "host",
        "source_a": None,
        "word_index_a": 0,
        "text_a": "truth",
        "start_a": 1.0,
        "status_a": "audible",
        "track_b": "guest",
        "source_b": None,
        "word_index_b": 0,
        "text_b": "trooth",
        "start_b": 1.1,
        "status_b": "bleed",
        "overlap_sec": 0.4,
        "text_match": False,
    }
    with patch(
        "podcast_mcp.edits.transcript_precorrect.overlap_duplicate_report",
        return_value={"pairs": [pair]},
    ):
        report = run_cross_track_sync(p, ctx, dry_run=False, defaults=load_defaults())
    assert report["count"] == 0
    assert p.transcripts[1].words[0].text == "trooth"
    assert [row["reason"] for row in report["deferred_low_similarity"]] == ["deliberate"]
    p.transcripts[1].words[0].text_source = "asr"
    with patch(
        "podcast_mcp.edits.transcript_precorrect.overlap_duplicate_report",
        return_value={"pairs": [pair]},
    ):
        report = run_cross_track_sync(p, ctx, dry_run=False, defaults=load_defaults())
    assert report["count"] == 1
    assert p.transcripts[1].words[0].text_source == "auto"

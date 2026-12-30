from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from pause_policy_public_helpers import RATE, voice, write_wav
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.cut_policy import review_fields
from podcast_mcp.edits.pause_floor import peer_speech_indexes
from podcast_mcp.edits.tighten import propose_tighten_edits
from podcast_mcp.edits.tighten.apply import _resolve_analyzed_cuts
from podcast_mcp.edits.tighten.candidate import _AnalyzedCut, _CutCandidate
from podcast_mcp.edits.tighten.collect import _collect_candidates
from podcast_mcp.edits.tighten.retakes import _collect_retake_candidates
from podcast_mcp.edits.tighten.retakes_vocab import (
    _CLOSED_CLASS_CONTRAST_WORDS,
    _CONTRACTION_EXPANSIONS,
    _HESITATION_CUE_WORDS,
    _STOPWORDS,
)
from podcast_mcp.edits.tighten_hits import why_line
from podcast_mcp.edits.tighten_reasons import RESTART_RETAKE_REASON_PREFIX, reason_flags
from podcast_mcp.models import (
    Clip,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.project.io import open_project
from podcast_mcp.services.document.retake_census import RetakeCensus


def _build_words(
    segments: list[tuple[list[str], float]],
    *,
    word_dur: float = 0.25,
    word_gap: float = 0.05,
    start_at: float = 0.5,
) -> list[TranscriptWord]:
    """Build timed ``TranscriptWord`` objects from ``[(tokens, pause_after_sec), ...]``."""
    words: list[TranscriptWord] = []
    t = start_at
    for tokens, pause_after in segments:
        for idx, text in enumerate(tokens):
            end = round(t + word_dur, 4)
            words.append(TranscriptWord(text=text, start=round(t, 4), end=end, confidence=0.95))
            t = end + word_gap if idx + 1 < len(tokens) else end + pause_after
    return words


def _project_with_audio(
    tmp_path: Path,
    host_words: list[TranscriptWord],
    *,
    guest_words: list[TranscriptWord] | None = None,
    duration_sec: float = 40.0,
) -> EpisodeProject:
    project = EpisodeProject.create("Retake detection", str(tmp_path))
    tracks_data: list[tuple[str, str, list[TranscriptWord]]] = [("host", "Host", host_words)]
    if guest_words is not None:
        tracks_data.append(("guest", "Guest", guest_words))

    for tid, label, words in tracks_data:
        max_end = max((w.end for w in words), default=0.0) + 1.0
        dur = max(duration_sec, max_end)
        audio = (
            10 ** (-70 / 20)
            * np.sqrt(2)
            * np.sin(2 * np.pi * 100 * np.arange(round(dur * RATE)) / RATE)
        )
        for word in words:
            if not word.suppressed and 0 <= word.start < word.end <= dur:
                voice(audio, word.start, word.end)
        wav_path = tmp_path / "raw" / f"{tid}.wav"
        write_wav(wav_path, audio)
        project.tracks.append(
            Track(
                id=tid,
                label=label,
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=dur),
            )
        )
        project.clips.append(
            Clip(
                id=f"{tid}-clip",
                track_id=tid,
                source_start=0.0,
                source_end=dur,
                timeline_start=0.0,
            )
        )
        project.transcripts.append(Transcript(track_id=tid, words=words))
    return project


def _retake_decisions(decisions: list[EditDecision]) -> list[EditDecision]:
    return [d for d in decisions if (d.reason or "").startswith(RESTART_RETAKE_REASON_PREFIX)]


def _kept_words(words: list[TranscriptWord], decisions: list[EditDecision]) -> list[str]:
    return [
        w.text
        for w in words
        if not any(d.start < w.end - 0.01 and w.start + 0.01 < d.end for d in decisions)
    ]


def _defaults_no_pauses(**overrides: object) -> dict[str, object]:
    cfg = load_defaults()
    cfg["tighten"]["max_pause_sec"] = 99.0
    cfg["tighten"]["acoustic_gap_filler"]["enabled"] = False
    cfg["tighten"].update(overrides)
    return cfg


# ---------------------------------------------------------------- Positive controls


def test_positive_separated_single_sentence_retake_across_pause(tmp_path: Path) -> None:
    words = _build_words(
        [
            (["Today", "we", "are", "talking", "about", "editing", "podcasts", "cleanly."], 2.5),
            (["Today", "we", "are", "talking", "about", "editing", "podcasts", "cleanly."], 0.5),
        ]
    )
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    retakes = _retake_decisions(proposal.decisions)

    assert len(retakes) == 1
    hit = retakes[0]
    assert hit.review_required is True
    assert hit.applied is False
    assert hit.start <= words[0].start + 0.08
    assert hit.end >= words[7].end - 0.08
    assert hit.end <= words[8].start
    assert _kept_words(words, retakes) == [
        "Today",
        "we",
        "are",
        "talking",
        "about",
        "editing",
        "podcasts",
        "cleanly.",
    ]


def test_positive_separated_retake_includes_explicit_cue_and_keeps_take2(tmp_path: Path) -> None:
    words = _build_words(
        [
            (["Today", "we", "are", "talking", "about", "editing", "podcasts."], 0.8),
            (["Wait,", "sorry,", "let", "me", "try", "that", "again."], 0.8),
            (["Today", "we", "are", "talking", "about", "editing", "podcasts."], 0.5),
        ]
    )
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    retakes = _retake_decisions(proposal.decisions)

    assert len(retakes) == 1
    hit = retakes[0]
    assert hit.review_required is True
    assert hit.applied is False
    # Includes Take 1 and the entire explicit cue, stopping before Take 2.
    assert hit.start <= words[0].start + 0.08
    assert hit.end >= words[13].end - 0.08
    assert hit.end <= words[14].start
    assert _kept_words(words, retakes) == [
        "Today",
        "we",
        "are",
        "talking",
        "about",
        "editing",
        "podcasts.",
    ]


def test_positive_refined_extended_second_take(tmp_path: Path) -> None:
    words = _build_words(
        [
            (["Today", "we", "are", "talking", "about", "editing", "podcasts", "cleanly."], 1.8),
            (
                [
                    "Today",
                    "we",
                    "are",
                    "talking",
                    "about",
                    "editing",
                    "podcasts",
                    "cleanly",
                    "without",
                    "losing",
                    "your",
                    "voice.",
                ],
                0.5,
            ),
        ]
    )
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    retakes = _retake_decisions(proposal.decisions)

    assert len(retakes) == 1
    hit = retakes[0]
    assert hit.review_required is True
    assert hit.applied is False
    assert hit.end <= words[8].start
    assert _kept_words(words, retakes) == [
        "Today",
        "we",
        "are",
        "talking",
        "about",
        "editing",
        "podcasts",
        "cleanly",
        "without",
        "losing",
        "your",
        "voice.",
    ]


def test_positive_abandoned_mid_sentence_retake_across_filler_and_cue(tmp_path: Path) -> None:
    words = _build_words(
        [
            (["Welcome", "back", "to", "the", "show", "where", "we", "talk", "about"], 0.7),
            (["um,", "sorry,"], 0.3),
            (
                [
                    "Welcome",
                    "back",
                    "to",
                    "the",
                    "show",
                    "where",
                    "we",
                    "talk",
                    "about",
                    "audio",
                    "gear",
                    "every",
                    "week.",
                ],
                0.5,
            ),
        ]
    )
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    retakes = _retake_decisions(proposal.decisions)

    assert len(retakes) == 1
    hit = retakes[0]
    assert hit.review_required is True
    assert hit.applied is False
    assert hit.start <= words[0].start + 0.08
    assert hit.end >= words[10].end - 0.08
    assert hit.end <= words[11].start
    assert _kept_words(words, retakes) == [
        "Welcome",
        "back",
        "to",
        "the",
        "show",
        "where",
        "we",
        "talk",
        "about",
        "audio",
        "gear",
        "every",
        "week.",
    ]


def test_positive_multi_sentence_paragraph_retake_emitted_as_one_cut(tmp_path: Path) -> None:
    words = _build_words(
        [
            (["We", "started", "this", "project", "last", "year."], 0.3),
            (["It", "grew", "faster", "than", "anyone", "expected."], 1.5),
            (["We", "started", "this", "project", "last", "year."], 0.3),
            (["It", "grew", "faster", "than", "anyone", "expected."], 0.5),
        ]
    )
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    retakes = _retake_decisions(proposal.decisions)

    assert len(retakes) == 1
    hit = retakes[0]
    assert hit.review_required is True
    assert hit.applied is False
    assert hit.start <= words[0].start + 0.08
    assert hit.end >= words[11].end - 0.08
    assert hit.end <= words[12].start
    assert _kept_words(words, retakes) == [
        "We",
        "started",
        "this",
        "project",
        "last",
        "year.",
        "It",
        "grew",
        "faster",
        "than",
        "anyone",
        "expected.",
    ]


def test_positive_partial_paragraph_redo_keeps_unique_first_sentence(tmp_path: Path) -> None:
    words = _build_words(
        [
            (["We", "built", "a", "dedicated", "recording", "studio."], 0.3),
            (["Today", "we", "are", "testing", "studio", "microphones."], 1.4),
            (["Today", "we", "are", "testing", "studio", "microphones", "and", "preamps."], 0.5),
        ]
    )
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    retakes = _retake_decisions(proposal.decisions)

    assert len(retakes) == 1
    hit = retakes[0]
    assert hit.review_required is True
    assert hit.applied is False
    # Sentence 1 (words[0..5]) is completely untouched.
    assert hit.start >= words[5].end - 1e-6
    assert hit.end <= words[12].start
    assert _kept_words(words, retakes) == [
        "We",
        "built",
        "a",
        "dedicated",
        "recording",
        "studio.",
        "Today",
        "we",
        "are",
        "testing",
        "studio",
        "microphones",
        "and",
        "preamps.",
    ]


def test_positive_chained_three_take_sequence_never_cuts_final_take(tmp_path: Path) -> None:
    words = _build_words(
        [
            (["Good", "audio", "starts", "with", "quiet", "rooms."], 1.2),
            (["Good", "audio", "starts", "with", "quiet", "rooms."], 1.2),
            (["Good", "audio", "starts", "with", "quiet", "rooms", "and", "good", "mics."], 0.5),
        ]
    )
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    retakes = _retake_decisions(proposal.decisions)

    assert len(retakes) == 2
    assert all(hit.review_required is True and hit.applied is False for hit in retakes)
    assert retakes[0].end <= words[6].start
    assert retakes[1].start >= words[5].end - 1e-6
    assert retakes[1].end <= words[12].start
    assert _kept_words(words, retakes) == [
        "Good",
        "audio",
        "starts",
        "with",
        "quiet",
        "rooms",
        "and",
        "good",
        "mics.",
    ]


def test_positive_inner_filler_and_pause_deduped_inside_retake(tmp_path: Path) -> None:
    words = _build_words(
        [
            (["Today", "we", "are", "talking"], 0.1),
            (["um"], 1.5),
            (["about", "audio", "editing."], 1.0),
            (["Today", "we", "are", "talking", "about", "audio", "editing."], 0.5),
        ]
    )
    project = _project_with_audio(tmp_path, words)
    # Enable pause detection (1.2s) and filler detection alongside retake detection.
    cfg = _defaults_no_pauses(max_pause_sec=1.2)
    proposal = propose_tighten_edits(project, cfg)
    retakes = _retake_decisions(proposal.decisions)

    assert len(retakes) == 1
    hit = retakes[0]
    # No inner filler:um or pause:1.50s (or inner repeat) inside the surviving retake span.
    overlapping = [
        d
        for d in proposal.decisions
        if d.id != hit.id and not (d.end <= hit.start or d.start >= hit.end)
    ]
    assert overlapping == []
    assert proposal.skip_counts.get("retake:overlaps_cut", 0) >= 1


def test_positive_end_to_end_census_why_line_reasons_and_light_opt_out(tmp_path: Path) -> None:
    words = _build_words(
        [
            (["Today", "we", "are", "talking", "about", "editing", "podcasts", "cleanly."], 2.5),
            (["Today", "we", "are", "talking", "about", "editing", "podcasts", "cleanly."], 0.5),
        ]
    )
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    retakes = _retake_decisions(proposal.decisions)
    assert len(retakes) == 1
    hit = retakes[0]

    assert hit.review_required is True
    assert hit.applied is False
    assert why_line(hit, speaker_name="Jon") == "Jon redid this take"
    assert why_line(hit, speaker_name=None) == "This take was redone"
    assert review_fields(hit.reason) == {
        "kind": "false-start",
        "sound_kind": "restart",
        "label": "False start",
        "suggested_action": "cut",
    }
    assert reason_flags(f"{hit.reason}:join_review:risky") == frozenset({"join_review", "risky"})
    assert reason_flags(f"{RESTART_RETAKE_REASON_PREFIX}risky") == frozenset()

    census = RetakeCensus(project, pad_sec=1.0)
    assert hit.id in census.rows
    assert census.rows[hit.id].review_required is True
    assert census.rows[hit.id].applied is False

    # Light intensity disables retake detection completely.
    light_project = _project_with_audio(tmp_path / "light", words)
    light_proposal = propose_tighten_edits(light_project, _defaults_no_pauses(), intensity="light")
    assert _retake_decisions(light_proposal.decisions) == []

    # Explicit retake_candidates=False also disables separated retakes.
    off_project = _project_with_audio(tmp_path / "off", words)
    off_proposal = propose_tighten_edits(off_project, _defaults_no_pauses(retake_candidates=False))
    assert _retake_decisions(off_proposal.decisions) == []


# ---------------------------------------------------------------- Negative controls


def test_negative_rhetorical_anaphora_parallel_sentences(tmp_path: Path) -> None:
    words = _build_words(
        [
            (["We", "built", "it", "for", "creators."], 0.7),
            (["We", "tested", "it", "on", "real", "episodes."], 0.7),
            (["We", "shipped", "it", "to", "listeners."], 0.5),
        ]
    )
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    assert _retake_decisions(proposal.decisions) == []


def test_negative_short_rhetorical_emphasis(tmp_path: Path) -> None:
    words = _build_words(
        [
            (["We", "believe", "in", "craft."], 0.7),
            (["We", "believe", "in", "honesty."], 0.7),
            (["We", "believe", "in", "patience."], 0.5),
        ]
    )
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    assert _retake_decisions(proposal.decisions) == []


def test_negative_peer_turn_conversation_interruption(tmp_path: Path) -> None:
    host_words = _build_words(
        [
            (["Today", "we", "are", "talking", "about", "editing", "podcasts."], 3.0),
            (["Today", "we", "are", "talking", "about", "editing", "podcasts."], 0.5),
        ]
    )
    # Guest speaks for ~2.5s / 6 words strictly between Take 1 start and Take 2 start.
    guest_start = host_words[6].end + 0.3
    guest_words = _build_words(
        [(["Oh", "yeah,", "definitely,", "let's", "do", "it!"], 0.2)],
        word_dur=0.35,
        word_gap=0.07,
        start_at=guest_start,
    )
    assert guest_words[-1].end < host_words[7].start
    project = _project_with_audio(tmp_path, host_words, guest_words=guest_words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    assert _retake_decisions(proposal.decisions) == []


def test_negative_distant_callback_beyond_max_gap(tmp_path: Path) -> None:
    words = _build_words(
        [
            (["Today", "we", "are", "talking", "about", "editing", "podcasts."], 35.0),
            (["Today", "we", "are", "talking", "about", "editing", "podcasts."], 0.5),
        ]
    )
    project = _project_with_audio(tmp_path, words, duration_sec=45.0)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    assert _retake_decisions(proposal.decisions) == []


def test_negative_unrelated_intervening_substantive_sentence(tmp_path: Path) -> None:
    words = _build_words(
        [
            (["Today", "we", "are", "talking", "about", "editing", "podcasts."], 0.8),
            (["My", "dog", "chased", "squirrels", "in", "the", "park", "yesterday."], 0.8),
            (["Today", "we", "are", "talking", "about", "editing", "podcasts."], 0.5),
        ]
    )
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    assert _retake_decisions(proposal.decisions) == []


def test_negative_unrelated_sentences_sharing_few_common_words(tmp_path: Path) -> None:
    words = _build_words(
        [
            (["Audio", "gear", "helps", "hosts", "record", "clean", "interviews."], 1.2),
            (["Audio", "levels", "matter", "when", "exporting", "final", "files."], 0.5),
        ]
    )
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    assert _retake_decisions(proposal.decisions) == []


# ---------------------------------------------------------------- Edge cases


def test_adjacent_phrase_restart_not_duplicated_by_retakes(tmp_path: Path) -> None:
    words = _build_words(
        [
            (["I", "went", "to", "the"], 0.1),
            (["I", "went", "to", "the", "store."], 0.5),
        ]
    )
    project = _project_with_audio(tmp_path, words)
    candidates = _collect_candidates(
        project.transcripts[0],
        _defaults_no_pauses(),
        project=project,
        peer_indexes=peer_speech_indexes(project),
    )
    reasons = [c.reason for c in candidates]
    assert reasons == ["restart:phrase:i went to the"]


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        ("restart:retake:today we are talking", "Jon redid this take"),
        ("restart:retake:today we are talking:join_review", "Jon redid this take"),
    ],
)
def test_why_line_for_retake(reason: str, expected: str) -> None:
    decision = EditDecision(
        id="r1",
        track_id="host",
        type=EditDecisionType.REMOVE,
        start=1.0,
        end=2.0,
        reason=reason,
        review_required=True,
        applied=False,
    )
    assert why_line(decision, speaker_name="Jon") == expected


def test_positive_refined_reordered_second_take(tmp_path: Path) -> None:
    words = _build_words(
        [
            (["I", "think", "we", "should", "really", "focus", "on", "sound", "quality."], 1.5),
            (["I", "really", "think", "we", "should", "focus", "on", "sound", "quality."], 0.5),
        ]
    )
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    retakes = _retake_decisions(proposal.decisions)

    assert len(retakes) == 1
    assert retakes[0].review_required is True
    assert retakes[0].applied is False
    assert retakes[0].end <= words[9].start


def test_positive_retake_with_inner_repetition_deduped(tmp_path: Path) -> None:
    words = _build_words(
        [
            (["Today", "we", "are", "testing", "the", "the", "new", "microphone."], 1.5),
            (["Today", "we", "are", "testing", "the", "new", "microphone."], 0.5),
        ]
    )
    project = _project_with_audio(tmp_path, words)
    # Disable join_continuity_gate on the synthetic sine wave so the inner local
    # repeat survives prepare and exercises _resolve_analyzed_cuts dedup.
    proposal = propose_tighten_edits(project, _defaults_no_pauses(join_continuity_gate=False))
    retakes = _retake_decisions(proposal.decisions)

    assert len(retakes) == 1
    assert len(proposal.decisions) == 1
    assert proposal.skip_counts.get("retake:overlaps_cut", 0) == 1


def test_positive_abbreviations_do_not_split_retake_unit(tmp_path: Path) -> None:
    words = _build_words(
        [
            (["Dr.", "Smith", "explained", "room", "acoustics", "clearly."], 1.5),
            (["Dr.", "Smith", "explained", "room", "acoustics", "clearly", "today."], 0.5),
        ]
    )
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    retakes = _retake_decisions(proposal.decisions)

    assert len(retakes) == 1
    assert retakes[0].start <= words[0].start + 0.08
    assert retakes[0].end <= words[6].start


def test_negative_divergent_stem_anaphora_rejected(tmp_path: Path) -> None:
    words = _build_words(
        [
            (["We", "want", "to", "build", "fast", "reliable", "tools", "for", "editors."], 0.8),
            (["We", "want", "to", "build", "great", "podcast", "hosting", "for", "creators."], 0.5),
        ]
    )
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    assert _retake_decisions(proposal.decisions) == []


@pytest.mark.parametrize(
    "interjection",
    [
        ["I", "love", "it."],
        ["That", "was", "great."],
        ["I", "love", "editing."],
    ],
)
def test_negative_unrelated_short_sentence_not_absorbed_into_take2(
    tmp_path: Path, interjection: list[str]
) -> None:
    words = _build_words(
        [
            (["Today", "we", "are", "talking", "about", "editing", "podcasts", "cleanly."], 0.8),
            (interjection, 0.8),
            (["Today", "we", "are", "talking", "about", "editing", "podcasts", "cleanly."], 0.5),
        ]
    )
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    assert _retake_decisions(proposal.decisions) == []


@pytest.mark.parametrize(
    "segments",
    [
        [
            (["I", "want", "to", "build", "something", "fast."], 0.8),
            (["I", "want", "to", "build", "something", "clear."], 0.5),
        ],
        [
            (["Let's", "check", "the", "intro."], 0.8),
            (["Let's", "check", "the", "outro."], 0.5),
        ],
        [
            (["We", "want", "to", "build", "fast."], 0.7),
            (["We", "want", "to", "build", "clear."], 0.7),
            (["We", "want", "to", "build", "cheap."], 0.7),
            (["We", "want", "to", "build", "strong."], 0.5),
        ],
    ],
)
def test_negative_parallel_contrast_and_contraction_anaphora_rejected(
    tmp_path: Path, segments: list[tuple[list[str], float]]
) -> None:
    words = _build_words(segments)
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    assert _retake_decisions(proposal.decisions) == []


def test_positive_cue_separated_contraction_correction_detected(tmp_path: Path) -> None:
    words = _build_words(
        [
            (["Let's", "check", "the", "intro."], 0.7),
            (["Sorry,", "let's", "check", "the", "outro."], 0.5),
        ]
    )
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    retakes = _retake_decisions(proposal.decisions)

    assert len(retakes) == 1
    assert retakes[0].review_required is True
    assert retakes[0].applied is False
    assert retakes[0].start <= words[0].start + 0.08
    assert retakes[0].end >= words[4].end - 0.08
    assert retakes[0].end <= words[5].start
    assert _kept_words(words, retakes) == ["let's", "check", "the", "outro."]


def test_positive_abandoned_incomplete_sentence_without_cue_still_detected(tmp_path: Path) -> None:
    words = _build_words(
        [
            (["Today", "we", "are", "talking", "about", "editing", "podcasts"], 0.9),
            (["Today", "we", "are", "talking", "about", "editing", "audio."], 0.5),
        ]
    )
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    retakes = _retake_decisions(proposal.decisions)

    assert len(retakes) == 1
    assert retakes[0].end <= words[7].start


def test_positive_multi_sentence_redo_with_revised_second_tail_still_detected(
    tmp_path: Path,
) -> None:
    words = _build_words(
        [
            (["We", "started", "this", "project", "last", "year."], 0.3),
            (["It", "grew", "faster", "than", "we", "thought."], 1.4),
            (["We", "started", "this", "project", "last", "year."], 0.3),
            (["It", "grew", "faster", "than", "anyone", "expected."], 0.5),
        ]
    )
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    retakes = _retake_decisions(proposal.decisions)

    assert len(retakes) == 1
    assert retakes[0].start <= words[0].start + 0.08
    assert retakes[0].end <= words[12].start


def test_apply_drops_filler_partially_overlapping_surviving_retake() -> None:
    filler = _CutCandidate(
        track_id="host",
        start=0.50,
        end=0.80,
        reason="filler:um",
        cut_kind="filler",
        filler_confidence=0.9,
    )
    retake = _CutCandidate(
        track_id="host",
        start=0.85,
        end=2.80,
        reason="restart:retake:today we are talking",
        cut_kind="restart",
        filler_confidence=0.95,
        min_start=0.80,
        max_end=3.50,
        review_only=True,
    )
    analyzed_filler = _AnalyzedCut(
        hit_id=filler.hit_id,
        track_id="host",
        start=0.46,
        end=0.92,
        reason=filler.reason,
        review_required=False,
        crossfade_ms=20,
        cut_confidence=0.9,
        boundary_mode="crossfade",
    )
    analyzed_retake = _AnalyzedCut(
        hit_id=retake.hit_id,
        track_id="host",
        start=0.82,
        end=3.05,
        reason=retake.reason,
        review_required=True,
        crossfade_ms=20,
        cut_confidence=0.95,
        boundary_mode="crossfade",
    )
    skips: dict[str, int] = {}
    resolved = _resolve_analyzed_cuts(
        [filler, retake],
        [analyzed_filler, analyzed_retake],
        skip_counts=skips,
    )

    assert [cut.reason for cut in resolved] == [retake.reason]
    assert skips.get("retake:overlaps_cut") == 1


@pytest.mark.parametrize(
    "segments",
    [
        # Polarity / negation flips
        [
            (["Audio", "quality", "is", "the", "whole", "story."], 0.8),
            (["Audio", "quality", "is", "not", "the", "whole", "story."], 0.5),
        ],
        [
            (["Audio", "quality", "is", "the", "whole", "story."], 0.8),
            (["Audio", "quality", "isn't", "the", "whole", "story."], 0.5),
        ],
        [
            (["We", "built", "this", "recording", "studio."], 0.8),
            (["We", "never", "built", "this", "recording", "studio."], 0.5),
        ],
        [
            (["We", "should", "cut", "every", "breath."], 0.8),
            (["We", "should", "not", "cut", "every", "breath."], 0.5),
        ],
        # Closed-class contrastive substitutions
        [
            (["I", "love", "editing", "narrative", "podcasts."], 0.8),
            (["You", "love", "editing", "narrative", "podcasts."], 0.5),
        ],
        [
            (["He", "tested", "dynamic", "studio", "microphones."], 0.8),
            (["She", "tested", "dynamic", "studio", "microphones."], 0.5),
        ],
        [
            (["My", "listeners", "care", "about", "sound", "quality."], 0.8),
            (["Your", "listeners", "care", "about", "sound", "quality."], 0.5),
        ],
        [
            (["This", "microphone", "sounds", "warm", "and", "clear."], 0.8),
            (["That", "microphone", "sounds", "warm", "and", "clear."], 0.5),
        ],
        [
            (["Audio", "quality", "was", "our", "top", "priority."], 0.8),
            (["Audio", "quality", "is", "our", "top", "priority."], 0.5),
        ],
        [
            (["We", "can", "ship", "this", "episode", "today."], 0.8),
            (["We", "will", "ship", "this", "episode", "today."], 0.5),
        ],
        [
            (["Compress", "the", "vocal", "track", "in", "the", "mix."], 0.8),
            (["Compress", "the", "vocal", "track", "out", "of", "the", "mix."], 0.5),
        ],
    ],
)
def test_negative_polarity_and_closed_class_contrasts_rejected(
    tmp_path: Path, segments: list[tuple[list[str], float]]
) -> None:
    words = _build_words(segments)
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    assert _retake_decisions(proposal.decisions) == []


@pytest.mark.parametrize(
    "segments",
    [
        [
            (["Can", "we", "fix", "room", "echo", "in", "post?"], 0.8),
            (["We", "can", "fix", "room", "echo", "in", "post", "with", "gating."], 0.5),
        ],
        [
            (["Do", "dynamic", "mics", "need", "phantom", "power?"], 0.8),
            (["No,", "dynamic", "mics", "do", "not", "need", "phantom", "power."], 0.5),
        ],
        [
            (["Do", "we", "edit", "every", "breath?"], 0.8),
            (["No."], 0.8),
            (["We", "edit", "every", "harsh", "breath."], 0.5),
        ],
        [
            (["Can", "we", "fix", "room", "echo", "in", "post?"], 0.8),
            (["Actually,", "we", "can", "fix", "room", "echo", "in", "post."], 0.5),
        ],
    ],
)
def test_negative_rhetorical_question_and_negative_answer_rejected(
    tmp_path: Path, segments: list[tuple[list[str], float]]
) -> None:
    words = _build_words(segments)
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    assert _retake_decisions(proposal.decisions) == []


def test_positive_question_to_question_retake_detected(tmp_path: Path) -> None:
    words = _build_words(
        [
            (["Can", "we", "fix", "room", "echo", "in", "post?"], 1.4),
            (["Can", "we", "fix", "room", "echo", "in", "post", "cleanly?"], 0.5),
        ]
    )
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    retakes = _retake_decisions(proposal.decisions)

    assert len(retakes) == 1
    assert retakes[0].review_required is True
    assert retakes[0].applied is False
    assert retakes[0].end <= words[7].start
    assert _kept_words(words, retakes) == [
        "Can",
        "we",
        "fix",
        "room",
        "echo",
        "in",
        "post",
        "cleanly?",
    ]


def test_positive_incomplete_take1_to_question_retake_detected(tmp_path: Path) -> None:
    words = _build_words(
        [
            (["Can", "we", "fix", "room", "echo"], 0.9),
            (["Can", "we", "fix", "room", "echo", "in", "post?"], 0.5),
        ]
    )
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    retakes = _retake_decisions(proposal.decisions)

    assert len(retakes) == 1
    assert retakes[0].review_required is True
    assert retakes[0].applied is False
    assert retakes[0].end <= words[5].start


@pytest.mark.parametrize(
    ("segments", "take2_start_idx"),
    [
        (
            [
                (["Can", "we", "fix", "room", "echo", "in", "post?"], 0.8),
                (["Let", "me", "try", "that", "again."], 0.8),
                (["We", "can", "fix", "room", "echo", "in", "post."], 0.5),
            ],
            12,
        ),
        (
            [
                (["Can", "we", "fix", "room", "echo", "in", "post?"], 0.8),
                (["Scratch", "that."], 0.8),
                (["Can", "we", "fix", "room", "echo", "cleanly?"], 0.5),
            ],
            9,
        ),
    ],
)
def test_positive_question_retake_with_explicit_multiword_cue_detected(
    tmp_path: Path, segments: list[tuple[list[str], float]], take2_start_idx: int
) -> None:
    words = _build_words(segments)
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    retakes = _retake_decisions(proposal.decisions)

    assert len(retakes) == 1
    assert retakes[0].review_required is True
    assert retakes[0].applied is False
    assert retakes[0].start <= words[0].start + 0.08
    assert retakes[0].end >= words[take2_start_idx - 1].end - 0.08
    assert retakes[0].end <= words[take2_start_idx].start


@pytest.mark.parametrize(
    "segments",
    [
        # Ordinary hesitation / discourse fillers must NOT disable contrast or negation guards
        [
            (["Audio", "quality", "is", "the", "whole", "story."], 0.8),
            (["Um,", "audio", "quality", "is", "not", "the", "whole", "story."], 0.5),
        ],
        [
            (["I", "love", "editing", "narrative", "podcasts."], 0.8),
            (["Uh,", "you", "love", "editing", "narrative", "podcasts."], 0.5),
        ],
        [
            (["I", "want", "to", "build", "something", "fast."], 0.8),
            (["You", "know,", "I", "want", "to", "build", "something", "clear."], 0.5),
        ],
        [
            (["Audio", "quality", "was", "our", "top", "priority."], 0.8),
            (["Like,", "audio", "quality", "is", "our", "top", "priority."], 0.5),
        ],
    ],
)
def test_negative_hesitation_fillers_do_not_bypass_contrast_guards(
    tmp_path: Path, segments: list[tuple[list[str], float]]
) -> None:
    words = _build_words(segments)
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    assert _retake_decisions(proposal.decisions) == []


@pytest.mark.parametrize(
    ("segments", "expected_kept", "take2_start_idx"),
    [
        (
            [
                (["Today", "we're", "talking", "about", "audio", "editing."], 1.2),
                (["Um,", "today", "we're", "talking", "about", "audio", "editing."], 0.5),
            ],
            ["today", "we're", "talking", "about", "audio", "editing."],
            7,
        ),
        (
            [
                (["Today", "we're", "talking", "about..."], 0.9),
                (["Uh,", "today", "we're", "talking", "about", "audio", "editing."], 0.5),
            ],
            ["today", "we're", "talking", "about", "audio", "editing."],
            5,
        ),
    ],
)
def test_positive_hesitation_filler_still_co_removed_on_genuine_retake(
    tmp_path: Path,
    segments: list[tuple[list[str], float]],
    expected_kept: list[str],
    take2_start_idx: int,
) -> None:
    words = _build_words(segments)
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    retakes = _retake_decisions(proposal.decisions)

    assert len(retakes) == 1
    hit = retakes[0]
    assert hit.review_required is True
    assert hit.applied is False
    assert hit.start <= words[0].start + 0.08
    assert hit.end >= words[take2_start_idx - 1].end - 0.08
    assert hit.end <= words[take2_start_idx].start
    assert _kept_words(words, retakes) == expected_kept


@pytest.mark.parametrize(
    ("segments", "expected_kept", "take2_start_idx"),
    [
        (
            [
                (["Audio", "quality", "was", "our", "top", "priority."], 0.8),
                (["Sorry,", "audio", "quality", "is", "our", "top", "priority."], 0.5),
            ],
            ["audio", "quality", "is", "our", "top", "priority."],
            7,
        ),
        (
            [
                (["Audio", "quality", "is", "the", "whole", "story."], 0.8),
                (["Wait,", "audio", "quality", "is", "not", "the", "whole", "story."], 0.5),
            ],
            ["audio", "quality", "is", "not", "the", "whole", "story."],
            7,
        ),
        (
            [
                (["Audio", "quality", "was", "our", "top", "priority."], 0.8),
                (["I", "mean,", "audio", "quality", "is", "our", "top", "priority."], 0.5),
            ],
            ["audio", "quality", "is", "our", "top", "priority."],
            8,
        ),
    ],
)
def test_positive_explicit_repair_cue_allows_corrected_retake(
    tmp_path: Path,
    segments: list[tuple[list[str], float]],
    expected_kept: list[str],
    take2_start_idx: int,
) -> None:
    words = _build_words(segments)
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    retakes = _retake_decisions(proposal.decisions)

    assert len(retakes) == 1
    hit = retakes[0]
    assert hit.review_required is True
    assert hit.applied is False
    assert hit.start <= words[0].start + 0.08
    assert hit.end >= words[take2_start_idx - 1].end - 0.08
    assert hit.end <= words[take2_start_idx].start
    assert _kept_words(words, retakes) == expected_kept


@pytest.mark.parametrize(
    "segments",
    [
        # Closed-class interrogative, conjunction, preposition, and contraction contrasts
        [
            (["That", "changed", "when", "we", "recorded", "interviews."], 0.8),
            (["That", "changed", "where", "we", "recorded", "interviews."], 0.5),
        ],
        [
            (["Listeners", "care", "how", "we", "edit", "conversations."], 0.8),
            (["Listeners", "care", "why", "we", "edit", "conversations."], 0.5),
        ],
        [
            (["Export", "the", "episode", "in", "stereo", "and", "mono."], 0.8),
            (["Export", "the", "episode", "in", "stereo", "or", "mono."], 0.5),
        ],
        [
            (["Episodes", "made", "for", "independent", "audio", "creators."], 0.8),
            (["Episodes", "made", "by", "independent", "audio", "creators."], 0.5),
        ],
        [
            (["Its", "sound", "stage", "feels", "warm", "today."], 0.8),
            (["Thats", "sound", "stage", "feels", "warm", "today."], 0.5),
        ],
        # Multi-sentence epistrophe and anaphora with closed-class swaps
        [
            (["I", "record", "episodes", "in", "a", "closet."], 0.3),
            (["Sound", "quality", "always", "comes", "first."], 0.8),
            (["You", "record", "episodes", "in", "a", "closet."], 0.3),
            (["Sound", "quality", "always", "comes", "first."], 0.5),
        ],
        [
            (["Audio", "quality", "was", "our", "top", "priority."], 0.3),
            (["Every", "listener", "notices", "the", "difference."], 0.8),
            (["Audio", "quality", "is", "our", "top", "priority."], 0.3),
            (["Every", "listener", "notices", "the", "difference."], 0.5),
        ],
        [
            (["Every", "podcast", "needs", "clean", "audio."], 0.3),
            (["I", "edit", "with", "headphones", "every", "day."], 0.8),
            (["Every", "podcast", "needs", "clean", "audio."], 0.3),
            (["You", "edit", "with", "headphones", "every", "day."], 0.5),
        ],
        # Equal-count opposite polarity flips and trailing contrast negation
        [
            (["Audio", "quality", "is", "everything."], 0.3),
            (["Listeners", "do", "not", "forgive", "bad", "sound."], 0.8),
            (["Audio", "quality", "is", "not", "everything."], 0.3),
            (["Listeners", "do", "forgive", "bad", "sound."], 0.5),
        ],
        [
            (["Audio", "quality", "is", "everything."], 0.3),
            (["Listeners", "don't", "forgive", "bad", "sound."], 0.8),
            (["Audio", "quality", "isn't", "everything."], 0.3),
            (["Listeners", "do", "forgive", "bad", "sound."], 0.5),
        ],
        [
            (["Good", "podcast", "editing", "is", "invisible."], 0.8),
            (["Good", "podcast", "editing", "is", "invisible,", "not", "flashy."], 0.5),
        ],
        [
            (["Good", "podcast", "editing", "is", "invisible."], 0.8),
            (["Good", "podcast", "editing", "is", "invisible,", "never", "flashy."], 0.5),
        ],
    ],
)
def test_negative_stopword_epistrophe_and_negation_edge_cases_rejected(
    tmp_path: Path, segments: list[tuple[list[str], float]]
) -> None:
    words = _build_words(segments)
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    assert _retake_decisions(proposal.decisions) == []


def test_positive_trailing_clause_with_internal_negation_still_detected(tmp_path: Path) -> None:
    words = _build_words(
        [
            (["Today", "we", "are", "talking", "about", "editing", "podcasts", "cleanly."], 1.5),
            (
                [
                    "Today",
                    "we",
                    "are",
                    "talking",
                    "about",
                    "editing",
                    "podcasts",
                    "cleanly",
                    "so",
                    "hosts",
                    "don't",
                    "waste",
                    "hours.",
                ],
                0.5,
            ),
        ]
    )
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    retakes = _retake_decisions(proposal.decisions)

    assert len(retakes) == 1
    assert retakes[0].review_required is True
    assert retakes[0].applied is False
    assert retakes[0].end <= words[8].start


def test_stopwords_covered_by_closed_class_contrast_or_contractions() -> None:
    exempt = frozenset({"a", "an", "the"}) | _HESITATION_CUE_WORDS
    uncovered = [
        word
        for word in sorted(_STOPWORDS - exempt)
        if word not in _CLOSED_CLASS_CONTRAST_WORDS
        and not any(
            part in _CLOSED_CLASS_CONTRAST_WORDS for part in _CONTRACTION_EXPANSIONS.get(word, ())
        )
    ]
    assert uncovered == []


@pytest.mark.parametrize(
    "unit_tokens",
    [
        ["Uh", "-huh."],
        ["Mm", "-hmm."],
        ["You", "know."],
        ["Oh,", "yeah."],
        ["Oh,", "wow!"],
        ["Yeah,", "sure."],
        ["Right,", "okay."],
        ["Good", "point."],
    ],
)
def test_negative_backchannels_fillers_and_short_interjections_never_retake(
    tmp_path: Path, unit_tokens: list[str]
) -> None:
    words = _build_words([(unit_tokens, 0.8)] * 4)
    tighten = load_defaults()["tighten"]
    assert _collect_retake_candidates(words, "host", tighten, peer_indexes={}) == []

    # Solo track through full propose_tighten_edits.
    solo_project = _project_with_audio(tmp_path / "solo", words)
    solo_proposal = propose_tighten_edits(solo_project, _defaults_no_pauses())
    assert _retake_decisions(solo_proposal.decisions) == []

    # Multi-track with 1-word peer prompts that do not trip peer-speech gating.
    prompt_starts = [words[1].end + 0.1, words[3].end + 0.1, words[5].end + 0.1]
    guest_words = [
        TranscriptWord(text=prompt, start=start, end=round(start + 0.25, 4), confidence=0.95)
        for prompt, start in zip(["Right?", "Really?", "Yeah?"], prompt_starts, strict=True)
    ]
    duo_project = _project_with_audio(tmp_path / "duo", words, guest_words=guest_words)
    duo_proposal = propose_tighten_edits(duo_project, _defaults_no_pauses())
    assert _retake_decisions(duo_proposal.decisions) == []


@pytest.mark.parametrize(
    "segments",
    [
        [
            (["Big", "and", "big."], 0.9),
            (["Big", "and", "big."], 0.5),
        ],
        [
            (["Wow", "we", "wow."], 0.9),
            (["Wow", "we", "wow."], 0.5),
        ],
    ],
)
def test_negative_single_unique_content_word_rejected(
    tmp_path: Path, segments: list[tuple[list[str], float]]
) -> None:
    words = _build_words(segments)
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    assert _retake_decisions(proposal.decisions) == []


def test_negative_lana_uh_cluster_fixture_emits_zero_retakes_without_peer_gating() -> None:
    fixture = Path("tests/fixtures/lab_tighten/lana_uh_cluster/episode.sharecut")
    _, project = open_project(fixture)
    tighten = load_defaults()["tighten"]
    for transcript in project.transcripts:
        cands = _collect_retake_candidates(
            transcript.words,
            transcript.track_id,
            tighten,
            project=project,
            peer_indexes={},
        )
        assert cands == []


def test_positive_pause_split_short_incomplete_fragment_still_detected(tmp_path: Path) -> None:
    words = _build_words(
        [
            (["Today", "we"], 0.8),
            (["are", "talking", "about", "audio."], 1.2),
            (["Today", "we", "are", "talking", "about", "audio."], 0.5),
        ]
    )
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    retakes = _retake_decisions(proposal.decisions)
    assert len(retakes) == 1
    assert retakes[0].end <= words[6].start


@pytest.mark.parametrize(
    "segments",
    [
        [
            (["We", "can", "fix", "room", "echo", "in", "post."], 0.8),
            (["Can", "we", "fix", "room", "echo", "in", "post?"], 0.5),
        ],
        [
            (["Audio", "quality", "is", "our", "top", "priority."], 0.8),
            (["Is", "audio", "quality", "our", "top", "priority?"], 0.5),
        ],
        [
            (["Listeners", "notice", "every", "bad", "audio", "edit."], 0.8),
            (["Do", "listeners", "notice", "every", "bad", "audio", "edit?"], 0.5),
        ],
        [
            (["You", "recorded", "the", "whole", "episode", "yesterday."], 0.8),
            (["You", "recorded", "the", "whole", "episode", "yesterday?"], 0.5),
        ],
        [
            (["Can", "we", "fix", "room", "echo", "in", "post?"], 0.3),
            (["Every", "host", "asks", "that", "same", "question."], 0.8),
            (["We", "can", "fix", "room", "echo", "in", "post."], 0.3),
            (["Every", "host", "asks", "that", "same", "question."], 0.5),
        ],
    ],
)
def test_negative_bidirectional_and_multi_sentence_modality_flips_rejected(
    tmp_path: Path, segments: list[tuple[list[str], float]]
) -> None:
    words = _build_words(segments)
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    assert _retake_decisions(proposal.decisions) == []


@pytest.mark.parametrize(
    ("segments", "take2_start_idx"),
    [
        (
            [
                (["Can", "we", "fix", "room"], 0.9),
                (["Can", "we", "fix", "room", "echo", "in", "post?"], 0.5),
            ],
            4,
        ),
        (
            [
                (["Can", "we", "fix", "room..."], 0.9),
                (["Can", "we", "fix", "room", "echo", "in", "post?"], 0.5),
            ],
            4,
        ),
        (
            [
                (["We", "can", "fix", "room", "echo", "in", "post."], 0.8),
                (
                    [
                        "Let",
                        "me",
                        "try",
                        "that",
                        "again,",
                        "can",
                        "we",
                        "fix",
                        "room",
                        "echo",
                        "in",
                        "post?",
                    ],
                    0.5,
                ),
            ],
            12,
        ),
    ],
)
def test_positive_incomplete_take1_and_explicit_phrase_modality_retakes_detected(
    tmp_path: Path, segments: list[tuple[list[str], float]], take2_start_idx: int
) -> None:
    words = _build_words(segments)
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    retakes = _retake_decisions(proposal.decisions)
    assert len(retakes) == 1
    assert retakes[0].review_required is True
    assert retakes[0].applied is False
    assert retakes[0].end <= words[take2_start_idx].start


def test_negative_intra_take_gap_exceeding_max_gap_rejected(tmp_path: Path) -> None:
    words = _build_words(
        [
            (["Welcome", "to", "the", "podcast."], 60.0),
            (["Today", "we", "discuss", "audio", "editing."], 1.5),
            (["Welcome", "to", "the", "podcast."], 60.0),
            (["Today", "we", "discuss", "audio", "editing."], 0.5),
        ]
    )
    project = _project_with_audio(tmp_path, words, duration_sec=135.0)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    assert _retake_decisions(proposal.decisions) == []


def test_negative_peer_speech_inside_multi_sentence_take2_rejected(tmp_path: Path) -> None:
    host_words = _build_words(
        [
            (["We", "started", "this", "project", "last", "year."], 0.3),
            (["It", "grew", "faster", "than", "anyone", "expected."], 1.2),
            (["We", "started", "this", "project", "last", "year."], 3.2),
            (["It", "grew", "faster", "than", "anyone", "expected."], 0.5),
        ]
    )
    # Guest speaks 6 words (~2.5s) strictly between take2_units[0] and take2_units[1].
    guest_start = host_words[17].end + 0.3
    guest_words = _build_words(
        [(["Oh", "wow,", "tell", "me", "more", "about", "that!"], 0.2)],
        word_dur=0.32,
        word_gap=0.05,
        start_at=guest_start,
    )
    assert guest_words[-1].end < host_words[18].start
    project = _project_with_audio(tmp_path, host_words, guest_words=guest_words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    assert _retake_decisions(proposal.decisions) == []


@pytest.mark.parametrize(
    "segments",
    [
        # Bookend / inclusio (k=2, m=2)
        [
            (
                [
                    "Good",
                    "audio",
                    "quality",
                    "is",
                    "built",
                    "in",
                    "the",
                    "room",
                    "before",
                    "you",
                    "press",
                    "record.",
                ],
                0.3,
            ),
            (["Bare", "drywall", "ruins", "room", "sound."], 0.8),
            (
                [
                    "Good",
                    "audio",
                    "quality",
                    "is",
                    "built",
                    "in",
                    "the",
                    "room",
                    "before",
                    "you",
                    "press",
                    "record.",
                ],
                0.3,
            ),
            (["Now", "let's", "choose", "your", "first", "microphone."], 0.5),
        ],
        # Parallel 2-sentence refrain (k=2, m=2)
        [
            (
                [
                    "Here",
                    "is",
                    "the",
                    "single",
                    "biggest",
                    "lesson",
                    "we",
                    "learned",
                    "from",
                    "producing",
                    "weekly",
                    "podcasts.",
                ],
                0.3,
            ),
            (["Bad", "cables", "ruin", "podcast", "sessions."], 0.8),
            (
                [
                    "Here",
                    "is",
                    "the",
                    "single",
                    "biggest",
                    "lesson",
                    "we",
                    "learned",
                    "from",
                    "producing",
                    "weekly",
                    "podcasts.",
                ],
                0.3,
            ),
            (["Clear", "outlines", "save", "podcast", "hours."], 0.5),
        ],
        # Unrelated middle sentence (k=3, m=2)
        [
            (["Today", "we", "are", "talking", "about", "studio", "microphone", "placement."], 0.3),
            (["Grab", "your", "coffee", "first."], 0.3),
            (["Distance", "controls", "proximity", "effect", "in", "vocals."], 0.8),
            (["Today", "we", "are", "talking", "about", "studio", "microphone", "placement."], 0.3),
            (["Distance", "controls", "proximity", "effect", "in", "vocals."], 0.5),
        ],
        # Unrelated middle sentence sharing a token with sentence 1 (k=3, m=2)
        [
            (["Today", "we", "are", "talking", "about", "studio", "microphone", "placement."], 0.3),
            (["Studio", "acoustics", "matter", "too."], 0.3),
            (["Distance", "controls", "proximity", "effect", "in", "vocals."], 0.8),
            (["Today", "we", "are", "talking", "about", "studio", "microphone", "placement."], 0.3),
            (["Distance", "controls", "proximity", "effect", "in", "vocals."], 0.5),
        ],
        # Multi-sentence numeral contrast (k=2, m=2)
        [
            (["We", "tested", "this", "microphone", "in", "our", "studio."], 0.3),
            (["Channel", "one", "sounded", "clean", "and", "warm."], 0.8),
            (["We", "tested", "this", "microphone", "in", "our", "studio."], 0.3),
            (["Channel", "two", "sounded", "clean", "and", "warm."], 0.5),
        ],
        # Multi-sentence ordinal contrast (k=3, m=3)
        [
            (["Audio", "editing", "takes", "real", "patience."], 0.3),
            (["First", "we", "clean", "background", "hum."], 0.3),
            (["Every", "cut", "should", "sound", "invisible."], 0.8),
            (["Audio", "editing", "takes", "real", "patience."], 0.3),
            (["Second", "we", "level", "dialogue", "tracks."], 0.3),
            (["Every", "cut", "should", "sound", "invisible."], 0.5),
        ],
        # Long sentence 1 cannot piggyback a divergent 3-word-prefix sentence 2
        [
            (
                [
                    "Here",
                    "is",
                    "the",
                    "single",
                    "biggest",
                    "lesson",
                    "we",
                    "learned",
                    "from",
                    "producing",
                    "weekly",
                    "narrative",
                    "podcasts",
                    "together.",
                ],
                0.3,
            ),
            (["Podcast", "editing", "takes", "patience", "and", "clean", "rooms."], 0.8),
            (
                [
                    "Here",
                    "is",
                    "the",
                    "single",
                    "biggest",
                    "lesson",
                    "we",
                    "learned",
                    "from",
                    "producing",
                    "weekly",
                    "narrative",
                    "podcasts",
                    "together.",
                ],
                0.3,
            ),
            (["Podcast", "editing", "takes", "software", "plugins", "and", "EQ."], 0.5),
        ],
    ],
)
def test_negative_multi_sentence_piggyback_and_unit_contrasts_rejected(
    tmp_path: Path, segments: list[tuple[list[str], float]]
) -> None:
    words = _build_words(segments)
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    assert _retake_decisions(proposal.decisions) == []


@pytest.mark.parametrize(
    "segments",
    [
        # Cardinals, ordinals, digits, years, temporal order, and multiplicatives
        [
            (["Channel", "one", "sounded", "clean", "and", "warm."], 0.8),
            (["Channel", "two", "sounded", "clean", "and", "warm."], 0.5),
        ],
        [
            (["Step", "one", "sets", "the", "microphone", "gain."], 0.7),
            (["Step", "two", "sets", "the", "microphone", "gain."], 0.7),
            (["Step", "three", "sets", "the", "microphone", "gain."], 0.5),
        ],
        [
            (["The", "1st", "take", "sounded", "warm", "and", "clear."], 0.8),
            (["The", "2nd", "take", "sounded", "warm", "and", "clear."], 0.5),
        ],
        [
            (["We", "launched", "podcast", "editing", "tools", "in", "2025."], 0.8),
            (["We", "launched", "podcast", "editing", "tools", "in", "2026."], 0.5),
        ],
        [
            (["We", "started", "this", "podcast", "project", "last", "year."], 0.8),
            (["We", "started", "this", "podcast", "project", "next", "year."], 0.5),
        ],
        [
            (["We", "check", "dialogue", "levels", "once", "before", "export."], 0.8),
            (["We", "check", "dialogue", "levels", "twice", "before", "export."], 0.5),
        ],
        # Chiasmus / antimetabole and semantic inversions
        [
            (
                [
                    "Great",
                    "podcast",
                    "hosts",
                    "always",
                    "learn",
                    "from",
                    "great",
                    "podcast",
                    "guests.",
                ],
                0.8,
            ),
            (
                [
                    "Great",
                    "podcast",
                    "guests",
                    "always",
                    "learn",
                    "from",
                    "great",
                    "podcast",
                    "hosts.",
                ],
                0.5,
            ),
        ],
        [
            (["You", "make", "great", "narrative", "audio", "shows", "for", "listeners."], 0.8),
            (["Listeners", "make", "great", "narrative", "audio", "shows", "for", "you."], 0.5),
        ],
        [
            (["Step", "one", "always", "feeds", "step", "two", "cleanly."], 0.8),
            (["Step", "two", "always", "feeds", "step", "one", "cleanly."], 0.5),
        ],
        [
            (["You", "love", "editing", "audio", "and", "I", "love", "mixing", "audio."], 0.8),
            (["I", "love", "editing", "audio", "and", "you", "love", "mixing", "audio."], 0.5),
        ],
        [
            (["We", "started", "this", "project", "last", "year."], 0.3),
            (["Great", "podcast", "audio", "hosts", "always", "learn", "from", "guests."], 0.8),
            (["We", "started", "this", "project", "last", "year."], 0.3),
            (["Great", "podcast", "audio", "guests", "always", "learn", "from", "hosts."], 0.5),
        ],
        # Rhetorical openers ("Again,", "Yes,", "Indeed,", "Actually,")
        [
            (["Good", "audio", "quality", "is", "built", "in", "the", "room."], 0.8),
            (["Again,", "good", "audio", "quality", "is", "not", "built", "in", "post."], 0.5),
        ],
        [
            (["Good", "audio", "quality", "starts", "in", "the", "room."], 0.8),
            (["Again,", "good", "audio", "quality", "starts", "in", "the", "room."], 0.5),
        ],
        [
            (["Good", "audio", "quality", "starts", "in", "the", "room."], 0.8),
            (["Again."], 0.8),
            (["Good", "audio", "quality", "starts", "in", "the", "room."], 0.5),
        ],
        [
            (["Good", "audio", "quality", "starts", "in", "the", "room."], 0.8),
            (["Yes,", "good", "audio", "quality", "starts", "in", "the", "room."], 0.5),
        ],
        [
            (["Good", "audio", "quality", "starts", "in", "the", "room."], 0.8),
            (["Indeed,", "good", "audio", "quality", "starts", "in", "the", "room."], 0.5),
        ],
        [
            (["Good", "audio", "quality", "is", "built", "in", "the", "room."], 0.8),
            (["Actually,", "good", "audio", "quality", "is", "not", "built", "in", "post."], 0.5),
        ],
    ],
)
def test_negative_numerals_chiasmus_and_rhetorical_openers_rejected(
    tmp_path: Path, segments: list[tuple[list[str], float]]
) -> None:
    words = _build_words(segments)
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    assert _retake_decisions(proposal.decisions) == []


@pytest.mark.parametrize(
    ("segments", "expected_kept", "take2_start_idx"),
    [
        (
            [
                (["Good", "audio", "quality", "starts", "in", "the", "room."], 0.8),
                (
                    [
                        "Let",
                        "me",
                        "try",
                        "that",
                        "again,",
                        "good",
                        "audio",
                        "quality",
                        "starts",
                        "in",
                        "the",
                        "room.",
                    ],
                    0.5,
                ),
            ],
            ["good", "audio", "quality", "starts", "in", "the", "room."],
            12,
        ),
        (
            [
                (["Good", "audio", "quality", "starts", "in", "the", "room."], 0.8),
                (
                    ["Try", "again,", "good", "audio", "quality", "starts", "in", "the", "room."],
                    0.5,
                ),
            ],
            ["good", "audio", "quality", "starts", "in", "the", "room."],
            9,
        ),
        (
            [
                (["Channel", "one", "sounded", "clean", "and", "warm."], 0.8),
                (["Sorry,", "channel", "two", "sounded", "clean", "and", "warm."], 0.5),
            ],
            ["channel", "two", "sounded", "clean", "and", "warm."],
            7,
        ),
    ],
)
def test_positive_explicit_retake_phrases_and_cued_numeral_correction_detected(
    tmp_path: Path,
    segments: list[tuple[list[str], float]],
    expected_kept: list[str],
    take2_start_idx: int,
) -> None:
    words = _build_words(segments)
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    retakes = _retake_decisions(proposal.decisions)

    assert len(retakes) == 1
    hit = retakes[0]
    assert hit.review_required is True
    assert hit.applied is False
    assert hit.start <= words[0].start + 0.08
    assert hit.end >= words[take2_start_idx - 1].end - 0.08
    assert hit.end <= words[take2_start_idx].start
    assert _kept_words(words, retakes) == expected_kept


def test_positive_three_sentence_retake(tmp_path: Path) -> None:
    words = _build_words(
        [
            (["We", "started", "this", "project", "last", "year."], 0.3),
            (["It", "grew", "faster", "than", "anyone", "expected."], 0.3),
            (["Now", "hundreds", "of", "hosts", "use", "it."], 1.4),
            (["We", "started", "this", "project", "last", "year."], 0.3),
            (["It", "grew", "faster", "than", "anyone", "expected."], 0.3),
            (["Now", "hundreds", "of", "hosts", "use", "it."], 0.5),
        ]
    )
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    retakes = _retake_decisions(proposal.decisions)

    assert len(retakes) == 1
    assert retakes[0].review_required is True
    assert retakes[0].applied is False
    assert retakes[0].start <= words[0].start + 0.08
    assert retakes[0].end >= words[17].end - 0.08
    assert retakes[0].end <= words[18].start


@pytest.mark.parametrize(
    "segments",
    [
        # Comma, unpunctuated, and semicolon bookends with unrelated middle clause
        [
            (
                [
                    "Good",
                    "audio",
                    "quality",
                    "is",
                    "built",
                    "in",
                    "the",
                    "room",
                    "before",
                    "you",
                    "press",
                    "record,",
                ],
                0.8,
            ),
            (["bare", "drywall", "ruins", "room", "sound."], 0.8),
            (
                [
                    "Good",
                    "audio",
                    "quality",
                    "is",
                    "built",
                    "in",
                    "the",
                    "room",
                    "before",
                    "you",
                    "press",
                    "record.",
                ],
                0.3,
            ),
            (["Now", "let's", "choose", "your", "first", "microphone."], 0.5),
        ],
        [
            (
                [
                    "Good",
                    "audio",
                    "quality",
                    "is",
                    "built",
                    "in",
                    "the",
                    "room",
                    "before",
                    "you",
                    "press",
                    "record",
                ],
                0.8,
            ),
            (["bare", "drywall", "ruins", "room", "sound."], 0.8),
            (
                [
                    "Good",
                    "audio",
                    "quality",
                    "is",
                    "built",
                    "in",
                    "the",
                    "room",
                    "before",
                    "you",
                    "press",
                    "record.",
                ],
                0.3,
            ),
            (["Now", "let's", "choose", "your", "first", "microphone."], 0.5),
        ],
        [
            (
                [
                    "Good",
                    "audio",
                    "quality",
                    "is",
                    "built",
                    "in",
                    "the",
                    "room",
                    "before",
                    "you",
                    "press",
                    "record;",
                ],
                0.8,
            ),
            (["bare", "drywall", "ruins", "room", "sound."], 0.8),
            (
                [
                    "Good",
                    "audio",
                    "quality",
                    "is",
                    "built",
                    "in",
                    "the",
                    "room",
                    "before",
                    "you",
                    "press",
                    "record.",
                ],
                0.3,
            ),
            (["Now", "let's", "choose", "your", "first", "microphone."], 0.5),
        ],
        # Unrelated comma middle clause sharing an already-aligned word ("studio")
        [
            (["Today", "we", "are", "talking", "about", "studio", "microphone", "placement,"], 0.7),
            (["studio", "acoustics", "matter", "too."], 0.8),
            (["Today", "we", "are", "talking", "about", "studio", "microphone", "placement."], 0.5),
        ],
        # Cutoff dash / en-dash / Unicode ellipsis / double hyphen (<0.6s and >=0.6s pauses)
        *[
            [
                (
                    [
                        "Today",
                        "we",
                        "are",
                        "going",
                        "to",
                        "talk",
                        "all",
                        "about",
                        "podcast",
                        "studio",
                        f"acoustics{marker}",
                    ],
                    pause_sec,
                ),
                (["Grab", "studio", "notes", "below."], 0.8),
                (
                    [
                        "Today",
                        "we",
                        "are",
                        "going",
                        "to",
                        "talk",
                        "all",
                        "about",
                        "podcast",
                        "studio",
                        "acoustics.",
                    ],
                    0.5,
                ),
            ]
            for marker in ("\u2014", "\u2013", "\u2026", "--")
            for pause_sec in (0.3, 0.8)
        ],
        # Uncued clean-sentence trailing and interior content deletions
        [
            (
                [
                    "Today",
                    "we",
                    "are",
                    "talking",
                    "about",
                    "podcast",
                    "microphones,",
                    "preamps,",
                    "and",
                    "headphones.",
                ],
                0.8,
            ),
            (["Today", "we", "are", "talking", "about", "podcast", "microphones."], 0.5),
        ],
        [
            (
                [
                    "Good",
                    "audio",
                    "quality",
                    "is",
                    "built",
                    "in",
                    "the",
                    "room",
                    "before",
                    "buying",
                    "plugins.",
                ],
                0.8,
            ),
            (["Good", "audio", "quality", "is", "built", "in", "the", "room."], 0.5),
        ],
        [
            (
                [
                    "Today",
                    "we",
                    "are",
                    "talking",
                    "about",
                    "preamps,",
                    "podcast",
                    "microphones,",
                    "and",
                    "headphones.",
                ],
                0.8,
            ),
            (["Today", "we", "are", "talking", "about", "podcast", "microphones."], 0.5),
        ],
        # Multi-sentence tail truncation and interior unique-content deletion
        [
            (["We", "started", "this", "project", "last", "year."], 0.3),
            (
                [
                    "Today",
                    "we",
                    "cover",
                    "podcast",
                    "microphones,",
                    "preamps,",
                    "and",
                    "headphones.",
                ],
                0.8,
            ),
            (["We", "started", "this", "project", "last", "year."], 0.3),
            (["Today", "we", "cover", "podcast", "microphones."], 0.5),
        ],
        [
            (["We", "started", "this", "project", "last", "year."], 0.3),
            (
                [
                    "Today",
                    "we",
                    "are",
                    "going",
                    "to",
                    "cover",
                    "podcast",
                    "microphones,",
                    "preamps,",
                    "and",
                    "headphones.",
                ],
                0.8,
            ),
            (["We", "started", "this", "project", "last", "year."], 0.3),
            (
                [
                    "Today",
                    "we",
                    "are",
                    "going",
                    "to",
                    "cover",
                    "podcast",
                    "microphones,",
                    "and",
                    "headphones.",
                ],
                0.5,
            ),
        ],
    ],
)
def test_negative_unaligned_piggyback_and_uncued_truncations_rejected(
    tmp_path: Path, segments: list[tuple[list[str], float]]
) -> None:
    words = _build_words(segments)
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    assert _retake_decisions(proposal.decisions) == []


@pytest.mark.parametrize(
    ("segments", "expected_kept", "take2_start_idx"),
    [
        (
            [
                (
                    [
                        "Good",
                        "audio",
                        "quality",
                        "is",
                        "built",
                        "in",
                        "the",
                        "room",
                        "before",
                        "buying",
                        "plugins.",
                    ],
                    0.8,
                ),
                (
                    ["Sorry,", "good", "audio", "quality", "is", "built", "in", "the", "room."],
                    0.5,
                ),
            ],
            ["good", "audio", "quality", "is", "built", "in", "the", "room."],
            12,
        ),
        (
            [
                (
                    [
                        "Today",
                        "we",
                        "are",
                        "going",
                        "to",
                        "talk",
                        "all",
                        "about",
                        "podcast",
                        "studio",
                        "acoustics\u2014",
                    ],
                    0.3,
                ),
                (
                    [
                        "Today",
                        "we",
                        "are",
                        "going",
                        "to",
                        "talk",
                        "all",
                        "about",
                        "podcast",
                        "studio",
                        "acoustics.",
                    ],
                    0.5,
                ),
            ],
            [
                "Today",
                "we",
                "are",
                "going",
                "to",
                "talk",
                "all",
                "about",
                "podcast",
                "studio",
                "acoustics.",
            ],
            11,
        ),
    ],
)
def test_positive_cued_truncation_and_cutoff_dash_retake_detected(
    tmp_path: Path,
    segments: list[tuple[list[str], float]],
    expected_kept: list[str],
    take2_start_idx: int,
) -> None:
    words = _build_words(segments)
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    retakes = _retake_decisions(proposal.decisions)

    assert len(retakes) == 1
    hit = retakes[0]
    assert hit.review_required is True
    assert hit.applied is False
    assert hit.start <= words[0].start + 0.08
    assert hit.end >= words[take2_start_idx - 1].end - 0.08
    assert hit.end <= words[take2_start_idx].start
    assert _kept_words(words, retakes) == expected_kept


@pytest.mark.parametrize(
    "segments",
    [
        # Comma step enumeration
        [
            (["Step", "one", "sets", "the", "microphone", "gain,"], 0.7),
            (["step", "two", "sets", "the", "microphone", "gain,"], 0.7),
            (["step", "three", "sets", "the", "microphone", "gain."], 0.5),
        ],
        # Comma numeral, pronoun, tense, preposition, and year contrasts
        [
            (["Channel", "one", "sounded", "clean", "and", "warm,"], 0.7),
            (["channel", "two", "sounded", "clean", "and", "warm."], 0.5),
        ],
        [
            (["I", "love", "editing", "narrative", "podcasts,"], 0.7),
            (["you", "love", "editing", "narrative", "podcasts."], 0.5),
        ],
        [
            (["Audio", "quality", "was", "our", "top", "priority,"], 0.7),
            (["audio", "quality", "is", "our", "top", "priority."], 0.5),
        ],
        [
            (["Compress", "the", "vocal", "track", "in", "the", "mix,"], 0.7),
            (["compress", "the", "vocal", "track", "out", "of", "the", "mix."], 0.5),
        ],
        [
            (["We", "launched", "podcast", "editing", "tools", "in", "2025,"], 0.7),
            (["we", "launched", "podcast", "editing", "tools", "in", "2026."], 0.5),
        ],
        # Comma chiasmus and parallel anaphora
        [
            (
                [
                    "Great",
                    "podcast",
                    "hosts",
                    "always",
                    "learn",
                    "from",
                    "great",
                    "podcast",
                    "guests,",
                ],
                0.7,
            ),
            (
                [
                    "great",
                    "podcast",
                    "guests",
                    "always",
                    "learn",
                    "from",
                    "great",
                    "podcast",
                    "hosts.",
                ],
                0.5,
            ),
        ],
        [
            (["I", "want", "to", "build", "something", "fast,"], 0.7),
            (["I", "want", "to", "build", "something", "clear."], 0.5),
        ],
        [
            (
                ["Good", "podcast", "producers", "always", "care", "about", "clean", "dialogue,"],
                0.8,
            ),
            (
                ["good", "podcast", "producers", "always", "care", "about", "tight", "pacing."],
                0.5,
            ),
        ],
        # Unpunctuated parallel contrast
        [
            (["We", "want", "to", "build", "great", "podcast", "recording", "rooms"], 0.8),
            (["we", "want", "to", "build", "great", "podcast", "editing", "workflows"], 0.5),
        ],
        # Comma and unpunctuated truncations
        [
            (
                [
                    "Today",
                    "we",
                    "are",
                    "talking",
                    "about",
                    "podcast",
                    "microphones,",
                    "preamps,",
                    "and",
                    "headphones,",
                ],
                0.8,
            ),
            (["today", "we", "are", "talking", "about", "podcast", "microphones,"], 0.5),
        ],
        [
            (
                [
                    "Today",
                    "we",
                    "are",
                    "talking",
                    "about",
                    "podcast",
                    "microphones",
                    "preamps",
                    "and",
                    "headphones",
                ],
                0.8,
            ),
            (["today", "we", "are", "talking", "about", "podcast", "microphones"], 0.5),
        ],
        # Comma and unpunctuated trailing contrast negators
        [
            (["Good", "podcast", "editing", "is", "invisible,"], 0.7),
            (["good", "podcast", "editing", "is", "invisible,", "not", "flashy."], 0.5),
        ],
        [
            (["Good", "podcast", "editing", "is", "invisible"], 0.7),
            (["good", "podcast", "editing", "is", "invisible", "not", "flashy"], 0.5),
        ],
        # Multi-sentence tail comma numeral contrast and comma truncation
        [
            (["We", "tested", "this", "microphone", "in", "our", "studio."], 0.3),
            (["Channel", "one", "sounded", "clean", "and", "warm,"], 0.8),
            (["We", "tested", "this", "microphone", "in", "our", "studio."], 0.3),
            (["Channel", "two", "sounded", "clean", "and", "warm."], 0.5),
        ],
        [
            (["We", "started", "this", "project", "last", "year."], 0.3),
            (
                [
                    "Today",
                    "we",
                    "cover",
                    "podcast",
                    "microphones,",
                    "preamps,",
                    "and",
                    "headphones,",
                ],
                0.8,
            ),
            (["We", "started", "this", "project", "last", "year."], 0.3),
            (["Today", "we", "cover", "podcast", "microphones."], 0.5),
        ],
        # Colon contrast
        [
            (["Rule", "one", "controls", "studio", "gain:"], 0.7),
            (["rule", "two", "controls", "studio", "gain."], 0.5),
        ],
    ],
)
def test_negative_comma_colon_and_unpunctuated_contrasts_and_truncations_rejected(
    tmp_path: Path, segments: list[tuple[list[str], float]]
) -> None:
    words = _build_words(segments)
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    assert _retake_decisions(proposal.decisions) == []


@pytest.mark.parametrize(
    ("segments", "expected_kept", "take2_start_idx"),
    [
        # Exact comma retake
        (
            [
                (
                    [
                        "Today",
                        "we",
                        "are",
                        "talking",
                        "about",
                        "studio",
                        "microphone",
                        "placement,",
                    ],
                    0.8,
                ),
                (
                    [
                        "today",
                        "we",
                        "are",
                        "talking",
                        "about",
                        "studio",
                        "microphone",
                        "placement.",
                    ],
                    0.5,
                ),
            ],
            ["today", "we", "are", "talking", "about", "studio", "microphone", "placement."],
            8,
        ),
        # Comma -> trailing extension retake
        (
            [
                (
                    [
                        "Today",
                        "we",
                        "are",
                        "talking",
                        "about",
                        "studio",
                        "microphone",
                        "placement,",
                    ],
                    0.8,
                ),
                (
                    [
                        "today",
                        "we",
                        "are",
                        "talking",
                        "about",
                        "studio",
                        "microphone",
                        "placement",
                        "in",
                        "small",
                        "rooms.",
                    ],
                    0.5,
                ),
            ],
            [
                "today",
                "we",
                "are",
                "talking",
                "about",
                "studio",
                "microphone",
                "placement",
                "in",
                "small",
                "rooms.",
            ],
            8,
        ),
        # Cued comma correction
        (
            [
                (["Channel", "one", "sounded", "clean", "and", "warm,"], 0.7),
                (["sorry,", "channel", "two", "sounded", "clean", "and", "warm."], 0.5),
            ],
            ["channel", "two", "sounded", "clean", "and", "warm."],
            7,
        ),
        # Unpunctuated single-word trailing abandon-and-replace
        (
            [
                (["Today", "we", "are", "talking", "about", "editing", "podcasts"], 0.8),
                (["Today", "we", "are", "talking", "about", "editing", "audio."], 0.5),
            ],
            ["Today", "we", "are", "talking", "about", "editing", "audio."],
            7,
        ),
        # Incomplete comma fragment before question mark
        (
            [
                (["Can", "we", "fix", "room", "echo,"], 0.8),
                (["can", "we", "fix", "room", "echo", "in", "post?"], 0.5),
            ],
            ["can", "we", "fix", "room", "echo", "in", "post?"],
            5,
        ),
    ],
)
def test_positive_comma_and_unpunctuated_clause_retakes_detected(
    tmp_path: Path,
    segments: list[tuple[list[str], float]],
    expected_kept: list[str],
    take2_start_idx: int,
) -> None:
    words = _build_words(segments)
    project = _project_with_audio(tmp_path, words)
    proposal = propose_tighten_edits(project, _defaults_no_pauses())
    retakes = _retake_decisions(proposal.decisions)

    assert len(retakes) == 1
    hit = retakes[0]
    assert hit.review_required is True
    assert hit.applied is False
    assert hit.start <= words[0].start + 0.08
    assert hit.end >= words[take2_start_idx - 1].end - 0.08
    assert hit.end <= words[take2_start_idx].start
    assert _kept_words(words, retakes) == expected_kept


def test_retake_prefilter_skips_sequence_matcher_on_disjoint_units_and_keeps_exact_hits(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from podcast_mcp.edits.tighten import retakes as retakes_module
    from podcast_mcp.edits.tighten import retakes_guards as guards_module

    # Dense transcript: unrelated distractor sentences mixed with an uncued retake, a cued
    # short redo, and a two-sentence retake.
    distractor_words = _build_words(
        [
            (["Alpha", "beta", "gamma", "delta."], 0.8),
            (["Epsilon", "zeta", "eta", "theta."], 0.8),
            (["Iota", "kappa", "lambda", "mu."], 0.8),
            (["Nu", "xi", "omicron", "pi."], 0.8),
            (["Rho", "sigma", "tau", "upsilon."], 0.8),
        ]
    )
    sm_calls = 0
    real_sm = guards_module.SequenceMatcher

    def counting_sm(*args, **kwargs):
        nonlocal sm_calls
        sm_calls += 1
        return real_sm(*args, **kwargs)

    monkeypatch.setattr(guards_module, "SequenceMatcher", counting_sm)

    tighten_cfg = _defaults_no_pauses()["tighten"]
    assert retakes_module._collect_retake_candidates(distractor_words, "host", tighten_cfg) == []
    assert sm_calls == 0

    mixed_words = _build_words(
        [
            (["Alpha", "beta", "gamma", "delta."], 0.8),
            (["We", "built", "this", "microphone", "preamp."], 0.9),
            (["We", "built", "this", "microphone", "preamp", "yesterday."], 0.8),
            (["Epsilon", "zeta", "eta", "theta."], 0.8),
            (["I", "really", "love", "podcasts."], 0.8),
            (["Wait,", "I", "really", "love", "podcasts."], 0.8),
            (["Iota", "kappa", "lambda", "mu."], 0.8),
            (["Good", "rooms", "make", "clean", "recordings."], 0.3),
            (["Bad", "rooms", "ruin", "vocal", "clarity."], 1.1),
            (["Good", "rooms", "make", "clean", "recordings."], 0.3),
            (["Bad", "rooms", "ruin", "vocal", "clarity."], 0.5),
        ]
    )
    hits = retakes_module._collect_retake_candidates(mixed_words, "host", tighten_cfg)
    assert len(hits) == 3
    assert [h.reason for h in hits] == [
        "restart:retake:we built this microphone",
        "restart:retake:i really love podcasts",
        "restart:retake:good rooms make clean",
    ]


def test_overlaps_existing_index_parity_and_boundaries() -> None:
    import random

    from podcast_mcp.edits.tighten.retakes import _ExistingSpanIndex, _overlaps_existing

    raw_spans = [
        (10.0, 12.0),
        (2.0, 5.0),
        (4.0, 8.0),
        (15.0, 15.0 + 2e-6),
        (20.0, 22.0),
    ]
    idx = _ExistingSpanIndex.build(raw_spans)
    boundary_probes = [
        (1.0, 1.0),
        (2.0, 5.0),
        (2.0 - 1e-6, 5.0 + 1e-6),
        (2.0 - 2e-6, 5.0 + 2e-6),
        (1.0, 3.0),  # exact 0.5 * 2.0 overlap with (2.0, 5.0)
        (1.0, 2.999999),
        (15.0 + 1e-7, 15.0 + 5e-7),  # span < 1e-6 contained in (15.0, 15.0 + 2e-6)
        (15.0 - 5e-7, 15.0 - 1e-7),  # tiny span outside
    ]
    rng = random.Random(7407)
    for _ in range(200):
        s = rng.uniform(0.0, 25.0)
        boundary_probes.append((s, s + rng.uniform(0.0, 6.0)))
    for lo, hi in boundary_probes:
        assert _overlaps_existing(lo, hi, idx) == _overlaps_existing(lo, hi, raw_spans)


def test_passes_similarity_prefilter_lossless_parity_with_retake_similarity() -> None:
    import random

    from podcast_mcp.edits.tighten.retakes import _passes_similarity_prefilter
    from podcast_mcp.edits.tighten.retakes_guards import _retake_similarity

    vocab = ("we", "the", "a", "podcast", "audio", "clean", "edit", "clip", "mic", "and", "to")
    rng = random.Random(7407)
    checked_positive = 0
    for _ in range(1500):
        a = tuple(rng.choices(vocab, k=rng.randint(1, 10)))
        if rng.random() < 0.35:
            # Perturb a so many pairs pass _retake_similarity too.
            b_list = list(a)
            if b_list and rng.random() < 0.5:
                b_list[rng.randrange(len(b_list))] = rng.choice(vocab)
            if rng.random() < 0.5:
                b_list.append(rng.choice(vocab))
            b = tuple(b_list)
        else:
            b = tuple(rng.choices(vocab, k=rng.randint(1, 10)))
        for has_cue in (False, True):
            for clean in (False, True):
                for multi in (False, True):
                    sim = _retake_similarity(
                        a,
                        b,
                        has_repair_cue=has_cue,
                        take1_clean_end=clean,
                        multi_sentence_redo=multi,
                    )
                    if sim is not None:
                        checked_positive += 1
                        assert _passes_similarity_prefilter(a, b, has_repair_cue=has_cue)
    assert checked_positive > 200


def test_retake_prefilter_skips_sequence_matcher_on_near_miss_length_and_counter_bounds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from podcast_mcp.edits.tighten import retakes as retakes_module
    from podcast_mcp.edits.tighten import retakes_guards as guards_module

    # Sentences share one content word ("podcast") so they reach _score_take2_window,
    # yet fail the multiset/length upper bound without invoking SequenceMatcher.
    near_miss_words = _build_words(
        [
            (["This", "podcast", "episode", "covers", "acoustics", "today."], 0.8),
            (["That", "podcast", "interview", "explored", "lighting", "yesterday."], 0.8),
            (["Every", "podcast", "studio", "needs", "isolation", "panels."], 0.8),
        ]
    )
    sm_calls = 0
    real_sm = guards_module.SequenceMatcher

    def counting_sm(*args, **kwargs):
        nonlocal sm_calls
        sm_calls += 1
        return real_sm(*args, **kwargs)

    monkeypatch.setattr(guards_module, "SequenceMatcher", counting_sm)
    tighten_cfg = _defaults_no_pauses()["tighten"]
    assert retakes_module._collect_retake_candidates(near_miss_words, "host", tighten_cfg) == []
    assert sm_calls == 0

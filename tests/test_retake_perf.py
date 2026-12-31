"""Parity and structural call-count invariants for retake detection optimizations (#7497)."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.pause_floor import PeerSpeechIndex, PeerTrackSpeechIndex
from podcast_mcp.edits.tighten import retakes as retakes_module
from podcast_mcp.edits.tighten import retakes_guards as guards_module
from podcast_mcp.edits.tighten import retakes_vocab as vocab_module
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)


def _words(sentences: list[tuple[list[str], float]]) -> list[TranscriptWord]:
    out: list[TranscriptWord] = []
    t = 0.0
    for tokens, gap_after in sentences:
        for tok in tokens:
            out.append(TranscriptWord(text=tok, start=t, end=t + 0.2))
            t += 0.3
        t += gap_after
    return out


def test_segment_units_computes_lexicon_once_and_slice_tail_matches_build_unit() -> None:
    words = _words(
        [
            (["Wait,", "we", "built", "this", "podcast", "editor."], 0.8),
            (["Actually", "no,", "we", "built", "this", "editor", "today!"], 0.8),
        ]
    )
    calls = 0
    real_lex = retakes_module.lexicon_form

    def counting_lex(text: str) -> str:
        nonlocal calls
        calls += 1
        return real_lex(text)

    with patch.object(retakes_module, "lexicon_form", counting_lex):
        units = retakes_module._segment_units(words)

    assert len(units) == 2
    assert calls == len(words)
    for unit in units:
        if len(unit.tokens) > 2:
            assert retakes_module._slice_tail_unit(words, unit, 1) == retakes_module._build_unit(
                words, list(unit.word_indices[1:])
            )


def test_unit_end_flags_and_phrase_index_parity() -> None:
    samples = [
        "hello",
        "Wait?",
        "done?!",
        "well...",
        "stop\u2014",
        "cut\u2026",
        "dash-",
        "hello,",
        "intro:",
        "clean.",
        '"quoted."',
        "  spaced!  ",
        "",
    ]
    for raw in samples:
        assert vocab_module._unit_end_flags(raw) == (
            vocab_module._ends_question(raw),
            vocab_module._ends_clean_sentence(raw),
            vocab_module._ends_clause(raw),
            vocab_module._ends_restart_marker(raw),
        )

    probe_tokens = [
        (),
        ("um",),
        ("let", "me", "try", "that", "again"),
        ("wait", "hang", "on"),
        ("start", "over", "now"),
        ("hold", "on", "please", "try", "again"),
        ("unrelated", "words", "only"),
    ]
    for toks in probe_tokens:
        assert vocab_module._contains_explicit_retake_phrase(toks) == vocab_module._contains_phrase(
            toks, vocab_module._EXPLICIT_RETAKE_PHRASES
        )
        for ends_q in (False, True):
            assert vocab_module._contains_repair_cue(toks, ends_question=ends_q) == (
                bool(toks)
                and (
                    vocab_module._contains_phrase(toks, vocab_module._BASE_CUE_PHRASES)
                    or any(
                        t
                        in (
                            vocab_module._REPAIR_CUE_WORDS - vocab_module._NEGATIVE_ANSWER_WORDS
                            if ends_q
                            else vocab_module._REPAIR_CUE_WORDS
                        )
                        for t in toks
                    )
                )
            )


def test_excluded_and_short_clean_units_skip_take1_matching() -> None:
    words = _words(
        [
            (["Um."], 0.8),
            (["Uh."], 0.8),
            (["Yeah."], 0.8),
            (["Okay."], 0.8),
            (["So", "clean."], 0.8),
            (["Right", "now."], 0.8),
            (["Um", "uh", "yeah", "okay."], 0.8),
        ]
        * 20
    )
    tighten_cfg = load_defaults()["tighten"]
    match_calls = 0
    real_find = retakes_module._find_best_retake_match

    def counting_find(*args, **kwargs):
        nonlocal match_calls
        match_calls += 1
        return real_find(*args, **kwargs)

    with patch.object(retakes_module, "_find_best_retake_match", counting_find):
        hits = retakes_module._collect_retake_candidates(words, "host", tighten_cfg)

    assert hits == []
    assert match_calls == 0


def test_retake_single_sequence_matcher_exact_identity_and_lazy_peer_checks(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Exact identical retake uses O(n) equality fast-path with zero SequenceMatcher calls.
    sm_calls = 0
    real_sm = guards_module.SequenceMatcher

    def counting_sm(*args, **kwargs):
        nonlocal sm_calls
        sm_calls += 1
        return real_sm(*args, **kwargs)

    monkeypatch.setattr(guards_module, "SequenceMatcher", counting_sm)

    exact_words = _words(
        [
            (["We", "built", "this", "podcast", "editor."], 0.8),
            (["We", "built", "this", "podcast", "editor."], 0.8),
        ]
    )
    tighten_cfg = load_defaults()["tighten"]
    hits_exact = retakes_module._collect_retake_candidates(exact_words, "host", tighten_cfg)
    assert len(hits_exact) == 1
    assert sm_calls == 0

    # Non-contraction near-retake shares one SequenceMatcher for contrast + scoring (not two).
    sm_calls = 0
    sim = guards_module._retake_similarity(
        ("we", "built", "this", "podcast", "editor"),
        ("we", "built", "this", "podcast", "editor", "yesterday"),
        has_repair_cue=False,
        take1_clean_end=True,
    )
    assert sim is not None
    assert sm_calls == 1

    # With unrelated sentences + peer speech, _peer_spoke_between and _overlaps_existing stay lazy.
    p = EpisodeProject.create("lazy-peer", str(tmp_path))
    host_words = _words(
        [
            (["Alpha", "beta", "gamma", "delta."], 0.8),
            (["Epsilon", "zeta", "eta", "theta."], 0.8),
            (["Iota", "kappa", "lambda", "mu."], 0.8),
            (["We", "shipped", "the", "clean", "mix."], 0.8),
            (["We", "shipped", "the", "clean", "mix", "fast."], 0.8),
        ]
    )
    guest_words = _words([(["Peer", "comment", "unrelated", "here."], 2.0)])
    p.timeline.tracks.extend(
        [
            Track(
                id="host",
                label="host",
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path="raw/host.wav", duration_sec=30.0),
            ),
            Track(
                id="guest",
                label="guest",
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path="raw/guest.wav", duration_sec=30.0),
            ),
        ]
    )
    p.timeline.clips.extend(
        [
            Clip(id="c_h", track_id="host", source_start=0.0, source_end=30.0, timeline_start=0.0),
            Clip(
                id="c_g",
                track_id="guest",
                source_start=0.0,
                source_end=30.0,
                timeline_start=0.0,
            ),
        ]
    )
    p.transcripts.extend(
        [
            Transcript(track_id="host", words=host_words),
            Transcript(track_id="guest", words=guest_words),
        ]
    )
    p.timeline.duration_sec = 30.0

    shared_idx = PeerSpeechIndex.build([(w.start, w.end, "guest") for w in guest_words])
    peer_indexes = {"host": PeerTrackSpeechIndex(shared_idx, "host")}

    peer_calls = 0
    real_peer = retakes_module._peer_spoke_between

    def counting_peer(*args, **kwargs):
        nonlocal peer_calls
        peer_calls += 1
        return real_peer(*args, **kwargs)

    monkeypatch.setattr(retakes_module, "_peer_spoke_between", counting_peer)
    hits = retakes_module._collect_retake_candidates(
        host_words,
        "host",
        tighten_cfg,
        project=p,
        peer_indexes=peer_indexes,
        existing_spans=[(100.0, 102.0)],
    )
    assert len(hits) == 1
    assert peer_calls == 1


def test_k_ge_2_content_gate_and_dense_3h_call_count_budget(tmp_path) -> None:
    p = EpisodeProject.create("dense-3h", str(tmp_path))
    dur = 10800.0
    pattern: list[tuple[list[str], float]] = [
        (["We", "built", "this", "podcast", "editor", "today."], 0.15),
        (["Wait", "no", "we", "built", "this", "podcast", "editor", "yesterday."], 0.8),
        (["Honestly,", "I", "think", "the", "timing", "feels", "super", "clean."], 0.15),
        (
            [
                "Sorry,",
                "start",
                "over.",
                "Honestly,",
                "I",
                "think",
                "the",
                "timing",
                "feels",
                "super",
                "crisp.",
            ],
            0.8,
        ),
        (["Let's", "ship", "the", "release", "tonight."], 0.15),
        (["Wait", "hang", "on."], 0.15),
        (["Uh", "let's", "ship", "the", "beta", "release", "tonight."], 0.8),
        (["Good", "rooms", "make", "clean", "recordings."], 0.15),
        (["Bad", "rooms", "ruin", "vocal", "clarity."], 0.8),
    ]
    words = _words(pattern * 100)  # ~5,800 dense retake-heavy words
    p.timeline.tracks.append(
        Track(
            id="host",
            label="host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=dur),
        )
    )
    p.timeline.clips.append(
        Clip(id="c_h", track_id="host", source_start=0.0, source_end=dur, timeline_start=0.0)
    )
    p.transcripts.append(Transcript(track_id="host", words=words))
    p.timeline.duration_sec = dur
    tighten_cfg = load_defaults()["tighten"]

    eval_calls = 0
    sm_calls = 0
    real_eval = retakes_module._eval_take2_candidate
    real_sm = guards_module.SequenceMatcher

    def counting_eval(*args, **kwargs):
        nonlocal eval_calls
        eval_calls += 1
        return real_eval(*args, **kwargs)

    def counting_sm(*args, **kwargs):
        nonlocal sm_calls
        sm_calls += 1
        return real_sm(*args, **kwargs)

    with (
        patch.object(retakes_module, "_eval_take2_candidate", counting_eval),
        patch.object(guards_module, "SequenceMatcher", counting_sm),
    ):
        hits = retakes_module._collect_retake_candidates(words, "host", tighten_cfg, project=p)

    # Exact deterministic candidate count & bounded work regardless of CI runner speed.
    assert len(hits) == 300
    assert eval_calls <= 1_500, f"unexpected _eval_take2_candidate calls: {eval_calls}"
    assert sm_calls <= 1_000, f"unexpected SequenceMatcher calls: {sm_calls}"

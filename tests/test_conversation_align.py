"""Tests for conversation-clock alignment scorer."""

from __future__ import annotations

import collections
import dataclasses
import json
import random
import statistics
import wave
from pathlib import Path
from typing import Any
from unittest.mock import patch

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import align_speech as _speech
from podcast_mcp.edits.align_acoustic import (
    AcousticOffset,
    _confirm_large_move,
    acoustic_clip_offset,
)
from podcast_mcp.edits.align_apply import (
    apply_alignment_plans,
    restore_clip_geometry,
    snapshot_clip_geometry,
)
from podcast_mcp.edits.align_artifact import write_alignment_artifact
from podcast_mcp.edits.align_clips import durations_match
from podcast_mcp.edits.align_gaps import (
    first_utterance_end,
    late_join_offset,
    silence_midpoint_score,
)
from podcast_mcp.edits.align_placement import offset_to_clip_geometry
from podcast_mcp.edits.align_plan import (
    REFERENCE_METHOD,
    UNCONFIRMED_HOLD,
    AlignResult,
    ClipAlignPlan,
    _list_preview,
)
from podcast_mcp.edits.align_speech import (
    _is_common_ngram,
    _weighted_median,
    bleed_phrase_offsets,
    build_bleed_ref,
    own_speech_tokens,
)
from podcast_mcp.edits.conversation_align import plan_conversation_alignment, run_conversation_align
from podcast_mcp.engines.alignment_key import ingest_alignment_key
from podcast_mcp.engines.source_overlaps import same_source_timeline_overlaps
from podcast_mcp.engines.transcript_align import WordToken
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    ProjectMeta,
    SourceRecording,
    SpeakerIngestAlignment,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.models.clip_timing import ClipTiming, TimingStep
from podcast_mcp.util.wer import normalize_token


def _project(
    tmp_path: Path, tracks: list[tuple[str, float, list[TranscriptWord]]]
) -> EpisodeProject:
    p = EpisodeProject(
        meta=ProjectMeta(name="align-test", workspace_dir=str(tmp_path)),
    )
    for tid, dur, words in tracks:
        p.tracks.append(
            Track(
                id=tid,
                label=tid.title(),
                role=TrackRole.DIALOGUE,
                speaker=tid.title(),
                media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=dur),
            )
        )
        p.clips.append(
            Clip(
                id=f"clip_{tid}",
                track_id=tid,
                source_start=0.0,
                source_end=dur,
                timeline_start=0.0,
            )
        )
        p.transcripts.append(Transcript(track_id=tid, words=words))
    return p


def test_silence_midpoint_score_matches_linear_nearest_search() -> None:
    reference = [(0.0, 1.0), (3.0, 4.0), (7.0, 8.0)]
    source = [(1.0, 1.2), (2.0, 2.4), (4.2, 4.4)]
    silences = [(1.0, 3.0), (4.0, 7.0)]
    mids = [(a + b) / 2 for a, b in silences]
    for offset in (-1.0, 0.0, 0.8, 2.0, 4.0):
        errors = []
        inside = 0
        for start, end in source:
            center = (start + end) / 2 + offset
            best = min(range(len(mids)), key=lambda i: abs(mids[i] - center))
            a, b = silences[best]
            if a <= center <= b:
                inside += 1
                errors.append(abs(mids[best] - center) / max((b - a) / 2, 0.1))
            else:
                errors.append(1.0 + min(abs(center - a), abs(center - b)))
        errors.sort()
        expected = inside * 3.0 - errors[len(errors) // 2] * 8.0 - 0.01 * abs(offset)
        assert silence_midpoint_score(reference, source, offset) == pytest.approx(expected)


def test_bleed_phrase_offsets_median() -> None:
    ref = [
        WordToken("hello", 10.0, 10.3, 0.9),
        WordToken("there", 10.3, 10.6, 0.9),
        WordToken("friend", 10.6, 11.0, 0.9),
        WordToken("yes", 20.0, 20.2, 0.9),
        WordToken("indeed", 20.2, 20.5, 0.9),
        WordToken("okay", 20.5, 20.8, 0.9),
    ]
    # Same phrases 5s earlier in guest file → guest offset +5 (plays later)
    src = [
        WordToken("hello", 5.0, 5.3, 0.9),
        WordToken("there", 5.3, 5.6, 0.9),
        WordToken("friend", 5.6, 6.0, 0.9),
        WordToken("yes", 15.0, 15.2, 0.9),
        WordToken("indeed", 15.2, 15.5, 0.9),
        WordToken("okay", 15.5, 15.8, 0.9),
    ]
    off, clustered, detail = bleed_phrase_offsets(ref, src, min_matches=2)
    assert off is not None
    assert abs(off - 5.0) < 0.05
    assert len(clustered) >= 2
    assert detail


def test_own_speech_drops_bleed_ngrams() -> None:
    host = [
        WordToken("the", 0.0, 0.2, 0.9),
        WordToken("quick", 0.2, 0.4, 0.9),
        WordToken("brown", 0.4, 0.6, 0.9),
    ]
    guest = [
        WordToken("the", 0.0, 0.2, 0.9),
        WordToken("quick", 0.2, 0.4, 0.9),
        WordToken("brown", 0.4, 0.6, 0.9),
        WordToken("fox", 1.0, 1.2, 0.9),
    ]
    own = own_speech_tokens(guest, [host], n=3)
    texts = [w.text for w in own]
    assert "fox" in texts
    assert texts.count("the") + texts.count("quick") + texts.count("brown") < 3


def test_offset_to_clip_geometry() -> None:
    assert offset_to_clip_geometry(5.0, media_duration=100.0) == (0.0, 100.0, 5.0)
    assert offset_to_clip_geometry(-30.0, media_duration=100.0) == (30.0, 100.0, 0.0)


def test_durations_match_epsilon() -> None:
    assert durations_match(60.0, 60.04)
    # Near-exact only — multi-second ISO skew is not a same-length prior.
    assert not durations_match(60.0, 60.2)
    assert not durations_match(60.0, 65.0)
    assert not durations_match(466.0, 474.0)
    assert durations_match(474.0, 474.02)
    assert not durations_match(400.0, 474.0)


def test_whisper_jitter_bleed_holds_identity(tmp_path: Path) -> None:
    """Sub-second bleed with acoustic ~0 stays at identity (true sync)."""
    from podcast_mcp.edits.align_acoustic import AcousticOffset

    host_words = [
        TranscriptWord(text="hello", start=10.0, end=10.3, confidence=0.9),
        TranscriptWord(text="there", start=10.3, end=10.6, confidence=0.9),
        TranscriptWord(text="friend", start=10.6, end=11.0, confidence=0.9),
        TranscriptWord(text="yes", start=20.0, end=20.2, confidence=0.9),
        TranscriptWord(text="indeed", start=20.2, end=20.5, confidence=0.9),
        TranscriptWord(text="okay", start=20.5, end=20.8, confidence=0.9),
        TranscriptWord(text="unique", start=30.0, end=30.4, confidence=0.9),
        TranscriptWord(text="host", start=30.4, end=30.7, confidence=0.9),
        TranscriptWord(text="only", start=30.7, end=31.0, confidence=0.9),
    ]
    # Same phrases ~0.4s earlier on guest (Whisper mic bias), not a late join
    guest_words = [
        TranscriptWord(text="hello", start=9.6, end=9.9, confidence=0.9),
        TranscriptWord(text="there", start=9.9, end=10.2, confidence=0.9),
        TranscriptWord(text="friend", start=10.2, end=10.6, confidence=0.9),
        TranscriptWord(text="yes", start=19.56, end=19.76, confidence=0.9),
        TranscriptWord(text="indeed", start=19.76, end=20.06, confidence=0.9),
        TranscriptWord(text="okay", start=20.06, end=20.36, confidence=0.9),
        TranscriptWord(text="guest", start=25.0, end=25.3, confidence=0.9),
        TranscriptWord(text="reply", start=25.3, end=25.6, confidence=0.9),
        TranscriptWord(text="here", start=25.6, end=25.9, confidence=0.9),
    ]
    proj = _project(
        tmp_path,
        [
            ("host", 100.0, host_words),
            ("guest", 90.0, guest_words),
        ],
    )

    def synced_acoustic(_ref: Path, _src: Path) -> AcousticOffset:
        return AcousticOffset(0.01, peak=0.2, n_windows=3, detail="synced")

    result = plan_conversation_alignment(
        proj,
        defaults={"align": {"min_bleed_matches": 2}, "_align_acoustic_fn": synced_acoustic},
    )
    guest = next(p for p in result.plans if p.track_id == "guest")
    assert guest.method == "bleed_near_identity"
    assert abs(guest.offset_sec) < 1e-6
    assert guest.bleed_offset_sec is not None
    assert abs(guest.bleed_offset_sec) < 1.0
    apply_alignment_plans(proj, result, defaults=load_defaults())
    gclip = next(c for c in proj.clips if c.track_id == "guest")
    assert abs(gclip.timeline_start) < 1e-6
    assert abs(gclip.source_start) < 1e-6


def test_small_bleed_applies_when_acoustic_agrees(tmp_path: Path) -> None:
    """Sub-second bleed confirmed by acoustic lag advances the late source."""
    from podcast_mcp.edits.align_acoustic import AcousticOffset

    host_words = [
        TranscriptWord(text="hello", start=10.0, end=10.3, confidence=0.9),
        TranscriptWord(text="there", start=10.3, end=10.6, confidence=0.9),
        TranscriptWord(text="friend", start=10.6, end=11.0, confidence=0.9),
        TranscriptWord(text="yes", start=20.0, end=20.2, confidence=0.9),
        TranscriptWord(text="indeed", start=20.2, end=20.5, confidence=0.9),
        TranscriptWord(text="okay", start=20.5, end=20.8, confidence=0.9),
        TranscriptWord(text="unique", start=30.0, end=30.4, confidence=0.9),
        TranscriptWord(text="host", start=30.4, end=30.7, confidence=0.9),
        TranscriptWord(text="only", start=30.7, end=31.0, confidence=0.9),
    ]
    guest_words = [
        TranscriptWord(text="hello", start=10.46, end=10.76, confidence=0.9),
        TranscriptWord(text="there", start=10.76, end=11.06, confidence=0.9),
        TranscriptWord(text="friend", start=11.06, end=11.46, confidence=0.9),
        TranscriptWord(text="yes", start=20.46, end=20.66, confidence=0.9),
        TranscriptWord(text="indeed", start=20.66, end=20.96, confidence=0.9),
        TranscriptWord(text="okay", start=20.96, end=21.26, confidence=0.9),
        TranscriptWord(text="guest", start=25.0, end=25.3, confidence=0.9),
        TranscriptWord(text="reply", start=25.3, end=25.6, confidence=0.9),
        TranscriptWord(text="here", start=25.6, end=25.9, confidence=0.9),
    ]
    proj = _project(
        tmp_path,
        [
            ("host", 100.0, host_words),
            ("guest", 90.0, guest_words),
        ],
    )

    def late_acoustic(_ref: Path, _src: Path) -> AcousticOffset:
        return AcousticOffset(-0.45, peak=0.25, n_windows=5, detail="acoustic median=-0.450s")

    result = plan_conversation_alignment(
        proj,
        defaults={"align": {"min_bleed_matches": 2}, "_align_acoustic_fn": late_acoustic},
    )
    guest = next(p for p in result.plans if p.track_id == "guest")
    assert guest.method == "bleed_acoustic"
    assert abs(guest.offset_sec - (-0.45)) < 0.02
    apply_alignment_plans(proj, result, defaults=load_defaults())
    gclip = next(c for c in proj.clips if c.track_id == "guest")
    assert abs(gclip.source_start - 0.45) < 0.02
    assert abs(gclip.timeline_start) < 1e-6


def test_near_equal_iso_durations_not_same_length_prior(tmp_path: Path) -> None:
    # Multi-second stop-time skew must not set same_length_prior.
    host_words = [
        TranscriptWord(text="aaa", start=0.0, end=1.0, confidence=0.9),
        TranscriptWord(text="bbb", start=0.2, end=0.8, confidence=0.9),
        TranscriptWord(text="ccc", start=0.4, end=0.9, confidence=0.9),
        TranscriptWord(text="one", start=0.0, end=2.0, confidence=0.9),
        TranscriptWord(text="two", start=4.0, end=6.0, confidence=0.9),
        TranscriptWord(text="three", start=8.0, end=10.0, confidence=0.9),
        TranscriptWord(text="four", start=12.0, end=14.0, confidence=0.9),
        TranscriptWord(text="five", start=16.0, end=18.0, confidence=0.9),
        TranscriptWord(text="six", start=20.0, end=22.0, confidence=0.9),
    ]
    guest_words = [
        TranscriptWord(text="xxx", start=2.0, end=4.0, confidence=0.9),
        TranscriptWord(text="yyy", start=6.0, end=8.0, confidence=0.9),
        TranscriptWord(text="zzz", start=10.0, end=12.0, confidence=0.9),
        TranscriptWord(text="ggg", start=2.1, end=3.9, confidence=0.9),
        TranscriptWord(text="hhh", start=6.1, end=7.9, confidence=0.9),
        TranscriptWord(text="iii", start=10.1, end=11.9, confidence=0.9),
        TranscriptWord(text="jjj", start=14.1, end=15.9, confidence=0.9),
        TranscriptWord(text="kkk", start=18.1, end=19.9, confidence=0.9),
        TranscriptWord(text="lll", start=22.1, end=23.9, confidence=0.9),
    ]
    proj = _project(
        tmp_path,
        [
            ("host", 466.0, host_words),
            ("guest", 474.0, guest_words),
        ],
    )
    result = plan_conversation_alignment(proj, defaults=load_defaults())
    guest = next(p for p in result.plans if p.track_id == "guest")
    assert not guest.same_length_prior


def test_first_utterance_end_merges_close_islands() -> None:
    tokens = [
        WordToken("its", 30.0, 30.3, 0.9),
        WordToken("me", 30.3, 30.5, 0.9),
        WordToken("hello", 30.5, 31.0, 0.9),
        WordToken("friend", 31.0, 33.5, 0.9),
        # Short gap — still same utterance
        WordToken("again", 35.6, 35.9, 0.9),
        # Long gap — new utterance
        WordToken("later", 50.0, 50.4, 0.9),
    ]
    assert first_utterance_end(tokens, max_gap_sec=2.5) == pytest.approx(35.9)
    assert first_utterance_end(tokens, max_gap_sec=1.0) == pytest.approx(33.5)


def test_late_join_offset_parks_first_island_in_host_silence() -> None:
    """Interval-only: delay places first utterance center in a fitting host silence."""
    # Host speaks through where guest would land at identity; silence later.
    host = [(0.0, 45.0), (55.0, 80.0)]
    # Guest first island after leading silence; needs ~+15-25s into [45, 55].
    guest = [(30.0, 35.0), (75.0, 78.0)]
    off, detail = late_join_offset(host, guest, max_offset_sec=120.0)
    assert off is not None
    assert detail is not None
    assert abs(off) > 2.0
    assert abs(off) < 100.0
    center = (30.0 + 35.0) / 2.0 + off
    assert 45.0 <= center <= 55.0


def test_late_join_occupancy_into_host_silence(tmp_path: Path) -> None:
    """Nameless late join: park first real island in a host silence that fits it."""
    host_words = [
        TranscriptWord(text="welcome", start=1.0, end=1.4, confidence=0.9),
        TranscriptWord(text="everyone", start=1.4, end=1.9, confidence=0.9),
        TranscriptWord(text="today", start=1.9, end=2.3, confidence=0.9),
        TranscriptWord(text="we", start=10.0, end=10.2, confidence=0.9),
        TranscriptWord(text="have", start=10.2, end=10.5, confidence=0.9),
        TranscriptWord(text="news", start=10.5, end=10.9, confidence=0.9),
        # Continuous host speech through where guest would land at identity
        *[
            TranscriptWord(
                text=f"h{i}",
                start=float(i),
                end=float(i) + 0.8,
                confidence=0.9,
            )
            for i in range(12, 46, 2)
        ],
        # Host silence ~46-66s (room for guest first island)
        TranscriptWord(text="unique", start=66.0, end=66.4, confidence=0.9),
        TranscriptWord(text="host", start=66.4, end=66.7, confidence=0.9),
        TranscriptWord(text="line", start=66.7, end=67.0, confidence=0.9),
        TranscriptWord(text="more", start=80.0, end=80.4, confidence=0.9),
        TranscriptWord(text="host", start=80.4, end=80.7, confidence=0.9),
        TranscriptWord(text="talk", start=80.7, end=81.0, confidence=0.9),
    ]
    guest_words = [
        # Whisper silence hallucination — must not be first island
        TranscriptWord(text="you.", start=0.9, end=9.0, confidence=0.5),
        TranscriptWord(text="its", start=30.0, end=30.3, confidence=0.9),
        TranscriptWord(text="me", start=30.3, end=30.5, confidence=0.9),
        TranscriptWord(text="the", start=31.28, end=31.36, confidence=0.9),
        TranscriptWord(text="favorite", start=31.36, end=31.72, confidence=0.9),
        TranscriptWord(text="speaker", start=31.72, end=33.46, confidence=0.9),
        TranscriptWord(text="here", start=35.64, end=35.92, confidence=0.9),
        TranscriptWord(text="friend", start=75.0, end=75.4, confidence=0.9),
        TranscriptWord(text="again", start=75.4, end=75.8, confidence=0.9),
        TranscriptWord(text="today", start=75.8, end=76.2, confidence=0.9),
        TranscriptWord(text="more", start=90.0, end=90.3, confidence=0.9),
        TranscriptWord(text="guest", start=90.3, end=90.6, confidence=0.9),
        TranscriptWord(text="talk", start=90.6, end=91.0, confidence=0.9),
    ]
    # First utterance ~[30, 35.92], silence mid ~56 -> delay ~20-26s (not 0 / wall).
    proj = _project(
        tmp_path,
        [
            ("host", 474.0, host_words),
            ("guest", 463.0, guest_words),
        ],
    )
    result = plan_conversation_alignment(
        proj, defaults={"_align_acoustic_confirm_fn": _confirm(residual=0.0)}
    )
    guest = next(p for p in result.plans if p.track_id == "guest")
    assert guest.method in {"gaps_late", "gaps"}
    assert abs(guest.offset_sec) > 2.0
    assert abs(guest.offset_sec) < 100.0
    # Session placement of first island center should sit in host silence [46, 66].
    island_center_file = (30.0 + 35.92) / 2.0
    session_center = island_center_file + guest.offset_sec
    assert 46.0 <= session_center <= 66.0
    apply_alignment_plans(proj, result, defaults=load_defaults())
    gclip = next(c for c in proj.clips if c.track_id == "guest")
    assert abs(gclip.timeline_start - guest.offset_sec) < 0.05


def test_same_length_exact_holds_wall_occupancy(tmp_path: Path) -> None:
    """Exact equal duration: do not apply ±max_offset wall."""
    host_words = [
        TranscriptWord(text=f"h{i}", start=float(i), end=float(i) + 0.5, confidence=0.9)
        for i in range(0, 40, 2)
    ]
    guest_words = [
        TranscriptWord(text=f"g{i}", start=float(i), end=float(i) + 0.5, confidence=0.9)
        for i in range(0, 40, 2)
    ]
    proj = _project(
        tmp_path,
        [
            ("host", 50.0, host_words),
            ("guest", 50.0, guest_words),
        ],
    )
    result = plan_conversation_alignment(
        proj,
        defaults={"align": {"max_offset_sec": 5.0, "coarse_step_sec": 1.0, "fine_step_sec": 0.5}},
    )
    guest = next(p for p in result.plans if p.track_id == "guest")
    assert abs(guest.offset_sec) < 1.0
    assert guest.method in {"same_length", "weak_hold", "gaps", "gaps_prior", "hold"}
    assert guest.method == "hold"


def test_plan_bleed_preferred(tmp_path: Path) -> None:
    host_words = [
        TranscriptWord(text="hello", start=10.0, end=10.3, confidence=0.9),
        TranscriptWord(text="there", start=10.3, end=10.6, confidence=0.9),
        TranscriptWord(text="friend", start=10.6, end=11.0, confidence=0.9),
        TranscriptWord(text="yes", start=20.0, end=20.2, confidence=0.9),
        TranscriptWord(text="indeed", start=20.2, end=20.5, confidence=0.9),
        TranscriptWord(text="okay", start=20.5, end=20.8, confidence=0.9),
        TranscriptWord(text="unique", start=30.0, end=30.4, confidence=0.9),
        TranscriptWord(text="host", start=30.4, end=30.7, confidence=0.9),
        TranscriptWord(text="only", start=30.7, end=31.0, confidence=0.9),
    ]
    guest_words = [
        TranscriptWord(text="hello", start=5.0, end=5.3, confidence=0.9),
        TranscriptWord(text="there", start=5.3, end=5.6, confidence=0.9),
        TranscriptWord(text="friend", start=5.6, end=6.0, confidence=0.9),
        TranscriptWord(text="yes", start=15.0, end=15.2, confidence=0.9),
        TranscriptWord(text="indeed", start=15.2, end=15.5, confidence=0.9),
        TranscriptWord(text="okay", start=15.5, end=15.8, confidence=0.9),
        TranscriptWord(text="guest", start=25.0, end=25.3, confidence=0.9),
        TranscriptWord(text="reply", start=25.3, end=25.6, confidence=0.9),
        TranscriptWord(text="here", start=25.6, end=25.9, confidence=0.9),
    ]
    proj = _project(
        tmp_path,
        [
            ("host", 100.0, host_words),
            ("guest", 90.0, guest_words),
        ],
    )
    result = plan_conversation_alignment(
        proj,
        defaults={"align": {"min_bleed_matches": 2}, "_align_acoustic_confirm_fn": _confirm()},
    )
    assert result.skipped_reason is None
    guest = next(p for p in result.plans if p.track_id == "guest")
    assert guest.method == "bleed"
    assert guest.acoustic_confirmed is True
    assert abs(guest.offset_sec - 5.02) < 0.01
    apply_alignment_plans(proj, result, defaults=load_defaults())
    gclip = next(c for c in proj.clips if c.track_id == "guest")
    assert abs(gclip.timeline_start - 5.02) < 0.01


def test_reference_index_uses_default_min_confidence(tmp_path: Path) -> None:
    def words(spec: list[tuple[str, float]], conf: float) -> list[TranscriptWord]:
        return [TranscriptWord(text=t, start=s, end=s + 0.3, confidence=conf) for t, s in spec]

    shared = ["hello", "there", "friend", "yes", "indeed", "okay"]
    host_spec = [(w, 10.0 + 0.3 * i) for i, w in enumerate(shared)]
    guest_spec = [(w, 5.0 + 0.3 * i) for i, w in enumerate(shared)]
    tokens = [WordToken(t, s, s + 0.3, 0.7) for t, s in host_spec]
    default_ref = build_bleed_ref(tokens)
    strict_ref = build_bleed_ref(tokens, min_confidence=0.9)
    assert default_ref.grams
    assert not strict_ref.grams
    assert default_ref != strict_ref

    proj = _project(
        tmp_path,
        [
            ("host", 100.0, words(host_spec, 0.7)),
            ("guest", 90.0, words(guest_spec, 0.9)),
        ],
    )
    result = plan_conversation_alignment(
        proj,
        defaults={"align": {"min_bleed_matches": 2}, "_align_acoustic_confirm_fn": _confirm()},
    )
    guest = next(p for p in result.plans if p.track_id == "guest")
    assert guest.method == "bleed"


def test_large_bleed_move_without_confirmation_is_held(tmp_path: Path) -> None:
    proj = _bleed5_project(tmp_path)
    result = plan_conversation_alignment(proj, defaults={"align": {"min_bleed_matches": 2}})
    guest = next(p for p in result.plans if p.track_id == "guest")
    assert guest.method == "unconfirmed_hold"
    assert guest.offset_sec == 0
    assert guest.candidate_offset_sec == pytest.approx(5.0, abs=0.01)
    assert guest.acoustic_confirmed is False
    assert "held unconfirmed" in result.summary()
    apply_alignment_plans(proj, result, defaults=load_defaults())
    gclip = next(c for c in proj.clips if c.track_id == "guest")
    assert gclip.timeline_start == 0


def test_large_move_rejected_when_residual_or_windows_disagree(tmp_path: Path) -> None:
    for stub in (_confirm(residual=0.6), _confirm(n=2)):
        proj = _bleed5_project(tmp_path)
        result = plan_conversation_alignment(
            proj,
            defaults={"align": {"min_bleed_matches": 2}, "_align_acoustic_confirm_fn": stub},
        )
        guest = next(p for p in result.plans if p.track_id == "guest")
        assert guest.method == "unconfirmed_hold"
        assert guest.offset_sec == 0


def test_late_join_without_confirmation_is_held(tmp_path: Path) -> None:
    proj = _late_join_project(tmp_path)
    result = plan_conversation_alignment(proj, defaults=load_defaults())
    guest = next(p for p in result.plans if p.track_id == "guest")
    assert guest.method == "unconfirmed_hold"
    assert guest.candidate_offset_sec is not None
    assert abs(guest.candidate_offset_sec) > 2.0


def test_confirm_runs_once_across_passes(tmp_path: Path) -> None:
    calls: list[float] = []

    def counting(_r: Path, _s: Path, cand: float) -> AcousticOffset:
        calls.append(cand)
        return AcousticOffset(0.02, peak=0.3, n_windows=5, detail="acoustic")

    proj = _bleed5_project(tmp_path)
    plan_conversation_alignment(
        proj,
        defaults={"align": {"min_bleed_matches": 2}, "_align_acoustic_confirm_fn": counting},
    )
    assert len(calls) == 1


def test_acoustic_clip_offset_source_shift(tmp_path: Path) -> None:
    ref = tmp_path / "ref.wav"
    src = tmp_path / "src.wav"
    ref.write_bytes(b"x")
    src.write_bytes(b"y")
    audio = np.ones(8000, dtype=np.float32) * 0.5
    src_starts: list[float] = []

    def load(path, *, start_sec, **_k):
        if path == src:
            src_starts.append(start_sec)
        return audio

    def estimate(_ref, _src, **_k):
        from podcast_mcp.engines.align import AlignmentResult

        return AlignmentResult(
            reference=ref, source=src, offset_sec=0.04, correlation_peak=0.9, peak_z=20.0
        )

    with (
        patch("podcast_mcp.edits.align_acoustic.probe_wav_duration_sec", return_value=600.0),
        patch("podcast_mcp.engines.align.load_mono_window", side_effect=load),
        patch("podcast_mcp.engines.align.estimate_offset_from_arrays", side_effect=estimate),
    ):
        out = acoustic_clip_offset(
            ref, src, starts=[15.0, 25.0, 45.0], source_shift_sec=20.0, min_peak=0.05
        )
        assert out is not None
        assert src_starts == [5.0, 25.0]
        src_starts.clear()
        acoustic_clip_offset(ref, src, source_shift_sec=3.0)
        assert src_starts and all(s >= 0 for s in src_starts)


def test_same_length_prior_holds(tmp_path: Path) -> None:
    # Alternating speech already at offset 0; same duration → keep identity
    host_words = [
        TranscriptWord(text="aaa", start=0.0, end=1.0, confidence=0.9),
        TranscriptWord(text="bbb", start=0.2, end=0.8, confidence=0.9),
        TranscriptWord(text="ccc", start=0.4, end=0.9, confidence=0.9),
        TranscriptWord(text="one", start=0.0, end=2.0, confidence=0.9),
        TranscriptWord(text="two", start=4.0, end=6.0, confidence=0.9),
        TranscriptWord(text="three", start=8.0, end=10.0, confidence=0.9),
    ]
    guest_words = [
        TranscriptWord(text="xxx", start=2.0, end=4.0, confidence=0.9),
        TranscriptWord(text="yyy", start=6.0, end=8.0, confidence=0.9),
        TranscriptWord(text="zzz", start=10.0, end=12.0, confidence=0.9),
        TranscriptWord(text="four", start=2.1, end=3.9, confidence=0.9),
        TranscriptWord(text="five", start=6.1, end=7.9, confidence=0.9),
        TranscriptWord(text="six", start=10.1, end=11.9, confidence=0.9),
    ]
    proj = _project(
        tmp_path,
        [
            ("host", 60.0, host_words),
            ("guest", 60.0, guest_words),
        ],
    )
    result = plan_conversation_alignment(proj, defaults=load_defaults())
    guest = next(p for p in result.plans if p.track_id == "guest")
    assert abs(guest.offset_sec) < 1.0 or guest.same_length_prior


def test_gap_at_max_offset_holds_zero(tmp_path: Path) -> None:
    """Hitting the search wall is treated as weak — keep identity."""
    host_words = [
        TranscriptWord(text=f"h{i}", start=float(i), end=float(i) + 0.5, confidence=0.9)
        for i in range(0, 40, 2)
    ]
    # Guest speech islands that only "fit" when shifted to the wall (no bleed overlap).
    guest_words = [
        TranscriptWord(text=f"g{i}", start=float(i), end=float(i) + 0.5, confidence=0.9)
        for i in range(0, 40, 2)
    ]
    proj = _project(
        tmp_path,
        [
            ("host", 50.0, host_words),
            ("guest", 50.0, guest_words),
        ],
    )
    result = plan_conversation_alignment(
        proj,
        defaults={"align": {"max_offset_sec": 5.0, "coarse_step_sec": 1.0, "fine_step_sec": 0.5}},
    )
    guest = next(p for p in result.plans if p.track_id == "guest")
    # Same-length prior or weak_hold — never leave a wall-hit large offset applied.
    assert abs(guest.offset_sec) < 1.0 or guest.method in {"same_length", "weak_hold", "bleed"}


def test_skip_single_track(tmp_path: Path) -> None:
    proj = _project(
        tmp_path,
        [("solo", 10.0, [TranscriptWord(text="hi", start=0.0, end=0.5, confidence=0.9)])],
    )
    result = plan_conversation_alignment(proj, defaults=load_defaults())
    assert result.skipped_reason is not None


def test_three_speakers_n_way(tmp_path: Path) -> None:
    def words(offset: float, label: str) -> list[TranscriptWord]:
        return [
            TranscriptWord(text=f"{label}a", start=offset, end=offset + 1, confidence=0.9),
            TranscriptWord(text=f"{label}b", start=offset + 0.2, end=offset + 0.8, confidence=0.9),
            TranscriptWord(text=f"{label}c", start=offset + 0.4, end=offset + 0.9, confidence=0.9),
            TranscriptWord(text="shared", start=offset + 5, end=offset + 5.3, confidence=0.9),
            TranscriptWord(text="phrase", start=offset + 5.3, end=offset + 5.6, confidence=0.9),
            TranscriptWord(text="here", start=offset + 5.6, end=offset + 5.9, confidence=0.9),
        ]

    # Guest starts 10s later in file than host/third for shared phrase
    host_w = words(0.0, "h")
    guest_w = words(10.0, "g")  # shared at 15 vs host 5 → offset -10?
    # bleed: ref_start - src_start for "shared phrase here"
    # host shared at 5, guest at 15 → offset = 5-15 = -10 → lead-in trim
    third_w = words(0.0, "t")
    proj = _project(
        tmp_path,
        [
            ("host", 80.0, host_w),
            ("guest", 90.0, guest_w),
            ("third", 80.0, third_w),
        ],
    )
    result = plan_conversation_alignment(proj, defaults=load_defaults())
    assert len(result.plans) == 3
    assert result.reference_track_id == "host"
    assert {p.track_id for p in result.plans} == {"host", "guest", "third"}


def _multi_file_project(tmp_path: Path, *, guest_a_sec: float = 30.0) -> EpisodeProject:
    from podcast_mcp.models import SourceRecording

    host_words = [
        TranscriptWord(text="hello", start=10.0, end=10.3, confidence=0.9),
        TranscriptWord(text="there", start=10.3, end=10.6, confidence=0.9),
        TranscriptWord(text="friend", start=10.6, end=11.0, confidence=0.9),
        TranscriptWord(text="yes", start=20.0, end=20.2, confidence=0.9),
        TranscriptWord(text="indeed", start=20.2, end=20.5, confidence=0.9),
        TranscriptWord(text="okay", start=20.5, end=20.8, confidence=0.9),
    ]
    # Guest part A: shared phrase early in file → offset ~+5 vs host
    guest_a = [
        TranscriptWord(text="hello", start=5.0, end=5.3, confidence=0.9),
        TranscriptWord(text="there", start=5.3, end=5.6, confidence=0.9),
        TranscriptWord(text="friend", start=5.6, end=6.0, confidence=0.9),
    ]
    # Guest part B: different shared phrase, later → offset ~+20
    guest_b = [
        TranscriptWord(text="yes", start=0.0, end=0.2, confidence=0.9),
        TranscriptWord(text="indeed", start=0.2, end=0.5, confidence=0.9),
        TranscriptWord(text="okay", start=0.5, end=0.8, confidence=0.9),
    ]
    p = EpisodeProject(meta=ProjectMeta(name="multi", workspace_dir=str(tmp_path)))
    p.tracks.append(
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=100.0),
        )
    )
    p.tracks.append(
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            speaker="Guest",
            media=MediaAsset(path="raw/guest.wav", duration_sec=30.0),
        )
    )
    p.sources.extend(
        [
            SourceRecording(
                id="guest_a", path="raw/guest_a.wav", speaker="Guest", duration_sec=guest_a_sec
            ),
            SourceRecording(
                id="guest_b", path="raw/guest_b.wav", speaker="Guest", duration_sec=20.0
            ),
        ]
    )
    p.clips.extend(
        [
            Clip(
                id="clip_host",
                track_id="host",
                source_start=0.0,
                source_end=100.0,
                timeline_start=0.0,
            ),
            Clip(
                id="clip_ga",
                track_id="guest",
                source_start=0.0,
                source_end=30.0,
                timeline_start=0.0,
                source_id="guest_a",
            ),
            Clip(
                id="clip_gb",
                track_id="guest",
                source_start=0.0,
                source_end=20.0,
                timeline_start=0.0,
                source_id="guest_b",
            ),
        ]
    )
    p.transcripts.extend(
        [
            Transcript(track_id="host", words=host_words),
            Transcript(track_id="guest", source_id="guest_a", words=guest_a),
            Transcript(track_id="guest", source_id="guest_b", words=guest_b),
        ]
    )
    return p


def test_multi_file_clips_plan_independently(tmp_path: Path) -> None:
    """Several whole-file clips on one speaker each get their own plan."""
    p = _multi_file_project(tmp_path)
    result = plan_conversation_alignment(p, defaults=load_defaults())
    guest_plans = [pl for pl in result.plans if pl.track_id == "guest"]
    assert len(guest_plans) == 2
    assert {pl.clip_id for pl in guest_plans} == {"clip_ga", "clip_gb"}
    # Do not invent extra clips from one file — count stays 2 guest + 1 host
    assert len(result.plans) == 3


def test_plan_honors_cancel_check(tmp_path: Path) -> None:
    host_words = [TranscriptWord(text="hello", start=0.0, end=0.4, confidence=0.9)]
    guest_words = [TranscriptWord(text="hello", start=0.0, end=0.4, confidence=0.9)]
    proj = _project(
        tmp_path,
        [
            ("host", 10.0, host_words),
            ("guest", 10.0, guest_words),
        ],
    )
    with pytest.raises(RuntimeError, match="cancelled"):
        plan_conversation_alignment(
            proj,
            defaults={"_pipeline_cancel_check": lambda: True},
        )


def test_align_result_summary_skip_and_overflow() -> None:
    assert AlignResult(skipped_reason="skipped (<2 dialogue clips)").summary().startswith("skipped")
    plans = [
        ClipAlignPlan(track_id=f"t{i}", clip_id=f"c{i}", offset_sec=float(i + 1), method="gap")
        for i in range(8)
    ]
    text = AlignResult(plans=plans, reference_track_id="t0").summary()
    assert "+2 more" in text


def test_list_preview_caps_and_counts_rest() -> None:
    assert _list_preview([]) == ""
    assert _list_preview(["a", "b"]) == "a, b"
    assert _list_preview([str(i) for i in range(6)]) == "0, 1, 2, 3, 4, 5"
    assert _list_preview([str(i) for i in range(8)]) == "0, 1, 2, 3, 4, 5, +2 more"
    assert _list_preview(["a", "b", "c"], limit=2) == "a, b, +1 more"


def test_align_result_summary_held_overflow() -> None:
    plans = [
        ClipAlignPlan(
            track_id=f"t{i}",
            clip_id=f"c{i}",
            offset_sec=0.0,
            method=UNCONFIRMED_HOLD,
            candidate_offset_sec=float(i + 2),
        )
        for i in range(8)
    ]
    text = AlignResult(plans=plans, reference_track_id="t0").summary()
    assert "held unconfirmed t0:+2.00s" in text
    assert "t5:+7.00s, +2 more" in text
    assert "t6:" not in text


def test_snapshot_restore_clip_geometry(tmp_path: Path) -> None:
    proj = _project(tmp_path, [("host", 10.0, [TranscriptWord(text="hi", start=0.0, end=0.2)])])
    snap = snapshot_clip_geometry(proj)
    proj.clips[0].timeline_start = 9.0
    restore_clip_geometry(proj, [*snap, ("host", "missing", 0.0, 1.0, 0.0, None)])
    assert proj.clips[0].timeline_start == 0.0


def test_run_conversation_align_skip_writes_artifact(tmp_path: Path) -> None:
    proj = _project(tmp_path, [("host", 10.0, [TranscriptWord(text="hi", start=0.0, end=0.2)])])
    result = run_conversation_align(proj, defaults=load_defaults())
    assert result.skipped_reason
    artifact = tmp_path / "artifacts" / "alignment" / "conversation_align.json"
    assert artifact.is_file()
    assert apply_alignment_plans(proj, result, defaults=load_defaults()) == 0


def test_apply_alignment_plans_creates_missing_clip(tmp_path: Path) -> None:
    p = EpisodeProject(meta=ProjectMeta(name="apply", workspace_dir=str(tmp_path)))
    p.tracks.append(
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=8.0),
        )
    )
    result = AlignResult(
        plans=[
            ClipAlignPlan(
                track_id="host",
                clip_id="clip_host",
                offset_sec=2.0,
                method="gap",
            )
        ],
        reference_track_id="host",
    )
    assert apply_alignment_plans(p, result, defaults=load_defaults()) == 1
    assert p.clips[0].id == "clip_host"
    assert p.clips[0].timeline_start == pytest.approx(2.0)


def test_acoustic_clip_offset_early_stop_and_fail_hard(tmp_path: Path) -> None:
    from podcast_mcp.engines.align import AlignmentResult

    ref = tmp_path / "ref.wav"
    src = tmp_path / "src.wav"
    ref.write_bytes(b"x")
    src.write_bytes(b"y")
    audio = np.ones(8000, dtype=np.float32) * 0.5
    hits = {"n": 0}

    def load_ok(*_a, **_k):
        return audio

    def estimate(_ref, _src, **_k):
        hits["n"] += 1
        return AlignmentResult(
            reference=ref, source=src, offset_sec=0.04, correlation_peak=0.9, peak_z=20.0
        )

    with (
        patch("podcast_mcp.edits.align_acoustic.probe_wav_duration_sec", return_value=600.0),
        patch("podcast_mcp.engines.align.load_mono_window", side_effect=load_ok),
        patch("podcast_mcp.engines.align.estimate_offset_from_arrays", side_effect=estimate),
    ):
        out = acoustic_clip_offset(ref, src, starts=[15.0, 25.0, 35.0, 45.0, 55.0, 65.0])
    assert out is not None
    assert out.n_windows == 5
    assert hits["n"] == 5

    with (
        patch("podcast_mcp.edits.align_acoustic.probe_wav_duration_sec", return_value=600.0),
        patch("podcast_mcp.engines.align.load_mono_window", side_effect=OSError("decode")),
    ):
        with pytest.raises(RuntimeError, match="could not decode"):
            acoustic_clip_offset(ref, src, starts=[15.0, 25.0])

    with pytest.raises(ValueError, match="source_starts"):
        acoustic_clip_offset(ref, src, starts=[1.0], source_starts=[1.0, 2.0])

    with (
        patch("podcast_mcp.edits.align_acoustic.probe_wav_duration_sec", return_value=600.0),
        patch("podcast_mcp.engines.align.load_mono_window", return_value=audio),
    ):
        with pytest.raises(RuntimeError, match="cancelled"):
            acoustic_clip_offset(ref, src, starts=[15.0], cancel_check=lambda: True)


def test_acoustic_clip_offset_skips_quiet_and_low_peak(tmp_path: Path) -> None:
    from podcast_mcp.engines.align import AlignmentResult

    ref = tmp_path / "ref.wav"
    src = tmp_path / "src.wav"
    quiet = np.zeros(8000, dtype=np.float32)
    loud = np.ones(8000, dtype=np.float32)
    with (
        patch("podcast_mcp.edits.align_acoustic.probe_wav_duration_sec", return_value=80.0),
        patch("podcast_mcp.engines.align.load_mono_window", return_value=quiet),
    ):
        assert acoustic_clip_offset(ref, src, starts=[15.0]) is None

    def estimate(_ref, _src, **_k):
        return AlignmentResult(reference=ref, source=src, offset_sec=0.2, correlation_peak=0.01)

    with (
        patch("podcast_mcp.edits.align_acoustic.probe_wav_duration_sec", return_value=80.0),
        patch("podcast_mcp.engines.align.load_mono_window", return_value=loud),
        patch("podcast_mcp.engines.align.estimate_offset_from_arrays", side_effect=estimate),
    ):
        assert acoustic_clip_offset(ref, src, starts=[15.0]) is None

    def flat(_ref, _src, **_k):
        # A high raw peak that stands barely above the other lags is chance.
        return AlignmentResult(
            reference=ref, source=src, offset_sec=0.2, correlation_peak=0.9, peak_z=4.0
        )

    with (
        patch("podcast_mcp.edits.align_acoustic.probe_wav_duration_sec", return_value=80.0),
        patch("podcast_mcp.engines.align.load_mono_window", return_value=loud),
        patch("podcast_mcp.engines.align.estimate_offset_from_arrays", side_effect=flat),
    ):
        assert acoustic_clip_offset(ref, src, starts=[15.0]) is None


def test_align_tracks_restores_clips_on_failure(tmp_path: Path) -> None:
    from podcast_mcp.pipeline import steps

    proj = _project(
        tmp_path,
        [
            ("host", 10.0, [TranscriptWord(text="hi", start=0.0, end=0.2)]),
            ("guest", 10.0, [TranscriptWord(text="hi", start=0.0, end=0.2)]),
        ],
    )
    orig = proj.clips[0].timeline_start

    def boom(_project, **_k):
        _project.clips[0].timeline_start = 42.0
        raise RuntimeError("align failed")

    with patch(
        "podcast_mcp.edits.conversation_align.run_conversation_align",
        side_effect=boom,
    ):
        with pytest.raises(RuntimeError, match="align failed"):
            steps.align_tracks(proj, {})
    assert proj.clips[0].timeline_start == orig


def test_words_to_tokens_skips_suppressed_and_zero_width() -> None:
    from podcast_mcp.edits.align_speech import words_to_tokens

    tokens = words_to_tokens(
        [
            TranscriptWord(text="gone", start=0.0, end=0.2, suppressed=True),
            TranscriptWord(text="bad", start=1.0, end=1.0, confidence=0.9),
            TranscriptWord(text="ok", start=2.0, end=2.2),
        ]
    )
    assert [t.text for t in tokens] == ["ok"]


def test_identity_summary_and_fingerprint_meta(tmp_path: Path) -> None:
    from podcast_mcp.edits.align_artifact import alignment_fingerprint
    from podcast_mcp.models import SpeakerIngestAlignment

    text = AlignResult(
        plans=[ClipAlignPlan(track_id="h", clip_id="c", offset_sec=0.0, method="reference")],
        reference_track_id="h",
    ).summary()
    assert "identity" in text
    proj = _project(
        tmp_path,
        [
            ("host", 10.0, [TranscriptWord(text="hi", start=0.0, end=0.2)]),
            ("guest", 10.0, [TranscriptWord(text="hi", start=0.0, end=0.2)]),
        ],
    )
    result = run_conversation_align(proj, defaults=load_defaults())
    assert not result.skipped_reason
    assert proj.clips
    proj.meta.ingest_alignment = {
        "Host": SpeakerIngestAlignment(
            session_start_in_file_sec=0.0,
            content_align_sec=0.0,
            align_method="reference",
        )
    }
    assert len(alignment_fingerprint(proj)) == 16


def test_resolve_clip_wav_and_probe_missing(tmp_path: Path) -> None:
    from podcast_mcp.edits.align_acoustic import resolve_clip_wav
    from podcast_mcp.engines.play_audit import probe_wav_duration_sec

    proj = _project(tmp_path, [("host", 10.0, [TranscriptWord(text="hi", start=0.0, end=0.2)])])
    assert resolve_clip_wav(proj, proj.tracks[0], proj.clips[0]) is None
    assert probe_wav_duration_sec(tmp_path / "missing.wav") is None


def test_acoustic_clip_offset_default_starts_and_estimate_error(tmp_path: Path) -> None:
    ref = tmp_path / "ref.wav"
    src = tmp_path / "src.wav"
    loud = np.ones(8000, dtype=np.float32)
    with (
        patch("podcast_mcp.edits.align_acoustic.probe_wav_duration_sec", return_value=20.0),
        patch("podcast_mcp.engines.align.load_mono_window", return_value=loud),
        patch(
            "podcast_mcp.engines.align.estimate_offset_from_arrays",
            side_effect=ValueError("too short"),
        ),
    ):
        with pytest.raises(RuntimeError, match="could not decode"):
            acoustic_clip_offset(ref, src)
    with (
        patch("podcast_mcp.edits.align_acoustic.probe_wav_duration_sec", return_value=600.0),
        patch("podcast_mcp.engines.align.load_mono_window", return_value=loud),
        patch(
            "podcast_mcp.engines.align.estimate_offset_from_arrays",
            side_effect=ValueError("too short"),
        ),
    ):
        with pytest.raises(RuntimeError, match="could not decode"):
            acoustic_clip_offset(ref, src, starts=[-1.0, 15.0], source_starts=[-1.0, 15.0])


def test_apply_alignment_skips_music_and_uses_source_duration(tmp_path: Path) -> None:
    from podcast_mcp.models import SourceRecording

    p = EpisodeProject(meta=ProjectMeta(name="apply2", workspace_dir=str(tmp_path)))
    p.tracks.append(
        Track(
            id="music",
            label="Music",
            role=TrackRole.MUSIC,
            media=MediaAsset(path="raw/m.wav", duration_sec=4.0),
        )
    )
    p.tracks.append(
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            speaker="Guest",
            media=MediaAsset(path="raw/g.wav", duration_sec=8.0),
        )
    )
    p.sources.append(SourceRecording(id="g1", path="raw/g.wav", speaker="Guest", duration_sec=9.0))
    p.clips.append(
        Clip(
            id="cg",
            track_id="guest",
            source_start=0.0,
            source_end=8.0,
            timeline_start=0.0,
            source_id="g1",
        )
    )
    result = AlignResult(
        plans=[
            ClipAlignPlan(track_id="guest", clip_id="cg", offset_sec=-1.0, method="gap"),
        ],
        reference_track_id="guest",
    )
    assert apply_alignment_plans(p, result, defaults=load_defaults()) == 1
    assert p.clips[0].source_start == pytest.approx(1.0)
    assert p.clips[0].timeline_start == 0.0


def test_align_tracks_marks_pending_when_not_skipped(tmp_path: Path) -> None:
    from podcast_mcp.edits.align_accept_status import ALIGN_GATE
    from podcast_mcp.pipeline import steps

    proj = _project(
        tmp_path,
        [
            ("host", 10.0, [TranscriptWord(text="hi", start=0.0, end=0.2)]),
            ("guest", 10.0, [TranscriptWord(text="hi", start=0.0, end=0.2)]),
        ],
    )
    proj.ensure_dirs()
    summary = steps.align_tracks(proj, {})
    assert summary
    data = ALIGN_GATE.load(proj)
    assert data is not None
    assert data["status"] == "pending"


def test_acoustic_window_fits_short_files() -> None:
    from podcast_mcp.edits.align_acoustic import _acoustic_window_and_starts

    win, starts = _acoustic_window_and_starts(20.0, window_sec=8.0, max_lag_sec=1.0, starts=None)
    assert 2.0 <= win <= 8.0
    assert 0.0 in starts
    assert all(s + win <= 20.0 + 1e-6 for s in starts)


def test_acoustic_clip_offset_counts_called_process_error(tmp_path: Path) -> None:
    import subprocess

    ref = tmp_path / "ref.wav"
    src = tmp_path / "src.wav"
    ref.write_bytes(b"x")
    src.write_bytes(b"y")
    err = subprocess.CalledProcessError(1, "ffmpeg")
    with (
        patch("podcast_mcp.edits.align_acoustic.probe_wav_duration_sec", return_value=80.0),
        patch("podcast_mcp.engines.align.load_mono_window", side_effect=err),
    ):
        with pytest.raises(RuntimeError, match="could not decode"):
            acoustic_clip_offset(ref, src, starts=[15.0])


def test_apply_keeps_identity_sequential_reference_clips(tmp_path: Path) -> None:
    p = EpisodeProject(meta=ProjectMeta(name="seq", workspace_dir=str(tmp_path)))
    p.tracks.append(
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=10.0),
        )
    )
    p.clips.extend(
        [
            Clip(
                id="h1",
                track_id="host",
                source_start=0.0,
                source_end=10.0,
                timeline_start=0.0,
            ),
            Clip(
                id="h2",
                track_id="host",
                source_start=0.0,
                source_end=8.0,
                timeline_start=12.0,
            ),
        ]
    )
    result = AlignResult(
        plans=[
            ClipAlignPlan(track_id="host", clip_id="h1", offset_sec=0.0, method="reference"),
            ClipAlignPlan(track_id="host", clip_id="h2", offset_sec=0.0, method="reference"),
        ],
        reference_track_id="host",
    )
    assert apply_alignment_plans(p, result, defaults=load_defaults()) == 2
    by_id = {c.id: c for c in p.clips}
    assert by_id["h1"].timeline_start == pytest.approx(0.0)
    assert by_id["h2"].timeline_start == pytest.approx(12.0)


def test_bleed_scores_against_reference_not_concatenated_peers(tmp_path: Path) -> None:
    """A third speaker sharing the phrase at a distant time must not steal the clock."""
    host = [
        TranscriptWord(text="hello", start=10.0, end=10.3, confidence=0.9),
        TranscriptWord(text="there", start=10.3, end=10.6, confidence=0.9),
        TranscriptWord(text="friend", start=10.6, end=11.0, confidence=0.9),
        TranscriptWord(text="yes", start=20.0, end=20.2, confidence=0.9),
        TranscriptWord(text="indeed", start=20.2, end=20.5, confidence=0.9),
        TranscriptWord(text="okay", start=20.5, end=20.8, confidence=0.9),
    ]
    guest = [
        TranscriptWord(text="hello", start=5.0, end=5.3, confidence=0.9),
        TranscriptWord(text="there", start=5.3, end=5.6, confidence=0.9),
        TranscriptWord(text="friend", start=5.6, end=6.0, confidence=0.9),
        TranscriptWord(text="yes", start=15.0, end=15.2, confidence=0.9),
        TranscriptWord(text="indeed", start=15.2, end=15.5, confidence=0.9),
        TranscriptWord(text="okay", start=15.5, end=15.8, confidence=0.9),
    ]
    third = [
        TranscriptWord(text="hello", start=80.0, end=80.3, confidence=0.9),
        TranscriptWord(text="there", start=80.3, end=80.6, confidence=0.9),
        TranscriptWord(text="friend", start=80.6, end=81.0, confidence=0.9),
        TranscriptWord(text="yes", start=90.0, end=90.2, confidence=0.9),
        TranscriptWord(text="indeed", start=90.2, end=90.5, confidence=0.9),
        TranscriptWord(text="okay", start=90.5, end=90.8, confidence=0.9),
    ]
    proj = _project(
        tmp_path,
        [
            ("host", 100.0, host),
            ("guest", 40.0, guest),
            ("third", 100.0, third),
        ],
    )
    result = plan_conversation_alignment(
        proj,
        defaults={"align": {"min_bleed_matches": 2}, "_align_acoustic_confirm_fn": _confirm()},
    )
    guest_plan = next(p for p in result.plans if p.track_id == "guest")
    assert guest_plan.method.startswith("bleed")
    assert abs(guest_plan.offset_sec - 5.0) < 0.5


def test_apply_alignment_plans_rebases_on_reference_lead_in(tmp_path: Path) -> None:
    proj = _project(tmp_path, [("host", 100.0, []), ("guest", 90.0, [])])
    next(c for c in proj.clips if c.track_id == "host").source_start = 3.0
    result = AlignResult(
        plans=[
            ClipAlignPlan(track_id="host", clip_id="clip_host", offset_sec=0.0, method="reference"),
            ClipAlignPlan(track_id="guest", clip_id="clip_guest", offset_sec=-2.0, method="bleed"),
        ],
        reference_track_id="host",
    )
    apply_alignment_plans(proj, result, defaults=load_defaults())
    host = next(c for c in proj.clips if c.track_id == "host")
    guest = next(c for c in proj.clips if c.track_id == "guest")
    assert (host.source_start, host.timeline_start) == (3.0, 0.0)
    assert (guest.source_start, guest.timeline_start) == (5.0, 0.0)


def test_apply_alignment_plans_rebases_offset_zero_guest(tmp_path: Path) -> None:
    proj = _project(tmp_path, [("host", 100.0, []), ("guest", 90.0, [])])
    next(c for c in proj.clips if c.track_id == "host").source_start = 3.0
    guest_clip = next(c for c in proj.clips if c.track_id == "guest")
    guest_clip.source_start = 1.0  # stale ingest geometry that must not survive
    result = AlignResult(
        plans=[
            ClipAlignPlan(track_id="host", clip_id="clip_host", offset_sec=0.0, method="reference"),
            ClipAlignPlan(
                track_id="guest", clip_id="clip_guest", offset_sec=0.0, method="weak_hold"
            ),
        ],
        reference_track_id="host",
    )
    apply_alignment_plans(proj, result, defaults=load_defaults())
    host = next(c for c in proj.clips if c.track_id == "host")
    guest = next(c for c in proj.clips if c.track_id == "guest")
    assert (host.source_start, host.timeline_start) == (3.0, 0.0)
    assert (guest.source_start, guest.source_end, guest.timeline_start) == (3.0, 90.0, 0.0)


def _sparse_repeat_words(offset: float, *, unique: list[tuple[str, float]]) -> list[TranscriptWord]:
    words: list[TranscriptWord] = []
    for k in range(20):
        t = 1000.0 + offset + 30.0 * k
        for j, w in enumerate(("i", "don't", "know")):
            words.append(
                TranscriptWord(text=w, start=t + j * 0.3, end=t + j * 0.3 + 0.25, confidence=0.9)
            )
    for tri, t in unique:
        for j, w in enumerate(tri.split()):
            words.append(
                TranscriptWord(text=w, start=t + j * 0.3, end=t + j * 0.3 + 0.25, confidence=0.9)
            )
        # Side-specific separators stop neighbouring groups forming extra shared n-grams.
        side = "s" if offset else "r"
        for tag, dt in (("sep", -1.0), ("end", 1.0)):
            words.append(
                TranscriptWord(
                    text=f"{tag}{side}{t:.0f}", start=t + dt, end=t + dt + 0.2, confidence=0.9
                )
            )
    return sorted(words, key=lambda w: w.start)


def _tok(words: list[TranscriptWord]) -> list[WordToken]:
    return [
        WordToken(text=w.text, start=w.start, end=w.end, confidence=w.confidence) for w in words
    ]


def _confirm(residual: float = 0.02, n: int = 5, peak: float = 0.3):
    return lambda _r, _s, _c: AcousticOffset(
        residual, peak=peak, n_windows=n, detail=f"acoustic median={residual:+.3f}s"
    )


def _late_join_project(tmp_path: Path) -> EpisodeProject:
    host_words = [
        TranscriptWord(text="welcome", start=1.0, end=1.4, confidence=0.9),
        TranscriptWord(text="everyone", start=1.4, end=1.9, confidence=0.9),
        TranscriptWord(text="today", start=1.9, end=2.3, confidence=0.9),
        TranscriptWord(text="we", start=10.0, end=10.2, confidence=0.9),
        TranscriptWord(text="have", start=10.2, end=10.5, confidence=0.9),
        TranscriptWord(text="news", start=10.5, end=10.9, confidence=0.9),
        # Continuous host speech through where guest would land at identity
        *[
            TranscriptWord(
                text=f"h{i}",
                start=float(i),
                end=float(i) + 0.8,
                confidence=0.9,
            )
            for i in range(12, 46, 2)
        ],
        # Host silence ~46-66s (room for guest first island)
        TranscriptWord(text="unique", start=66.0, end=66.4, confidence=0.9),
        TranscriptWord(text="host", start=66.4, end=66.7, confidence=0.9),
        TranscriptWord(text="line", start=66.7, end=67.0, confidence=0.9),
        TranscriptWord(text="more", start=80.0, end=80.4, confidence=0.9),
        TranscriptWord(text="host", start=80.4, end=80.7, confidence=0.9),
        TranscriptWord(text="talk", start=80.7, end=81.0, confidence=0.9),
    ]
    guest_words = [
        # Whisper silence hallucination — must not be first island
        TranscriptWord(text="you.", start=0.9, end=9.0, confidence=0.5),
        TranscriptWord(text="its", start=30.0, end=30.3, confidence=0.9),
        TranscriptWord(text="me", start=30.3, end=30.5, confidence=0.9),
        TranscriptWord(text="the", start=31.28, end=31.36, confidence=0.9),
        TranscriptWord(text="favorite", start=31.36, end=31.72, confidence=0.9),
        TranscriptWord(text="speaker", start=31.72, end=33.46, confidence=0.9),
        TranscriptWord(text="here", start=35.64, end=35.92, confidence=0.9),
        TranscriptWord(text="friend", start=75.0, end=75.4, confidence=0.9),
        TranscriptWord(text="again", start=75.4, end=75.8, confidence=0.9),
        TranscriptWord(text="today", start=75.8, end=76.2, confidence=0.9),
        TranscriptWord(text="more", start=90.0, end=90.3, confidence=0.9),
        TranscriptWord(text="guest", start=90.3, end=90.6, confidence=0.9),
        TranscriptWord(text="talk", start=90.6, end=91.0, confidence=0.9),
    ]
    # First utterance ~[30, 35.92], silence mid ~56 -> delay ~20-26s (not 0 / wall).
    proj = _project(
        tmp_path,
        [
            ("host", 474.0, host_words),
            ("guest", 463.0, guest_words),
        ],
    )
    return proj


def _bleed5_project(tmp_path: Path) -> EpisodeProject:
    host_words = [
        TranscriptWord(text="hello", start=10.0, end=10.3, confidence=0.9),
        TranscriptWord(text="there", start=10.3, end=10.6, confidence=0.9),
        TranscriptWord(text="friend", start=10.6, end=11.0, confidence=0.9),
        TranscriptWord(text="yes", start=20.0, end=20.2, confidence=0.9),
        TranscriptWord(text="indeed", start=20.2, end=20.5, confidence=0.9),
        TranscriptWord(text="okay", start=20.5, end=20.8, confidence=0.9),
        TranscriptWord(text="unique", start=30.0, end=30.4, confidence=0.9),
        TranscriptWord(text="host", start=30.4, end=30.7, confidence=0.9),
        TranscriptWord(text="only", start=30.7, end=31.0, confidence=0.9),
    ]
    guest_words = [
        TranscriptWord(text="hello", start=5.0, end=5.3, confidence=0.9),
        TranscriptWord(text="there", start=5.3, end=5.6, confidence=0.9),
        TranscriptWord(text="friend", start=5.6, end=6.0, confidence=0.9),
        TranscriptWord(text="yes", start=15.0, end=15.2, confidence=0.9),
        TranscriptWord(text="indeed", start=15.2, end=15.5, confidence=0.9),
        TranscriptWord(text="okay", start=15.5, end=15.8, confidence=0.9),
        TranscriptWord(text="guest", start=25.0, end=25.3, confidence=0.9),
        TranscriptWord(text="reply", start=25.3, end=25.6, confidence=0.9),
        TranscriptWord(text="here", start=25.6, end=25.9, confidence=0.9),
    ]
    proj = _project(
        tmp_path,
        [
            ("host", 100.0, host_words),
            ("guest", 90.0, guest_words),
        ],
    )
    return proj


def test_bleed_rejects_sparse_repeated_phrase() -> None:
    ref = _tok(
        _sparse_repeat_words(
            0.0, unique=[("alpha beta gamma", 100.0), ("delta echo foxtrot", 200.0)]
        )
    )
    src = _tok(
        _sparse_repeat_words(
            17.0, unique=[("alpha beta gamma", 135.6), ("delta echo foxtrot", 235.6)]
        )
    )
    off, _all, detail = bleed_phrase_offsets(ref, src)
    assert off is None
    assert detail is not None and "bleed rejected" in detail


def test_bleed_common_ngrams_downweighted() -> None:
    uniq_ref = [(f"w{k}a w{k}b w{k}c", 100.0 + 40.0 * k) for k in range(6)]
    uniq_src = [(g, t - 5.0) for g, t in uniq_ref]
    ref = _tok(_sparse_repeat_words(0.0, unique=uniq_ref))
    src = _tok(_sparse_repeat_words(17.0, unique=uniq_src))
    off, _all, _detail = bleed_phrase_offsets(ref, src, min_matches=5)
    assert off is not None
    assert off == pytest.approx(5.0, abs=0.05)


def test_is_common_ngram_and_weighted_median() -> None:
    assert _is_common_ngram("i don't know")
    assert not _is_common_ngram("i don't zebra")
    assert _weighted_median([1.0, 2.0, 10.0], [1.0, 1.0, 1.0]) == 2.0
    assert _weighted_median([1.0, 10.0], [0.1, 5.0]) == 10.0
    assert _weighted_median([2.0, 1.0, 3.0], [1.0, 1.0, 2.0]) == 2.0
    assert _weighted_median([3.0, 1.0], [0.0, 0.0]) == 1.0
    assert _weighted_median([1.0, 2.0], [float("nan"), 1.0]) == 2.0


_LONG = 1689.58
_BLADE = 1045.55


def _bladed_project(tmp_path: Path) -> EpisodeProject:
    """Host + guest, both bladed at ``_BLADE`` into two whole-lane-media pieces."""
    p = EpisodeProject(meta=ProjectMeta(name="bladed", workspace_dir=str(tmp_path)))
    for tid in ("host", "guest"):
        p.tracks.append(
            Track(
                id=tid,
                label=tid.title(),
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=_LONG),
            )
        )
    p.clips = [
        Clip(id="host_a", track_id="host", source_start=0.0, source_end=_BLADE, timeline_start=0.0),
        Clip(
            id="host_b",
            track_id="host",
            source_start=_BLADE,
            source_end=_LONG,
            timeline_start=_BLADE,
        ),
        Clip(
            id="guest_a", track_id="guest", source_start=0.0, source_end=_BLADE, timeline_start=0.0
        ),
        Clip(
            id="guest_b",
            track_id="guest",
            source_start=_BLADE,
            source_end=_LONG,
            timeline_start=_BLADE,
        ),
    ]
    return p


def _plans(offset: float, method: str = "bleed") -> AlignResult:
    return AlignResult(
        reference_track_id="host",
        plans=[
            ClipAlignPlan(
                track_id="host", clip_id="host_a", offset_sec=0.0, method=REFERENCE_METHOD
            ),
            ClipAlignPlan(
                track_id="host", clip_id="host_b", offset_sec=0.0, method=REFERENCE_METHOD
            ),
            ClipAlignPlan(track_id="guest", clip_id="guest_a", offset_sec=offset, method=method),
            ClipAlignPlan(track_id="guest", clip_id="guest_b", offset_sec=offset, method=method),
        ],
    )


@pytest.mark.parametrize("off", [-0.18, -35.6])
def test_split_track_negative_offset_slips_source(tmp_path: Path, off: float) -> None:
    proj = _bladed_project(tmp_path)
    apply_alignment_plans(proj, _plans(off), defaults=load_defaults())
    guest = {c.id: c for c in proj.clips if c.track_id == "guest"}
    assert len(guest) == 2
    assert same_source_timeline_overlaps(proj) == []
    assert guest["guest_a"].timeline_start == pytest.approx(0.0)
    assert guest["guest_b"].timeline_start == pytest.approx(_BLADE)
    assert (guest["guest_a"].source_start, guest["guest_a"].source_end) == pytest.approx(
        (-off, _BLADE - off)
    )
    assert (guest["guest_b"].source_start, guest["guest_b"].source_end) == pytest.approx(
        (_BLADE - off, _LONG)
    )
    assert guest["guest_a"].source_end == pytest.approx(guest["guest_b"].source_start)
    host = {c.id: c for c in proj.clips if c.track_id == "host"}
    assert (
        host["host_a"].source_start,
        host["host_a"].source_end,
        host["host_a"].timeline_start,
    ) == (0.0, _BLADE, 0.0)
    assert (
        host["host_b"].source_start,
        host["host_b"].source_end,
        host["host_b"].timeline_start,
    ) == (_BLADE, _LONG, _BLADE)


def test_split_track_positive_offset_trims_head(tmp_path: Path) -> None:
    proj = _bladed_project(tmp_path)
    apply_alignment_plans(proj, _plans(5.0), defaults=load_defaults())
    guest = {c.id: c for c in proj.clips if c.track_id == "guest"}
    assert (
        guest["guest_a"].source_start,
        guest["guest_a"].source_end,
        guest["guest_a"].timeline_start,
    ) == pytest.approx((0.0, _BLADE - 5.0, 5.0))
    assert (
        guest["guest_b"].source_start,
        guest["guest_b"].source_end,
        guest["guest_b"].timeline_start,
    ) == pytest.approx((_BLADE - 5.0, _LONG - 5.0, _BLADE))


def test_split_track_after_ripple_follows_reference_piece(tmp_path: Path) -> None:
    proj = EpisodeProject(meta=ProjectMeta(name="ripple", workspace_dir=str(tmp_path)))
    for tid in ("host", "guest"):
        proj.tracks.append(
            Track(
                id=tid,
                label=tid.title(),
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=_LONG),
            )
        )
        proj.clips.append(
            Clip(
                id=f"{tid}_a", track_id=tid, source_start=0.0, source_end=1375.4, timeline_start=0.0
            )
        )
        proj.clips.append(
            Clip(
                id=f"{tid}_b",
                track_id=tid,
                source_start=1421.1,
                source_end=_LONG,
                timeline_start=1375.4,
            )
        )
    result = AlignResult(
        reference_track_id="host",
        plans=[
            ClipAlignPlan(
                track_id="host", clip_id="host_a", offset_sec=0.0, method=REFERENCE_METHOD
            ),
            ClipAlignPlan(
                track_id="host", clip_id="host_b", offset_sec=0.0, method=REFERENCE_METHOD
            ),
            ClipAlignPlan(track_id="guest", clip_id="guest_a", offset_sec=-2.0, method="bleed"),
            ClipAlignPlan(track_id="guest", clip_id="guest_b", offset_sec=-2.0, method="bleed"),
        ],
    )
    apply_alignment_plans(proj, result, defaults=load_defaults())
    guest = {c.id: c for c in proj.clips if c.track_id == "guest"}
    assert guest["guest_a"].timeline_start == pytest.approx(0.0)
    assert guest["guest_b"].timeline_start == pytest.approx(1375.4)
    assert guest["guest_a"].source_start == pytest.approx(2.0)
    assert guest["guest_b"].source_start == pytest.approx(1423.1)


def _geometry_full(proj: EpisodeProject) -> list[tuple[str, float, float, float]]:
    return sorted((c.id, c.source_start, c.source_end, c.timeline_start) for c in proj.clips)


def test_split_track_ambiguous_delta_is_skipped_with_reason(tmp_path: Path) -> None:
    proj = EpisodeProject(meta=ProjectMeta(name="ambiguous", workspace_dir=str(tmp_path)))
    proj.tracks.append(
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=100.0),
        )
    )
    proj.tracks.append(
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/guest.wav", duration_sec=100.0),
        )
    )
    proj.clips = [
        Clip(id="host_a", track_id="host", source_start=0.0, source_end=100.0, timeline_start=0.0),
        Clip(id="ga", track_id="guest", source_start=0.0, source_end=10.0, timeline_start=0.0),
        Clip(id="gb", track_id="guest", source_start=90.0, source_end=100.0, timeline_start=10.0),
    ]
    result = AlignResult(
        reference_track_id="host",
        plans=[
            ClipAlignPlan(
                track_id="host", clip_id="host_a", offset_sec=0.0, method=REFERENCE_METHOD
            ),
            ClipAlignPlan(track_id="guest", clip_id="ga", offset_sec=-95.0, method="bleed"),
            ClipAlignPlan(track_id="guest", clip_id="gb", offset_sec=-95.0, method="bleed"),
        ],
    )
    before = _geometry_full(proj)
    updated = apply_alignment_plans(proj, result, defaults=load_defaults())
    assert _geometry_full(proj) == before
    assert updated == 1
    guest_plans = [p for p in result.plans if p.track_id == "guest"]
    assert guest_plans and all(
        p.skipped_reason is not None and "track left unchanged" in p.skipped_reason
        for p in guest_plans
    )
    assert "skipped guest" in result.summary()
    assert not any(k.startswith("guest:") for k in (proj.meta.ingest_alignment or {}))
    path = write_alignment_artifact(proj, result)
    import json

    payload = json.loads(path.read_text())
    assert all(row["skipped_reason"] for row in payload["plans"] if row["track_id"] == "guest")


def test_apply_invariant_reverts_stacking_geometry(tmp_path: Path, monkeypatch) -> None:
    proj = _bladed_project(tmp_path)
    before = _geometry_full(proj)
    monkeypatch.setattr(
        "podcast_mcp.edits.align_placement.slip_clip_to_shift",
        lambda clip, target_shift, *, media_duration: (0.0, media_duration, 0.0),
    )
    result = _plans(-35.6)
    apply_alignment_plans(proj, result, defaults=load_defaults())
    assert _geometry_full(proj) == before
    guest_plans = [p for p in result.plans if p.track_id == "guest"]
    assert guest_plans and all(
        p.skipped_reason is not None and "stack" in p.skipped_reason for p in guest_plans
    )
    assert same_source_timeline_overlaps(proj) == []


@pytest.mark.parametrize("guest_start,should_skip", [(20.0, True), (0.0, False)])
def test_apply_alignment_rejects_only_new_cross_lane_pair(
    tmp_path: Path, monkeypatch, guest_start: float, should_skip: bool
) -> None:
    proj = _two_track_project(
        tmp_path,
        "parked_copy",
        [
            Clip(id="host_a", track_id="host", source_start=0, source_end=10, timeline_start=0),
            Clip(
                id="parked",
                track_id="guest",
                source_id="host_source",
                source_start=20,
                source_end=30,
                timeline_start=guest_start,
            ),
        ],
    )
    proj.sources.append(SourceRecording(id="host_source", path="raw/host.wav", duration_sec=100))
    monkeypatch.setattr(
        "podcast_mcp.edits.align_placement.slip_clip_to_shift",
        lambda clip, target_shift, *, media_duration: (20.0, 30.0, 0.0),
    )
    result = AlignResult(
        reference_track_id="host",
        plans=[
            *_host_ref("host_a"),
            ClipAlignPlan(track_id="guest", clip_id="parked", offset_sec=2, method="bleed"),
        ],
    )
    updated = apply_alignment_plans(proj, result, defaults=load_defaults())
    parked = next(c for c in proj.clips if c.id == "parked")
    assert parked.timeline_start == (guest_start if should_skip else 0.0)
    assert updated == (1 if should_skip else 2)
    assert (result.plans[1].skipped_reason is not None) is should_skip
    assert ("Guest" in (proj.meta.ingest_alignment or {})) is not should_skip


def test_alignment_rollback_distinguishes_clip_ids_reused_on_other_lanes(
    tmp_path: Path, monkeypatch
) -> None:
    proj = _two_track_project(
        tmp_path,
        "reused_clip_ids",
        [
            Clip(id="a", track_id="host", source_start=0, source_end=10, timeline_start=0),
            Clip(
                id="b",
                track_id="guest",
                source_id="host_source",
                source_start=20,
                source_end=30,
                timeline_start=20,
            ),
            Clip(id="a", track_id="music", source_start=0, source_end=10, timeline_start=0),
            Clip(id="b", track_id="music", source_start=0, source_end=10, timeline_start=0),
        ],
    )
    proj.tracks.append(
        Track(
            id="music",
            label="Music",
            role=TrackRole.MUSIC,
            media=MediaAsset(path="raw/music.wav", duration_sec=10),
        )
    )
    proj.sources.append(SourceRecording(id="host_source", path="raw/host.wav", duration_sec=100))
    monkeypatch.setattr(
        "podcast_mcp.edits.align_placement.slip_clip_to_shift",
        lambda clip, target_shift, *, media_duration: (20.0, 30.0, 0.0),
    )
    result = AlignResult(
        reference_track_id="host",
        plans=[
            *_host_ref("a"),
            ClipAlignPlan(track_id="guest", clip_id="b", offset_sec=2, method="bleed"),
        ],
    )
    assert apply_alignment_plans(proj, result, defaults=load_defaults()) == 1
    assert next(c for c in proj.clips if c.track_id == "guest").timeline_start == 20
    assert result.plans[1].skipped_reason is not None
    assert [(s.track_ids, s.clip_ids) for s in same_source_timeline_overlaps(proj)] == [
        (("music", "music"), ("a", "b"))
    ]


def test_whole_file_single_clip_keeps_legacy_geometry(tmp_path: Path) -> None:
    proj = EpisodeProject(meta=ProjectMeta(name="whole_file", workspace_dir=str(tmp_path)))
    proj.tracks.append(
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=100.0),
        )
    )
    proj.tracks.append(
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/guest.wav", duration_sec=90.0),
        )
    )
    proj.clips = [
        Clip(id="host_a", track_id="host", source_start=0.0, source_end=100.0, timeline_start=0.0),
        Clip(id="guest_a", track_id="guest", source_start=0.0, source_end=90.0, timeline_start=0.0),
    ]
    result = AlignResult(
        reference_track_id="host",
        plans=[
            ClipAlignPlan(
                track_id="host", clip_id="host_a", offset_sec=0.0, method=REFERENCE_METHOD
            ),
            ClipAlignPlan(track_id="guest", clip_id="guest_a", offset_sec=5.0, method="bleed"),
        ],
    )
    apply_alignment_plans(proj, result, defaults=load_defaults())
    guest_a = next(c for c in proj.clips if c.id == "guest_a")
    assert (guest_a.source_start, guest_a.source_end, guest_a.timeline_start) == (0.0, 90.0, 5.0)


def _two_track_project(
    tmp_path: Path,
    name: str,
    clips: list[Clip],
    *,
    host_dur: float = 100.0,
    guest_dur: float = 100.0,
) -> EpisodeProject:
    proj = EpisodeProject(meta=ProjectMeta(name=name, workspace_dir=str(tmp_path)))
    for tid, dur in (("host", host_dur), ("guest", guest_dur)):
        proj.tracks.append(
            Track(
                id=tid,
                label=tid.title(),
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=dur),
            )
        )
    proj.clips = clips
    return proj


def _host_ref(*clip_ids: str) -> list[ClipAlignPlan]:
    return [
        ClipAlignPlan(track_id="host", clip_id=cid, offset_sec=0.0, method=REFERENCE_METHOD)
        for cid in clip_ids
    ]


def test_head_trimmed_solo_clip_slips_instead_of_whole_file(tmp_path: Path) -> None:
    proj = _two_track_project(
        tmp_path,
        "head_trim",
        [
            Clip(
                id="host_a", track_id="host", source_start=0.0, source_end=100.0, timeline_start=0.0
            ),
            Clip(
                id="guest_a",
                track_id="guest",
                source_start=30.0,
                source_end=100.0,
                timeline_start=0.0,
            ),
        ],
    )
    result = AlignResult(
        reference_track_id="host",
        plans=[
            *_host_ref("host_a"),
            ClipAlignPlan(track_id="guest", clip_id="guest_a", offset_sec=2.0, method="bleed"),
        ],
    )
    apply_alignment_plans(proj, result, defaults=load_defaults())
    g = next(c for c in proj.clips if c.id == "guest_a")
    assert (g.source_start, g.source_end, g.timeline_start) == pytest.approx((0.0, 68.0, 2.0))
    assert g.timeline_end == pytest.approx(70.0)


def test_recorded_lead_in_clip_is_replaced_as_whole_file(tmp_path: Path) -> None:
    proj = _two_track_project(
        tmp_path,
        "lead_in",
        [
            Clip(
                id="host_a", track_id="host", source_start=0.0, source_end=100.0, timeline_start=0.0
            ),
            Clip(
                id="guest_a",
                track_id="guest",
                source_start=5.0,
                source_end=100.0,
                timeline_start=0.0,
            ),
        ],
    )
    proj.meta.ingest_alignment = {
        "Guest": SpeakerIngestAlignment(session_start_in_file_sec=5.0, content_align_sec=0.0)
    }
    result = AlignResult(
        reference_track_id="host",
        plans=[
            *_host_ref("host_a"),
            ClipAlignPlan(track_id="guest", clip_id="guest_a", offset_sec=-3.0, method="bleed"),
        ],
    )
    apply_alignment_plans(proj, result, defaults=load_defaults())
    g = next(c for c in proj.clips if c.id == "guest_a")
    assert (g.source_start, g.source_end, g.timeline_start) == pytest.approx((3.0, 100.0, 0.0))


def test_split_track_after_ripple_zero_offset_rebases_each_piece(tmp_path: Path) -> None:
    proj = _two_track_project(
        tmp_path,
        "ripple_zero",
        [
            Clip(
                id="host_a", track_id="host", source_start=0.0, source_end=50.0, timeline_start=0.0
            ),
            Clip(
                id="host_b",
                track_id="host",
                source_start=60.0,
                source_end=100.0,
                timeline_start=50.0,
            ),
            Clip(
                id="guest_a",
                track_id="guest",
                source_start=0.0,
                source_end=50.0,
                timeline_start=0.0,
            ),
            Clip(
                id="guest_b",
                track_id="guest",
                source_start=55.0,
                source_end=95.0,
                timeline_start=50.0,
            ),
        ],
    )
    result = AlignResult(
        reference_track_id="host",
        plans=[
            *_host_ref("host_a", "host_b"),
            ClipAlignPlan(track_id="guest", clip_id="guest_a", offset_sec=0.0, method="bleed"),
            ClipAlignPlan(track_id="guest", clip_id="guest_b", offset_sec=0.0, method="bleed"),
        ],
    )
    apply_alignment_plans(proj, result, defaults=load_defaults())
    guest = {c.id: c for c in proj.clips if c.track_id == "guest"}
    assert (guest["guest_a"].source_start, guest["guest_a"].timeline_start) == (0.0, 0.0)
    assert (
        guest["guest_b"].source_start,
        guest["guest_b"].source_end,
        guest["guest_b"].timeline_start,
    ) == pytest.approx((60.0, 100.0, 50.0))
    assert not any(p.skipped_reason for p in result.plans)


def test_hold_co_timed_uses_overlapping_reference_piece(tmp_path: Path) -> None:
    proj = _two_track_project(
        tmp_path,
        "hold_overlap",
        [
            Clip(
                id="host_a", track_id="host", source_start=3.0, source_end=53.0, timeline_start=0.0
            ),
            Clip(
                id="host_b",
                track_id="host",
                source_start=60.0,
                source_end=100.0,
                timeline_start=60.0,
            ),
            Clip(
                id="guest_a",
                track_id="guest",
                source_start=0.0,
                source_end=40.0,
                timeline_start=0.0,
            ),
        ],
        guest_dur=40.0,
    )
    result = AlignResult(
        reference_track_id="host",
        plans=[
            *_host_ref("host_a", "host_b"),
            ClipAlignPlan(track_id="guest", clip_id="guest_a", offset_sec=0.0, method="hold"),
        ],
    )
    apply_alignment_plans(proj, result, defaults=load_defaults())
    g = next(c for c in proj.clips if c.id == "guest_a")
    assert (g.source_start, g.source_end, g.timeline_start) == pytest.approx((3.0, 40.0, 0.0))


def test_stack_skip_reason_lists_every_new_pair(tmp_path: Path, monkeypatch) -> None:
    host = Clip(
        id="host_a", track_id="host", source_start=0.0, source_end=500.0, timeline_start=0.0
    )
    pieces = [
        Clip(
            id=f"g{i}",
            track_id="guest",
            source_start=100.0 * i,
            source_end=100.0 * (i + 1),
            timeline_start=100.0 * i,
        )
        for i in range(5)
    ]
    proj = _two_track_project(
        tmp_path, "many_stacks", [host, *pieces], host_dur=500.0, guest_dur=500.0
    )
    monkeypatch.setattr(
        "podcast_mcp.edits.align_placement.slip_clip_to_shift",
        lambda clip, target_shift, *, media_duration: (0.0, media_duration, 0.0),
    )
    result = AlignResult(
        reference_track_id="host",
        plans=[
            *_host_ref("host_a"),
            *(
                ClipAlignPlan(track_id="guest", clip_id=c.id, offset_sec=-35.6, method="bleed")
                for c in pieces
            ),
        ],
    )
    apply_alignment_plans(proj, result, defaults=load_defaults())
    reason = next(p.skipped_reason for p in result.plans if p.track_id == "guest")
    assert reason is not None
    assert "'g0'/'g1'" in reason and "'g1'/'g3'" in reason
    assert "'g3'/'g4'" not in reason
    assert "+4 more" in reason


def test_split_track_meta_uses_clip_shift(tmp_path: Path) -> None:
    proj = _bladed_project(tmp_path)
    apply_alignment_plans(proj, _plans(-35.6), defaults=load_defaults())
    meta = proj.meta.ingest_alignment or {}
    entry = meta["guest:guest_b"]
    assert entry.session_start_in_file_sec == pytest.approx(35.6, abs=1e-6)
    assert entry.content_align_sec == pytest.approx(0.0, abs=1e-6)


def test_align_tracks_step_summary_names_skipped_track(tmp_path: Path, monkeypatch) -> None:
    from podcast_mcp.pipeline import steps

    proj = EpisodeProject(meta=ProjectMeta(name="ambiguous_step", workspace_dir=str(tmp_path)))
    proj.tracks.append(
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=100.0),
        )
    )
    proj.tracks.append(
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/guest.wav", duration_sec=100.0),
        )
    )
    proj.clips = [
        Clip(id="host_a", track_id="host", source_start=0.0, source_end=100.0, timeline_start=0.0),
        Clip(id="ga", track_id="guest", source_start=0.0, source_end=10.0, timeline_start=0.0),
        Clip(id="gb", track_id="guest", source_start=90.0, source_end=100.0, timeline_start=10.0),
    ]
    ambiguous_result = AlignResult(
        reference_track_id="host",
        plans=[
            ClipAlignPlan(
                track_id="host", clip_id="host_a", offset_sec=0.0, method=REFERENCE_METHOD
            ),
            ClipAlignPlan(track_id="guest", clip_id="ga", offset_sec=-95.0, method="bleed"),
            ClipAlignPlan(track_id="guest", clip_id="gb", offset_sec=-95.0, method="bleed"),
        ],
    )
    monkeypatch.setattr(
        "podcast_mcp.edits.conversation_align.plan_conversation_alignment",
        lambda project, **_: ambiguous_result,
    )
    summary = steps.align_tracks(proj, {})
    assert "skipped guest" in summary


def _three_track_project(tmp_path: Path) -> EpisodeProject:
    """Host/audra/lana, equal length, sparse repeated bleed plus stray unique trigrams."""
    tri1 = "alpha beta gamma"
    tri2 = "delta echo foxtrot"
    return _project(
        tmp_path,
        [
            (
                "host",
                _LONG,
                _sparse_repeat_words(0.0, unique=[(tri1, 100.0), (tri2, 200.0)]),
            ),
            ("audra", _LONG, _sparse_repeat_words(9.0, unique=[(tri1, 100.18)])),
            (
                "lana",
                _LONG,
                _sparse_repeat_words(17.0, unique=[(tri1, 135.6), (tri2, 235.6)]),
            ),
        ],
    )


def _geometry(proj: EpisodeProject) -> list[tuple[str, float, float, float]]:
    return sorted((c.id, c.source_start, c.source_end, c.timeline_start) for c in proj.clips)


def test_equal_duration_three_tracks_hold_identity_with_sparse_bleed(tmp_path: Path) -> None:
    proj = _three_track_project(tmp_path)
    before = _geometry(proj)
    result = plan_conversation_alignment(proj, defaults=load_defaults())
    for p in result.plans:
        if p.track_id == "host":
            continue
        assert p.method == "hold"
        assert p.offset_sec == 0.0
        assert p.same_length_prior
    apply_alignment_plans(proj, result, defaults=load_defaults())
    assert _geometry(proj) == before
    assert "locked" in result.summary()


def test_equal_duration_hold_survives_ripple(tmp_path: Path) -> None:
    proj = _three_track_project(tmp_path)
    proj.clips = []
    for tid in ("host", "audra", "lana"):
        proj.clips.append(
            Clip(
                id=f"{tid}_a", track_id=tid, source_start=0.0, source_end=1375.4, timeline_start=0.0
            )
        )
        proj.clips.append(
            Clip(
                id=f"{tid}_b",
                track_id=tid,
                source_start=1421.1,
                source_end=_LONG,
                timeline_start=1375.4,
            )
        )
    before = _geometry(proj)
    run_conversation_align(proj, defaults=load_defaults())
    assert len(proj.clips) == 6
    assert _geometry(proj) == before


def test_realign_rescores_but_rejects_sparse_bleed(tmp_path: Path) -> None:
    proj = _three_track_project(tmp_path)
    result = plan_conversation_alignment(proj, defaults={"align": {"realign": True}})
    for p in result.plans:
        assert not p.method.startswith("bleed")
        if p.method != "reference":
            assert abs(p.offset_sec) <= 1.0


def _manifest_project(tmp_path: Path) -> EpisodeProject:
    host = [
        TranscriptWord(text=w, start=t + j * 0.3, end=t + j * 0.3 + 0.3, confidence=0.9)
        for t, tri in ((10.0, "hello there friend"), (20.0, "yes indeed okay"))
        for j, w in enumerate(tri.split())
    ]
    guest = [
        TranscriptWord(text=w, start=t + j * 0.3, end=t + j * 0.3 + 0.3, confidence=0.9)
        for t, tri in ((5.0, "hello there friend"), (15.0, "yes indeed okay"))
        for j, w in enumerate(tri.split())
    ]
    proj = _project(tmp_path, [("host", 100.0, host), ("guest", 90.0, guest)])
    proj.meta.ingest_alignment = {
        "Guest": SpeakerIngestAlignment(content_align_sec=3.0, align_method="manual")
    }
    next(c for c in proj.clips if c.track_id == "guest").timeline_start = 3.0
    return proj


def test_manifest_pinned_offset_is_manual_lock(tmp_path: Path) -> None:
    proj = _manifest_project(tmp_path)
    result = plan_conversation_alignment(proj, defaults={"align": {"min_bleed_matches": 2}})
    guest = next(p for p in result.plans if p.track_id == "guest")
    assert guest.method == "manual"
    assert guest.offset_sec == pytest.approx(3.0)
    assert "locked guest" in result.summary()
    apply_alignment_plans(proj, result, defaults=load_defaults())
    gclip = next(c for c in proj.clips if c.track_id == "guest")
    assert gclip.timeline_start == 3.0
    assert proj.meta.ingest_alignment is not None
    assert proj.meta.ingest_alignment["Guest"].align_method == "manual"

    redo = plan_conversation_alignment(
        _manifest_project(tmp_path),
        defaults={
            "align": {"min_bleed_matches": 2, "realign": True},
            "_align_acoustic_confirm_fn": _confirm(),
        },
    )
    assert next(p for p in redo.plans if p.track_id == "guest").method != "manual"


def test_write_alignment_artifact_includes_candidate_fields(tmp_path: Path) -> None:
    import json

    proj = _project(tmp_path, [("host", 10.0, []), ("guest", 10.0, [])])
    result = AlignResult(
        plans=[
            ClipAlignPlan(
                track_id="guest",
                clip_id="clip_guest",
                offset_sec=0.0,
                method="unconfirmed_hold",
                candidate_offset_sec=4.2,
                acoustic_confirmed=False,
            )
        ],
        reference_track_id="host",
    )
    payload = json.loads(write_alignment_artifact(proj, result).read_text())
    assert payload["large_move_sec"] == 1.0
    row = payload["plans"][0]
    assert row["candidate_offset_sec"] == 4.2
    assert row["acoustic_confirmed"] is False


def test_equal_duration_dialogue_helper(tmp_path: Path) -> None:
    from podcast_mcp.edits.split_align import equal_duration_dialogue

    assert equal_duration_dialogue(_project(tmp_path, [("host", 10.0, [])])) is None
    assert (
        equal_duration_dialogue(_project(tmp_path, [("host", 10.0, []), ("g", 12.0, [])])) is None
    )
    found = equal_duration_dialogue(_project(tmp_path, [("host", 10.0, []), ("g", 10.0, [])]))
    assert found == (["g", "host"], 10.0)


def test_manifest_pin_is_per_clip(tmp_path: Path) -> None:
    p = _multi_file_project(tmp_path)
    p.meta.ingest_alignment = {
        "guest:clip_ga": SpeakerIngestAlignment(content_align_sec=0.0, align_method="manual")
    }
    methods = {
        pl.clip_id: pl.method
        for pl in plan_conversation_alignment(p, defaults=load_defaults()).plans
    }
    assert methods["clip_ga"] == "manual"
    assert methods["clip_gb"] != "manual"


def test_ingest_alignment_key_helper(tmp_path: Path) -> None:
    p = _project(tmp_path, [("guest", 10.0, [])])
    track, clip = p.tracks[0], p.clips[0]
    assert ingest_alignment_key(track, clip, per_clip=True) == "guest:clip_guest"
    assert ingest_alignment_key(track, clip, per_clip=False) == "Guest"


def test_duplicate_speaker_label_does_not_cross_lock(tmp_path: Path) -> None:
    def build() -> EpisodeProject:
        p = _project(tmp_path, [("host", 100.0, []), ("guest", 90.0, []), ("guest2", 80.0, [])])
        next(t for t in p.tracks if t.id == "guest2").speaker = "Guest"
        return p

    a = build()
    a.meta.ingest_alignment = {"Guest": SpeakerIngestAlignment(align_method="manual")}
    assert not [
        pl
        for pl in plan_conversation_alignment(a, defaults=load_defaults()).plans
        if pl.method == "manual"
    ]
    b = build()
    b.meta.ingest_alignment = {"guest2:clip_guest2": SpeakerIngestAlignment(align_method="manual")}
    assert [
        pl.track_id
        for pl in plan_conversation_alignment(b, defaults=load_defaults()).plans
        if pl.method == "manual"
    ] == ["guest2"]
    apply_alignment_plans(
        a, plan_conversation_alignment(a, defaults=load_defaults()), defaults=load_defaults()
    )
    assert a.meta.ingest_alignment is not None
    assert "guest:clip_guest" in a.meta.ingest_alignment
    assert "guest2:clip_guest2" in a.meta.ingest_alignment
    assert a.meta.ingest_alignment["Guest"].align_method == "manual"


def test_coincidental_equal_length_extra_is_not_locked(tmp_path: Path) -> None:
    p = _multi_file_project(tmp_path, guest_a_sec=100.0)
    plans = plan_conversation_alignment(p, defaults=load_defaults()).plans
    assert next(pl for pl in plans if pl.clip_id == "clip_ga").method != "hold"


def test_hold_rebases_onto_reference_lead_in(tmp_path: Path) -> None:
    proj = _project(tmp_path, [("host", 100.0, []), ("guest", 100.0, [])])
    next(c for c in proj.clips if c.track_id == "host").source_start = 3.0
    result = plan_conversation_alignment(proj, defaults=load_defaults())
    assert next(pl for pl in result.plans if pl.track_id == "guest").method == "hold"
    apply_alignment_plans(proj, result, defaults=load_defaults())
    g = next(c for c in proj.clips if c.track_id == "guest")
    assert (g.source_start, g.timeline_start) == (3.0, 0.0)


@pytest.mark.parametrize(
    ("recorded_method", "expected_start"),
    [(None, 0.14), ("unknown", 0.14), ("audio_rejected", 0.14), ("reference", 0.0)],
)
def test_hold_after_switching_to_a_timed_reference(
    tmp_path: Path, recorded_method: str | None, expected_start: float
) -> None:
    project = _project(tmp_path, [("host", 100.0, []), ("guest", 100.0, [])])
    reference, guest = project.clips
    reference.source_start = 0.14
    reference.timing = ClipTiming(steps=[TimingStep(at=40.0, delta_sec=0.04)])
    reference_before = reference.model_copy(deep=True)
    if recorded_method is not None:
        project.meta.ingest_alignment = {
            "Guest": SpeakerIngestAlignment(align_method=recorded_method)
        }
    result = plan_conversation_alignment(project, defaults=load_defaults())
    assert result.reference_track_id == "host"
    assert next(p for p in result.plans if p.track_id == "guest").method == "hold"

    apply_alignment_plans(project, result, defaults=load_defaults())

    assert reference == reference_before
    assert (guest.source_start, guest.source_end, guest.timeline_start) == pytest.approx(
        (expected_start, 100.0, 0.0)
    )


@pytest.mark.parametrize(("source_end", "expected_end"), [(100.0, 100.0), (80.0, 79.86)])
def test_measured_bleed_return_to_zero_repositions_an_untimed_clip(
    tmp_path: Path, source_end: float, expected_end: float
) -> None:
    project = _project(tmp_path, [("host", 100.0, []), ("guest", 100.0, [])])
    reference, guest = project.clips
    reference.source_start = guest.source_start = 0.14
    reference.timing = ClipTiming(steps=[TimingStep(at=40.0, delta_sec=0.04)])
    guest.source_end = source_end
    project.meta.ingest_alignment = {
        "Guest": SpeakerIngestAlignment.from_source_to_timeline_shift(-0.14, align_method="hold")
    }
    result = AlignResult(
        reference_track_id="host",
        plans=[
            *_host_ref(reference.id),
            ClipAlignPlan(track_id="guest", clip_id=guest.id, offset_sec=0.14, method="bleed_lag"),
        ],
    )

    apply_alignment_plans(project, result, defaults=load_defaults())

    assert (guest.source_start, guest.source_end, guest.timeline_start) == pytest.approx(
        (0.0, expected_end, 0.0)
    )
    assert project.meta.ingest_alignment is not None
    assert project.meta.ingest_alignment["Guest"].source_to_timeline_shift_sec == 0.0


def test_equal_duration_hold_keeps_prior_guest_nudge(tmp_path: Path) -> None:
    proj = _project(tmp_path, [("host", 100.0, []), ("guest", 100.0, [])])
    guest = next(c for c in proj.clips if c.track_id == "guest")
    guest.timeline_start = 5.0
    result = plan_conversation_alignment(proj, defaults=load_defaults())
    assert next(p for p in result.plans if p.track_id == "guest").method == "hold"
    apply_alignment_plans(proj, result, defaults=load_defaults())
    assert guest.timeline_start == 5.0


def test_large_move_decode_failure_becomes_unconfirmed_hold(tmp_path: Path) -> None:
    from podcast_mcp.edits import align_acoustic

    plan = ClipAlignPlan(track_id="guest", clip_id="g", offset_sec=5.0, method="bleed")
    with patch.object(
        align_acoustic,
        "acoustic_clip_offset",
        side_effect=RuntimeError("acoustic confirm failed: could not decode any window"),
    ):
        held = _confirm_large_move(
            plan,
            ref_audio=tmp_path / "ref.wav",
            src_audio=tmp_path / "src.wav",
            large_move_sec=2.0,
            min_peak=0.2,
            agree_sec=0.3,
            confirm_fn=None,
            prev_plan=None,
        )
    assert (held.method, held.offset_sec, held.candidate_offset_sec) == (
        "unconfirmed_hold",
        0.0,
        5.0,
    )
    assert "could not decode any window" in held.detail
    with patch.object(
        align_acoustic, "acoustic_clip_offset", side_effect=RuntimeError("unrelated")
    ):
        with pytest.raises(RuntimeError, match="unrelated"):
            _confirm_large_move(
                plan,
                ref_audio=tmp_path / "ref.wav",
                src_audio=tmp_path / "src.wav",
                large_move_sec=2.0,
                min_peak=0.2,
                agree_sec=0.3,
                confirm_fn=None,
                prev_plan=None,
            )


def test_locked_track_joins_peer_union_in_pass_one(tmp_path: Path) -> None:
    from podcast_mcp.edits import conversation_align as ca

    def words(t0: float, text: str) -> list[TranscriptWord]:
        return [
            TranscriptWord(text=w, start=t0 + j * 0.3, end=t0 + j * 0.3 + 0.25, confidence=0.9)
            for j, w in enumerate(text.split())
        ]

    p = _project(
        tmp_path,
        [
            ("host", 100.0, words(10.0, "alpha bravo charlie")),
            ("audra", 100.0, words(50.0, "zulu yankee xray")),
            ("lana", 90.0, words(70.0, "kilo lima mike")),
        ],
    )
    p.meta.ingest_alignment = {
        "Audra": SpeakerIngestAlignment(content_align_sec=0.0, align_method="manual")
    }
    with patch.object(ca, "_score_one_clip", wraps=ca._score_one_clip) as spy:
        ca.plan_conversation_alignment(p, defaults=load_defaults())
    union = spy.call_args_list[0].args[0].union
    assert any(s <= 50.1 <= e for s, e in union)


def test_bleed_identity_capped_at_large_move(tmp_path: Path) -> None:
    from podcast_mcp.edits import conversation_align as ca

    with patch.object(ca, "_score_one_clip", wraps=ca._score_one_clip) as spy:
        ca.plan_conversation_alignment(
            _bleed5_project(tmp_path),
            defaults={
                "align": {"bleed_identity_sec": 3.0, "large_move_sec": 1.0, "min_bleed_matches": 2}
            },
        )
    assert spy.call_args_list
    assert all(c.args[1].bleed_identity_sec == 1.0 for c in spy.call_args_list)


def _write_pcm16(path: Path, samples: np.ndarray, rate: int = 8000) -> None:
    pcm = (np.clip(samples, -1.0, 1.0) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(pcm.tobytes())


@pytest.mark.parametrize("true_offset", [5.2, 4.8])
def test_confirm_large_move_sign_with_real_xcorr(tmp_path: Path, true_offset: float) -> None:
    """Residual lag through acoustic_clip_offset(source_shift_sec=...) adds to the candidate."""
    rate = 8000
    rng = np.random.default_rng(0)
    ref = rng.uniform(-0.5, 0.5, rate * 90).astype(np.float32)
    start = int(true_offset * rate)
    src = ref[start : start + rate * 80]  # guest file starts true_offset s into the session
    ref_path, src_path = tmp_path / "ref.wav", tmp_path / "src.wav"
    _write_pcm16(ref_path, ref)
    _write_pcm16(src_path, src)
    durs = {ref_path: 90.0, src_path: 80.0}
    plan = ClipAlignPlan(track_id="g", clip_id="c", offset_sec=5.0, method="bleed", detail="bleed")
    with patch(
        "podcast_mcp.edits.align_acoustic.probe_wav_duration_sec", side_effect=lambda p: durs[p]
    ):
        out = _confirm_large_move(
            plan,
            ref_audio=ref_path,
            src_audio=src_path,
            large_move_sec=1.0,
            min_peak=0.1,
            agree_sec=0.25,
            confirm_fn=None,
            prev_plan=None,
        )
    assert out.acoustic_confirmed is True
    assert out.method == "bleed"
    assert out.offset_sec == pytest.approx(true_offset, abs=0.01)


def test_ingest_alignment_meta_key_uses_clip_key_for_shared_label(tmp_path: Path) -> None:
    from podcast_mcp.edits.align_clips import ingest_alignment_meta_key

    p = _project(tmp_path, [("host", 100.0, []), ("guest", 90.0, []), ("guest2", 80.0, [])])
    guest = next(t for t in p.tracks if t.id == "guest")
    gclip = next(c for c in p.clips if c.track_id == "guest")
    assert ingest_alignment_meta_key(p, guest, gclip, multi_clip=False) == "Guest"
    assert ingest_alignment_meta_key(p, guest, gclip, multi_clip=True) == "guest:clip_guest"
    next(t for t in p.tracks if t.id == "guest2").speaker = "Guest"
    key = ingest_alignment_meta_key(p, guest, gclip, multi_clip=False)
    assert key == "guest:clip_guest"
    p.meta.ingest_alignment = {key: SpeakerIngestAlignment(align_method="manual")}
    manual = [
        pl.track_id
        for pl in plan_conversation_alignment(p, defaults=load_defaults()).plans
        if pl.method == "manual"
    ]
    assert manual == ["guest"]


def test_manual_lock_offset_uses_overlapping_reference_clip(tmp_path: Path) -> None:
    p = _project(tmp_path, [("host", 100.0, []), ("guest", 90.0, [])])
    p.clips.append(
        Clip(
            id="clip_host2",
            track_id="host",
            source_start=0.0,
            source_end=100.0,
            timeline_start=100.0,
        )
    )
    next(c for c in p.clips if c.track_id == "guest").timeline_start = 120.0
    p.meta.ingest_alignment = {"Guest": SpeakerIngestAlignment(align_method="manual")}
    guest = next(
        pl
        for pl in plan_conversation_alignment(p, defaults=load_defaults()).plans
        if pl.track_id == "guest"
    )
    assert guest.method == "manual"
    assert guest.offset_sec == pytest.approx(20.0)


def test_write_alignment_artifact_records_clip_placement(tmp_path: Path) -> None:
    import json

    proj = _project(tmp_path, [("host", 10.0, []), ("guest", 10.0, [])])
    next(c for c in proj.clips if c.track_id == "guest").timeline_start = 2.0
    plan = ClipAlignPlan(track_id="guest", clip_id="clip_guest", offset_sec=2.0, method="hold")
    result = AlignResult(plans=[plan], reference_track_id="host")
    row = json.loads(write_alignment_artifact(proj, result).read_text())["plans"][0]
    assert (row["source_id"], row["source_start"], row["source_end"]) == (None, 0.0, 10.0)
    assert row["rel_drift_sec"] == pytest.approx(-2.0)


_PLAN_SHAPES: dict[str, dict[str, Any]] = {
    "many_clip": {},
    "shared_source": {"shared_source": True},
    "bleed_copies": {"copy_host": True, "long_p": 0.0, "low_p": 0.0},
    "long_words": {"long_p": 0.35},
    "low_confidence": {"low_p": 0.5},
    "punctuation_only": {"punct_p": 0.3},
    "empty_reference": {"empty_ref": True},
}


def _many_clip_project(
    tmp_path: Path,
    *,
    clips_per_track: int = 4,
    words: int = 90,
    shared_source: bool = False,
    copy_host: bool = False,
    long_p: float = 0.03,
    low_p: float = 0.04,
    punct_p: float = 0.0,
    empty_ref: bool = False,
) -> EpisodeProject:
    """Three tracks, cross-track copies of one speech stream, one source per clip by default."""
    rnd = random.Random(2890)
    extra = random.Random(28900)
    vocab = [f"w{i}" for i in range(40)] + ["The", "and,", "I'm", "Okay.", "3", "42%", "café", "--"]
    stream = [rnd.choice(vocab) for _ in range(words * clips_per_track)]
    p = EpisodeProject(meta=ProjectMeta(name="many", workspace_dir=str(tmp_path)))
    for ti, tid in enumerate(["host", "guest", "guest2"]):
        dur = words * clips_per_track * 0.4 + 20 + ti * 37.0
        p.tracks.append(
            Track(
                id=tid,
                label=tid,
                role=TrackRole.DIALOGUE,
                speaker=tid,
                media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=dur),
            )
        )
        t = ti * 3.0
        track_words: list[TranscriptWord] = []
        for i, w in enumerate(stream):
            own = (i // 10) % 3 == ti
            text = w if own or rnd.random() < 0.4 else rnd.choice(vocab)
            if copy_host and ti > 0:
                text = w if extra.random() < 0.9 else rnd.choice(vocab)
            long_word = rnd.random() < long_p
            conf = 0.3 if rnd.random() < low_p else 0.9
            if punct_p and extra.random() < punct_p:
                text = extra.choice(["...", "--", ",", "?!", "'"])
            track_words.append(
                TranscriptWord(
                    text=text, start=t, end=t + (3.0 if long_word else 0.3), confidence=conf
                )
            )
            t += 0.4
        if empty_ref and tid == "host":
            track_words = []
        if shared_source:
            p.transcripts.append(Transcript(track_id=tid, words=track_words))
            seg = words * 0.4
            for c in range(clips_per_track):
                p.clips.append(
                    Clip(
                        id=f"c_{tid}_{c}",
                        track_id=tid,
                        source_start=c * seg,
                        source_end=(c + 1) * seg,
                        timeline_start=c * seg,
                    )
                )
            continue
        for c in range(clips_per_track):
            sl = track_words[c * words : (c + 1) * words]
            t0 = sl[0].start if sl else ti * 3.0 + c * words * 0.4
            sid = f"s_{tid}_{c}"
            sl = [
                TranscriptWord(
                    text=w.text, start=w.start - t0, end=w.end - t0, confidence=w.confidence
                )
                for w in sl
            ]
            p.sources.append(
                SourceRecording(
                    id=sid,
                    path=f"raw/{sid}.wav",
                    duration_sec=words * 0.4 + 1 + ti * 3 + c * 0.37,
                )
            )
            p.transcripts.append(Transcript(track_id=tid, source_id=sid, words=sl))
            p.clips.append(
                Clip(
                    id=f"c_{tid}_{c}",
                    track_id=tid,
                    source_id=sid,
                    source_start=0,
                    source_end=words * 0.4,
                    timeline_start=t0,
                )
            )
    return p


def _gaps_project(tmp_path: Path) -> EpisodeProject:
    """Three tracks taking turns, guests shifted off the host clock, with partial host copies."""
    rnd = random.Random(2891)
    total = 240.0
    shifts = {"host": 0.0, "guest": 7.0, "guest2": -5.0}
    turns: list[tuple[str, float, int]] = []
    t = 2.0
    k = 0
    while t < total - 12:
        speaker = "host" if k % 2 == 0 else ["guest", "guest2"][(k // 2) % 2]
        n = rnd.randint(8, 16)
        turns.append((speaker, t, n))
        t += n * 0.4 + rnd.uniform(1.0, 3.0)
        k += 1
    p = EpisodeProject(meta=ProjectMeta(name="gaps", workspace_dir=str(tmp_path)))
    host_words: list[tuple[str, float]] = []
    for ti, tid in enumerate(["host", "guest", "guest2"]):
        words = [
            (f"{tid[0]}{rnd.randrange(60)}", t0 + i * 0.4)
            for speaker, t0, n in turns
            if speaker == tid
            for i in range(n)
        ]
        if tid == "host":
            host_words = words
        else:
            for _ in range(20):
                src = rnd.randrange(0, len(host_words) - 10)
                dst = rnd.randrange(0, len(words) - 10)
                for j in range(10):
                    words[dst + j] = (host_words[src + j][0], words[dst + j][1])
        dur = total + ti * 11.0
        p.tracks.append(
            Track(
                id=tid,
                label=tid,
                role=TrackRole.DIALOGUE,
                speaker=tid,
                media=MediaAsset(path=f"raw/{tid}.wav", duration_sec=dur),
            )
        )
        p.clips.append(
            Clip(id=f"c_{tid}", track_id=tid, source_start=0, source_end=dur, timeline_start=0)
        )
        p.transcripts.append(
            Transcript(
                track_id=tid,
                words=[
                    TranscriptWord(
                        text=w,
                        start=s - shifts[tid],
                        end=s - shifts[tid] + 0.3,
                        confidence=0.9,
                    )
                    for w, s in words
                ],
            )
        )
    return p


def _plan_gaps_project(tmp_path: Path) -> AlignResult:
    return plan_conversation_alignment(
        _gaps_project(tmp_path),
        defaults={**load_defaults(), "_align_acoustic_confirm_fn": _confirm(residual=0.0)},
    )


def _plan_snapshot(result: AlignResult) -> dict[str, Any]:
    return {
        "reference": result.reference_track_id,
        "skipped": result.skipped_reason,
        "summary": result.summary(),
        "latency": repr(result.latency),
        "lag_segments": repr(result.lag_segments),
        "plans": [
            tuple(
                repr(getattr(p, f.name))
                for f in dataclasses.fields(p)
                # Newer than the golden files, which hold no room recordings.
                if f.name != "room_offset_sec" or p.room_offset_sec is not None
            )
            for p in result.plans
        ],
    }


# Pre-hoist bodies (develop 37c578386), kept as the oracle for the hoisted paths.
def _inline_own_speech_tokens(
    tokens: list[WordToken],
    peers: list[list[WordToken]],
    *,
    n: int = _speech.NGRAM_N,
    min_confidence: float = 0.5,
) -> list[WordToken]:
    """Drop tokens that belong to n-grams shared with a peer (bleed copies)."""
    peer_ngrams: set[str] = set()
    for peer in peers:
        parts = [normalize_token(w.text) for w in peer if w.confidence >= min_confidence]
        parts = [p for p in parts if p]
        for i in range(len(parts) - n + 1):
            peer_ngrams.add(" ".join(parts[i : i + n]))

    if not peer_ngrams:
        return [w for w in tokens if w.confidence >= min_confidence]

    keep = [False] * len(tokens)
    parts = [normalize_token(w.text) for w in tokens]
    conf_ok = [w.confidence >= min_confidence for w in tokens]
    for i, _w in enumerate(tokens):
        if not conf_ok[i] or not parts[i]:
            continue
        is_bleed = False
        for start in range(max(0, i - n + 1), i + 1):
            end = start + n
            if end > len(parts):
                continue
            if not all(conf_ok[j] and parts[j] for j in range(start, end)):
                continue
            gram = " ".join(parts[start:end])
            if gram in peer_ngrams:
                is_bleed = True
                break
        if not is_bleed:
            keep[i] = True
    return [w for i, w in enumerate(tokens) if keep[i]]


def _inline_bleed_phrase_offsets(
    reference: list[WordToken],
    source: list[WordToken],
    *,
    n: int = _speech.NGRAM_N,
    min_confidence: float = 0.5,
    agree_sec: float = _speech.BLEED_AGREE_SEC,
    min_matches: int = _speech.MIN_BLEED_MATCHES,
    min_share: float = _speech.BLEED_MIN_SHARE,
) -> tuple[float | None, list[float], str | None]:
    ref_parts = [
        (normalize_token(w.text), w.start, w.end)
        for w in reference
        if w.confidence >= min_confidence and normalize_token(w.text)
    ]
    src_parts = [
        (normalize_token(w.text), w.start, w.end)
        for w in source
        if w.confidence >= min_confidence and normalize_token(w.text)
    ]
    if len(ref_parts) < n or len(src_parts) < n:
        return None, [], None

    src_index: dict[str, list[tuple[float, float]]] = {}
    for i in range(len(src_parts) - n + 1):
        gram = " ".join(p[0] for p in src_parts[i : i + n])
        src_index.setdefault(gram, []).append((src_parts[i][1], src_parts[i + n - 1][2]))

    ref_counts: collections.Counter[str] = collections.Counter()
    matches: list[tuple[str, float, list[tuple[float, float]]]] = []
    for i in range(len(ref_parts) - n + 1):
        gram = " ".join(p[0] for p in ref_parts[i : i + n])
        ref_counts[gram] += 1
        hits = src_index.get(gram)
        if not hits:
            continue
        matches.append((gram, ref_parts[i][1], hits))

    if len(matches) < min_matches:
        return None, [], None

    provisional: list[float] = []
    for _gram, ref_start, hits in matches:
        if len(hits) == 1:
            provisional.append(ref_start - hits[0][0])
    seed = float(statistics.median(provisional)) if provisional else 0.0

    deltas: list[float] = []
    weights: list[float] = []
    samples: list[str] = []
    for gram, ref_start, hits in matches:
        best_hit = min(hits, key=lambda h: abs((ref_start - h[0]) - seed))
        delta = ref_start - best_hit[0]
        deltas.append(delta)
        w = 1.0 / (ref_counts[gram] * len(hits))
        weights.append(w * _speech.COMMON_NGRAM_WEIGHT if _is_common_ngram(gram) else w)
        if len(samples) < 5:
            samples.append(f"'{gram}' Δ={delta:+.2f}s")

    if len(deltas) < min_matches:
        return None, deltas, None

    center = _weighted_median(deltas, weights)
    keep = [i for i, d in enumerate(deltas) if abs(d - center) <= agree_sec]
    clustered = [deltas[i] for i in keep]
    total_w = sum(weights) or 1.0
    share = sum(weights[i] for i in keep) / total_w
    if len(clustered) < min_matches or share < min_share:
        return (
            None,
            deltas,
            (
                f"bleed rejected: {len(clustered)}/{len(deltas)} n-grams agree "
                f"(weighted share {share:.0%}; need >= {min_matches} and >= {min_share:.0%})"
            ),
        )
    med = _weighted_median(clustered, [weights[i] for i in keep])
    detail = f"{len(clustered)}/{len(deltas)} bleed n-grams (share {share:.0%}); " + "; ".join(
        samples
    )
    return med, clustered, detail


def _random_tokens(rnd: random.Random, n: int, vocab: list[str]) -> list[WordToken]:
    out = []
    for i in range(n):
        text = rnd.choice(vocab)
        conf = 0.3 if rnd.random() < 0.15 else 0.9
        out.append(WordToken(text, i * 0.4 + rnd.random() * 0.05, i * 0.4 + 0.3, conf))
    return out


def test_hoisted_paths_match_inline_oracle_on_random_token_lists() -> None:
    from podcast_mcp.edits.align_speech import build_bleed_ref, peer_ngram_set

    rnd = random.Random(2890)
    vocab = ["a", "b", "c", "The", "the,", "I'm", "...", "--", "x1", "42%", "i", "don't", "know"]
    for trial in range(120):
        n = rnd.choice([2, 3, 4])
        tokens = _random_tokens(rnd, rnd.randint(0, 40), vocab)
        peers = [_random_tokens(rnd, rnd.randint(0, 30), vocab) for _ in range(rnd.randint(0, 3))]
        grams = peer_ngram_set(peers, n=n)
        want = _inline_own_speech_tokens(tokens, peers, n=n)
        assert own_speech_tokens(tokens, peers, n=n) == want, trial
        assert own_speech_tokens(tokens, [], n=n, peer_ngrams=grams) == want, trial

        ref = _random_tokens(rnd, rnd.randint(0, 40), vocab)
        src = _random_tokens(rnd, rnd.randint(0, 40), vocab)
        kw: dict[str, Any] = {
            "n": n,
            "min_matches": rnd.choice([1, 2, 3]),
            "min_share": rnd.choice([0.1, 0.3]),
        }
        want_b = _inline_bleed_phrase_offsets(ref, src, **kw)
        assert bleed_phrase_offsets(ref, src, **kw) == want_b, trial
        assert bleed_phrase_offsets([], src, ref_index=build_bleed_ref(ref, n=n), **kw) == want_b, (
            trial
        )


def _bleed_outcome(fn: Any, *args: Any, **kwargs: Any) -> str:
    try:
        return repr(fn(*args, **kwargs))
    except IndexError:
        return "IndexError"


def test_inverted_bleed_lookup_matches_inline_oracle() -> None:
    rnd = random.Random(28902)
    filler = ["i", "don't", "know", "you", "the", "um", "like", "so"]
    for trial in range(300):
        kind = trial % 3
        if kind == 0:
            vocab = filler[: rnd.randint(1, len(filler))]
        elif kind == 1:
            vocab = filler + [f"w{i}" for i in range(rnd.randint(1, 30))]
        else:
            vocab = [f"w{i}" for i in range(400)]
        n = rnd.choice([1, 2, 3, 4])
        ref = _random_tokens(rnd, rnd.choice([0, n - 1, n, rnd.randint(0, 200)]), vocab)
        src = _random_tokens(rnd, rnd.choice([0, n - 1, n, rnd.randint(0, 60)]), vocab)
        if ref and rnd.random() < 0.6:
            k = rnd.randrange(len(ref))
            shift = rnd.choice([0.0, -12.5, 7.25])
            src += [
                WordToken(w.text, w.start + shift, w.end + shift, w.confidence)
                for w in ref[k : k + rnd.randint(1, 60)]
            ]
            if rnd.random() < 0.2:
                rnd.shuffle(src)
        kw: dict[str, Any] = {
            "n": n,
            "min_matches": rnd.choice([0, 1, 3]),
            "min_share": rnd.choice([0.0, 0.3]),
            "agree_sec": rnd.choice([0.0, 0.75]),
        }
        want = _bleed_outcome(_inline_bleed_phrase_offsets, ref, src, **kw)
        idx = build_bleed_ref(ref, n=n)
        assert _bleed_outcome(bleed_phrase_offsets, ref, src, **kw) == want, trial
        assert _bleed_outcome(bleed_phrase_offsets, [], src, ref_index=idx, **kw) == want, trial
        assert idx == build_bleed_ref(ref, n=n), trial


def test_build_bleed_ref_positions_index_every_gram_in_order() -> None:
    rnd = random.Random(2890)
    vocab = ["a", "b", "the", "i", "don't", "know", "..."]
    for trial in range(50):
        n = rnd.choice([1, 2, 3, 4])
        idx = build_bleed_ref(_random_tokens(rnd, rnd.randint(0, 60), vocab), n=n)
        flat = sorted(i for ix in idx.positions.values() for i in ix)
        assert flat == list(range(len(idx.grams))), trial
        assert all(ix == sorted(ix) for ix in idx.positions.values()), trial
        assert all(idx.grams[i] == g for g, ix in idx.positions.items() for i in ix), trial
        assert {g: len(ix) for g, ix in idx.positions.items()} == dict(idx.counts), trial


def test_hoisted_peer_ngrams_never_cross_a_peer_list_boundary() -> None:
    from podcast_mcp.edits.align_speech import peer_ngram_set

    def toks(text: str, conf: float = 0.9) -> list[WordToken]:
        return [WordToken(w, i * 0.4, i * 0.4 + 0.3, conf) for i, w in enumerate(text.split())]

    grams = peer_ngram_set([toks("a b c"), toks("x y"), toks("c d", 0.2), toks("")], n=2)
    assert grams == {"a b", "b c", "x y"}


@pytest.mark.parametrize("shared_source", [False, True])
def test_plan_normalizes_each_word_a_bounded_number_of_times(
    tmp_path: Path, shared_source: bool
) -> None:
    from podcast_mcp.edits import align_speech
    from podcast_mcp.edits import conversation_align as ca

    p = _many_clip_project(tmp_path, clips_per_track=6, words=60, shared_source=shared_source)
    calls = 0
    real = align_speech.normalize_token

    def counting(text: str) -> str:
        nonlocal calls
        calls += 1
        return real(text)

    with patch.object(align_speech, "normalize_token", counting):
        ca.plan_conversation_alignment(p, defaults=load_defaults())
    sizes = {(t.track_id, t.source_id): len(t.words) for t in p.transcripts}
    words = sum(sizes[(c.track_id, c.source_id)] for c in p.clips)
    assert calls <= 12 * words, (calls, words)


_GOLDEN_PLANS = json.loads(
    (
        Path(__file__).parent / "fixtures" / "conversation_align" / "golden_plans_2890.json"
    ).read_text(encoding="utf-8")
)


@pytest.mark.parametrize("shape", sorted(_PLAN_SHAPES))
def test_plan_matches_pre_hoist_golden(tmp_path: Path, shape: str) -> None:
    project = _many_clip_project(tmp_path, **_PLAN_SHAPES[shape])
    result = plan_conversation_alignment(project, defaults=load_defaults())
    assert json.loads(json.dumps(_plan_snapshot(result))) == _GOLDEN_PLANS[shape]


def test_gaps_plan_matches_pre_hoist_golden(tmp_path: Path) -> None:
    result = _plan_gaps_project(tmp_path)
    assert {p.method for p in result.plans if p.track_id != "host"} == {"gaps"}
    assert json.loads(json.dumps(_plan_snapshot(result))) == _GOLDEN_PLANS["gaps"]


def test_acoustic_clip_offset_opens_each_file_once_and_closes(tmp_path: Path) -> None:
    from podcast_mcp.engines import align
    from podcast_mcp.engines.align import MonoWindowReader

    def write(path: Path) -> None:
        x = (np.random.default_rng(3).standard_normal(60 * 16000) * 3000).astype("<i2")
        with wave.open(str(path), "wb") as w:
            w.setnchannels(2)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes(np.repeat(x[:, None], 2, axis=1).tobytes())

    ref, src = tmp_path / "ref.wav", tmp_path / "src.wav"
    write(ref)
    write(src)
    expected = acoustic_clip_offset(ref, src, starts=[5.0, 20.0, 35.0], window_sec=6.0)
    closes: list[Path] = []
    real_close = MonoWindowReader.close

    def spy(self: MonoWindowReader) -> None:
        closes.append(self.path)
        real_close(self)

    with (
        patch.object(align, "open_wav", wraps=align.open_wav) as opened,
        patch.object(MonoWindowReader, "close", spy),
    ):
        got = acoustic_clip_offset(ref, src, starts=[5.0, 20.0, 35.0], window_sec=6.0)
    assert repr(got) == repr(expected)
    assert opened.call_count == 2
    assert closes[-2:] == [src, ref]


def test_parse_align_plan_config_caps_bleed_identity_at_large_move() -> None:
    from podcast_mcp.edits.conversation_align import _parse_align_plan_config

    cfg = _parse_align_plan_config(
        {"align": {"bleed_identity_sec": 5.0, "large_move_sec": 1.25}},
        durations=[30.0, 45.0],
    )
    assert cfg.large_move_sec == pytest.approx(1.25)
    assert cfg.knobs.bleed_identity_sec == pytest.approx(1.25)
    assert cfg.knobs.max_offset == pytest.approx(45.0)

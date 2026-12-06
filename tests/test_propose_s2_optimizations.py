"""Unit tests for #2364 Slice 2 exact-parity propose-analysis optimizations."""

from __future__ import annotations

import wave
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import cut_quality, transcript_cuts
from podcast_mcp.edits.audio_cache import build_track_audio_caches
from podcast_mcp.edits.filler_pacing import apply_filler_pacing
from podcast_mcp.edits.speech_energy_guard import speech_words_in
from podcast_mcp.edits.tighten.candidate import _CutCandidate
from podcast_mcp.edits.tighten.plan import _covered_kept_word, _kept_neighbours
from podcast_mcp.edits.word_onset import (
    kept_word_max_end_before,
    next_kept_word,
    prev_kept_word,
)
from podcast_mcp.engines import audio_audit, lane_window
from podcast_mcp.engines.mute_regions import IgnoredWordRegions
from podcast_mcp.engines.session_timeline import (
    map_timeline_spans_over_clips,
    source_span_on_timeline,
    word_source_span,
)
from podcast_mcp.models import (
    Clip,
    CutSpeechWord,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.util import wav as wav_util
from podcast_mcp.util.batch_scope import batch_scope
from podcast_mcp.util.text import lexicon_form


def _naive_prev_kept(tr: Transcript | None, start: float) -> TranscriptWord | None:
    before: TranscriptWord | None = None
    for w in tr.words if tr else ():
        if w.suppressed or w.end <= w.start:
            continue
        if w.end <= start and (before is None or w.end > before.end):
            before = w
    return before


def _naive_next_kept(tr: Transcript | None, end: float) -> TranscriptWord | None:
    kept = [
        w
        for w in (tr.words if tr else ())
        if not w.suppressed and w.end > w.start and w.start >= end
    ]
    return min(kept, key=lambda w: w.start, default=None)


def _naive_max_end_before(tr: Transcript | None, start: float) -> float | None:
    best: float | None = None
    for w in tr.words if tr else ():
        if w.suppressed or w.end <= w.start or start <= w.start:
            continue
        best = w.end if best is None else max(best, w.end)
    return best


def _naive_covered_kept(
    tr: Transcript | None, cand_start: float, cand_end: float, start: float, end: float
) -> str | None:
    for w in tr.words if tr else ():
        if w.suppressed or w.end <= w.start:
            continue
        if cand_start <= w.start and w.end <= cand_end:
            continue
        if start <= w.start and w.end <= end:
            return lexicon_form(w.text) or w.text
    return None


def _naive_speech_words_in(
    project: EpisodeProject,
    track_id: str,
    parts: list[tuple[float, float]],
    min_overlap: float,
) -> list[CutSpeechWord]:
    words: list[CutSpeechWord] = []
    for clip in sorted(
        (c for c in project.clips if c.track_id == track_id), key=lambda c: c.timeline_start
    ):
        sources_by_part = [
            sources
            for start, end in parts
            if (sources := map_timeline_spans_over_clips([clip], [(start, end)], merge_gap=0.0))
        ]
        if not sources_by_part:
            continue
        tr = project.transcript_for_source(clip.track_id, clip.source_id)
        if tr is None:
            continue
        for word in tr.words:
            if word.suppressed or word.ignored or word.suspect_hallucination:
                continue
            w_start, w_end = word_source_span(word.start, word.end)
            overlap = max(
                sum(max(0.0, min(w_end, hi) - max(w_start, lo)) for lo, hi in sources)
                for sources in sources_by_part
            )
            if overlap <= 0 or overlap < min(min_overlap, w_end - w_start) - 1e-9:
                continue
            spans = source_span_on_timeline(clip, w_start, w_end)
            if not spans:
                continue
            words.append(
                CutSpeechWord(text=word.text, timeline_start=spans[0][0], timeline_end=spans[-1][1])
            )
    return sorted(words, key=lambda w: w.timeline_start)


def _edge_case_words() -> list[TranscriptWord]:
    return [
        # Unsorted, overlapping, equal start/end ties, suppressed, ignored, hallucination, zero-len
        TranscriptWord(text="late", start=4.0, end=4.5),
        TranscriptWord(text="tie_end_first", start=1.0, end=2.0),
        TranscriptWord(text="tie_end_second", start=1.3, end=2.0),
        TranscriptWord(text="suppressed_mid", start=2.0, end=2.4, suppressed=True),
        TranscriptWord(text="zero_len", start=2.5, end=2.5),
        TranscriptWord(text="tie_start_first", start=3.0, end=3.4),
        TranscriptWord(text="tie_start_second", start=3.0, end=3.2),
        TranscriptWord(text="ignored_word", start=2.6, end=2.9, ignored=True),
        TranscriptWord(text="hallucination", start=3.5, end=3.8, suspect_hallucination=True),
        TranscriptWord(text="overlapping_long", start=0.5, end=3.6),
    ]


def test_kept_word_bisect_matches_linear_scan_across_edge_cases_and_mutations() -> None:
    project = EpisodeProject.create("kept", "/tmp/ws")
    tr = Transcript(track_id="host", words=_edge_case_words())
    project.transcripts = [tr]

    probes = [-1.0, 0.0, 0.5, 1.0, 1.5, 2.0, 2.5, 2.6, 3.0, 3.4, 3.6, 4.0, 4.5, 5.0]
    for p in probes:
        assert prev_kept_word(tr, p) is _naive_prev_kept(tr, p)
        assert next_kept_word(tr, p) is _naive_next_kept(tr, p)
        assert kept_word_max_end_before(tr, p) == _naive_max_end_before(tr, p)

    for start in (0.5, 1.0, 2.0, 2.5, 3.0, 4.0):
        for end in (start + 0.3, start + 1.0, 5.0):
            cand = _CutCandidate(
                track_id="host", start=start, end=end, reason="filler:um", cut_kind="filler"
            )
            before, after = _kept_neighbours(project, cand)
            assert before is _naive_prev_kept(tr, start)
            assert after is _naive_next_kept(tr, end)
            assert _covered_kept_word(project, cand, start - 0.5, end + 0.5) == _naive_covered_kept(
                tr, start, end, start - 0.5, end + 0.5
            )

    # Empty and None transcripts
    empty = Transcript(track_id="host", words=[])
    assert prev_kept_word(empty, 1.0) is None
    assert next_kept_word(empty, 1.0) is None
    assert kept_word_max_end_before(empty, 1.0) is None
    assert prev_kept_word(None, 1.0) is None
    assert next_kept_word(None, 1.0) is None

    # In-place mutation must invalidate memoized index immediately.
    tr.words[1].suppressed = True
    assert prev_kept_word(tr, 2.0) is _naive_prev_kept(tr, 2.0)
    assert prev_kept_word(tr, 2.0) is tr.words[2]


def test_speech_words_in_indexed_matches_linear_scan_across_edge_cases_and_mutations() -> None:
    project = EpisodeProject.create("speech", "/tmp/ws")
    project.tracks = [Track(id="host", label="Host", role=TrackRole.DIALOGUE)]
    project.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=5.0, timeline_start=0.0)
    ]
    tr = Transcript(track_id="host", words=_edge_case_words())
    project.transcripts = [tr]
    defaults = load_defaults()

    part_cases = [
        [(0.0, 0.5)],
        [(0.5, 2.0)],
        [(2.0, 3.0)],
        [(2.499, 2.502)],
        [(2.9, 3.5)],
        [(0.4, 1.2), (2.8, 4.2)],
        [(5.0, 6.0)],
    ]
    for parts in part_cases:
        for min_overlap in (0.001, 0.03, 0.25):
            got = speech_words_in(
                project, "host", parts, min_overlap, voiced=False, defaults=defaults
            )
            want = _naive_speech_words_in(project, "host", parts, min_overlap)
            assert got == want

    # Mutating ignored/suppressed invalidates the speech-word index.
    tr.words[7].ignored = False
    got = speech_words_in(project, "host", [(2.6, 2.9)], 0.03, voiced=False, defaults=defaults)
    want = _naive_speech_words_in(project, "host", [(2.6, 2.9)], 0.03)
    assert got == want
    assert any(w.text == "ignored_word" for w in got)


def test_ignored_word_regions_unpinned_sees_inplace_flips_and_pinned_reuses(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wav = tmp_path / "host.wav"
    _write_sine_wav(wav, duration_sec=4.0)
    project = EpisodeProject.create("ignored", str(tmp_path))
    track = Track(
        id="host",
        label="Host",
        role=TrackRole.DIALOGUE,
        media=MediaAsset(path=str(wav), duration_sec=4.0),
    )
    project.tracks = [track]
    project.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=4.0, timeline_start=0.0)
    ]
    tr = Transcript(
        track_id="host",
        words=[
            TranscriptWord(text="hello", start=0.5, end=1.0),
            TranscriptWord(text="secret", start=1.5, end=2.0, ignored=False),
        ],
    )
    project.transcripts = [tr]

    inits = 0
    real_init = IgnoredWordRegions.__init__

    def counting_init(self: IgnoredWordRegions, proj: EpisodeProject) -> None:
        nonlocal inits
        inits += 1
        real_init(self, proj)

    monkeypatch.setattr(IgnoredWordRegions, "__init__", counting_init)

    # Unpinned batch_scope always reads fresh and sees direct in-place word mutations.
    with batch_scope():
        u1 = lane_window.lane_clip_placements(project, track)
        u2 = lane_window.lane_clip_placements(project, track)
        assert inits == 2
        assert u1[0][1].excluded_word_spans == ()
        assert u2[0][1].excluded_word_spans == ()

        object.__setattr__(tr.words[1], "ignored", True)
        u3 = lane_window.lane_clip_placements(project, track)
        assert inits == 3
        assert u3[0][1].excluded_word_spans

    object.__setattr__(tr.words[1], "ignored", False)

    # Explicitly pinned batch_scope reuses one IgnoredWordRegions and invalidates on revision bump.
    with batch_scope():
        pinned = lane_window.pin_ignored_word_regions(project)
        assert inits == 4
        assert lane_window.pin_ignored_word_regions(project) is pinned
        p1 = lane_window.lane_clip_placements(project, track)
        p2 = lane_window.lane_clip_placements(project, track)
        assert inits == 4
        assert p1[0][1].excluded_word_spans == ()
        assert p2[0][1].excluded_word_spans == ()

        # Marking a word ignored bumps words_revision() and must invalidate immediately.
        tr.words[1].ignored = True
        p3 = lane_window.lane_clip_placements(project, track)
        assert inits == 5
        assert p3[0][1].excluded_word_spans

        # Re-pinning at the new revision caches and reuses the new IgnoredWordRegions.
        pinned2 = lane_window.pin_ignored_word_regions(project)
        assert pinned2 is not pinned
        assert inits == 6
        p4 = lane_window.lane_clip_placements(project, track)
        assert inits == 6
        assert p4[0][1].excluded_word_spans == p3[0][1].excluded_word_spans


def _write_sine_wav(path: Path, *, duration_sec: float = 4.0, sr: int = 16000) -> None:
    n = int(duration_sec * sr)
    t = np.arange(n, dtype=np.float64) / sr
    # Speech-like energy on [0.0, 1.05] and [2.0, 3.0], quiet room tone in between.
    env = np.where((t < 1.05) | ((t >= 2.0) & (t < 3.0)), 0.15, 0.0005)
    samples = (env * np.sin(2.0 * np.pi * 220.0 * t) * 32767.0).astype(np.int16)
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sr)
        wf.writeframes(samples.tobytes())


def test_apply_filler_pacing_uses_audio_cache_without_file_reads_and_matches_uncached(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wav = tmp_path / "host.wav"
    _write_sine_wav(wav, duration_sec=4.0)
    project = EpisodeProject.create("pacing", str(tmp_path))
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path=str(wav), duration_sec=4.0),
        )
    ]
    project.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=4.0, timeline_start=0.0)
    ]
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="hello", start=0.2, end=0.95),
                TranscriptWord(text="um", start=1.2, end=1.45),
                TranscriptWord(text="world", start=2.0, end=2.6),
            ],
        )
    ]
    defaults = load_defaults()

    uncached = apply_filler_pacing(project, "host", 1.2, 1.45, defaults=defaults)
    assert uncached is not None

    caches = build_track_audio_caches(project, ["host"])
    assert "host" in caches

    def forbid_file_read(*_args: object, **_kwargs: object) -> float | None:
        raise AssertionError("expected audio_cache.jump, not disk read")

    monkeypatch.setattr(cut_quality, "measure_window_rms_db", forbid_file_read)
    monkeypatch.setattr(audio_audit, "measure_window_rms_db", forbid_file_read)
    monkeypatch.setattr(wav_util, "open_wav", forbid_file_read)

    cached = apply_filler_pacing(
        project, "host", 1.2, 1.45, defaults=defaults, audio_cache=caches["host"]
    )
    assert cached == uncached


def test_coalesce_edits_verified_singleton_skips_redundant_inspect_but_checks_merges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wav = tmp_path / "host.wav"
    _write_sine_wav(wav, duration_sec=6.0)
    project = EpisodeProject.create("coalesce", str(tmp_path))
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path=str(wav), duration_sec=6.0),
        )
    ]
    project.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=6.0, timeline_start=0.0)
    ]
    # d1 is a verified singleton, d2+d3 merge, d4 is an unverified singleton.
    project.edit_decisions = [
        EditDecision(
            id="d1",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=0.5,
            end=0.8,
            reason="filler:um",
            timebase="source",
            applied=False,
        ),
        EditDecision(
            id="d2",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=2.0,
            end=2.3,
            reason="filler:uh",
            timebase="source",
            applied=False,
        ),
        EditDecision(
            id="d3",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=2.32,
            end=2.6,
            reason="filler:um",
            timebase="source",
            applied=False,
        ),
        EditDecision(
            id="d4",
            track_id="host",
            type=EditDecisionType.REMOVE,
            start=4.0,
            end=4.3,
            reason="filler:um",
            timebase="source",
            applied=False,
        ),
    ]

    inspected: list[str] = []
    real_inspect = transcript_cuts.inspect_source_remove

    def counting_inspect(proj: EpisodeProject, edit: EditDecision, **kwargs: Any) -> Any:
        inspected.append(edit.id)
        return real_inspect(proj, edit, **kwargs)

    monkeypatch.setattr(transcript_cuts, "inspect_source_remove", counting_inspect)

    skip_counts: dict[str, int] = {}
    merged = transcript_cuts.coalesce_edits(
        project,
        track_id="host",
        defaults=load_defaults(),
        skip_counts=skip_counts,
        merge_ids={"d1", "d2", "d3", "d4"},
        verified_ids={"d1", "d2", "d3"},
    )
    assert merged == 1
    assert skip_counts == {}
    # Verified singleton d1 skipped; merged survivor d2 and unverified singleton d4 WERE inspected.
    assert inspected == ["d2", "d4"]

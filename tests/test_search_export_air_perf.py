"""Parity and performance regression tests for #7482 (search, export, and SessionAir)."""

from __future__ import annotations

import gc
import os
import time
import wave
import weakref
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.pause_floor import PeerSpeechIndex, peer_speech_indexes
from podcast_mcp.edits.session_air import SessionAir
from podcast_mcp.edits.transcript_search import phrase_matches, search_transcript
from podcast_mcp.engines import frozen_lookup
from podcast_mcp.engines.lane_window import Placement
from podcast_mcp.engines.mix_silences import HeardWord, MixSilences, _Spans
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.utterance_runs import TranscriptWordRun, placement_ids
from podcast_mcp.export.heard_runs import turns_play_in_pieces, word_plays
from podcast_mcp.export.readable_placements import ReadablePlacements
from podcast_mcp.export.transcript import readable_transcript_entries, render_readable_format
from podcast_mcp.models import (
    ArchivedTranscriptWord,
    Clip,
    ClipMuteRegion,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    SpeakerSplit,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.models.clip_timing import ClipTiming, TimingStep
from podcast_mcp.util.intervals import HalfOpenIntervalIndex


def _make_media(root: Path, *names: str) -> Path:
    raw = root / "raw"
    raw.mkdir(parents=True, exist_ok=True)
    for name in names:
        with wave.open(str(raw / name), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(b"\x00\x00" * 1600)
    return raw


def _rich_episode(root: Path) -> EpisodeProject:
    """Episode covering clips, unclipped track, split crosstalk, takes, mutes, gaps, and zero-len words."""
    raw = _make_media(root, "host.wav", "guest.wav", "take2.wav", "room.wav")
    project = EpisodeProject.create("rich", str(root))
    project.sources = [SourceRecording(id="take2", path="raw/take2.wav", duration_sec=30.0)]
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=60.0),
        ),
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            speaker="Guest",
            muted=True,
            media=MediaAsset(path="raw/guest.wav", duration_sec=60.0),
        ),
        Track(
            id="unclipped",
            label="Unclipped",
            role=TrackRole.DIALOGUE,
            speaker="Unclipped",
            media=MediaAsset(path="raw/take2.wav", duration_sec=30.0),
        ),
        Track(
            id="split_a",
            label="Split A",
            role=TrackRole.DIALOGUE,
            speaker="Ana",
            media=MediaAsset(path="raw/room.wav", duration_sec=40.0),
        ),
        Track(
            id="split_b",
            label="Split B",
            role=TrackRole.DIALOGUE,
            speaker="Ben",
            media=MediaAsset(path="raw/room.wav", duration_sec=40.0),
        ),
        Track(
            id="split_both",
            label="Crosstalk",
            role=TrackRole.DIALOGUE,
            speaker="Both",
            media=MediaAsset(path="raw/room.wav", duration_sec=40.0),
        ),
    ]
    project.editorial.speaker_splits = [
        SpeakerSplit(
            id="s1",
            media_path="raw/room.wav",
            lanes=["split_a", "split_b"],
            crosstalk_mode="lane",
            crosstalk_lane="split_both",
            backend="test",
            method="cluster",
        )
    ]
    # Out-of-order copies + inserted gap + mute_regions on host
    project.clips = [
        Clip(
            id="h1",
            track_id="host",
            source_start=0.0,
            source_end=15.0,
            timeline_start=0.0,
            mute_regions=[ClipMuteRegion(start_s=2.0, end_s=3.5)],
            timing=ClipTiming(steps=[TimingStep(at=7.0, delta_sec=1.5)]),
        ),
        Clip(
            id="h_copy",
            track_id="host",
            source_start=0.0,
            source_end=2.0,
            timeline_start=20.0,
        ),
        Clip(
            id="h_take",
            track_id="host",
            source_id="take2",
            source_start=0.0,
            source_end=5.0,
            timeline_start=25.0,
        ),
        Clip(
            id="g1",
            track_id="guest",
            source_start=0.0,
            source_end=10.0,
            timeline_start=0.0,
        ),
        Clip(
            id="sa1",
            track_id="split_a",
            source_start=0.0,
            source_end=8.0,
            timeline_start=0.0,
            mute_regions=[ClipMuteRegion(start_s=4.0, end_s=6.0)],
        ),
        Clip(
            id="sb1",
            track_id="split_both",
            source_start=4.0,
            source_end=6.0,
            timeline_start=4.0,
        ),
    ]
    # Run > 8 words on host across inserted gap + zero-length + ignored words
    host_words = [
        TranscriptWord(text="hello", start=0.2, end=0.6),
        TranscriptWord(text="audio", start=0.7, end=1.1),
        TranscriptWord(text="muted_word", start=2.1, end=3.4),
        TranscriptWord(text="skip_me", start=3.6, end=3.9, ignored=True),
        TranscriptWord(text="zero", start=4.0, end=4.0),
        TranscriptWord(text="before_gap", start=6.2, end=6.7),
        TranscriptWord(text="after_gap", start=7.1, end=7.5),
        TranscriptWord(text="audio", start=8.0, end=8.4),
        TranscriptWord(text="nine", start=8.5, end=8.9),
        TranscriptWord(text="ten", start=9.0, end=9.4),
        TranscriptWord(text="eleven", start=9.5, end=9.9),
        TranscriptWord(text="twelve", start=10.0, end=10.4),
    ]
    project.transcripts = [
        Transcript(track_id="host", words=host_words),
        Transcript(
            track_id="host",
            source_id="take2",
            words=[TranscriptWord(text="take_audio", start=0.5, end=1.2)],
        ),
        Transcript(
            track_id="guest",
            words=[TranscriptWord(text="guest_audio", start=1.0, end=2.0)],
        ),
        Transcript(
            track_id="unclipped",
            words=[TranscriptWord(text="free_audio", start=12.0, end=12.5)],
        ),
        Transcript(
            track_id="split_a",
            words=[
                TranscriptWord(text="solo_ana", start=1.0, end=1.5),
                TranscriptWord(text="shared_crosstalk", start=4.2, end=5.8),
            ],
        ),
    ]
    # Keep raw path referenced so ruff doesn't flag unused variable.
    assert raw.exists()
    return project


def test_placement_ids_frozen_vs_unfrozen_parity_and_clip_scan_budget(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _rich_episode(tmp_path)
    frozen_tl = SessionTimeline(project, frozen=True)
    unfrozen_tl = SessionTimeline(project, frozen=False)

    queries = [
        ("host", None),
        ("host", "take2"),
        ("guest", None),
        ("unclipped", None),
        ("split_a", None),
        ("split_both", None),
        ("orphan_track", None),
        ("orphan_track", "take2"),
    ]
    for track_id, source_id in queries:
        assert placement_ids(frozen_tl, track_id, source_id) == placement_ids(
            unfrozen_tl, track_id, source_id
        )

    # Empty clips project: every lane with None in selected is unclipped (None).
    empty_project = EpisodeProject.create("empty", str(tmp_path / "empty"))
    empty_project.tracks = [
        Track(id="t1", label="T1", role=TrackRole.DIALOGUE),
        Track(id="t2", label="T2", role=TrackRole.DIALOGUE),
    ]
    empty_frozen = SessionTimeline(empty_project, frozen=True)
    empty_unfrozen = SessionTimeline(empty_project, frozen=False)
    for tid in ("t1", "t2", "missing"):
        assert placement_ids(empty_frozen, tid, None) is None
        assert placement_ids(empty_unfrozen, tid, None) is None

    # WeakKeyDictionary releases frozen timeline when collected.
    ref = weakref.ref(empty_frozen)
    del empty_frozen
    gc.collect()
    assert ref() is None

    # Budget check: 400 clips across 4 tracks, 200 placement_ids calls only scans once early-exit.
    raw = _make_media(tmp_path / "budget", "a.wav", "b.wav", "c.wav", "d.wav")
    assert raw.exists()
    bp = EpisodeProject.create("budget", str(tmp_path / "budget"))
    bp.tracks = [
        Track(
            id=f"t{i}",
            label=f"T{i}",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path=f"raw/{name}.wav", duration_sec=500.0),
        )
        for i, name in enumerate(("a", "b", "c", "d"))
    ]
    # Interleave clips in the first 4 positions so all 4 tracks resolve in O(4) clips!
    bp.clips = [
        Clip(
            id=f"c{idx}",
            track_id=f"t{idx % 4}",
            source_start=float(idx),
            source_end=float(idx) + 0.5,
            timeline_start=float(idx),
        )
        for idx in range(400)
    ]
    tl = SessionTimeline(bp, frozen=True)
    orig_lane_player = tl.lane_player()
    calls = 0

    def counted_plays(clip: Clip, track_id: str) -> bool:
        nonlocal calls
        calls += 1
        return orig_lane_player(clip, track_id)

    monkeypatch.setattr(tl, "lane_player", lambda: counted_plays)
    for i in range(200):
        assert placement_ids(tl, f"t{i % 4}", None) == frozenset({None})
    assert calls <= 16


def test_placement_ids_thread_safe_and_search_parity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _rich_episode(tmp_path)
    tl = SessionTimeline(project, frozen=True)
    pairs = [("host", None), ("host", "take2"), ("guest", None), ("unclipped", None)] * 25
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(lambda pair: placement_ids(tl, *pair), pairs))
    unfrozen = SessionTimeline(project, frozen=False)
    expected = [placement_ids(unfrozen, *pair) for pair in pairs]
    assert results == expected

    defaults = load_defaults()
    frozen_search = search_transcript(project, "audio", defaults=defaults)
    frozen_phrase = phrase_matches(project, "audio", copies=True)

    orig_init = frozen_lookup.FrozenLookups.__init__
    with monkeypatch.context() as patch:
        patch.setattr(
            frozen_lookup.FrozenLookups,
            "__init__",
            lambda self, *, frozen: orig_init(self, frozen=False),
        )
        unfrozen_search = search_transcript(project, "audio", defaults=defaults)
        unfrozen_phrase = phrase_matches(project, "audio", copies=True)

    assert frozen_search == unfrozen_search
    assert frozen_phrase == unfrozen_phrase


def test_spans_within_and_export_parity_cases(tmp_path: Path) -> None:
    # _Spans parity with HalfOpenIntervalIndex across disjoint intervals and edge cases
    intervals = [(1.0, 2.5), (4.0, 6.0), (10.0, 12.0)]
    spans = _Spans(intervals)
    idx = HalfOpenIntervalIndex.build(intervals)
    probe_words = [
        HeardWord(TranscriptWord(text="w", start=s, end=e), s, e)
        for s, e in [
            (0.0, 0.5),
            (0.5, 1.0),
            (1.0, 1.5),
            (1.5, 5.0),
            (1.0, 12.0),
            (5.0, 5.0),
            (6.0, 10.0),
            (11.5, 15.0),
        ]
    ]
    for w in probe_words:
        expected = sum(
            min(w.end, intervals[i][1]) - max(w.start, intervals[i][0])
            for i in idx.overlapping_ordinals(w.start, w.end)
        )
        assert spans.within(w) == pytest.approx(expected)

    project = _rich_episode(tmp_path)
    assert turns_play_in_pieces(project) is True

    # Crosstalk word on split_a (muted on split_a [4,6), audible on split_both [4,6)) survives!
    # Guest track is muted -> omitted. Host mute_region [2,3.5) and ignored skip_me omitted.
    readable = render_readable_format(project)
    assert "muted_word" not in readable
    assert "skip_me" not in readable
    assert "guest_audio" not in readable
    assert "shared_crosstalk" in readable
    assert "before_gap" in readable and "after_gap" in readable

    entries = readable_transcript_entries(project)
    # Inserted gap at 7.0 splits host's run into two entries at that boundary.
    host_texts = [e.text for e in entries if e.speaker == "Host"]
    assert any("before_gap" in t and "after_gap" not in t for t in host_texts)
    assert any("after_gap" in t and "before_gap" not in t for t in host_texts)

    # MixSilences sanity
    silences = MixSilences(SessionTimeline(project, frozen=True))
    assert silences.covers(
        "guest", HeardWord(TranscriptWord(text="x", start=1.0, end=2.0), 1.0, 2.0)
    )
    assert not silences.covers(
        "split_a", HeardWord(TranscriptWord(text="shared_crosstalk", start=4.2, end=5.8), 4.2, 5.8)
    )


def test_word_plays_long_unsorted_and_zero_length_boundary(tmp_path: Path) -> None:
    project = _rich_episode(tmp_path)
    tl = SessionTimeline(project, frozen=True)
    placements = ReadablePlacements(tl)

    # >8 monotonic words spanning multiple clips + zero-length word at clip boundary
    long_words = tuple(
        TranscriptWord(text=f"w{i}", start=float(i), end=float(i) + 0.5) for i in range(12)
    )
    run_mono = TranscriptWordRun(track_id="host", speaker="Host", words=long_words)
    plays_mono = word_plays(run_mono, placements)
    assert len(plays_mono) == 12
    assert plays_mono[0] and plays_mono[11]

    # >8 UNSORTED words fallback (tests non-monotonic branch in word_plays)
    unsorted_words = tuple(reversed(long_words))
    run_unsorted = TranscriptWordRun(track_id="host", speaker="Host", words=unsorted_words)
    plays_unsorted = word_plays(run_unsorted, placements)
    assert list(reversed(plays_unsorted)) == [
        [
            type(p)(
                index=11 - p.index,
                clip=p.clip,
                start=p.start,
                end=p.end,
                source_end=p.source_end,
                heard=p.heard,
                whole=p.whole,
            )
            for p in group
        ]
        for group in plays_mono
    ]

    # Zero-length word on unclipped lane (len(near) == 1 with None)
    unclipped_run = TranscriptWordRun(
        track_id="unclipped",
        speaker="Unclipped",
        words=(TranscriptWord(text="z", start=1.0, end=1.0),),
    )
    z_plays = word_plays(unclipped_run, placements)
    assert len(z_plays) == 1 and len(z_plays[0]) == 1 and z_plays[0][0].clip is None


def test_session_air_placed_word_spans_edge_cases(tmp_path: Path) -> None:
    raw = _make_media(tmp_path, "host.wav", "guest.wav", "take2.wav")
    alias = raw / "host_link.wav"
    os.symlink(raw / "host.wav", alias)

    project = EpisodeProject.create("air", str(tmp_path))
    project.sources = [
        SourceRecording(id="take2", path="raw/take2.wav", duration_sec=30.0),
        SourceRecording(id="host_alias", path="raw/host_link.wav", duration_sec=30.0),
    ]
    project.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=30.0),
        ),
        Track(
            id="guest",
            label="Guest",
            role=TrackRole.DIALOGUE,
            speaker="Guest",
            media=MediaAsset(path="raw/guest.wav", duration_sec=30.0),
        ),
    ]
    # Carried clip (host_alias clip placed on guest lane), multiple recordings on host,
    # and a placement starting at src_start=5.0 after a long spanning word [0.0, 20.0].
    project.clips = [
        Clip(id="h1", track_id="host", source_start=5.0, source_end=15.0, timeline_start=5.0),
        Clip(
            id="h2",
            track_id="host",
            source_id="take2",
            source_start=0.0,
            source_end=4.0,
            timeline_start=20.0,
        ),
        Clip(
            id="carried",
            track_id="guest",
            source_id="host_alias",
            source_start=0.0,
            source_end=3.0,
            timeline_start=0.0,
        ),
    ]
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="long_span", start=0.0, end=20.0),
                TranscriptWord(text="before_src_start", start=1.0, end=4.0),
                TranscriptWord(text="ignored_cut", start=6.0, end=8.0, ignored=True),
                TranscriptWord(text="kept", start=9.0, end=10.0),
            ],
            archived_words=[
                ArchivedTranscriptWord(
                    ordinal=0, word=TranscriptWord(text="old_archived", start=0.5, end=0.9)
                ),
            ],
        ),
        Transcript(
            track_id="host",
            source_id="take2",
            words=[TranscriptWord(text="take_word", start=1.0, end=2.0)],
        ),
        Transcript(
            track_id="guest",
            words=[TranscriptWord(text="guest_hi", start=22.0, end=23.0)],
        ),
    ]

    air = SessionAir(project)
    audible = sorted(air.placed_word_spans())
    from podcast_mcp.util.intervals import subtract_intervals

    expected_audible = sorted(
        (placement.to_session(lo), placement.to_session(hi), placement.track_id)
        for rec in air._recordings.values()
        for placement in rec.placements
        for start, end in rec.live_word_spans(audible=True)
        if end > placement.src_start and start < placement.src_end
        for lo, hi in subtract_intervals(
            [(max(start, placement.src_start), min(end, placement.src_end))],
            placement.excluded_word_spans,
        )
    )
    assert audible == expected_audible
    assert len(audible) == 6
    assert (0.0, 3.0, "guest") in audible
    assert (1.0, 3.0, "guest") in audible
    assert (9.0, 10.0, "host") in audible
    assert (21.0, 22.0, "host") in audible
    assert not any(track == "host" and lo == 5.0 and hi > 6.5 for lo, hi, track in audible)

    # audible=False exercises spoken_spans() (live + archived -> unsorted by start!)
    calibration = sorted(air._placed_word_spans(audible=False))
    assert (5.0, 15.0, "host") in calibration
    assert (6.0, 8.0, "host") in calibration

    # PeerSpeechIndex.build from generator & peer_speech_indexes
    gen_idx = PeerSpeechIndex.build(
        span for span in [(8.0, 9.0, "guest"), (2.0, 3.0, "host"), (2.5, 4.0, "guest")]
    )
    assert gen_idx.overlaps_except("host", 2.6, 3.5) is True
    assert gen_idx.overlaps_except("guest", 8.2, 8.8) is False
    indexes = peer_speech_indexes(project)
    assert indexes["guest"].overlaps(5.5, 5.8) is True
    assert indexes["host"].overlaps(5.5, 5.8) is False

    # Placement with media=None remains distinct in SessionAir
    p_no_media = Placement("host", None, None, 0.0, 2.0, 0.0)
    p_no_media2 = Placement("host", None, None, 4.0, 6.0, 4.0)
    assert not p_no_media.plays_with(p_no_media2)


def test_medium_synthetic_perf_guard(tmp_path: Path) -> None:
    raw = _make_media(tmp_path, "t0.wav", "t1.wav")
    assert raw.exists()
    p = EpisodeProject.create("perf", str(tmp_path))
    p.tracks = [
        Track(
            id=f"t{i}",
            label=f"T{i}",
            role=TrackRole.DIALOGUE,
            speaker=f"S{i}",
            media=MediaAsset(path=f"raw/t{i}.wav", duration_sec=3000.0),
        )
        for i in range(2)
    ]
    p.clips = [
        Clip(
            id=f"t{t}-c{c}",
            track_id=f"t{t}",
            source_start=c * 10.0,
            source_end=c * 10.0 + 9.5,
            timeline_start=c * 10.0,
        )
        for t in range(2)
        for c in range(250)
    ]
    p.transcripts = [
        Transcript(
            track_id=f"t{t}",
            words=[
                TranscriptWord(
                    text="audio" if w % 4 == 0 else "word",
                    start=c * 10.0 + (w % 4) * 0.5 + 0.1,
                    end=c * 10.0 + (w % 4) * 0.5 + 0.4,
                )
                for c in range(250)
                for w in range(4)
            ],
        )
        for t in range(2)
    ]
    defaults = load_defaults()
    t0 = time.perf_counter()
    assert len(search_transcript(p, "audio", defaults=defaults)) > 0
    assert len(phrase_matches(p, "audio")) > 0
    assert render_readable_format(p)
    assert peer_speech_indexes(p)
    assert time.perf_counter() - t0 < 2.0

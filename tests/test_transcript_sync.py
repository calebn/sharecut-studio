from __future__ import annotations

from unittest.mock import patch

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines.clips_ops import punch_timeline_range_from_clips
from podcast_mcp.engines.room_tone_floor import Sample
from podcast_mcp.engines.room_tone_pick import OwnQuietSample
from podcast_mcp.engines.transcript_sync import (
    apply_batch_transcript_removes,
)
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)


def _project_with_clip_and_words() -> EpisodeProject:
    p = EpisodeProject.create("sync", "/tmp")
    p.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=20.0),
        )
    ]
    p.timeline.clips = [
        Clip(
            id="full",
            track_id="host",
            source_start=0.0,
            source_end=20.0,
            timeline_start=0.0,
        )
    ]
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="a", start=0.0, end=1.0),
                TranscriptWord(text="b", start=5.0, end=6.0),
            ],
        )
    ]
    return p


def test_drop_words_in_timeline_range_keeps_source_times() -> None:
    p = _project_with_clip_and_words()
    apply_batch_transcript_removes(p, [(2.0, 4.0)], {"host": list(p.timeline.clips)})
    words = p.transcripts[0].words
    assert len(words) == 2
    assert words[1].start == 5.0


def test_apply_batch_transcript_removes_does_not_shift_source_times() -> None:
    p = _project_with_clip_and_words()
    p.transcripts[0].words.append(TranscriptWord(text="late", start=15.0, end=16.0))
    clips_before = {"host": list(p.timeline.clips)}
    apply_batch_transcript_removes(p, [(2.0, 4.0)], clips_before)
    words = {w.text: w.start for w in p.transcripts[0].words}
    assert words["a"] == 0.0
    assert words["b"] == 5.0
    assert words["late"] == 15.0


def test_insert_gap_keeps_word_source_times() -> None:
    from podcast_mcp.edits.timeline_ops import insert_gap

    p = _project_with_clip_and_words()
    insert_gap(p, 4.0, 2.0, defaults=load_defaults())
    words = {w.text: w.start for w in p.transcripts[0].words}
    # Words stay in source coordinates; only clip placement moves.
    assert words == {"a": 0.0, "b": 5.0}
    clips = [c for c in p.timeline.clips if c.track_id == "host"]
    assert clips[0].timeline_start == 0.0


def test_fill_with_room_tone_keeps_word_source_times() -> None:
    from podcast_mcp.edits.timeline_ops import fill_with_room_tone

    p = _project_with_clip_and_words()
    p.timeline.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=5.0, timeline_start=0.0),
        Clip(id="c2", track_id="host", source_start=10.0, source_end=15.0, timeline_start=6.0),
    ]
    with patch(
        "podcast_mcp.engines.room_tone_synth.room_tone_span",
        return_value=OwnQuietSample(Sample(7.0, 7.25, -70.0, None)),
    ):
        fill_with_room_tone(p, "host", defaults=load_defaults())
    words = {w.text: w.start for w in p.transcripts[0].words}
    assert words == {"a": 0.0, "b": 5.0}
    # Fill clips tile across the 5.0-6.0 timeline gap (0.25s samples → 4 tiles).
    fills = [c for c in p.timeline.clips if c.track_id == "host" and c.id not in ("c1", "c2")]
    assert len(fills) == 4
    assert min(c.timeline_start for c in fills) == pytest.approx(5.0)
    assert max(c.timeline_end for c in fills) == pytest.approx(6.0)


def test_timeline_removes_to_source_merges_overlapping() -> None:
    from podcast_mcp.engines.transcript_sync import timeline_removes_to_source_ranges

    clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=10.0,
            timeline_start=0.0,
        )
    ]
    merged = timeline_removes_to_source_ranges(clips, [(1.0, 4.0), (3.0, 6.0)])
    assert merged == [(1.0, 6.0)]


def test_apply_batch_transcript_removes_empty_is_noop() -> None:
    p = _project_with_clip_and_words()
    before = list(p.transcripts[0].words)
    apply_batch_transcript_removes(p, [], {"host": list(p.timeline.clips)})
    assert p.transcripts[0].words == before


def test_apply_source_transcript_removes_empty_dict() -> None:
    from podcast_mcp.engines.transcript_sync import apply_source_transcript_removes

    p = _project_with_clip_and_words()
    before = list(p.transcripts[0].words)
    apply_source_transcript_removes(p, {})
    assert p.transcripts[0].words == before


def test_strip_silence_transcript_drop_stays_in_source_coords() -> None:
    """Words in removed source ranges are dropped; survivors keep source times."""
    from podcast_mcp.engines.transcript_sync import apply_source_transcript_removes

    p = _project_with_clip_and_words()
    p.transcripts[0].words.append(TranscriptWord(text="cut", start=2.5, end=3.5))
    p.timeline.clips = punch_timeline_range_from_clips(p.clips, 2.0, 4.0, defaults=load_defaults())
    apply_source_transcript_removes(p, {"host": [(2.0, 4.0)]})
    words = {w.text: w.start for w in p.transcripts[0].words}
    assert words == {"a": 0.0, "b": 5.0}


def test_drop_words_skips_when_no_source_ranges() -> None:
    p = EpisodeProject.create("drop-none", "/tmp")
    p.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=20.0),
        )
    ]
    p.timeline.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=5.0,
            timeline_start=0.0,
        )
    ]
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text="keep", start=1.0, end=2.0)],
        )
    ]
    apply_batch_transcript_removes(p, [(20.0, 25.0)], {"host": list(p.timeline.clips)})
    assert len(p.transcripts[0].words) == 1


def test_timeline_removes_by_transcript_skips_non_overlapping_clips(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from podcast_mcp.engines import transcript_sync
    from podcast_mcp.util.timebase import SourceSec

    p = _project_with_clip_and_words()
    p.timeline.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=5.0, timeline_start=0.0),
        Clip(id="c2", track_id="host", source_start=5.0, source_end=10.0, timeline_start=5.0),
        Clip(id="c3", track_id="host", source_start=10.0, source_end=15.0, timeline_start=10.0),
    ]
    calls = 0
    real_map = transcript_sync.map_timeline_spans_over_clips

    def counted(
        clips_arg: list[Clip],
        spans_arg: list[tuple[float, float]],
        *,
        merge_gap: float = 0.0,
    ) -> list[tuple[SourceSec, SourceSec]]:
        nonlocal calls
        calls += 1
        return real_map(clips_arg, spans_arg, merge_gap=merge_gap)

    monkeypatch.setattr(transcript_sync, "map_timeline_spans_over_clips", counted)
    got = transcript_sync.timeline_removes_by_transcript(p, list(p.timeline.clips), [(6.0, 7.0)])
    assert calls == 1
    assert got == {("host", None): [(6.0, 7.0)]}


def test_apply_source_transcript_removes_keeps_words_identity_on_non_overlapping_cut() -> None:
    from podcast_mcp.engines.transcript_sync import apply_source_transcript_removes

    p = _project_with_clip_and_words()
    tr = p.transcripts[0]
    original_words = tr.words
    apply_source_transcript_removes(p, {"host": [(2.0, 3.0)]})
    assert tr.words is original_words
    assert tr.archived_words == []


def test_words_follow_clips_and_come_back_skip_untouched_words_with_exact_parity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from podcast_mcp.engines import transcript_sync
    from podcast_mcp.models import ArchivedTranscriptWord

    p = _project_with_clip_and_words()
    p.tracks.append(Track(id="guest", label="Guest"))
    p.clips = [
        Clip(id="h0", track_id="host", source_start=0.0, source_end=10.0, timeline_start=0.0),
        Clip(id="g0", track_id="guest", source_start=0.0, source_end=10.0, timeline_start=0.0),
    ]
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="cut_me", start=0.2, end=0.8),
                TranscriptWord(text="zero_len", start=0.5, end=0.5),
                TranscriptWord(text="stay_one", start=2.0, end=2.5),
                TranscriptWord(text="stay_two", start=8.0, end=8.5),
            ],
            archived_words=[
                ArchivedTranscriptWord(
                    ordinal=4, word=TranscriptWord(text="already_heard", start=4.0, end=4.5)
                ),
                ArchivedTranscriptWord(
                    ordinal=5, word=TranscriptWord(text="bring_back", start=9.5, end=10.0)
                ),
            ],
        ),
        Transcript(
            track_id="guest",
            words=[TranscriptWord(text="rippled_only", start=1.0, end=1.5)],
        ),
    ]
    heard_calls = 0
    real_heard_share = transcript_sync._heard_share

    def counted_share(word: TranscriptWord, heard: list[tuple[float, float]]) -> float:
        nonlocal heard_calls
        heard_calls += 1
        return real_heard_share(word, heard)

    monkeypatch.setattr(transcript_sync, "_heard_share", counted_share)

    # Ripple-shifting guest timeline_start without changing host source bounds skips guest word scans.
    with transcript_sync.words_follow_clips(p, {"host", "guest"}):
        p.clips[0].source_start = 1.0
        p.clips[1].timeline_start = 0.5
    assert [w.text for w in p.transcripts[0].words] == [
        "stay_one",
        "already_heard",
        "stay_two",
        "bring_back",
    ]
    assert [e.word.text for e in p.transcripts[0].archived_words] == ["cut_me", "zero_len"]
    assert [w.text for w in p.transcripts[1].words] == ["rippled_only"]
    # Only the 2 overlapping active words + 2 archived words were evaluated (not stay_one/stay_two/rippled_only).
    assert heard_calls < 10

    heard_calls = 0
    with transcript_sync.words_come_back(p, {"host", "guest"}):
        p.clips[0].source_start = 0.0
    assert "cut_me" in [w.text for w in p.transcripts[0].words]
    assert "zero_len" in [w.text for w in p.transcripts[0].words]
    assert heard_calls < 10


def test_apply_source_transcript_removes_preserves_words_on_grazed_cut_with_existing_archive() -> (
    None
):
    from podcast_mcp.engines.transcript_sync import apply_source_transcript_removes
    from podcast_mcp.models import ArchivedTranscriptWord

    p = _project_with_clip_and_words()
    # Clip still plays almost all of word "b" (only 5.95..6.0 cut -> 95% heard > _GRAZED=0.9).
    p.timeline.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=5.95, timeline_start=0.0),
        Clip(id="c2", track_id="host", source_start=6.0, source_end=20.0, timeline_start=5.95),
    ]
    w_a = TranscriptWord(text="a", start=0.0, end=1.0)
    w_b = TranscriptWord(text="b", start=5.0, end=6.0)
    w_c = TranscriptWord(text="c", start=8.0, end=9.0)
    w_arch = TranscriptWord(text="arch", start=2.0, end=3.0)
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[w_a, w_b, w_c],
            archived_words=[ArchivedTranscriptWord(ordinal=1, word=w_arch)],
        )
    ]
    words_obj = p.transcripts[0].words
    words_obj.memoized("keep", lambda: "alive")

    # Grazed cut touches w_b but >= 90% still plays -> words object & memo preserved!
    apply_source_transcript_removes(p, {"host": [(5.95, 6.0)]})
    assert p.transcripts[0].words is words_obj
    assert p.transcripts[0].words.peek_memoized("keep") == (True, "alive")
    assert len(p.transcripts[0].archived_words) == 1

    # Now actually remove w_c (which is at ordinal 3 after archived ordinal 1).
    p.timeline.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=5.95, timeline_start=0.0),
    ]
    apply_source_transcript_removes(p, {"host": [(7.5, 9.5)]})
    assert [w.text for w in p.transcripts[0].words] == ["a", "b"]
    assert [(e.ordinal, e.word.text) for e in p.transcripts[0].archived_words] == [
        (1, "arch"),
        (3, "c"),
    ]

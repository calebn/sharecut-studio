from __future__ import annotations

import gc
import random
import weakref

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines.transcribe import TranscriptionEngine
from podcast_mcp.engines.utterance_runs import (
    _MERGED_ROWS_CACHE,
    _MergedRows,
    combined_transcript_rows,
    transcript_word_runs,
    utterance_runs,
    utterance_speaker,
    utterance_text,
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


def _minimal() -> EpisodeProject:
    p = EpisodeProject.create("gui", "/tmp/gui")
    p.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=10.0),
        )
    ]
    p.timeline.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=5.0, timeline_start=0.0),
        Clip(id="c2", track_id="host", source_start=5.0, source_end=10.0, timeline_start=5.0),
    ]
    return p


def _random_track_words(rng: random.Random) -> list[TranscriptWord]:
    words: list[TranscriptWord] = []
    t = 0.0
    for i in range(rng.randint(1, 14)):
        t = round(t + rng.choice([0.0, 0.1, 0.2, 0.5, 0.9, 1.5]), 1)
        duration = rng.choice([0.0, 0.0, 0.1, 0.2, 0.3])
        words.append(
            TranscriptWord(
                text=f"w{i}",
                start=t,
                end=round(t + duration, 1),
                suppressed=rng.random() < 0.4,
                ignored=rng.random() < 0.3,
            )
        )
    return words


def test_utterance_runs_empty() -> None:
    assert utterance_runs([]) == []


def test_utterance_runs_splits_only_above_threshold() -> None:
    words = [
        TranscriptWord(text="a", start=0.0, end=0.2),
        TranscriptWord(text="b", start=1.0, end=1.1),
        TranscriptWord(text="c", start=2.0, end=2.1),
    ]
    assert utterance_runs(words) == [range(0, 2), range(2, 3)]


def test_utterance_runs_custom_threshold() -> None:
    words = [
        TranscriptWord(text="a", start=0.0, end=0.2),
        TranscriptWord(text="b", start=1.0, end=1.1),
        TranscriptWord(text="c", start=2.0, end=2.1),
    ]
    assert utterance_runs(words, gap_threshold=0.5) == [range(0, 1), range(1, 2), range(2, 3)]


def test_utterance_speaker_falls_back_to_track_id() -> None:
    p = _minimal()
    p.timeline.tracks[0].speaker = "Ada"
    assert utterance_speaker(p, "host") == "Ada"
    assert utterance_speaker(p, "unknown") == "unknown"
    p.timeline.tracks[0].speaker = None
    assert utterance_speaker(p, "host") == "host"


def test_utterance_text_joins_and_strips() -> None:
    words = [
        TranscriptWord(text="hello", start=0.0, end=0.2),
        TranscriptWord(text="world", start=0.3, end=0.5),
    ]
    assert utterance_text(words) == "hello world"


def test_transcript_word_runs_skips_empty_and_suppressed_sorted_across_tracks() -> None:
    p = _minimal()
    p.transcripts = [
        Transcript(track_id="empty", words=[]),
        Transcript(
            track_id="guest",
            words=[TranscriptWord(text="Later", start=5.0, end=5.3)],
        ),
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="gone", start=0.0, end=0.2, suppressed=True),
                TranscriptWord(text="Hello", start=0.3, end=0.6),
                TranscriptWord(text="world", start=0.65, end=0.9),
            ],
        ),
    ]
    runs = transcript_word_runs(p)
    assert [r.track_id for r in runs] == ["host", "guest"]
    assert [w.text for w in runs[0].words] == ["Hello", "world"]
    assert runs[1].words[0].text == "Later"


def test_merge_transcripts_uses_shared_runs() -> None:
    """merge_transcripts equals a brute-force copy of the old buffer/flush loop, on random layouts."""

    def brute_force_merge(project: EpisodeProject) -> list[dict]:
        utterances: list[dict] = []
        for transcript in project.transcripts:
            track = project.track_by_id(transcript.track_id)
            speaker = (track.speaker if track else None) or transcript.track_id
            if not transcript.words:
                continue
            buf: list[TranscriptWord] = []
            gap_threshold = 0.8

            def flush(
                *,
                _buf: list[TranscriptWord] = buf,
                _transcript: Transcript = transcript,
                _speaker: str = speaker,
            ) -> None:
                if not _buf:
                    return
                text = " ".join(w.text for w in _buf).strip()
                utterances.append(
                    {
                        "track_id": _transcript.track_id,
                        "speaker": _speaker,
                        "start": _buf[0].start,
                        "end": _buf[-1].end,
                        "text": text,
                    }
                )
                _buf.clear()

            for word in transcript.words:
                if word.suppressed:
                    continue
                if buf and word.start - buf[-1].end > gap_threshold:
                    flush()
                buf.append(word)
            flush()

        utterances.sort(key=lambda u: u["start"])
        return utterances

    rng = random.Random(758)
    for _ in range(200):
        project = _minimal()
        project.transcripts = [Transcript(track_id="host", words=_random_track_words(rng))]
        expected = brute_force_merge(project)
        actual = (
            TranscriptionEngine(defaults=load_defaults())
            .merge_transcripts(project)
            .model_dump()["utterances"]
        )
        actual_compare = [
            {
                "track_id": u["track_id"],
                "speaker": u["speaker"],
                "start": u["start"],
                "end": u["end"],
                "text": u["text"],
            }
            for u in actual
        ]
        assert actual_compare == expected


def test_combined_transcript_and_gui_mapping_skip_word_aligner_probe(tmp_path, monkeypatch):
    from podcast_mcp.edits.transcript_search import (
        combined_transcript_dict,
        derive_combined_transcript,
    )
    from podcast_mcp.engines import asr_options
    from transcript_word_helpers import map_seated as map_transcript_utterances_to_timeline

    def no_probe(*_args, **_kwargs):
        raise AssertionError("read-only transcript merge/mapping must not probe word aligner")

    monkeypatch.setattr(asr_options, "word_aligner_installed", no_probe)
    p = EpisodeProject.create("no-aligner", str(tmp_path))
    p.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=10.0),
        )
    ]
    p.timeline.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=10.0, timeline_start=0.0)
    ]
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="hello", start=0.0, end=0.4),
                TranscriptWord(text="world", start=0.5, end=0.9),
            ],
        )
    ]
    combined = derive_combined_transcript(p, defaults=load_defaults())
    raw = combined_transcript_dict(p)
    assert combined.model_dump() == raw
    assert p.combined_transcript is None
    mapped = map_transcript_utterances_to_timeline(p, raw, include_words=True)
    assert mapped is not None
    assert len(mapped["utterances"]) == 1
    assert mapped["utterances"][0]["text"] == "hello world"


def test_map_transcript_utterances_parity_multi_source_timing_flags_and_cuts(tmp_path):
    from podcast_mcp.edits.transcript_search import combined_transcript_dict
    from podcast_mcp.models import SourceRecording
    from podcast_mcp.models.clip_timing import ClipTiming, QuietSpan, TimingStep
    from transcript_word_helpers import map_seated as map_transcript_utterances_to_timeline

    p = EpisodeProject.create("parity", str(tmp_path))
    raw_dir = tmp_path / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    (raw_dir / "host.wav").write_bytes(b"a")
    (raw_dir / "take2.wav").write_bytes(b"b")
    (raw_dir / "bleed.wav").write_bytes(b"c")
    p.sources = [SourceRecording(id="take2", path="raw/take2.wav", duration_sec=6.0)]
    p.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            role=TrackRole.DIALOGUE,
            speaker="Host",
            media=MediaAsset(path="raw/host.wav", duration_sec=12.0),
        ),
        Track(
            id="bleed",
            label="Bleed",
            role=TrackRole.DIALOGUE,
            speaker="Bleed",
            media=MediaAsset(path="raw/bleed.wav", duration_sec=10.0),
        ),
    ]
    # Clip with virtual timing step (removes [2.0, 4.0) from source), partial coverage, and second take.
    p.timeline.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=8.0,
            timeline_start=0.0,
            timing=ClipTiming(
                steps=[TimingStep(at=2.0, delta_sec=-2.0, quiet=QuietSpan(start_s=2.0, end_s=4.0))]
            ),
        ),
        Clip(
            id="c2",
            track_id="host",
            source_id="take2",
            source_start=0.0,
            source_end=4.0,
            timeline_start=10.0,
        ),
        Clip(
            id="b1",
            track_id="bleed",
            source_start=0.0,
            source_end=6.0,
            timeline_start=0.0,
        ),
    ]
    p.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="lead", start=0.0, end=0.2, suppressed=True),
                TranscriptWord(text="one", start=0.3, end=0.6, audibility_locked=True),
                TranscriptWord(text="skip", start=0.7, end=1.0, ignored=True),
                TranscriptWord(text="two", start=1.1, end=1.5),
                # Cut away inside virtual timing skip [2.0, 4.0)
                TranscriptWord(text="cut", start=2.5, end=3.2),
                # Surviving after timing step
                TranscriptWord(text="after", start=5.0, end=5.4),
                # Past clip end (cut away)
                TranscriptWord(text="gone", start=9.0, end=9.5),
            ],
        ),
        Transcript(
            track_id="host",
            source_id="take2",
            words=[TranscriptWord(text="second", start=1.0, end=1.5)],
        ),
        Transcript(
            track_id="bleed",
            words=[TranscriptWord(text="echo", start=1.0, end=1.4, suppressed=True)],
        ),
    ]

    for include_words in (False, True):
        mapped = map_transcript_utterances_to_timeline(
            p, combined_transcript_dict(p), include_words=include_words
        )
        assert mapped is not None
        by_text = {u["text"]: u for u in mapped["utterances"]}
        u_main = by_text["one skip two"]
        assert u_main["edge_suppressed_word_indices"] == [0]
        assert u_main["ignored_word_indices"] == [2]
        assert u_main["locked_word_indices"] == [1]
        assert u_main["text_without_ignored"] == "one two"
        assert u_main["mappable"] is True
        assert by_text["cut"]["mappable"] is False
        assert by_text["cut"]["timeline_start"] is None
        assert by_text["after"]["mappable"] is True
        assert by_text["after"]["timeline_start"] == 3.0
        assert by_text["gone"]["mappable"] is False
        assert by_text["second"]["mappable"] is True
        assert by_text["second"]["timeline_start"] == 11.0
        assert by_text["echo"]["suppressed_only"] is True
        if include_words:
            assert [w["text"] for w in u_main["words"]] == ["lead", "one", "skip", "two"]

    # In-place word edit invalidates both combined cache and TrackWordSummary memo.
    p.transcripts[0].words[2].ignored = False
    mapped_after = map_transcript_utterances_to_timeline(
        p, combined_transcript_dict(p), include_words=False
    )
    assert mapped_after is not None
    u_after = next(u for u in mapped_after["utterances"] if u["text"] == "one skip two")
    assert "ignored_word_indices" not in u_after
    assert "text_without_ignored" not in u_after


def _spoken(text: str) -> EpisodeProject:
    p = _minimal()
    p.transcripts = [
        Transcript(track_id="host", words=[TranscriptWord(text=text, start=0.0, end=0.4)])
    ]
    return p


def test_the_merged_rows_do_not_keep_a_replaced_project_in_memory() -> None:
    project = _spoken("hello")
    rows = combined_transcript_rows(project)
    assert combined_transcript_rows(project) is rows
    transcript = weakref.ref(project.transcripts[0])
    del project
    gc.collect()
    assert transcript() is None


def test_merged_rows_of_a_transcript_that_is_gone_are_not_served() -> None:
    project, gone = _spoken("hello"), _spoken("stale")
    rows = combined_transcript_rows(project)
    (key,) = _MERGED_ROWS_CACHE
    # An id is free for the next transcript once its own is gone.
    stale = _MergedRows(combined_transcript_rows(gone), (weakref.ref(gone.transcripts[0]),))
    _MERGED_ROWS_CACHE.put(key, stale)
    assert combined_transcript_rows(project) == rows
    assert [row[-1] for row in rows] == ["hello"]


def test_row_base_ordinals_monotonic_fast_path_matches_interval_index() -> None:
    from podcast_mcp.engines.utterance_runs import build_track_word_summary, row_base_ordinals

    monotonic_with_zero = [
        TranscriptWord(text="z0", start=0.0, end=0.0),
        TranscriptWord(text="a", start=0.0, end=0.5),
        TranscriptWord(text="b", start=0.6, end=1.0),
        TranscriptWord(text="z_mid", start=1.0, end=1.0),
        TranscriptWord(text="z_mid2", start=1.0, end=1.0),
        TranscriptWord(text="c", start=1.2, end=1.8),
        TranscriptWord(text="z_end", start=2.0, end=2.0),
    ]
    summary = build_track_word_summary(monotonic_with_zero)
    assert summary.is_monotonic is True
    assert summary.has_zero_width is True

    windows = [
        (0.0, 0.0),
        (0.0, 0.5),
        (0.0, 1.0),
        (0.5, 1.0),
        (0.9995, 1.0),
        (1.0, 1.001),
        (1.0, 2.0),
        (1.0, 2.001),
        (1.5, 1.5),
        (2.0, 2.5),
    ]
    for lo, hi in windows:
        fast = row_base_ordinals(
            monotonic_with_zero, summary.raw_intervals, lo, hi, summary=summary
        )
        slow = row_base_ordinals(monotonic_with_zero, summary.raw_intervals, lo, hi)
        assert fast == slow, (lo, hi)

    # Unsorted / overlapping ends and negative-width words disable fast-path and match fallback.
    unsorted_ends = [
        TranscriptWord(text="outer", start=0.0, end=3.0),
        TranscriptWord(text="inner", start=0.5, end=1.0),
    ]
    s_unsorted = build_track_word_summary(unsorted_ends)
    assert s_unsorted.is_monotonic is False
    assert row_base_ordinals(
        unsorted_ends, s_unsorted.raw_intervals, 0.2, 2.5, summary=s_unsorted
    ) == row_base_ordinals(unsorted_ends, s_unsorted.raw_intervals, 0.2, 2.5)

    negative_width = [
        TranscriptWord(text="bad", start=1.0, end=0.5),
        TranscriptWord(text="ok", start=1.5, end=2.0),
    ]
    s_neg = build_track_word_summary(negative_width)
    assert s_neg.is_monotonic is False
    assert row_base_ordinals(
        negative_width, s_neg.raw_intervals, 0.5, 2.0, summary=s_neg
    ) == row_base_ordinals(negative_width, s_neg.raw_intervals, 0.5, 2.0)

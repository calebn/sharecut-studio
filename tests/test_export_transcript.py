from __future__ import annotations

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.export.transcript import (
    CaptionLimits,
    combined_transcript_markdown,
    resolve_caption_limits,
    utterances_to_srt,
    utterances_to_vtt,
)
from podcast_mcp.models import (
    Clip,
    CombinedTranscript,
    CombinedUtterance,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    Track,
    Transcript,
    TranscriptWord,
)


def _project_with_combined() -> EpisodeProject:
    project = EpisodeProject.create("export-test", "/tmp/ws")
    project.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(
                track_id="host",
                speaker="Host",
                start=0.0,
                end=1.5,
                text="Hello world",
            ),
            CombinedUtterance(
                track_id="guest",
                speaker="Guest",
                start=2.0,
                end=4.25,
                text="Thanks for listening",
            ),
        ]
    )
    return project


def test_combined_transcript_markdown():
    md = combined_transcript_markdown(_project_with_combined(), defaults=load_defaults())
    assert "# export-test" in md
    assert "**Host** [0:00]: Hello world" in md
    assert "**Guest** [0:02]: Thanks for listening" in md


def _project_with_words() -> EpisodeProject:
    """Two short (unsplit) word-timed utterances, on the timeline clock's caption path."""
    project = EpisodeProject.create("export-test", "/tmp/ws")
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="Hello", start=0.0, end=0.7),
                TranscriptWord(text="world", start=0.8, end=1.5),
            ],
        ),
        Transcript(
            track_id="guest",
            words=[
                TranscriptWord(text="Thanks", start=2.0, end=2.5),
                TranscriptWord(text="for", start=2.6, end=2.8),
                TranscriptWord(text="listening", start=2.9, end=4.25),
            ],
        ),
    ]
    return project


def test_utterances_to_srt():
    srt = utterances_to_srt(_project_with_words())
    assert "00:00:00,000 --> 00:00:01,500" in srt
    assert "Hello world" in srt
    assert "00:00:02,000 --> 00:00:04,250" in srt


def test_utterances_to_vtt():
    vtt = utterances_to_vtt(_project_with_words())
    assert vtt.startswith("WEBVTT")
    assert "00:00:00.000 --> 00:00:01.500" in vtt
    assert "Thanks for listening" in vtt


def test_captions_map_words_only_through_their_take_placements() -> None:
    project = EpisodeProject.create("two-takes", "/tmp/ws")
    project.tracks = [
        Track(id="host", label="Host", media=MediaAsset(path="raw/host.wav", duration_sec=20.0))
    ]
    project.sources = [
        SourceRecording(id="A", path="raw/a.wav"),
        SourceRecording(id="B", path="raw/b.wav"),
    ]
    project.clips = [
        Clip(
            id="take-a",
            track_id="host",
            source_id="A",
            source_start=0,
            source_end=10,
            timeline_start=0,
        ),
        Clip(
            id="take-b",
            track_id="host",
            source_id="B",
            source_start=0,
            source_end=10,
            timeline_start=10,
        ),
    ]
    project.transcripts = [
        Transcript(
            track_id="host", source_id="A", words=[TranscriptWord(text="Alpha", start=1, end=2)]
        ),
        Transcript(
            track_id="host", source_id="B", words=[TranscriptWord(text="Beta", start=1, end=2)]
        ),
    ]

    srt = utterances_to_srt(project, limits=CaptionLimits(min_duration_sec=0.1))
    assert "00:00:01,000 --> 00:00:02,000\nAlpha" in srt
    assert "00:00:11,000 --> 00:00:12,000\nBeta" in srt
    assert "00:00:01,000 --> 00:00:02,000\nBeta" not in srt


def _compressed_project(tmp_path) -> EpisodeProject:
    """Source 0-60 kept, 60-90 cut, 90-200 kept (30s removed at 60s)."""
    project = EpisodeProject.create("compressed", str(tmp_path))
    project.timeline.tracks = [
        Track(id="host", label="Host", media=MediaAsset(path="raw/host.wav", duration_sec=200.0))
    ]
    project.timeline.clips = [
        Clip(id="c1", track_id="host", source_start=0.0, source_end=60.0, timeline_start=0.0),
        Clip(id="c2", track_id="host", source_start=90.0, source_end=200.0, timeline_start=60.0),
    ]
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[
                TranscriptWord(text="early", start=10.0, end=12.0),
                TranscriptWord(text="cut", start=70.0, end=72.5),
                TranscriptWord(text="away", start=72.6, end=75.0),
                TranscriptWord(text="later", start=100.0, end=102.0),
            ],
        )
    ]
    return project


def test_srt_uses_timeline_clock_and_drops_cut_utterances(tmp_path):
    srt = utterances_to_srt(_compressed_project(tmp_path))
    # "later" at source 100 must map to timeline 70, not 100.
    assert "00:00:10,000 --> 00:00:12,000" in srt
    assert "00:01:10,000 --> 00:01:12,000" in srt
    assert "later" in srt
    # The utterance entirely inside the removed 60-90s region is dropped.
    assert "cut away" not in srt
    assert "00:01:40" not in srt


def _timed_words(
    tokens: list[str], *, word_dur: float = 0.28, gap: float = 0.07
) -> list[TranscriptWord]:
    words = []
    t = 0.0
    for tok in tokens:
        words.append(TranscriptWord(text=tok, start=round(t, 2), end=round(t + word_dur, 2)))
        t = round(t + word_dur + gap, 2)
    return words


def test_resolve_caption_limits_defaults_and_overrides():
    assert resolve_caption_limits({}) == CaptionLimits(
        max_duration_sec=7.0,
        max_chars_per_line=42,
        max_lines=2,
        min_duration_sec=1.0,
        merge_max_gap_sec=1.5,
    )
    assert resolve_caption_limits(
        {
            "captions": {
                "max_duration_sec": 5.0,
                "max_chars_per_line": 30,
                "max_lines": 1,
                "min_duration_sec": 0.5,
                "merge_max_gap_sec": 2.0,
            }
        }
    ) == CaptionLimits(
        max_duration_sec=5.0,
        max_chars_per_line=30,
        max_lines=1,
        min_duration_sec=0.5,
        merge_max_gap_sec=2.0,
    )


def test_caption_limits_rejects_non_positive_max_duration_sec():
    with pytest.raises(ValueError, match="max_duration_sec"):
        CaptionLimits(max_duration_sec=0.0)
    with pytest.raises(ValueError, match="max_duration_sec"):
        resolve_caption_limits({"captions": {"max_duration_sec": -1.0}})


def test_caption_limits_rejects_max_lines_below_one():
    with pytest.raises(ValueError, match="max_lines"):
        CaptionLimits(max_lines=0)
    with pytest.raises(ValueError, match="max_lines"):
        resolve_caption_limits({"captions": {"max_lines": 0}})


def test_long_utterance_splits_at_sentence_boundary_over_duration_cap():
    """One long run (~8.4s) exceeds the 7s default cap; it splits at the sentence period
    rather than at an arbitrary word count, even though duration alone would allow ~20
    words per cue before overflowing (#770)."""
    tokens = [
        "ana",
        "bob",
        "cid",
        "dan",
        "eve",
        "fay",
        "gus",
        "hal",
        "ivy",
        "jon",
        "ken",
        "lea.",
        "mia",
        "nat",
        "oli",
        "pat",
        "quo",
        "ron",
        "sam",
        "tia",
        "uma",
        "van",
        "wes",
        "xen.",
    ]
    project = EpisodeProject.create("long-utterance", "/tmp/ws")
    project.transcripts = [Transcript(track_id="host", words=_timed_words(tokens))]

    srt = utterances_to_srt(project)
    assert srt == (
        "1\n"
        "00:00:00,000 --> 00:00:04,129\n"
        "ana bob cid dan eve fay gus hal ivy jon\n"
        "ken lea.\n"
        "\n"
        "2\n"
        "00:00:04,200 --> 00:00:08,330\n"
        "mia nat oli pat quo ron sam tia uma van\n"
        "wes xen.\n"
    )
    for block in srt.split("\n\n"):
        lines = block.splitlines()[2:]
        assert len(lines) <= 2
        assert all(len(line) <= 42 for line in lines)


def test_long_utterance_respects_custom_limits():
    tokens = [
        "ana",
        "bob",
        "cid",
        "dan",
        "eve",
        "fay",
        "gus",
        "hal",
        "ivy",
        "jon",
        "ken",
        "lea.",
        "mia",
        "nat",
        "oli",
        "pat",
        "quo",
        "ron",
        "sam",
        "tia",
        "uma",
        "van",
        "wes",
        "xen.",
    ]
    project = EpisodeProject.create("long-utterance", "/tmp/ws")
    project.transcripts = [Transcript(track_id="host", words=_timed_words(tokens))]

    srt = utterances_to_srt(
        project, limits=CaptionLimits(max_duration_sec=100.0, max_chars_per_line=10, max_lines=1)
    )
    for block in srt.split("\n\n"):
        lines = block.splitlines()[2:]
        assert len(lines) <= 1
        assert all(len(line) <= 10 for line in lines)


def test_single_word_longer_than_line_limit_is_not_split():
    words = [
        TranscriptWord(text="Short", start=0.0, end=0.3),
        TranscriptWord(text="pneumonoultramicroscopicsilicovolcanoconiosis", start=0.4, end=2.0),
        TranscriptWord(text="word.", start=2.1, end=2.4),
    ]
    project = EpisodeProject.create("long-word", "/tmp/ws")
    project.transcripts = [Transcript(track_id="host", words=words)]

    srt = utterances_to_srt(project)
    # The long word appears intact, whole, on its own cue.
    assert "pneumonoultramicroscopicsilicovolcanoconiosis" in srt
    assert "pneumonoultramicroscopicsilicovolcanoconiosis\n" in srt
    blocks = [b for b in srt.split("\n\n") if b.strip()]
    assert len(blocks) == 3
    assert blocks[1].splitlines()[2] == "pneumonoultramicroscopicsilicovolcanoconiosis"


def test_suppressed_words_are_skipped():
    words = [
        TranscriptWord(text="keep", start=0.0, end=0.3),
        TranscriptWord(text="dropped", start=0.4, end=0.7, suppressed=True),
        TranscriptWord(text="this", start=0.8, end=1.0),
    ]
    project = EpisodeProject.create("suppressed", "/tmp/ws")
    project.transcripts = [Transcript(track_id="host", words=words)]

    srt = utterances_to_srt(project)
    assert "dropped" not in srt
    assert "keep this" in srt
    # The suppressed word is skipped entirely (not just blanked): the surviving words
    # stay one run since only the gap between kept words counts.
    assert "00:00:00,000 --> 00:00:01,000" in srt


def test_phrase_punctuation_is_a_weaker_break_preference_than_sentence():
    """A comma break is only used when no sentence-ending break is available in the window."""
    tokens = ["wan,", "tuo,", "tre,", "forr,", "fivv,", "sixxx,", "sevvn,", "eighht."]
    project = EpisodeProject.create("phrase-break", "/tmp/ws")
    project.transcripts = [
        Transcript(
            track_id="host",
            words=_timed_words(tokens, word_dur=0.05, gap=0.02),
        )
    ]
    srt = utterances_to_srt(
        project, limits=CaptionLimits(max_duration_sec=100.0, max_chars_per_line=12, max_lines=1)
    )
    blocks = [b for b in srt.split("\n\n") if b.strip()]
    # Each 1-line/12-char cue breaks at the nearest comma or period, never mid-clause.
    for b in blocks:
        text = b.splitlines()[2]
        assert text.rstrip().endswith((",", "."))


def test_run_that_fits_whole_stays_one_cue_despite_internal_comma():
    """A run that fits the limits whole is not split at an internal comma (#770 follow-up:
    the splitter must only prefer a punctuation break when the remainder doesn't fit).

    ``min_duration_sec=0.5`` (below the cue's actual 0.9s) isolates this from the
    minimum on-screen time pass (#790), which is covered separately below.
    """
    words = [
        TranscriptWord(text="Yeah,", start=0.0, end=0.3),
        TranscriptWord(text="totally.", start=0.4, end=0.9),
    ]
    project = EpisodeProject.create("fits-whole", "/tmp/ws")
    project.transcripts = [Transcript(track_id="host", words=words)]

    srt = utterances_to_srt(project, limits=CaptionLimits(min_duration_sec=0.5))
    assert srt == "1\n00:00:00,000 --> 00:00:00,900\nYeah, totally.\n"


def test_sentence_break_beats_earlier_phrase_break():
    """When the remainder doesn't fit, a sentence-ending break is preferred over a
    comma break, even one that occurred earlier in the same growth window. The comma
    break after "Anyway," is skipped because it would strand a one-word lead cue
    (#790): the break only fires once it leaves at least two words behind it, so
    "Anyway," merges forward into "let's keep" instead of standing alone.

    ``min_duration_sec=0.5`` (below every cue's actual duration here, the shortest
    being 0.63s) isolates this from the minimum on-screen time pass (#790), covered
    separately below.
    """
    tokens = ["Well,", "that's", "true.", "Anyway,", "let's", "keep", "going", "more."]
    project = EpisodeProject.create("sentence-vs-phrase", "/tmp/ws")
    project.transcripts = [Transcript(track_id="host", words=_timed_words(tokens))]

    srt = utterances_to_srt(
        project,
        limits=CaptionLimits(
            max_duration_sec=100.0, max_chars_per_line=20, max_lines=1, min_duration_sec=0.5
        ),
    )
    assert srt == (
        "1\n"
        "00:00:00,000 --> 00:00:00,980\n"
        "Well, that's true.\n"
        "\n"
        "2\n"
        "00:00:01,050 --> 00:00:02,029\n"
        "Anyway, let's keep\n"
        "\n"
        "3\n"
        "00:00:02,100 --> 00:00:02,730\n"
        "going more.\n"
    )


def test_overlapping_speakers_give_start_ordered_cues():
    """Cues are ordered by start across tracks, even when a run splits into several
    cues that straddle another track's shorter, overlapping run (#770 follow-up).

    ``min_duration_sec=0.05`` (below every cue's actual duration here, the shortest
    being 0.1s) isolates this from the minimum on-screen time pass (#790), which
    would otherwise merge/extend these deliberately short cues.
    """
    host_words = [
        TranscriptWord(text="ana", start=0.0, end=0.3),
        TranscriptWord(text="bob", start=0.4, end=0.7),
        TranscriptWord(text="cid", start=0.8, end=1.1),
        TranscriptWord(text="dan", start=1.2, end=1.5),
    ]
    guest_words = [TranscriptWord(text="Yes?", start=0.9, end=1.0)]
    project = EpisodeProject.create("overlap", "/tmp/ws")
    project.transcripts = [
        Transcript(track_id="host", words=host_words),
        Transcript(track_id="guest", words=guest_words),
    ]

    srt = utterances_to_srt(
        project,
        limits=CaptionLimits(
            max_duration_sec=0.5, max_chars_per_line=42, max_lines=2, min_duration_sec=0.05
        ),
    )
    assert srt == (
        "1\n00:00:00,000 --> 00:00:00,300\nana\n"
        "\n"
        "2\n00:00:00,400 --> 00:00:00,700\nbob\n"
        "\n"
        "3\n00:00:00,800 --> 00:00:01,100\ncid\n"
        "\n"
        "4\n00:00:00,900 --> 00:00:01,000\nYes?\n"
        "\n"
        "5\n00:00:01,199 --> 00:00:01,500\ndan\n"
    )
    starts = [_srt_start_seconds(block) for block in srt.strip().split("\n\n") if block.strip()]
    assert starts == sorted(starts)


def test_short_cue_merges_into_nearest_same_track_neighbour():
    """A cue under ``min_duration_sec`` merges into a same-track neighbour from a
    different utterance run when the gap is small enough and the merge still fits
    every limit (#790), instead of surviving as its own sub-1s cue."""
    words = [
        TranscriptWord(text="Hi.", start=0.0, end=0.3),
        # A 0.9s gap starts a new utterance run (> UTTERANCE_GAP_SEC=0.8) but is still
        # inside the default merge_max_gap_sec=1.5.
        TranscriptWord(text="there.", start=1.2, end=1.5),
    ]
    project = EpisodeProject.create("merge-short", "/tmp/ws")
    project.transcripts = [Transcript(track_id="host", words=words)]

    srt = utterances_to_srt(project)
    assert srt == "1\n00:00:00,000 --> 00:00:01,500\nHi. there.\n"


def test_short_cue_holds_to_minimum_duration_capped_at_next_same_track_cue():
    """A cue still under ``min_duration_sec`` after the merge pass is held to that
    duration, capped at the next same-track cue's start rather than overlapping it
    (#790). ``merge_max_gap_sec=0.5`` disables the merge pass here (the 0.81s gap
    between the runs exceeds it) to isolate the hold/extend behaviour."""
    words = [
        TranscriptWord(text="Hi.", start=0.0, end=0.15),
        TranscriptWord(text="there.", start=0.96, end=1.26),
    ]
    project = EpisodeProject.create("hold-short", "/tmp/ws")
    project.transcripts = [Transcript(track_id="host", words=words)]

    srt = utterances_to_srt(project, limits=CaptionLimits(merge_max_gap_sec=0.5))
    assert srt == (
        "1\n00:00:00,000 --> 00:00:00,960\nHi.\n\n2\n00:00:00,960 --> 00:00:01,960\nthere.\n"
    )


def test_merge_skips_a_gap_another_track_speaks_in():
    """A same-track merge is skipped when another track has a cue that starts inside
    the gap being bridged (#816): a same-track merge must never cover a moment a
    different speaker is on screen for. Both now-unmerged host cues, plus the guest
    cue, get held instead: each capped at whichever track's next cue starts first, so
    the three end up back to back with no overlap.
    """
    host_words = [
        TranscriptWord(text="Hi.", start=0.0, end=0.3),
        TranscriptWord(text="there.", start=1.2, end=1.5),
    ]
    # "Wait." sits inside the [0.3, 1.2) gap the host cues would otherwise merge across.
    guest_words = [TranscriptWord(text="Wait.", start=0.6, end=0.9)]
    project = EpisodeProject.create("merge-guard", "/tmp/ws")
    project.transcripts = [
        Transcript(track_id="host", words=host_words),
        Transcript(track_id="guest", words=guest_words),
    ]

    srt = utterances_to_srt(project)
    assert srt == (
        "1\n00:00:00,000 --> 00:00:00,600\nHi.\n"
        "\n"
        "2\n00:00:00,600 --> 00:00:01,199\nWait.\n"
        "\n"
        "3\n00:00:01,199 --> 00:00:02,200\nthere.\n"
    )


def test_merge_skips_a_gap_another_track_only_partly_speaks_in():
    """The merge guard is word-level, not cue-level (#816): it must still skip the
    merge when the other cue's own *start* is before the gap, as long as one of its
    *words* lands inside it. A cue-start-only check would miss this: the guest cue
    here starts at 0.05s, well before the host gap opens at 0.3s, but its second word
    "now" (0.5-0.65s) lies wholly inside that gap. Weakening the guard to check only
    other cues' starts makes the host cues merge into one "Hi. there." cue instead of
    the three below, so this pins the stricter, word-level check.
    """
    host_words = [
        TranscriptWord(text="Hi.", start=0.0, end=0.3),
        TranscriptWord(text="there.", start=1.2, end=1.5),
    ]
    guest_words = [
        TranscriptWord(text="Well", start=0.05, end=0.2),
        # Inside the host gap [0.3, 1.2), even though the guest cue itself starts
        # (0.05s) before the gap and would pass a cue-start-only check.
        TranscriptWord(text="now", start=0.5, end=0.65),
    ]
    project = EpisodeProject.create("merge-guard-word-level", "/tmp/ws")
    project.transcripts = [
        Transcript(track_id="host", words=host_words),
        Transcript(track_id="guest", words=guest_words),
    ]

    srt = utterances_to_srt(project)
    assert srt == (
        "1\n00:00:00,000 --> 00:00:01,000\nHi.\n"
        "\n"
        "2\n00:00:00,050 --> 00:00:01,050\nWell now\n"
        "\n"
        "3\n00:00:01,199 --> 00:00:02,200\nthere.\n"
    )


def test_hold_caps_at_next_cue_on_any_track():
    """A hold is capped at the next cue on ANY track that starts after this cue's own
    natural end, not just the next cue on the same track (#816): a lone short host cue
    does not grow far enough to swallow the guest cue that starts soon after it."""
    host_words = [TranscriptWord(text="Hi.", start=0.0, end=0.2)]
    guest_words = [TranscriptWord(text="Bye.", start=0.5, end=0.8)]
    project = EpisodeProject.create("hold-any-track", "/tmp/ws")
    project.transcripts = [
        Transcript(track_id="host", words=host_words),
        Transcript(track_id="guest", words=guest_words),
    ]

    srt = utterances_to_srt(project)
    assert srt == (
        "1\n00:00:00,000 --> 00:00:00,500\nHi.\n\n2\n00:00:00,500 --> 00:00:01,500\nBye.\n"
    )


def test_caption_limits_rejects_non_positive_min_duration_sec():
    with pytest.raises(ValueError, match="min_duration_sec"):
        CaptionLimits(min_duration_sec=0.0)
    with pytest.raises(ValueError, match="min_duration_sec"):
        resolve_caption_limits({"captions": {"min_duration_sec": -1.0}})


def test_caption_limits_rejects_min_duration_sec_above_max_duration_sec():
    """A yaml ``min_duration_sec`` above ``max_duration_sec`` would hold cues past the
    duration cap it's also supposed to respect (#816)."""
    with pytest.raises(ValueError, match="min_duration_sec"):
        CaptionLimits(max_duration_sec=7.0, min_duration_sec=9.0)
    with pytest.raises(ValueError, match="min_duration_sec"):
        resolve_caption_limits({"captions": {"max_duration_sec": 7.0, "min_duration_sec": 9.0}})


def test_caption_limits_rejects_negative_merge_max_gap_sec():
    with pytest.raises(ValueError, match="merge_max_gap_sec"):
        CaptionLimits(merge_max_gap_sec=-0.1)
    with pytest.raises(ValueError, match="merge_max_gap_sec"):
        resolve_caption_limits({"captions": {"merge_max_gap_sec": -0.1}})
    # 0 disables merging in practice but is itself a valid boundary value.
    CaptionLimits(merge_max_gap_sec=0.0)


def _srt_start_seconds(block: str) -> float:
    time_line = block.splitlines()[1]
    start = time_line.split(" --> ")[0]
    h, m, rest = start.split(":")
    s, ms = rest.split(",")
    return int(h) * 3600 + int(m) * 60 + int(s) + int(ms) / 1000


def test_the_last_caption_ends_with_the_show():
    """A short last word is held to the minimum time, but not past the end."""
    project = _project_with_words()
    project.transcripts[1].words = [TranscriptWord(text="Bye.", start=6.0, end=6.3)]
    project.clips = [
        Clip(id=tid, track_id=tid, source_start=0, source_end=6.4, timeline_start=0)
        for tid in ("host", "guest")
    ]
    srt = utterances_to_srt(project, limits=CaptionLimits(min_duration_sec=1.0))

    assert "00:00:06,000 --> 00:00:06,400" in srt

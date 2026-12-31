"""Differential parity and structural complexity guards for #7511 (transcript export perf)."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines.session_timeline import SessionTimeline, source_span_on_timeline
from podcast_mcp.engines.split_lanes import silent_spans, split_for_track
from podcast_mcp.engines.video_caption_text import columns
from podcast_mcp.export import heard_runs as heard_runs_mod
from podcast_mcp.export import transcript as transcript_mod
from podcast_mcp.export.heard_runs import HeardWord, MixSilences
from podcast_mcp.export.transcript import (
    READABLE_TRANSCRIPT_FORMAT,
    CaptionLimits,
    _Cue,
    _CueWord,
    _split_run_into_cues,
    captions_match,
    first_cue_sample,
    render_transcript_formats,
    utterances_to_srt,
    utterances_to_vtt,
)
from podcast_mcp.models import (
    Clip,
    ClipMuteRegion,
    EpisodeProject,
    MediaAsset,
    SpeakerSplit,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.util.intervals import intersect_intervals, merge_intervals, subtract_intervals
from podcast_mcp.util.sentences import CLAUSE_MARKS, CLOSERS, SENTENCE_MARKS
from podcast_mcp.util.word_spacing import HAN_AND_KANA, _no_space, spaces_before

_NAIVE_UNSPACED_RE = re.compile(f"[{HAN_AND_KANA}\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff]")


def _naive_columns(text: str) -> int:
    return sum(
        2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1
        for char in text
        if unicodedata.category(char) not in {"Mn", "Me"}
    )


def _naive_spaces_before(texts: Sequence[str]) -> list[str]:
    joints = ("" if _no_space(before, after) else " " for before, after in pairwise(texts))
    return ["", *joints][: len(texts)]


def _naive_spaced(texts: Sequence[str]) -> str:
    if not any(_NAIVE_UNSPACED_RE.search(t) is not None and not t.isascii() for t in texts):
        return " ".join(texts)
    return "".join(f"{s}{t}" for s, t in zip(_naive_spaces_before(texts), texts, strict=True))


def _naive_wrap_cue_lines(texts: list[str], limits: CaptionLimits) -> list[str] | None:
    lines: list[str] = []
    current = ""
    for space, text in zip(_naive_spaces_before(texts), texts, strict=True):
        candidate = f"{current}{space}{text}" if current else text
        if current and _naive_columns(candidate) > limits.max_chars_per_line:
            lines.append(current)
            current = text
        else:
            current = candidate
    if current:
        lines.append(current)
    if len(lines) > limits.max_lines or any(
        _naive_columns(line) > limits.max_chars_per_line for line in lines
    ):
        return None
    return lines


def _naive_cue_fits(candidate: list[_CueWord], limits: CaptionLimits) -> bool:
    if len(candidate) == 1:
        return True
    if candidate[-1].end - candidate[0].start > limits.max_duration_sec:
        return False
    return _naive_wrap_cue_lines([w.text for w in candidate], limits) is not None


def _naive_split_run_into_cues(
    words: list[_CueWord], limits: CaptionLimits, track_id: str = ""
) -> list[_Cue]:
    cues: list[_Cue] = []
    i, total = 0, len(words)
    while i < total:
        last_good = i + 1
        sentence_break: int | None = None
        phrase_break: int | None = None
        j = i + 1
        truncated = False
        while j <= total:
            candidate = words[i:j]
            if not _naive_cue_fits(candidate, limits):
                truncated = True
                break
            last_good = j
            if j < total and j - i >= 2:
                last_text = candidate[-1].text.rstrip(CLOSERS)
                if last_text.endswith(SENTENCE_MARKS):
                    sentence_break = j
                elif last_text.endswith(CLAUSE_MARKS):
                    phrase_break = j
            j += 1
        end = (sentence_break or phrase_break or last_good) if truncated else last_good
        chunk = words[i:end]
        lines = _naive_wrap_cue_lines([w.text for w in chunk], limits) or [
            _naive_spaced([w.text for w in chunk])
        ]
        cues.append(
            _Cue(
                text="\n".join(lines),
                start=chunk[0].start,
                end=chunk[-1].end,
                track_id=track_id,
                words=tuple(chunk),
            )
        )
        i = end
    return cues


def _naive_covers(timeline: SessionTimeline, track_id: str, word: HeardWord) -> bool:
    if word.word.ignored:
        return True
    project = timeline.project
    muted_tracks = {track.id for track in project.tracks if track.muted}
    always = not timeline.lane_clips(track_id) and track_id in muted_tracks
    if always:
        return True
    muted: list[tuple[float, float]] = []
    audible: list[tuple[float, float]] = []
    for clip in timeline.lane_clips(track_id):
        played = source_span_on_timeline(clip, clip.source_start, clip.source_end)
        mutes = (
            played
            if clip.track_id in muted_tracks
            else [
                span
                for start, end in silent_spans(clip)
                for span in source_span_on_timeline(clip, start, end)
            ]
        )
        muted.extend(intersect_intervals(played, mutes))
        audible.extend(subtract_intervals(played, mutes))
    split = split_for_track(project, track_id)
    if split is not None and split.crosstalk_lane not in (None, track_id):
        for clip in timeline.lane_clips(split.crosstalk_lane):
            played = source_span_on_timeline(clip, clip.source_start, clip.source_end)
            mutes = (
                played
                if clip.track_id in muted_tracks
                else [
                    span
                    for start, end in silent_spans(clip)
                    for span in source_span_on_timeline(clip, start, end)
                ]
            )
            audible.extend(subtract_intervals(played, mutes))
    silent_ivs = subtract_intervals(merge_intervals(muted), audible)
    played_ivs = merge_intervals(muted + audible)
    if word.end <= word.start:
        return False
    s_tot = sum(max(0.0, min(word.end, b) - max(word.start, a)) for a, b in silent_ivs)
    p_tot = sum(max(0.0, min(word.end, b) - max(word.start, a)) for a, b in played_ivs)
    return s_tot * 2 > p_tot


@pytest.mark.parametrize(
    "sample",
    [
        "",
        "hello world!",
        "".join(chr(code) for code in range(128)),
        "cafe\u0301",
        "e\u0301\u0302",
        "\u0301",
        "今天我们用iPhone",
        "你好\uff0c\u300d",
        "ที่",
        "วันนี้เราคุยกัน",
        "MWmw@\u2014",
        "mixed今天cafe\u0301ที่!",
    ],
)
def test_columns_matches_naive_across_scripts_and_ascii(sample: str) -> None:
    assert columns(sample) == _naive_columns(sample)


@pytest.mark.parametrize(
    "texts",
    [
        [],
        [""],
        ["word"],
        ["今天"],
        ["ที่"],
        ["Hello", "world!"],
        ["a", "", "b"],
        ["今天", "我们", "用", "iPhone", "来", "谈谈"],
        ["「今天", "我们\u300d", "你好\uff0c", "世界"],
        ["วันนี้", "เรา", "คุย", "กัน"],
        ["hello", "วันนี้", "world", "今天", "test"],
        ["《기생충》", "《올드보이》"],
        ["《活着》", "《霸王别姬》"],
        ["cafe\u0301", "noir"],
        ["\u0301", "a", "今天"],
        ["a", "", "今天"],
        ["今天", "", "我们"],
    ],
)
def test_spaces_before_matches_naive(texts: list[str]) -> None:
    assert spaces_before(texts) == _naive_spaces_before(texts)


@pytest.mark.parametrize(
    ("tokens", "limits"),
    [
        # 1-word vs 2-word lead punctuation breaks
        (
            [
                "Anyway,",
                "this",
                "sentence",
                "continues",
                "past",
                "the",
                "character",
                "limit",
                "easily.",
            ],
            CaptionLimits(max_chars_per_line=20, max_lines=2, max_duration_sec=10.0),
        ),
        (
            [
                "So",
                "anyway,",
                "this",
                "sentence",
                "continues",
                "past",
                "the",
                "character",
                "limit.",
            ],
            CaptionLimits(max_chars_per_line=20, max_lines=2, max_duration_sec=10.0),
        ),
        # Closing punctuation after marks
        (
            [
                "「你好\uff0c」",
                "这是",
                "第一句话\u3002\u300d",
                "然后",
                "继续",
                "说下去",
                "很多字",
                "直到",
                "换行",
            ],
            CaptionLimits(max_chars_per_line=10, max_lines=2, max_duration_sec=10.0),
        ),
        # Combining accents right on line boundary
        (
            ["cafe\u0301", "noir", "e\u0301\u0302", "menu", "today,", "please", "read", "more."],
            CaptionLimits(max_chars_per_line=9, max_lines=2, max_duration_sec=10.0),
        ),
        # Overlong single words at start, middle, and end
        (
            ["supercalifragilistic", "ok", "antidisestablishmentarianism", "fin"],
            CaptionLimits(max_chars_per_line=10, max_lines=2, max_duration_sec=10.0),
        ),
        # max_lines=1
        (
            ["one", "two", "three,", "four", "five", "six.", "seven", "eight"],
            CaptionLimits(max_chars_per_line=12, max_lines=1, max_duration_sec=10.0),
        ),
        # Thai combining marks and unspaced words
        (
            ["วันนี้", "เรา", "คุย", "กัน", "ที่", "นี่", "เรื่อง", "พอดแคสต์", "ยาวมาก"],
            CaptionLimits(max_chars_per_line=10, max_lines=2, max_duration_sec=10.0),
        ),
        # Empty text tokens and combining-only tokens
        (
            ["alpha", "", "beta", "\u0301", "gamma", "delta", "epsilon"],
            CaptionLimits(max_chars_per_line=8, max_lines=2, max_duration_sec=10.0),
        ),
        # Tight max_duration_sec
        (
            ["a", "b,", "c", "d.", "e", "f", "g", "h"],
            CaptionLimits(max_chars_per_line=42, max_lines=2, max_duration_sec=1.1),
        ),
    ],
)
def test_split_run_into_cues_matches_naive_reference(
    tokens: list[str], limits: CaptionLimits
) -> None:
    words = [_CueWord(text=t, start=i * 0.4, end=i * 0.4 + 0.35) for i, t in enumerate(tokens)]
    actual = _split_run_into_cues(words, limits, track_id="host")
    expected = _naive_split_run_into_cues(words, limits, track_id="host")
    assert actual == expected


def _complex_multilingual_episode(root: Path) -> EpisodeProject:
    project = EpisodeProject.create("parity-ep", str(root))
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
            media=MediaAsset(path="raw/guest.wav", duration_sec=60.0),
        ),
        Track(
            id="muted_empty",
            label="MutedEmpty",
            role=TrackRole.DIALOGUE,
            speaker="MutedEmpty",
            muted=True,
            media=MediaAsset(path="raw/muted_empty.wav", duration_sec=60.0),
        ),
        Track(
            id="split_a",
            label="Ana",
            role=TrackRole.DIALOGUE,
            speaker="Ana",
            media=MediaAsset(path="raw/room.wav", duration_sec=60.0),
        ),
        Track(
            id="split_b",
            label="Ben",
            role=TrackRole.DIALOGUE,
            speaker="Ben",
            media=MediaAsset(path="raw/room.wav", duration_sec=60.0),
        ),
        Track(
            id="split_both",
            label="Both",
            role=TrackRole.DIALOGUE,
            speaker="Both",
            media=MediaAsset(path="raw/room.wav", duration_sec=60.0),
        ),
    ]
    project.clips = [
        Clip(
            id="c_host",
            track_id="host",
            source_start=0.0,
            source_end=40.0,
            timeline_start=0.0,
            mute_regions=[
                ClipMuteRegion(start_s=2.0, end_s=2.6),
                ClipMuteRegion(start_s=3.0, end_s=3.5, gain_db=-12.0),
            ],
        ),
        Clip(id="c_guest", track_id="guest", source_start=0.0, source_end=40.0, timeline_start=0.0),
        Clip(
            id="c_split_a",
            track_id="split_a",
            source_start=0.0,
            source_end=40.0,
            timeline_start=0.0,
            mute_regions=[ClipMuteRegion(start_s=10.0, end_s=12.0)],
        ),
        Clip(
            id="c_split_b",
            track_id="split_b",
            source_start=0.0,
            source_end=40.0,
            timeline_start=0.0,
            mute_regions=[ClipMuteRegion(start_s=0.0, end_s=40.0)],
        ),
        Clip(
            id="c_split_both",
            track_id="split_both",
            source_start=0.0,
            source_end=40.0,
            timeline_start=0.0,
            mute_regions=[
                ClipMuteRegion(start_s=0.0, end_s=10.0),
                ClipMuteRegion(start_s=12.0, end_s=40.0),
            ],
        ),
    ]
    project.editorial.speaker_splits = [
        SpeakerSplit(
            id="sp1",
            media_path="raw/room.wav",
            lanes=["split_a", "split_b"],
            crosstalk_mode="lane",
            crosstalk_lane="split_both",
            backend="test",
            method="cluster",
        )
    ]
    host_tokens = [
        "Anyway,",
        "cafe\u0301",
        "supercalifragilistic",
        "muted_token",
        "ignored_token",
        "lowered_still_heard",
        "今天",
        "我们",
        "「聊\uff0c」",
        "播客\u3002\u300d",
        "วันนี้",
        "เรา",
        "คุย",
        "ที่",
        "นี่",
    ]
    host_words = [
        TranscriptWord(
            text=tok,
            start=0.5 + idx * 0.45,
            end=0.85 + idx * 0.45,
            ignored=(tok == "ignored_token"),
        )
        for idx, tok in enumerate(host_tokens)
    ]
    # Place muted_token squarely inside [2.0, 2.6] and lowered_still_heard inside [3.0, 3.5]
    host_words[3] = TranscriptWord(text="muted_token", start=2.05, end=2.55)
    host_words[4] = TranscriptWord(text="ignored_token", start=2.65, end=2.9, ignored=True)
    host_words[5] = TranscriptWord(text="lowered_still_heard", start=3.05, end=3.45)

    project.transcripts = [
        Transcript(track_id="host", words=host_words),
        Transcript(
            track_id="guest",
            words=[
                TranscriptWord(text="Overlapping", start=1.5, end=1.9),
                TranscriptWord(text="remark.", start=2.0, end=2.4),
            ],
        ),
        Transcript(
            track_id="muted_empty",
            words=[TranscriptWord(text="secret_empty_lane", start=1.0, end=1.4)],
        ),
        Transcript(
            track_id="split_a",
            words=[
                TranscriptWord(text="crosstalk_ok", start=10.5, end=11.5),
                TranscriptWord(text="normal_ok", start=13.0, end=13.4),
            ],
        ),
    ]
    return project


def test_mix_silences_covers_matches_naive_across_all_edge_cases(tmp_path: Path) -> None:
    project = _complex_multilingual_episode(tmp_path)
    # Carried clip from muted_empty placed on guest lane
    project.tracks.append(
        Track(
            id="muted_src",
            label="MutedSrc",
            role=TrackRole.DIALOGUE,
            speaker="MutedSrc",
            muted=True,
            media=MediaAsset(path="raw/muted_src.wav", duration_sec=20.0),
        )
    )
    project.clips.append(
        Clip(
            id="c_carried_muted",
            track_id="muted_src",
            source_start=20.0,
            source_end=22.0,
            timeline_start=20.0,
        )
    )
    timeline = SessionTimeline(project, frozen=True)
    silences = MixSilences(timeline)

    probes = [
        ("host", HeardWord(TranscriptWord(text="ok", start=0.5, end=0.8), 0.5, 0.8)),
        ("host", HeardWord(TranscriptWord(text="m", start=2.1, end=2.5), 2.1, 2.5)),
        # Exact 50% boundary (silent * 2 == played -> False)
        ("host", HeardWord(TranscriptWord(text="tie", start=1.7, end=2.3), 1.7, 2.3)),
        ("host", HeardWord(TranscriptWord(text="low", start=3.1, end=3.4), 3.1, 3.4)),
        ("host", HeardWord(TranscriptWord(text="ign", start=0.5, end=0.8, ignored=True), 0.5, 0.8)),
        ("host", HeardWord(TranscriptWord(text="zero", start=2.2, end=2.2), 2.2, 2.2)),
        ("guest", HeardWord(TranscriptWord(text="g", start=1.5, end=1.9), 1.5, 1.9)),
        ("muted_empty", HeardWord(TranscriptWord(text="e", start=1.0, end=1.4), 1.0, 1.4)),
        ("split_a", HeardWord(TranscriptWord(text="x", start=10.5, end=11.5), 10.5, 11.5)),
        ("split_a", HeardWord(TranscriptWord(text="n", start=13.0, end=13.4), 13.0, 13.4)),
        ("muted_src", HeardWord(TranscriptWord(text="ms", start=20.5, end=21.5), 20.5, 21.5)),
    ]
    for track_id, word in probes:
        assert silences.covers(track_id, word) == _naive_covers(timeline, track_id, word), (
            track_id,
            word,
        )


def test_exports_end_to_end_parity_and_window_errors(tmp_path: Path) -> None:
    project = _complex_multilingual_episode(tmp_path)
    defaults = load_defaults()
    for limits in (
        CaptionLimits(max_chars_per_line=12, max_lines=1, max_duration_sec=5.0),
        CaptionLimits(max_chars_per_line=16, max_lines=2, max_duration_sec=4.0),
    ):
        rendered = render_transcript_formats(
            project,
            defaults,
            ["txt", "md", "srt", "vtt", READABLE_TRANSCRIPT_FORMAT],
            limits=limits,
        )
        assert rendered["srt"] == utterances_to_srt(project, limits=limits)
        assert rendered["vtt"] == utterances_to_vtt(project, limits=limits)
        assert captions_match(rendered["srt"], project)
        assert captions_match(rendered["vtt"], project)
        sample = first_cue_sample(project, limits=limits)
        assert sample is not None and sample.startswith("1 ")

        windowed = render_transcript_formats(
            project, defaults, ["txt", "md", "srt", "vtt"], limits=limits, window=(0.0, 12.0)
        )
        assert windowed["srt"] == utterances_to_srt(project, limits=limits, window=(0.0, 12.0))
        assert windowed["vtt"] == utterances_to_vtt(project, limits=limits, window=(0.0, 12.0))

    with pytest.raises(ValueError, match="reading copy"):
        render_transcript_formats(
            project, defaults, [READABLE_TRANSCRIPT_FORMAT], window=(0.0, 5.0)
        )


def test_render_transcript_formats_computes_shared_passes_once_and_lazily(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _complex_multilingual_episode(tmp_path)
    defaults = load_defaults()
    calls: dict[str, int] = {"utterances": 0, "cues": 0}
    orig_utt = transcript_mod.timeline_utterances
    orig_cues = transcript_mod._timeline_cues

    def counted_utt(*args: Any, **kwargs: Any) -> Any:
        calls["utterances"] += 1
        return orig_utt(*args, **kwargs)

    def counted_cues(*args: Any, **kwargs: Any) -> Any:
        calls["cues"] += 1
        return orig_cues(*args, **kwargs)

    monkeypatch.setattr(transcript_mod, "timeline_utterances", counted_utt)
    monkeypatch.setattr(transcript_mod, "_timeline_cues", counted_cues)

    render_transcript_formats(project, defaults, ["txt", "md", "srt", "vtt"])
    assert calls == {"utterances": 1, "cues": 1}

    calls["utterances"] = calls["cues"] = 0
    render_transcript_formats(project, defaults, ["txt", "md"])
    assert calls == {"utterances": 1, "cues": 0}

    calls["utterances"] = calls["cues"] = 0
    render_transcript_formats(project, defaults, ["srt", "vtt"])
    assert calls == {"utterances": 0, "cues": 1}

    calls["utterances"] = calls["cues"] = 0
    render_transcript_formats(project, defaults, [READABLE_TRANSCRIPT_FORMAT])
    assert calls == {"utterances": 0, "cues": 0}


def test_split_run_calls_render_cue_once_per_cue_without_re_wrapping(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    render_calls = 0
    wrap_calls = 0
    orig_render = transcript_mod._render_cue
    orig_wrap = transcript_mod._wrap_cue_lines

    def counted_render(*args: Any, **kwargs: Any) -> _Cue:
        nonlocal render_calls
        render_calls += 1
        return orig_render(*args, **kwargs)

    def counted_wrap(*args: Any, **kwargs: Any) -> list[str] | None:
        nonlocal wrap_calls
        wrap_calls += 1
        return orig_wrap(*args, **kwargs)

    monkeypatch.setattr(transcript_mod, "_render_cue", counted_render)
    monkeypatch.setattr(transcript_mod, "_wrap_cue_lines", counted_wrap)

    words = [_CueWord(text=f"word{i}", start=i * 0.1, end=i * 0.1 + 0.08) for i in range(400)]
    cues = _split_run_into_cues(words, CaptionLimits(), track_id="host")
    assert len(cues) > 10
    assert render_calls == len(cues)
    assert wrap_calls == len(cues)


def test_mix_silences_skips_interval_work_when_unmuted_and_short_circuits_played(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = EpisodeProject.create("unmuted", str(tmp_path))
    project.tracks = [
        Track(
            id="t0",
            label="T0",
            role=TrackRole.DIALOGUE,
            speaker="S0",
            media=MediaAsset(path="raw/t0.wav", duration_sec=60.0),
        ),
        Track(
            id="t1",
            label="T1",
            role=TrackRole.DIALOGUE,
            speaker="S1",
            media=MediaAsset(path="raw/t1.wav", duration_sec=60.0),
        ),
    ]
    project.clips = [
        Clip(id="c0", track_id="t0", source_start=0.0, source_end=60.0, timeline_start=0.0),
        Clip(
            id="c1",
            track_id="t1",
            source_start=0.0,
            source_end=60.0,
            timeline_start=0.0,
            mute_regions=[ClipMuteRegion(start_s=10.0, end_s=12.0)],
        ),
    ]
    timeline = SessionTimeline(project, frozen=True)
    silences = MixSilences(timeline)

    muted_calls = 0
    within_calls = 0
    orig_muted = heard_runs_mod._muted_and_audible
    orig_within = heard_runs_mod._Spans.within

    def counted_muted(*args: Any, **kwargs: Any) -> Any:
        nonlocal muted_calls
        muted_calls += 1
        return orig_muted(*args, **kwargs)

    def counted_within(self: Any, word: HeardWord) -> float:
        nonlocal within_calls
        within_calls += 1
        return orig_within(self, word)

    monkeypatch.setattr(heard_runs_mod, "_muted_and_audible", counted_muted)
    monkeypatch.setattr(heard_runs_mod._Spans, "within", counted_within)

    # Track t0 has no mutes or splits: zero interval builds and zero _Spans.within calls
    for idx in range(50):
        assert (
            silences.covers(
                "t0",
                HeardWord(
                    TranscriptWord(text="w", start=float(idx), end=idx + 0.5), float(idx), idx + 0.5
                ),
            )
            is False
        )
    assert muted_calls == 0
    assert within_calls == 0

    # Track t1 has one mute region [10, 12]: non-muted word calls _silent.within only (1 call, not 2!)
    assert (
        silences.covers("t1", HeardWord(TranscriptWord(text="a", start=1.0, end=1.5), 1.0, 1.5))
        is False
    )
    assert muted_calls == 1
    assert within_calls == 1
    # Muted word calls both _silent.within and _played.within (+2 calls)
    assert (
        silences.covers("t1", HeardWord(TranscriptWord(text="m", start=10.2, end=11.8), 10.2, 11.8))
        is True
    )
    assert within_calls == 3


def test_long_three_hour_four_track_export_structural_parity(tmp_path: Path) -> None:
    project = EpisodeProject.create("long3h", str(tmp_path))
    vocab = ("Hello", "everyone,", "welcome", "to", "the", "show.", "Let", "us", "begin", "now!")
    for t in range(4):
        project.tracks.append(
            Track(
                id=f"t{t}",
                label=f"T{t}",
                role=TrackRole.DIALOGUE,
                speaker=f"Speaker{t}",
                media=MediaAsset(path=f"raw/t{t}.wav", duration_sec=10800.0),
            )
        )
        for c in range(360):
            project.clips.append(
                Clip(
                    id=f"t{t}-c{c}",
                    track_id=f"t{t}",
                    source_start=c * 30.0,
                    source_end=c * 30.0 + 29.5,
                    timeline_start=c * 30.0,
                )
            )
        words = [
            TranscriptWord(
                text=vocab[k % len(vocab)],
                start=c * 30.0 + k * 0.4 + 0.5,
                end=c * 30.0 + k * 0.4 + 0.8,
            )
            for c in range(360)
            for k in range(20)
        ]
        project.transcripts.append(Transcript(track_id=f"t{t}", words=words))

    rendered = render_transcript_formats(project, load_defaults(), ["txt", "md", "srt", "vtt"])
    assert len(rendered) == 4
    assert rendered["srt"] and rendered["vtt"].startswith("WEBVTT")
    assert captions_match(rendered["srt"], project)
    assert captions_match(rendered["vtt"], project)

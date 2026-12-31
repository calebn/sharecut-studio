"""Differential parity and structural guards for #7516 (readable, caption-match and answer perf).

Each fast path is checked against a copy of the code it replaced, on the edge cases the fast
path has to leave alone.
"""

from __future__ import annotations

import random
import re
from bisect import bisect_right
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from itertools import chain, pairwise
from pathlib import Path
from typing import Any

import pytest

from podcast_mcp.clips import answers as answers_mod
from podcast_mcp.clips.answers import Answer, _recorded, _split_at_turns, answers
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines.mix_silences import HeardWord
from podcast_mcp.engines.utterance_runs import UTTERANCE_GAP_SEC
from podcast_mcp.export import caption_match as caption_match_mod
from podcast_mcp.export import transcript as transcript_mod
from podcast_mcp.export.caption_match import (
    FileCue,
    cue_slice_end,
    parse_captions,
    stamp_ms,
    time_ms,
)
from podcast_mcp.export.caption_neighbours import split_at_pauses
from podcast_mcp.export.heard_runs import heard_word_runs
from podcast_mcp.export.readable_transcript import (
    ReadableEntry,
    readable_turns,
)
from podcast_mcp.export.transcript import (
    READABLE_TRANSCRIPT_FORMAT,
    CaptionLimits,
    _format_srt_time,
    captions_match,
    readable_transcript_entries,
    render_readable_format,
    render_transcript_formats,
)
from podcast_mcp.models import (
    Clip,
    ClipMuteRegion,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
)
from podcast_mcp.models.clip_timing import ClipTiming, TimingStep
from podcast_mcp.util.sentences import CLOSERS, SENTENCE_MARKS
from podcast_mcp.util.word_spacing import is_unspaced, spaced, word_count

# --- references: the code the fast paths replaced ---------------------------------------------


def _ref_stamp_ms(stamp: str) -> int:
    clock, ms = re.split(r"[,.]", stamp)
    seconds = 0
    for part in clock.split(":"):
        seconds = seconds * 60 + int(part)
    return seconds * 1000 + int(ms)


def _ref_time_ms(sec: float) -> int:
    return _ref_stamp_ms(_format_srt_time(sec))


def _ref_cue_slice_end(
    words: Sequence[Any], used: Sequence[bool], first: int, cue: FileCue
) -> int | None:
    text, i = "", first
    while text != cue.text:
        if i >= len(words) or used[i] or not cue.text.startswith(text):
            return None
        text = spaced([text, words[i].text]) if text else words[i].text
        i += 1
    return i if _ref_time_ms(words[i - 1].end) <= cue.end_ms else None


_AFTER_SENTENCE = re.compile(
    "(?<=[\u3002\uff01\uff1f])(?=[^\u3002\uff01\uff1f\u300d\u300f\uff09\u201d\u2019])"
)


def _ref_turns(entries: Sequence[ReadableEntry]) -> list[tuple[str, float, tuple[str, ...]]]:
    turns: list[tuple[str, float, tuple[str, ...]]] = []
    for entry in sorted(entries, key=lambda item: item.start):
        text = re.sub(r"[ \t]+", " ", entry.text).strip()
        if not text:
            continue
        if turns and turns[-1][0] == entry.speaker:
            previous = turns[-1]
            turns[-1] = (previous[0], previous[1], (*previous[2], text))
        else:
            turns.append((entry.speaker, entry.start, (text,)))
    return turns


def _ref_paragraphs(fragments: tuple[str, ...]) -> tuple[str, ...]:
    paragraphs: list[str] = []
    current: list[str] = []
    length = 0

    def end_paragraph() -> None:
        nonlocal length
        paragraphs.append(spaced(current))
        current.clear()
        length = 0

    def append_text(text: str) -> None:
        nonlocal length
        for word in chain.from_iterable(map(_AFTER_SENTENCE.split, text.split())):
            current.append(word)
            length += max(1, word_count(word)) if is_unspaced(word) else 1
            if length >= 80 and word.rstrip(CLOSERS).endswith(SENTENCE_MARKS):
                end_paragraph()

    for fragment in fragments:
        parts = re.split(r"\n[ \t]*\n+", fragment)
        for index, part in enumerate(parts):
            append_text(part)
            if index < len(parts) - 1 and current:
                end_paragraph()
        if len(fragments) > 1 and length >= 160:
            end_paragraph()
    if current:
        end_paragraph()
    return tuple(paragraphs)


@dataclass(frozen=True)
class _OldSaid:
    run: Any
    heard: HeardWord
    turn: int

    @property
    def start(self) -> float:
        return self.heard.start

    @property
    def end(self) -> float:
        return self.heard.end


def _ref_answers(project: EpisodeProject) -> list[Answer]:
    begun = {(t.track_id, t.source_id): answers_mod._begun(t) for t in project.transcripts}
    lanes: dict[str, list[Any]] = {}
    for run, words in heard_word_runs(project):
        starts = begun[run.track_id, run.source_id]
        lanes.setdefault(run.track_id, []).extend(
            _OldSaid(run, heard, bisect_right(starts, heard.word.start))
            for heard in words
            if not answers_mod._torn(heard)
        )
    out: list[Answer] = []
    for track_id, lane in lanes.items():
        lane.sort(key=lambda said: said.start)
        for part in split_at_pauses(lane, UTTERANCE_GAP_SEC):
            for answer in _split_at_turns(part):
                out.append(
                    Answer(
                        track_id=track_id,
                        speaker=answer[0].run.speaker,
                        text=spaced([said.heard.word.text for said in answer]).strip(),
                        start=answer[0].start,
                        end=max(said.end for said in answer),
                        recorded=tuple(_recorded(answer)),
                    )
                )
    return out


# --- _time_ms / _stamp_ms ---------------------------------------------------------------------

_TRICKY_SECONDS = [
    0.0,
    0.0005,
    0.001,
    0.9999,
    0.999999,
    1.0,
    1.0005,
    59.9999,
    59.999999,
    60.0,
    61.001,
    3599.999,
    3600.0,
    3600.0004,
    3661.5005,
    3661.9999,
    7322.123456,
    35999.999,
    359999.9999,
    10799.99,
    2.675,
    1.1,
    0.1 + 0.2,
    -0.5,
    -1.25,
    -3600.5,
]


@pytest.mark.parametrize("sec", _TRICKY_SECONDS)
def test_time_ms_matches_the_stamp_it_stands_for(sec: float) -> None:
    assert time_ms(sec) == _ref_time_ms(sec)
    assert time_ms(sec) == stamp_ms(_format_srt_time(sec))


def test_time_ms_matches_the_stamp_over_many_seeded_floats() -> None:
    rng = random.Random(7516)
    for _ in range(20000):
        sec = rng.choice([rng.uniform(0, 12000), rng.randrange(0, 40000) / 1000, rng.random()])
        assert time_ms(sec) == _ref_time_ms(sec)


@pytest.mark.parametrize(
    "stamp",
    [
        "00:00:00,000",
        "00:00:01,500",
        "01:02:03,004",
        "123:59:59,999",
        "00:00.000",
        "12:34.567",
        "00:12:34.567",
        "1:02:03.040",
        "10:00:00.001",
    ],
)
def test_stamp_ms_reads_both_separators_and_clock_shapes(stamp: str) -> None:
    assert stamp_ms(stamp) == _ref_stamp_ms(stamp)


def test_stamp_ms_values() -> None:
    assert stamp_ms("01:02:03,004") == ((1 * 60 + 2) * 60 + 3) * 1000 + 4
    assert stamp_ms("12:34.567") == (12 * 60 + 34) * 1000 + 567
    assert stamp_ms("1:02:03.040") == stamp_ms("01:02:03,040")


# --- cue_slice_end --------------------------------------------------------------------------


@dataclass(frozen=True)
class _W:
    text: str
    start: float
    end: float


def _stream(texts: Sequence[str], step: float = 0.4) -> list[_W]:
    return [_W(t, i * step, i * step + 0.3) for i, t in enumerate(texts)]


_POOL = [
    "a",
    "bc",
    "d,",
    "",
    "Hello",
    "world.",
    "今天",
    "我们",
    "「聊\uff0c」",
    "播客。」",
    "วันนี้",
    "เรา",
    "คุย",
    "cafe\u0301",
    "《活着》",
    "《기생충》",
    "iPhone",
    "\u0301",
]


def _cue_for(words: Sequence[_W], first: int, count: int, end_pad: float) -> FileCue:
    chosen = words[first : first + count]
    text = spaced([w.text for w in chosen])
    return FileCue(
        start_ms=time_ms(words[first].start),
        end_ms=time_ms(chosen[-1].end + end_pad),
        text=text,
    )


def test_cue_slice_end_matches_reference_on_seeded_cues_of_every_script() -> None:
    rng = random.Random(4461)
    checked = hits = 0
    for _ in range(3000):
        texts = [rng.choice(_POOL) for _ in range(rng.randrange(1, 9))]
        words = _stream(texts)
        used = [rng.random() < 0.1 for _ in words]
        first = rng.randrange(len(words))
        count = rng.randrange(1, len(words) - first + 1)
        cue = _cue_for(words, first, count, rng.choice([0.0, 0.0, -0.2, 0.5]))
        if cue.text == "":
            continue  # captions_match rejects empty cues before matching
        if rng.random() < 0.25:  # a stale cue: one letter changed
            cue = FileCue(cue.start_ms, cue.end_ms, cue.text[:-1] + "!")
        start = rng.choice([first, first, max(0, first - 1)])
        expected = _ref_cue_slice_end(words, used, start, cue)
        assert cue_slice_end(words, used, start, cue) == expected, (texts, start, cue)
        checked += 1
        hits += expected is not None
    assert checked > 2000
    assert hits > 300


@pytest.mark.parametrize(
    ("texts", "text"),
    [
        (["Hello", "world."], "Hello world."),
        (["Hello", "world."], "Hello  world."),
        (["Hello", "world."], "Hello"),
        (["Hello", "world."], "Hello world. more"),
        (["a", "", "b"], "a  b"),
        (["a", ""], "a "),
        (["", "a"], "a"),
        (["今天", "我们"], "今天我们"),
        (["今天", "我们"], "今天 我们"),
        (["วันนี้", "เรา", "คุย"], "วันนี้เราคุย"),
        (["hello", "วันนี้", "world"], "hello วันนี้ world"),
        (["hello", "今天", "test"], "hello 今天 test"),
        (["《기생충》", "《올드보이》"], "《기생충》 《올드보이》"),
        (["《活着》", "《霸王别姬》"], "《活着》《霸王别姬》"),
    ],
)
def test_cue_slice_end_fixed_cases_match_reference(texts: list[str], text: str) -> None:
    words = _stream(texts)
    cue = FileCue(start_ms=0, end_ms=10_000, text=text)
    for used in ([False] * len(words), [True, *[False] * (len(words) - 1)]):
        assert cue_slice_end(words, used, 0, cue) == _ref_cue_slice_end(words, used, 0, cue)


def test_cue_slice_end_needs_the_last_word_to_end_inside_the_cue() -> None:
    words = _stream(["one", "two"])
    late = FileCue(start_ms=0, end_ms=time_ms(words[1].end) - 1, text="one two")
    on_time = FileCue(start_ms=0, end_ms=time_ms(words[1].end), text="one two")
    assert cue_slice_end(words, [False, False], 0, late) is None
    assert cue_slice_end(words, [False, False], 0, on_time) == 2


# --- captions_match -------------------------------------------------------------------------


def _track(track_id: str, *, muted: bool = False) -> Track:
    return Track(
        id=track_id,
        label=track_id.title(),
        role=TrackRole.DIALOGUE,
        speaker=track_id.title(),
        muted=muted,
        media=MediaAsset(path=f"raw/{track_id}.wav", duration_sec=600.0),
    )


def _words(tokens: Sequence[str], start: float = 0.5, step: float = 0.45) -> list[TranscriptWord]:
    return [
        TranscriptWord(text=tok, start=start + i * step, end=start + i * step + 0.35)
        for i, tok in enumerate(tokens)
    ]


def _project(
    root: Path,
    words: dict[str, list[TranscriptWord]],
    clips: list[Clip] | None = None,
    *,
    muted: Sequence[str] = (),
) -> EpisodeProject:
    project = EpisodeProject.create("perf7516", str(root))
    project.tracks = [_track(track_id, muted=track_id in muted) for track_id in words]
    project.clips = (
        clips
        if clips is not None
        else [
            Clip(
                id=f"c-{track_id}",
                track_id=track_id,
                source_start=0.0,
                source_end=300.0,
                timeline_start=0.0,
            )
            for track_id in words
        ]
    )
    project.transcripts = [Transcript(track_id=tid, words=ws) for tid, ws in words.items()]
    return project


_ENGLISH = [
    "Hello",
    "everyone,",
    "welcome",
    "to",
    "the",
    "show.",
    "Let",
    "us",
    "begin",
    "now!",
    "Thanks",
    "for",
    "coming,",
    "friends.",
]
_CJK = [
    "今天",
    "我们",
    "「聊\uff0c」",
    "播客。」",
    "你好",
    "世界",
    "这是",
    "第一句话。",
    "然后",
    "继续",
]
_THAI = ["วันนี้", "เรา", "คุย", "กัน", "ที่", "นี่", "เรื่อง", "พอดแคสต์", "ยาวมาก"]


def _multiscript_project(root: Path) -> EpisodeProject:
    return _project(
        root,
        {
            "host": _words(_ENGLISH),
            "guest": _words(_CJK, start=1.1, step=0.5),
            "third": _words(_THAI, start=1.3, step=0.5),
        },
    )


def _naive_matching(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(caption_match_mod, "cue_slice_end", _ref_cue_slice_end)


def test_captions_match_agrees_with_the_reference_on_multiscript_interleaved_cues(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _multiscript_project(tmp_path)
    for limits in (
        CaptionLimits(max_chars_per_line=12, max_lines=1, max_duration_sec=5.0),
        CaptionLimits(max_chars_per_line=20, max_lines=2, max_duration_sec=4.0),
        CaptionLimits(),
    ):
        files = render_transcript_formats(project, load_defaults(), ["srt", "vtt"], limits=limits)
        for body in files.values():
            assert captions_match(body, project) is True
            stale = body.replace("Hello", "Hullo", 1)
            fast = captions_match(stale, project)
            with monkeypatch.context() as naive:
                _naive_matching(naive)
                assert captions_match(stale, project) is fast is False
                assert captions_match(body, project) is True


def test_captions_match_rejects_a_changed_a_moved_and_a_dropped_cue(tmp_path: Path) -> None:
    project = _multiscript_project(tmp_path)
    srt = render_transcript_formats(project, load_defaults(), ["srt"])["srt"]
    assert captions_match(srt, project)
    blocks = srt.split("\n\n")
    assert len(blocks) >= 3
    assert not captions_match("\n\n".join(blocks[1:]), project)  # a cue is missing
    assert not captions_match(srt.replace("00:00:00,500", "00:00:00,600", 1), project)
    assert not captions_match(srt + "\n9\n00:00:00,500 --> 00:00:01,000\nHello\n", project)
    assert not captions_match("", project)


def test_captions_match_follows_retimed_clips_and_words_that_move(tmp_path: Path) -> None:
    clips = [
        Clip(
            id="c1",
            track_id="host",
            source_start=0.0,
            source_end=60.0,
            timeline_start=0.0,
            time_scale=1.25,
            timing=ClipTiming(steps=[TimingStep(at=1.0, delta_sec=2.0)]),
        )
    ]
    project = _project(tmp_path, {"host": _words(_ENGLISH)}, clips)
    srt = render_transcript_formats(project, load_defaults(), ["srt"])["srt"]
    assert captions_match(srt, project)
    project.transcripts[0].words[2] = (
        project.transcripts[0].words[2].model_copy(update={"text": "welcomes"})
    )
    assert not captions_match(srt, project)


def test_captions_match_survives_two_tracks_starting_in_one_millisecond(tmp_path: Path) -> None:
    project = _project(
        tmp_path,
        {"host": _words(["Same", "start", "here."]), "guest": _words(["Same", "start", "there."])},
    )
    srt = render_transcript_formats(project, load_defaults(), ["srt"])["srt"]
    assert captions_match(srt, project)
    assert not captions_match(srt.replace("there.", "here."), project)


def test_parse_captions_reads_the_cues_of_srt_and_vtt_bodies() -> None:
    cues = parse_captions(
        "1\n00:00:01,500 --> 00:00:02,250\nHello\nworld.\n\n"
        "2\n01:02:03,004 --> 01:02:04,000 align:start\nbye\n"
    )
    assert cues == [FileCue(1500, 2250, "Hello world."), FileCue(3_723_004, 3_724_000, "bye")]
    vtt = parse_captions("00:01.500 --> 00:02.250\nHello\n")
    assert vtt == [FileCue(1500, 2250, "Hello")]


# --- readable entries, turns and paragraphs ---------------------------------------------------


def _readable_scenarios(root: Path) -> dict[str, Callable[[], EpisodeProject]]:
    def linear() -> EpisodeProject:
        return _project(root, {"host": _words(_ENGLISH), "guest": _words(_CJK, start=9.0)})

    def scaled() -> EpisodeProject:
        project = linear()
        project.clips = [
            c.model_copy(update={"time_scale": 1.5, "source_end": 120.0}) for c in project.clips
        ]
        return project

    def retimed() -> EpisodeProject:
        project = linear()
        project.clips[0] = project.clips[0].model_copy(
            update={"timing": ClipTiming(steps=[TimingStep(at=2.0, delta_sec=6.0)])}
        )
        return project

    def zero_length() -> EpisodeProject:
        words = _words(_ENGLISH)
        words[1] = words[1].model_copy(update={"end": words[1].start})
        words[4] = words[4].model_copy(update={"end": words[4].start})
        project = _project(root, {"host": words})
        project.clips = [
            Clip(
                id="a",
                track_id="host",
                source_start=0.0,
                source_end=words[4].start,
                timeline_start=0,
            ),
            Clip(
                id="b",
                track_id="host",
                source_start=words[4].start,
                source_end=60.0,
                timeline_start=words[4].start,
            ),
        ]
        return project

    def inserted_gap() -> EpisodeProject:
        words = _words(_ENGLISH)
        project = _project(root, {"host": words})
        project.clips = [
            Clip(id="a", track_id="host", source_start=0.0, source_end=3.0, timeline_start=0.0),
            Clip(id="b", track_id="host", source_start=3.0, source_end=60.0, timeline_start=9.0),
        ]
        return project

    def moved_and_copied() -> EpisodeProject:
        words = _words(_ENGLISH)
        project = _project(root, {"host": words, "guest": _words(_CJK, start=2.0)})
        project.clips = [
            Clip(id="late", track_id="host", source_start=4.0, source_end=9.0, timeline_start=0.0),
            Clip(id="early", track_id="host", source_start=0.0, source_end=4.0, timeline_start=5.0),
            Clip(id="copy", track_id="host", source_start=2.0, source_end=5.0, timeline_start=20.0),
            Clip(id="g", track_id="guest", source_start=0.0, source_end=60.0, timeline_start=0.0),
        ]
        return project

    def muted() -> EpisodeProject:
        words = _words(_ENGLISH)
        words[3] = words[3].model_copy(update={"ignored": True})
        project = _project(
            root,
            {"host": words, "guest": _words(_CJK, start=2.0), "quiet": _words(_THAI)},
            muted=["quiet"],
        )
        project.clips[0] = project.clips[0].model_copy(
            update={"mute_regions": [ClipMuteRegion(start_s=1.5, end_s=2.4)]}
        )
        return project

    def unclipped() -> EpisodeProject:
        return _project(root, {"host": _words(_ENGLISH)}, [])

    def newlines_and_tabs() -> EpisodeProject:
        tokens = ["First\tpart.", "Second\n\nthird", "  fourth ", "x\n \n\ny.", "tabs\t\tend."]
        return _project(root, {"host": _words(tokens)})

    return {
        "linear": linear,
        "scaled": scaled,
        "retimed": retimed,
        "zero_length": zero_length,
        "inserted_gap": inserted_gap,
        "moved_and_copied": moved_and_copied,
        "muted": muted,
        "unclipped": unclipped,
        "newlines_and_tabs": newlines_and_tabs,
    }


_SCENARIOS = list(_readable_scenarios(Path(".")))


@pytest.mark.parametrize("name", _SCENARIOS)
def test_readable_entries_skip_silence_work_only_when_nothing_can_be_silent(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _readable_scenarios(tmp_path)[name]()
    fast = readable_transcript_entries(project)
    with monkeypatch.context() as always_check:
        always_check.setattr(transcript_mod, "some_words_are_silent", lambda _project: True)
        assert readable_transcript_entries(project) == fast
    text = render_readable_format(project)
    assert text == "" or text.startswith("perf7516\n")
    assert render_transcript_formats(project, load_defaults(), [READABLE_TRANSCRIPT_FORMAT]) == {
        READABLE_TRANSCRIPT_FORMAT: text
    }


def test_readable_entries_drop_muted_and_ignored_words(tmp_path: Path) -> None:
    project = _readable_scenarios(tmp_path)["muted"]()
    spoken = " ".join(entry.text for entry in readable_transcript_entries(project))
    assert _ENGLISH[3] not in spoken.split()
    assert _THAI[0] not in spoken


def test_readable_entries_build_no_heard_word_when_nothing_is_silent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    built = 0
    real = transcript_mod.HeardWord

    def counting(*args: Any) -> HeardWord:
        nonlocal built
        built += 1
        return real(*args)

    project = _readable_scenarios(tmp_path)["linear"]()
    monkeypatch.setattr(transcript_mod, "HeardWord", counting)
    assert readable_transcript_entries(project)
    assert built == 0
    project.tracks[0] = project.tracks[0].model_copy(update={"muted": True})
    readable_transcript_entries(project)
    assert built > 0


def _fuzz_texts(rng: random.Random) -> Iterator[str]:
    pieces = [
        "Hello",
        "world.",
        "Wait?",
        "ok,",
        '"quoted."',
        "\t",
        "  ",
        " ",
        "\n",
        "\n \n",
        "\n\n\n",
        "今天。",
        "我们",
        "播客\uff01",
        "你好\uff1f」",
        "วันนี้",
        "x" * 40,
    ]
    for _ in range(600):
        yield "".join(
            rng.choice(pieces) + rng.choice(["", " ", "  ", "\t"])
            for _ in range(rng.randrange(0, 60))
        )


def test_readable_turns_and_paragraphs_match_the_reference_on_fuzzed_text() -> None:
    rng = random.Random(7516)
    texts = list(_fuzz_texts(rng))
    for first, second in pairwise(texts):
        entries = [
            ReadableEntry("a", 2.0, first),
            ReadableEntry("a", 1.0, second),
            ReadableEntry("b", 3.0, first),
        ]
        turns = readable_turns(entries)
        expected = _ref_turns(entries)
        assert [(t.speaker, t.start, t.entries) for t in turns] == expected
        for turn, (_, _, fragments) in zip(turns, expected, strict=True):
            assert turn.paragraphs == _ref_paragraphs(fragments)


def test_readable_turns_leave_clean_text_alone_and_collapse_blanks() -> None:
    turns = readable_turns(
        [
            ReadableEntry("a", 0.0, "  plain text.  "),
            ReadableEntry("a", 1.0, "tab\tseparated   words"),
            ReadableEntry("a", 2.0, "   \t  "),
        ]
    )
    assert [t.entries for t in turns] == [("plain text.", "tab separated words")]


# --- answers ----------------------------------------------------------------------------------


def _answers_projects(root: Path) -> dict[str, EpisodeProject]:
    scenarios = _readable_scenarios(root)
    out = {
        name: scenarios[name]()
        for name in ("linear", "retimed", "inserted_gap", "moved_and_copied", "muted")
    }
    spoken = _project(root, {"host": _words(_ENGLISH), "guest": _words(_ENGLISH, start=40.0)})
    spoken.transcripts[0].words.extend(_words(["Later", "answer."], start=20.0))
    spoken.transcripts[0].archived_words = []
    out["split_turns"] = spoken
    return out


@pytest.mark.parametrize(
    "name", ["linear", "retimed", "inserted_gap", "moved_and_copied", "muted", "split_turns"]
)
def test_answers_match_the_reference_with_properties_for_start_and_end(
    name: str, tmp_path: Path
) -> None:
    project = _answers_projects(tmp_path)[name]
    produced = list(answers(project, defaults=load_defaults()))
    assert produced == _ref_answers(project)
    assert produced
    assert all(a.start <= a.end for a in produced)


def test_said_carries_the_heard_times_as_plain_fields() -> None:
    word = TranscriptWord(text="x", start=1.0, end=2.0)
    no_run: Any = None
    said = answers_mod._Said(no_run, HeardWord(word, 3.0, 4.0), 0, 3.0, 4.0)
    assert (said.start, said.end) == (3.0, 4.0)
    assert not hasattr(said, "__dict__")


# --- 3 h x 4 tracks ---------------------------------------------------------------------------


def test_three_hour_four_track_parity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    project = EpisodeProject.create("long3h", str(tmp_path))
    vocab = ("Hello", "everyone,", "welcome", "to", "the", "show.", "Let", "us", "begin", "now!")
    for t in range(4):
        project.tracks.append(_track(f"t{t}"))
        project.clips.extend(
            Clip(
                id=f"t{t}-c{c}",
                track_id=f"t{t}",
                source_start=c * 30.0,
                source_end=c * 30.0 + 29.5,
                timeline_start=c * 30.0,
            )
            for c in range(360)
        )
        project.transcripts.append(
            Transcript(
                track_id=f"t{t}",
                words=[
                    TranscriptWord(
                        text=vocab[k % len(vocab)],
                        start=c * 30.0 + k * 0.4 + 0.5 + t * 0.05,
                        end=c * 30.0 + k * 0.4 + 0.8 + t * 0.05,
                    )
                    for c in range(360)
                    for k in range(20)
                ],
            )
        )
    defaults = load_defaults()
    files = render_transcript_formats(
        project, defaults, ["txt", "md", "srt", "vtt", READABLE_TRANSCRIPT_FORMAT]
    )
    assert files[READABLE_TRANSCRIPT_FORMAT] == render_readable_format(project)
    assert captions_match(files["srt"], project)
    assert captions_match(files["vtt"], project)
    assert not captions_match(files["srt"].replace("Let", "Lit", 1), project)

    entries = readable_transcript_entries(project)
    assert len(entries) == 1440
    with monkeypatch.context() as always_check:
        always_check.setattr(transcript_mod, "some_words_are_silent", lambda _project: True)
        assert readable_transcript_entries(project) == entries
    with monkeypatch.context() as naive:
        _naive_matching(naive)
        assert captions_match(files["srt"], project)

    produced = list(answers(project, defaults=defaults))
    assert len(produced) == 1440
    assert produced == _ref_answers(project)


def test_word_plays_and_readable_keep_step_inverted_words(tmp_path: Path) -> None:
    """Whisper 20 ms step-inverted words (0 < start - end <= 0.02) still project and export."""
    lone = EpisodeProject.create("lone-inverted", str(tmp_path / "lone"))
    lone.tracks.append(_track("t1"))
    lone.clips.append(
        Clip(id="c1", track_id="t1", source_start=0.0, source_end=60.0, timeline_start=0.0)
    )
    lone.transcripts.append(
        Transcript(track_id="t1", words=[TranscriptWord(text="Yeah.", start=5.00, end=4.98)])
    )
    assert "Yeah." in render_readable_format(lone)

    split = EpisodeProject.create("split-inverted", str(tmp_path / "split"))
    split.tracks.append(_track("t1"))
    split.clips.extend(
        [
            Clip(id="c1", track_id="t1", source_start=0.0, source_end=1.8, timeline_start=0.0),
            Clip(id="c2", track_id="t1", source_start=1.895, source_end=10.0, timeline_start=1.8),
        ]
    )
    split.transcripts.append(
        Transcript(
            track_id="t1",
            words=[
                TranscriptWord(text="hello", start=1.0, end=1.4),
                TranscriptWord(text="Yeah.", start=1.90, end=1.88),
            ],
        )
    )
    readable = render_readable_format(split)
    assert "hello Yeah." in readable

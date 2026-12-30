"""A long transcript reaches an assistant in parts that say how to go on."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.context import build_edit_context
from podcast_mcp.edits.transcript_search import search_transcript, search_transcript_part
from podcast_mcp.mcp.tools.transcript import get_transcript
from podcast_mcp.models import EpisodeProject, Transcript, TranscriptWord, save_project
from podcast_mcp.util.coded_error import CodedValueError
from ripple_restore_helpers import build

TURNS = 40


def _long(tmp_path: Path) -> EpisodeProject:
    """Two people who take turns of one word every second, each heard on their own track."""
    project = build(tmp_path)
    for track in project.tracks:
        assert track.media is not None
        track.media.duration_sec = 100.0
    project.timeline.clips = []

    def said(track_id: str, first: int) -> Transcript:
        words = [
            TranscriptWord(text=f"word{n}", start=n * 2.0, end=n * 2.0 + 0.5)
            for n in range(first, TURNS, 2)
        ]
        return Transcript(track_id=track_id, words=words)

    project.transcripts = [said("host", 0), said("guest", 1)]
    return project


def _next(text: str) -> float | None:
    found = re.search(r"next_start_sec=([\d.]+)]$", text.splitlines()[-1])
    return float(found[1]) if found else None


def test_following_next_start_sec_reads_every_turn_once(tmp_path: Path) -> None:
    path = str(save_project(_long(tmp_path)))
    seen: list[int] = []
    pages = 0
    start: float | None = None
    while pages == 0 or start is not None:
        text = get_transcript(path, start_sec=start, max_chars=1000)
        assert len(text) < 1200
        seen += [int(n) for n in re.findall(r"^\[(\d+)\]", text, re.MULTILINE)]
        start = _next(text)
        pages += 1
    assert pages > 1
    assert seen == list(range(TURNS))


def test_a_first_page_says_how_many_turns_there_are(tmp_path: Path) -> None:
    text = get_transcript(str(save_project(_long(tmp_path))), max_chars=1000)
    shown = len(text.splitlines()) - 1
    assert text.splitlines()[-1].startswith(f"[More follows: this is {shown} of {TURNS} turns.")


def test_a_part_is_one_track_and_one_stretch_of_the_episode(tmp_path: Path) -> None:
    path = str(save_project(_long(tmp_path)))
    guest = get_transcript(path, track_id="guest", start_sec=10.2, end_sec=14.0)
    assert re.findall(r"word\d+", guest) == ["word5"]
    assert re.findall(r"word\d+", get_transcript(path, start_sec=10.2, end_sec=14.0)) == [
        "word5",
        "word6",
    ]


def test_text_is_text_and_json_holds_the_words_with_their_index(tmp_path: Path) -> None:
    path = str(save_project(_long(tmp_path)))
    assert get_transcript(path, format="text", end_sec=3.0).splitlines() == [
        "host: word0",
        "guest: word1",
    ]
    answer = json.loads(get_transcript(path, format="json", track_id="guest", start_sec=6.0))
    assert (answer["total"], answer["truncated"], answer["next_start_sec"]) == (20, False, None)
    [track] = answer["tracks"]
    assert track["words"][0] == {"index": 1, "text": "word3", "start": 6.0, "end": 6.5}


@pytest.mark.parametrize("combined", [False, True])
def test_json_pages_reach_the_end(tmp_path: Path, combined: bool) -> None:
    path = str(save_project(_long(tmp_path)))
    texts: list[str] = []
    start: float | None = 0.0
    while start is not None:
        answer = json.loads(
            get_transcript(path, format="json", combined=combined, start_sec=start, max_chars=1000)
        )
        rows = (
            answer["utterances"] if combined else [w for t in answer["tracks"] for w in t["words"]]
        )
        texts += [row["text"].rstrip(".") for row in rows]
        start = answer["next_start_sec"]
        assert answer["truncated"] is (start is not None)
    assert sorted(texts) == sorted(f"word{n}" for n in range(TURNS))


def test_many_turns_at_one_second_never_stop_the_reader(tmp_path: Path) -> None:
    project = _long(tmp_path)
    project.transcripts[0].words = [
        TranscriptWord(text="x" * 400, start=5.0 + n * 0.0001, end=5.5) for n in range(6)
    ]
    path = str(save_project(project))
    first = json.loads(get_transcript(path, format="json", start_sec=5.0, max_chars=1000))
    assert len(first["tracks"][0]["words"]) == 6
    assert first["next_start_sec"] > 5.0


def test_cut_turns_that_do_not_fit_are_counted(tmp_path: Path) -> None:
    project = build(tmp_path)
    words = [
        TranscriptWord(text="gone" * 20, start=100.0 + 5 * n, end=101.0 + 5 * n) for n in range(30)
    ]
    project.transcripts = [Transcript(track_id="host", words=words), Transcript(track_id="guest")]
    text = get_transcript(str(save_project(project)), max_chars=1000)
    listed = sum("not in the episode" in line for line in text.splitlines())
    assert 0 < listed < 30
    assert text.splitlines()[-1].startswith(f"[{30 - listed} more turns are cut from the episode.")


@pytest.mark.parametrize(
    ("asked", "code"),
    [
        ({"format": "srt"}, "invalid_format"),
        ({"format": "nope"}, "invalid_format"),
        ({"track_id": "nobody"}, "track_not_found"),
        ({"start_sec": -1.0}, "out_of_range"),
        ({"start_sec": 5.0, "end_sec": 5.0}, "range_end_before_start"),
        ({"max_chars": 10}, "out_of_range"),
    ],
)
def test_what_cannot_be_read_is_refused(
    tmp_path: Path, asked: dict[str, object], code: str
) -> None:
    path = str(save_project(_long(tmp_path)))
    with pytest.raises(CodedValueError) as refused:
        get_transcript(path, **asked)  # type: ignore[arg-type]
    assert refused.value.code == code


def test_the_edit_context_pages_both_its_transcripts(tmp_path: Path) -> None:
    project = _long(tmp_path)
    context = build_edit_context(project, max_utterances=15, offset=30, defaults=load_defaults())
    assert [turn["index"] for turn in context["transcript_excerpt"]] == list(range(30, 40))
    assert re.findall(r"^\[(\d+)\]", context["transcript_timestamps"], re.MULTILINE) == [
        str(n) for n in range(30, 40)
    ]
    assert context["transcript_page"] == {"total": TURNS, "truncated": False, "next_offset": None}
    first = build_edit_context(project, max_utterances=15, defaults=load_defaults())
    assert first["transcript_page"] == {"total": TURNS, "truncated": True, "next_offset": 15}
    assert len(first["transcript_timestamps"].splitlines()) == 15


@pytest.mark.parametrize("asked", [{"max_utterances": -5}, {"offset": -1}])
def test_the_edit_context_refuses_a_negative_page(tmp_path: Path, asked: dict[str, int]) -> None:
    with pytest.raises(CodedValueError) as refused:
        build_edit_context(_long(tmp_path), defaults=load_defaults(), **asked)
    assert refused.value.code == "out_of_range"
    assert next(iter(asked)) in str(refused.value)


def test_search_gives_every_match_a_part_at_a_time(tmp_path: Path) -> None:
    project = _long(tmp_path)
    project.transcripts[0].words = [
        TranscriptWord(text="coffee", start=n * 0.5, end=n * 0.5 + 0.3) for n in range(150)
    ]
    whole = search_transcript(project, "coffee", defaults=load_defaults())
    assert sum(match.word_start_index is not None for match in whole) == 150
    parts = []
    offset: int | None = 0
    while offset is not None:
        part, page = search_transcript_part(
            project, "coffee", offset=offset, limit=60, defaults=load_defaults()
        )
        assert page["total"] == len(whole)
        parts += part
        offset = page["next_offset"]
        assert page["truncated"] is (offset is not None)
    assert parts == whole

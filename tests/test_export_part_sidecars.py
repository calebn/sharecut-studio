"""Part names and the windowed sidecars of a Part export."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.export.chapters import render_chapters_json, window_chapters
from podcast_mcp.export.names import (
    MAX_FILENAME_COMPONENT_BYTES,
    next_part_number,
    part_export_stem,
    sanitize_export_stem,
)
from podcast_mcp.export.transcript import (
    render_transcript_formats,
    utterances_to_srt,
    utterances_to_vtt,
)
from podcast_mcp.models import ChapterMarker, EpisodeProject, Transcript, TranscriptWord


def _touch(folder: Path, *names: str) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    for name in names:
        (folder / name).write_bytes(b"x")


def test_first_part_is_one(tmp_path: Path) -> None:
    assert next_part_number(tmp_path / "missing", "Show") == 1
    _touch(tmp_path, "Show.mp3", "Show.srt")
    assert next_part_number(tmp_path, "Show") == 1


def test_next_part_follows_the_highest_never_a_gap(tmp_path: Path) -> None:
    _touch(tmp_path, "Show - Part 1.mp3", "Show - Part 3.srt")
    assert next_part_number(tmp_path, "Show") == 4


def test_a_sidecar_alone_holds_its_number_and_temps_do_not(tmp_path: Path) -> None:
    temp = f"Show - Part 9.{12}.{'a' * 32}.partial.mp3"
    _touch(tmp_path, "Show - Part 2.chapters.json", temp, "Other - Part 7.mp3")
    assert next_part_number(tmp_path, "Show") == 3


def test_a_case_variant_part_file_holds_its_number(tmp_path: Path) -> None:
    _touch(tmp_path, "Show - Part 1.mp3", "show - part 2.mp3", "SHOW - PART 3.SRT")
    assert next_part_number(tmp_path, "Show") == 4


def test_a_part_of_another_episode_name_does_not_count(tmp_path: Path) -> None:
    _touch(tmp_path, "Show Two - Part 5.mp3")
    assert next_part_number(tmp_path, "Show") == 1


def test_part_stem_uses_spaces_and_the_number() -> None:
    assert part_export_stem("My Show", 2) == "My_Show - Part 2"


def test_a_long_name_keeps_part_n_inside_the_filename_budget() -> None:
    stem = part_export_stem("é" * 400, 123456)
    assert stem.endswith(" - Part 123456")
    longest_sidecar = f"{stem}.chapters.{2**31}.{'f' * 32}.partial.json"
    assert len(longest_sidecar.encode()) <= MAX_FILENAME_COMPONENT_BYTES
    assert sanitize_export_stem("é" * 400) != stem[: -len(" - Part 123456")]


def _words(*spans: tuple[str, float, float]) -> EpisodeProject:
    project = EpisodeProject.create("Show", "/tmp/ws")
    project.transcripts = [
        Transcript(
            track_id="host",
            words=[TranscriptWord(text=t, start=s, end=e) for t, s, e in spans],
        )
    ]
    return project


def test_srt_keeps_a_word_by_its_midpoint_at_both_edges() -> None:
    project = _words(
        ("before", 8.0, 10.2),  # midpoint 9.1, out
        ("edge", 9.8, 10.6),  # midpoint 10.2, in; starts before the window
        ("inside", 11.0, 11.5),
        ("tail", 11.9, 13.0),  # midpoint 12.45, out (window ends at 12)
        ("last", 11.8, 12.1),  # midpoint 11.95, in; ends after the window
    )
    srt = utterances_to_srt(project, window=(10.0, 12.0))
    assert "edge inside" in srt.replace("\n", " ")
    assert "before" not in srt
    assert "tail" not in srt
    first = srt.splitlines()[1]
    assert first.startswith("00:00:00,000 --> ")
    assert "last" in srt
    assert "00:00:02,000" in srt  # clamped to the window length, never past it


def test_a_short_cue_hold_never_runs_past_the_part_end() -> None:
    project = _words(("tail", 11.7, 11.95))  # held to the minimum duration, past 12.0
    for text in (
        utterances_to_srt(project, window=(10.0, 12.0)),
        utterances_to_vtt(project, window=(10.0, 12.0)),
    ):
        stamps = [line for line in text.splitlines() if "-->" in line]
        assert stamps and all(line.split(" --> ")[1].startswith("00:00:02") for line in stamps)
        assert "00:00:02,699" not in text and "00:00:02.699" not in text


def test_a_word_at_the_window_end_midpoint_is_out() -> None:
    project = _words(("on", 11.5, 12.5))  # midpoint 12.0 == end, belongs to the next part
    assert utterances_to_srt(project, window=(10.0, 12.0)) == ""
    assert "on" in utterances_to_srt(project, window=(12.0, 14.0))


def test_vtt_times_are_shifted_to_the_window() -> None:
    project = _words(("hello", 20.0, 21.0), ("world", 21.1, 22.0))
    vtt = utterances_to_vtt(project, window=(20.0, 30.0))
    assert "00:00:00.000 -->" in vtt
    assert "00:00:20" not in vtt


def test_md_and_txt_shift_the_clock_by_the_window_start() -> None:
    project = _words(("late", 65.0, 66.0), ("words", 66.1, 67.0), ("early", 1.0, 2.0))
    out = render_transcript_formats(
        project, load_defaults(), ["md", "txt", "srt"], window=(60.0, 90.0)
    )
    assert "**host** [0:05]: late words" in out["md"]
    assert "early" not in out["md"]
    assert "host  0:05" in out["txt"]
    assert "late words" in out["txt"]


def test_the_reading_copy_has_no_windowed_form() -> None:
    with pytest.raises(ValueError, match="reading copy"):
        render_transcript_formats(
            _words(("a", 0.0, 1.0)), load_defaults(), ["readable.txt"], window=(0.0, 5.0)
        )


def test_no_window_renders_as_before() -> None:
    project = _words(("hello", 0.0, 0.7), ("world", 0.8, 1.5))
    assert render_transcript_formats(project, load_defaults(), ["srt"])["srt"] == (
        utterances_to_srt(project)
    )


def _chapters(*pairs: tuple[float, str]) -> list[ChapterMarker]:
    return [ChapterMarker(time=t, title=title) for t, title in pairs]


def _shape(chapters: list[ChapterMarker]) -> list[tuple[float, str]]:
    return [(c.time, c.title) for c in chapters]


def test_chapter_in_progress_opens_the_part_at_zero() -> None:
    chapters = _chapters((0, "Intro"), (100, "Topic"), (400, "Late"), (700, "After"))
    assert _shape(window_chapters(chapters, 300, 600)) == [(0.0, "Topic"), (100.0, "Late")]


def test_a_chapter_just_after_the_start_replaces_the_carry_in() -> None:
    chapters = _chapters((0, "Intro"), (300.4, "Soon"), (500, "Mid"))
    assert _shape(window_chapters(chapters, 300, 600)) == [
        (pytest.approx(0.4), "Soon"),
        (200, "Mid"),
    ]


def test_a_chapter_past_the_grace_keeps_the_carry_in() -> None:
    chapters = _chapters((0, "Intro"), (300.6, "Later"))
    assert _shape(window_chapters(chapters, 300, 600)) == [
        (0.0, "Intro"),
        (pytest.approx(0.6), "Later"),
    ]


def test_a_chapter_at_the_end_is_dropped_and_one_at_the_start_stays() -> None:
    chapters = _chapters((300, "Here"), (600, "Gone"))
    assert _shape(window_chapters(chapters, 300, 600)) == [(0.0, "Here")]


def test_chapters_before_the_part_carry_in_even_with_nothing_else() -> None:
    assert _shape(window_chapters(_chapters((0, "Only")), 50, 90)) == [(0.0, "Only")]


def test_no_chapter_at_all_gives_none() -> None:
    assert window_chapters(_chapters((700, "After")), 0, 600) == []
    assert window_chapters([], 0, 600) == []


def test_windowed_chapters_render_as_podcasting_json() -> None:
    chapters = window_chapters(_chapters((0, "Intro"), (400, "Next")), 300, 600)
    doc = json.loads(render_chapters_json(chapters))
    assert doc["chapters"] == [
        {"startTime": 0, "title": "Intro"},
        {"startTime": 100, "title": "Next"},
    ]

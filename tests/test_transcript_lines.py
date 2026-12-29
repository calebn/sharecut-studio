"""The lines that an assistant reads before it cuts."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.transcript_lines import format_transcript_timestamps
from podcast_mcp.mcp.tools import timeline, transcript
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    SourceRecording,
    Track,
    TrackRole,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from ripple_restore_helpers import build

_LINE = re.compile(r"\[\d+\] ([\d.]+)-([\d.]+)s.* \S+ \(\w+\): (.*)")


def _said(track: str, *at: tuple[str, float]) -> Transcript:
    words = [TranscriptWord(text=text, start=start, end=start + 0.4) for text, start in at]
    return Transcript(track_id=track, words=words)


def _lines(project: EpisodeProject) -> list[str]:
    return format_transcript_timestamps(project, defaults=load_defaults()).splitlines()


def test_the_time_on_a_line_is_the_one_a_timeline_cut_takes(tmp_path) -> None:
    project = build(tmp_path)
    words = [("hello", 0.5), ("filler", 3.0), ("secret", 6.0), ("goodbye", 8.5), ("bye", 11.0)]
    project.transcripts = [_said("host", *words), _said("guest")]
    path = str(save_project(project))
    timeline.ripple_delete_tool(path, 2.5, 5.0, track_ids=["host"], override_audio_checks=True)
    text = transcript.get_transcript(path, combined=True, format="timestamps")
    [line] = [line for line in text.splitlines() if line.endswith("secret")]
    assert "3.50-3.90s (recording 6.00-6.40s)" in line
    start, end, _ = _LINE.findall(line)[0]
    timeline.ripple_delete_tool(
        path, float(start) - 0.1, float(end) + 0.1, track_ids=["host"], override_audio_checks=True
    )
    left = [w.text for t in load_project(Path(path)).transcripts for w in t.words]
    assert left == ["hello", "goodbye", "bye"]


def test_lines_come_in_the_order_they_play_and_keep_their_number(tmp_path) -> None:
    project = build(tmp_path)
    project.transcripts = [
        _said("host", ("question", 5.5), ("thanks", 9.0)),
        _said("guest", ("answer", 2.0)),
    ]
    [guest] = [c for c in project.clips if c.track_id == "guest"]
    guest.timing = None
    guest.timeline_start = 5.0
    lines = _lines(project)
    assert [line.split(": ")[1] for line in lines] == ["question", "answer", "thanks"]
    assert [line[:3] for line in lines] == ["[1]", "[0]", "[2]"]
    assert "7.00-7.40s (recording 2.00-2.40s)" in lines[1]
    assert "recording" not in lines[0]


def test_a_turn_that_plays_twice_or_not_at_all_says_so(tmp_path) -> None:
    project = build(tmp_path)
    project.transcripts = [_said("host", ("tease", 1.0), ("gone", 8.0)), _said("guest")]
    [host] = [c for c in project.clips if c.track_id == "host"]
    host.source_end = 4.0
    again = host.model_copy(update={"id": "again", "timeline_start": 20.0})
    project.timeline.clips = [*project.clips, again]
    first, last = _lines(project)
    shift = 20.0 - host.source_start
    assert f"1.00-1.40s and {1.0 + shift:.2f}-{1.4 + shift:.2f}s" in first
    assert "not in the episode (recording 8.00-8.40s)" in last


@pytest.mark.parametrize("transcripts", [[], [_said("host")]])
def test_no_words_give_no_lines(tmp_path, transcripts: list[Transcript]) -> None:
    project = build(tmp_path)
    project.transcripts = transcripts
    assert _lines(project) == []


def test_music_from_outside_the_folder_does_not_stop_the_reading(tmp_path) -> None:
    folder = tmp_path / "show"
    folder.mkdir()
    project = build(folder)
    project.transcripts = [_said("host", ("one", 1.0)), _said("guest")]
    project.sources.append(SourceRecording(id="ext", path=str(tmp_path / "m.wav"), label="m"))
    project.tracks.append(Track(id="music", label="Music", role=TrackRole.MUSIC))
    music = Clip(
        id="m", track_id="music", source_id="ext", source_start=0, source_end=2, timeline_start=3
    )
    project.timeline.clips = [*project.clips, music]
    assert _lines(project) == ["[0] 1.00-1.40s host (host): one"]

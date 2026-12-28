"""Joins, fades, volume and compressed sources in the sessions for other audio editors (#1449)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from tests.daw_export_fixture import _pcm_wav

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.export.audition_project import audition_project
from podcast_mcp.export.daw_timeline import DawItem, build_daw_timeline
from podcast_mcp.export.reaper_project import reaper_project
from podcast_mcp.models import (
    AutomationEnvelope,
    AutomationPoint,
    Clip,
    ClipJoinMode,
    EpisodeProject,
    MediaAsset,
    Track,
    save_project,
)
from podcast_mcp.models.clip_timing import ClipTiming
from podcast_mcp.services.media.daw_session import export_audition_session, export_reaper_session

RATE = 48_000


def _show(root: Path, *clips: Clip) -> EpisodeProject:
    root.mkdir(exist_ok=True)
    project = EpisodeProject.create("episode", str(root))
    media = _pcm_wav(root / "room.wav", RATE, 1, 20 * RATE, 1)
    media.duration_sec = 20.0
    project.timeline.tracks = [Track(id="host", label="Host", media=media)]
    project.timeline.clips = list(clips)
    return project


def _clip(name: str, start: float, end: float, at: float, **fields: object) -> Clip:
    span = {"source_start": start, "source_end": end, "timeline_start": at}
    return Clip.model_validate({"id": name, "track_id": "host", **span, **fields})


def _shape(item: DawItem) -> tuple[float, float, float, int, int]:
    source = item.start_frame / RATE, item.end_frame / RATE
    return round(item.position_sec, 6), *source, item.fade_in_ms, item.fade_out_ms


def _crossfaded(root: Path) -> EpisodeProject:
    blend = {"fade_in_ms": 300, "fade_out_ms": 20, "join_in_mode": ClipJoinMode.CROSSFADE}
    left = _clip("a", 0, 5, 0, fade_in_ms=10, fade_out_ms=300)
    return _show(root, left, _clip("b", 8, 12, 5, **blend))


def test_a_crossfade_overlaps_its_two_items(tmp_path: Path) -> None:
    timeline = build_daw_timeline(_crossfaded(tmp_path))

    assert [_shape(item) for item in timeline.tracks[0].items] == [
        (0, 0, 5.15, 10, 300),
        (4.85, 7.85, 12, 300, 20),
    ]
    assert reaper_project(timeline).count("<TRACK") == 1
    labels = [track.name for track in audition_project(timeline).tracks]
    assert labels == ["Host", "Host (overlap 1)"]


def test_a_crossfade_at_the_edge_of_a_recording_stays_inside_it(tmp_path: Path) -> None:
    drift = {"timing": ClipTiming(steps=[], drift_ppm=-100.0)}
    left = _clip("a", 15, 19.85, 0, fade_out_ms=300, **drift)
    blend = {"fade_in_ms": 300, "join_in_mode": ClipJoinMode.CROSSFADE}
    right = _clip("b", 0.15, 5, left.timeline_end, **blend, **drift)
    before, after = build_daw_timeline(_show(tmp_path, left, right)).tracks[0].items
    assert (before.end_frame, after.start_frame) == (20 * RATE, 0)


def test_a_format_without_fades_gets_items_that_only_meet(tmp_path: Path) -> None:
    timeline = build_daw_timeline(_crossfaded(tmp_path), blends=False)
    placed = [_shape(item)[:3] for item in timeline.tracks[0].items]
    assert placed == [(0, 0, 5), (5, 8, 12)]


def test_a_cut_join_plays_neither_of_its_stored_fades(tmp_path: Path) -> None:
    left = _clip("a", 0, 5, 0, fade_in_ms=10, fade_out_ms=300)
    right = _clip("b", 8, 12, 5, fade_in_ms=300, fade_out_ms=20, join_in_mode=ClipJoinMode.CUT)
    timeline = build_daw_timeline(_show(tmp_path, left, right))
    assert [_shape(item)[3:] for item in timeline.tracks[0].items] == [(10, 0), (0, 20)]


def test_a_fade_longer_than_its_clip_is_cut_to_fit(tmp_path: Path) -> None:
    timeline = build_daw_timeline(_show(tmp_path, _clip("a", 0, 1, 0, fade_in_ms=3000)))
    [item] = timeline.tracks[0].items
    assert (item.fade_in_ms, item.fade_out_ms) == (999, 0)
    audition_project(timeline)


def test_volume_points_go_to_reaper(tmp_path: Path) -> None:
    project = _show(tmp_path, _clip("a", 0, 5, 0))
    points = [
        AutomationPoint(id="b", time=2.5, value=0.25),
        AutomationPoint(id="a", time=0.5, value=1.0),
    ]
    project.automation_envelopes = [AutomationEnvelope(track_id="host", points=points)]
    lines = [line.strip() for line in reaper_project(build_daw_timeline(project)).splitlines()]
    start = lines.index("<VOLENV2")
    assert "ACT 1 -1" in lines[start:]
    assert [line for line in lines if line.startswith("PT ")] == ["PT 0.5 1 0", "PT 2.5 0.25 0"]

    points[0].value = 1.0
    project.automation_envelopes = [AutomationEnvelope(track_id="host", points=points)]
    assert "VOLENV2" not in reaper_project(build_daw_timeline(project))


@pytest.mark.parametrize("suffix", ["mp3", "m4a"])
def test_a_compressed_recording_is_packed_as_long_as_it_says(tmp_path: Path, suffix: str) -> None:
    root = tmp_path / "show"
    project = _show(root)
    said = 7.4567
    source = root / f"music.{suffix}"
    tone = ["-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100"]
    subprocess.run([FFmpegEngine().ffmpeg, "-y", *tone, "-t", str(said), str(source)], check=True)
    project.timeline.tracks[0].media = MediaAsset(path=source.name)
    path = save_project(project)
    [item] = build_daw_timeline(project).tracks[0].items

    for export in (export_reaper_session, export_audition_session):
        session = export(path, tmp_path / export.__name__)
        packed = FFmpegEngine().probe(session.parent / "media" / "0001.wav")
        assert round(packed.require_duration_sec() * packed.sample_rate) == item.end_frame

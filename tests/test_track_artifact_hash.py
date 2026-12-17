from __future__ import annotations

import wave
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines import gate_fill
from podcast_mcp.engines.play_audit import track_render_hash
from podcast_mcp.engines.proxy_artifact_hash import track_artifact_hash
from podcast_mcp.models import Clip, ClipJoinMode, EpisodeProject, MediaAsset, Track, TrackRole

RATE = 8000


def _write_raw(path: Path, seconds: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    noise = np.random.default_rng(7).normal(0, 0.1, seconds * RATE).clip(-0.9, 0.9)
    with wave.open(str(path), "wb") as output:
        output.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        output.writeframes(np.round(noise * 32767).astype("<i2").tobytes())


@pytest.fixture
def project(tmp_path: Path) -> EpisodeProject:
    project = EpisodeProject.create("artifact hash", str(tmp_path))
    project.ensure_dirs()
    _write_raw(tmp_path / "raw" / "host.wav", 10)
    project.timeline.tracks = [
        Track(
            id="host",
            label="host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=10.0),
        )
    ]
    project.timeline.clips = [
        Clip(id="a", track_id="host", source_start=0.0, source_end=10.0, timeline_start=0.0)
    ]
    return project


def _artifact(project: EpisodeProject) -> str:
    return track_artifact_hash(project, "host", defaults=load_defaults())


def _render(project: EpisodeProject) -> str:
    return track_render_hash(project, "host", defaults=load_defaults())


def _cut(project: EpisodeProject) -> None:
    project.timeline.clips = [
        Clip(id="a1", track_id="host", source_start=0.0, source_end=4.0, timeline_start=0.0),
        Clip(id="a2", track_id="host", source_start=5.0, source_end=10.0, timeline_start=4.0),
    ]


def _move(project: EpisodeProject) -> None:
    project.timeline.clips[0].timeline_start = 3.0


def _trim(project: EpisodeProject) -> None:
    project.timeline.clips[0].source_start = 1.0
    project.timeline.clips[0].source_end = 9.0


def _fade(project: EpisodeProject) -> None:
    clip = project.timeline.clips[0]
    clip.fade_in_ms = 120
    clip.fade_out_ms = 80
    clip.join_in_mode = ClipJoinMode.CROSSFADE


def _gain(project: EpisodeProject) -> None:
    project.timeline.tracks[0].gain_db = -6.0


@pytest.mark.parametrize("edit", [_cut, _move, _trim, _fade, _gain])
def test_a_layout_edit_keeps_the_artifact_hash_and_moves_the_render_hash(project, edit):
    artifact, render = _artifact(project), _render(project)

    edit(project)

    assert _artifact(project) == artifact
    assert _render(project) != render


def test_a_replaced_recording_changes_the_artifact_hash(project, tmp_path):
    before = _artifact(project)

    _write_raw(tmp_path / "raw" / "host.wav", 12)

    assert _artifact(project) != before


def test_a_gate_fill_change_changes_the_artifact_hash(project, monkeypatch):
    before = _artifact(project)
    project.timeline.tracks[0].gate_fill = object()
    monkeypatch.setattr(gate_fill, "gate_fill_payload", lambda *_a: {"fill": "room"})

    assert _artifact(project) != before


def test_a_debleed_choice_changes_the_artifact_hash(project):
    before = _artifact(project)

    project.timeline.tracks[0].debleed_disabled = True

    assert _artifact(project) != before


def test_trimming_a_restored_clip_changes_the_artifact_hash(project):
    project.timeline.clips[0].auto_reduction = False
    before = _artifact(project)

    _trim(project)

    assert _artifact(project) != before

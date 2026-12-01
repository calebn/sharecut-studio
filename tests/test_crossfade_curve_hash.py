"""The crossfade curve reaches the stem hash of a lane with a blending join (#4922)."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines.clips_ops import crossfade_borrow_sec
from podcast_mcp.engines.play_audit import track_render_hash
from podcast_mcp.engines.timeline_render import render_track_from_timeline
from podcast_mcp.models import Clip, ClipJoinMode, EpisodeProject, MediaAsset, Track, TrackRole

RATE = 8000


def _lane(tmp_path: Path, *, blend: bool) -> EpisodeProject:
    """Host clips at 0 to 4 s and 4 to 8 s over noise, joined by a crossfade or a cut."""
    project = EpisodeProject.create("curve hash", str(tmp_path))
    project.ensure_dirs()
    raw = tmp_path / "raw" / "host.wav"
    raw.parent.mkdir(parents=True, exist_ok=True)
    noise = np.random.default_rng(7).normal(0, 0.1, 10 * RATE).clip(-0.9, 0.9)
    with wave.open(str(raw), "wb") as output:
        output.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        output.writeframes(np.round(noise * 32767).astype("<i2").tobytes())
    project.timeline.tracks = [
        Track(
            id="host",
            label="host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=10.0),
        )
    ]
    project.timeline.clips = [
        Clip(
            id="host-0",
            track_id="host",
            source_start=0.0,
            source_end=4.0,
            timeline_start=0.0,
            fade_out_ms=200 if blend else 0,
        ),
        Clip(
            id="host-1",
            track_id="host",
            source_start=4.5,
            source_end=8.5,
            timeline_start=4.0,
            fade_in_ms=200 if blend else 0,
            join_in_mode=ClipJoinMode.CROSSFADE if blend else ClipJoinMode.CUT,
        ),
    ]
    return project


def _with_curve(curve: str | None) -> dict:
    defaults = load_defaults()
    if curve is not None:
        defaults.setdefault("render", {})["crossfade_curve"] = curve
    return defaults


def _hash(project: EpisodeProject, curve: str | None) -> str:
    return track_render_hash(project, "host", defaults=_with_curve(curve))


def test_a_curve_change_moves_the_hash_of_a_blending_lane(tmp_path):
    project = _lane(tmp_path, blend=True)
    left, right = sorted(project.clips, key=lambda clip: clip.timeline_start)
    assert crossfade_borrow_sec(project, left, right) > 0
    assert _hash(project, "exp") != _hash(project, "tri")
    assert _hash(project, "exp") != _hash(project, "qsin")


def test_the_default_curve_keeps_the_hash_written_before_it_was_read(tmp_path):
    project = _lane(tmp_path, blend=True)
    defaults = load_defaults()
    defaults.get("render", {}).pop("crossfade_curve", None)
    assert track_render_hash(project, "host", defaults=defaults) == _hash(project, "tri")


def test_a_lane_without_a_blend_ignores_the_curve(tmp_path):
    project = _lane(tmp_path, blend=False)
    assert _hash(project, "exp") == _hash(project, "tri")


def test_the_curve_changes_the_rendered_blend(tmp_path):
    """The reason the hash reads it: the same lane renders other bytes on another curve."""
    project = _lane(tmp_path, blend=True)
    track = project.track_by_id("host")
    assert track is not None

    def render(curve: str) -> np.ndarray:
        out = tmp_path / f"{curve}.wav"
        render_track_from_timeline(project, track, out, _with_curve(curve))
        with wave.open(str(out), "rb") as source:
            return np.frombuffer(source.readframes(source.getnframes()), dtype="<i2")

    assert not np.array_equal(render("tri"), render("exp"))

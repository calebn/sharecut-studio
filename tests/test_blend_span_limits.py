"""Limits of an overlapped blended crossfade (#4885): ffmpeg's length cap, the start offset, the hash."""

from __future__ import annotations

import json
import wave
from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines import play_audit
from podcast_mcp.engines.audio import CrossfadeAudio, MixAudio
from podcast_mcp.engines.clips_ops import _MAX_BLEND_SEC, crossfade_borrow_sec
from podcast_mcp.engines.timeline_render import render_track_from_timeline
from podcast_mcp.engines.track_placement import placed_track_audio
from podcast_mcp.models import (
    Clip,
    ClipJoinMode,
    EpisodeProject,
    MediaAsset,
    Track,
    TrackRole,
)

RATE = 8000


def _lane(tmp_path: Path, pieces, *, seconds: float, blend: bool = True) -> EpisodeProject:
    """One host lane over noise. ``pieces``: (source_start, source_end, timeline_start)."""
    project = EpisodeProject.create("blend limits", str(tmp_path))
    project.ensure_dirs()
    raw = tmp_path / "raw" / "host.wav"
    raw.parent.mkdir(parents=True, exist_ok=True)
    noise = np.random.default_rng(3).normal(0, 0.1, round(seconds * RATE)).clip(-0.9, 0.9)
    with wave.open(str(raw), "wb") as output:
        output.setparams((1, 2, RATE, 0, "NONE", "not compressed"))
        output.writeframes(np.round(noise * 32767).astype("<i2").tobytes())
    project.timeline.tracks = [
        Track(
            id="host",
            label="host",
            role=TrackRole.DIALOGUE,
            media=MediaAsset(path="raw/host.wav", duration_sec=seconds),
        )
    ]
    clips = []
    for index, (src_start, src_end, tl_start) in enumerate(pieces):
        join = index > 0 and blend
        clips.append(
            Clip(
                id=f"host-{index}",
                track_id="host",
                source_start=src_start,
                source_end=src_end,
                timeline_start=tl_start,
                fade_in_ms=100 if join else 0,
                fade_out_ms=100 if blend and index < len(pieces) - 1 else 0,
                join_in_mode=ClipJoinMode.CROSSFADE if join else ClipJoinMode.CUT,
            )
        )
    project.timeline.clips = clips
    return project


def _render(project: EpisodeProject, tmp_path: Path, name: str) -> np.ndarray:
    out = tmp_path / name
    render_track_from_timeline(project, project.track_by_id("host"), out, {})
    with wave.open(str(out), "rb") as source:
        assert source.getframerate() == RATE
        return np.frombuffer(source.readframes(source.getnframes()), dtype="<i2").astype(np.int32)


def _lane_clips(project: EpisodeProject) -> list[Clip]:
    return sorted(project.clips, key=lambda clip: clip.timeline_start)


@pytest.mark.parametrize("shared", [59.0, 90.0])
def test_a_blend_longer_than_the_cap_plays_as_the_cut_join_and_renders(tmp_path, shared):
    left_end = shared + 10.0
    right = (left_end + 1.0, left_end + 1.0 + shared + 5.0, left_end - shared)
    pieces = [(0.0, left_end, 0.0), right]
    blended = _lane(tmp_path / "blend", pieces, seconds=2 * left_end + shared + 10)
    cut = _lane(tmp_path / "cut", pieces, seconds=2 * left_end + shared + 10, blend=False)
    left, right_clip = _lane_clips(blended)
    assert crossfade_borrow_sec(blended, left, right_clip) == 0.0
    blend_render = _render(blended, tmp_path, "blend.wav")
    cut_render = _render(cut, tmp_path, "cut.wav")
    assert len(blend_render) == len(cut_render) == round(right_clip.timeline_end * RATE)
    clock = np.arange(len(cut_render)) / RATE
    far = (np.abs(clock - left.timeline_end) > 0.3) & (
        np.abs(clock - right_clip.timeline_start) > 0.3
    )
    assert np.abs(blend_render[far] - cut_render[far]).max() <= 1


def test_the_blend_cap_is_the_two_borrows_plus_the_shared_span(tmp_path):
    def borrow(shared: float) -> float:
        pieces = [(0.0, 40.0, 0.0), (41.0, 100.0, 40.0 - shared)]
        project = _lane(tmp_path / f"s{shared}", pieces, seconds=120)
        left, right = _lane_clips(project)
        return crossfade_borrow_sec(project, left, right)

    assert borrow(29.0) == pytest.approx(0.05)
    assert borrow(_MAX_BLEND_SEC - 0.05) == 0.0


def test_a_blend_under_the_cap_renders_the_cut_length(tmp_path):
    pieces = [(0.0, 40.0, 0.0), (41.0, 100.0, 15.0)]
    blended = _lane(tmp_path / "blend", pieces, seconds=120)
    cut = _lane(tmp_path / "cut", pieces, seconds=120, blend=False)
    left, right = _lane_clips(blended)
    assert crossfade_borrow_sec(blended, left, right) > 0
    assert len(_render(blended, tmp_path, "b.wav")) == len(_render(cut, tmp_path, "c.wav"))


@pytest.mark.parametrize("offset", [0.020, 0.025, 0.040])
def test_a_right_clip_starting_just_after_the_left_one_still_blends(tmp_path, offset):
    pieces = [(0.0, 1.5, 0.0), (1.6, 4.0, offset)]
    blended = _lane(tmp_path / "blend", pieces, seconds=4.5)
    cut = _lane(tmp_path / "cut", pieces, seconds=4.5, blend=False)
    left, right = _lane_clips(blended)
    borrow = crossfade_borrow_sec(blended, left, right)
    assert 0 < borrow < offset
    audio = placed_track_audio(blended, blended.tracks[0], [left, right], grid=None).audio
    assert isinstance(audio, MixAudio) and not audio.tail
    assert isinstance(audio.head.audio, CrossfadeAudio)
    blend_render = _render(blended, tmp_path, "blend.wav")
    cut_render = _render(cut, tmp_path, "cut.wav")
    assert len(blend_render) == len(cut_render) == round(right.timeline_end * RATE)
    far = np.arange(len(cut_render)) / RATE > 1.5 + 0.3
    assert np.abs(cut_render[far] - blend_render[far]).max() <= 1
    assert np.abs(cut_render - blend_render).max() > 1


def _captured_payload(project: EpisodeProject, monkeypatch) -> dict:
    captured: dict = {}
    monkeypatch.setattr(play_audit, "_selected_media_identity", lambda *_a, **_k: {"fixed": 1})

    def digest(raw: str) -> str:
        captured.update(json.loads(raw))
        return "x"

    monkeypatch.setattr(play_audit, "short_digest", digest)
    play_audit._track_render_hash(project, "host", defaults=load_defaults())
    return captured


def test_only_a_real_overlap_marks_the_clock_in_the_hash(tmp_path, monkeypatch):
    real = _lane(tmp_path / "real", [(0.0, 1.5, 0.0), (1.6, 3.0, 1.48)], seconds=4)
    touch = _lane(tmp_path / "touch", [(0.0, 1.5, 0.0), (1.5, 3.0, 1.5 - 5e-10)], seconds=4)
    for project in (real, touch):
        left, right = _lane_clips(project)
        assert crossfade_borrow_sec(project, left, right) > 0
    real_clips = _captured_payload(real, monkeypatch)["clips"]
    touch_clips = _captured_payload(touch, monkeypatch)["clips"]
    assert real_clips[1]["join_overlap_clock"] == 1
    assert "join_borrow_sec" in real_clips[1]
    assert "join_overlap_clock" not in touch_clips[1]
    assert "join_borrow_sec" in touch_clips[1]

"""A read-only pass lays a lane out once, however many short windows it reads (#6503)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.cut_speech import assess_cut_speech
from podcast_mcp.edits.ripple import RippleRemoval, TrackExtent
from podcast_mcp.engines import lane_window as lanes
from podcast_mcp.models import Clip, EpisodeProject, MediaAsset, Track, TrackRole
from podcast_mcp.util.batch_scope import frozen_state
from two_mic_project import write_wav

RATE = 8000


@pytest.fixture
def project(tmp_path: Path) -> EpisodeProject:
    episode = EpisodeProject.create("ep", str(tmp_path))
    rng = np.random.default_rng(7)
    for name in ("host", "guest", "whole"):
        write_wav(tmp_path / f"{name}.wav", rng.normal(0, 0.1, RATE * 6).astype(np.float32), RATE)
        episode.tracks.append(
            Track(
                id=name,
                label=name.title(),
                role=TrackRole.DIALOGUE,
                media=MediaAsset(path=f"{name}.wav", duration_sec=6.0),
            )
        )
    episode.clips = [
        Clip(id=f"{t}1", track_id=t, source_start=0, source_end=2, timeline_start=0)
        for t in ("host", "guest")
    ] + [
        Clip(id=f"{t}2", track_id=t, source_start=3, source_end=6, timeline_start=2)
        for t in ("host", "guest")
    ]
    return episode


@pytest.fixture
def layouts(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []
    real = lanes._lane_clip_placements

    def counting(episode: EpisodeProject, track: Track) -> list[tuple[Clip, lanes.Placement]]:
        seen.append(track.id)
        return real(episode, track)

    monkeypatch.setattr(lanes, "_lane_clip_placements", counting)
    return seen


WINDOWS = [(0.0, 1.0), (1.5, 2.5), (4.0, 9.0), (0.25, 0.5)]


@pytest.mark.parametrize("track_id", ["host", "whole"])
def test_windows_read_in_one_pass_match_windows_read_alone(
    project: EpisodeProject, layouts: list[str], track_id: str
) -> None:
    track = project.track_by_id(track_id)
    assert track is not None
    slow_alone = lanes.lane_window(project, track, 1.5, 2.5, RATE // 2)
    layouts.clear()
    alone = [lanes.lane_window(project, track, lo, hi, RATE) for lo, hi in WINDOWS]
    assert len(layouts) == len(WINDOWS)
    assert any(np.abs(window).max() > 0 for window in alone)

    layouts.clear()
    with frozen_state():
        together = [lanes.lane_window(project, track, lo, hi, RATE) for lo, hi in WINDOWS]
        slower = lanes.lane_window(project, track, 1.5, 2.5, RATE // 2)
    assert layouts == [track_id]
    np.testing.assert_array_equal(slow_alone, slower)
    for one, other in zip(alone, together, strict=True):
        np.testing.assert_array_equal(one, other)


def test_a_changed_lane_is_laid_out_again_after_the_pass(project: EpisodeProject) -> None:
    track = project.track_by_id("host")
    assert track is not None
    with frozen_state():
        before = lanes.lane_window(project, track, 0.0, 1.0, RATE)
        lanes.lane_clip_placements(project, track).clear()
        np.testing.assert_array_equal(before, lanes.lane_window(project, track, 0.0, 1.0, RATE))
    project.clips = [
        clip.model_copy(update={"source_start": 1.0}) if clip.id == "host1" else clip
        for clip in project.clips
    ]
    after = lanes.lane_window(project, track, 0.0, 1.0, RATE)
    assert np.abs(after - before).max() > 0.01


def test_a_cut_check_lays_each_lane_out_once(project: EpisodeProject, layouts: list[str]) -> None:
    removal = RippleRemoval.of([TrackExtent("host", 0.5, 1.9)])
    assess_cut_speech(project, removal, defaults=load_defaults())
    assert "guest" in layouts
    assert len(layouts) == len(set(layouts))

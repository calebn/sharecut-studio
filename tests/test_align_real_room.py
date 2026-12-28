"""Headsets in one reverberant room: lanes in place stay, a stepping lane lands (#5589).

On real headset recordings level envelopes read a copy's lag tens of milliseconds off for a
phrase at a time. The step solver took that for a jitter buffer's steps on lanes that shared one
clock, and the room tone of an open mic left no silence for a true step to go in.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pytest

import bleed_helpers as bh
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import align_lane_clock
from podcast_mcp.edits.conversation_align import run_conversation_align
from podcast_mcp.engines import bleed_lag_session
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.clip_timing import ClipTiming, TimingStep
from podcast_mcp.project.store import WriteGrantKind, write_grant


def _in_place(tmp_path: Path, seed: int) -> EpisodeProject:
    """Lanes that share one clock, each file a second shorter than the one before."""
    audio = {
        name: samples[: samples.size - n * bh.RATE]
        for n, (name, samples) in enumerate(bh.room(seed=seed, noise=0.0002).items())
    }
    sizes = {name: samples.size / bh.RATE for name, samples in audio.items()}
    return bh.workspace(tmp_path, audio, duration_sec=sizes).project


def _moved_sec(project: EpisodeProject) -> float:
    """The furthest any sound sits from its place in its own file."""
    at = np.arange(1.0, 2 * bh.DURATION_SEC - 5.0, 0.25)
    placed = [clip.source_to_timeline(float(sec)) for clip in project.clips for sec in at]
    return max(
        abs(put - sec)
        for put, sec in zip(placed, np.tile(at, len(project.clips)), strict=True)
        if put is not None
    )


@pytest.mark.parametrize("seed", [5, 21])
def test_lanes_in_place_do_not_move_and_a_second_run_agrees(tmp_path: Path, seed: int) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        project = _in_place(tmp_path, seed)
        for _run in range(2):
            run_conversation_align(project, defaults=load_defaults())
            assert _moved_sec(project) < 0.015


def test_false_steps_of_an_earlier_run_are_taken_back(tmp_path: Path) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        project = _in_place(tmp_path, 5)
        lane = next(clip for clip in project.clips if clip.track_id == "lana")
        lane.timing = ClipTiming(
            steps=[TimingStep(at=100.0, delta_sec=0.1)], evidence="bleed lag steps"
        )
        assert _moved_sec(project) > 0.05
        run_conversation_align(project, defaults=load_defaults())
        assert _moved_sec(project) < 0.015


@pytest.mark.parametrize("seed", [5, 21])
def test_lanes_in_place_stay_when_another_reference_reads_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    """The plan is made again on that reference, and its false steps go too."""
    solve = bleed_lag_session.solve_session

    def turned(
        recordings: Mapping[str, Any], preferred: Sequence[str], *args: Any, **kwargs: Any
    ) -> bleed_lag_session.SessionClock:
        return solve(recordings, preferred[::-1], *args, **kwargs)

    monkeypatch.setattr(bleed_lag_session, "solve_session", turned)
    with write_grant(WriteGrantKind.DISPATCHER):
        project = _in_place(tmp_path, seed)
        result = run_conversation_align(project, defaults=load_defaults())
    assert result.reference_track_id == "lana"
    assert _moved_sec(project) < 0.015


def test_steps_the_waveforms_did_not_confirm_say_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(align_lane_clock, "session_clock", lambda *_args, **_kwargs: None)
    with write_grant(WriteGrantKind.DISPATCHER):
        project = _in_place(tmp_path, 5)
        result = run_conversation_align(project, defaults=load_defaults())
    assert result.lag_segments
    assert "latency steps not confirmed by the waveforms (listen after pauses)" in result.summary()


@pytest.mark.parametrize("ppm", [0.0, 80.0])
def test_a_stepping_lane_with_room_tone_in_its_pauses_lands(tmp_path: Path, ppm: float) -> None:
    latency, step = 0.14, 0.12
    audio = bh.room(
        seed=21,
        noise=0.004,
        latency={"audra": latency},
        ppm={"audra": ppm},
        steps={"audra": step},
    )
    voice = np.tile(bh.voices(21 + 100)["audra"], 2)
    spoken = np.flatnonzero(voice)[:: bh.RATE // 2]
    late = np.flatnonzero(np.diff(np.flatnonzero(voice)) > 1.5 * bh.RATE)[::2]
    starts = np.flatnonzero(voice)[late] + bh.RATE // 2
    delay = latency + step * (np.searchsorted(starts, spoken, side="right") % 2)
    with write_grant(WriteGrantKind.DISPATCHER):
        sizes = {name: samples.size / bh.RATE for name, samples in audio.items()}
        project = bh.workspace(tmp_path, audio, duration_sec=sizes).project
        run_conversation_align(project, defaults=load_defaults())
    clips = {clip.track_id: clip for clip in project.clips}
    off = [
        (clips["audra"].source_to_timeline(sec * (1 + ppm * 1e-6) + behind) or np.nan)
        - (clips["caleb"].source_to_timeline(sec) or np.nan)
        for sec, behind in zip((spoken / bh.RATE).tolist(), delay.tolist(), strict=True)
    ]
    assert np.mean(~(np.abs(off) < 0.04)) < 0.02

"""A lane with jitter-buffer steps and clock drift together lands on the others (#5589)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

import bleed_helpers as bh
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.conversation_align import run_conversation_align
from podcast_mcp.project.store import WriteGrantKind, write_grant

LATENCY = {"caleb": 0.0, "audra": 0.1, "lana": 0.145}
SEED = 21


def _places(project, mic: str, spoken: np.ndarray, delay: np.ndarray, ppm: float) -> np.ndarray:
    clip = next(c for c in project.clips if c.track_id == mic)
    heard = (spoken + delay[spoken] + ppm * 1e-6 * spoken) / bh.RATE
    return np.array([clip.source_to_timeline(sec) or np.nan for sec in heard])


@pytest.mark.parametrize("ppm", [0.0, 80.0, -80.0])
def test_stepping_and_drifting_lane_lands_and_stays(tmp_path: Path, ppm: float) -> None:
    step = 0.2
    audio = bh.call(
        latency=LATENCY, ppm={"audra": ppm}, steps={"audra": step}, gated=("audra",), repeats=1
    )
    voice = bh.voices(SEED)["audra"]
    voice = np.concatenate([voice, voice[: voice.size // 2]])
    voiced = np.flatnonzero(voice)
    delay = np.full(voice.size, LATENCY["audra"] * bh.RATE)
    # ``bleed_helpers.call``: later from every other long silence, back at the next.
    for k, last in enumerate(np.flatnonzero(np.diff(voiced) > 1.5 * bh.RATE)[::2]):
        delay[voiced[last] + bh.RATE // 2 :] = (LATENCY["audra"] + step * (k % 2 == 0)) * bh.RATE
    spoken = voiced[np.linspace(0, voiced.size - 1, 400).astype(int)]

    with write_grant(WriteGrantKind.DISPATCHER):
        sizes = {name: samples.size / bh.RATE for name, samples in audio.items()}
        project = bh.workspace(tmp_path, audio, duration_sec=sizes).project
        run_conversation_align(project, defaults=load_defaults())
        lane = _places(project, "audra", spoken, delay, ppm)
        still = _places(project, "caleb", spoken, np.zeros(voice.size), 0.0)
        assert np.mean(np.abs(lane - still) > 0.04) < 0.02

        run_conversation_align(project, defaults=load_defaults())
        assert _places(project, "audra", spoken, delay, ppm) == pytest.approx(lane, abs=1e-6)

"""A lane align cannot check, or reads off without moving it, is named to the host (#5589)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

import bleed_helpers as bh
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.conversation_align import run_conversation_align
from podcast_mcp.project.store import WriteGrantKind, write_grant

SEED = 21


def _session(faint: float, late: float, *, others: float = 0.12) -> dict[str, np.ndarray]:
    """Three talkers; lana is gated, ``late``, and reaches the other mics at ``faint``."""
    dry = {n: np.concatenate([v, v, v[: v.size // 2]]) for n, v in bh.voices(SEED).items()}
    levels = {
        "caleb": {"caleb": 1.0, "audra": others, "lana": faint},
        "audra": {"caleb": others, "audra": 1.0, "lana": faint},
        "lana": {"caleb": 0.06, "audra": 0.15, "lana": 1.0},
    }
    rng = np.random.default_rng(SEED + 1)
    out = {}
    for mic in bh.SPEAKERS:
        heard = sum(gain * dry[voice] for voice, gain in levels[mic].items())
        heard = heard + 0.003 * rng.standard_normal(dry[mic].size)
        if mic == "lana":
            heard[dry[mic] == 0] = 0.0
            heard = np.concatenate([np.zeros(round(late * bh.RATE)), heard])
        out[mic] = heard
    return out


def _summaries(tmp_path: Path, audio: dict[str, np.ndarray], runs: int = 1) -> list[str]:
    sizes = {name: samples.size / bh.RATE for name, samples in audio.items()}
    with write_grant(WriteGrantKind.DISPATCHER):
        project = bh.workspace(tmp_path, audio, duration_sec=sizes).project
        return [
            run_conversation_align(project, defaults=load_defaults()).summary()
            for _run in range(runs)
        ]


def test_a_lane_no_other_mic_hears_is_named_as_not_checked(tmp_path: Path) -> None:
    for summary in _summaries(tmp_path, _session(0.005, 0.23), runs=2):
        assert "lana: timing not checked, no clear reading against the other mics" in summary
        assert "move the clips of one that sounds early or late" in summary


def test_a_lane_faint_bleed_reads_off_but_does_not_move_is_named(tmp_path: Path) -> None:
    for summary in _summaries(tmp_path, _session(0.006, 0.23), runs=2):
        assert "audra and lana may be about 230 ms out of step; " in summary
        assert "caleb and lana may be about 230 ms out of step (" in summary
        assert "out of step with" not in summary


@pytest.mark.parametrize("faint", [0.006, 0.01, 0.1])
def test_lanes_in_step_and_heard_get_no_timing_warning(tmp_path: Path, faint: float) -> None:
    (summary,) = _summaries(tmp_path, _session(faint, 0.0))
    assert "timing not checked" not in summary
    assert "out of step" not in summary


def test_recordings_that_share_no_sound_get_no_timing_warning(tmp_path: Path) -> None:
    audio = _session(0.0, 0.0, others=0.0)
    audio["lana"] = bh.voices(SEED)["lana"]
    (summary,) = _summaries(tmp_path, audio)
    assert "timing not checked" not in summary

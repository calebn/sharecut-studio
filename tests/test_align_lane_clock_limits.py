"""Reading each lane's clock stops on request and stays in memory on a long episode (#5589)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from textwrap import dedent

import pytest

import bleed_helpers as bh
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits import align_lane_clock
from podcast_mcp.edits.conversation_align import run_conversation_align
from podcast_mcp.engines import bleed_lag_session, bleed_latency
from podcast_mcp.project.store import WriteGrantKind, write_grant

WORKER = dedent(
    """
    import json
    import resource
    import sys

    import numpy as np

    from podcast_mcp.engines.bleed_lag_path import Blocks, Evidence, solve_path
    from podcast_mcp.engines.bleed_latency import HOP_SEC, LatencySettings

    def peak_mib():
        unit = 2**20 if sys.platform == "darwin" else 2**10
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / unit

    # Two hours: a phrase of 3 s every 4 s, searched as wide as a lane that long is.
    size, lags = round(7200 / HOP_SEC), 833
    firsts = np.arange(0, size - 800, 800)
    blocks = Blocks.of(firsts, firsts + 599, size)
    fit = np.zeros((blocks.count, lags))
    fit[:, 400:403] = -4.0
    evidence = Evidence(fit, np.full(fit.shape, 20.0), 0)
    before = peak_mib()
    path = solve_path(evidence, blocks, LatencySettings())
    print(json.dumps({"steps": path.steps, "growth_mib": peak_mib() - before}))
    """
)


def test_two_hours_of_one_lane_solve_in_budget() -> None:
    done = subprocess.run(
        [sys.executable, "-c", WORKER], check=True, capture_output=True, text=True
    )
    report = json.loads(done.stdout)
    assert report["steps"] == 0
    # Every rate's whole path at once took about 1.3 GiB here.
    assert report["growth_mib"] < 256, report


def test_reading_the_clocks_stops_when_the_run_is_cancelled(tmp_path: Path) -> None:
    calls = 0

    def cancelled_in_the_solver() -> bool:
        nonlocal calls
        calls += 1
        # One look per track while the files are read, then one before each solve.
        return calls > len(bh.SPEAKERS) + 1

    with write_grant(WriteGrantKind.DISPATCHER):
        ws = bh.workspace(tmp_path, bh.tracks(bleed={"caleb": {"audra": 0.0}}))
        with pytest.raises(RuntimeError, match="cancelled"):
            align_lane_clock.session_clock(
                ws.project, bleed_latency.DEFAULT_SETTINGS, None, cancelled_in_the_solver
            )
    assert calls == len(bh.SPEAKERS) + 2


def test_a_fault_in_the_solver_is_not_read_as_no_steps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        raise ValueError("solver fault")

    monkeypatch.setattr(bleed_lag_session, "solve_session", broken)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = bh.workspace(tmp_path, bh.tracks(bleed={"caleb": {"audra": 0.0}}))
        with pytest.raises(ValueError, match="solver fault"):
            run_conversation_align(ws.project, defaults=load_defaults())

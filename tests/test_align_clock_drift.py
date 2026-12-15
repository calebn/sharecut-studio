"""Alignment writes a drifting lane's clock rate onto its clip (#5589 part 4).

A guest recorder whose clock runs 80 ppm slow trails the host by 48 ms more at the end
of a 600 s episode than at the start. One offset can only put the lane right near its
middle; the clip's ``drift_ppm`` puts every second of it on the host's clock.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest

import bleed_helpers as bh
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.conversation_align import run_conversation_align
from podcast_mcp.engines.clips_ops import split_clip_at
from podcast_mcp.models import Clip
from podcast_mcp.models.clip_timing import ClipTiming
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace

LONG_SEC = 600.0


@pytest.fixture(autouse=True)
def _granted() -> Iterator[None]:
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def _drifting(tmp_path: Path, ppm: float, *, latency_sec: float = 0.05) -> ProjectWorkspace:
    """Audra's file runs ``ppm`` slow: dry second ``tau`` lands at file second
    ``(tau + latency) / (1 - ppm * 1e-6)``."""
    base = bh.tracks(bleed={"caleb": {"audra": 0.0}, "lana": {"audra": 0.0}}, gated=("audra",))
    audio = {k: np.concatenate([v, v, v[: v.size // 2]]) for k, v in base.items()}
    index = np.arange(audio["audra"].size)
    late = (latency_sec + ppm * 1e-6 * (index / bh.RATE)) * bh.RATE
    audio["audra"] = np.interp(index - late, index, audio["audra"], left=0.0)
    return bh.workspace(tmp_path, audio, duration_sec=LONG_SEC)


def _audra(ws: ProjectWorkspace) -> Clip:
    return next(c for c in ws.project.clips if c.track_id == "audra")


@pytest.mark.parametrize("ppm", [80.0, -80.0])
def test_align_writes_a_drifting_lanes_rate_and_holds_it_on_rerun(
    tmp_path: Path, ppm: float
) -> None:
    ws = _drifting(tmp_path, ppm)

    result = run_conversation_align(ws.project, defaults=load_defaults())

    plan = next(p for p in result.plans if p.track_id == "audra")
    assert plan.method == "bleed_lag"
    assert "clock drift" in (plan.detail or "")
    clip = _audra(ws)
    assert clip.timing is not None and not clip.timing.steps
    assert clip.timing.drift_ppm == pytest.approx(-ppm, abs=8.0)
    # Every second of the lane on the host's clock: file second s belongs at
    # s * (1 - ppm * 1e-6) - latency. Off by at most a few ms anywhere, where one offset
    # would leave 24 ms at each end.
    for file_sec in (5.0, 150.0, 300.0, 450.0, 590.0):
        want = file_sec * (1 - ppm * 1e-6) - 0.05
        assert clip.source_to_timeline(file_sec) == pytest.approx(want, abs=0.006)

    # The steady lanes stay steady though the drifting lane's pairs carry its slope.
    assert all(c.timing is None for c in ws.project.clips if c.track_id != "audra")

    placed = (clip.source_start, clip.source_end, clip.timeline_start, clip.timing)
    again = run_conversation_align(ws.project, defaults=load_defaults())
    kept = next(p for p in again.plans if p.track_id == "audra")
    assert kept.method in ("bleed_lag", "bleed_lag_kept")
    clip = _audra(ws)
    assert (clip.source_start, clip.source_end, clip.timeline_start, clip.timing) == placed


def test_a_steady_lane_gets_no_rate_and_a_drifting_clip_keeps_its_rate_when_moved(
    tmp_path: Path,
) -> None:
    steady = bh.workspace(
        tmp_path / "steady",
        bh.tracks(
            bleed={"caleb": {"audra": 0.0}, "lana": {"audra": 0.0}},
            latency={"audra": 0.12},
            gated=("audra",),
        ),
    )
    run_conversation_align(steady.project, defaults=load_defaults())
    assert _audra(steady).timing is None

    # A clip that already carries the right rate, then lands 60 ms late: the move keeps it.
    ws = _drifting(tmp_path / "moved", 80.0)
    run_conversation_align(ws.project, defaults=load_defaults())
    clip = _audra(ws)
    rate = clip.timing
    assert isinstance(rate, ClipTiming)
    clip.timeline_start += 0.06
    ws.save()

    run_conversation_align(ws.project, defaults=load_defaults())

    clip = _audra(ws)
    assert clip.timing is not None
    assert clip.timing.drift_ppm == pytest.approx(rate.drift_ppm, abs=3.0)
    assert clip.source_to_timeline(300.0) == pytest.approx(300.0 * (1 - 80e-6) - 0.05, abs=0.006)


def test_every_clip_of_a_split_drifting_lane_goes_on_the_line(tmp_path: Path) -> None:
    # Three 200 s clips each drift only 16 ms, under the deadband; the lane drifts 48 ms.
    ws = _drifting(tmp_path, 80.0)
    defaults = load_defaults()
    whole = _audra(ws)
    first, rest = split_clip_at(whole, 200.0, defaults=defaults)
    middle, last = split_clip_at(rest, 400.0, defaults=defaults)
    ws.project.clips = [c for c in ws.project.clips if c.id != whole.id] + [first, middle, last]
    ws.save()

    run_conversation_align(ws.project, defaults=defaults)

    pieces = sorted(
        (c for c in ws.project.clips if c.track_id == "audra"), key=lambda c: c.timeline_start
    )
    assert len(pieces) == 3
    for clip in pieces:
        assert clip.timing is not None
        assert clip.timing.drift_ppm == pytest.approx(-80.0, abs=8.0)
        mid = (clip.source_start + clip.source_end) / 2
        for file_sec in (clip.source_start + 1.0, mid, clip.source_end - 1.0):
            want = file_sec * (1 - 80e-6) - 0.05
            assert clip.source_to_timeline(file_sec) == pytest.approx(want, abs=0.006)

"""An edge dragged to its wall stops there also when the recorder's clock drifted (#1449)."""

from __future__ import annotations

from pathlib import Path

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.ripple import apply_trim_geometry, plan_trim
from podcast_mcp.models import Clip, EditMode, load_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.boundary import TrimBoundaryTarget, boundary_context
from podcast_mcp.services.document_sync.handlers import edits as handlers
from test_timed_clip_step_stop import _built, _project

pytestmark = pytest.mark.unscoped_ok


def _clip(clip_id: str, start: float, end: float, at: float, drift_ppm: float) -> Clip:
    data = {
        "id": clip_id,
        "track_id": "host",
        "source_start": start,
        "source_end": end,
        "timeline_start": at,
        "timing": {"steps": [], "drift_ppm": drift_ppm} if drift_ppm else None,
    }
    return Clip.model_validate(data)


def _dragged(path: Path, edge: str, sec: float) -> list[Clip]:
    target = TrimBoundaryTarget(clip_id="a", edge=edge, mode=EditMode.GAP)
    token = boundary_context(
        ProjectWorkspace.open(path).project, target, defaults=load_defaults()
    ).token
    params = {
        "clip_id": "a",
        "edge": edge,
        "source_sec": sec,
        "mode": "gap",
        "expected_token": token,
    }
    handlers.trim_clip_edge(ProjectWorkspace.open(path), params)
    return load_project(path).clips


@pytest.mark.parametrize("drift_ppm", [-80.0, 0.0, 80.0])
def test_a_start_dragged_all_the_way_out_stops_at_zero(
    minimal_project: Path, drift_ppm: float
) -> None:
    path = _built(minimal_project, [_clip("a", 30, 40, 20, drift_ppm)])
    [clip] = _dragged(path, "in", 0.0)
    assert clip.timeline_start == pytest.approx(0.0, abs=1e-9)
    assert clip.timeline_end == pytest.approx(20 + 10 * (1 + drift_ppm * 1e-6))


@pytest.mark.parametrize("drift_ppm", [-80.0, 0.0, 80.0])
def test_an_end_dragged_all_the_way_out_stops_at_the_next_clip(
    minimal_project: Path, drift_ppm: float
) -> None:
    clips = [_clip("a", 5, 15, 0, drift_ppm), _clip("b", 50, 58, 30, 0)]
    clip, following = _dragged(_built(minimal_project, clips), "out", 60.0)
    assert clip.timeline_end == pytest.approx(following.timeline_start, abs=1e-9)


@pytest.mark.parametrize("at", [0.1, 0.3, 0.7, 1.1])
@pytest.mark.parametrize("start", [1.2, 1.3, 2.4, 2.9])
def test_rounding_never_puts_the_dragged_start_before_zero(at: float, start: float) -> None:
    for drift_ppm in (0.0, 37.0, -53.0):
        project = _project([_clip("a", start, 9, at, drift_ppm)])
        plan = plan_trim(project, "a", "in", 0.0, EditMode.GAP)
        apply_trim_geometry(project, plan, defaults=load_defaults())
        assert 0.0 <= project.clips[0].timeline_start < 1e-9

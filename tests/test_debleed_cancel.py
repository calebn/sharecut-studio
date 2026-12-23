"""Cancel and progress reach the de-bleed block loop from both entry routes (#6590)."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from debleed_support import BLOCKS, block_project
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.engines import debleed_hybrid
from podcast_mcp.engines.debleed_hybrid import HybridDebleedResult
from podcast_mcp.pipeline.runner import PipelineRunner
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.debleed_prepare import prepare_debleed
from podcast_mcp.util.hardware import cpu_only_profile, use_hardware_profile
from podcast_mcp.util.progress import CancelledProgress, NullProgress


@pytest.fixture(autouse=True)
def _one_core() -> Iterator[None]:
    with use_hardware_profile(cpu_only_profile(1)):
        yield


@pytest.fixture
def computed(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    blocks: list[int] = []

    def passthrough(_ctx, tracks) -> HybridDebleedResult:
        blocks.append(len(blocks))
        return HybridDebleedResult(
            tracks=dict(tracks), stage2_regime="spectral_only", couplings={}, spectral_reports=()
        )

    monkeypatch.setattr(debleed_hybrid, "run_hybrid_block", passthrough)
    return blocks


def _from_studio(path: Path, cancel_check: Callable[[], bool], progress=None) -> None:
    prepare_debleed(
        ProjectWorkspace.open(path),
        "DebleedTracks",
        {"force": True},
        cancel_check=cancel_check,
        progress=progress,
    )


def _from_pipeline(path: Path, cancel_check: Callable[[], bool], progress=None) -> None:
    ws = ProjectWorkspace.open(path)
    PipelineRunner(defaults=load_defaults()).run(
        ws.project, only_step="debleed_tracks", cancel_check=cancel_check, progress=progress
    )


@pytest.mark.parametrize("route", [_from_studio, _from_pipeline])
def test_cancel_during_the_block_loop_stops_before_the_next_block(
    tmp_path: Path, computed: list[int], route: Callable
) -> None:
    path = block_project(tmp_path / "ep")
    with pytest.raises(CancelledProgress):
        route(path, lambda: bool(computed))
    assert computed == [0]
    assert not list((path.parent / "artifacts" / "debleed").iterdir())


class _Messages(NullProgress):
    def __init__(self) -> None:
        self.seen: list[str] = []

    def message(self, task_id: str, text: str, *, phase: str | None = None) -> None:
        self.seen.append(text)


@pytest.mark.parametrize("route", [_from_studio, _from_pipeline])
def test_every_folded_block_is_reported(
    tmp_path: Path, computed: list[int], route: Callable
) -> None:
    progress = _Messages()
    route(block_project(tmp_path / "ep"), lambda: False, progress)
    assert [m for m in progress.seen if "block" in m] == [
        f"Removing bleed, block {done} of {BLOCKS}" for done in range(1, BLOCKS + 1)
    ]
    assert len(computed) == BLOCKS

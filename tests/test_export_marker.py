"""An export's marker tells every process that the export folder is being written (#2806)."""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast

import pytest

from podcast_mcp.clips.social import export_social_clips
from podcast_mcp.export.episode import export_episode_deliverables
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.pipeline.export_variant import export_variant_bundle
from podcast_mcp.util import export_marker as marker_module
from podcast_mcp.util.export_marker import (
    STALE_MARKER_SEC,
    export_in_progress,
    export_marker,
    export_markers_dir,
)


@pytest.fixture
def project(tmp_path: Path) -> EpisodeProject:
    proj = EpisodeProject.create("ep", str(tmp_path))
    proj.ensure_dirs()
    return proj


def _markers(project: EpisodeProject) -> list[Path]:
    return sorted(export_markers_dir(project.workspace_path()).glob("*.lock"))


def test_an_export_is_seen_while_it_writes_and_leaves_no_marker(project) -> None:
    workspace = project.workspace_path()
    assert export_in_progress(workspace) is False

    with export_marker(project):
        assert export_in_progress(workspace) is True
        assert len(_markers(project)) == 1

    assert export_in_progress(workspace) is False
    assert _markers(project) == []


def test_two_exports_hold_markers_at_once_without_waiting(project) -> None:
    started = time.monotonic()
    with export_marker(project), export_marker(project):
        assert len(_markers(project)) == 2
        assert export_in_progress(project.workspace_path()) is True
    assert time.monotonic() - started < 1.0
    assert export_in_progress(project.workspace_path()) is False


_HOLDER = textwrap.dedent(
    """
    import sys, time
    from filelock import FileLock
    lock = FileLock(sys.argv[1], thread_local=False)
    lock.acquire(timeout=5)
    print("held", flush=True)
    time.sleep(60)
    """
)


@contextmanager
def _held_in_another_process(marker: Path):
    marker.parent.mkdir(parents=True, exist_ok=True)
    child = subprocess.Popen(
        [sys.executable, "-c", _HOLDER, str(marker)], stdout=subprocess.PIPE, text=True
    )
    try:
        assert child.stdout is not None
        assert child.stdout.readline().strip() == "held"
        yield child
    finally:
        child.kill()
        child.wait(timeout=10)


def test_an_export_in_another_process_is_seen_and_its_leftover_marker_is_swept(project) -> None:
    workspace = project.workspace_path()
    marker = export_markers_dir(workspace) / "4242-other.lock"

    with _held_in_another_process(marker):
        assert export_in_progress(workspace) is True

    assert export_in_progress(workspace) is False
    if marker.exists():
        # A killed export leaves its file. A young one may be an export about to lock it.
        assert export_in_progress(workspace) is False
        assert marker.exists()
        old = time.time() - STALE_MARKER_SEC - 1
        os.utime(marker, (old, old))
        assert export_in_progress(workspace) is False
        assert not marker.exists()


def test_an_export_still_runs_when_its_marker_cannot_be_made(project, monkeypatch) -> None:
    def refuse(_path):
        raise PermissionError("read-only artifacts")

    monkeypatch.setattr(marker_module, "exclusive_file_lock", refuse)
    ran = []
    with export_marker(project):
        ran.append(True)

    assert ran == [True]
    assert export_in_progress(project.workspace_path()) is False


class _Marked(Exception):
    pass


@pytest.mark.parametrize(
    "export",
    [export_episode_deliverables, export_social_clips, export_variant_bundle],
    ids=["episode", "social_clips", "variant"],
)
def test_every_export_of_the_folder_holds_a_marker(project, monkeypatch, export) -> None:
    seen: list[EpisodeProject] = []

    @contextmanager
    def recording(marked: EpisodeProject):
        seen.append(marked)
        raise _Marked
        yield

    monkeypatch.setattr(marker_module, "export_marker", recording)

    with pytest.raises(_Marked):
        cast(Any, export)(project, None, None, None, None, None)

    assert seen == [project]

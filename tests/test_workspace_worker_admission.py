from concurrent.futures import Future
from threading import Event

import pytest

from podcast_mcp.engines import waveform_pyramid
from podcast_mcp.services.jobs.manager import JobManager
from podcast_mcp.util.workspace_admission import (
    WorkspaceBusyError,
    capture_workspace,
    exclusive_relocation,
    operation,
)


def test_running_job_keeps_its_workspace_admitted(minimal_project, tmp_path, monkeypatch):
    workspace = capture_workspace(minimal_project.parent)
    entered, finish = Event(), Event()
    manager = JobManager()

    def run(_job):
        with operation(workspace):
            entered.set()
            assert finish.wait(15)

    monkeypatch.setattr(manager, "_run_job", run)
    manager.start_render_preview(minimal_project)
    try:
        assert entered.wait(15)
        with (
            pytest.raises(WorkspaceBusyError),
            exclusive_relocation(workspace, tmp_path / "elsewhere", timeout=0),
        ):
            pytest.fail("relocation entered while a render job was running")
    finally:
        finish.set()
    with exclusive_relocation(workspace, tmp_path / "elsewhere", timeout=5):
        pass


def test_cancelled_queued_waveform_releases_its_admission(minimal_project, tmp_path, monkeypatch):
    workspace = capture_workspace(minimal_project.parent)
    work = Future()

    class PendingPool:
        def submit(self, _target, *_args):
            return work

    monkeypatch.setattr(waveform_pyramid, "_pyramid_pool", PendingPool)
    key = "6" * 20
    slug = "track-host"
    out = waveform_pyramid.pyramid_path(minimal_project.parent / "artifacts" / "peaks", slug, key)
    audio = minimal_project.parent / "raw" / "host.wav"
    assert waveform_pyramid.schedule_pyramid_build(
        "track:host", key, audio, out, workspace=workspace
    )
    try:
        assert waveform_pyramid.pyramid_build_pending(slug, key)
        with (
            pytest.raises(WorkspaceBusyError),
            exclusive_relocation(workspace, tmp_path / "elsewhere", timeout=0),
        ):
            pytest.fail("relocation entered while a waveform build was queued")
    finally:
        assert work.cancel()
    assert not waveform_pyramid.pyramid_build_pending(slug, key)
    with exclusive_relocation(workspace, tmp_path / "elsewhere", timeout=0):
        pass

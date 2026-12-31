import sys
import threading

import pytest

from podcast_mcp.services.jobs import job_threads
from podcast_mcp.services.jobs.manager import JobManager
from podcast_mcp.util import process
from podcast_mcp.util.binaries import resolve_ffmpeg
from podcast_mcp.util.parallel import map_in_order, run_parallel
from podcast_mcp.util.progress import CancelledProgress


def _ffmpeg():
    return process.popen(
        [
            resolve_ffmpeg(),
            "-nostdin",
            "-re",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=d=30",
            "-f",
            "null",
            "-",
        ],
        stderr=process.DEVNULL,
    )


def test_shutdown_spares_unrelated_ffmpeg_and_another_managers_job(minimal_project, monkeypatch):
    first, second = JobManager(), JobManager()
    started = {first: threading.Event(), second: threading.Event()}

    def render(self, _job, _reporter):
        with _ffmpeg() as child:
            started[self].set()
            child.wait()
        raise CancelledProgress("cancelled")

    monkeypatch.setattr(JobManager, "_execute_job", render)
    monkeypatch.setattr(job_threads, "SHUTDOWN_WAIT_S", 0.1)
    try:
        stopping = first.start_analyze(minimal_project, apply=False)
        assert started[first].wait(10)
        continuing = second.start_analyze(minimal_project, apply=False)
        assert started[second].wait(10)
        with _ffmpeg() as unrelated:
            try:
                first.close()
                assert stopping.status == "cancelled"
                with pytest.raises(process.TimeoutExpired):
                    unrelated.wait(timeout=0.3)
                assert continuing.status == "running"
            finally:
                unrelated.kill()
    finally:
        first.close()
        second.close()


def test_shutdown_prevents_a_job_launching_another_program_after_kill(
    minimal_project, monkeypatch, tmp_path
):
    started = threading.Event()
    output = tmp_path / "late"

    def render(_self, _job, _reporter):
        with _ffmpeg() as child:
            started.set()
            child.wait()
        process.run(
            [sys.executable, "-c", "from pathlib import Path; Path('late').touch()"], cwd=tmp_path
        )
        raise CancelledProgress("cancelled")

    monkeypatch.setattr(JobManager, "_execute_job", render)
    monkeypatch.setattr(job_threads, "SHUTDOWN_WAIT_S", 0.1)
    jobs = JobManager()
    job = jobs.start_analyze(minimal_project, apply=False)
    assert started.wait(10)
    jobs.close()
    assert job.status == "cancelled"
    assert not output.exists()


@pytest.mark.parametrize("batch", [run_parallel, map_in_order])
def test_shutdown_stops_programs_in_job_workers(minimal_project, monkeypatch, batch):
    started = threading.Event()
    children = []

    def decode(_item):
        with _ffmpeg() as child:
            children.append(child)
            started.set()
            child.wait()

    def render(_self, _job, _reporter):
        batch([1, 2], decode, max_workers=2)
        raise CancelledProgress("cancelled")

    monkeypatch.setattr(JobManager, "_execute_job", render)
    monkeypatch.setattr(job_threads, "SHUTDOWN_WAIT_S", 0.1)
    jobs = JobManager()
    job = jobs.start_analyze(minimal_project, apply=False)
    try:
        assert started.wait(10)
        jobs.close()
        assert job.status == "cancelled"
    finally:
        for child in children:
            child.kill()

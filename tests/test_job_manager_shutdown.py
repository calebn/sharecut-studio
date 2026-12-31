import os
import subprocess
import sys
import threading
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.bind import build_gui_server, exclusive_listen_socket
from podcast_mcp.gui.server import create_app
from podcast_mcp.services.jobs import JobSlotBusyError, job_threads
from podcast_mcp.services.jobs.manager import JobManager
from podcast_mcp.util import process
from podcast_mcp.util.progress import CancelledProgress


def test_studio_shutdown_cancels_its_jobs_and_waits_for_their_threads(minimal_project, monkeypatch):
    def until_cancelled(_self, job, _reporter):
        while not job.cancel_requested:
            threading.Event().wait(0.01)
        raise CancelledProgress("cancelled")

    monkeypatch.setattr(JobManager, "_execute_job", until_cancelled)
    app = create_app(served_project=minimal_project)
    with TestClient(app):
        job = app.state.jobs.start_analyze(minimal_project, apply=False)
    try:
        assert f"pipeline-job-{job.id}" not in {thread.name for thread in threading.enumerate()}
        assert job.status == "cancelled"
    finally:
        job.cancel_requested = True


def test_shutdown_kills_the_program_of_a_job_that_ignores_the_cancel(minimal_project, monkeypatch):
    started = threading.Event()

    def inside_a_long_program(_self, _job, _reporter):
        with process.popen([sys.executable, "-c", "import time; time.sleep(60)"]) as child:
            started.set()
            child.wait()
        raise CancelledProgress("cancelled")

    monkeypatch.setattr(JobManager, "_execute_job", inside_a_long_program)
    monkeypatch.setattr(job_threads, "SHUTDOWN_WAIT_S", 0.1)
    jobs = JobManager()
    job = jobs.start_analyze(minimal_project, apply=False)
    assert started.wait(10)
    jobs.close()
    assert job.status == "cancelled"


@pytest.mark.skipif(not hasattr(os, "getpgid"), reason="process groups are POSIX")
def test_a_job_program_stays_in_the_servers_process_group(minimal_project, monkeypatch):
    groups = []

    def starts_a_program(_self, _job, _reporter):
        with process.popen([sys.executable, "-c", "import time; time.sleep(60)"]) as child:
            groups.append(os.getpgid(child.pid))
            child.kill()
        raise CancelledProgress("cancelled")

    monkeypatch.setattr(JobManager, "_execute_job", starts_a_program)
    jobs = JobManager()
    jobs.start_analyze(minimal_project, apply=False)
    jobs.close()
    assert groups == [os.getpgrp()]


def test_server_stop_cancels_the_job_an_open_event_stream_waits_for(minimal_project, monkeypatch):
    def until_cancelled(_self, job, _reporter):
        while not job.cancel_requested:
            threading.Event().wait(0.01)
        raise CancelledProgress("cancelled")

    monkeypatch.setattr(JobManager, "_execute_job", until_cancelled)
    app = create_app(served_project=minimal_project)
    sock = exclusive_listen_socket("127.0.0.1", 0)
    server = build_gui_server(app, sock, log_level="warning")
    serving = threading.Thread(target=server.run, kwargs={"sockets": [sock]})
    serving.start()
    try:
        deadline = time.monotonic() + 30
        while not server.started:
            assert time.monotonic() < deadline
            serving.join(0.02)
            assert serving.is_alive()
        job = app.state.jobs.start_analyze(minimal_project, apply=False)
        url = f"http://127.0.0.1:{sock.getsockname()[1]}/api/pipeline/events?job_id={job.id}"
        with httpx.stream("GET", url, timeout=30) as events:
            lines = events.iter_lines()
            next(lines)
            server.should_exit = True
            list(lines)
        serving.join(30)
        assert not serving.is_alive()
        assert job.status == "cancelled"
    finally:
        for job in app.state.jobs.slot_jobs():
            job.cancel_requested = True
        server.should_exit = True
        serving.join(30)
        sock.close()


def test_shutdown_refuses_submissions_while_waiting_for_a_job(minimal_project, monkeypatch):
    jobs = JobManager()
    cancelling = threading.Event()
    finish = threading.Event()

    def until_cancelled(job, _reporter):
        while not job.cancel_requested:
            threading.Event().wait(0.01)
        cancelling.set()
        finish.wait(5)
        raise CancelledProgress("cancelled")

    monkeypatch.setattr(jobs, "_execute_job", until_cancelled)
    monkeypatch.setattr(jobs, "_invoke_bootstrap", lambda *_args, **_kwargs: {"ok": True})
    jobs.start_analyze(minimal_project, apply=False)
    closer = threading.Thread(target=jobs.close)
    closer.start()
    try:
        assert cancelling.wait(5)
        with pytest.raises(JobSlotBusyError):
            jobs.start_bootstrap(components=["whisper"])
    finally:
        finish.set()
        closer.join(5)
    assert not closer.is_alive()
    monkeypatch.setattr(jobs, "_execute_job", lambda *_: ("Done", None))
    with pytest.raises(JobSlotBusyError):
        jobs.start_analyze(minimal_project, apply=False)


def test_close_cancels_bootstrap_and_rejects_another_download(monkeypatch):
    jobs = JobManager()
    downloading = threading.Event()
    stop = threading.Event()

    def download(_components, *, cancel_check, **_kwargs):
        downloading.set()
        while not cancel_check() and not stop.wait(0.01):
            pass
        return {"ok": True}

    monkeypatch.setattr(jobs, "_invoke_bootstrap", download)
    job, _ = jobs.start_bootstrap(components=["whisper"])
    try:
        assert downloading.wait(5)
        jobs.close()
        assert job.status == "cancelled"
        with pytest.raises(JobSlotBusyError):
            jobs.start_bootstrap(components=["whisper"])
    finally:
        stop.set()


def test_interpreter_waits_for_pipeline_cleanup_after_the_server_stops():
    script = """
import threading
from podcast_mcp.services.jobs import Job, job_threads

def transcribe(job):
    threading.main_thread().join()
    print("decoder returned", flush=True)

job_threads.SHUTDOWN_WAIT_S = job_threads.KILLED_WAIT_S = 0
threads = job_threads.JobThreads()
threads.start(transcribe, Job(id="transcribe", kind="pipeline"))
threads.join()
"""
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=30, check=True
    )
    assert "decoder returned" in result.stdout

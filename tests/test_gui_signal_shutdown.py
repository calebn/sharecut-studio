from __future__ import annotations

import os
import subprocess
import sys

import pytest

_DOUBLE_INTERRUPT = """
import asyncio
import os
import signal
import sys
from contextlib import asynccontextmanager
from types import SimpleNamespace

from fastapi import FastAPI

from podcast_mcp.gui.bind import run_gui_server


@asynccontextmanager
async def lifespan(app):
    asyncio.get_running_loop().call_soon(signal.raise_signal, signal.SIGINT)
    yield
    print("cleanup completed")


def interrupt(phase):
    if sys.argv[1] == phase:
        print(phase)
        os.kill(os.getpid(), signal.SIGINT)


app = FastAPI(lifespan=lifespan)
app.state.jobs = SimpleNamespace(
    close=lambda: interrupt("closing jobs"),
    wait_for_pipeline_exit=lambda: interrupt("waiting for decoder"),
)
run_gui_server(app, host="127.0.0.1", port=0, log_level="warning")
"""


@pytest.mark.skipif(not hasattr(os, "getuid"), reason="POSIX signal delivery")
@pytest.mark.parametrize("phase", ["closing jobs", "waiting for decoder"])
def test_second_interrupt_during_job_shutdown_still_cleans_up(phase: str) -> None:
    done = subprocess.run(
        [sys.executable, "-c", _DOUBLE_INTERRUPT, phase],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    lines = done.stdout.splitlines()
    assert lines.count("cleanup completed") == 1, done.stderr
    assert lines.count(phase) == 1
    if phase == "waiting for decoder":
        assert lines.index("cleanup completed") < lines.index(phase)
    assert "Traceback" not in done.stderr
    assert done.returncode == 130


@pytest.mark.parametrize("slot", ["pipeline", "bootstrap"])
def test_server_drains_events_even_if_the_job_stays_running(slot, monkeypatch):
    import threading
    import time

    import httpx

    from podcast_mcp.gui.bind import build_gui_server, exclusive_listen_socket
    from podcast_mcp.gui.server import create_app
    from podcast_mcp.services.jobs import Job

    app = create_app()
    if slot == "bootstrap":
        job = Job.bootstrap("download", ["rnnoise"])
        monkeypatch.setattr(app.state.jobs, "get_bootstrap_job", lambda job_id=None: job)
    else:
        job = Job("analysis")
        monkeypatch.setattr(app.state.jobs, "get_job", lambda job_id=None: job)
    job.status = "running"

    with exclusive_listen_socket("127.0.0.1", 0) as sock:
        server = build_gui_server(app, sock, log_level="warning")
        serving = threading.Thread(target=server.run, kwargs={"sockets": [sock]})
        serving.start()
        try:
            deadline = time.monotonic() + 30
            while not server.started:
                assert time.monotonic() < deadline
                serving.join(0.02)
                assert serving.is_alive()
            url = f"http://127.0.0.1:{sock.getsockname()[1]}/api/{slot}/events?job_id={job.id}"
            with httpx.stream("GET", url, timeout=30) as events:
                events.raise_for_status()
                lines = events.iter_lines()
                assert job.id in next(lines)
                server.should_exit = True
                serving.join(5)
                assert not serving.is_alive()
                assert all('"done"' not in line for line in lines)
        finally:
            job.status = "cancelled"
            server.should_exit = True
            serving.join(30)

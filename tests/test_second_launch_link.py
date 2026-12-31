"""Launching again against a running network Studio: its own link, or a plain refusal (#2168)."""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from podcast_mcp.gui.bind import exclusive_listen_socket
from podcast_mcp.models import EpisodeProject, save_project
from podcast_mcp.services.app import ensure_local_tls_cert, ensure_viewer, studio_host_path

pytestmark = pytest.mark.timeout(120)

RUNNING_TOKEN = "token-of-the-running-studio"


def _project(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    project = EpisodeProject.create("episode", str(folder))
    project.ensure_dirs()
    return save_project(project)


def _free_port() -> int:
    sock = exclusive_listen_socket("0.0.0.0", 0)
    try:
        return int(sock.getsockname()[1])
    finally:
        sock.close()


@contextlib.contextmanager
def _network_studio(project: Path, *, tls: bool = False) -> Iterator[int]:
    """A Studio on every interface in its own process, so it alone holds its session token."""
    port = _free_port()
    argv = [sys.executable, "-m", "podcast_mcp.gui.serve", "--host", "0.0.0.0"]
    argv += ["--port", str(port), "--project", str(project)]
    if tls:
        cert = ensure_local_tls_cert("0.0.0.0")
        argv += ["--tls", "--ssl-certfile", str(cert.certfile)]
        argv += ["--ssl-keyfile", str(cert.keyfile)]
    proc = subprocess.Popen(
        argv,
        env={**os.environ, "PODCAST_SESSION_TOKEN": RUNNING_TOKEN},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        deadline = time.monotonic() + 60
        tick = threading.Event()
        while not studio_host_path(project).exists():
            assert proc.poll() is None, "Studio exited"
            assert time.monotonic() < deadline, "Studio did not announce itself"
            tick.wait(0.05)
        yield port
    finally:
        proc.terminate()
        proc.wait(30)


def _token(url: str) -> list[str]:
    return parse_qs(urlsplit(url).query).get("session_token", [])


@pytest.mark.parametrize("tls", [False, True], ids=["http", "https"])
def test_second_launch_returns_the_running_studios_token(tmp_path: Path, tls: bool) -> None:
    project = _project(tmp_path / "episode")
    with _network_studio(project, tls=tls) as port:
        result = ensure_viewer(project, host="0.0.0.0", port=port, open_browser=False, tls=tls)

    assert result.ok, result.error
    assert result.already_running
    assert _token(result.url) == [RUNNING_TOKEN]
    if result.network_url is not None:
        assert _token(result.network_url) == [RUNNING_TOKEN]


def test_second_launch_for_another_project_gives_no_link(tmp_path: Path) -> None:
    served = _project(tmp_path / "served")
    other = _project(tmp_path / "other")
    with _network_studio(served) as port:
        result = ensure_viewer(other, host="0.0.0.0", port=port, open_browser=False)

    assert not result.ok
    assert result.url == ""
    assert result.network_url is None
    assert result.error is not None
    assert "Use the link the first launch printed" in result.error

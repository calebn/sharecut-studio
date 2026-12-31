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
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.gui.bind import exclusive_listen_socket
from podcast_mcp.gui.server import create_app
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
    assert "use the link the first launch printed" in result.error


def test_foreground_second_launch_prints_the_running_studios_link(tmp_path: Path) -> None:
    project = _project(tmp_path / "episode")
    with _network_studio(project) as port:
        result = CliRunner().invoke(
            app,
            [
                "gui",
                "--project",
                str(project),
                "--host",
                "0.0.0.0",
                "--port",
                str(port),
                "--no-open",
            ],
        )

    assert result.exit_code == 1
    assert "already running" in result.output
    links = [line.split(" ")[-1] for line in result.output.splitlines() if "http://" in line]
    assert links
    assert all(_token(link) == [RUNNING_TOKEN] for link in links)


@pytest.mark.parametrize(
    ("headers", "peer", "status"),
    [
        ({}, "127.0.0.1", 401),
        ({"X-Sharecut-Handoff-Token": "wrong"}, "127.0.0.1", 401),
        ({"x-sharecut-relayed": "1"}, "127.0.0.1", 403),
        ({}, "192.168.1.20", 403),
        ({"X-Sharecut-Handoff-Token": "handoff"}, "127.0.0.1", 200),
    ],
    ids=["no-token", "wrong-token", "relayed", "network-peer", "local"],
)
def test_the_session_token_is_given_to_this_computer_only(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    headers: dict[str, str],
    peer: str,
    status: int,
) -> None:
    monkeypatch.setenv("PODCAST_SESSION_TOKEN", RUNNING_TOKEN)
    project = _project(tmp_path / "episode")
    studio = create_app(served_project=project, bind_host="0.0.0.0")
    studio.state.studio_host.token = "handoff"
    if peer != "127.0.0.1" or "x-sharecut-relayed" in headers:
        headers = {**headers, "X-Sharecut-Handoff-Token": "handoff"}

    response = TestClient(studio, client=(peer, 1234)).get(
        "/api/handoff/page-token", params={"project": str(project)}, headers=headers
    )

    assert response.status_code == status
    assert (RUNNING_TOKEN in response.text) == (status == 200)


def test_a_studio_on_one_network_address_refuses_its_own_address(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The other handoff routes accept this peer; the session token stays loopback only."""
    monkeypatch.setenv("PODCAST_SESSION_TOKEN", RUNNING_TOKEN)
    project = _project(tmp_path / "episode")
    studio = create_app(served_project=project, bind_host="192.168.1.20")
    studio.state.studio_host.listen_host = "192.168.1.20"
    client = TestClient(studio, client=("192.168.1.20", 1234))
    params = {"project": str(project)}
    headers = {"X-Sharecut-Handoff-Token": studio.state.studio_host.token}

    ping = client.get("/api/handoff/ping", params=params, headers=headers)
    response = client.get("/api/handoff/page-token", params=params, headers=headers)

    assert ping.status_code == 200
    assert response.status_code == 403
    assert RUNNING_TOKEN not in response.text


def test_a_loopback_studio_has_no_session_token_to_give(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_SESSION_TOKEN", RUNNING_TOKEN)
    project = _project(tmp_path / "episode")
    studio = create_app(served_project=project, bind_host="127.0.0.1")

    response = TestClient(studio, client=("127.0.0.1", 1234)).get(
        "/api/handoff/page-token",
        params={"project": str(project)},
        headers={"X-Sharecut-Handoff-Token": studio.state.studio_host.token},
    )

    assert response.json()["session_token"] is None

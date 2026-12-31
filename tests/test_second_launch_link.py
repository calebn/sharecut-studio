"""Launching again against a running network Studio: its own link, or a plain refusal (#2168)."""

from __future__ import annotations

import contextlib
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import MagicMock
from urllib.parse import parse_qs, urlsplit

import pytest
import uvicorn
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.gui.bind import exclusive_listen_socket
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import EpisodeProject, save_project
from podcast_mcp.models.actor import AgentSlug, HostAgent, acting_as, without_actor
from podcast_mcp.services.app import (
    GuiLaunchResult,
    ensure_local_tls_cert,
    ensure_viewer,
    studio_host_path,
)
from podcast_mcp.services.app.studio_host import running_page_session
from podcast_mcp.services.collaboration import (
    grant_delegated_sharing_approval,
    launch_scope_key,
    launch_viewer_for_sharing,
)
from podcast_mcp.services.document_sync import submit_host_command_result
from podcast_mcp.util.bind_address import bind_covers

pytestmark = pytest.mark.timeout(120)

RUNNING_TOKEN = "token-of-the-running-studio"
ASSISTANT = HostAgent(AgentSlug("assistant"), "mcp:assistant")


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
def _network_studio(project: Path, *, tls: bool = False, host: str = "0.0.0.0") -> Iterator[int]:
    """A network Studio in its own process, so it alone holds its session token."""
    port = _free_port()
    argv = [sys.executable, "-m", "podcast_mcp.gui.serve", "--host", host]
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


@contextlib.contextmanager
def _studio_in_this_process(project: Path) -> Iterator[int]:
    studio = create_app(served_project=project, bind_host="0.0.0.0")
    sock = exclusive_listen_socket("0.0.0.0", 0)
    studio.state.listen_port = sock.getsockname()[1]
    studio.state.listen_host = sock.getsockname()[0]
    server = uvicorn.Server(uvicorn.Config(studio, log_level="warning"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 30
        tick = threading.Event()
        while not (server.started and studio_host_path(project).exists()):
            assert time.monotonic() < deadline, "Studio did not start"
            tick.wait(0.02)
        yield int(sock.getsockname()[1])
    finally:
        server.should_exit = True
        thread.join(20)
        sock.close()


def _token(url: str) -> list[str]:
    return parse_qs(urlsplit(url).query).get("session_token", [])


@pytest.fixture
def lan(monkeypatch: pytest.MonkeyPatch) -> str:
    """A network address for this computer, on a machine that may have none."""
    address = "192.168.1.20"
    launch = "podcast_mcp.services.app.gui_launch"
    monkeypatch.setattr(f"{launch}.network_address", lambda host: address)
    monkeypatch.setattr(f"{launch}._port_in_use", lambda host, port: True)
    return address


@pytest.mark.parametrize("tls", [False, True], ids=["http", "https"])
def test_second_launch_returns_the_running_studios_token(
    tmp_path: Path, lan: str, tls: bool
) -> None:
    project = _project(tmp_path / "episode")
    with _network_studio(project, tls=tls) as port:
        result = ensure_viewer(project, host="0.0.0.0", port=port, open_browser=False, tls=tls)

    assert result.ok, result.error
    assert result.already_running
    assert _token(result.url) == []
    assert result.network_url is not None
    assert _token(result.network_url) == [RUNNING_TOKEN]
    scheme = "https" if tls else "http"
    assert [urlsplit(u).scheme for u in (result.url, result.network_url)] == [scheme, scheme]


def test_second_launch_for_another_project_gives_no_link(tmp_path: Path) -> None:
    served = _project(tmp_path / "served")
    other = _project(tmp_path / "other")
    with _network_studio(served) as port:
        result = ensure_viewer(other, host="0.0.0.0", port=port, open_browser=False)

    assert not result.ok
    assert result.already_running
    assert result.url == ""
    assert result.network_url is None
    assert result.error is not None
    assert "use the link the first launch printed" in result.error


def test_foreground_second_launch_prints_the_running_studios_link(tmp_path: Path, lan: str) -> None:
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
    assert [_token(link) for link in links] == [[], [RUNNING_TOKEN]]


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


@pytest.mark.skipif(sys.platform != "linux", reason="127.0.0.2 is a loopback address on Linux only")
def test_an_assistant_gets_no_token_for_a_loopback_address(tmp_path: Path, lan: str) -> None:
    project = _project(tmp_path / "episode")
    with (
        _network_studio(project) as port,
        acting_as(HostAgent(AgentSlug("assistant"), "mcp:assistant")),
    ):
        result = launch_viewer_for_sharing(
            project, host="127.0.0.2", port=port, open_browser=False, surface="mcp"
        )

    assert result.ok, result.error
    assert _token(result.url) == []
    assert result.network_url is None or _token(result.network_url) == []


@pytest.mark.skipif(sys.platform != "linux", reason="127.0.0.2 is a loopback address on Linux only")
def test_a_foreground_launch_prints_no_token_for_a_loopback_address(tmp_path: Path) -> None:
    project = _project(tmp_path / "episode")
    with _network_studio(project) as port:
        argv = ["gui", "--project", str(project), "--host", "127.0.0.2", "--port", str(port)]
        result = CliRunner().invoke(app, [*argv, "--no-open"])

    assert RUNNING_TOKEN not in result.output
    assert "session_token" not in result.output.split("Viewer:")[-1]


@pytest.mark.parametrize(
    "host",
    ["203.0.113.9", "::", "2001:db8::9", "elsewhere.example"],
    ids=["another-machine", "v6-wildcard", "another-v6-machine", "a-name"],
)
def test_the_token_is_not_put_on_an_address_the_studio_does_not_cover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lan: str, host: str
) -> None:
    """Something else answers the health check there, as a squatter or another machine could."""
    project = _project(tmp_path / "episode")
    opened: list[str] = []
    launch = "podcast_mcp.services.app.gui_launch"
    monkeypatch.setattr(f"{launch}.webbrowser.open", opened.append)
    with _network_studio(project) as port:
        monkeypatch.setattr(f"{launch}.is_viewer_up", lambda *args, **kwargs: True)
        result = ensure_viewer(project, host=host, port=port)

    assert not result.ok
    assert result.url == ""
    assert result.network_url is None
    assert opened == []


@pytest.mark.skipif(sys.platform != "linux", reason="127.0.0.2 is a loopback address on Linux only")
def test_a_wildcard_launch_against_a_one_address_studio_gives_no_link(tmp_path: Path) -> None:
    project = _project(tmp_path / "episode")
    with _network_studio(project, host="127.0.0.2") as port:
        result = ensure_viewer(project, host="0.0.0.0", port=port, open_browser=False)

    assert not result.ok
    assert result.url == ""
    assert result.network_url is None
    assert result.error is not None
    assert "use the link the first launch printed" in result.error


@pytest.mark.parametrize("served", ["this", "another"])
def test_a_launch_inside_the_running_studio_keeps_its_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lan: str, served: str
) -> None:
    monkeypatch.setenv("PODCAST_SESSION_TOKEN", RUNNING_TOKEN)
    project = _project(tmp_path / "episode")
    served_project = project if served == "this" else _project(tmp_path / "served")
    with _studio_in_this_process(served_project) as port:
        result = ensure_viewer(project, host="0.0.0.0", port=port, open_browser=False)

    assert result.ok, result.error
    assert result.network_url is not None
    assert _token(result.network_url) == [RUNNING_TOKEN]


@pytest.mark.parametrize(
    "change",
    [{"instance": "another-run"}, {"host": "192.168.1.20"}, None],
    ids=["another-run", "not-loopback", "another-port"],
)
def test_a_stale_announcement_gets_no_token(tmp_path: Path, change: dict[str, str] | None) -> None:
    project = _project(tmp_path / "episode")
    with _network_studio(project) as port:
        announcement = studio_host_path(project)
        assert running_page_session(project, port=port) is not None
        if change is None:
            port += 1
        else:
            written = json.loads(announcement.read_text(encoding="utf-8"))
            announcement.write_text(json.dumps({**written, **change}), encoding="utf-8")
        session = running_page_session(project, port=port)

    assert session is None


def test_the_route_refuses_a_project_it_does_not_serve(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_SESSION_TOKEN", RUNNING_TOKEN)
    served = _project(tmp_path / "served")
    other = _project(tmp_path / "other")
    studio = create_app(served_project=served, bind_host="0.0.0.0")

    response = TestClient(studio, client=("127.0.0.1", 1234)).get(
        "/api/handoff/page-token",
        params={"project": str(other)},
        headers={"X-Sharecut-Handoff-Token": studio.state.studio_host.token},
    )

    assert response.status_code == 409
    assert RUNNING_TOKEN not in response.text


def test_a_launch_that_finds_no_studio_to_use_returns_no_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path / "episode")
    launch = "podcast_mcp.services.app.gui_launch"
    monkeypatch.setattr(f"{launch}.is_viewer_up", lambda *args, **kwargs: False)
    monkeypatch.setattr(f"{launch}._port_in_use", lambda host, port: True)

    result = ensure_viewer(project, host="0.0.0.0", open_browser=False)

    assert not result.ok
    assert _token(result.url) == []


def test_an_approved_network_viewer_with_no_link_is_not_a_failed_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _project(tmp_path / "episode")
    no_link = GuiLaunchResult(
        ok=False,
        url="",
        host="0.0.0.0",
        port=8765,
        project_path=str(project),
        already_running=True,
        opened_browser=False,
        error="no link",
    )
    monkeypatch.setattr("podcast_mcp.services.app.ensure_viewer", lambda *a, **kw: no_link)

    result = submit_host_command_result(
        project, "OpenNetworkViewer", {"host": "0.0.0.0", "port": 8765}, client_id="cli"
    )

    assert result["already_running"]
    assert result["url"] == ""


def test_an_approved_assistant_foreground_launch_prints_no_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lan: str
) -> None:
    project = _project(tmp_path / "episode")
    with _network_studio(project) as port:
        with without_actor():
            grant_delegated_sharing_approval(
                project,
                action="launch_network_viewer",
                scope_key=launch_scope_key("0.0.0.0", port),
                actor_slug="claude-code",
            )
        monkeypatch.setenv("CLAUDECODE", "1")
        argv = ["gui", "--project", str(project), "--host", "0.0.0.0", "--port", str(port)]
        result = CliRunner().invoke(app, [*argv, "--no-open"])

    assert "already running" in result.output, result.output
    assert "On your network:" in result.output
    assert RUNNING_TOKEN not in result.output
    assert "session_token=" not in result.output


def test_an_assistant_launch_inside_the_running_studio_returns_no_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lan: str
) -> None:
    monkeypatch.setenv("PODCAST_SESSION_TOKEN", RUNNING_TOKEN)
    project = _project(tmp_path / "episode")
    with _studio_in_this_process(project) as port, acting_as(ASSISTANT):
        result = ensure_viewer(project, host="0.0.0.0", port=port, open_browser=False)

    assert result.ok, result.error
    assert result.network_url is not None
    assert _token(result.url) == _token(result.network_url) == []


def test_an_assistant_starting_a_viewer_is_not_given_an_inherited_token(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Studio's own process holds its token, and a viewer started from it inherits it."""
    monkeypatch.setenv("PODCAST_SESSION_TOKEN", RUNNING_TOKEN)
    project = _project(tmp_path / "episode")
    launch = "podcast_mcp.services.app.gui_launch"
    child = MagicMock(pid=4242)
    child.poll.return_value = None
    checks = iter([False, True])
    monkeypatch.setattr(f"{launch}.is_viewer_up", lambda *args, **kwargs: next(checks))
    monkeypatch.setattr(f"{launch}._port_in_use", lambda host, port: False)
    monkeypatch.setattr(f"{launch}.port_is_taken", lambda host, port: False)
    monkeypatch.setattr(f"{launch}.popen", lambda *args, **kwargs: child)

    with acting_as(ASSISTANT):
        result = ensure_viewer(project, host="127.0.0.2", open_browser=False)

    assert result.ok, result.error
    assert _token(result.url) == []


def test_a_one_address_studio_covers_that_address_alone() -> None:
    assert bind_covers("192.168.1.20", "192.168.1.20")
    assert not bind_covers("192.168.1.20", "192.168.1.21")

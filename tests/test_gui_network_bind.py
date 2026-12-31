"""A Studio that listens beyond loopback: strict session checks, and addresses that open."""

from __future__ import annotations

import contextlib
import json
import socket
import ssl
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.parse import urlencode, urlsplit

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from typer.testing import CliRunner

from podcast_mcp import settings
from podcast_mcp.cli.main import app
from podcast_mcp.gui import serve
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import ReviewMixVersion, load_project, save_project
from podcast_mcp.models.actor import AgentSlug, HostAgent, acting_as, without_actor
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import (
    GuiLaunchResult,
    ProjectWorkspace,
    ensure_local_tls_cert,
    ensure_viewer,
    viewer_url,
)
from podcast_mcp.services.app.studio_host import RunningPageSession
from podcast_mcp.services.collaboration import (
    ProbeOutcome,
    ReviewShareDeliveryRequest,
    deliver_review_share,
    grant_delegated_sharing_approval,
    launch_scope_key,
    launch_viewer_for_sharing,
)
from podcast_mcp.services.session_sync import ensure_non_loopback_session_auth

AUTHZ = "PODCAST_SESSION_AUTHZ"
NETWORK_HOSTS = ["0.0.0.0", "::", "192.168.1.20", ""]
OWN_ADDRESS = "192.168.1.20"
OWN_V6_ADDRESS = "fd00::20"
PORT = 8765
HOST_REFUSED = "invalid Host header for host GUI"


@pytest.fixture
def network_interface(monkeypatch):
    real = socket.socket

    class Interface(real):
        def __init__(self, family=-1, type=-1, proto=-1, fileno=None):
            # An IPv6 route is stood in for, so this runs where the machine has no IPv6.
            self.routes_v6 = family == socket.AF_INET6 and type == socket.SOCK_DGRAM
            super().__init__(socket.AF_INET if self.routes_v6 else family, type, proto, fileno)

        def connect(self, address):
            if self.type != socket.SOCK_DGRAM:
                super().connect(address)

        def getsockname(self):
            if self.type == socket.SOCK_DGRAM:
                return (OWN_V6_ADDRESS if self.routes_v6 else OWN_ADDRESS, 50000)
            return super().getsockname()

    monkeypatch.setattr(socket, "socket", Interface)


def _studio(project: Path, bind: str, arrived_on: str) -> tuple[TestClient, str]:
    token = ensure_non_loopback_session_auth(bind)
    app = create_app(served_project=project, bind_host=bind)
    app.state.listen_port = PORT

    async def arrived(scope, receive, send):
        if scope["type"] in ("http", "websocket"):
            scope = {**scope, "server": (arrived_on, PORT)}
        await app(scope, receive, send)

    query = {"path": str(project)}
    if token:
        query["session_token"] = token
    return TestClient(arrived), urlencode(query)


def _netloc(address: str) -> str:
    return f"[{address}]:{PORT}" if ":" in address else f"{address}:{PORT}"


@pytest.mark.parametrize(
    ("bind", "arrived_on", "named"),
    [
        ("0.0.0.0", OWN_ADDRESS, OWN_ADDRESS),
        ("", OWN_ADDRESS, OWN_ADDRESS),
        ("::", "fd00::20", "fd00::20"),
        ("::", f"::ffff:{OWN_ADDRESS}", OWN_ADDRESS),
    ],
)
def test_all_interfaces_studio_loads_from_the_address_used(
    minimal_project, bind, arrived_on, named
):
    client, query = _studio(minimal_project, bind, arrived_on)
    headers = {"host": _netloc(named), "origin": f"http://{_netloc(named)}"}

    token = settings.value("PODCAST_SESSION_TOKEN")
    response = client.get(f"/api/project?{query}", headers={**headers, "x-podcast-token": token})
    assert response.status_code == 200, response.text

    ws_query = f"{query}&token={token}&client_id=viewer:t&document_client_id=viewer:t-doc"
    with client.websocket_connect(f"/api/host/ws?{ws_query}", headers=headers) as ws:
        assert ws.receive_json()


@pytest.mark.parametrize("bind", ["0.0.0.0", "", "::"])
@pytest.mark.parametrize(
    "host",
    ["studio.example", "203.0.113.9:8765", "192.168.1.21:8765", "0.0.0.0:8765", "[::]:8765", ""],
)
def test_all_interfaces_studio_refuses_other_hosts(minimal_project, bind, host):
    client, query = _studio(minimal_project, bind, OWN_ADDRESS)

    response = client.get(f"/api/project?{query}", headers={"host": host})
    assert response.status_code == 400
    assert response.json() == {"detail": HOST_REFUSED}

    with pytest.raises(WebSocketDisconnect) as closed:
        with client.websocket_connect(
            f"/api/host/ws?{query}&client_id=viewer:t&document_client_id=viewer:t-doc",
            headers={"host": host},
        ):
            pass
    assert closed.value.code == 4403


@pytest.mark.parametrize(
    "origin",
    [
        "http://studio.example",
        "http://203.0.113.9:8765",
        "http://192.168.1.21:8765",
        "http://192.168.1.20:1",
        "null",
    ],
)
def test_all_interfaces_studio_refuses_other_origins(minimal_project, origin):
    client, query = _studio(minimal_project, "0.0.0.0", OWN_ADDRESS)
    host = _netloc(OWN_ADDRESS)

    response = client.get(f"/api/project?{query}", headers={"host": host, "origin": origin})

    assert response.status_code == 403
    assert response.json() == {"detail": "Origin not allowed for host GUI"}


@pytest.mark.parametrize("bind", ["127.0.0.1", "192.168.1.30"])
def test_one_address_studio_accepts_no_other_address(minimal_project, bind):
    client, query = _studio(minimal_project, bind, OWN_ADDRESS)

    response = client.get(f"/api/project?{query}", headers={"host": _netloc(OWN_ADDRESS)})

    assert response.status_code == 400


@pytest.mark.parametrize(
    ("bind", "opens_at"),
    [("0.0.0.0", "127.0.0.1"), ("", "127.0.0.1"), ("::", "::1"), (OWN_ADDRESS, OWN_ADDRESS)],
)
def test_viewer_url_names_an_address_that_loads(tmp_path, bind, opens_at):
    url = viewer_url(bind, PORT, tmp_path / "episode.sharecut")

    assert urlsplit(url).netloc == _netloc(opens_at)


@pytest.mark.parametrize("bind", ["0.0.0.0", "", "::"])
def test_background_viewer_checks_the_address_it_hands_out(
    network_interface, minimal_project, bind
):
    proc = MagicMock(pid=4242)
    proc.poll.return_value = None
    with (
        patch("podcast_mcp.services.app.gui_launch._port_in_use", return_value=False),
        patch("podcast_mcp.services.app.gui_launch.port_is_taken", return_value=False),
        patch("podcast_mcp.services.app.gui_launch.popen", return_value=proc) as popen,
        patch("podcast_mcp.services.app.gui_launch.is_viewer_up", side_effect=[False, True]) as up,
    ):
        result = ensure_viewer(minimal_project, host=bind, open_browser=False)

    assert result.ok, result.error
    loads_at = urlsplit(result.url).hostname
    assert {call.args[0] for call in up.call_args_list} == {loads_at}
    argv = popen.call_args.args[0]
    assert argv[argv.index("--host") + 1] == bind


NETWORK_ADDRESSES = [("0.0.0.0", OWN_ADDRESS), ("", OWN_ADDRESS), ("::", OWN_V6_ADDRESS)]


@pytest.mark.parametrize(("bind", "named"), NETWORK_ADDRESSES)
def test_cli_gui_prints_the_network_address(minimal_project, network_interface, bind, named):
    with (
        patch("podcast_mcp.gui.bind.run_gui_server"),
        patch("podcast_mcp.cli.gui.port_is_taken", return_value=False),
    ):
        result = CliRunner().invoke(
            app, ["gui", "--project", str(minimal_project), "--host", bind, "--no-open"]
        )

    assert result.exit_code == 0, result.output
    assert f"On your network: http://{_netloc(named)}/?" in result.output


def _background(project: Path, bind: str, *, up: list[bool], answers_network: bool = True):
    proc = MagicMock(pid=4242)
    proc.poll.return_value = None
    with (
        patch(
            "podcast_mcp.services.app.gui_launch._port_in_use",
            side_effect=lambda host, port: answers_network and host not in ("127.0.0.1", "::1"),
        ),
        patch("podcast_mcp.services.app.gui_launch.popen", return_value=proc),
        patch("podcast_mcp.services.app.gui_launch.is_viewer_up", side_effect=up),
        patch(
            "podcast_mcp.services.app.gui_launch.running_page_session",
            return_value=RunningPageSession(token="running-token", tls=False, bind_host=bind),
        ),
        patch("podcast_mcp.services.app.gui_launch.port_is_taken", return_value=False),
    ):
        return ensure_viewer(project, host=bind, open_browser=False)


@pytest.mark.parametrize(("bind", "named"), NETWORK_ADDRESSES)
@pytest.mark.parametrize("up", [[True], [False, True]], ids=["running", "started"])
def test_background_viewer_returns_the_network_address(
    minimal_project, network_interface, bind, named, up
):
    result = _background(minimal_project, bind, up=up)

    assert result.ok, result.error
    network = urlsplit(json.loads(result.to_json())["network_url"])
    assert network.netloc == _netloc(named)
    loopback = urlsplit(result.url).query
    if up == [True]:
        # A running Studio's token goes on the network link only; a loopback one needs none.
        assert network.query == f"{loopback}&session_token=running-token"
    else:
        assert network.query == loopback


@pytest.mark.parametrize("bind", ["127.0.0.1", OWN_ADDRESS])
def test_one_address_viewer_returns_no_second_address(minimal_project, network_interface, bind):
    result = _background(minimal_project, bind, up=[True])

    assert json.loads(result.to_json())["network_url"] is None


@pytest.mark.parametrize(("bind", "_named"), NETWORK_ADDRESSES)
def test_a_loopback_only_studio_is_not_reported_as_serving_the_network(
    minimal_project, network_interface, bind, _named
):
    result = _background(minimal_project, bind, up=[True], answers_network=False)

    assert not result.ok
    assert result.error is not None
    assert "answers only this computer" in result.error
    assert f"port {PORT}" in result.error


@pytest.mark.parametrize(("bind", "named"), NETWORK_ADDRESSES)
def test_all_interfaces_certificate_names_the_network_address(
    tmp_path, network_interface, bind, named
):
    cert = ensure_local_tls_cert(bind, cert_dir=tmp_path / "tls")

    assert named in cert.hosts
    assert "127.0.0.1" in cert.hosts


def _tls_handshake(cert, name: str) -> None:
    """Handshake in memory, verifying the certificate for *name* as a client would."""
    server = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server.load_cert_chain(cert.certfile, cert.keyfile)
    client = ssl.create_default_context(cafile=str(cert.certfile))
    to_server, to_client = ssl.MemoryBIO(), ssl.MemoryBIO()
    ends = [
        client.wrap_bio(to_client, to_server, server_hostname=name),
        server.wrap_bio(to_server, to_client, server_side=True),
    ]
    for _ in range(5):
        for end in ends:
            with contextlib.suppress(ssl.SSLWantReadError):
                end.do_handshake()
    assert ends[0].version()


@pytest.mark.parametrize("bind", ["0.0.0.0", "::"])
def test_all_interfaces_certificate_still_verifies_for_the_bind_address(
    tmp_path, network_interface, bind
):
    cert = ensure_local_tls_cert(bind, cert_dir=tmp_path / "tls")

    _tls_handshake(cert, bind)


@pytest.mark.parametrize(("bind", "named"), [("", "all interfaces"), ("0.0.0.0", "0.0.0.0")])
def test_cli_gui_warning_names_what_it_binds(minimal_project, network_interface, bind, named):
    with (
        patch("podcast_mcp.gui.bind.run_gui_server"),
        patch("podcast_mcp.cli.gui.port_is_taken", return_value=False),
    ):
        result = CliRunner().invoke(
            app, ["gui", "--project", str(minimal_project), "--host", bind, "--no-open"]
        )

    assert f"binding to {named} enables {AUTHZ}=strict" in result.output


@pytest.mark.parametrize("host", NETWORK_HOSTS)
@pytest.mark.parametrize("configured", [None, "", "  ", "strict", "STRICT", " true ", "1"])
def test_network_bind_runs_strict(monkeypatch, host, configured):
    if configured is not None:
        monkeypatch.setenv(AUTHZ, configured)

    assert ensure_non_loopback_session_auth(host)
    assert settings.value(AUTHZ) == "strict"


@pytest.mark.parametrize("host", NETWORK_HOSTS)
@pytest.mark.parametrize("configured", ["off", "0", "false", "stric"])
def test_network_bind_refuses_a_non_strict_setting(monkeypatch, host, configured):
    monkeypatch.setenv(AUTHZ, configured)

    with pytest.raises(ValueError, match=AUTHZ):
        ensure_non_loopback_session_auth(host)
    assert settings.value(AUTHZ) == configured


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "localhost"])
def test_loopback_bind_keeps_the_setting(monkeypatch, host):
    monkeypatch.setenv(AUTHZ, "off")

    assert ensure_non_loopback_session_auth(host) is None
    assert settings.value(AUTHZ) == "off"


def test_cli_gui_says_why_it_does_not_start(monkeypatch, minimal_project):
    monkeypatch.setenv(AUTHZ, "off")

    with patch("podcast_mcp.gui.bind.run_gui_server") as run:
        result = CliRunner().invoke(
            app,
            ["gui", "--project", str(minimal_project), "--host", "0.0.0.0", "--no-open"],
        )

    assert result.exit_code == 1
    assert AUTHZ in result.output
    run.assert_not_called()


def test_gui_server_process_says_why_it_does_not_start(monkeypatch):
    monkeypatch.setenv(AUTHZ, "off")

    with patch("podcast_mcp.gui.bind.run_gui_server") as run, pytest.raises(SystemExit) as exit_:
        serve.main(["--host", "0.0.0.0"])

    assert AUTHZ in str(exit_.value)
    run.assert_not_called()


def test_background_viewer_reports_why_it_does_not_start(monkeypatch, minimal_project):
    monkeypatch.setenv(AUTHZ, "off")

    with patch("podcast_mcp.services.app.gui_launch.popen") as popen:
        result = ensure_viewer(minimal_project, host="0.0.0.0", open_browser=False)

    assert not result.ok
    assert result.error is not None and AUTHZ in result.error
    popen.assert_not_called()


def _add_review_version(project: Path) -> None:
    mix = project.parent / "artifacts" / "review" / "v1" / "mix.wav"
    mix.parent.mkdir(parents=True)
    mix.write_bytes((project.parent / "raw" / "host.wav").read_bytes())
    episode = load_project(project)
    episode.review.versions.append(
        ReviewMixVersion(
            id="v1",
            label="Cut 1",
            created_at="2026-12-29T00:00:00Z",
            audio_relpath="artifacts/review/v1/mix.wav",
        )
    )
    episode.review.active_version_id = "v1"
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(episode)


def _deliver(project: Path, lan_host: str, *, link: bool = True):
    launched = GuiLaunchResult(
        ok=link,
        error=None if link else "no link",
        url="",
        host=lan_host,
        port=PORT,
        project_path=str(project),
        already_running=True,
        opened_browser=False,
        tls=True,
    )
    with patch(
        "podcast_mcp.services.collaboration.share_delivery.launch_viewer_for_sharing",
        return_value=launched,
    ) as launch:
        result = deliver_review_share(
            ProjectWorkspace.open(project),
            ReviewShareDeliveryRequest(lan_host=lan_host, tls=True, review_version_id="v1"),
            probe_fn=lambda url, timeout, cafile: ProbeOutcome(
                reachable=True, http_status=200, error_code=None, detail=None
            ),
        )
    return result, launch


@pytest.mark.parametrize(("bind", "named"), [("0.0.0.0", OWN_ADDRESS), ("::", OWN_V6_ADDRESS)])
def test_wildcard_lan_host_delivers_a_link_other_devices_can_open(
    minimal_project, network_interface, bind, named
):
    _add_review_version(minimal_project)

    result, launch = _deliver(minimal_project, bind)

    assert result["ok"], result
    assert urlsplit(result["url"]).netloc == _netloc(named)
    assert launch.call_args.kwargs["host"] == bind


def test_a_share_is_delivered_by_a_running_studio_that_gives_no_owner_link(
    minimal_project, network_interface
):
    _add_review_version(minimal_project)

    result, _launch = _deliver(minimal_project, "0.0.0.0", link=False)

    assert result["ok"], result


@pytest.mark.parametrize("bind", ["0.0.0.0", "::"])
def test_wildcard_lan_host_without_a_network_says_what_to_pass(minimal_project, monkeypatch, bind):
    real = socket.socket

    class Offline(real):
        def connect(self, address):
            raise OSError("Network is unreachable")

    monkeypatch.setattr(socket, "socket", Offline)
    _add_review_version(minimal_project)

    result, launch = _deliver(minimal_project, bind)

    assert not result["ok"]
    assert result["url"] is None
    assert result["code"] == "lan_viewer_launch_failed"
    assert "no network address" in result["error"]
    assert "address on your network" in result["hint"]
    launch.assert_not_called()


def test_assistant_launch_returns_the_network_address_without_the_token(minimal_project):
    with without_actor():
        grant_delegated_sharing_approval(
            minimal_project,
            action="launch_network_viewer",
            scope_key=launch_scope_key("0.0.0.0", PORT),
            actor_slug="claude-code",
        )
    launched = GuiLaunchResult(
        ok=True,
        url=f"http://127.0.0.1:{PORT}/?project=p&session_token=owner-secret",
        network_url=f"http://{OWN_ADDRESS}:{PORT}/?project=p&session_token=owner-secret",
        host="0.0.0.0",
        port=PORT,
        project_path=str(minimal_project),
        already_running=False,
        opened_browser=False,
    )
    with (
        patch("podcast_mcp.services.app.ensure_viewer", return_value=launched),
        acting_as(HostAgent(AgentSlug("claude-code"), "mcp:test")),
    ):
        result = launch_viewer_for_sharing(minimal_project, host="0.0.0.0", surface="mcp")

    assert result.network_url == f"http://{OWN_ADDRESS}:{PORT}/?project=p"

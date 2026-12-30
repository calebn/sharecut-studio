"""The relay's request and WebSocket log lines carry no link token."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from typing import Any

import pytest
from tests.polling import wait_for
from websockets.exceptions import ConnectionClosed, InvalidStatus
from websockets.sync.client import connect as ws_connect

from podcast_mcp.util.redact import _SHARE_PATH_ROOTS
from podcast_relay.app import create_relay_app
from podcast_relay.log_redaction import redact_path

TOKEN = "fake-link-token"


@pytest.mark.parametrize(
    ("target", "logged"),
    [
        (f"/r/{TOKEN}", "/r/<share-token>"),
        (f"/R/{TOKEN}/daw/project", "/R/<share-token>/daw/project"),
        (f"/rec/{TOKEN}/", "/rec/<share-token>/"),
        (f"/api/review/{TOKEN}/daw/ws?t={TOKEN}", "/api/review/<share-token>/daw/ws?<redacted>"),
        (f"/api/rec/{TOKEN}/upload", "/api/rec/<share-token>/upload"),
        (f"/mcp/{TOKEN}/mcp", "/mcp/<share-token>/mcp"),
        (f"/r/{TOKEN}/mcp", "/r/<share-token>/mcp"),
        (f"/r/{TOKEN}/again/{TOKEN}", "/r/<share-token>/again/<share-token>"),
        (f"/api/mcp/{TOKEN}", "/api/mcp/<share-token>"),
        (f"/api/shares/{TOKEN}/revoke", "/api/shares/<share-token>/revoke"),
        (f"/api/shares/record/{TOKEN}/replace", "/api/shares/record/<share-token>/replace"),
        (f"/api/reports/{TOKEN}", "/api/reports/<report-id>"),
        (f"/api/reports/bundles/{TOKEN}", "/api/reports/bundles/<report-id>"),
        (f"//api//review//{TOKEN}", "/api/review/<share-token>"),
        (f"/r%252F{TOKEN}", "/r/<share-token>"),
        (f"/%2572/{TOKEN}", "/r/<share-token>"),
        (f"/r/{TOKEN}%3Ft%3D{TOKEN}", "/r/<share-token>"),
        (f"/healthz?next=/r/{TOKEN}", "/healthz?<redacted>"),
        (f"/llms.txt?t={TOKEN}", "/llms.txt?<redacted>"),
        (
            f"/api/relay/notice/continue?next=%2Fr%2F{TOKEN}",
            "/api/relay/notice/continue?<redacted>",
        ),
        # Shapes that are no route of the relay are withheld whole.
        (f"/{TOKEN}", "/<redacted>"),
        (f"/review/{TOKEN}?x=1", "/<redacted>?<redacted>"),
        (f"/r/./{TOKEN}", "/<redacted>"),
        (f"/r/x/../{TOKEN}", "/<redacted>"),
        (f"/healthz%3F{TOKEN}", "/<redacted>"),
        (f"http%3A//relay.test/r/{TOKEN}", "/<redacted>"),
    ],
)
def test_a_logged_target_carries_no_token(target: str, logged: str) -> None:
    assert redact_path(target) == logged


def test_every_share_root_the_host_redacts_is_redacted_here() -> None:
    for root in _SHARE_PATH_ROOTS:
        assert redact_path(f"/{root}/{TOKEN}") == f"/{root}/<share-token>"


def _paths(routes: list[Any]) -> set[str]:
    """Route paths, walking into included routers."""
    found: set[str] = set()
    for route in routes:
        inner = getattr(route, "original_router", None)
        if inner is not None:
            found |= _paths(inner.routes)
        else:
            found.add(route.path)
    return found


def test_every_relay_route_is_either_masked_or_logged_as_it_is(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from tests.relay_enroll import enable_enrollment

    enable_enrollment(monkeypatch, tmp_path)
    paths = _paths(create_relay_app().routes)
    assert len(paths) > 15
    for path in paths:
        if "{token}" in path or "{report_id}" in path:
            url = path.replace("{token}", TOKEN).replace("{report_id}", TOKEN)
            url = url.replace("{path:path}", "x")
            assert TOKEN not in redact_path(url), path
            assert redact_path(url) != "/<redacted>", path
        else:
            assert redact_path(path) == path, path


def _healthy(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=1):
            return True
    except OSError:
        return False


def test_a_running_relay_writes_no_token_to_its_log(tmp_path) -> None:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    env = {k: v for k, v in os.environ.items() if not k.startswith("PODCAST_RELAY_")}
    env.update(
        PODCAST_RELAY_HOST="127.0.0.1",
        PODCAST_RELAY_PORT=str(port),
        PODCAST_RELAY_HOST_TOKENS="fake-host-secret",
    )
    log_path = tmp_path / "relay.log"
    with log_path.open("w") as log_file:
        relay = subprocess.Popen(
            [sys.executable, "-m", "podcast_relay.app"],
            env=env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )
    try:
        assert wait_for(lambda: _healthy(port), timeout=30), log_path.read_text()
        for path in (
            f"/r/{TOKEN}",
            f"/rec/{TOKEN}/",
            f"/api/review/{TOKEN}/manifest?t={TOKEN}",
            f"/api/rec/{TOKEN}/state",
            f"/mcp/{TOKEN}",
            f"/{TOKEN}?next=%2Fr%2F{TOKEN}",
        ):
            with pytest.raises(urllib.error.HTTPError):
                urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=5)
        # Accepted then closed (host offline), and refused at the handshake.
        for path in (f"/api/review/{TOKEN}/daw/ws?t={TOKEN}", f"/api/rec/{TOKEN}/ws"):
            with ws_connect(f"ws://127.0.0.1:{port}{path}") as ws, pytest.raises(ConnectionClosed):
                ws.recv(timeout=5)
        with pytest.raises(InvalidStatus):
            ws_connect(f"ws://127.0.0.1:{port}/nowhere/{TOKEN}")
    finally:
        relay.terminate()
        relay.wait(timeout=10)
    log_text = log_path.read_text()
    assert TOKEN not in log_text
    for line in (
        '"GET /r/<share-token> HTTP/1.1" 503',
        '"GET /api/review/<share-token>/manifest?<redacted> HTTP/1.1" 503',
        '"WebSocket /api/review/<share-token>/daw/ws?<redacted>" [accepted]',
        '"WebSocket /api/rec/<share-token>/ws" [accepted]',
        '"WebSocket /<redacted>" 403',
    ):
        assert line in log_text, log_text

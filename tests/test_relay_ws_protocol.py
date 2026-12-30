from __future__ import annotations

import tomllib
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

from packaging.requirements import Requirement
from uvicorn.protocols.websockets.websockets_sansio_impl import WebSocketsSansIOProtocol

from podcast_mcp.util.ws_delivery import TUNNEL_STALL_TIMEOUT_S
from podcast_relay import ws_protocol
from podcast_relay.ws_protocol import (
    TRANSPORT_EXTENSION,
    TUNNEL_PING_TIMEOUT_S,
    RelayWsProtocol,
)

ROOT = Path(__file__).resolve().parents[1]


def _connected(path: str, monkeypatch: Any) -> RelayWsProtocol:
    def connect(self: Any, _event: Any) -> None:
        self.scope = {"path": path, "extensions": {}}

    monkeypatch.setattr(WebSocketsSansIOProtocol, "handle_connect", connect)
    protocol = RelayWsProtocol.__new__(RelayWsProtocol)
    protocol.transport = MagicMock()
    protocol.ping_timeout = 20.0
    protocol.handle_connect(SimpleNamespace())
    return protocol


def test_only_the_tunnel_waits_longer_for_a_pong_and_gets_its_backlog(monkeypatch: Any) -> None:
    tunnel = _connected("/tunnel", monkeypatch)
    guest = _connected("/api/rec/tok/ws", monkeypatch)

    assert tunnel.ping_timeout == TUNNEL_PING_TIMEOUT_S
    assert tunnel.scope["extensions"][TRANSPORT_EXTENSION] == (
        tunnel.transport.get_write_buffer_size,
        tunnel.transport.abort,
    )
    assert guest.ping_timeout == 20.0
    assert TRANSPORT_EXTENSION not in guest.scope["extensions"]


def test_a_socket_the_relay_stopped_reading_is_not_timed_out(monkeypatch: Any) -> None:
    timed_out = MagicMock()
    monkeypatch.setattr(ws_protocol.WebSocketsSansIOProtocol, "keepalive_timeout", timed_out)
    protocol = RelayWsProtocol.__new__(RelayWsProtocol)
    protocol.transport = MagicMock()
    protocol.transport.is_closing.return_value = False
    protocol.loop = MagicMock()
    protocol.ping_timeout = 20.0
    protocol.read_paused = True

    protocol.keepalive_timeout()
    timed_out.assert_not_called()
    protocol.loop.call_later.assert_called_once_with(20.0, protocol.keepalive_timeout)

    protocol.read_paused = False
    protocol.keepalive_timeout()
    timed_out.assert_called_once()


def test_every_declared_uvicorn_has_the_keepalive_the_relay_needs() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    declared = [
        Requirement(line)
        for lines in project["optional-dependencies"].values()
        for line in lines
        if line.startswith("uvicorn")
    ] + [Requirement(line) for line in project["dependencies"] if line.startswith("uvicorn")]
    assert declared
    assert [str(r) for r in declared if r.specifier.contains("0.43.0")] == []


def test_the_stall_rule_gets_to_act_before_the_tunnel_ping_gives_up() -> None:
    assert TUNNEL_PING_TIMEOUT_S > TUNNEL_STALL_TIMEOUT_S

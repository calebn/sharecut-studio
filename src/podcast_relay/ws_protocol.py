from __future__ import annotations

from typing import Any, cast

from uvicorn.protocols.websockets.websockets_sansio_impl import WebSocketsSansIOProtocol

TRANSPORT_EXTENSION = "sharecut.transport"
# A pong queues behind what is already buffered for the host, so this stays above the stall rule
# (TUNNEL_STALL_TIMEOUT_S) and a slow link that is still draining is not cut by the ping.
TUNNEL_PING_TIMEOUT_S = 60.0


class RelayWsProtocol(WebSocketsSansIOProtocol):
    def handle_connect(self, event: Any) -> None:
        super().handle_connect(event)
        scope = cast("dict[str, Any] | None", getattr(self, "scope", None))
        if scope is None or not str(scope["path"]).endswith("/tunnel"):
            return
        self.ping_timeout = TUNNEL_PING_TIMEOUT_S
        transport = self.transport
        scope["extensions"][TRANSPORT_EXTENSION] = (
            transport.get_write_buffer_size,
            transport.abort,
        )

    def keepalive_timeout(self) -> None:
        if self.read_paused and self.ping_timeout is not None and not self.transport.is_closing():
            self.pong_timer = self.loop.call_later(self.ping_timeout, self.keepalive_timeout)
            return
        super().keepalive_timeout()

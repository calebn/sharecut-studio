"""A real Studio served with ``--tls``, and an impostor that holds some other certificate."""

from __future__ import annotations

import contextlib
import socket
import ssl
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from podcast_mcp.gui.bind import build_gui_server
from podcast_mcp.services.app import LocalTlsCert, ensure_local_tls_cert


def studio_server(app: Any, sock: socket.socket, cert: LocalTlsCert) -> Any:
    """The uvicorn server ``--tls`` runs, recording the certificate for the announcement."""
    return build_gui_server(
        app,
        sock,
        log_level="warning",
        access_log=False,
        graceful_shutdown_sec=1,
        ssl_certfile=cert.certfile,
        ssl_keyfile=cert.keyfile,
    )


@dataclass
class Impostor:
    port: int
    #: A certificate that is not the Studio's, the one this listener presents.
    certfile: Path
    requests: list[str] = field(default_factory=list)


@contextlib.contextmanager
def tls_impostor(cert_dir: Path, *, tls: bool = True) -> Iterator[Impostor]:
    """A loopback listener that records every request it can read."""
    seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen.append(f"{self.command} {self.path}")
            self.send_error(404)

        do_POST = do_GET

        def log_message(self, *_args: object) -> None:
            return None

    class Server(ThreadingHTTPServer):
        def handle_error(self, request: Any, client_address: Any) -> None:
            return None  # a client that rejects the certificate drops the handshake

    server = Server(("127.0.0.1", 0), Handler)
    cert = ensure_local_tls_cert("127.0.0.1", cert_dir=cert_dir)
    if tls:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert.certfile, cert.keyfile)
        server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield Impostor(server.server_port, cert.certfile, seen)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(10)

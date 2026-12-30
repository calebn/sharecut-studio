"""A real Studio served with ``--tls``, and an impostor that holds some other certificate."""

from __future__ import annotations

import contextlib
import ipaddress
import socket
import ssl
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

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
    certfile: Path
    requests: list[str] = field(default_factory=list)


class PrivateCa:
    """A certificate authority of one's own, as mkcert makes, issuing server certificates."""

    def __init__(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.folder = folder
        self._key = ec.generate_private_key(ec.SECP256R1())
        self._name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test private CA")])
        self._cert = self._sign(
            self._name,
            self._key,
            x509.BasicConstraints(ca=True, path_length=None),
        )

    def _sign(
        self, subject: x509.Name, key: ec.EllipticCurvePrivateKey, *extensions: x509.ExtensionType
    ) -> x509.Certificate:
        now = datetime.now(UTC)
        builder = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(self._name)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(minutes=5))
            .not_valid_after(now + timedelta(days=1))
        )
        for extension in extensions:
            builder = builder.add_extension(extension, critical=False)
        return builder.sign(self._key, hashes.SHA256())

    def issue(self, name: str, address: str = "127.0.0.1", *, chain: bool = False) -> LocalTlsCert:
        """A server certificate for ``address``; ``chain`` appends the authority to its file."""
        key = ec.generate_private_key(ec.SECP256R1())
        cert = self._sign(
            x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)]),
            key,
            x509.BasicConstraints(ca=False, path_length=None),
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(address))]),
        )
        certfile = self.folder / f"{name}.crt.pem"
        keyfile = self.folder / f"{name}.key.pem"
        pem = serialization.Encoding.PEM
        certfile.write_bytes(
            cert.public_bytes(pem) + (self._cert.public_bytes(pem) if chain else b"")
        )
        keyfile.write_bytes(
            key.private_bytes(pem, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        )
        return LocalTlsCert(
            certfile=certfile,
            keyfile=keyfile,
            fingerprint_sha256=cert.fingerprint(hashes.SHA256()).hex(),
            hosts=(address,),
        )


@contextlib.contextmanager
def tls_trickle(cert: LocalTlsCert, *, every_sec: float, body_bytes: int) -> Iterator[int]:
    """A verified HTTPS listener that sends its reply body one byte at a time."""
    stop = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.send_header("Content-Length", str(body_bytes))
            self.end_headers()
            with contextlib.suppress(OSError):
                for _ in range(body_bytes):
                    if stop.wait(every_sec):
                        return
                    self.wfile.write(b" ")

        def log_message(self, *_args: object) -> None:
            return None

    with _serving(Handler, cert) as port:
        try:
            yield port
        finally:
            stop.set()


@contextlib.contextmanager
def _serving(handler: type[BaseHTTPRequestHandler], cert: LocalTlsCert | None) -> Iterator[int]:
    class Server(ThreadingHTTPServer):
        def handle_error(self, request: Any, client_address: Any) -> None:
            return None

    server = Server(("127.0.0.1", 0), handler)
    if cert is not None:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert.certfile, cert.keyfile)
        server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server.server_port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(10)


@contextlib.contextmanager
def tls_impostor(
    cert_dir: Path, *, tls: bool = True, cert: LocalTlsCert | None = None
) -> Iterator[Impostor]:
    """A loopback listener that records every request it can read."""
    seen: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            seen.append(f"{self.command} {self.path}")
            self.send_error(404)

        do_POST = do_GET

        def log_message(self, *_args: object) -> None:
            return None

    cert = cert or ensure_local_tls_cert("127.0.0.1", cert_dir=cert_dir)
    with _serving(Handler, cert if tls else None) as port:
        yield Impostor(port, cert.certfile, seen)

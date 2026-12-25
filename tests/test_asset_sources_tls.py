"""A real TLS round trip over loopback: the context decides what is trusted, offline."""

from __future__ import annotations

import datetime
import ipaddress
import socket
import ssl
import sys
import threading
import types
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pytest

from podcast_mcp.services.pipeline.install_failure import classify
from podcast_mcp.util.asset_sources import AssetSourceError, https_context

cryptography = pytest.importorskip("cryptography")
from cryptography import x509  # noqa: E402
from cryptography.hazmat.primitives import hashes, serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec  # noqa: E402
from cryptography.x509.oid import NameOID  # noqa: E402

BODY = b"model bytes"


def _certificate(directory: Path, name: str, address: str = "127.0.0.1") -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_cert_sign=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                crl_sign=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address(address))]),
            critical=False,
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_path = directory / f"{name}.pem"
    key_path = directory / f"{name}.key"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return cert_path, key_path


@contextmanager
def _tls_server(cert: Path, key: Path) -> Iterator[int]:
    server_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_context.load_cert_chain(cert, key)
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen(4)
    listener.settimeout(10)
    stop = threading.Event()

    def serve() -> None:
        while not stop.is_set():
            try:
                raw, _ = listener.accept()
            except OSError:
                return
            try:
                with server_context.wrap_socket(raw, server_side=True) as tls:
                    tls.recv(4096)
                    tls.sendall(
                        b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\nConnection: close\r\n\r\n%s"
                        % (len(BODY), BODY)
                    )
            except (ssl.SSLError, OSError):
                continue

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        yield listener.getsockname()[1]
    finally:
        stop.set()
        listener.close()
        thread.join(timeout=5)


def _fetch(context: ssl.SSLContext, port: int) -> bytes:
    opener = urllib.request.build_opener(urllib.request.HTTPSHandler(context=context))
    with opener.open(f"https://127.0.0.1:{port}/m", timeout=5) as response:  # nosec B310
        return response.read()


def test_the_bundled_roots_decide_what_the_embedded_python_trusts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    trusted_cert, trusted_key = _certificate(tmp_path, "trusted")
    other_cert, _ = _certificate(tmp_path, "other")
    monkeypatch.setattr(sys, "platform", "ios")
    monkeypatch.setitem(
        sys.modules, "certifi", types.SimpleNamespace(where=lambda: str(trusted_cert))
    )
    context = https_context()
    with _tls_server(trusted_cert, trusted_key) as port:
        assert _fetch(context, port) == BODY

    monkeypatch.setitem(
        sys.modules, "certifi", types.SimpleNamespace(where=lambda: str(other_cert))
    )
    untrusting = https_context()
    with (
        _tls_server(trusted_cert, trusted_key) as port,
        pytest.raises(urllib.error.URLError) as raised,
    ):
        _fetch(untrusting, port)
    assert isinstance(raised.value.reason, ssl.SSLCertVerificationError)
    error = AssetSourceError("download failed")
    error.attempts = (raised.value,)
    failure = classify(error, label="Model", fix="f")
    assert failure is not None and failure.cause == "tls_verify"
    assert "127.0.0.1" not in repr(failure.__dict__)


def test_an_unknown_server_is_refused_by_the_default_context_too(tmp_path: Path) -> None:
    cert, key = _certificate(tmp_path, "unknown")
    with _tls_server(cert, key) as port, pytest.raises(urllib.error.URLError) as raised:
        _fetch(https_context(), port)
    assert isinstance(raised.value.reason, ssl.SSLCertVerificationError)

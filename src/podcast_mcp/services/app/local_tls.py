"""Local self-signed TLS certificate generation for explicit HTTPS LAN studio sessions."""

from __future__ import annotations

import hashlib
import ipaddress
import stat
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING

from podcast_mcp.config.defaults import cache_dir
from podcast_mcp.util.atomic_json import write_bytes_atomic
from podcast_mcp.util.bind_address import is_wildcard_bind, network_address
from podcast_mcp.util.coded_error import CodedValueError

if TYPE_CHECKING:
    from cryptography import x509

_CERT_VALIDITY_DAYS = 30
_CERT_RENEW_BEFORE_DAYS = 3


@dataclass(frozen=True, slots=True)
class LocalTlsCert:
    certfile: Path
    keyfile: Path
    fingerprint_sha256: str
    hosts: tuple[str, ...]


def _normalize_host(host: str) -> str:
    cleaned = host.strip()
    if cleaned.startswith("[") and cleaned.endswith("]"):
        cleaned = cleaned[1:-1]
    cleaned = cleaned.strip().lower()
    if not cleaned or any(ch.isspace() or ch in "/\\" for ch in cleaned):
        raise CodedValueError(f"Invalid TLS bind host: {host!r}", code="tls_host_invalid")
    return cleaned


def _san_entries(hosts: tuple[str, ...]) -> list[x509.GeneralName]:
    from cryptography import x509

    entries: list[x509.GeneralName] = []
    seen_ips: set[str] = set()
    seen_dns: set[str] = set()
    for host in hosts:
        try:
            addr = ipaddress.ip_address(host)
        except ValueError:
            if host not in seen_dns:
                seen_dns.add(host)
                entries.append(x509.DNSName(host))
        else:
            key = str(addr)
            if key not in seen_ips:
                seen_ips.add(key)
                entries.append(x509.IPAddress(addr))
    return entries


def _san_hosts_for_bind(host: str) -> tuple[str, ...]:
    if is_wildcard_bind(host):
        # Nobody opens a wildcard; a device on the network opens this computer's address.
        named = network_address(host)
        ordered = [] if named is None else [named]
    else:
        ordered = [_normalize_host(host)]
    ordered += ["localhost", "127.0.0.1", "::1"]
    deduped: list[str] = []
    for item in ordered:
        if item not in deduped:
            deduped.append(item)
    return tuple(deduped)


def _cert_dir(base_dir: Path | None = None) -> Path:
    root = cache_dir() / "tls" if base_dir is None else base_dir
    root.mkdir(parents=True, exist_ok=True)
    return root


def _cert_slug(hosts: tuple[str, ...]) -> str:
    digest = hashlib.sha256(",".join(hosts).encode("utf-8")).hexdigest()[:16]
    return f"lan-{digest}"


def _existing_cert_valid(
    certfile: Path,
    keyfile: Path,
    expected_hosts: tuple[str, ...],
    *,
    now: datetime,
) -> str | None:
    if not (certfile.is_file() and keyfile.is_file()):
        return None
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization

    try:
        cert = x509.load_pem_x509_certificate(certfile.read_bytes())
        serialization.load_pem_private_key(keyfile.read_bytes(), password=None)
    except (OSError, ValueError):
        return None
    not_after = cert.not_valid_after_utc
    if not_after <= now + timedelta(days=_CERT_RENEW_BEFORE_DAYS):
        return None
    try:
        san = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
    except x509.ExtensionNotFound:
        return None
    present: set[str] = {name.lower() for name in san.get_values_for_type(x509.DNSName)}
    present.update(str(ip) for ip in san.get_values_for_type(x509.IPAddress))
    for host in expected_hosts:
        try:
            key = str(ipaddress.ip_address(host))
        except ValueError:
            key = host.lower()
        if key not in present:
            return None
    return cert.fingerprint(hashes.SHA256()).hex()


def ensure_local_tls_cert(
    host: str,
    *,
    cert_dir: Path | None = None,
    now: datetime | None = None,
) -> LocalTlsCert:
    """Create or reuse a local self-signed TLS certificate covering ``host`` and loopback."""
    hosts = _san_hosts_for_bind(host)
    current = datetime.now(UTC) if now is None else now
    if current.tzinfo is None:
        current = current.replace(tzinfo=UTC)
    folder = _cert_dir(cert_dir)
    slug = _cert_slug(hosts)
    certfile = folder / f"{slug}.crt.pem"
    keyfile = folder / f"{slug}.key.pem"

    existing_fp = _existing_cert_valid(certfile, keyfile, hosts, now=current)
    if existing_fp is not None:
        return LocalTlsCert(
            certfile=certfile,
            keyfile=keyfile,
            fingerprint_sha256=existing_fp,
            hosts=hosts,
        )

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    private_key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, hosts[0]),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "ShareCut Studio Local LAN"),
        ]
    )
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(private_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(current - timedelta(minutes=5))
        .not_valid_after(current + timedelta(days=_CERT_VALIDITY_DAYS))
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                key_encipherment=False,
                key_cert_sign=True,
                crl_sign=False,
                content_commitment=False,
                data_encipherment=False,
                key_agreement=False,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False,
        )
        .add_extension(x509.SubjectAlternativeName(_san_entries(hosts)), critical=False)
        .sign(private_key=private_key, algorithm=hashes.SHA256())
    )

    cert_pem = cert.public_bytes(serialization.Encoding.PEM)
    key_pem = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )
    write_bytes_atomic(keyfile, key_pem, mode=stat.S_IRUSR | stat.S_IWUSR)
    write_bytes_atomic(
        certfile, cert_pem, mode=stat.S_IRUSR | stat.S_IWUSR | stat.S_IRGRP | stat.S_IROTH
    )
    return LocalTlsCert(
        certfile=certfile,
        keyfile=keyfile,
        fingerprint_sha256=cert.fingerprint(hashes.SHA256()).hex(),
        hosts=hosts,
    )

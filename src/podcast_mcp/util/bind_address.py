"""Addresses for a server bound to every interface (``0.0.0.0``, ``::`` or a blank host)."""

from __future__ import annotations

import ipaddress
import socket


def is_wildcard_bind(host: str) -> bool:
    cleaned = host.strip().strip("[]")
    if not cleaned:
        return True
    try:
        return ipaddress.ip_address(cleaned).is_unspecified
    except ValueError:
        return False


def local_address(bind_host: str) -> str:
    """The host this computer opens to reach a server bound to ``bind_host``.

    A wildcard is an address to listen on, not one to open, so it becomes loopback. ``::``
    becomes ``::1``, since an IPv6-only socket does not answer on ``127.0.0.1``.
    """
    if not is_wildcard_bind(bind_host):
        return bind_host
    return "::1" if ":" in bind_host else "127.0.0.1"


def network_address(bind_host: str) -> str | None:
    """The address other devices use for an IPv4 wildcard bind, or None.

    It is this computer's address on its default route. ``::`` returns None, because whether
    it also accepts IPv4 depends on the operating system.
    """
    if not is_wildcard_bind(bind_host) or ":" in bind_host:
        return None
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        try:
            # Connecting a datagram socket only picks a route; nothing is sent.
            sock.connect(("192.0.2.1", 9))
            address = str(sock.getsockname()[0])
        except OSError:
            return None
    parsed = ipaddress.ip_address(address)
    return None if parsed.is_loopback or parsed.is_unspecified else address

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


def is_own_address(address: str) -> bool:
    """True when the IP literal ``address`` is one of this computer's; a name is never looked up."""
    try:
        parsed = ipaddress.ip_address(address)
        family = socket.AF_INET6 if parsed.version == 6 else socket.AF_INET
        with socket.socket(family, socket.SOCK_DGRAM) as sock:
            sock.bind((address, 0))
    except (OSError, ValueError):
        return False
    return not parsed.is_multicast


def bind_covers(bind_host: str, address: str) -> bool:
    """True when a server bound to ``bind_host`` is the one this computer serves ``address`` with.

    ``address`` is the host a launch asked for. A wildcard covers a wildcard of its own family
    and this computer's addresses of that family; any other bind covers only itself.
    """
    bound = bind_host.strip().strip("[]").lower()
    wanted = address.strip().strip("[]").lower()
    if not is_wildcard_bind(bound):
        return wanted == bound
    if (":" in bound) != (":" in wanted):
        return False
    return is_wildcard_bind(wanted) or is_own_address(wanted)


def local_address(bind_host: str) -> str:
    """The host this computer opens to reach a server bound to ``bind_host``.

    A wildcard is an address to listen on, not one to open, so it becomes loopback. ``::``
    becomes ``::1``, since an IPv6-only socket does not answer on ``127.0.0.1``.
    """
    if not is_wildcard_bind(bind_host):
        return bind_host
    return "::1" if ":" in bind_host else "127.0.0.1"


def network_address(bind_host: str) -> str | None:
    """The address other devices use for a wildcard bind, or None.

    It is this computer's address on its default route: IPv4 for ``0.0.0.0`` or a blank host,
    IPv6 for ``::``, since whether ``::`` also accepts IPv4 depends on the operating system.
    """
    if not is_wildcard_bind(bind_host):
        return None
    # Documentation addresses: connecting a datagram socket only picks a route; nothing is sent.
    family, probe = socket.AF_INET, "192.0.2.1"
    if ":" in bind_host:
        family, probe = socket.AF_INET6, "2001:db8::1"
    try:
        with socket.socket(family, socket.SOCK_DGRAM) as sock:
            sock.connect((probe, 9))
            address = str(sock.getsockname()[0])
    except OSError:
        return None
    parsed = ipaddress.ip_address(address)
    # An IPv6 link-local address only opens with an interface name added on the other device.
    unusable = parsed.is_loopback or parsed.is_unspecified
    return None if unusable or (parsed.version == 6 and parsed.is_link_local) else address

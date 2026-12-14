"""Why a network failure happened, as a word from a closed set, decided by exception types.

Shared by the in-process classifier (``services.pipeline.install_failure``) and the desktop
download child (``util.hf_fetch_child``), so a failure reads the same wherever it was raised.
Only ``isinstance`` checks and class names are used; no exception text is read, so no URL,
host or path can reach the result. Kept free of heavy imports: the child loads it at startup.
"""

from __future__ import annotations

import http.client
import socket
import ssl
import urllib.error
from collections.abc import Callable
from typing import Literal, cast, get_args

NetworkCause = Literal[
    "tls_verify",
    "tls_handshake",
    "trust_store_missing",
    "dns",
    "timeout",
    "refused",
    "reset",
    "redirect_refused",
    "offline",
    "other_network",
]
NETWORK_CAUSES: frozenset[str] = frozenset(get_args(NetworkCause))

CHAIN_DEPTH = 8
"""Links read along one failure's chain (``__cause__``, ``__context__``, a URL error's reason)."""


def is_httpx(link: BaseException, name: str) -> bool:
    """``link`` is (a subclass of) the httpx class ``name``, matched without importing httpx."""
    return any(
        c.__module__.split(".")[0] == "httpx" and c.__name__ == name for c in type(link).__mro__
    )


def is_transport_failure(exc: BaseException) -> bool:
    """A standard-library error that means the transfer itself failed.

    A raw ``ssl.SSLError`` is TLS failing mid-transfer, and ``http.client.IncompleteRead`` is
    the server closing the connection before the whole body arrived.
    """
    return isinstance(
        exc,
        urllib.error.URLError
        | TimeoutError
        | ConnectionError
        | ssl.SSLError
        | http.client.IncompleteRead,
    )


def transport_cause(link: BaseException) -> NetworkCause | None:
    """The cause one exception names by its type, or None when it names none."""
    from huggingface_hub.errors import OfflineModeIsEnabled

    if isinstance(link, ssl.SSLCertVerificationError):
        return "tls_verify"
    if isinstance(link, ssl.SSLError):
        return "tls_handshake"
    if isinstance(link, socket.gaierror):
        return "dns"
    if isinstance(link, TimeoutError):
        return "timeout"
    if isinstance(link, ConnectionRefusedError):
        return "refused"
    if isinstance(link, OfflineModeIsEnabled):
        return "offline"
    if isinstance(link, ConnectionError | http.client.IncompleteRead):
        return "reset"
    if is_httpx(link, "ConnectTimeout"):
        return "timeout"
    return None


def closed_cause(value: object) -> NetworkCause | None:
    """``value`` when it is a word of the closed list (as a download child sent it), else None."""
    return cast(NetworkCause, value) if isinstance(value, str) and value in NETWORK_CAUSES else None


def chain_links(
    exc: BaseException,
    *,
    found: list[BaseException],
    stop: Callable[[BaseException], bool] = lambda _: False,
) -> list[BaseException]:
    """Append to ``found`` each exception on ``exc``'s chain, nearest first (breadth first).

    At most ``CHAIN_DEPTH`` new links; one already in ``found`` is not read again, so a cycle
    ends. A link ``stop`` accepts is kept but its chain is not followed. Returns the links
    ``stop`` accepted, in the order they were found.
    """
    stopped: list[BaseException] = []
    added = 0
    queue: list[BaseException] = [exc]
    while queue and added < CHAIN_DEPTH:
        item = queue.pop(0)
        if any(item is seen for seen in found):
            continue
        found.append(item)
        added += 1
        if stop(item):
            stopped.append(item)
            continue
        if isinstance(item, urllib.error.URLError) and isinstance(item.reason, BaseException):
            queue.append(item.reason)
        for nxt in (item.__cause__, item.__context__):
            if nxt is not None:
                queue.append(nxt)
    return stopped


def chain_cause(exc: BaseException) -> NetworkCause:
    """The nearest cause on ``exc``'s chain, or ``other_network``."""
    links: list[BaseException] = []
    chain_links(exc, found=links)
    for link in links:
        if (cause := transport_cause(link)) is not None:
            return cause
    return "other_network"

"""The host's broker over HTTP (``docs/guest-inbox.md`` § Wire protocol). Standard library only.

Errors name the operation, the status and the broker's error
code, never a URL, a header or a body, and drop their cause, which could name one.
"""

from __future__ import annotations

import http.client
import json
import re
from collections.abc import Callable, Mapping, MutableMapping, Sequence
from typing import Any, TypeVar

from podcast_mcp.engines.guest_inbox import Rejected
from podcast_mcp.engines.guest_inbox_capability import InboxCapability, Revocation
from podcast_mcp.engines.guest_inbox_host_port import (
    AttemptRef,
    BrokerDenied,
    BrokerError,
    BrokerUnavailable,
    CapabilityConflict,
    HostCredentials,
    HostEvent,
    InboxStateView,
    NotEntitled,
    ObjectGone,
    Page,
)
from podcast_mcp.engines.guest_inbox_wire import CapabilityId, KeyId, Sha256
from podcast_mcp.services.record.inbox import http_wire as wire
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.https_exchange import exchange

_CONTROL_TIMEOUT_SEC = 30.0
_FETCH_TIMEOUT_SEC = 900.0
# A slow link may take the whole fetch timeout, but not stop.
_FETCH_STALL_SEC = 30.0
_MAX_JSON_BYTES = 8 * 1024 * 1024
_LOOPBACK_HOSTS = ("127.0.0.1", "[::1]", "localhost")
_ORIGIN = re.compile(r"(https?)://(\[::1\]|[a-z0-9._-]+)(?::([1-9][0-9]{0,4}))?")
_DEFAULT_PORTS = {"https": 443, "http": 80}

Exchange = Callable[..., tuple[int, bytes]]
_Reply = TypeVar("_Reply")


def _checked_origin(origin: str) -> str:
    """``https://host[:port]`` as written, or ``http`` to this computer. Nothing is normalized."""
    found = _ORIGIN.fullmatch(origin)
    if found:
        scheme, host, port = found.groups()
        if (scheme == "https" or host in _LOOPBACK_HOSTS) and (
            port is None or (int(port) <= 65_535 and int(port) != _DEFAULT_PORTS[scheme])
        ):
            return origin
    raise CodedValueError(
        "the inbox broker origin must be a bare https origin", code="inbox_bad_origin"
    )


def _json(raw: bytes) -> Any:
    try:
        return json.loads(raw.decode("utf-8"))
    except RecursionError:
        raise CodedValueError("nested too deep", code="inbox_bad_reply") from None


class HttpHostBroker:
    """``HostBroker`` and ``HostCapabilities``. ``credentials`` is asked once for every request,
    with its URL without the query."""

    def __init__(
        self, origin: str, credentials: HostCredentials, *, exchange: Exchange = exchange
    ) -> None:
        self._origin = _checked_origin(origin)
        self._credentials = credentials
        self._exchange = exchange

    def __repr__(self) -> str:
        return f"HttpHostBroker(origin={self._origin!r})"

    def list_attempts(self, cursor: str | None = None) -> Page:
        query = ""
        if cursor is not None:
            if not wire.is_cursor(cursor):
                raise BrokerUnavailable("inbox list: bad cursor")
            query = f"?cursor={cursor}"
        status, raw = self._send("list", "GET", f"attempts{query}")
        if status != 200:
            raise self._failed("list", status, raw)
        try:
            return wire.decode_page(_json(raw))
        except ValueError:
            raise BrokerUnavailable("inbox list: unreadable reply") from None

    def fetch(self, ref: AttemptRef, name: str, max_bytes: int) -> bytes:
        if not wire.is_object_name(name):
            raise BrokerUnavailable("inbox fetch: bad object name")
        status, raw = self._send(
            "fetch",
            "GET",
            f"{self._attempt(ref)}/objects/{name}",
            timeout=_FETCH_TIMEOUT_SEC,
            stall=_FETCH_STALL_SEC,
            limit=max_bytes,
        )
        if status == 200:
            return raw
        raise self._failed("fetch", status, raw)

    def report(self, ref: AttemptRef, event: HostEvent) -> InboxStateView | Rejected:
        body = json.dumps(wire.encode_event(event)).encode("utf-8")
        status, raw = self._send("report", "POST", f"{self._attempt(ref)}/events", body=body)
        if status in (200, 409):
            try:
                return wire.decode_report(status, _json(raw))
            except ValueError:
                raise BrokerUnavailable(f"inbox report: unreadable reply, HTTP {status}") from None
        raise self._failed("report", status, raw)

    def register(self, cap: InboxCapability, token_hash: Sha256, not_after_ns: int) -> int:
        body = wire.encode_registration(cap, token_hash, not_after_ns)
        path = f"{cap.capability_id.hex()}/register"
        return self._change("register", path, body, wire.decode_registered)

    def renew(self, capability_id: CapabilityId, not_after_ns: int) -> int:
        body = wire.encode_renewal(not_after_ns)
        path = f"{capability_id.hex()}/renew"
        return self._change("renew", path, body, wire.decode_registered)

    def revoke(self, capability_id: CapabilityId, revocations: Sequence[Revocation]) -> None:
        body = wire.encode_revocations(revocations)
        self._change("revoke", f"{capability_id.hex()}/revoke", body, wire.decode_done)

    def retire_key(self, key: KeyId) -> None:
        body = wire.encode_retired_key(key)
        self._change("retire key", "retire-key", body, wire.decode_done)

    def _change(
        self,
        operation: str,
        path: str,
        body: Mapping[str, object],
        decode: Callable[[object], _Reply],
    ) -> _Reply:
        """One capability route: the only ones that answer ``conflict`` or ``not_entitled``."""
        status, raw = self._send(
            operation, "POST", f"capabilities/{path}", body=json.dumps(body).encode("utf-8")
        )
        if status == 200:
            try:
                return decode(_json(raw))
            except ValueError:
                raise BrokerUnavailable(f"inbox {operation}: unreadable reply") from None
        failed = self._failed(operation, status, raw)
        code = self._code(raw)
        if status == 409 and code == "conflict":
            raise CapabilityConflict(str(failed))
        if status == 403 and code == "not_entitled":
            raise NotEntitled(str(failed))
        raise failed

    @staticmethod
    def _attempt(ref: AttemptRef) -> str:
        ids = (ref.capability_id, ref.envelope_id, ref.header_hash)
        return "attempts/" + "/".join(part.hex() for part in ids)

    def _send(
        self,
        operation: str,
        method: str,
        path: str,
        *,
        body: bytes | None = None,
        timeout: float | None = None,
        limit: int | None = None,
        stall: float | None = None,
    ) -> tuple[int, bytes]:
        timeout = _CONTROL_TIMEOUT_SEC if timeout is None else timeout
        limit = _MAX_JSON_BYTES if limit is None else limit
        url = f"{self._origin}/inbox/v1/host/{path}"
        headers = self._headers(method, url.partition("?")[0])
        if body is not None:
            headers["Content-Type"] = "application/json"
        try:
            status, raw = self._exchange(
                method, url, headers, body, timeout=timeout, limit=limit, stall=stall, framed=True
            )
        # ``ValueError``: a credential that is no header value, which the message would quote.
        except (OSError, ValueError, http.client.HTTPException):
            raise BrokerUnavailable(f"inbox {operation}: no answer") from None
        # A fetch keeps the byte over its limit, so the caller sees the object is too long.
        if operation != "fetch" and len(raw) > limit:
            raise BrokerUnavailable(f"inbox {operation}: reply too large")
        return status, raw

    def _headers(self, method: str, url: str) -> MutableMapping[str, str]:
        try:
            headers: Mapping[str, str] = self._credentials(method, url)
            return dict(headers)
        except BrokerError:
            raise
        except Exception:
            raise BrokerDenied("no host credential for the inbox broker") from None

    @staticmethod
    def _code(raw: bytes) -> str | None:
        try:
            return wire.error_code(_json(raw))
        except ValueError:
            return None

    @classmethod
    def _failed(cls, operation: str, status: int, raw: bytes) -> BrokerError:
        code = cls._code(raw)
        message = f"inbox {operation}: HTTP {status}" + (f" {code}" if code else "")
        if status in (401, 403):
            return BrokerDenied(message)
        if operation == "fetch" and status == 404 and code == "object_gone":
            return ObjectGone(message)
        return BrokerUnavailable(message)

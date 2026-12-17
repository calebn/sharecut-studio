"""Bounded, caller-isolated legacy cancellation correlation for stateless host MCP (#151)."""

from __future__ import annotations

import asyncio
import contextlib
import json
import threading
import time
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from urllib.parse import parse_qs

import anyio
from mcp.server.streamable_http_manager import HANDSHAKE_PROTOCOL_VERSIONS
from mcp.shared.dispatcher import as_request_id, coerce_request_id
from mcp.types import RequestId
from starlette.types import Scope

DEFAULT_CANCEL_MAX_ENTRIES = 256
DEFAULT_CANCEL_TTL_SECONDS = 3600.0
MAX_INSPECT_BODY_BYTES = 1024 * 1024
_MAX_CLIENT_ID_LEN = 128

_CLIENT_HEADERS = (b"x-mcp-client-id", b"x-sharecut-client")


def _clean_client_id(raw: str) -> tuple[str | None, str | None, str | None]:
    if not raw or len(raw) > _MAX_CLIENT_ID_LEN or raw.strip() != raw:
        return (
            None,
            "mcp_client_invalid",
            "Client identifier must be 1..128 non-padded characters.",
        )
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
        return (
            None,
            "mcp_client_invalid",
            "Client identifier contains invalid control characters.",
        )
    return raw, None, None


def extract_client_scope(scope: Scope) -> tuple[str | None, str | None, str | None]:
    """Return ``(client_id, error_code, error_message)`` from ``?client=`` and client headers."""
    qs = parse_qs((scope.get("query_string") or b"").decode("latin-1"), keep_blank_values=True)
    query_clients = qs.get("client")
    header_values: list[str] = []
    for key, value in scope.get("headers", ()):
        if key.lower() in _CLIENT_HEADERS:
            header_values.append(value.decode("latin-1"))

    candidates: list[str] = []
    if query_clients is not None:
        if len(set(query_clients)) > 1:
            return None, "mcp_client_mismatch", "Repeated ?client query parameters must match."
        candidates.append(query_clients[0])
    if header_values:
        if len(set(header_values)) > 1:
            return None, "mcp_client_mismatch", "Client identifier headers do not match."
        candidates.append(header_values[0])

    if not candidates:
        return None, None, None
    if len(set(candidates)) > 1:
        return (
            None,
            "mcp_client_mismatch",
            "Client identifier in query parameter and header do not match.",
        )
    return _clean_client_id(candidates[0])


def header_value(scope: Scope, name: bytes) -> str | None:
    """Return the first HTTP header matching lowercase ASCII *name*, or ``None``."""
    target = name.lower()
    for key, value in scope.get("headers", ()):
        if key.lower() == target:
            return value.decode("latin-1")
    return None


def is_legacy_protocol_version(protocol_version: str | None) -> bool:
    """Whether *protocol_version* routes to the SDK's legacy stateless handler."""
    return protocol_version is None or protocol_version in HANDSHAKE_PROTOCOL_VERSIONS


def _normalize_id(raw: object) -> RequestId | None:
    rid = as_request_id(raw)
    if rid is None:
        return None
    return coerce_request_id(rid)


@dataclass(frozen=True, slots=True)
class ParsedMcpPost:
    """Lightweight classification of an inbound ``POST /mcp`` JSON-RPC message."""

    request_id: RequestId | None = None
    is_trackable_request: bool = False
    is_cancel_notification: bool = False
    cancel_request_id: RequestId | None = None
    raw_cancel_request_id: object = None
    cancel_reason: str | None = None


def parse_mcp_post_body(body: bytes) -> ParsedMcpPost:
    """Inspect a small JSON-RPC POST body without rejecting anything the SDK owns."""
    if not body or len(body) > MAX_INSPECT_BODY_BYTES:
        return ParsedMcpPost()
    try:
        decoded = json.loads(body)
    except (ValueError, RecursionError):
        return ParsedMcpPost()
    if not isinstance(decoded, Mapping):
        return ParsedMcpPost()

    method = decoded.get("method")
    if "id" not in decoded:
        if method == "notifications/cancelled":
            params = decoded.get("params")
            raw_target = params.get("requestId") if isinstance(params, Mapping) else None
            raw_reason = params.get("reason") if isinstance(params, Mapping) else None
            return ParsedMcpPost(
                is_cancel_notification=True,
                cancel_request_id=_normalize_id(raw_target),
                raw_cancel_request_id=raw_target,
                cancel_reason=raw_reason if isinstance(raw_reason, str) else None,
            )
        return ParsedMcpPost()

    req_id = _normalize_id(decoded.get("id"))
    if req_id is not None and isinstance(method, str) and method != "initialize":
        return ParsedMcpPost(request_id=req_id, is_trackable_request=True)
    return ParsedMcpPost()


@dataclass(eq=False, slots=True)
class InFlightHostCall:
    """Tracked active host MCP call eligible for isolated legacy cancellation."""

    key: tuple[str | None, str, str | None, RequestId]
    loop: asyncio.AbstractEventLoop
    created_at: float
    handle_id: str = field(default_factory=lambda: uuid.uuid4().hex)
    cancelled: threading.Event = field(default_factory=threading.Event)
    reason: str | None = None
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _scopes: list[anyio.CancelScope] = field(default_factory=list)
    closed: bool = False

    def attach_scope(self, scope: anyio.CancelScope) -> bool:
        """Attach an active ``CancelScope``; returns ``False`` if already cancelled."""
        with self._lock:
            if self.cancelled.is_set() or self.closed:
                return False
            self._scopes.append(scope)
            return True

    def detach_scope(self, scope: anyio.CancelScope) -> None:
        """Detach a finished ``CancelScope``."""
        with self._lock:
            self._scopes = [item for item in self._scopes if item is not scope]

    def cancel(self, reason: str | None = None) -> None:
        """Signal cancellation idempotently across threads and AnyIO tasks."""
        with self._lock:
            if self.closed:
                return
            if not self.cancelled.is_set():
                self.reason = reason
            self.cancelled.set()
            scopes = list(self._scopes)
        if scopes and not self.loop.is_closed():
            for scope in scopes:
                with contextlib.suppress(RuntimeError):
                    self.loop.call_soon_threadsafe(scope.cancel)

    def mark_closed(self) -> None:
        with self._lock:
            self.closed = True
            self._scopes.clear()

    def cancel_message(self) -> str:
        if self.reason:
            return f"Request cancelled: {self.reason}"
        return "Request cancelled"


class HostMcpCancelRegistry:
    """Bounded, TTL-enforced registry mapping ``(project, profile, client, id)`` to active calls."""

    def __init__(
        self,
        *,
        max_entries: int = DEFAULT_CANCEL_MAX_ENTRIES,
        ttl_seconds: float = DEFAULT_CANCEL_TTL_SECONDS,
    ) -> None:
        if max_entries < 1:
            raise ValueError("max_entries must be >= 1")
        if ttl_seconds <= 0:
            raise ValueError("ttl_seconds must be > 0")
        self._max_entries = max_entries
        self._ttl_seconds = ttl_seconds
        self._lock = threading.Lock()
        self._entries: dict[
            tuple[str | None, str, str | None, RequestId], list[InFlightHostCall]
        ] = {}
        self._total = 0
        self._shutdown = False

    def _purge_expired_locked(self, now: float) -> list[InFlightHostCall]:
        expired: list[InFlightHostCall] = []
        empty_keys: list[tuple[str | None, str, str | None, RequestId]] = []
        for key, items in self._entries.items():
            kept: list[InFlightHostCall] = []
            for item in items:
                if now - item.created_at >= self._ttl_seconds:
                    expired.append(item)
                else:
                    kept.append(item)
            if len(kept) != len(items):
                self._total -= len(items) - len(kept)
                if kept:
                    self._entries[key] = kept
                else:
                    empty_keys.append(key)
        for key in empty_keys:
            self._entries.pop(key, None)
        return expired

    def register(
        self,
        *,
        project_key: str | None,
        profile: str,
        client_scope: str | None,
        request_id: RequestId,
        loop: asyncio.AbstractEventLoop,
    ) -> tuple[InFlightHostCall | None, str | None]:
        """Register an in-flight call, returning ``(handle, refusal_code)``."""
        now = time.monotonic()
        with self._lock:
            expired = self._purge_expired_locked(now)
            if self._shutdown:
                return None, "mcp_cancel_shutdown"
            if self._total >= self._max_entries:
                return None, "mcp_cancel_capacity_exceeded"
            key = (project_key, profile, client_scope, request_id)
            handle = InFlightHostCall(key=key, loop=loop, created_at=now)
            self._entries.setdefault(key, []).append(handle)
            self._total += 1
        for item in expired:
            item.cancel("Request exceeded host MCP correlation TTL")
            item.mark_closed()
        return handle, None

    def unregister(self, handle: InFlightHostCall) -> None:
        """Remove one specific completed/disconnected call handle."""
        with self._lock:
            items = self._entries.get(handle.key)
            if items:
                for idx, candidate in enumerate(items):
                    if candidate is handle:
                        items.pop(idx)
                        self._total -= 1
                        if not items:
                            self._entries.pop(handle.key, None)
                        break
        handle.mark_closed()

    def cancel(
        self,
        *,
        project_key: str | None,
        profile: str,
        client_scope: str | None,
        request_id: RequestId,
        reason: str | None = None,
    ) -> str:
        """Cancel one unambiguously matched call; returns ``cancelled|not_found|ambiguous|shutdown``."""
        now = time.monotonic()
        target: InFlightHostCall | None = None
        with self._lock:
            expired = self._purge_expired_locked(now)
            if self._shutdown:
                return "shutdown"
            key = (project_key, profile, client_scope, request_id)
            matches = list(self._entries.get(key, ()))
            if len(matches) == 1:
                target = matches[0]
            elif len(matches) > 1:
                result = "ambiguous"
            else:
                result = "not_found"
        for item in expired:
            item.cancel("Request exceeded host MCP correlation TTL")
            item.mark_closed()
        if target is not None:
            target.cancel(reason)
            return "cancelled"
        return result

    def shutdown(self) -> None:
        """Cancel and clear every tracked entry on server shutdown."""
        with self._lock:
            self._shutdown = True
            all_items = [item for items in self._entries.values() for item in items]
            self._entries.clear()
            self._total = 0
        for item in all_items:
            item.cancel("Host MCP server shutting down")
            item.mark_closed()

    def __len__(self) -> int:
        now = time.monotonic()
        with self._lock:
            expired = self._purge_expired_locked(now)
            total = self._total
        for item in expired:
            item.cancel("Request exceeded host MCP correlation TTL")
            item.mark_closed()
        return total

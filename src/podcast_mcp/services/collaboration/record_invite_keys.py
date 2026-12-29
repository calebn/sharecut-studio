"""Ephemeral, RAM-only host-browser live E2EE invite key handoff (#7096).

The host browser's non-extractable signing key stays in IndexedDB and never leaves
the browser. When an authorized host or delegated assistant delivers a guest
recording-room invite, this broker performs a single-use challenge-response over
the authenticated host WebSocket (or local ``0600``-token Studio handoff across
processes) to obtain only the public host key fingerprint and 32-byte link secret
for the URL fragment ``#e2ee=<fingerprint>.<secret>``. Nothing is persisted to
disk, sqlite, logs, or sent to any relay.
"""

from __future__ import annotations

import asyncio
import base64
import http.client
import ipaddress
import json
import re
import secrets
import ssl
import threading
from collections.abc import Callable, Coroutine
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from podcast_mcp.config.runtime import is_loopback_host
from podcast_mcp.services.app import (
    HANDOFF_TOKEN_HEADER,
    ProjectWorkspace,
    StudioHost,
    read_studio_host,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.process import pid_is_alive

_FINGERPRINT_RE = re.compile(r"^[A-Za-z0-9_-]{43}$")
_B64U_RE = re.compile(r"^[A-Za-z0-9_-]+$")
_LINK_SECRET_BYTES = 32
_E2EE_FRAGMENT_KEY = "e2ee"
HANDOFF_RECORD_INVITE_KEYS_PATH = "/api/handoff/record-invite-keys"


@dataclass(frozen=True, slots=True)
class RecordInviteKeyMaterial:
    """Validated ephemeral E2EE fragment material for one recording-room invite."""

    host_fingerprint: str
    link_secret: str

    def __repr__(self) -> str:
        return "RecordInviteKeyMaterial(host_fingerprint=<redacted>, link_secret=<redacted>)"


def validate_invite_key_material(
    host_fingerprint: str,
    link_secret: str,
) -> RecordInviteKeyMaterial:
    """Validate base64url host SHA-256 fingerprint and 32-byte link secret."""
    fp = (host_fingerprint or "").strip()
    sec = (link_secret or "").strip()
    if not _FINGERPRINT_RE.fullmatch(fp):
        raise CodedValueError("Invalid E2EE host key fingerprint.", code="invalid_e2ee_keys")
    if not sec or not _B64U_RE.fullmatch(sec):
        raise CodedValueError("Invalid E2EE link secret.", code="invalid_e2ee_keys")
    padded = sec + ("=" * ((4 - len(sec) % 4) % 4))
    try:
        raw = base64.urlsafe_b64decode(padded.encode("ascii"))
    except ValueError as exc:
        raise CodedValueError(
            "Invalid E2EE link secret encoding.", code="invalid_e2ee_keys"
        ) from exc
    if len(raw) != _LINK_SECRET_BYTES:
        raise CodedValueError("E2EE link secret must be 32 bytes.", code="invalid_e2ee_keys")
    return RecordInviteKeyMaterial(host_fingerprint=fp, link_secret=sec)


def attach_e2ee_fragment(url: str, keys: RecordInviteKeyMaterial) -> str:
    """Attach ``#e2ee=<fingerprint>.<secret>`` matching ``roomLink.ts::withRoomLinkKeys``."""
    base, sep, existing = url.partition("#")
    kept = [
        part
        for part in (existing.split("&") if sep else [])
        if part and not part.startswith(f"{_E2EE_FRAGMENT_KEY}=")
    ]
    kept.append(f"{_E2EE_FRAGMENT_KEY}={keys.host_fingerprint}.{keys.link_secret}")
    return f"{base}#{'&'.join(kept)}"


WsSendFn = Callable[[dict[str, Any]], Coroutine[Any, Any, None]]


def normalize_origin(origin: str | None) -> str | None:
    """Return canonical ``scheme://host:port`` for an origin URL, or None if invalid/absent."""
    raw = (origin or "").strip()
    if not raw:
        return None
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").strip().lower()
    if scheme not in ("http", "https") or not host:
        return None
    port = parsed.port or (443 if scheme == "https" else 80)
    formatted_host = f"[{host}]" if ":" in host else host
    return f"{scheme}://{formatted_host}:{port}"


def is_direct_ip_origin(origin: str | None) -> bool:
    """True when ``origin`` targets a local/LAN IP literal or loopback rather than a relay domain."""
    raw = (origin or "").strip()
    if not raw:
        return False
    host = (urlparse(raw).hostname or "").strip().lower()
    if not host:
        return False
    if is_loopback_host(host):
        return True
    try:
        ipaddress.ip_address(host)
    except ValueError:
        return False
    return True


def _studio_host_origin(host: StudioHost) -> str | None:
    scheme = "https" if host.tls else "http"
    formatted_host = f"[{host.host}]" if ":" in host.host else host.host
    return normalize_origin(f"{scheme}://{formatted_host}:{host.port}")


@dataclass
class _RegisteredHostSocket:
    loop: asyncio.AbstractEventLoop
    send: WsSendFn
    origin: str | None = None


@dataclass
class _PendingKeySlot:
    workspace_key: str
    session_id: str
    event: threading.Event = field(default_factory=threading.Event)
    result: RecordInviteKeyMaterial | None = None


class HostInviteKeyBroker:
    """Process-local, RAM-only challenge-response broker over authenticated host WebSockets."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._sockets: dict[str, dict[str, _RegisteredHostSocket]] = {}
        self._pending: dict[str, _PendingKeySlot] = {}

    def register_host_socket(
        self,
        workspace_key: str,
        loop: asyncio.AbstractEventLoop,
        send: WsSendFn,
        *,
        origin: str | None = None,
    ) -> str:
        reg_id = secrets.token_hex(8)
        with self._lock:
            self._sockets.setdefault(workspace_key, {})[reg_id] = _RegisteredHostSocket(
                loop=loop,
                send=send,
                origin=normalize_origin(origin),
            )
        return reg_id

    def unregister_host_socket(self, workspace_key: str, reg_id: str) -> None:
        with self._lock:
            group = self._sockets.get(workspace_key)
            if group is None:
                return
            group.pop(reg_id, None)
            if not group:
                self._sockets.pop(workspace_key, None)

    def has_active_host_browser(self, workspace_key: str) -> bool:
        with self._lock:
            return bool(self._sockets.get(workspace_key))

    def fulfill_request(
        self,
        workspace_key: str,
        *,
        request_id: str,
        session_id: str,
        host_fingerprint: str,
        link_secret: str,
    ) -> bool:
        try:
            material = validate_invite_key_material(host_fingerprint, link_secret)
        except CodedValueError:
            return False
        with self._lock:
            slot = self._pending.get(request_id)
            if slot is None:
                return False
            if slot.workspace_key != workspace_key or slot.session_id != session_id:
                return False
            self._pending.pop(request_id, None)
            slot.result = material
            slot.event.set()
            return True

    def request_keys(
        self,
        workspace_key: str,
        session_id: str,
        *,
        expected_origin: str | None = None,
        timeout_sec: float = 5.0,
    ) -> RecordInviteKeyMaterial | None:
        required_origin = (
            normalize_origin(expected_origin) if is_direct_ip_origin(expected_origin) else None
        )
        with self._lock:
            all_targets = list(self._sockets.get(workspace_key, {}).values())
            targets = (
                [t for t in all_targets if t.origin == required_origin]
                if required_origin is not None
                else all_targets
            )
            if not targets:
                return None
            request_id = secrets.token_urlsafe(16)
            slot = _PendingKeySlot(workspace_key=workspace_key, session_id=session_id)
            self._pending[request_id] = slot

        frame: dict[str, Any] = {
            "plane": "record",
            "type": "InviteKeysRequest",
            "request_id": request_id,
            "session_id": session_id,
        }
        dispatched = False
        try:
            for target in targets:
                if target.loop.is_closed():
                    continue
                try:
                    asyncio.run_coroutine_threadsafe(target.send(frame), target.loop)
                    dispatched = True
                except RuntimeError:
                    continue
            if not dispatched:
                return None
            slot.event.wait(timeout=max(0.1, float(timeout_sec)))
            return slot.result
        finally:
            with self._lock:
                self._pending.pop(request_id, None)


_BROKER = HostInviteKeyBroker()


def get_host_invite_key_broker() -> HostInviteKeyBroker:
    """Return the process-local RAM-only host-browser E2EE invite key broker."""
    return _BROKER


def workspace_broker_key(project_path: Path | str) -> str:
    return str(Path(project_path).resolve().parent)


def request_studio_host_invite_keys(
    project_path: Path,
    session_id: str,
    *,
    expected_origin: str | None = None,
    timeout_sec: float = 5.0,
) -> RecordInviteKeyMaterial | None:
    """Ask a running local Studio serving ``project_path`` for ephemeral live E2EE invite keys."""
    host = read_studio_host(project_path)
    if host is None or not pid_is_alive(host.pid):
        return None
    if is_direct_ip_origin(expected_origin) and _studio_host_origin(host) != normalize_origin(
        expected_origin
    ):
        return None
    body = json.dumps(
        {
            "path": str(project_path.resolve()),
            "session_id": session_id,
            "timeout_sec": float(timeout_sec),
        }
    ).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        HANDOFF_TOKEN_HEADER: host.token,
    }
    http_timeout = max(1.0, float(timeout_sec) + 2.0)
    conn: http.client.HTTPConnection | None = None
    try:
        if host.tls:
            context = ssl.create_default_context()
            if host.tls_certfile:
                context.load_verify_locations(cafile=host.tls_certfile)
            conn = http.client.HTTPSConnection(
                host.host, host.port, timeout=http_timeout, context=context
            )
        else:
            conn = http.client.HTTPConnection(host.host, host.port, timeout=http_timeout)
        conn.request("POST", HANDOFF_RECORD_INVITE_KEYS_PATH, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read(16_384)
        if resp.status != 200:
            return None
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict) or not data.get("ok"):
            return None
        return validate_invite_key_material(
            str(data.get("host_fingerprint") or ""),
            str(data.get("link_secret") or ""),
        )
    except (OSError, http.client.HTTPException, ssl.SSLError, ValueError, CodedValueError):
        return None
    finally:
        if conn is not None:
            conn.close()


def resolve_live_record_invite_keys(
    ws: ProjectWorkspace,
    session_id: str,
    *,
    expected_origin: str | None = None,
    timeout_sec: float = 5.0,
) -> RecordInviteKeyMaterial | None:
    """Obtain live E2EE invite keys from an in-process or locally-announced Studio browser."""
    key = workspace_broker_key(ws.path)
    direct = get_host_invite_key_broker().request_keys(
        key,
        session_id,
        expected_origin=expected_origin,
        timeout_sec=timeout_sec,
    )
    if direct is not None:
        return direct
    return request_studio_host_invite_keys(
        ws.path,
        session_id,
        expected_origin=expected_origin,
        timeout_sec=timeout_sec,
    )

"""WebRTC ICE server resolution, TURN REST HMAC-SHA1 minting, and external provider fetch."""

from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import logging
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from typing import IO, Any, NotRequired

from typing_extensions import TypedDict

from podcast_mcp.config.ice import (
    DEFAULT_ICE_STUN_URLS,
    IceConfig,
    clamp_turn_ttl,
)
from podcast_mcp.config.runtime import (
    RuntimeConfigError,
    is_loopback_host,
    load_ice_config,
)
from podcast_mcp.util.asset_sources import https_context
from podcast_mcp.util.coded_error import CodedValueError

log = logging.getLogger(__name__)

_STUN_SCHEMES: frozenset[str] = frozenset({"stun", "stuns"})
_TURN_SCHEMES: frozenset[str] = frozenset({"turn", "turns"})
_ALL_ICE_SCHEMES: frozenset[str] = _STUN_SCHEMES | _TURN_SCHEMES
_SAFE_SCOPE_STRIP_RE = re.compile(r"[^A-Za-z0-9:_-]+")
_PROVIDER_TIMEOUT_SEC = 3.0
_PROVIDER_MAX_BODY_BYTES = 65_536


class IceServerDict(TypedDict):
    """Single WebRTC ``RTCIceServer`` entry."""

    urls: list[str]
    username: NotRequired[str]
    credential: NotRequired[str]


class IceServersBundle(TypedDict):
    """Resolved ICE servers and credential expiry metadata for a live recording room."""

    ice_servers: list[IceServerDict]
    expires_at_ms: int | None
    has_turn: bool


IceProviderFetcher = Callable[[str, int, str, str], Mapping[str, Any]]


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse HTTP redirects so Bearer tokens are never forwarded across origins."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        raise urllib.error.HTTPError(
            req.full_url, code, "redirects are not permitted for TURN providers", headers, None
        )


def sanitize_ice_scope(scope: str) -> str:
    """Return a safe opaque room scope (``[A-Za-z0-9:_-]{1,64}``), never leaking paths."""
    raw = scope.strip()
    if not raw:
        return "room"
    if "/" in raw or "\\" in raw:
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
        return f"s-{digest}"
    cleaned = _SAFE_SCOPE_STRIP_RE.sub("", raw)[:64]
    return cleaned or "room"


def _valid_host_port(host_port: str) -> bool:
    if not host_port:
        return False
    if host_port.startswith("["):
        end = host_port.find("]")
        if end <= 1:
            return False
        rest = host_port[end + 1 :]
        if not rest:
            return True
        if not rest.startswith(":"):
            return False
        port_text = rest[1:]
    elif ":" in host_port:
        host, port_text = host_port.rsplit(":", 1)
        if not host:
            return False
    else:
        return True
    if not port_text.isdigit():
        return False
    port = int(port_text)
    return 1 <= port <= 65535


def validate_ice_url(
    raw: str,
    *,
    allowed_schemes: frozenset[str] = _ALL_ICE_SCHEMES,
) -> str | None:
    """Validate one STUN/TURN URI against allowed schemes and basic RFC 7064/7065 syntax."""
    text = raw.strip()
    if not text:
        return None
    if any(ch.isspace() or ord(ch) < 0x20 for ch in text) or ":" not in text:
        log.warning("Ignoring malformed ICE URL entry")
        return None
    scheme_raw, rest = text.split(":", 1)
    scheme = scheme_raw.lower()
    if scheme not in allowed_schemes:
        log.warning("Ignoring ICE URL with disallowed scheme %r", scheme_raw[:16])
        return None
    if not rest or rest.startswith("/") or "@" in rest or "#" in rest:
        log.warning("Ignoring malformed ICE URL for scheme %r", scheme)
        return None
    host_port = rest.split("?", 1)[0]
    if "/" in host_port or not _valid_host_port(host_port):
        log.warning("Ignoring ICE URL with invalid host/port for scheme %r", scheme)
        return None
    return f"{scheme}:{rest}"


def _filter_ice_urls(urls: Sequence[str], *, allowed_schemes: frozenset[str]) -> list[str]:
    seen: dict[str, None] = {}
    for raw in urls:
        valid = validate_ice_url(raw, allowed_schemes=allowed_schemes)
        if valid is not None:
            seen[valid] = None
    return list(seen)


def _is_allowed_provider_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(url)
        host = parsed.hostname
        _ = parsed.port
    except ValueError:
        return False
    if not host or parsed.username or parsed.password or parsed.fragment:
        return False
    scheme = parsed.scheme.lower()
    if scheme == "https":
        return True
    return scheme == "http" and is_loopback_host(host)


def _default_fetch_provider(
    url: str,
    ttl_seconds: int,
    scope: str,
    bearer_token: str,
) -> Mapping[str, Any]:
    body = json.dumps({"ttl": ttl_seconds, "scope": scope}).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if bearer_token:
        headers["Authorization"] = f"Bearer {bearer_token}"
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=https_context()),
        _NoRedirectHandler(),
    )
    with opener.open(req, timeout=_PROVIDER_TIMEOUT_SEC) as resp:
        raw = resp.read(_PROVIDER_MAX_BODY_BYTES + 1)
    if len(raw) > _PROVIDER_MAX_BODY_BYTES:
        raise CodedValueError(
            "TURN provider response exceeded maximum allowed size",
            code="ice_provider_invalid_response",
        )
    decoded = json.loads(raw.decode("utf-8"))
    if not isinstance(decoded, Mapping):
        raise CodedValueError(
            "TURN provider response must be a JSON object",
            code="ice_provider_invalid_response",
        )
    return decoded


def _parse_provider_entry(entry: object) -> IceServerDict | None:
    if not isinstance(entry, Mapping):
        return None
    raw_urls = entry.get("urls")
    if isinstance(raw_urls, str):
        candidates: Sequence[str] = (raw_urls,)
    elif isinstance(raw_urls, list) and all(isinstance(u, str) for u in raw_urls):
        candidates = raw_urls
    else:
        return None
    valid_urls = _filter_ice_urls(candidates, allowed_schemes=_ALL_ICE_SCHEMES)
    if not valid_urls:
        return None
    server: IceServerDict = {"urls": valid_urls}
    username = entry.get("username")
    if isinstance(username, str) and username:
        server["username"] = username
    credential = entry.get("credential")
    if isinstance(credential, str) and credential:
        server["credential"] = credential
    return server


def _parse_provider_response(
    payload: Mapping[str, Any],
    *,
    stun_urls: list[str],
    expiry_ms: int,
) -> IceServersBundle | None:
    raw_servers = payload.get("iceServers")
    if raw_servers is None:
        raw_servers = payload.get("ice_servers")
    if not isinstance(raw_servers, list):
        return None
    servers: list[IceServerDict] = []
    for item in raw_servers:
        parsed = _parse_provider_entry(item)
        if parsed is not None:
            servers.append(parsed)
    if not servers:
        return None
    has_stun = any(
        url.startswith(("stun:", "stuns:")) for entry in servers for url in entry["urls"]
    )
    if not has_stun:
        servers.insert(0, {"urls": list(stun_urls)})
    has_turn = any(
        url.startswith(("turn:", "turns:")) for entry in servers for url in entry["urls"]
    )
    raw_expiry = payload.get("expires_at_ms")
    if raw_expiry is None:
        raw_expiry = payload.get("expiresAtMs")
    if isinstance(raw_expiry, int) and not isinstance(raw_expiry, bool) and raw_expiry > 0:
        resolved_expiry: int | None = raw_expiry
    elif has_turn:
        resolved_expiry = expiry_ms
    else:
        resolved_expiry = None
    return {
        "ice_servers": servers,
        "expires_at_ms": resolved_expiry,
        "has_turn": has_turn,
    }


def _mint_turn_rest_entry(
    turn_urls: list[str],
    *,
    secret: str,
    scope: str,
    expiry_sec: int,
) -> IceServerDict:
    username = f"{expiry_sec}:{scope}"
    digest = hmac.new(
        secret.encode("utf-8"),
        username.encode("utf-8"),
        hashlib.sha1,
    ).digest()
    credential = base64.b64encode(digest).decode("ascii")
    return {
        "urls": list(turn_urls),
        "username": username,
        "credential": credential,
    }


def _safe_load_ice_config() -> IceConfig:
    try:
        return load_ice_config()
    except RuntimeConfigError as exc:
        log.warning("Could not load ICE config (%s); falling back to STUN-only", type(exc).__name__)
        return IceConfig()


def resolve_ice_servers(
    scope: str,
    *,
    config: IceConfig | None = None,
    now_s: float | None = None,
    fetch_provider: IceProviderFetcher | None = None,
) -> IceServersBundle:
    """Resolve STUN/TURN ICE servers and ephemeral credentials for a recording room.

    Always returns at least one validated STUN server and falls back cleanly to STUN-only
    when TURN is unconfigured or an external provider request fails.
    """
    cfg = _safe_load_ice_config() if config is None else config
    stun_urls = _filter_ice_urls(cfg.stun_urls, allowed_schemes=_STUN_SCHEMES)
    if not stun_urls:
        stun_urls = list(DEFAULT_ICE_STUN_URLS)

    ttl = clamp_turn_ttl(cfg.turn_ttl_seconds)
    now = time.time() if now_s is None else now_s
    expiry_sec = int(now) + ttl
    expiry_ms = expiry_sec * 1000
    safe_scope = sanitize_ice_scope(scope)

    provider_url = cfg.turn_provider_url.strip()
    if provider_url:
        if _is_allowed_provider_url(provider_url):
            fetcher = _default_fetch_provider if fetch_provider is None else fetch_provider
            try:
                response = fetcher(provider_url, ttl, safe_scope, cfg.turn_provider_token)
                parsed = _parse_provider_response(
                    response,
                    stun_urls=stun_urls,
                    expiry_ms=expiry_ms,
                )
                if parsed is not None:
                    return parsed
                log.warning("TURN provider returned no valid ICE servers; falling back")
            except Exception as exc:
                log.warning("TURN provider fetch failed (%s); falling back", type(exc).__name__)
        else:
            log.warning("Ignoring TURN provider URL with disallowed scheme or host")

    turn_urls = _filter_ice_urls(cfg.turn_urls, allowed_schemes=_TURN_SCHEMES)
    if turn_urls and cfg.turn_secret:
        turn_entry = _mint_turn_rest_entry(
            turn_urls,
            secret=cfg.turn_secret,
            scope=safe_scope,
            expiry_sec=expiry_sec,
        )
        return {
            "ice_servers": [{"urls": stun_urls}, turn_entry],
            "expires_at_ms": expiry_ms,
            "has_turn": True,
        }

    return {
        "ice_servers": [{"urls": stun_urls}],
        "expires_at_ms": None,
        "has_turn": False,
    }

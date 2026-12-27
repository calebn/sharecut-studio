"""Guest's-eye CORS check for object-store media (#1759).

The guest player reads proxy chunks with ``fetch`` from the share page's origin, so the
bucket must answer with ``Access-Control-Allow-Origin`` for that origin. A bucket without the
rule answers ``200`` to a plain ``GET`` (curl works) while every browser fetch fails, which looks
fine to the host and is silent for the guest.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlparse

from podcast_mcp.util.bounded_cache import BoundedCache
from podcast_mcp.util.object_store import MULTIPART_PROBE_PREFIX, resolve_object_store_client

log = logging.getLogger(__name__)

CorsStatus = Literal["ok", "blocked", "unknown"]

_PROBE_TIMEOUT_SEC = 3.0
_OK_TTL_SEC = 300.0
_FAIL_TTL_SEC = 60.0


@dataclass(frozen=True)
class CorsProbe:
    """Result of one guest's-eye request against an object-store URL."""

    status: CorsStatus
    origin: str
    detail: str = ""

    @property
    def blocked(self) -> bool:
        return self.status == "blocked"


Fetcher = Callable[[str, str], "Mapping[str, str] | None"]


def guest_store_origins() -> list[str]:
    """The origins of the URLs a guest's page gets for the configured store; empty without one.

    Read off signed URLs, so a CDN endpoint and the store client's addressing are covered.
    Signing sends nothing to the store.
    """
    try:
        client = resolve_object_store_client(None)
        if client is None:
            return []
        key = f"{MULTIPART_PROBE_PREFIX}origin"
        urls = (
            client.presigned_get_url(key, expires_in=60),
            client.presigned_put_url(key, expires_in=60),
        )
    except Exception as exc:
        log.warning("object-store origins not declared to the relay: %s", type(exc).__name__)
        return []
    signed = (urlparse(url) for url in urls)
    return list(dict.fromkeys(f"{u.scheme}://{u.netloc}".lower() for u in signed))


def cors_rule(origin: str) -> list[dict[str, Any]]:
    """The bucket CORS rule that lets guests on ``origin`` read and upload media (docs/host-online-relay.md)."""
    return [
        {
            "AllowedOrigins": [origin],
            "AllowedMethods": ["GET", "HEAD", "PUT"],
            "AllowedHeaders": ["Range", "Content-Type", "*"],
            "ExposeHeaders": ["Content-Range", "Content-Length", "Accept-Ranges", "ETag"],
            "MaxAgeSeconds": 3600,
        }
    ]


def cors_blocked_message(origin: str) -> str:
    return (
        f"Guests will hear nothing from the object store: the bucket has no CORS rule for "
        f"{origin}. Run `podcast relay bucket-setup` to add it, or add this rule to the bucket "
        f"(GET, HEAD, and PUT; Range and Content-Type headers allowed): "
        f"{json.dumps(cors_rule(origin), separators=(',', ':'))}"
    )


def _open_cors_probe(
    url: str,
    *,
    method: str,
    headers: Mapping[str, str],
    timeout_s: float = _PROBE_TIMEOUT_SEC,
) -> Mapping[str, str] | None:
    if urlparse(url).scheme not in {"http", "https"}:
        return None
    req = urllib.request.Request(url, headers=dict(headers), method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as res:  # nosec B310
            return {k.lower(): v for k, v in res.headers.items()}
    except urllib.error.HTTPError as exc:
        if exc.code >= 500 or exc.code == 429:
            return None  # a gateway or throttle answer says nothing about the bucket's rule
        # Other 4xx answers still carry the CORS headers the browser would judge.
        return {k.lower(): v for k, v in exc.headers.items()}
    except Exception:
        log.debug("object-store CORS probe could not reach the store", exc_info=True)
        return None


def _fetch_headers(url: str, origin: str) -> Mapping[str, str] | None:
    """GET the first byte of ``url`` with the guest's ``Origin``; ``None`` if unreachable."""
    return _open_cors_probe(
        url,
        method="GET",
        headers={"Origin": origin, "Range": "bytes=0-0"},
        timeout_s=_PROBE_TIMEOUT_SEC,
    )


def _fetch_put_preflight_headers(
    url: str, origin: str, request_header: str, *, timeout_s: float = _PROBE_TIMEOUT_SEC
) -> Mapping[str, str] | None:
    """Send an OPTIONS preflight for ``PUT`` with ``request_header`` from ``origin``."""
    return _open_cors_probe(
        url,
        method="OPTIONS",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "PUT",
            "Access-Control-Request-Headers": request_header,
        },
        timeout_s=timeout_s,
    )


def _allow_origin_error(headers: Mapping[str, str], origin: str) -> str | None:
    allow = (headers.get("access-control-allow-origin") or "").strip()
    if allow in {"*", origin}:
        return None
    return "no Access-Control-Allow-Origin header" if not allow else "origin not allowed"


def probe_guest_cors(url: str, origin: str, *, fetch: Fetcher | None = None) -> CorsProbe:
    """Ask the store the way a guest's browser does and judge ``Access-Control-Allow-Origin``."""
    headers = (fetch or _fetch_headers)(url, origin)
    if headers is None:
        return CorsProbe("unknown", origin, "object store not reachable from the host")
    err = _allow_origin_error(headers, origin)
    if err is not None:
        return CorsProbe("blocked", origin, err)
    return CorsProbe("ok", origin)


def probe_guest_put_cors(
    url: str,
    origin: str,
    *,
    request_header: str = "content-type",
    timeout_s: float = _PROBE_TIMEOUT_SEC,
    fetch: Fetcher | None = None,
) -> CorsProbe:
    """Ask the store via OPTIONS preflight whether ``origin`` may ``PUT`` with ``request_header``."""
    headers = (
        fetch(url, origin)
        if fetch is not None
        else _fetch_put_preflight_headers(url, origin, request_header, timeout_s=timeout_s)
    )
    if headers is None:
        return CorsProbe("unknown", origin, "object store not reachable from the host")
    err = _allow_origin_error(headers, origin)
    if err is not None:
        return CorsProbe("blocked", origin, err)
    raw_methods = headers.get("access-control-allow-methods") or ""
    methods = {m.strip().upper() for m in raw_methods.split(",") if m.strip()}
    if not (methods & {"PUT", "*"}):
        return CorsProbe("blocked", origin, "PUT not in Access-Control-Allow-Methods")
    raw_headers = headers.get("access-control-allow-headers") or ""
    allowed_headers = {h.strip().lower() for h in raw_headers.split(",") if h.strip()}
    if not (allowed_headers & {request_header.lower(), "*"}):
        return CorsProbe(
            "blocked", origin, f"{request_header.title()} not in Access-Control-Allow-Headers"
        )
    return CorsProbe("ok", origin)


_cache: BoundedCache[tuple[str, str, str], tuple[float, CorsProbe]] = BoundedCache(64)


def _cached_probe(
    kind: str,
    url: str,
    origin: str,
    *,
    probe_fn: Callable[[], CorsProbe],
    now: Callable[[], float],
) -> CorsProbe:
    key = (kind, urlparse(url).netloc, origin)
    # One probe at a time: concurrent guests on a cold cache share a single request.
    with _cache.lock:
        t = now()
        hit = _cache.get(key)
        if hit is not None and hit[0] > t:
            return hit[1]
        result = probe_fn()
        ttl = _OK_TTL_SEC if result.status == "ok" else _FAIL_TTL_SEC
        _cache.put(key, (t + ttl, result))
        return result


def cached_guest_cors(
    url: str,
    origin: str,
    *,
    fetch: Fetcher | None = None,
    now: Callable[[], float] = time.monotonic,
) -> CorsProbe:
    """``probe_guest_cors`` memoised per store host and origin so manifests stay cheap."""
    return _cached_probe(
        "GET",
        url,
        origin,
        probe_fn=lambda: probe_guest_cors(url, origin, fetch=fetch),
        now=now,
    )


def cached_guest_put_cors(
    url: str,
    origin: str,
    *,
    request_header: str = "content-type",
    timeout_s: float = _PROBE_TIMEOUT_SEC,
    fetch: Fetcher | None = None,
    now: Callable[[], float] = time.monotonic,
) -> CorsStatus:
    """``probe_guest_put_cors`` memoised per store host and origin, returning its status."""
    probe = _cached_probe(
        f"PUT {request_header}",
        url,
        origin,
        probe_fn=lambda: probe_guest_put_cors(
            url, origin, request_header=request_header, timeout_s=timeout_s, fetch=fetch
        ),
        now=now,
    )
    return probe.status


__all__ = [
    "CorsProbe",
    "CorsStatus",
    "cached_guest_cors",
    "cached_guest_put_cors",
    "cors_blocked_message",
    "cors_rule",
    "guest_store_origins",
    "probe_guest_cors",
    "probe_guest_put_cors",
]

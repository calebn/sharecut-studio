"""Ordered CDN → upstream URLs for pinned bootstrap assets."""

from __future__ import annotations

import copy
import http.client
import ipaddress
import logging
import math
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import IO, Any, Literal

from podcast_mcp import settings
from podcast_mcp.util import host_platform
from podcast_mcp.util.atomic_file import atomic_write
from podcast_mcp.util.contracts import load_contract
from podcast_mcp.util.hashing import sha256_file
from podcast_mcp.util.owner_cdn import owner_base, owner_url

logger = logging.getLogger(__name__)

_MANIFEST_NAME = "bootstrap-assets.json"
_DEFAULT_CDN_ENV = "PODCAST_BOOTSTRAP_CDN_BASE"
_MAX_DOWNLOAD_BYTES = 256 * 1024 * 1024
_STALE_PARTIAL_SECONDS = 600
_MAX_REDIRECTS = 5


class AssetSourceError(RuntimeError):
    """Bootstrap download failed across all candidate URLs; ``attempts`` holds each URL's error."""

    attempts: tuple[Exception, ...] = ()


class NoDownloadSourceError(AssetSourceError):
    """No CDN base and no upstream URL: nothing to try."""


class OwnerCdnUnsetError(NoDownloadSourceError):
    """The asset is served only from the owner CDN, and this build has no owner CDN base."""


class RedirectRefusedError(AssetSourceError):
    """A redirect hop that policy refuses (not HTTPS, or a blocked host)."""


class TrustStoreMissingError(AssetSourceError):
    """The CA bundle this platform must ship is not on disk, so HTTPS cannot be verified."""


class AssetIntegrityError(AssetSourceError):
    """A download whose bytes do not match its pin (sha256) or exceed the size cap."""


@dataclass(frozen=True)
class DownloadProgress:
    """Absolute bytes so far and the expected total (None when the source does not say)."""

    bytes: int
    total: int | None

    @property
    def percent(self) -> float | None:
        if self.total is None:
            return None
        return 100.0 if self.total == 0 else min(100.0, self.bytes * 100 / self.total)


OnProgress = Callable[[DownloadProgress], None]
"""Receives download progress; may raise ``CancelledProgress`` and must be thread-safe."""


def notice_sink(on_progress: OnProgress | None) -> Callable[[str], None] | None:
    """The ``notice`` method of the object that receives progress, when it has one.

    Bootstrap hands each installer its relay as ``on_progress``; an installer that can tell the
    person something besides bytes (a download that changed course) forwards it from here.
    """
    sink = getattr(on_progress, "notice", None)
    return sink if callable(sink) else None


DOWNLOAD_TASK_ID = "bootstrap.bytes"
"""Progress task id of the model download in flight; its label is the component id."""


class _HttpsRedirectHandler(urllib.request.HTTPRedirectHandler):
    max_redirections = _MAX_REDIRECTS

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        parsed = urllib.parse.urlparse(newurl)
        if parsed.scheme != "https":
            raise RedirectRefusedError(f"refusing non-HTTPS redirect to {newurl}")
        host = parsed.hostname or ""
        if _is_blocked_host(host):
            raise RedirectRefusedError(f"refusing redirect host {host}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def https_context() -> ssl.SSLContext:
    """The verifying TLS context for downloads on iOS.

    The embedded iOS Python has no OpenSSL trust roots of its own, so the roots are the
    certifi bundle shipped in the app. Desktop does not call this: ``_https_handler`` leaves it
    to urllib's own default context there.
    """
    if host_platform.current().name != "ios":
        return ssl.create_default_context()
    import certifi

    cafile = Path(certifi.where())
    if not cafile.is_file():
        raise TrustStoreMissingError("the bundled CA file is missing")
    try:
        return ssl.create_default_context(cafile=str(cafile))
    except ssl.SSLError as exc:  # present but holds no readable certificate
        raise TrustStoreMissingError("the bundled CA file is unreadable") from exc


def _https_handler() -> urllib.request.HTTPSHandler:
    if host_platform.current().name != "ios":
        return urllib.request.HTTPSHandler()
    return urllib.request.HTTPSHandler(context=https_context())


def _https_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(_https_handler(), _HttpsRedirectHandler)


def _is_blocked_host(host: str) -> bool:
    hostname = (host or "").strip("[]").split("%", 1)[0].lower()
    if not hostname:
        return True
    if hostname in {"localhost", "metadata.google.internal"}:
        return True
    if hostname.endswith(".internal") or hostname.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(hostname)
    except ValueError:
        return False
    return bool(
        ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_reserved
        or ip.is_multicast
        or ip.is_unspecified
    )


class PublicRequestError(AssetSourceError):
    """Public probe failed; only a safe category and optional HTTP status are exposed."""

    def __init__(self, reason: str, status: int | None = None) -> None:
        super().__init__(reason)
        self.reason = reason
        self.status = status


def validate_public_url(url: str) -> None:
    """Validate a public HTTPS URL without logging input or resolving configuration.

    Host policy checks names and literal addresses, not DNS resolution.
    """
    try:
        if not url or any(ord(char) <= 32 or ord(char) >= 127 for char in url):
            raise ValueError
        parsed = urllib.parse.urlsplit(url)
        host = parsed.hostname or ""
        if (
            parsed.scheme != "https"
            or not host
            or parsed.username is not None
            or parsed.password is not None
            or "?" in url
            or "#" in url
            or "\\" in url
            or "%" in host
            or host.endswith(".")
            or parsed.netloc.endswith(":")
            or len(host) > 253
            or _is_blocked_host(host)
            or parsed.port == 0
        ):
            raise ValueError
        try:
            ipaddress.ip_address(host)
        except ValueError:
            labels = host.split(".")
            if (
                len(labels) < 2
                or not re.fullmatch(r"[A-Za-z]{2,63}", labels[-1])
                or any(
                    not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?", label)
                    for label in labels
                )
            ):
                raise ValueError from None
    except ValueError:
        raise PublicRequestError("unsafe_url") from None


class _RefusePublicRedirects(urllib.request.HTTPRedirectHandler):
    def http_error_302(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
    ) -> None:
        fp.close()
        raise PublicRequestError("redirect", code)

    http_error_301 = http_error_302
    http_error_303 = http_error_302
    http_error_307 = http_error_302
    http_error_308 = http_error_302


@contextmanager
def public_request(url: str, *, method: Literal["GET", "HEAD"], timeout: float) -> Iterator[Any]:
    """Open an unauthenticated public request and refuse every redirect.

    No application credentials, cookies, or caller headers are loaded. Inherited
    proxy and CA routing remain in effect off iOS, where urllib's default context is used; on
    iOS the roots are the bundled certifi file. The caller owns bounded metadata reads.
    """
    validate_public_url(url)
    if method not in {"GET", "HEAD"} or not math.isfinite(timeout) or not 0 < timeout <= 60:
        raise PublicRequestError("invalid_request")
    request = urllib.request.Request(url, method=method)
    try:
        with urllib.request.build_opener(_https_handler(), _RefusePublicRedirects).open(
            request, timeout=timeout
        ) as response:
            status = response.status
            if not 200 <= status < 300:
                raise PublicRequestError("http_status", status)
            yield response
    except urllib.error.HTTPError as exc:
        exc.close()
        raise PublicRequestError("http_status", exc.code) from None
    except TimeoutError:
        raise PublicRequestError("timeout") from None
    except TrustStoreMissingError:
        raise PublicRequestError("transport") from None
    except (OSError, urllib.error.URLError, http.client.HTTPException):
        raise PublicRequestError("transport") from None


def _sanitize_cdn_base(value: str | None) -> str | None:
    if not value or not str(value).strip():
        return None
    base = str(value).strip().rstrip("/")
    parsed = urllib.parse.urlparse(base)
    if parsed.scheme != "https" or not parsed.netloc:
        logger.warning("ignoring non-HTTPS bootstrap CDN base: %s", base)
        return None
    if _is_blocked_host(parsed.hostname or ""):
        logger.warning("ignoring blocked bootstrap CDN host: %s", parsed.hostname)
        return None
    return base


@lru_cache(maxsize=1)
def _read_manifest() -> dict[str, Any]:
    try:
        return load_contract(_MANIFEST_NAME)
    except FileNotFoundError as exc:
        raise AssetSourceError(f"bootstrap manifest not found: contracts/{_MANIFEST_NAME}") from exc
    except ValueError as exc:
        raise AssetSourceError(f"invalid manifest: contracts/{_MANIFEST_NAME}") from exc


def load_manifest() -> dict[str, Any]:
    return copy.deepcopy(_read_manifest())


def bootstrap_cdn_base() -> str | None:
    env_name = _DEFAULT_CDN_ENV
    default: str | None = None
    try:
        manifest = load_manifest()
        env_name = str(manifest.get("cdn_base_env") or _DEFAULT_CDN_ENV)
        raw_default = manifest.get("cdn_base_default")
        if isinstance(raw_default, str) and raw_default.strip():
            default = raw_default.strip()
    except AssetSourceError:
        pass
    value = settings.text(env_name)
    if value:
        return _sanitize_cdn_base(value)
    return _sanitize_cdn_base(default)


def cdn_base_configured() -> bool:
    try:
        return bootstrap_cdn_base() is not None
    except AssetSourceError:
        return False


def asset_entry(asset_id: str) -> dict[str, Any]:
    assets = load_manifest().get("assets") or {}
    if not isinstance(assets, dict):
        raise AssetSourceError("manifest assets must be an object")
    meta = assets.get(asset_id)
    if not isinstance(meta, dict):
        raise AssetSourceError(f"unknown bootstrap asset id: {asset_id}")
    return meta


def cdn_url_for(asset_id: str, relative_path: str) -> str | None:
    base = bootstrap_cdn_base()
    if not base:
        return None
    prefix = str(asset_entry(asset_id).get("cdn_prefix") or "").strip("/")
    rel = relative_path.lstrip("/")
    return f"{base}/{prefix}/{rel}" if prefix else f"{base}/{rel}"


def upstream_http_url(asset_id: str) -> str | None:
    meta = asset_entry(asset_id)
    url = meta.get("url")
    if isinstance(url, str) and url.strip():
        return url.strip()
    return None


def owner_http_url(asset_id: str) -> str | None:
    path = asset_entry(asset_id).get("owner_path")
    return owner_url(path) if isinstance(path, str) and path else None


def ordered_http_urls(asset_id: str, *, relative_path: str) -> list[str]:
    urls: list[str] = []
    cdn = cdn_url_for(asset_id, relative_path)
    if cdn:
        urls.append(cdn)
    if owner := owner_http_url(asset_id):
        urls.append(owner)
    upstream = upstream_http_url(asset_id)
    if upstream:
        urls.append(upstream)
    return urls


def _copy_bounded(
    src: Any,
    dest: Any,
    *,
    max_bytes: int,
    total: int | None = None,
    on_progress: OnProgress | None = None,
) -> None:
    remaining = max_bytes
    while True:
        chunk = src.read(min(1024 * 1024, remaining + 1))
        if not chunk:
            return
        if len(chunk) > remaining:
            raise AssetIntegrityError(f"download exceeds {max_bytes} bytes")
        dest.write(chunk)
        remaining -= len(chunk)
        if on_progress is not None:
            on_progress(DownloadProgress(max_bytes - remaining, total))


def _content_length(resp: Any) -> int | None:
    headers = getattr(resp, "headers", None)
    value = headers.get("Content-Length") if headers is not None else None
    return int(value) if value is not None and value.isdigit() else None


def _source_label(url: str) -> str:
    bases = (bootstrap_cdn_base(), owner_base())
    if any(base and url.startswith(f"{base}/") for base in bases):
        return "cdn"
    return "upstream"


def _remove_stale_partials(dest: Path) -> None:
    """Drop ``.part`` files an app kill left beside ``dest``; a recent one may be a live download."""
    cutoff = time.time() - _STALE_PARTIAL_SECONDS
    pattern = re.compile(rf"{re.escape(dest.name)}\.[0-9a-f]{{32}}\.part")
    try:
        for part in dest.parent.iterdir():
            try:
                if pattern.fullmatch(part.name) and part.stat().st_mtime < cutoff:
                    part.unlink()
            except OSError:
                continue
    except OSError:
        return


def _download_url(
    url: str,
    dest: Path,
    *,
    timeout: float = 120.0,
    expected_sha256: str | None = None,
    max_bytes: int = _MAX_DOWNLOAD_BYTES,
    on_progress: OnProgress | None = None,
) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme != "https":
        raise ValueError(f"refusing non-HTTPS download URL: {url!r}")
    if _is_blocked_host(parsed.hostname or ""):
        raise ValueError(f"refusing download host {parsed.hostname!r}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    _remove_stale_partials(dest)

    def verify_sha256(tmp: Path) -> None:
        if expected_sha256:
            got = sha256_file(tmp)
            if got != expected_sha256.lower():
                raise AssetIntegrityError(
                    f"sha256 mismatch for {dest.name}: expected {expected_sha256}, got {got}"
                )

    req = urllib.request.Request(url, method="GET")
    with _https_opener().open(req, timeout=timeout) as resp:  # nosec B310

        def write_download(handle: IO[bytes]) -> None:
            total = _content_length(resp)
            if on_progress is not None:
                on_progress(DownloadProgress(0, total))
            _copy_bounded(resp, handle, max_bytes=max_bytes, total=total, on_progress=on_progress)

        atomic_write(
            dest,
            write_download,
            creation_mode=0o666,
            prepare_temp=verify_sha256 if expected_sha256 else None,
        )


def download_first_ok(
    urls: Iterable[str],
    dest: Path,
    *,
    expected_sha256: str | None = None,
    timeout: float = 120.0,
    on_progress: OnProgress | None = None,
) -> str:
    """Download from the first URL that succeeds. Returns a short source label.

    A URL that fails restarts progress at zero on the next one. The error raised when every
    URL fails carries each URL's own error as ``attempts``.
    """
    attempts: list[Exception] = []
    url_list = list(urls)
    if not url_list:
        raise NoDownloadSourceError("no download URLs")
    for index, url in enumerate(url_list):
        try:
            _download_url(
                url,
                dest,
                timeout=timeout,
                expected_sha256=expected_sha256,
                on_progress=on_progress,
            )
            return _source_label(url)
        except (
            OSError,
            AssetSourceError,
            ValueError,
            TimeoutError,
            urllib.error.URLError,
            http.client.IncompleteRead,
        ) as exc:
            attempts.append(exc)
            if index == 0 and len(url_list) > 1:
                logger.info("bootstrap CDN miss for %s (%s); trying upstream", dest.name, exc)
    detail = "; ".join(f"{url}: {exc}" for url, exc in zip(url_list, attempts, strict=True))
    error = AssetSourceError(detail)
    error.attempts = tuple(attempts)
    raise error from attempts[-1]

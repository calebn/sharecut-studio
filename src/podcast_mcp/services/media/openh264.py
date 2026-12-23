"""Cisco OpenH264 opt-in host service, prefs.yaml persistence, and HTTPS downloader."""

from __future__ import annotations

import bz2
import hashlib
import http.client
import re
import ssl
import threading
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any, Protocol
from urllib.parse import urljoin, urlparse

import yaml

from podcast_mcp import settings
from podcast_mcp.config.defaults import cache_dir
from podcast_mcp.engines import video_openh264 as _eng
from podcast_mcp.engines.video_encoder_tier import probe_video_encoder_tier
from podcast_mcp.engines.video_openh264 import (
    OPENH264_PINNED_VERSION,
    OpenH264DownloadPayload,
    OpenH264InstallState,
    OpenH264Platform,
    OpenH264TransitionInput,
)
from podcast_mcp.util import host_platform
from podcast_mcp.util.atomic_file import read_text_shared
from podcast_mcp.util.atomic_json import write_bytes_atomic, write_text_atomic
from podcast_mcp.util.coded_error import CodedValueError

MAX_REDIRECTS = 5
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_CHUNK_BYTES = 65_536
_MAX_RATIO_INT = int(_eng.MAX_BZIP2_EXPANSION_RATIO)
_EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_WIN_ABS_RE = re.compile(r"\A[A-Za-z]:\\", re.ASCII)
_PREFS_LOCK = threading.Lock()
_OS_MAP: Mapping[str, _eng.TargetOS] = MappingProxyType(
    {"macos": "macos", "ios": "ios", "linux": "linux", "windows": "windows", "nt": "windows"}
)
_NET_ERRORS = (http.client.HTTPException, OSError, ssl.SSLError)


def _err(msg: str, code: str) -> CodedValueError:
    return CodedValueError(msg, code=code)


@dataclass(frozen=True, slots=True)
class OpenH264PinnedDigest:
    archive_sha256: str
    library_sha256: str

    def __post_init__(self) -> None:
        _eng.verify_sha256_digest(self.archive_sha256, self.archive_sha256)
        _eng.verify_sha256_digest(self.library_sha256, self.library_sha256)
        object.__setattr__(self, "archive_sha256", self.archive_sha256.lower())
        object.__setattr__(self, "library_sha256", self.library_sha256.lower())


PINNED_OPENH264_DIGESTS: Mapping[tuple[_eng.TargetOS, _eng.TargetArch], OpenH264PinnedDigest] = (
    MappingProxyType({})
)


@dataclass(frozen=True, slots=True)
class OpenH264HttpResponse:
    status_code: int
    headers: Mapping[str, str]
    chunks: Iterable[bytes]


class OpenH264Transport(Protocol):
    def __call__(self, url: str, *, max_bytes: int, timeout_sec: float) -> OpenH264HttpResponse: ...


@dataclass(frozen=True, slots=True)
class OpenH264ServiceStatus:
    eligibility: _eng.OpenH264Eligibility
    state: OpenH264InstallState
    view: _eng.OpenH264SettingsView
    video_ever_used: bool
    video_gate_enabled: bool
    cisco_lib_dir: str
    preload: _eng.LibraryPreloadPlan | None


@dataclass(frozen=True, slots=True)
class OpenH264ServiceMutation:
    status: OpenH264ServiceStatus
    action: _eng.OpenH264ActionKind
    downloaded_bytes: int


@dataclass(frozen=True, slots=True)
class _PrefsSnapshot:
    raw_entries: tuple[tuple[str, Any], ...]
    video_ever_used: bool
    state: OpenH264InstallState


@dataclass(frozen=True, slots=True)
class _DownloadExtractOutcome:
    downloaded_bytes: int
    library_bytes: bytes | None
    payload: OpenH264DownloadPayload | None
    failure_reason: str | None


def detect_openh264_platform(
    *, windows_edition: _eng.WindowsEdition | None = None
) -> OpenH264Platform:
    """Detect the current host platform via ``host_platform`` for OpenH264 eligibility."""
    row = host_platform.current()
    target_os: _eng.TargetOS = _OS_MAP.get(row.name, "linux" if row.is_posix else "windows")
    arch_raw = host_platform.machine().strip().lower()
    target_arch: _eng.TargetArch = "arm64" if arch_raw in {"arm64", "aarch64"} else "x86_64"
    edition = windows_edition
    if target_os == "windows" and edition is None:
        edition = "windows_n" if settings.flag("PODCAST_WINDOWS_N") else "standard"
    return OpenH264Platform(target_os, target_arch, edition)


def _parse_install_state(raw: object) -> OpenH264InstallState:
    if not isinstance(raw, Mapping):
        return OpenH264InstallState()
    try:
        return OpenH264InstallState(
            raw.get("status", "not_installed"),
            raw.get("user_acknowledged_cisco_notice", False),
            raw.get("installed_version"),
            raw.get("installed_soname"),
            raw.get("library_sha256"),
            raw.get("last_error"),
        )
    except CodedValueError:
        return OpenH264InstallState()


def _read_prefs_unlocked(path: Path) -> _PrefsSnapshot:
    """The saved preferences; raises ``OSError`` when the file is there and can't be read."""
    empty = _PrefsSnapshot((), False, OpenH264InstallState())
    if not path.is_file():
        return empty
    try:
        loaded = yaml.safe_load(read_text_shared(path))
    except (UnicodeDecodeError, yaml.YAMLError):
        return empty
    if not isinstance(loaded, dict):
        return empty
    entries = tuple((k, v) for k, v in loaded.items() if isinstance(k, str))
    raw_used = loaded.get("video_ever_used")
    return _PrefsSnapshot(
        entries,
        isinstance(raw_used, bool) and raw_used,
        _parse_install_state(loaded.get("openh264")),
    )


def _write_prefs_unlocked(
    path: Path, *, state: OpenH264InstallState | None = None, video_ever_used: bool | None = None
) -> _PrefsSnapshot:
    current = _read_prefs_unlocked(path)
    payload: dict[str, Any] = dict(current.raw_entries)
    next_used = current.video_ever_used if video_ever_used is None else video_ever_used
    next_state = current.state if state is None else state
    if video_ever_used is not None or "video_ever_used" in payload:
        payload["video_ever_used"] = next_used
    if state is not None:
        payload["openh264"] = asdict(next_state)
    path.parent.mkdir(parents=True, exist_ok=True)
    text = yaml.safe_dump(payload, sort_keys=True, allow_unicode=True)
    write_text_atomic(path, text, creation_mode=0o666)
    return _PrefsSnapshot(tuple(payload.items()), next_used, next_state)


def _validate_https_url(url: str, *, code: str) -> tuple[str, int, str]:
    if (
        not url
        or not url.isascii()
        or _CTRL_RE.search(url) is not None
        or any(ch.isspace() for ch in url)
    ):
        raise _err("HTTPS URL must be ASCII without whitespace or control characters", code)
    parsed = urlparse(url)
    try:
        port = parsed.port or 443
    except ValueError as exc:
        raise _err("HTTPS URL contains an invalid port", code) from exc
    host = parsed.hostname or ""
    has_userinfo = (
        parsed.username is not None or parsed.password is not None or "@" in parsed.netloc
    )
    if parsed.scheme != "https" or not host or has_userinfo:
        raise _err("Download URL must use HTTPS without userinfo", code)
    target = parsed.path or "/"
    return host, port, f"{target}?{parsed.query}" if parsed.query else target


def _close_chunks(chunks: Iterable[bytes]) -> None:
    closer = getattr(chunks, "close", None)
    if callable(closer):
        closer()


def _stream_https_body(
    conn: http.client.HTTPSConnection, resp: http.client.HTTPResponse, *, max_bytes: int
) -> Iterator[bytes]:
    remaining = max_bytes + 1
    try:
        while remaining > 0:
            chunk = resp.read(min(_CHUNK_BYTES, remaining))
            if not chunk:
                break
            remaining -= len(chunk)
            yield chunk
    finally:
        conn.close()


def _default_https_transport(
    url: str, *, max_bytes: int, timeout_sec: float
) -> OpenH264HttpResponse:
    host, port, target = _validate_https_url(url, code="openh264_insecure_redirect")
    conn = http.client.HTTPSConnection(
        host, port=port, timeout=timeout_sec, context=ssl.create_default_context()
    )
    try:
        hdrs = {"User-Agent": "ShareCut-OpenH264/1.0", "Accept-Encoding": "identity"}
        conn.request("GET", target, headers=hdrs)
        resp = conn.getresponse()
    except _NET_ERRORS as exc:
        conn.close()
        raise _err("Cisco OpenH264 HTTPS download failed", "openh264_download_failed") from exc
    headers = MappingProxyType({k.lower(): v for k, v in resp.getheaders()})
    if resp.status != 200:
        conn.close()
        return OpenH264HttpResponse(resp.status, headers, ())
    body = _stream_https_body(conn, resp, max_bytes=max_bytes)
    return OpenH264HttpResponse(resp.status, headers, body)


def _fetch_cisco_archive(
    url: str,
    *,
    artifact: _eng.OpenH264ArtifactSpec,
    transport: OpenH264Transport,
    timeout_sec: float,
) -> OpenH264HttpResponse:
    current = _eng.validate_cisco_download_url(url, expected_archive_name=artifact.archive_name)
    hops = 0
    while True:
        try:
            resp = transport(current, max_bytes=artifact.max_archive_bytes, timeout_sec=timeout_sec)
        except CodedValueError:
            raise
        except _NET_ERRORS as exc:
            raise _err("Cisco OpenH264 HTTPS download failed", "openh264_download_failed") from exc
        if resp.status_code in _REDIRECT_STATUSES:
            _close_chunks(resp.chunks)
            if hops >= MAX_REDIRECTS:
                raise _err("Too many redirects downloading OpenH264", "openh264_too_many_redirects")
            raw_loc = {k.lower(): v for k, v in resp.headers.items()}.get("location", "")
            loc = raw_loc.strip(" ")
            bad_loc = (
                not loc
                or not loc.isascii()
                or _CTRL_RE.search(raw_loc) is not None
                or any(ch.isspace() for ch in loc)
            )
            if bad_loc:
                raise _err("OpenH264 redirect Location is invalid", "openh264_insecure_redirect")
            nxt = urljoin(current, loc)
            _validate_https_url(nxt, code="openh264_insecure_redirect")
            current, hops = nxt, hops + 1
            continue
        if resp.status_code != 200:
            _close_chunks(resp.chunks)
            raise _err(f"Cisco download HTTP {resp.status_code}", "openh264_download_failed")
        return resp


def _decompress_bzip2_bounded(
    archive: bytes, *, hard_cap: int
) -> tuple[bytes | None, int, str | None]:
    dec, out, total = bz2.BZ2Decompressor(), bytearray(), 0
    try:
        for offset in range(0, len(archive), _CHUNK_BYTES):
            data = archive[offset : offset + _CHUNK_BYTES]
            while True:
                piece = dec.decompress(data, max_length=min(_CHUNK_BYTES, hard_cap + 1 - total))
                data = b""
                if piece:
                    total += len(piece)
                    out.extend(piece)
                    if total > hard_cap:
                        return bytes(out), total, None
                if dec.eof or dec.needs_input:
                    break
            if dec.eof:
                if dec.unused_data or archive[offset + _CHUNK_BYTES :]:
                    return None, total, "corrupt_bzip2_archive"
                break
    except OSError:
        return None, total, "corrupt_bzip2_archive"
    return (bytes(out), total, None) if dec.eof else (None, total, "corrupt_bzip2_archive")


def _download_and_extract_cisco_archive(
    url: str,
    *,
    artifact: _eng.OpenH264ArtifactSpec,
    pinned: OpenH264PinnedDigest,
    transport: OpenH264Transport,
    timeout_sec: float,
) -> _DownloadExtractOutcome:
    resp = _fetch_cisco_archive(
        url, artifact=artifact, transport=transport, timeout_sec=timeout_sec
    )
    buf, hasher, arch_len, oversize = bytearray(), hashlib.sha256(), 0, False
    try:
        for chunk in resp.chunks:
            if not chunk:
                continue
            arch_len += len(chunk)
            hasher.update(chunk)
            if arch_len > artifact.max_archive_bytes:
                oversize = True
                break
            buf.extend(chunk)
    except _NET_ERRORS as exc:
        raise _err("Cisco OpenH264 HTTPS stream failed", "openh264_download_failed") from exc
    finally:
        _close_chunks(resp.chunks)

    arch_sha = hasher.hexdigest()
    if oversize or arch_len == 0:
        pl = OpenH264DownloadPayload(
            arch_len, 0, arch_sha, _EMPTY_SHA256, b"", pinned.archive_sha256, pinned.library_sha256
        )
        return _DownloadExtractOutcome(arch_len, None, pl, None)

    hard_cap = min(artifact.max_library_bytes, arch_len * _MAX_RATIO_INT)
    lib_bytes, lib_len, corrupt = _decompress_bzip2_bounded(bytes(buf), hard_cap=hard_cap)
    if corrupt is not None or lib_bytes is None:
        return _DownloadExtractOutcome(arch_len, None, None, corrupt)

    pl = OpenH264DownloadPayload(
        arch_len,
        lib_len,
        arch_sha,
        _eng.compute_sha256_hex(lib_bytes),
        lib_bytes[:16],
        pinned.archive_sha256,
        pinned.library_sha256,
    )
    return _DownloadExtractOutcome(arch_len, lib_bytes, pl, None)


def _unlink_if_exists(path: Path) -> None:
    try:
        path.unlink(missing_ok=True)
    except OSError:
        return


def _preload_dir_for_platform(path: Path, platform: OpenH264Platform) -> str:
    raw = str(path.resolve())
    if platform.target_os == "windows" and _WIN_ABS_RE.match(raw) is None:
        return "C:\\" + raw.lstrip("/").replace("/", "\\")
    return raw


class OpenH264Service:
    """Host service managing Cisco OpenH264 opt-in state, cache, and preload plan."""

    def __init__(
        self,
        *,
        cache_root: Path | None = None,
        platform: OpenH264Platform | None = None,
        hw_encoder_probe: Callable[[], bool] | None = None,
        transport: OpenH264Transport | None = None,
        pinned_digests: Mapping[tuple[_eng.TargetOS, _eng.TargetArch], OpenH264PinnedDigest]
        | None = None,
        timeout_sec: float = 30.0,
    ) -> None:
        self._cache_root = cache_root
        self._platform = platform
        self._hw_encoder_probe = hw_encoder_probe
        self._transport = transport or _default_https_transport
        self._pinned = PINNED_OPENH264_DIGESTS if pinned_digests is None else pinned_digests
        self._timeout_sec = timeout_sec

    def _root(self) -> Path:
        return self._cache_root if self._cache_root is not None else cache_dir()

    def _platform_now(self) -> OpenH264Platform:
        return self._platform if self._platform is not None else detect_openh264_platform()

    def _eligibility(self, platform: OpenH264Platform) -> _eng.OpenH264Eligibility:
        base = _eng.evaluate_openh264_eligibility(platform, hw_encoder_available=False)
        if not base.eligible:
            return base
        probe = self._hw_encoder_probe
        hw = bool(probe()) if probe is not None else (probe_video_encoder_tier().tier == "hw")
        return _eng.evaluate_openh264_eligibility(platform, hw_encoder_available=hw)

    def cisco_lib_dir(self, version: str = OPENH264_PINNED_VERSION) -> Path:
        return self._root() / "openh264" / version

    def _load_prefs(self) -> _PrefsSnapshot:
        with _PREFS_LOCK:
            try:
                return _read_prefs_unlocked(self._root() / "prefs.yaml")
            except OSError:
                return _PrefsSnapshot((), False, OpenH264InstallState())

    def _save_prefs(
        self, *, state: OpenH264InstallState | None = None, video_ever_used: bool | None = None
    ) -> _PrefsSnapshot:
        with _PREFS_LOCK:
            path = self._root() / "prefs.yaml"
            return _write_prefs_unlocked(path, state=state, video_ever_used=video_ever_used)

    def _verify_cached_binary(self, state: OpenH264InstallState) -> str | None:
        version = state.installed_version or OPENH264_PINNED_VERSION
        soname, expected_sha = state.installed_soname or "", state.library_sha256 or ""
        lib_path = self.cisco_lib_dir(version) / soname
        if not soname or not lib_path.is_file() or lib_path.is_symlink():
            return "cached_binary_missing"
        try:
            data = lib_path.read_bytes()
        except OSError:
            return "cached_binary_missing"
        if not _eng.verify_sha256_digest(_eng.compute_sha256_hex(data), expected_sha):
            _unlink_if_exists(lib_path)
            return "cached_binary_sha256_mismatch"
        return None

    def _invalidate_cached(
        self, state: OpenH264InstallState, platform: OpenH264Platform, reason: str
    ) -> tuple[_PrefsSnapshot, _eng.OpenH264ActionKind]:
        inv = _eng.plan_openh264_transition(
            state, platform, OpenH264TransitionInput("invalidate_cached_binary", reason=reason)
        )
        return self._save_prefs(state=inv.state), inv.action

    def _build_status(
        self,
        prefs: _PrefsSnapshot,
        *,
        platform: OpenH264Platform,
        video_ever_used: bool | None = None,
        video_gate_enabled: bool = True,
    ) -> OpenH264ServiceStatus:
        elig = self._eligibility(platform)
        used = prefs.video_ever_used if video_ever_used is None else video_ever_used
        preload = self.active_preload_env() if elig.eligible else None
        state = self._load_prefs().state if elig.eligible else prefs.state
        view = _eng.build_openh264_settings_view(
            elig, state, video_ever_used=used and video_gate_enabled
        )
        ver = state.installed_version or OPENH264_PINNED_VERSION
        return OpenH264ServiceStatus(
            elig, state, view, used, video_gate_enabled, str(self.cisco_lib_dir(ver)), preload
        )

    def _mut(
        self,
        prefs: _PrefsSnapshot,
        platform: OpenH264Platform,
        action: _eng.OpenH264ActionKind,
        n: int = 0,
    ) -> OpenH264ServiceMutation:
        return OpenH264ServiceMutation(self._build_status(prefs, platform=platform), action, n)

    def get_status(
        self, *, video_ever_used: bool | None = None, video_gate_enabled: bool = True
    ) -> OpenH264ServiceStatus:
        return self._build_status(
            self._load_prefs(),
            platform=self._platform_now(),
            video_ever_used=video_ever_used,
            video_gate_enabled=video_gate_enabled,
        )

    def mark_video_used(self) -> None:
        self._save_prefs(video_ever_used=True)

    def _enable_download(
        self, downloading: OpenH264InstallState, url: str, platform: OpenH264Platform
    ) -> OpenH264ServiceMutation:
        art = _eng.resolve_openh264_artifact(platform)
        pinned = self._pinned.get((platform.target_os, platform.target_arch))
        if pinned is None:
            raise _err("Cisco OpenH264 digest manifest is unpinned", "openh264_manifest_unpinned")
        self._save_prefs(state=downloading)
        try:
            ext = _download_and_extract_cisco_archive(
                url,
                artifact=art,
                pinned=pinned,
                transport=self._transport,
                timeout_sec=self._timeout_sec,
            )
        except CodedValueError as exc:
            failed = _eng.plan_openh264_transition(
                downloading, platform, OpenH264TransitionInput("fail_download", reason=exc.code)
            )
            self._save_prefs(state=failed.state)
            raise
        req = (
            OpenH264TransitionInput("fail_download", reason=ext.failure_reason)
            if ext.failure_reason is not None
            else OpenH264TransitionInput("complete_download", payload=ext.payload)
        )
        outcome = _eng.plan_openh264_transition(downloading, platform, req)
        dest = self.cisco_lib_dir(art.version) / art.library_soname
        if outcome.action == "activate_library" and ext.library_bytes is not None:
            try:
                write_bytes_atomic(dest, ext.library_bytes, mode=0o755)
            except OSError as exc:
                failed = _eng.plan_openh264_transition(
                    downloading,
                    platform,
                    OpenH264TransitionInput("fail_download", reason="install_write_failed"),
                )
                self._save_prefs(state=failed.state)
                raise _err("Failed to install OpenH264 binary", "openh264_install_failed") from exc
        else:
            _unlink_if_exists(dest)
        return self._mut(
            self._save_prefs(state=outcome.state), platform, outcome.action, ext.downloaded_bytes
        )

    def enable(self, *, acknowledged_cisco_notice: bool = False) -> OpenH264ServiceMutation:
        platform, prefs = self._platform_now(), self._load_prefs()
        planned = _eng.plan_openh264_transition(
            prefs.state,
            platform,
            OpenH264TransitionInput("request_enable", acknowledged_cisco_notice),
        )
        if planned.action == "noop":
            return self._mut(prefs, platform, "noop")
        if planned.action == "verify_and_enable_cached":
            failure = self._verify_cached_binary(planned.state)
            if failure is not None:
                saved, act = self._invalidate_cached(prefs.state, platform, failure)
                return self._mut(saved, platform, act)
            return self._mut(
                self._save_prefs(state=planned.state), platform, "verify_and_enable_cached"
            )
        url = planned.download_url or _eng.resolve_openh264_artifact(platform).download_url
        return self._enable_download(planned.state, url, platform)

    def disable(self) -> OpenH264ServiceMutation:
        platform, prefs = self._platform_now(), self._load_prefs()
        outcome = _eng.plan_openh264_transition(
            prefs.state, platform, OpenH264TransitionInput("request_disable")
        )
        saved = self._save_prefs(state=outcome.state) if outcome.action != "noop" else prefs
        return self._mut(saved, platform, outcome.action)

    def uninstall(self) -> OpenH264ServiceMutation:
        platform, prefs = self._platform_now(), self._load_prefs()
        outcome = _eng.plan_openh264_transition(
            prefs.state, platform, OpenH264TransitionInput("request_uninstall")
        )
        if outcome.action != "remove_cached_library":
            return self._mut(prefs, platform, outcome.action)
        st = prefs.state
        if st.installed_version and st.installed_soname:
            _unlink_if_exists(self.cisco_lib_dir(st.installed_version) / st.installed_soname)
        art = _eng.evaluate_openh264_eligibility(platform).artifact
        if art is not None:
            _unlink_if_exists(self.cisco_lib_dir(art.version) / art.library_soname)
        return self._mut(self._save_prefs(state=outcome.state), platform, outcome.action)

    def active_preload_env(
        self, *, stub_lib_dir: str | None = None, existing_search_path: str | None = None
    ) -> _eng.LibraryPreloadPlan | None:
        platform = self._platform_now()
        elig = _eng.evaluate_openh264_eligibility(platform)
        if not elig.eligible or elig.artifact is None:
            return None
        state = self._load_prefs().state
        if state.status == "enabled":
            failure = (
                "cached_binary_platform_mismatch"
                if state.installed_soname != elig.artifact.library_soname
                else self._verify_cached_binary(state)
            )
            if failure is not None:
                state = self._invalidate_cached(state, platform, failure)[0].state
        ver = state.installed_version or elig.artifact.version
        cisco_dir = _preload_dir_for_platform(self.cisco_lib_dir(ver), platform)
        return _eng.plan_library_preload_env(
            state,
            platform,
            cisco_dir,
            stub_lib_dir=stub_lib_dir,
            existing_search_path=existing_search_path,
        )

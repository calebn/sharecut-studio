"""Pure Cisco OpenH264 opt-in eligibility, verification, state machine, and preload planning.

Pure domain layer for VID-02 Slice 2 (``D-video-encoder-ladder``, #6135): zero disk I/O,
zero network I/O, zero environment access, and zero host-platform probing.
"""

from __future__ import annotations

import hashlib
import hmac
import math
import ntpath
import posixpath
import re
from collections.abc import Mapping
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Literal, TypeVar, get_args

from podcast_mcp.util.coded_error import CodedValueError

CISCO_BINARY_HOST = "ciscobinary.openh264.org"
CISCO_OPENH264_ATTRIBUTION = "OpenH264 Video Codec provided by Cisco Systems, Inc."
CISCO_OPENH264_LICENSE_URL = "https://www.openh264.org/BINARY_LICENSE.txt"
OPENH264_PINNED_VERSION = "2.6.0"
#: Cisco names its files by it, as in libopenh264-2.6.0-linux64.8.so.bz2.
OPENH264_SONAME_MAJOR = 8
MAX_OPENH264_ARCHIVE_BYTES = 4 * 1024 * 1024
MAX_OPENH264_LIBRARY_BYTES = 16 * 1024 * 1024
MAX_BZIP2_EXPANSION_RATIO = 20.0
OPENH264_ENCODER_PROFILE = "constrained_baseline"
OPENH264_MAX_RESOLUTION = "1080p"

TargetOS = Literal["linux", "windows", "macos", "ios"]
TargetArch = Literal["x86_64", "arm64"]
WindowsEdition = Literal["standard", "windows_n"]
BinaryFormat = Literal["elf", "pe"]
OpenH264Status = Literal[
    "not_installed", "downloading", "enabled", "disabled", "verification_failed"
]
OpenH264Event = Literal[
    "request_enable",
    "complete_download",
    "fail_download",
    "request_disable",
    "request_uninstall",
    "invalidate_cached_binary",
]
OpenH264ActionKind = Literal[
    "noop",
    "download_from_cisco",
    "verify_and_enable_cached",
    "activate_library",
    "deactivate_library",
    "discard_staging",
    "remove_cached_library",
]
PreloadEnvVar = Literal["LD_LIBRARY_PATH", "PATH"]

_T = TypeVar("_T")
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_ARCHIVE_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,120}\.bz2\Z", re.ASCII)
_SHA256_RE = re.compile(r"\A[0-9a-fA-F]{64}\Z", re.ASCII)
_VERSION_RE = re.compile(r"\A[0-9]+\.[0-9]+\.[0-9]+\Z", re.ASCII)
_SONAME_RE = re.compile(r"\A(?:libopenh264\.so\.[0-9]+|openh264-[0-9]+\.dll)\Z", re.ASCII)
_WIN_ABS_RE = re.compile(r"\A[A-Za-z]:\\", re.ASCII)
_WIN_SPLIT_RE = re.compile(r"[\\/]")
_CISCO_URL_PREFIX = f"https://{CISCO_BINARY_HOST}/"
_MAX_RATIO_INT = int(MAX_BZIP2_EXPANSION_RATIO)
_MAX_SPEC_BYTES = 1 << 40
_TARGET_OS, _TARGET_ARCH, _WIN_EDITION, _BIN_FORMAT = (
    frozenset(get_args(t)) for t in (TargetOS, TargetArch, WindowsEdition, BinaryFormat)
)
_STATUSES, _EVENTS, _ACTIONS, _ENV_VARS = (
    frozenset(get_args(t))
    for t in (OpenH264Status, OpenH264Event, OpenH264ActionKind, PreloadEnvVar)
)


def _err(msg: str, code: str = "invalid_arguments") -> CodedValueError:
    return CodedValueError(msg, code=code)


def _req_bool(val: object, name: str) -> bool:
    if not isinstance(val, bool):
        raise _err(f"{name} must be a bool")
    return val


def _req_bools(obj: object, *names: str) -> None:
    for name in names:
        _req_bool(getattr(obj, name), name)


def _req_int(val: object, name: str, *, minimum: int = 0, maximum: int | None = None) -> int:
    if isinstance(val, bool) or not isinstance(val, int) or val < minimum:
        raise _err(f"{name} must be an integer >= {minimum}")
    if maximum is not None and val > maximum:
        raise _err(f"{name} must be <= {maximum}")
    return val


def _req_nonneg_float(val: object, name: str) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise _err(f"{name} must be a finite number >= 0")
    try:
        res = float(val)
    except OverflowError as exc:
        raise _err(f"{name} must be a finite number >= 0") from exc
    if not math.isfinite(res) or res < 0.0:
        raise _err(f"{name} must be a finite number >= 0")
    return res


def _req_choice(val: object, allowed: frozenset[str], name: str) -> str:
    if not isinstance(val, str) or val not in allowed:
        raise _err(f"{name} must be one of: {', '.join(sorted(allowed))}")
    return val


def _req_text(val: object, name: str, *, max_len: int = 320) -> str:
    if not isinstance(val, str) or not val or val.strip() != val or len(val) > max_len:
        raise _err(f"{name} must be a non-empty trimmed string without control characters")
    if _CTRL_RE.search(val) is not None:
        raise _err(f"{name} must be a non-empty trimmed string without control characters")
    return val


def _req_texts(obj: object, *names: str) -> None:
    for name in names:
        _req_text(getattr(obj, name), name)


def _req_match(val: object, pat: re.Pattern[str], name: str, desc: str) -> str:
    if not isinstance(val, str) or pat.match(val) is None:
        raise _err(f"{name} must be {desc}")
    return val


def _req_sha256(val: object, name: str) -> str:
    return _req_match(val, _SHA256_RE, name, "a 64-char ASCII hex SHA-256 digest").lower()


def _set_sha256s(obj: object, *names: str) -> None:
    for name in names:
        object.__setattr__(obj, name, _req_sha256(getattr(obj, name), name))


def _req_inst(val: object, cls: type[_T], name: str) -> _T:
    if not isinstance(val, cls):
        raise _err(f"{name} must be an instance of {cls.__name__}")
    return val


def validate_cisco_download_url(url: str, *, expected_archive_name: str | None = None) -> str:
    """Validate an exact HTTPS download URL on Cisco's OpenH264 binary host."""
    if not isinstance(url, str):
        raise _err("url must be a string")
    exp = expected_archive_name
    if exp is not None and (
        not isinstance(exp, str) or _ARCHIVE_RE.match(exp) is None or ".." in exp
    ):
        raise _err("expected_archive_name must be a valid .bz2 archive filename")
    bad_url = not url.isascii() or _CTRL_RE.search(url) is not None
    if bad_url or not url.startswith(_CISCO_URL_PREFIX):
        raise _err("download URL must target Cisco OpenH264 over HTTPS", "openh264_untrusted_url")
    filename = url[len(_CISCO_URL_PREFIX) :]
    if _ARCHIVE_RE.match(filename) is None or ".." in filename:
        raise _err("download URL archive filename is untrusted", "openh264_untrusted_url")
    if expected_archive_name is not None and filename != expected_archive_name:
        raise _err("download URL filename does not match expected", "openh264_untrusted_url")
    return url


@dataclass(frozen=True, slots=True)
class OpenH264Platform:
    target_os: TargetOS
    target_arch: TargetArch
    windows_edition: WindowsEdition | None = None

    def __post_init__(self) -> None:
        _req_choice(self.target_os, _TARGET_OS, "target_os")
        _req_choice(self.target_arch, _TARGET_ARCH, "target_arch")
        if self.windows_edition is not None:
            if self.target_os != "windows":
                raise _err("windows_edition is only valid when target_os is 'windows'")
            _req_choice(self.windows_edition, _WIN_EDITION, "windows_edition")

    @property
    def effective_windows_edition(self) -> WindowsEdition | None:
        return None if self.target_os != "windows" else (self.windows_edition or "standard")


@dataclass(frozen=True, slots=True)
class OpenH264ArtifactSpec:
    version: str
    target_os: TargetOS
    target_arch: TargetArch
    archive_name: str
    download_url: str
    library_soname: str
    binary_format: BinaryFormat
    max_archive_bytes: int
    max_library_bytes: int

    def __post_init__(self) -> None:
        _req_match(self.version, _VERSION_RE, "version", "a semantic version string")
        _req_choice(self.target_os, _TARGET_OS, "target_os")
        _req_choice(self.target_arch, _TARGET_ARCH, "target_arch")
        if not isinstance(self.archive_name, str):
            raise _err("archive_name must be a string")
        validate_cisco_download_url(self.download_url, expected_archive_name=self.archive_name)
        _req_match(self.library_soname, _SONAME_RE, "library_soname", "an OpenH264 shared library")
        _req_choice(self.binary_format, _BIN_FORMAT, "binary_format")
        if self.target_os not in ("linux", "windows"):
            raise _err("artifact target_os must be 'linux' or 'windows'")
        fmt, pfx = ("elf", "libopenh264.so.") if self.target_os == "linux" else ("pe", "openh264-")
        if self.binary_format != fmt or not self.library_soname.startswith(pfx):
            raise _err(f"{self.target_os} artifact requires {fmt} format and {pfx}* name")
        _req_int(self.max_archive_bytes, "max_archive_bytes", minimum=1, maximum=_MAX_SPEC_BYTES)
        _req_int(self.max_library_bytes, "max_library_bytes", minimum=1, maximum=_MAX_SPEC_BYTES)


_V, _M = OPENH264_PINNED_VERSION, OPENH264_SONAME_MAJOR
_MA, _ML = MAX_OPENH264_ARCHIVE_BYTES, MAX_OPENH264_LIBRARY_BYTES
_ROWS: tuple[tuple[TargetOS, TargetArch, str, str, BinaryFormat], ...] = (
    ("linux", "x86_64", f"libopenh264-{_V}-linux64.{_M}.so.bz2", f"libopenh264.so.{_M}", "elf"),
    ("linux", "arm64", f"libopenh264-{_V}-linux-arm64.{_M}.so.bz2", f"libopenh264.so.{_M}", "elf"),
    ("windows", "x86_64", f"openh264-{_V}-win64.dll.bz2", f"openh264-{_M}.dll", "pe"),
)
OPENH264_CATALOG: Mapping[tuple[TargetOS, TargetArch], OpenH264ArtifactSpec] = MappingProxyType(
    {
        (o, a): OpenH264ArtifactSpec(_V, o, a, c, f"{_CISCO_URL_PREFIX}{c}", s, f, _MA, _ML)
        for o, a, c, s, f in _ROWS
    }
)


@dataclass(frozen=True, slots=True)
class OpenH264Eligibility:
    platform: OpenH264Platform
    eligible: bool
    recommended: bool
    reason: str
    artifact: OpenH264ArtifactSpec | None
    attribution_text: str
    license_url: str

    def __post_init__(self) -> None:
        _req_inst(self.platform, OpenH264Platform, "platform")
        _req_bools(self, "eligible", "recommended")
        _req_texts(self, "reason", "attribution_text", "license_url")
        if self.eligible:
            art, p = _req_inst(self.artifact, OpenH264ArtifactSpec, "artifact"), self.platform
            if (art.target_os, art.target_arch) != (p.target_os, p.target_arch):
                raise _err("eligible artifact must match platform target_os and target_arch")
        elif self.recommended or self.artifact is not None:
            raise _err("ineligible result cannot be recommended or include an artifact")


@dataclass(frozen=True, slots=True)
class OpenH264DownloadPayload:
    archive_bytes_len: int
    library_bytes_len: int
    archive_sha256: str
    library_sha256: str
    library_header_bytes: bytes
    expected_archive_sha256: str
    expected_library_sha256: str

    def __post_init__(self) -> None:
        _req_int(self.archive_bytes_len, "archive_bytes_len", minimum=0)
        _req_int(self.library_bytes_len, "library_bytes_len", minimum=0)
        if not isinstance(self.library_header_bytes, bytes):
            raise _err("library_header_bytes must be bytes")
        _set_sha256s(self, "archive_sha256", "library_sha256")
        _set_sha256s(self, "expected_archive_sha256", "expected_library_sha256")


@dataclass(frozen=True, slots=True)
class OpenH264VerificationResult:
    ok: bool
    reason: str
    archive_sha256: str
    library_sha256: str
    expansion_ratio: float

    def __post_init__(self) -> None:
        _req_bool(self.ok, "ok")
        _req_text(self.reason, "reason")
        _set_sha256s(self, "archive_sha256", "library_sha256")
        ratio = _req_nonneg_float(self.expansion_ratio, "expansion_ratio")
        object.__setattr__(self, "expansion_ratio", ratio)


@dataclass(frozen=True, slots=True)
class OpenH264InstallState:
    status: OpenH264Status = "not_installed"
    user_acknowledged_cisco_notice: bool = False
    installed_version: str | None = None
    installed_soname: str | None = None
    library_sha256: str | None = None
    last_error: str | None = None

    def __post_init__(self) -> None:
        _req_choice(self.status, _STATUSES, "status")
        _req_bool(self.user_acknowledged_cisco_notice, "user_acknowledged_cisco_notice")
        if self.status in ("enabled", "disabled"):
            if self.status == "enabled" and not self.user_acknowledged_cisco_notice:
                raise _err("enabled state requires user_acknowledged_cisco_notice=True")
            _req_match(self.installed_version, _VERSION_RE, "installed_version", "a semver")
            _req_match(self.installed_soname, _SONAME_RE, "installed_soname", "a library name")
            _set_sha256s(self, "library_sha256")
            if self.last_error is not None:
                raise _err(f"{self.status} state cannot carry last_error")
            return
        meta = (self.installed_version, self.installed_soname, self.library_sha256)
        if any(v is not None for v in meta):
            raise _err(f"{self.status} state cannot carry installed binary metadata")
        if self.status == "downloading" and not self.user_acknowledged_cisco_notice:
            raise _err("downloading state requires user_acknowledged_cisco_notice=True")
        if self.status == "verification_failed":
            _req_text(self.last_error, "last_error")
        elif self.last_error is not None:
            raise _err(f"{self.status} state cannot carry last_error")


@dataclass(frozen=True, slots=True)
class OpenH264TransitionInput:
    event: OpenH264Event
    user_acknowledged_cisco_notice: bool = False
    payload: OpenH264DownloadPayload | None = None
    reason: str | None = None

    def __post_init__(self) -> None:
        _req_choice(self.event, _EVENTS, "event")
        _req_bool(self.user_acknowledged_cisco_notice, "user_acknowledged_cisco_notice")
        if self.payload is not None:
            _req_inst(self.payload, OpenH264DownloadPayload, "payload")
        if self.reason is not None:
            _req_text(self.reason, "reason")


@dataclass(frozen=True, slots=True)
class OpenH264TransitionResult:
    state: OpenH264InstallState
    action: OpenH264ActionKind
    download_url: str | None = None
    expected_soname: str | None = None
    reason: str | None = None

    def __post_init__(self) -> None:
        _req_inst(self.state, OpenH264InstallState, "state")
        _req_choice(self.action, _ACTIONS, "action")
        if self.download_url is not None:
            validate_cisco_download_url(self.download_url)
        if self.expected_soname is not None:
            _req_match(self.expected_soname, _SONAME_RE, "expected_soname", "a library name")
        if self.reason is not None:
            _req_text(self.reason, "reason")


@dataclass(frozen=True, slots=True)
class LibraryPreloadPlan:
    active: bool
    stub_fallback: bool
    env_var: PreloadEnvVar
    env_value: str
    dll_directory: str | None
    search_entries: tuple[str, ...]

    def __post_init__(self) -> None:
        _req_bools(self, "active", "stub_fallback")
        if self.active == self.stub_fallback:
            raise _err("active and stub_fallback must be opposites")
        _req_choice(self.env_var, _ENV_VARS, "env_var")
        if not isinstance(self.env_value, str) or _CTRL_RE.search(self.env_value) is not None:
            raise _err("env_value must be a string without control characters")
        if self.dll_directory is not None:
            _req_text(self.dll_directory, "dll_directory", max_len=4096)
        if not isinstance(self.search_entries, tuple) or any(
            not isinstance(e, str) or not e or _CTRL_RE.search(e) for e in self.search_entries
        ):
            raise _err("search_entries must be a tuple of non-empty strings without controls")


@dataclass(frozen=True, slots=True)
class OpenH264SettingsView:
    visible: bool
    eligible: bool
    toggle_checked: bool
    toggle_enabled: bool
    requires_consent_ack: bool
    attribution_text: str
    license_url: str
    status_badge: str
    detail_text: str
    can_uninstall: bool
    encoder_profile: str
    max_resolution: str

    def __post_init__(self) -> None:
        _req_bools(self, "visible", "eligible", "toggle_checked")
        _req_bools(self, "toggle_enabled", "requires_consent_ack", "can_uninstall")
        _req_texts(self, "attribution_text", "license_url", "status_badge")
        _req_texts(self, "detail_text", "encoder_profile", "max_resolution")


def evaluate_openh264_eligibility(
    platform: OpenH264Platform, *, hw_encoder_available: bool = False
) -> OpenH264Eligibility:
    """Evaluate whether Cisco OpenH264 opt-in is eligible and recommended on ``platform``."""
    _req_inst(platform, OpenH264Platform, "platform")
    _req_bool(hw_encoder_available, "hw_encoder_available")
    attr, lic, res = CISCO_OPENH264_ATTRIBUTION, CISCO_OPENH264_LICENSE_URL, OpenH264Eligibility
    if platform.target_os in ("macos", "ios"):
        return res(platform, False, False, "videotoolbox_platform", None, attr, lic)
    if platform.target_os == "windows":
        if platform.effective_windows_edition == "standard":
            return res(platform, False, False, "media_foundation_platform", None, attr, lic)
        if platform.target_arch != "x86_64":
            return res(platform, False, False, "unsupported_architecture", None, attr, lic)
    art = OPENH264_CATALOG[(platform.target_os, platform.target_arch)]
    reason = "hardware_encoder_available" if hw_encoder_available else "software_fallback_needed"
    return res(platform, True, not hw_encoder_available, reason, art, attr, lic)


def resolve_openh264_artifact(platform: OpenH264Platform) -> OpenH264ArtifactSpec:
    """Return the pinned Cisco OpenH264 artifact for ``platform`` or fail closed."""
    elig = evaluate_openh264_eligibility(platform)
    if elig.artifact is None:
        raise _err(f"Cisco OpenH264 unavailable ({elig.reason})", "openh264_platform_ineligible")
    return elig.artifact


def compute_sha256_hex(data: bytes | bytearray | memoryview) -> str:
    """Compute a lowercase SHA-256 hex digest over bytes-like data."""
    if isinstance(data, (bytes, bytearray)):
        return hashlib.sha256(data).hexdigest()
    if isinstance(data, memoryview):
        try:
            ndim, itemsize, contig = data.ndim, data.itemsize, data.c_contiguous
        except ValueError as exc:
            raise _err("data memoryview is released") from exc
        if ndim != 1 or itemsize != 1:
            raise _err("data memoryview must be 1-D byte-sized")
        return hashlib.sha256(data if contig else data.tobytes()).hexdigest()
    raise _err("data must be bytes, bytearray, or 1-D byte memoryview")


def verify_sha256_digest(actual_hex: str, expected_hex: str) -> bool:
    """Constant-time comparison of two strict 64-character ASCII hex SHA-256 digests."""
    a, e = _req_sha256(actual_hex, "actual_hex"), _req_sha256(expected_hex, "expected_hex")
    return hmac.compare_digest(a, e)


def verify_openh264_download(
    artifact: OpenH264ArtifactSpec, payload: OpenH264DownloadPayload
) -> OpenH264VerificationResult:
    """Verify archive/library size bounds, bzip2 expansion ratio, magic bytes, and SHA-256."""
    _req_inst(artifact, OpenH264ArtifactSpec, "artifact")
    _req_inst(payload, OpenH264DownloadPayload, "payload")
    res, a_sha, l_sha = OpenH264VerificationResult, payload.archive_sha256, payload.library_sha256
    if not (0 < payload.archive_bytes_len <= artifact.max_archive_bytes):
        return res(False, "archive_size_out_of_bounds", a_sha, l_sha, 0.0)
    if not (0 < payload.library_bytes_len <= artifact.max_library_bytes):
        return res(False, "library_size_out_of_bounds", a_sha, l_sha, 0.0)
    ratio = payload.library_bytes_len / payload.archive_bytes_len
    if payload.library_bytes_len > payload.archive_bytes_len * _MAX_RATIO_INT:
        return res(False, "bzip2_expansion_ratio_exceeded", a_sha, l_sha, ratio)
    magic = b"\x7fELF" if artifact.binary_format == "elf" else b"MZ"
    if not payload.library_header_bytes.startswith(magic):
        return res(False, "invalid_binary_header", a_sha, l_sha, ratio)
    if not verify_sha256_digest(a_sha, payload.expected_archive_sha256):
        return res(False, "archive_sha256_mismatch", a_sha, l_sha, ratio)
    if not verify_sha256_digest(l_sha, payload.expected_library_sha256):
        return res(False, "library_sha256_mismatch", a_sha, l_sha, ratio)
    return res(True, "verified", a_sha, l_sha, ratio)


def _failed_result(state: OpenH264InstallState, reason: str) -> OpenH264TransitionResult:
    ack = state.user_acknowledged_cisco_notice
    st = OpenH264InstallState("verification_failed", ack, last_error=reason)
    return OpenH264TransitionResult(st, "discard_staging", reason=reason)


def _transition_enable(
    state: OpenH264InstallState, platform: OpenH264Platform, req: OpenH264TransitionInput
) -> OpenH264TransitionResult:
    art, res, st = resolve_openh264_artifact(platform), OpenH264TransitionResult, state.status
    if st in ("enabled", "downloading"):
        if st == "enabled" and state.installed_soname != art.library_soname:
            raise _err("installed OpenH264 does not match platform", "openh264_platform_mismatch")
        return res(state, "noop")
    same_bin = (
        state.installed_soname == art.library_soname and state.installed_version == art.version
    )
    if st == "disabled" and same_bin:
        if not (req.user_acknowledged_cisco_notice or state.user_acknowledged_cisco_notice):
            raise _err("Cisco notice acknowledgment is required", "openh264_consent_required")
        nxt = replace(state, status="enabled", user_acknowledged_cisco_notice=True)
        return res(nxt, "verify_and_enable_cached", expected_soname=state.installed_soname)
    if not req.user_acknowledged_cisco_notice:
        raise _err("Cisco notice acknowledgment is required", "openh264_consent_required")
    dl = OpenH264InstallState("downloading", True)
    return res(dl, "download_from_cisco", art.download_url, art.library_soname)


def plan_openh264_transition(
    state: OpenH264InstallState, platform: OpenH264Platform, request: OpenH264TransitionInput
) -> OpenH264TransitionResult:
    """Compute the next install state and side-effect action for a lifecycle event."""
    _req_inst(state, OpenH264InstallState, "state")
    _req_inst(platform, OpenH264Platform, "platform")
    _req_inst(request, OpenH264TransitionInput, "request")
    ev, st, res = request.event, state.status, OpenH264TransitionResult
    if ev == "request_enable":
        return _transition_enable(state, platform, request)
    if ev == "complete_download":
        if st != "downloading":
            raise _err("complete_download needs downloading state", "openh264_invalid_transition")
        art = resolve_openh264_artifact(platform)
        if request.payload is None:
            raise _err("complete_download requires a download payload")
        ver = verify_openh264_download(art, request.payload)
        if not ver.ok:
            return _failed_result(state, ver.reason)
        v, so, h = art.version, art.library_soname, ver.library_sha256
        on = OpenH264InstallState("enabled", True, v, so, h)
        return res(on, "activate_library", None, so, ver.reason)
    if ev == "request_disable":
        if st == "enabled":
            return res(replace(state, status="disabled"), "deactivate_library")
        if st == "downloading":
            return res(OpenH264InstallState(), "discard_staging")
        return res(state, "noop")
    if ev == "request_uninstall":
        if st == "not_installed" and not state.user_acknowledged_cisco_notice:
            return res(state, "noop")
        return res(OpenH264InstallState(), "remove_cached_library")
    allowed = ("downloading",) if ev == "fail_download" else ("enabled", "disabled")
    if st not in allowed:
        raise _err(f"{ev} is invalid from status '{st}'", "openh264_invalid_transition")
    if request.reason is None:
        raise _err(f"{ev} requires a non-empty reason")
    return _failed_result(state, request.reason)


def _validate_lib_dir(path: object, name: str, *, is_win: bool) -> str:
    text = _req_text(path, name, max_len=4096)
    if is_win:
        bad = ";" in text or _WIN_ABS_RE.match(text) is None or ".." in _WIN_SPLIT_RE.split(text)
        if bad:
            raise _err(f"{name} must be an absolute local Windows path without '..' or ';'")
        return text
    if ":" in text or not text.startswith("/") or ".." in text.split("/"):
        raise _err(f"{name} must be an absolute POSIX path without '..' or ':'")
    return text


def _norm_key(path: str, *, is_win: bool) -> str:
    if not is_win:
        norm = posixpath.normpath(path)
        return "/" + norm.lstrip("/") if norm.startswith("//") else norm
    return ntpath.normpath(path.replace("/", "\\")).lower()


def plan_library_preload_env(
    state: OpenH264InstallState,
    platform: OpenH264Platform,
    cisco_lib_dir: str,
    *,
    stub_lib_dir: str | None = None,
    existing_search_path: str | None = None,
) -> LibraryPreloadPlan:
    """Plan the dynamic library search path that overrides or falls back to the stub library."""
    _req_inst(state, OpenH264InstallState, "state")
    _req_inst(platform, OpenH264Platform, "platform")
    art = resolve_openh264_artifact(platform)
    if state.status == "enabled" and state.installed_soname != art.library_soname:
        raise _err("installed OpenH264 does not match platform", "openh264_platform_mismatch")
    is_win = platform.target_os == "windows"
    sep = ";" if is_win else ":"
    c_dir = _validate_lib_dir(cisco_lib_dir, "cisco_lib_dir", is_win=is_win)
    c_key = _norm_key(c_dir, is_win=is_win)
    s_dir, s_key = None, None
    if stub_lib_dir is not None:
        s_dir = _validate_lib_dir(stub_lib_dir, "stub_lib_dir", is_win=is_win)
        s_key = _norm_key(s_dir, is_win=is_win)
        if s_key == c_key:
            raise _err("cisco_lib_dir and stub_lib_dir must be distinct directories")
    existing: list[str] = []
    if existing_search_path is not None:
        if not isinstance(existing_search_path, str) or _CTRL_RE.search(existing_search_path):
            raise _err("existing_search_path must be a string without control characters")
        existing = [p for p in existing_search_path.split(sep) if p]
    active = state.status == "enabled"
    entries: list[str] = [c_dir] if active else []
    seen: set[str] = {c_key}
    for entry in existing:
        key = _norm_key(entry, is_win=is_win)
        if key not in seen:
            seen.add(key)
            entries.append(entry)
    if s_dir is not None and s_key not in seen:
        entries.append(s_dir)
    env_var: PreloadEnvVar = "PATH" if is_win else "LD_LIBRARY_PATH"
    dll = c_dir if (active and is_win) else None
    return LibraryPreloadPlan(active, not active, env_var, sep.join(entries), dll, tuple(entries))


_INELIGIBLE_COPY: dict[str, tuple[str, str]] = {
    "videotoolbox_platform": ("Not needed", "VideoToolbox provides hardware H.264."),
    "media_foundation_platform": ("Not needed", "Media Foundation provides hardware H.264."),
}


def build_openh264_settings_view(
    eligibility: OpenH264Eligibility, state: OpenH264InstallState, *, video_ever_used: bool = True
) -> OpenH264SettingsView:
    """Build the settings UI projection for Cisco OpenH264 opt-in state and attribution."""
    _req_inst(eligibility, OpenH264Eligibility, "eligibility")
    _req_inst(state, OpenH264InstallState, "state")
    _req_bool(video_ever_used, "video_ever_used")
    st, elig, v = state.status, eligibility.eligible, state.installed_version
    p, r = OPENH264_ENCODER_PROFILE, OPENH264_MAX_RESOLUTION
    if not elig:
        fb = ("Unavailable", "Cisco OpenH264 binaries are unavailable for this architecture.")
        badge, detail = _INELIGIBLE_COPY.get(eligibility.reason, fb)
    elif st == "enabled":
        badge, detail = "Enabled", f"OpenH264 {v} active (Constrained Baseline, {r})."
    elif st == "downloading":
        badge, detail = "Downloading", "Downloading and verifying the Cisco OpenH264 binary."
    elif st == "disabled":
        badge, detail = "Disabled (cached)", f"OpenH264 {v} cached locally for offline re-enable."
    elif st == "verification_failed":
        badge, detail = "Verification failed", f"Verification failed ({state.last_error}). Retry."
    elif eligibility.recommended:
        badge, detail = "Not installed", "No hardware H.264 encoder detected. Enable OpenH264."
    else:
        badge, detail = "Not installed", "Hardware H.264 available. Optional OpenH264 off."
    vis, chk = video_ever_used and elig, elig and st in ("enabled", "downloading")
    en, rm = elig and st != "downloading", st in ("enabled", "disabled")
    art = eligibility.artifact
    same = art is not None and (state.installed_soname, v) == (art.library_soname, art.version)
    dis_ack = st == "disabled" and not (state.user_acknowledged_cisco_notice and same)
    ack = elig and (st in ("not_installed", "verification_failed") or dis_ack)
    attr, lic = eligibility.attribution_text, eligibility.license_url
    return OpenH264SettingsView(vis, elig, chk, en, ack, attr, lic, badge, detail, rm, p, r)

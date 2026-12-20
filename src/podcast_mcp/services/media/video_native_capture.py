"""Native video capture backend, thermal/idle policy, and iOS privacy audit service (VID-15)."""

from __future__ import annotations

import json
import plistlib
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any
from xml.parsers.expat import ExpatError

from podcast_mcp.engines import video_native_capture as _eng
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.video_export import _resolve_contained_path
from podcast_mcp.util import host_platform
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.redact import mentions_host_path

DEFAULT_PRESIGN_TTL_SEC: int = _eng.BACKGROUND_PRESIGN_TTL_SEC
DEFAULT_PRESIGN_REFRESH_LEAD_SEC: int = _eng.PRESIGN_REFRESH_LEAD_SEC
_MAX_PRIVACY_MANIFEST_BYTES: int = 1024 * 1024
_PLIST_SUFFIXES = frozenset({".plist", ".xcprivacy"})
_ALLOWED_MANIFEST_SUFFIXES = frozenset({".json", ".plist", ".xcprivacy"})
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_HOST_FAMILIES: dict[str, _eng.NativeHostFamily] = {
    "ios": "ios",
    "macos": "macos",
    "windows": "windows",
    "linux": "linux",
}


def _err(msg: str, code: str = "invalid_arguments") -> CodedValueError:
    return CodedValueError(msg, code=code)


def _validate_identifier(value: object, name: str) -> str:
    if not isinstance(value, str):
        raise _err(f"{name} must be a clean non-empty string.")
    trimmed = value.strip()
    if (
        not trimmed
        or trimmed != value
        or _CTRL_RE.search(value) is not None
        or "/" in value
        or "\\" in value
        or ".." in value
        or value.lower().startswith("file:")
    ):
        raise _err(f"{name} must be a clean identifier without controls or paths.")
    return trimmed


class _DictResult:
    def to_dict(self: Any) -> Mapping[str, Any]:
        def p(v: Any) -> Any:
            if hasattr(v, "to_dict"):
                return v.to_dict()
            return [p(x) for x in v] if isinstance(v, tuple) else v

        return {f.name: p(getattr(self, f.name)) for f in fields(self)}


@dataclass(frozen=True)
class NativeCaptureBackendResult(_DictResult):
    """Typed native capture backend capability descriptor resolved for a host platform."""

    platform_name: str
    host_family: _eng.NativeHostFamily
    backend: _eng.NativeCaptureBackend
    container_format: str
    fragment_duration_sec: float
    supports_background_urlsession: bool
    supports_idle_timer: bool
    requires_thermal_monitoring: bool
    required_privacy_keys: tuple[str, ...]


@dataclass(frozen=True)
class ThermalPolicyDecisionResult(_DictResult):
    """Serialized thermal step-down or audio-preserving critical cutoff decision."""

    current_rung: _eng.NativeCaptureRung
    target_rung: _eng.NativeCaptureRung
    thermal_state: _eng.ThermalState
    stop_video: bool
    keep_audio: bool
    flush_fragment_now: bool
    flush_durable_before_stop: bool
    notice_code: _eng.ThermalNoticeCode
    user_message: str


@dataclass(frozen=True)
class IdleTimerDecisionResult(_DictResult):
    """Serialized native screen idle-timer lock decision."""

    disable_idle_timer: bool
    reason: str


@dataclass(frozen=True)
class BackgroundUploadStepResult(_DictResult):
    """Serialized background multipart upload and presign refresh step."""

    action: _eng.BackgroundUploadAction
    next_part_number: int | None
    remaining_parts: int
    presign_remaining_sec: float
    continue_while_suspended: bool
    reason: str


@dataclass(frozen=True)
class NativeCaptureSessionRequest:
    """Inputs for evaluating thermal, idle-timer, and background upload state for one participant."""

    participant_id: str
    current_rung: _eng.NativeCaptureRung
    thermal_state: _eng.ThermalState = "nominal"
    audio_active: bool = True
    app_in_foreground: bool = True
    is_capturing_video: bool = True
    is_finalizing_flush: bool = False
    remaining_part_numbers: Sequence[int] = ()
    presigned_at_sec: float = 0.0
    now_sec: float = 0.0
    presign_ttl_sec: int = _eng.BACKGROUND_PRESIGN_TTL_SEC
    refresh_lead_sec: int = _eng.PRESIGN_REFRESH_LEAD_SEC
    network_available: bool = True
    low_power_mode: bool = False
    allows_cellular: bool = True
    is_cellular: bool = False


@dataclass(frozen=True)
class NativeCaptureSessionDecision(_DictResult):
    """Cohesive audio-sovereign session decision combining thermal, idle, and upload policy."""

    participant_id: str
    thermal: ThermalPolicyDecisionResult
    idle_timer: IdleTimerDecisionResult
    background_upload: BackgroundUploadStepResult
    audio_protected: bool
    video_active: bool
    flush_required_now: bool
    disable_idle_timer: bool


@dataclass(frozen=True)
class IosPrivacyAuditSpec:
    """Optional required Info.plist keys and Apple privacy category overrides."""

    required_info_keys: Sequence[str] = _eng.IOS_REQUIRED_INFO_PLIST_KEYS
    required_categories: Sequence[str] = _eng.IOS_REQUIRED_PRIVACY_CATEGORIES


@dataclass(frozen=True)
class IosPrivacyAuditResult(_DictResult):
    """Sanitized iOS Info.plist and PrivacyInfo audit report without host paths."""

    valid: bool
    info_plist_relpath: str | None
    privacy_manifest_relpath: str | None
    missing_keys: tuple[str, ...]
    invalid_keys: tuple[str, ...]
    missing_categories: tuple[str, ...]
    invalid_categories: tuple[str, ...]
    issues: tuple[str, ...]


def inspect_native_capture_backend(
    host_family: _eng.NativeHostFamily | None = None,
) -> NativeCaptureBackendResult:
    """Resolve the active OS via ``host_platform.current()`` (or override) and select backend."""
    plat = host_platform.current()
    platform_name: str
    if host_family is not None:
        desc = _eng.select_native_capture_backend(host_family)
        platform_name = host_family
    else:
        family = _HOST_FAMILIES.get(plat.name)
        if family is None:
            raise _err(
                f"Native video capture is unavailable on platform {plat.name!r}.",
                "unsupported_platform",
            )
        desc = _eng.select_native_capture_backend(family)
        platform_name = plat.name
    return NativeCaptureBackendResult(
        platform_name=platform_name,
        host_family=desc.host_family,
        backend=desc.backend,
        container_format=desc.container_format,
        fragment_duration_sec=desc.fragment_duration_sec,
        supports_background_urlsession=desc.supports_background_urlsession,
        supports_idle_timer=desc.supports_idle_timer,
        requires_thermal_monitoring=desc.requires_thermal_monitoring,
        required_privacy_keys=desc.required_privacy_keys,
    )


def evaluate_native_capture_session(
    request: NativeCaptureSessionRequest,
) -> NativeCaptureSessionDecision:
    """Evaluate audio-sovereign thermal step-down, idle timer, and background upload policy."""
    if not isinstance(request, NativeCaptureSessionRequest):
        raise _err("request must be a NativeCaptureSessionRequest.")
    pid = _validate_identifier(request.participant_id, "participant_id")
    if not isinstance(request.is_capturing_video, bool):
        raise _err("is_capturing_video must be a bool.")
    if not isinstance(request.is_finalizing_flush, bool):
        raise _err("is_finalizing_flush must be a bool.")

    thermal = _eng.evaluate_thermal_policy(
        current_rung=request.current_rung,
        thermal_state=request.thermal_state,
        audio_active=request.audio_active,
    )
    video_active = request.is_capturing_video and not thermal.stop_video
    flush_now = thermal.flush_fragment_now or thermal.flush_durable_before_stop
    idle = _eng.evaluate_idle_timer_policy(
        app_in_foreground=request.app_in_foreground,
        is_capturing_video=video_active,
        is_capturing_audio=thermal.keep_audio,
        is_finalizing_flush=request.is_finalizing_flush or thermal.flush_durable_before_stop,
        thermal_state=thermal.thermal_state,
    )
    upload = _eng.plan_background_upload_step(
        remaining_part_numbers=request.remaining_part_numbers,
        presigned_at_sec=request.presigned_at_sec,
        now_sec=request.now_sec,
        presign_ttl_sec=request.presign_ttl_sec,
        refresh_lead_sec=request.refresh_lead_sec,
        app_suspended=not request.app_in_foreground,
        network_available=request.network_available,
        low_power_mode=request.low_power_mode,
        allows_cellular=request.allows_cellular,
        is_cellular=request.is_cellular,
    )
    return NativeCaptureSessionDecision(
        participant_id=pid,
        thermal=ThermalPolicyDecisionResult(**asdict(thermal)),
        idle_timer=IdleTimerDecisionResult(**asdict(idle)),
        background_upload=BackgroundUploadStepResult(**asdict(upload)),
        audio_protected=thermal.keep_audio,
        video_active=video_active,
        flush_required_now=flush_now,
        disable_idle_timer=idle.disable_idle_timer,
    )


def _parse_contract_bytes(raw: bytes, suffix: str, label: str) -> Mapping[str, Any]:
    if suffix in _PLIST_SUFFIXES:
        try:
            loaded = plistlib.loads(raw)
        except (
            plistlib.InvalidFileException,
            ExpatError,
            ValueError,
            IndexError,
            AttributeError,
        ) as exc:
            raise _err(f"{label} is not a valid plist file.") from exc
    else:
        try:
            loaded = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise _err(f"{label} is not a valid JSON file.") from exc
    if not isinstance(loaded, Mapping):
        raise _err(f"{label} root must be a mapping.")
    return loaded


def _load_contract_input(
    ws_root: Path,
    *,
    path_arg: Path | str | None,
    mapping_arg: Mapping[str, Any] | None,
    label: str,
) -> tuple[Mapping[str, Any], str | None]:
    if path_arg is not None and mapping_arg is not None:
        raise _err(f"Specify either {label}_path or {label}, not both.")
    if path_arg is None and mapping_arg is None:
        raise _err(f"Missing {label}_path or {label}.")
    if mapping_arg is not None:
        if not isinstance(mapping_arg, Mapping):
            raise _err(f"{label} must be a mapping.")
        return mapping_arg, None
    assert path_arg is not None
    resolved = _resolve_contained_path(ws_root, path_arg, label=f"{label}_path")
    suffix = resolved.suffix.lower()
    if suffix not in _ALLOWED_MANIFEST_SUFFIXES:
        raise _err(f"{label} must be a .json, .plist, or .xcprivacy file.")
    if not resolved.is_file():
        raise _err(f"{label} file is absent on disk.", "missing_media")
    if resolved.stat().st_size > _MAX_PRIVACY_MANIFEST_BYTES:
        raise _err(f"{label} exceeds maximum size of {_MAX_PRIVACY_MANIFEST_BYTES} bytes.")
    rel = resolved.relative_to(ws_root).as_posix()
    parsed = _parse_contract_bytes(resolved.read_bytes(), suffix, label)
    return parsed, rel


def _validate_privacy_manifest_identifiers(
    privacy_manifest: Mapping[str, Any],
    cfg: IosPrivacyAuditSpec,
) -> None:
    if isinstance(cfg.required_info_keys, Sequence) and not isinstance(
        cfg.required_info_keys, (str, bytes, bytearray)
    ):
        for key in cfg.required_info_keys:
            _validate_identifier(key, "required_info_keys entry")
    if isinstance(cfg.required_categories, Sequence) and not isinstance(
        cfg.required_categories, (str, bytes, bytearray)
    ):
        for cat in cfg.required_categories:
            _validate_identifier(cat, "required_categories entry")
    raw_cats = privacy_manifest.get("categories")
    if isinstance(raw_cats, Mapping):
        for cat in raw_cats:
            if isinstance(cat, str):
                _validate_identifier(cat, "privacy category")
    raw_types = privacy_manifest.get("NSPrivacyAccessedAPITypes")
    if isinstance(raw_types, Sequence) and not isinstance(raw_types, (str, bytes, bytearray)):
        for item in raw_types:
            if isinstance(item, Mapping):
                api_type = item.get("NSPrivacyAccessedAPIType")
                if isinstance(api_type, str):
                    _validate_identifier(api_type, "privacy category")


def audit_ios_privacy_manifest(
    ws: ProjectWorkspace,
    *,
    info_plist_path: Path | str | None = None,
    privacy_manifest_path: Path | str | None = None,
    info_plist: Mapping[str, Any] | None = None,
    privacy_manifest: Mapping[str, Any] | None = None,
    spec: IosPrivacyAuditSpec | None = None,
) -> IosPrivacyAuditResult:
    """Audit workspace-contained plist/JSON iOS privacy declarations without leaking host paths."""
    if not isinstance(ws, ProjectWorkspace):
        raise _err("ws must be a ProjectWorkspace.")
    if spec is not None and not isinstance(spec, IosPrivacyAuditSpec):
        raise _err("spec must be an IosPrivacyAuditSpec or None.")
    cfg = spec if spec is not None else IosPrivacyAuditSpec()
    ws_root = ws.path.parent.expanduser().resolve()

    info_map, info_rel = _load_contract_input(
        ws_root, path_arg=info_plist_path, mapping_arg=info_plist, label="info_plist"
    )
    priv_map, priv_rel = _load_contract_input(
        ws_root,
        path_arg=privacy_manifest_path,
        mapping_arg=privacy_manifest,
        label="privacy_manifest",
    )
    _validate_privacy_manifest_identifiers(priv_map, cfg)
    validation = _eng.validate_ios_privacy_contract(
        info_map,
        priv_map,
        required_info_keys=cfg.required_info_keys,
        required_categories=cfg.required_categories,
    )
    safe_issues = tuple(
        "Audit issue withheld" if mentions_host_path(msg) else msg for msg in validation.issues
    )
    return IosPrivacyAuditResult(
        valid=validation.valid,
        info_plist_relpath=info_rel,
        privacy_manifest_relpath=priv_rel,
        missing_keys=validation.missing_keys,
        invalid_keys=validation.invalid_keys,
        missing_categories=validation.missing_categories,
        invalid_categories=validation.invalid_categories,
        issues=safe_issues,
    )

"""Pure native capture backend, thermal-critical ladder, background presign refresh, and iOS privacy validator (#6115)."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any, Literal, TypeGuard

from podcast_mcp.engines.video_multipart import MAX_MULTIPART_PARTS
from podcast_mcp.util.coded_error import CodedValueError

CMAF_FRAGMENT_DURATION_SEC: float = 2.0
BACKGROUND_PRESIGN_TTL_SEC: int = 7200
PRESIGN_REFRESH_LEAD_SEC: int = 900
IOS_REQUIRED_INFO_PLIST_KEYS: tuple[str, ...] = (
    "NSCameraUsageDescription",
    "NSMicrophoneUsageDescription",
    "NSPhotoLibraryAddUsageDescription",
)
IOS_REQUIRED_PRIVACY_CATEGORIES: tuple[str, ...] = (
    "NSPrivacyAccessedAPICategoryFileTimestamp",
    "NSPrivacyAccessedAPICategorySystemBootTime",
    "NSPrivacyAccessedAPICategoryDiskSpace",
)

NativeHostFamily = Literal["ios", "macos", "windows", "linux"]
NativeCaptureBackend = Literal["avfoundation_cmaf", "media_foundation_sink", "ffmpeg_v4l2"]
ThermalState = Literal["nominal", "fair", "serious", "critical"]
NativeCaptureRung = Literal["4k30", "1080p60", "1080p30", "720p30", "360p30", "audio-only"]
ThermalNoticeCode = Literal[
    "thermal_ok",
    "thermal_serious_stepped_down",
    "thermal_serious_floor",
    "thermal_critical_video_stopped_audio_kept",
]
BackgroundUploadAction = Literal[
    "upload_next_part",
    "refresh_presign_urls",
    "wait_for_network",
    "wait_for_unmetered_network",
    "complete_multipart",
]

_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_PLACEHOLDER_WORD_RE = re.compile(r"\b(?:todo|tbd|fixme|placeholder|lorem|xxx)\b", re.IGNORECASE)
_PRIVACY_REASON_RE = re.compile(r"\A[A-Z0-9]{4}\.\d+\Z", re.ASCII)

_THERMAL_STATES: dict[str, ThermalState] = {
    "nominal": "nominal",
    "fair": "fair",
    "serious": "serious",
    "critical": "critical",
}
_CAPTURE_RUNGS: dict[str, NativeCaptureRung] = {
    "4k30": "4k30",
    "1080p60": "1080p60",
    "1080p30": "1080p30",
    "720p30": "720p30",
    "360p30": "360p30",
    "audio-only": "audio-only",
}
_SERIOUS_STEP_DOWN: dict[NativeCaptureRung, NativeCaptureRung] = {
    "4k30": "1080p30",
    "1080p60": "1080p30",
    "1080p30": "720p30",
    "720p30": "360p30",
    "360p30": "360p30",
    "audio-only": "audio-only",
}
_KNOWN_APPLE_PRIVACY_REASONS: dict[str, frozenset[str]] = {
    "NSPrivacyAccessedAPICategoryFileTimestamp": frozenset(
        {"C617.1", "3B52.1", "DDA9.1", "0A2A.1"}
    ),
    "NSPrivacyAccessedAPICategorySystemBootTime": frozenset({"35F9.1", "8FFB.1", "3D61.1"}),
    "NSPrivacyAccessedAPICategoryDiskSpace": frozenset({"85F4.1", "E174.1", "7D9E.1", "B728.1"}),
    "NSPrivacyAccessedAPICategoryUserDefaults": frozenset({"CA92.1", "1C8F.1", "C56D.1", "AC6B.1"}),
    "NSPrivacyAccessedAPICategoryActiveKeyboards": frozenset({"3EC4.1", "54BD.1"}),
}


def _invalid(message: str) -> CodedValueError:
    return CodedValueError(message, code="invalid_arguments")


def _is_seq(value: object) -> TypeGuard[Sequence[Any]]:
    return isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray))


def _require_bool(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise _invalid(f"{name} must be a bool")
    return value


def _require_int(value: object, name: str, *, minimum: int = 0, maximum: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise _invalid(f"{name} must be an integer >= {minimum}")
    if maximum is not None and value > maximum:
        raise _invalid(f"{name} must be <= {maximum}")
    return value


def _require_finite_float(value: object, name: str, *, minimum: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _invalid(f"{name} must be a finite number >= {minimum}")
    try:
        result = float(value)
    except OverflowError as exc:
        raise _invalid(f"{name} must be a finite number >= {minimum}") from exc
    if not math.isfinite(result) or result < minimum:
        raise _invalid(f"{name} must be a finite number >= {minimum}")
    return result


def _is_clean_identifier(value: object) -> TypeGuard[str]:
    return (
        isinstance(value, str)
        and bool(value)
        and value.strip() == value
        and _CTRL_RE.search(value) is None
    )


def _require_identifier_seq(values: object, name: str) -> tuple[str, ...]:
    if not _is_seq(values) or len(values) == 0:
        raise _invalid(f"{name} must be a non-empty sequence of strings")
    result: list[str] = []
    seen: set[str] = set()
    for item in values:
        if not _is_clean_identifier(item):
            raise _invalid(f"{name} entries must be non-empty trimmed strings without controls")
        if item in seen:
            raise _invalid(f"{name} contains duplicate entry {item!r}")
        seen.add(item)
        result.append(item)
    return tuple(result)


def _require_thermal_state(value: object) -> ThermalState:
    if not isinstance(value, str) or value not in _THERMAL_STATES:
        raise _invalid("thermal_state must be one of: nominal, fair, serious, critical")
    return _THERMAL_STATES[value]


def _require_capture_rung(value: object) -> NativeCaptureRung:
    if not isinstance(value, str) or value not in _CAPTURE_RUNGS:
        raise _invalid(
            "current_rung must be one of: 4k30, 1080p60, 1080p30, 720p30, 360p30, audio-only"
        )
    return _CAPTURE_RUNGS[value]


@dataclass(frozen=True)
class NativeCaptureBackendDescriptor:
    host_family: NativeHostFamily
    backend: NativeCaptureBackend
    container_format: Literal["cmaf_fmp4"]
    fragment_duration_sec: float
    supports_background_urlsession: bool
    supports_idle_timer: bool
    requires_thermal_monitoring: bool
    required_privacy_keys: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "required_privacy_keys": list(self.required_privacy_keys)}


_BACKEND_DESCRIPTORS: dict[str, NativeCaptureBackendDescriptor] = {
    "ios": NativeCaptureBackendDescriptor(
        host_family="ios",
        backend="avfoundation_cmaf",
        container_format="cmaf_fmp4",
        fragment_duration_sec=CMAF_FRAGMENT_DURATION_SEC,
        supports_background_urlsession=True,
        supports_idle_timer=True,
        requires_thermal_monitoring=True,
        required_privacy_keys=IOS_REQUIRED_INFO_PLIST_KEYS,
    ),
    "macos": NativeCaptureBackendDescriptor(
        host_family="macos",
        backend="avfoundation_cmaf",
        container_format="cmaf_fmp4",
        fragment_duration_sec=CMAF_FRAGMENT_DURATION_SEC,
        supports_background_urlsession=False,
        supports_idle_timer=True,
        requires_thermal_monitoring=True,
        required_privacy_keys=("NSCameraUsageDescription", "NSMicrophoneUsageDescription"),
    ),
    "windows": NativeCaptureBackendDescriptor(
        host_family="windows",
        backend="media_foundation_sink",
        container_format="cmaf_fmp4",
        fragment_duration_sec=CMAF_FRAGMENT_DURATION_SEC,
        supports_background_urlsession=False,
        supports_idle_timer=True,
        requires_thermal_monitoring=False,
        required_privacy_keys=(),
    ),
    "linux": NativeCaptureBackendDescriptor(
        host_family="linux",
        backend="ffmpeg_v4l2",
        container_format="cmaf_fmp4",
        fragment_duration_sec=CMAF_FRAGMENT_DURATION_SEC,
        supports_background_urlsession=False,
        supports_idle_timer=False,
        requires_thermal_monitoring=False,
        required_privacy_keys=(),
    ),
}


def select_native_capture_backend(
    host_family: NativeHostFamily,
) -> NativeCaptureBackendDescriptor:
    """Return the pure native capture backend descriptor for ``host_family``."""
    if not isinstance(host_family, str) or host_family not in _BACKEND_DESCRIPTORS:
        raise _invalid("host_family must be one of: ios, macos, windows, linux")
    return _BACKEND_DESCRIPTORS[host_family]


@dataclass(frozen=True)
class ThermalPolicyDecision:
    current_rung: NativeCaptureRung
    target_rung: NativeCaptureRung
    thermal_state: ThermalState
    stop_video: bool
    keep_audio: bool
    flush_fragment_now: bool
    flush_durable_before_stop: bool
    notice_code: ThermalNoticeCode
    user_message: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def evaluate_thermal_policy(
    *,
    current_rung: NativeCaptureRung,
    thermal_state: ThermalState,
    audio_active: bool = True,
) -> ThermalPolicyDecision:
    """Evaluate the audio-sovereign thermal step-down and critical cutoff ladder."""
    rung = _require_capture_rung(current_rung)
    state = _require_thermal_state(thermal_state)
    audio = _require_bool(audio_active, "audio_active")
    if state in ("nominal", "fair"):
        return ThermalPolicyDecision(
            current_rung=rung,
            target_rung=rung,
            thermal_state=state,
            stop_video=(rung == "audio-only"),
            keep_audio=audio,
            flush_fragment_now=False,
            flush_durable_before_stop=False,
            notice_code="thermal_ok",
            user_message="Device temperature is normal; continuing capture.",
        )
    if state == "serious":
        target = _SERIOUS_STEP_DOWN[rung]
        stepped_down = target != rung
        notice: ThermalNoticeCode = (
            "thermal_serious_stepped_down" if stepped_down else "thermal_serious_floor"
        )
        message = (
            f"Device is warm; stepping video down from {rung} to {target} while keeping audio."
            if stepped_down
            else "Device is warm; already at the lowest capture rung while keeping audio."
        )
        return ThermalPolicyDecision(
            current_rung=rung,
            target_rung=target,
            thermal_state=state,
            stop_video=(target == "audio-only"),
            keep_audio=audio,
            flush_fragment_now=stepped_down,
            flush_durable_before_stop=False,
            notice_code=notice,
            user_message=message,
        )
    return ThermalPolicyDecision(
        current_rung=rung,
        target_rung="audio-only",
        thermal_state="critical",
        stop_video=True,
        keep_audio=True,
        flush_fragment_now=True,
        flush_durable_before_stop=True,
        notice_code="thermal_critical_video_stopped_audio_kept",
        user_message=(
            "Device reached a critical temperature; video stopped after flushing safely, "
            "and audio recording continues."
        ),
    )


@dataclass(frozen=True)
class IdleTimerDecision:
    disable_idle_timer: bool
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def evaluate_idle_timer_policy(
    *,
    app_in_foreground: bool,
    is_capturing_video: bool,
    is_capturing_audio: bool,
    is_finalizing_flush: bool = False,
    thermal_state: ThermalState = "nominal",
) -> IdleTimerDecision:
    """Decide whether the native screen idle timer should stay disabled."""
    fg = _require_bool(app_in_foreground, "app_in_foreground")
    video = _require_bool(is_capturing_video, "is_capturing_video")
    audio = _require_bool(is_capturing_audio, "is_capturing_audio")
    finalizing = _require_bool(is_finalizing_flush, "is_finalizing_flush")
    state = _require_thermal_state(thermal_state)
    if not fg:
        return IdleTimerDecision(disable_idle_timer=False, reason="backgrounded")
    if state == "critical":
        return IdleTimerDecision(disable_idle_timer=False, reason="thermal_critical")
    if not (video or audio or finalizing):
        return IdleTimerDecision(disable_idle_timer=False, reason="idle")
    return IdleTimerDecision(disable_idle_timer=True, reason="active_capture")


@dataclass(frozen=True)
class BackgroundUploadStep:
    action: BackgroundUploadAction
    next_part_number: int | None
    remaining_parts: int
    presign_remaining_sec: float
    continue_while_suspended: bool
    reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def plan_background_upload_step(
    *,
    remaining_part_numbers: Sequence[int],
    presigned_at_sec: float,
    now_sec: float,
    presign_ttl_sec: int = BACKGROUND_PRESIGN_TTL_SEC,
    refresh_lead_sec: int = PRESIGN_REFRESH_LEAD_SEC,
    app_suspended: bool = False,
    network_available: bool = True,
    low_power_mode: bool = False,
    allows_cellular: bool = True,
    is_cellular: bool = False,
) -> BackgroundUploadStep:
    """Plan the next suspended-safe multipart upload or 2 h presign refresh step."""
    if not _is_seq(remaining_part_numbers):
        raise _invalid("remaining_part_numbers must be a sequence of positive part numbers")
    seen: set[int] = set()
    for raw_part in remaining_part_numbers:
        part = _require_int(
            raw_part, "remaining_part_numbers entry", minimum=1, maximum=MAX_MULTIPART_PARTS
        )
        if part in seen:
            raise _invalid(f"duplicate part number {part} in remaining_part_numbers")
        seen.add(part)
    presigned_at = _require_finite_float(presigned_at_sec, "presigned_at_sec", minimum=0.0)
    now = _require_finite_float(now_sec, "now_sec", minimum=0.0)
    if now < presigned_at:
        raise _invalid("now_sec must be >= presigned_at_sec")
    ttl = _require_int(presign_ttl_sec, "presign_ttl_sec", minimum=1)
    lead = _require_int(refresh_lead_sec, "refresh_lead_sec", minimum=0)
    if lead >= ttl:
        raise _invalid("refresh_lead_sec must be < presign_ttl_sec")
    suspended = _require_bool(app_suspended, "app_suspended")
    net_ok = _require_bool(network_available, "network_available")
    low_power = _require_bool(low_power_mode, "low_power_mode")
    cellular_ok = _require_bool(allows_cellular, "allows_cellular")
    on_cellular = _require_bool(is_cellular, "is_cellular")
    try:
        expires_at = presigned_at + float(ttl)
    except OverflowError as exc:
        raise _invalid("presign_ttl_sec overflows finite float timestamp") from exc
    if not math.isfinite(expires_at):
        raise _invalid("presigned_at_sec + presign_ttl_sec must be finite")
    remaining_ttl = max(0.0, expires_at - now)
    min_part = min(seen) if seen else None
    rem_count = len(seen)
    if not net_ok:
        return BackgroundUploadStep(
            action="wait_for_network",
            next_part_number=min_part,
            remaining_parts=rem_count,
            presign_remaining_sec=remaining_ttl,
            continue_while_suspended=True,
            reason="network_unavailable",
        )
    if on_cellular and not cellular_ok:
        return BackgroundUploadStep(
            action="wait_for_unmetered_network",
            next_part_number=min_part,
            remaining_parts=rem_count,
            presign_remaining_sec=remaining_ttl,
            continue_while_suspended=True,
            reason="cellular_disallowed",
        )
    if min_part is None:
        return BackgroundUploadStep(
            action="complete_multipart",
            next_part_number=None,
            remaining_parts=0,
            presign_remaining_sec=remaining_ttl,
            continue_while_suspended=True,
            reason="all_parts_uploaded",
        )
    if remaining_ttl <= lead:
        reason = "presign_expired" if remaining_ttl == 0.0 else "presign_refresh_window"
        return BackgroundUploadStep(
            action="refresh_presign_urls",
            next_part_number=min_part,
            remaining_parts=rem_count,
            presign_remaining_sec=remaining_ttl,
            continue_while_suspended=True,
            reason=reason,
        )
    ready_reason = (
        "suspended_background_upload"
        if suspended
        else ("low_power_upload" if low_power else "ready")
    )
    return BackgroundUploadStep(
        action="upload_next_part",
        next_part_number=min_part,
        remaining_parts=rem_count,
        presign_remaining_sec=remaining_ttl,
        continue_while_suspended=True,
        reason=ready_reason,
    )


@dataclass(frozen=True)
class IosPrivacyValidationResult:
    valid: bool
    missing_keys: tuple[str, ...]
    invalid_keys: tuple[str, ...]
    missing_categories: tuple[str, ...]
    invalid_categories: tuple[str, ...]
    issues: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "valid": self.valid,
            "missing_keys": list(self.missing_keys),
            "invalid_keys": list(self.invalid_keys),
            "missing_categories": list(self.missing_categories),
            "invalid_categories": list(self.invalid_categories),
            "issues": list(self.issues),
        }


def _extract_declared_privacy_categories(
    privacy_manifest: Mapping[str, Any],
    issues: list[str],
) -> tuple[dict[str, object], set[str]]:
    declared: dict[str, object] = {}
    duplicate_cats: set[str] = set()
    if "NSPrivacyTracking" in privacy_manifest:
        tracking = privacy_manifest["NSPrivacyTracking"]
        if not isinstance(tracking, bool):
            issues.append("NSPrivacyTracking must be boolean false")
        elif tracking:
            issues.append("NSPrivacyTracking must be false")
    if "categories" in privacy_manifest:
        raw_cats = privacy_manifest["categories"]
        if not isinstance(raw_cats, Mapping):
            issues.append("privacy_manifest 'categories' must be a mapping")
        else:
            for cat, entry in raw_cats.items():
                if not _is_clean_identifier(cat):
                    issues.append("privacy_manifest 'categories' contains an invalid category key")
                    continue
                if isinstance(entry, Mapping) and "reasons" in entry:
                    declared[cat] = entry["reasons"]
                else:
                    declared[cat] = None
    if "NSPrivacyAccessedAPITypes" in privacy_manifest:
        raw_types = privacy_manifest["NSPrivacyAccessedAPITypes"]
        if not _is_seq(raw_types):
            issues.append("privacy_manifest 'NSPrivacyAccessedAPITypes' must be a sequence")
        else:
            for item in raw_types:
                if not isinstance(item, Mapping):
                    issues.append("NSPrivacyAccessedAPITypes entry must be a mapping")
                    continue
                cat = item.get("NSPrivacyAccessedAPIType")
                if not _is_clean_identifier(cat):
                    issues.append("NSPrivacyAccessedAPITypes entry has an invalid category name")
                    continue
                if cat in declared:
                    duplicate_cats.add(cat)
                    issues.append(f"duplicate privacy category declaration for {cat}")
                    continue
                declared[cat] = item.get("NSPrivacyAccessedAPITypeReasons")
    return declared, duplicate_cats


def _validate_category_reasons(category: str, raw_reasons: object, issues: list[str]) -> bool:
    if not _is_seq(raw_reasons) or len(raw_reasons) == 0:
        issues.append(f"privacy category {category} must declare a non-empty reasons list")
        return False
    allowed = _KNOWN_APPLE_PRIVACY_REASONS.get(category)
    ok = True
    for reason in raw_reasons:
        if not isinstance(reason, str):
            issues.append(f"privacy category {category} has a non-string reason")
            ok = False
        elif _CTRL_RE.search(reason) is not None:
            issues.append(f"privacy category {category} reason contains control characters")
            ok = False
        elif _PRIVACY_REASON_RE.fullmatch(reason) is None:
            issues.append(f"privacy category {category} reason {reason!r} has invalid format")
            ok = False
        elif allowed is not None and reason not in allowed:
            issues.append(f"privacy category {category} reason {reason!r} is unrecognized")
            ok = False
    return ok


def validate_ios_privacy_contract(
    info_plist: Mapping[str, Any],
    privacy_manifest: Mapping[str, Any],
    *,
    required_info_keys: Sequence[str] = IOS_REQUIRED_INFO_PLIST_KEYS,
    required_categories: Sequence[str] = IOS_REQUIRED_PRIVACY_CATEGORIES,
) -> IosPrivacyValidationResult:
    """Validate iOS Info.plist usage descriptions and PrivacyInfo required-reason categories."""
    if not isinstance(info_plist, Mapping):
        raise _invalid("info_plist must be a mapping")
    if not isinstance(privacy_manifest, Mapping):
        raise _invalid("privacy_manifest must be a mapping")
    req_keys = _require_identifier_seq(required_info_keys, "required_info_keys")
    req_cats = _require_identifier_seq(required_categories, "required_categories")

    missing_keys: list[str] = []
    invalid_keys: list[str] = []
    missing_categories: list[str] = []
    invalid_categories: list[str] = []
    issues: list[str] = []

    for key in req_keys:
        if key not in info_plist:
            missing_keys.append(key)
            issues.append(f"Info.plist missing required key {key}")
            continue
        raw_val = info_plist[key]
        if not isinstance(raw_val, str):
            invalid_keys.append(key)
            issues.append(f"Info.plist key {key} must be a non-empty string")
        elif _CTRL_RE.search(raw_val) is not None:
            invalid_keys.append(key)
            issues.append(f"Info.plist key {key} contains control characters")
        elif not raw_val.strip():
            invalid_keys.append(key)
            issues.append(f"Info.plist key {key} must not be blank")
        elif _PLACEHOLDER_WORD_RE.search(raw_val) is not None:
            invalid_keys.append(key)
            issues.append(f"Info.plist key {key} contains placeholder text")

    declared, duplicate_cats = _extract_declared_privacy_categories(privacy_manifest, issues)
    req_cat_set = frozenset(req_cats)
    for cat in req_cats:
        if cat not in declared:
            missing_categories.append(cat)
            issues.append(f"privacy manifest missing required category {cat}")
            continue
        reasons_ok = _validate_category_reasons(cat, declared[cat], issues)
        if not reasons_ok or cat in duplicate_cats:
            invalid_categories.append(cat)
    for cat, raw_reasons in declared.items():
        if cat not in req_cat_set:
            reasons_ok = _validate_category_reasons(cat, raw_reasons, issues)
            if not reasons_ok or cat in duplicate_cats:
                invalid_categories.append(cat)

    valid = not (missing_keys or invalid_keys or missing_categories or invalid_categories or issues)
    return IosPrivacyValidationResult(
        valid=valid,
        missing_keys=tuple(missing_keys),
        invalid_keys=tuple(invalid_keys),
        missing_categories=tuple(missing_categories),
        invalid_categories=tuple(invalid_categories),
        issues=tuple(issues),
    )

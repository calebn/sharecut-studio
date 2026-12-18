"""Unit tests for pure native capture backend, thermal ladder, presign refresh, and iOS privacy validator (#6115)."""

from __future__ import annotations

import json
import math
import plistlib
from pathlib import Path
from types import MappingProxyType
from typing import Any, get_args

import pytest

from podcast_mcp.engines.video_multipart import MAX_MULTIPART_PARTS
from podcast_mcp.engines.video_native_capture import (
    BACKGROUND_PRESIGN_TTL_SEC,
    CMAF_FRAGMENT_DURATION_SEC,
    IOS_REQUIRED_INFO_PLIST_KEYS,
    IOS_REQUIRED_PRIVACY_CATEGORIES,
    PRESIGN_REFRESH_LEAD_SEC,
    BackgroundUploadAction,
    BackgroundUploadStep,
    IdleTimerDecision,
    IosPrivacyValidationResult,
    NativeCaptureBackend,
    NativeCaptureBackendDescriptor,
    NativeCaptureRung,
    NativeHostFamily,
    ThermalNoticeCode,
    ThermalPolicyDecision,
    ThermalState,
    evaluate_idle_timer_policy,
    evaluate_thermal_policy,
    plan_background_upload_step,
    select_native_capture_backend,
    validate_ios_privacy_contract,
)
from podcast_mcp.util.coded_error import CodedValueError

_REPO_ROOT = Path(__file__).resolve().parents[1]


def _valid_info_plist() -> dict[str, str]:
    return {
        "NSCameraUsageDescription": "ShareCut records local video tracks for your podcast.",
        "NSMicrophoneUsageDescription": "ShareCut records local audio tracks for your podcast.",
        "NSPhotoLibraryAddUsageDescription": "ShareCut can save finished clips to your photo library.",
    }


def _valid_xcprivacy_manifest() -> dict[str, Any]:
    return {
        "NSPrivacyTracking": False,
        "NSPrivacyTrackingDomains": [],
        "NSPrivacyCollectedDataTypes": [],
        "NSPrivacyAccessedAPITypes": [
            {
                "NSPrivacyAccessedAPIType": "NSPrivacyAccessedAPICategoryFileTimestamp",
                "NSPrivacyAccessedAPITypeReasons": ["C617.1"],
            },
            {
                "NSPrivacyAccessedAPIType": "NSPrivacyAccessedAPICategorySystemBootTime",
                "NSPrivacyAccessedAPITypeReasons": ["35F9.1"],
            },
            {
                "NSPrivacyAccessedAPIType": "NSPrivacyAccessedAPICategoryDiskSpace",
                "NSPrivacyAccessedAPITypeReasons": ["85F4.1"],
            },
        ],
    }


def _valid_contract_manifest() -> dict[str, Any]:
    return {
        "categories": {
            "NSPrivacyAccessedAPICategoryFileTimestamp": {"reasons": ["C617.1", "3B52.1"]},
            "NSPrivacyAccessedAPICategorySystemBootTime": {"reasons": ["35F9.1"]},
            "NSPrivacyAccessedAPICategoryDiskSpace": {"reasons": ["85F4.1", "E174.1"]},
        }
    }


class TestConstantsAndTypes:
    def test_canonical_constants_match_issue_6042(self) -> None:
        assert CMAF_FRAGMENT_DURATION_SEC == 2.0
        assert BACKGROUND_PRESIGN_TTL_SEC == 7200
        assert PRESIGN_REFRESH_LEAD_SEC == 900
        assert IOS_REQUIRED_INFO_PLIST_KEYS == (
            "NSCameraUsageDescription",
            "NSMicrophoneUsageDescription",
            "NSPhotoLibraryAddUsageDescription",
        )
        assert IOS_REQUIRED_PRIVACY_CATEGORIES == (
            "NSPrivacyAccessedAPICategoryFileTimestamp",
            "NSPrivacyAccessedAPICategorySystemBootTime",
            "NSPrivacyAccessedAPICategoryDiskSpace",
        )

    def test_literal_type_aliases(self) -> None:
        assert get_args(NativeHostFamily) == ("ios", "macos", "windows", "linux")
        assert get_args(NativeCaptureBackend) == (
            "avfoundation_cmaf",
            "media_foundation_sink",
            "ffmpeg_v4l2",
        )
        assert get_args(ThermalState) == ("nominal", "fair", "serious", "critical")
        assert get_args(NativeCaptureRung) == (
            "4k30",
            "1080p60",
            "1080p30",
            "720p30",
            "360p30",
            "audio-only",
        )
        assert get_args(ThermalNoticeCode) == (
            "thermal_ok",
            "thermal_serious_stepped_down",
            "thermal_serious_floor",
            "thermal_critical_video_stopped_audio_kept",
        )
        assert get_args(BackgroundUploadAction) == (
            "upload_next_part",
            "refresh_presign_urls",
            "wait_for_network",
            "wait_for_unmetered_network",
            "complete_multipart",
        )


class TestBackendSelector:
    @pytest.mark.parametrize(
        ("host_family", "expected"),
        [
            (
                "ios",
                NativeCaptureBackendDescriptor(
                    host_family="ios",
                    backend="avfoundation_cmaf",
                    container_format="cmaf_fmp4",
                    fragment_duration_sec=2.0,
                    supports_background_urlsession=True,
                    supports_idle_timer=True,
                    requires_thermal_monitoring=True,
                    required_privacy_keys=(
                        "NSCameraUsageDescription",
                        "NSMicrophoneUsageDescription",
                        "NSPhotoLibraryAddUsageDescription",
                    ),
                ),
            ),
            (
                "macos",
                NativeCaptureBackendDescriptor(
                    host_family="macos",
                    backend="avfoundation_cmaf",
                    container_format="cmaf_fmp4",
                    fragment_duration_sec=2.0,
                    supports_background_urlsession=False,
                    supports_idle_timer=True,
                    requires_thermal_monitoring=True,
                    required_privacy_keys=(
                        "NSCameraUsageDescription",
                        "NSMicrophoneUsageDescription",
                    ),
                ),
            ),
            (
                "windows",
                NativeCaptureBackendDescriptor(
                    host_family="windows",
                    backend="media_foundation_sink",
                    container_format="cmaf_fmp4",
                    fragment_duration_sec=2.0,
                    supports_background_urlsession=False,
                    supports_idle_timer=True,
                    requires_thermal_monitoring=False,
                    required_privacy_keys=(),
                ),
            ),
            (
                "linux",
                NativeCaptureBackendDescriptor(
                    host_family="linux",
                    backend="ffmpeg_v4l2",
                    container_format="cmaf_fmp4",
                    fragment_duration_sec=2.0,
                    supports_background_urlsession=False,
                    supports_idle_timer=False,
                    requires_thermal_monitoring=False,
                    required_privacy_keys=(),
                ),
            ),
        ],
    )
    def test_select_native_capture_backend_returns_exact_descriptor(
        self, host_family: NativeHostFamily, expected: NativeCaptureBackendDescriptor
    ) -> None:
        desc = select_native_capture_backend(host_family)
        assert desc == expected
        payload = desc.to_dict()
        assert payload["host_family"] == host_family
        assert payload["backend"] == expected.backend
        assert payload["required_privacy_keys"] == list(expected.required_privacy_keys)
        assert json.loads(json.dumps(payload)) == payload

    @pytest.mark.parametrize(
        "bad_host",
        ["android", "IOS", "ios ", "ios\n", "", None, 123, True, ["ios"], {"host": "ios"}, set()],
    )
    def test_select_native_capture_backend_rejects_invalid_and_unhashable(
        self, bad_host: Any
    ) -> None:
        with pytest.raises(CodedValueError) as exc_info:
            select_native_capture_backend(bad_host)
        assert exc_info.value.code == "invalid_arguments"


class TestThermalPolicy:
    @pytest.mark.parametrize("state", ["nominal", "fair"])
    @pytest.mark.parametrize(
        "rung", ["4k30", "1080p60", "1080p30", "720p30", "360p30", "audio-only"]
    )
    @pytest.mark.parametrize("audio_active", [True, False])
    def test_nominal_and_fair_preserve_rung(
        self,
        state: ThermalState,
        rung: NativeCaptureRung,
        audio_active: bool,
    ) -> None:
        decision = evaluate_thermal_policy(
            current_rung=rung, thermal_state=state, audio_active=audio_active
        )
        assert isinstance(decision, ThermalPolicyDecision)
        assert decision.current_rung == rung
        assert decision.target_rung == rung
        assert decision.thermal_state == state
        assert decision.stop_video is (rung == "audio-only")
        assert decision.keep_audio is audio_active
        assert decision.flush_fragment_now is False
        assert decision.flush_durable_before_stop is False
        assert decision.notice_code == "thermal_ok"
        assert decision.user_message
        assert decision.to_dict()["notice_code"] == "thermal_ok"

    @pytest.mark.parametrize(
        ("current_rung", "target_rung", "stepped"),
        [
            ("4k30", "1080p30", True),
            ("1080p60", "1080p30", True),
            ("1080p30", "720p30", True),
            ("720p30", "360p30", True),
            ("360p30", "360p30", False),
            ("audio-only", "audio-only", False),
        ],
    )
    @pytest.mark.parametrize("audio_active", [True, False])
    def test_serious_steps_down_monotonically_to_floor(
        self,
        current_rung: NativeCaptureRung,
        target_rung: NativeCaptureRung,
        stepped: bool,
        audio_active: bool,
    ) -> None:
        decision = evaluate_thermal_policy(
            current_rung=current_rung, thermal_state="serious", audio_active=audio_active
        )
        assert decision.current_rung == current_rung
        assert decision.target_rung == target_rung
        assert decision.thermal_state == "serious"
        assert decision.stop_video is (target_rung == "audio-only")
        assert decision.keep_audio is audio_active
        assert decision.flush_fragment_now is stepped
        assert decision.flush_durable_before_stop is False
        expected_notice: ThermalNoticeCode = (
            "thermal_serious_stepped_down" if stepped else "thermal_serious_floor"
        )
        assert decision.notice_code == expected_notice
        assert decision.to_dict()["target_rung"] == target_rung

    @pytest.mark.parametrize(
        "rung", ["4k30", "1080p60", "1080p30", "720p30", "360p30", "audio-only"]
    )
    @pytest.mark.parametrize("audio_active", [True, False])
    def test_critical_always_stops_video_flushes_and_keeps_audio(
        self, rung: NativeCaptureRung, audio_active: bool
    ) -> None:
        decision = evaluate_thermal_policy(
            current_rung=rung, thermal_state="critical", audio_active=audio_active
        )
        assert decision.current_rung == rung
        assert decision.target_rung == "audio-only"
        assert decision.thermal_state == "critical"
        assert decision.stop_video is True
        assert decision.keep_audio is True
        assert decision.flush_fragment_now is True
        assert decision.flush_durable_before_stop is True
        assert decision.notice_code == "thermal_critical_video_stopped_audio_kept"
        assert "audio" in decision.user_message.lower()
        assert decision.to_dict()["flush_durable_before_stop"] is True

    @pytest.mark.parametrize(
        "bad_rung", ["8k30", "4K30", "4k30 ", "", None, 1080, True, ["4k30"], {}]
    )
    def test_rejects_invalid_rung(self, bad_rung: Any) -> None:
        with pytest.raises(CodedValueError) as exc_info:
            evaluate_thermal_policy(current_rung=bad_rung, thermal_state="nominal")
        assert exc_info.value.code == "invalid_arguments"

    @pytest.mark.parametrize("bad_state", ["hot", "CRITICAL", "", None, 1, True, ["critical"], {}])
    def test_rejects_invalid_thermal_state(self, bad_state: Any) -> None:
        with pytest.raises(CodedValueError) as exc_info:
            evaluate_thermal_policy(current_rung="1080p30", thermal_state=bad_state)
        assert exc_info.value.code == "invalid_arguments"

    @pytest.mark.parametrize("bad_audio", [1, 0, "true", None, []])
    def test_rejects_non_bool_audio_active(self, bad_audio: Any) -> None:
        with pytest.raises(CodedValueError) as exc_info:
            evaluate_thermal_policy(
                current_rung="1080p30", thermal_state="nominal", audio_active=bad_audio
            )
        assert exc_info.value.code == "invalid_arguments"


class TestIdleTimerPolicy:
    @pytest.mark.parametrize(
        ("video", "audio", "finalizing"),
        [
            (True, False, False),
            (False, True, False),
            (False, False, True),
            (True, True, True),
        ],
    )
    @pytest.mark.parametrize("state", ["nominal", "fair", "serious"])
    def test_disables_idle_timer_when_foreground_active_and_non_critical(
        self, video: bool, audio: bool, finalizing: bool, state: ThermalState
    ) -> None:
        decision = evaluate_idle_timer_policy(
            app_in_foreground=True,
            is_capturing_video=video,
            is_capturing_audio=audio,
            is_finalizing_flush=finalizing,
            thermal_state=state,
        )
        assert decision == IdleTimerDecision(disable_idle_timer=True, reason="active_capture")
        assert decision.to_dict() == {"disable_idle_timer": True, "reason": "active_capture"}

    def test_backgrounded_keeps_idle_timer_enabled(self) -> None:
        decision = evaluate_idle_timer_policy(
            app_in_foreground=False,
            is_capturing_video=True,
            is_capturing_audio=True,
            is_finalizing_flush=True,
            thermal_state="nominal",
        )
        assert decision == IdleTimerDecision(disable_idle_timer=False, reason="backgrounded")

    def test_thermal_critical_re_enables_idle_timer(self) -> None:
        decision = evaluate_idle_timer_policy(
            app_in_foreground=True,
            is_capturing_video=True,
            is_capturing_audio=True,
            is_finalizing_flush=True,
            thermal_state="critical",
        )
        assert decision == IdleTimerDecision(disable_idle_timer=False, reason="thermal_critical")

    def test_foreground_idle_keeps_idle_timer_enabled(self) -> None:
        decision = evaluate_idle_timer_policy(
            app_in_foreground=True,
            is_capturing_video=False,
            is_capturing_audio=False,
            is_finalizing_flush=False,
            thermal_state="nominal",
        )
        assert decision == IdleTimerDecision(disable_idle_timer=False, reason="idle")

    @pytest.mark.parametrize(
        "kwargs",
        [
            {"app_in_foreground": 1, "is_capturing_video": True, "is_capturing_audio": True},
            {"app_in_foreground": True, "is_capturing_video": "yes", "is_capturing_audio": True},
            {"app_in_foreground": True, "is_capturing_video": True, "is_capturing_audio": None},
            {
                "app_in_foreground": True,
                "is_capturing_video": True,
                "is_capturing_audio": True,
                "is_finalizing_flush": 0,
            },
            {
                "app_in_foreground": True,
                "is_capturing_video": True,
                "is_capturing_audio": True,
                "thermal_state": ["nominal"],
            },
        ],
    )
    def test_rejects_invalid_arguments(self, kwargs: dict[str, Any]) -> None:
        with pytest.raises(CodedValueError) as exc_info:
            evaluate_idle_timer_policy(**kwargs)
        assert exc_info.value.code == "invalid_arguments"


class TestBackgroundUploadPlanner:
    def test_complete_multipart_when_no_parts_remain_and_online(self) -> None:
        step = plan_background_upload_step(
            remaining_part_numbers=[],
            presigned_at_sec=100.0,
            now_sec=10000.0,
            app_suspended=True,
            network_available=True,
        )
        assert step == BackgroundUploadStep(
            action="complete_multipart",
            next_part_number=None,
            remaining_parts=0,
            presign_remaining_sec=0.0,
            continue_while_suspended=True,
            reason="all_parts_uploaded",
        )
        assert step.to_dict()["action"] == "complete_multipart"

        offline_done = plan_background_upload_step(
            remaining_part_numbers=[],
            presigned_at_sec=100.0,
            now_sec=200.0,
            app_suspended=True,
            network_available=False,
        )
        assert offline_done.action == "wait_for_network"
        assert offline_done.next_part_number is None
        assert offline_done.remaining_parts == 0

    def test_wait_for_network_before_cellular_or_refresh(self) -> None:
        step = plan_background_upload_step(
            remaining_part_numbers=[5, 2, 8],
            presigned_at_sec=0.0,
            now_sec=7100.0,
            network_available=False,
            allows_cellular=False,
            is_cellular=True,
        )
        assert step == BackgroundUploadStep(
            action="wait_for_network",
            next_part_number=2,
            remaining_parts=3,
            presign_remaining_sec=100.0,
            continue_while_suspended=True,
            reason="network_unavailable",
        )

    def test_wait_for_unmetered_network_when_cellular_disallowed(self) -> None:
        step = plan_background_upload_step(
            remaining_part_numbers=(4, 1),
            presigned_at_sec=10.0,
            now_sec=7000.0,
            allows_cellular=False,
            is_cellular=True,
        )
        assert step == BackgroundUploadStep(
            action="wait_for_unmetered_network",
            next_part_number=1,
            remaining_parts=2,
            presign_remaining_sec=210.0,
            continue_while_suspended=True,
            reason="cellular_disallowed",
        )

    def test_refresh_presign_urls_at_lead_boundary_and_expiry(self) -> None:
        before_lead = plan_background_upload_step(
            remaining_part_numbers=[3, 7],
            presigned_at_sec=1000.0,
            now_sec=7299.0,
        )
        assert before_lead.action == "upload_next_part"
        assert before_lead.presign_remaining_sec == pytest.approx(901.0)
        assert before_lead.reason == "ready"

        at_lead = plan_background_upload_step(
            remaining_part_numbers=[3, 7],
            presigned_at_sec=1000.0,
            now_sec=7300.0,
            app_suspended=True,
        )
        assert at_lead == BackgroundUploadStep(
            action="refresh_presign_urls",
            next_part_number=3,
            remaining_parts=2,
            presign_remaining_sec=900.0,
            continue_while_suspended=True,
            reason="presign_refresh_window",
        )

        expired = plan_background_upload_step(
            remaining_part_numbers=[3, 7],
            presigned_at_sec=1000.0,
            now_sec=8500.0,
        )
        assert expired == BackgroundUploadStep(
            action="refresh_presign_urls",
            next_part_number=3,
            remaining_parts=2,
            presign_remaining_sec=0.0,
            continue_while_suspended=True,
            reason="presign_expired",
        )

    def test_upload_next_part_continues_while_suspended_and_low_power(self) -> None:
        suspended = plan_background_upload_step(
            remaining_part_numbers=[9, 2, 5],
            presigned_at_sec=0.0,
            now_sec=100.0,
            app_suspended=True,
            low_power_mode=True,
            allows_cellular=True,
            is_cellular=True,
        )
        assert suspended == BackgroundUploadStep(
            action="upload_next_part",
            next_part_number=2,
            remaining_parts=3,
            presign_remaining_sec=7100.0,
            continue_while_suspended=True,
            reason="suspended_background_upload",
        )

        low_power = plan_background_upload_step(
            remaining_part_numbers=[MAX_MULTIPART_PARTS],
            presigned_at_sec=0.0,
            now_sec=100.0,
            app_suspended=False,
            low_power_mode=True,
        )
        assert low_power.action == "upload_next_part"
        assert low_power.next_part_number == MAX_MULTIPART_PARTS
        assert low_power.reason == "low_power_upload"

    @pytest.mark.parametrize(
        "overrides",
        [
            {"remaining_part_numbers": "123"},
            {"remaining_part_numbers": b"12"},
            {"remaining_part_numbers": {1, 2}},
            {"remaining_part_numbers": None},
            {"remaining_part_numbers": [True]},
            {"remaining_part_numbers": [0]},
            {"remaining_part_numbers": [MAX_MULTIPART_PARTS + 1]},
            {"remaining_part_numbers": [2, 2]},
            {"presigned_at_sec": True},
            {"presigned_at_sec": -0.1},
            {"presigned_at_sec": math.nan},
            {"presigned_at_sec": math.inf},
            {"presigned_at_sec": 10**400},
            {"now_sec": False},
            {"now_sec": -1.0},
            {"now_sec": math.nan},
            {"now_sec": math.inf},
            {"presigned_at_sec": 50.0, "now_sec": 49.9},
            {"presign_ttl_sec": False},
            {"presign_ttl_sec": 0},
            {"presign_ttl_sec": 10**400},
            {"presigned_at_sec": 1.7e308, "now_sec": 1.7e308, "presign_ttl_sec": 10**308},
            {"refresh_lead_sec": True},
            {"refresh_lead_sec": -1},
            {"presign_ttl_sec": 900, "refresh_lead_sec": 900},
            {"presign_ttl_sec": 900, "refresh_lead_sec": 901},
            {"app_suspended": 1},
            {"network_available": "yes"},
            {"low_power_mode": 0},
            {"allows_cellular": None},
            {"is_cellular": []},
        ],
    )
    def test_rejects_malformed_inputs(self, overrides: dict[str, Any]) -> None:
        params: dict[str, Any] = {
            "remaining_part_numbers": [1],
            "presigned_at_sec": 0.0,
            "now_sec": 10.0,
        }
        params.update(overrides)
        with pytest.raises(CodedValueError) as exc_info:
            plan_background_upload_step(**params)
        assert exc_info.value.code == "invalid_arguments"


class TestIosPrivacyContractValidator:
    def test_accepts_valid_xcprivacy_and_contract_formats(self) -> None:
        xc_res = validate_ios_privacy_contract(
            MappingProxyType(_valid_info_plist()),
            MappingProxyType(_valid_xcprivacy_manifest()),
        )
        assert xc_res == IosPrivacyValidationResult(
            valid=True,
            missing_keys=(),
            invalid_keys=(),
            missing_categories=(),
            invalid_categories=(),
            issues=(),
        )
        assert xc_res.to_dict() == {
            "valid": True,
            "missing_keys": [],
            "invalid_keys": [],
            "missing_categories": [],
            "invalid_categories": [],
            "issues": [],
        }

        contract_res = validate_ios_privacy_contract(
            _valid_info_plist(), _valid_contract_manifest()
        )
        assert contract_res.valid is True

    def test_validates_against_repo_contract_and_whisper_xcprivacy(self) -> None:
        contract_data = json.loads(
            (_REPO_ROOT / "contracts" / "ios-privacy.json").read_text(encoding="utf-8")
        )
        contract_res = validate_ios_privacy_contract(_valid_info_plist(), contract_data)
        assert contract_res.valid is True

        xcprivacy_path = (
            _REPO_ROOT
            / "gui"
            / "desktop"
            / "src-tauri"
            / "ios"
            / "whisper"
            / "PrivacyInfo.xcprivacy"
        )
        xc_data = plistlib.loads(xcprivacy_path.read_bytes())
        full_res = validate_ios_privacy_contract(_valid_info_plist(), xc_data)
        assert full_res.valid is False
        assert full_res.missing_categories == ("NSPrivacyAccessedAPICategoryDiskSpace",)

        whisper_res = validate_ios_privacy_contract(
            _valid_info_plist(),
            xc_data,
            required_categories=(
                "NSPrivacyAccessedAPICategoryFileTimestamp",
                "NSPrivacyAccessedAPICategorySystemBootTime",
            ),
        )
        assert whisper_res.valid is True

    def test_accepts_custom_unknown_category_with_valid_reason_format(self) -> None:
        manifest = {
            "categories": {
                "NSPrivacyAccessedAPICategoryFutureAPI": {"reasons": ["A1B2.1"]},
            }
        }
        res = validate_ios_privacy_contract(
            {"NSCameraUsageDescription": "Camera access for recording."},
            manifest,
            required_info_keys=("NSCameraUsageDescription",),
            required_categories=("NSPrivacyAccessedAPICategoryFutureAPI",),
        )
        assert res.valid is True

    def test_flags_missing_and_invalid_info_plist_keys(self) -> None:
        info: dict[str, Any] = {
            "NSCameraUsageDescription": "   ",
            "NSMicrophoneUsageDescription": 42,
            "CustomCtrl": "Camera\x00usage",
            "CustomDel": "Camera\x7fusage",
            "CustomC1": "Camera\x85usage",
            "CustomTodo": "TODO write camera copy",
            "CustomPlaceholder": "This is a placeholder description",
            "CustomLorem": "Lorem ipsum dolor sit amet",
            "CustomTbd": "tbd before release",
            "CustomFixme": "FIXME update copy",
            "CustomXxx": "xxx camera usage",
        }
        res = validate_ios_privacy_contract(
            info,
            _valid_contract_manifest(),
            required_info_keys=(
                "NSPhotoLibraryAddUsageDescription",
                "NSCameraUsageDescription",
                "NSMicrophoneUsageDescription",
                "CustomCtrl",
                "CustomDel",
                "CustomC1",
                "CustomTodo",
                "CustomPlaceholder",
                "CustomLorem",
                "CustomTbd",
                "CustomFixme",
                "CustomXxx",
            ),
        )
        assert res.valid is False
        assert res.missing_keys == ("NSPhotoLibraryAddUsageDescription",)
        assert res.invalid_keys == (
            "NSCameraUsageDescription",
            "NSMicrophoneUsageDescription",
            "CustomCtrl",
            "CustomDel",
            "CustomC1",
            "CustomTodo",
            "CustomPlaceholder",
            "CustomLorem",
            "CustomTbd",
            "CustomFixme",
            "CustomXxx",
        )
        assert len(res.issues) == 12

    @pytest.mark.parametrize("tracking_value", [True, "false", 0, None, []])
    def test_rejects_true_or_non_bool_privacy_tracking(self, tracking_value: Any) -> None:
        manifest = {**_valid_xcprivacy_manifest(), "NSPrivacyTracking": tracking_value}
        res = validate_ios_privacy_contract(_valid_info_plist(), manifest)
        assert res.valid is False
        assert any("NSPrivacyTracking" in issue for issue in res.issues)

    def test_flags_malformed_privacy_manifest_structures_and_reasons(self) -> None:
        bad_categories_manifest: dict[str, Any] = {
            "categories": "not-a-mapping",
            "NSPrivacyAccessedAPITypes": "not-a-sequence",
        }
        res_struct = validate_ios_privacy_contract(_valid_info_plist(), bad_categories_manifest)
        assert res_struct.valid is False
        assert res_struct.missing_categories == IOS_REQUIRED_PRIVACY_CATEGORIES
        assert any("'categories'" in issue for issue in res_struct.issues)
        assert any("'NSPrivacyAccessedAPITypes'" in issue for issue in res_struct.issues)

        bad_entries_manifest: dict[str, Any] = {
            "categories": {
                123: {"reasons": ["C617.1"]},
                "NSPrivacyAccessedAPICategoryFileTimestamp": "missing-mapping",
                "NSPrivacyAccessedAPICategorySystemBootTime": {"reasons": []},
            },
            "NSPrivacyAccessedAPITypes": [
                "not-a-mapping",
                {"NSPrivacyAccessedAPIType": ["unhashable"], "NSPrivacyAccessedAPITypeReasons": []},
                {
                    "NSPrivacyAccessedAPIType": "NSPrivacyAccessedAPICategorySystemBootTime",
                    "NSPrivacyAccessedAPITypeReasons": ["35F9.1"],
                },
                {
                    "NSPrivacyAccessedAPIType": "NSPrivacyAccessedAPICategoryDiskSpace",
                    "NSPrivacyAccessedAPITypeReasons": [
                        123,
                        "85F4.1\n",
                        "85F4.1\x80",
                        "bad-code",
                        "85F4.\u0661",
                        "FFFF.1",
                    ],
                },
            ],
        }
        res_entries = validate_ios_privacy_contract(_valid_info_plist(), bad_entries_manifest)
        assert res_entries.valid is False
        assert res_entries.missing_categories == ()
        assert res_entries.invalid_categories == IOS_REQUIRED_PRIVACY_CATEGORIES
        assert any("duplicate privacy category" in issue for issue in res_entries.issues)
        assert any("control characters" in issue for issue in res_entries.issues)
        assert any("invalid format" in issue for issue in res_entries.issues)
        assert any("unrecognized" in issue for issue in res_entries.issues)

    def test_duplicate_valid_category_in_xcprivacy_marks_invalid(self) -> None:
        manifest = {
            "NSPrivacyTracking": False,
            "NSPrivacyAccessedAPITypes": [
                {
                    "NSPrivacyAccessedAPIType": "NSPrivacyAccessedAPICategoryFileTimestamp",
                    "NSPrivacyAccessedAPITypeReasons": ["C617.1"],
                },
                {
                    "NSPrivacyAccessedAPIType": "NSPrivacyAccessedAPICategoryFileTimestamp",
                    "NSPrivacyAccessedAPITypeReasons": ["3B52.1"],
                },
            ],
        }
        res = validate_ios_privacy_contract(
            _valid_info_plist(),
            manifest,
            required_categories=("NSPrivacyAccessedAPICategoryFileTimestamp",),
        )
        assert res.valid is False
        assert res.invalid_categories == ("NSPrivacyAccessedAPICategoryFileTimestamp",)

    @pytest.mark.parametrize(
        ("info_plist", "privacy_manifest", "extra_kwargs"),
        [
            ([], {}, {}),
            ({}, [], {}),
            ({}, {}, {"required_info_keys": []}),
            ({}, {}, {"required_info_keys": "NSCameraUsageDescription"}),
            ({}, {}, {"required_info_keys": b"NSCameraUsageDescription"}),
            ({}, {}, {"required_info_keys": ["NSCameraUsageDescription", ""]}),
            ({}, {}, {"required_info_keys": [" NSCameraUsageDescription"]}),
            ({}, {}, {"required_info_keys": ["NSCamera\x00"]}),
            ({}, {}, {"required_info_keys": [123]}),
            ({}, {}, {"required_info_keys": ["K1", "K1"]}),
            ({}, {}, {"required_categories": ()}),
            ({}, {}, {"required_categories": "NSPrivacyAccessedAPICategoryDiskSpace"}),
            ({}, {}, {"required_categories": ["Cat1", "Cat1"]}),
            ({}, {}, {"required_categories": [["unhashable"]]}),
        ],
    )
    def test_rejects_malformed_top_level_arguments(
        self,
        info_plist: Any,
        privacy_manifest: Any,
        extra_kwargs: dict[str, Any],
    ) -> None:
        with pytest.raises(CodedValueError) as exc_info:
            validate_ios_privacy_contract(info_plist, privacy_manifest, **extra_kwargs)
        assert exc_info.value.code == "invalid_arguments"

    def test_invalid_extra_declared_privacy_category_fails(self) -> None:
        manifest = {
            "NSPrivacyTracking": False,
            "categories": {
                "NSPrivacyAccessedAPICategoryFileTimestamp": {"reasons": ["C617.1"]},
                "NSPrivacyAccessedAPICategorySystemBootTime": {"reasons": ["35F9.1"]},
                "NSPrivacyAccessedAPICategoryDiskSpace": {"reasons": ["E174.1"]},
                "NSPrivacyAccessedAPICategoryUserDefaults": {"reasons": ["BAD"]},
            },
        }
        res = validate_ios_privacy_contract(_valid_info_plist(), manifest)
        assert res.valid is False
        assert res.invalid_categories == ("NSPrivacyAccessedAPICategoryUserDefaults",)

"""Tests for native video capture backend, thermal/idle/upload policy, and iOS privacy service."""

from __future__ import annotations

import json
import os
import plistlib
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from podcast_mcp.models import EpisodeProject, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import video_native_capture as svc
from podcast_mcp.util import host_platform
from podcast_mcp.util.coded_error import CodedValueError


def _open_ws(workspace: Path) -> ProjectWorkspace:
    workspace.mkdir(parents=True, exist_ok=True)
    proj_path = workspace / "podcast.json"
    save_project(EpisodeProject.create("Native Capture Ep", str(workspace)), proj_path)
    return ProjectWorkspace.open(proj_path)


def _valid_info_plist() -> dict[str, Any]:
    return {
        "NSCameraUsageDescription": "ShareCut captures camera video for your podcast recording.",
        "NSMicrophoneUsageDescription": "ShareCut captures your microphone audio in full quality.",
        "NSPhotoLibraryAddUsageDescription": "ShareCut saves your local recording backup safely.",
    }


def _valid_privacy_manifest() -> dict[str, Any]:
    return {
        "NSPrivacyTracking": False,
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


def test_inspect_native_capture_backend_uses_host_platform_and_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(host_platform, "current", lambda: host_platform.IOS)
    ios_res = svc.inspect_native_capture_backend()
    assert ios_res.platform_name == "ios"
    assert ios_res.host_family == "ios"
    assert ios_res.backend == "avfoundation_cmaf"
    assert ios_res.supports_background_urlsession is True
    assert "NSPhotoLibraryAddUsageDescription" in ios_res.required_privacy_keys
    assert ios_res.to_dict()["host_family"] == "ios"

    monkeypatch.setattr(host_platform, "current", lambda: host_platform.MACOS)
    mac_res = svc.inspect_native_capture_backend()
    assert mac_res.host_family == "macos"
    assert mac_res.supports_background_urlsession is False

    # Cross-platform explicit override while host is macOS
    win_override = svc.inspect_native_capture_backend("windows")
    assert win_override.platform_name == "windows"
    assert win_override.backend == "media_foundation_sink"

    monkeypatch.setattr(host_platform, "current", lambda: host_platform.LINUX)
    linux_res = svc.inspect_native_capture_backend()
    assert linux_res.backend == "ffmpeg_v4l2"
    assert linux_res.supports_idle_timer is False

    monkeypatch.setattr(host_platform, "current", lambda: host_platform.GENERIC_POSIX)
    with pytest.raises(CodedValueError) as exc:
        svc.inspect_native_capture_backend()
    assert exc.value.code == "unsupported_platform"

    with pytest.raises(CodedValueError):
        svc.inspect_native_capture_backend("android")  # type: ignore[arg-type]


def test_evaluate_native_capture_session_thermal_idle_and_background_upload() -> None:
    # 1. Nominal active foreground recording with parts remaining -> idle timer locked, upload ready
    nominal = svc.evaluate_native_capture_session(
        svc.NativeCaptureSessionRequest(
            participant_id="host_alice",
            current_rung="4k30",
            thermal_state="nominal",
            audio_active=True,
            app_in_foreground=True,
            is_capturing_video=True,
            remaining_part_numbers=(2, 3),
            presigned_at_sec=100.0,
            now_sec=200.0,
        )
    )
    assert nominal.participant_id == "host_alice"
    assert nominal.audio_protected is True
    assert nominal.video_active is True
    assert nominal.flush_required_now is False
    assert nominal.disable_idle_timer is True
    assert nominal.background_upload.action == "upload_next_part"
    assert nominal.background_upload.next_part_number == 2
    nominal_dict = nominal.to_dict()
    assert isinstance(nominal_dict["thermal"], Mapping)
    assert nominal_dict["disable_idle_timer"] is True

    # 2. Serious thermal -> steps down 4k30 -> 1080p30 while keeping audio + idle lock + presign refresh
    serious = svc.evaluate_native_capture_session(
        svc.NativeCaptureSessionRequest(
            participant_id="guest_bob",
            current_rung="4k30",
            thermal_state="serious",
            audio_active=True,
            app_in_foreground=True,
            is_capturing_video=True,
            remaining_part_numbers=(4,),
            presigned_at_sec=0.0,
            now_sec=6800.0,
        )
    )
    assert serious.thermal.target_rung == "1080p30"
    assert serious.audio_protected is True
    assert serious.video_active is True
    assert serious.flush_required_now is True
    assert serious.disable_idle_timer is True
    assert serious.background_upload.action == "refresh_presign_urls"

    # 3. Critical thermal -> stops video immediately, protects audio, releases idle lock, background suspended upload continues
    critical = svc.evaluate_native_capture_session(
        svc.NativeCaptureSessionRequest(
            participant_id="guest_bob",
            current_rung="1080p30",
            thermal_state="critical",
            audio_active=False,
            app_in_foreground=True,
            is_capturing_video=True,
            remaining_part_numbers=(),
            presigned_at_sec=0.0,
            now_sec=100.0,
        )
    )
    assert critical.thermal.target_rung == "audio-only"
    assert critical.thermal.stop_video is True
    assert critical.audio_protected is True
    assert critical.video_active is False
    assert critical.flush_required_now is True
    assert critical.disable_idle_timer is False
    assert critical.idle_timer.reason == "thermal_critical"
    assert critical.background_upload.action == "complete_multipart"

    # 4. Invalid inputs fail closed
    for bad_fn in (
        lambda: svc.evaluate_native_capture_session("bad"),  # type: ignore[arg-type]
        lambda: svc.evaluate_native_capture_session(
            svc.NativeCaptureSessionRequest(participant_id=123, current_rung="1080p30")  # type: ignore[arg-type]
        ),
        lambda: svc.evaluate_native_capture_session(
            svc.NativeCaptureSessionRequest(participant_id="  ", current_rung="1080p30")
        ),
        lambda: svc.evaluate_native_capture_session(
            svc.NativeCaptureSessionRequest(participant_id="host/alice", current_rung="1080p30")
        ),
        lambda: svc.evaluate_native_capture_session(
            svc.NativeCaptureSessionRequest(participant_id="host\x00alice", current_rung="1080p30")
        ),
        lambda: svc.evaluate_native_capture_session(
            svc.NativeCaptureSessionRequest(
                participant_id="p1",
                current_rung="1080p30",
                is_capturing_video="yes",  # type: ignore[arg-type]
            )
        ),
        lambda: svc.evaluate_native_capture_session(
            svc.NativeCaptureSessionRequest(
                participant_id="p1",
                current_rung="1080p30",
                is_finalizing_flush="no",  # type: ignore[arg-type]
            )
        ),
    ):
        with pytest.raises(CodedValueError):
            bad_fn()


def test_audit_ios_privacy_manifest_plist_json_and_mappings(tmp_path: Path) -> None:
    ws = _open_ws(tmp_path / "ep_ios")
    root = ws.path.parent
    ios_dir = root / "config" / "ios"
    ios_dir.mkdir(parents=True, exist_ok=True)

    info_plist_file = ios_dir / "Info.plist"
    info_plist_file.write_bytes(plistlib.dumps(_valid_info_plist()))
    xcprivacy_file = ios_dir / "PrivacyInfo.xcprivacy"
    xcprivacy_file.write_bytes(plistlib.dumps(_valid_privacy_manifest()))

    # 1. Plist + .xcprivacy valid files
    ok_plist = svc.audit_ios_privacy_manifest(
        ws,
        info_plist_path="config/ios/Info.plist",
        privacy_manifest_path="config/ios/PrivacyInfo.xcprivacy",
    )
    assert ok_plist.valid is True
    assert ok_plist.info_plist_relpath == "config/ios/Info.plist"
    assert ok_plist.privacy_manifest_relpath == "config/ios/PrivacyInfo.xcprivacy"
    assert ok_plist.issues == ()
    assert str(root) not in str(ok_plist.to_dict())

    # 2. JSON files + custom spec override
    info_json = ios_dir / "info.json"
    info_json.write_text(json.dumps({"NSCameraUsageDescription": "Camera permission desc."}))
    priv_json = ios_dir / "privacy.json"
    priv_json.write_text(
        json.dumps(
            {
                "NSPrivacyTracking": False,
                "categories": {"NSPrivacyAccessedAPICategoryDiskSpace": {"reasons": ["85F4.1"]}},
            }
        )
    )
    ok_json = svc.audit_ios_privacy_manifest(
        ws,
        info_plist_path=info_json,
        privacy_manifest_path=priv_json,
        spec=svc.IosPrivacyAuditSpec(
            required_info_keys=("NSCameraUsageDescription",),
            required_categories=("NSPrivacyAccessedAPICategoryDiskSpace",),
        ),
    )
    assert ok_json.valid is True
    assert ok_json.info_plist_relpath == "config/ios/info.json"

    # 3. Direct in-memory mappings with invalid/placeholder declaration
    bad_info = {**_valid_info_plist(), "NSCameraUsageDescription": "TODO add text"}
    bad_audit = svc.audit_ios_privacy_manifest(
        ws, info_plist=bad_info, privacy_manifest=_valid_privacy_manifest()
    )
    assert bad_audit.valid is False
    assert bad_audit.info_plist_relpath is None
    assert "NSCameraUsageDescription" in bad_audit.invalid_keys


def test_audit_ios_privacy_manifest_containment_and_parse_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _open_ws(tmp_path / "ep_sec")
    root = ws.path.parent
    outside = tmp_path / "outside.plist"
    outside.write_bytes(plistlib.dumps(_valid_info_plist()))

    sym = root / "config_link"
    os.symlink(tmp_path, sym)

    bad_plist = root / "bad.plist"
    bad_plist.write_bytes(b"not-xml-plist")
    bad_json = root / "bad.json"
    bad_json.write_text("{not valid json")
    list_json = root / "list.json"
    list_json.write_text("[1, 2, 3]")
    bad_ext = root / "bad.txt"
    bad_ext.write_text("hello")

    # Path containment rejections
    for bad_path in (
        "../outside.plist",
        str(outside),
        "config_link/outside.plist",
        "file:Info.plist",
        "https://example.com/Info.plist",
    ):
        with pytest.raises(CodedValueError) as exc:
            svc.audit_ios_privacy_manifest(
                ws, info_plist_path=bad_path, privacy_manifest=_valid_privacy_manifest()
            )
        assert exc.value.code == "invalid_path"
        assert str(tmp_path) not in str(exc.value)

    # Absent file -> missing_media
    with pytest.raises(CodedValueError) as absent_exc:
        svc.audit_ios_privacy_manifest(
            ws, info_plist_path="missing/Info.plist", privacy_manifest=_valid_privacy_manifest()
        )
    assert absent_exc.value.code == "missing_media"

    # Oversized manifest rejected before read_bytes(), plus plist IndexError/AttributeError handling
    big_json = root / "oversized.json"
    big_json.write_bytes(b"{" + b" " * (svc._MAX_PRIVACY_MANIFEST_BYTES + 1) + b"}")
    monkeypatch.setattr(
        Path,
        "read_bytes",
        lambda self: (_ for _ in ()).throw(AssertionError("should not read oversized file")),
    )
    with pytest.raises(CodedValueError) as big_exc:
        svc.audit_ios_privacy_manifest(
            ws, info_plist_path=big_json, privacy_manifest=_valid_privacy_manifest()
        )
    assert big_exc.value.code == "invalid_arguments"
    monkeypatch.undo()

    for exc_type in (IndexError, AttributeError):
        monkeypatch.setattr(
            plistlib, "loads", lambda _b, et=exc_type: (_ for _ in ()).throw(et("x"))
        )
        plist_sample = root / "sample.plist"
        plist_sample.write_bytes(plistlib.dumps(_valid_info_plist()))
        with pytest.raises(CodedValueError) as plist_exc:
            svc.audit_ios_privacy_manifest(
                ws, info_plist_path=plist_sample, privacy_manifest=_valid_privacy_manifest()
            )
        assert plist_exc.value.code == "invalid_arguments"
    monkeypatch.undo()

    # Path-like and control-char category / key identifiers fail closed without echoing paths
    host_cat = str(tmp_path / "secret")
    host_reason = str(tmp_path / "private.txt")
    for bad_audit_fn in (
        lambda: svc.audit_ios_privacy_manifest(
            ws,
            info_plist=_valid_info_plist(),
            privacy_manifest={
                "NSPrivacyTracking": False,
                "categories": {host_cat: {"reasons": ["C617.1"]}},
            },
        ),
        lambda: svc.audit_ios_privacy_manifest(
            ws,
            info_plist=_valid_info_plist(),
            privacy_manifest={
                "NSPrivacyTracking": False,
                "NSPrivacyAccessedAPITypes": [
                    {
                        "NSPrivacyAccessedAPIType": "bad\x07cat",
                        "NSPrivacyAccessedAPITypeReasons": ["C617.1"],
                    }
                ],
            },
        ),
        lambda: svc.audit_ios_privacy_manifest(
            ws,
            info_plist=_valid_info_plist(),
            privacy_manifest=_valid_privacy_manifest(),
            spec=svc.IosPrivacyAuditSpec(required_info_keys=("../evil",)),
        ),
        lambda: svc.audit_ios_privacy_manifest(
            ws,
            info_plist=_valid_info_plist(),
            privacy_manifest=_valid_privacy_manifest(),
            spec=svc.IosPrivacyAuditSpec(required_categories=("NS/Bad",)),
        ),
    ):
        with pytest.raises(CodedValueError) as id_exc:
            bad_audit_fn()
        assert id_exc.value.code == "invalid_arguments"
        assert str(tmp_path) not in str(id_exc.value)

    # Non-string / non-mapping manifest shapes & non-sequence spec fall cleanly into engine validation
    odd_audit = svc.audit_ios_privacy_manifest(
        ws,
        info_plist=_valid_info_plist(),
        privacy_manifest={
            "NSPrivacyTracking": False,
            "categories": {123: {"reasons": ["C617.1"]}},
            "NSPrivacyAccessedAPITypes": [
                "not-a-mapping",
                {"NSPrivacyAccessedAPIType": 123, "NSPrivacyAccessedAPITypeReasons": ["C617.1"]},
            ],
        },
    )
    assert odd_audit.valid is False
    for bad_spec_arg in (
        svc.IosPrivacyAuditSpec(required_info_keys="NSCameraUsageDescription"),
        svc.IosPrivacyAuditSpec(required_categories="NSPrivacyAccessedAPICategoryDiskSpace"),
    ):
        with pytest.raises(CodedValueError):
            svc.audit_ios_privacy_manifest(
                ws,
                info_plist=_valid_info_plist(),
                privacy_manifest=_valid_privacy_manifest(),
                spec=bad_spec_arg,
            )

    # Direct test covering "Audit issue withheld" when engine issue text matches host-path heuristics
    leaking_manifest = {
        "NSPrivacyTracking": False,
        "NSPrivacyAccessedAPITypes": [
            {
                "NSPrivacyAccessedAPIType": "NSPrivacyAccessedAPICategoryFileTimestamp",
                "NSPrivacyAccessedAPITypeReasons": [host_reason],
            },
            *_valid_privacy_manifest()["NSPrivacyAccessedAPITypes"][1:],
        ],
    }
    redacted_audit = svc.audit_ios_privacy_manifest(
        ws, info_plist=_valid_info_plist(), privacy_manifest=leaking_manifest
    )
    assert redacted_audit.valid is False
    assert "Audit issue withheld" in redacted_audit.issues
    assert all(str(tmp_path) not in item for item in redacted_audit.issues)

    # Malformed / non-mapping / wrong extension / conflicting args
    for bad_fn in (
        lambda: svc.audit_ios_privacy_manifest(
            ws, info_plist_path=bad_plist, privacy_manifest=_valid_privacy_manifest()
        ),
        lambda: svc.audit_ios_privacy_manifest(
            ws, info_plist_path=bad_json, privacy_manifest=_valid_privacy_manifest()
        ),
        lambda: svc.audit_ios_privacy_manifest(
            ws, info_plist_path=list_json, privacy_manifest=_valid_privacy_manifest()
        ),
        lambda: svc.audit_ios_privacy_manifest(
            ws, info_plist_path=bad_ext, privacy_manifest=_valid_privacy_manifest()
        ),
        lambda: svc.audit_ios_privacy_manifest(
            ws,
            info_plist_path="bad.json",
            info_plist=_valid_info_plist(),
            privacy_manifest=_valid_privacy_manifest(),
        ),
        lambda: svc.audit_ios_privacy_manifest(ws, privacy_manifest=_valid_privacy_manifest()),
        lambda: svc.audit_ios_privacy_manifest(
            ws,
            info_plist="bad",  # type: ignore[arg-type]
            privacy_manifest=_valid_privacy_manifest(),
        ),
        lambda: svc.audit_ios_privacy_manifest(
            "bad",  # type: ignore[arg-type]
            info_plist=_valid_info_plist(),
            privacy_manifest=_valid_privacy_manifest(),
        ),
        lambda: svc.audit_ios_privacy_manifest(
            ws,
            info_plist=_valid_info_plist(),
            privacy_manifest=_valid_privacy_manifest(),
            spec="bad",  # type: ignore[arg-type]
        ),
    ):
        with pytest.raises(CodedValueError):
            bad_fn()

"""Host HTTP route tests for native capture backend, thermal/idle policy, and iOS privacy audit (VID-15)."""

from __future__ import annotations

import json
import plistlib
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.routes import video_native_capture as vnc_routes
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import EpisodeProject, save_project
from podcast_mcp.util import host_platform
from podcast_mcp.util.coded_error import CodedValueError

_VALID_INFO_PLIST: dict[str, Any] = {
    "NSCameraUsageDescription": "ShareCut captures camera video for your podcast recording.",
    "NSMicrophoneUsageDescription": "ShareCut captures your microphone audio in full quality.",
    "NSPhotoLibraryAddUsageDescription": "ShareCut saves your local recording backup safely.",
}

_VALID_PRIVACY_MANIFEST: dict[str, Any] = {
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

_SESSION_PAYLOAD: dict[str, Any] = {
    "participant_id": "host_alice",
    "current_rung": "4k30",
    "thermal_state": "nominal",
    "audio_active": True,
    "app_in_foreground": True,
    "is_capturing_video": True,
    "is_finalizing_flush": False,
    "remaining_part_numbers": [2, 3],
    "presigned_at_sec": 100.0,
    "now_sec": 200.0,
}

_PRIVACY_PAYLOAD: dict[str, Any] = {
    "info_plist": _VALID_INFO_PLIST,
    "privacy_manifest": _VALID_PRIVACY_MANIFEST,
}

_ALL_ROUTE_SPECS: tuple[tuple[str, str, dict[str, Any] | None], ...] = (
    ("GET", "/api/video/native-capture/backend", None),
    ("POST", "/api/video/native-capture/session/evaluate", _SESSION_PAYLOAD),
    ("POST", "/api/video/native-capture/ios-privacy/audit", _PRIVACY_PAYLOAD),
)


def _save_project(workspace: Path) -> Path:
    workspace.mkdir(parents=True, exist_ok=True)
    proj = EpisodeProject.create("Native Capture Route Ep", str(workspace))
    proj_path = workspace / "podcast.json"
    save_project(proj, proj_path)
    return proj_path


def _make_client(*, served_project: Path | None) -> TestClient:
    return TestClient(create_app(served_project=served_project))


def test_video_disabled_behavior_on_all_native_capture_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "0")
    proj_path = _save_project(tmp_path / "ep_off")
    client = _make_client(served_project=proj_path)

    get_resp = client.get("/api/video/native-capture/backend")
    assert get_resp.status_code == 200
    assert get_resp.json() == {
        "visible": False,
        "platform_name": "",
        "host_family": None,
        "backend": None,
        "container_format": "",
        "fragment_duration_sec": 0.0,
        "supports_background_urlsession": False,
        "supports_idle_timer": False,
        "requires_thermal_monitoring": False,
        "required_privacy_keys": [],
    }

    for method, url, payload in _ALL_ROUTE_SPECS[1:]:
        resp = client.request(method, url, json=payload)
        assert resp.status_code == 403, (method, url)
        assert resp.headers["X-Sharecut-Error-Code"] == "video_disabled"


def test_native_capture_backend_and_session_evaluate_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    monkeypatch.setattr(host_platform, "current", lambda: host_platform.MACOS)
    proj_path = _save_project(tmp_path / "ep_sess")
    client = _make_client(served_project=proj_path)

    # 1. Default OS + override + path pinning + unsupported platform 400
    mac_resp = client.get("/api/video/native-capture/backend", params={"path": str(proj_path)})
    assert mac_resp.status_code == 200
    mac = mac_resp.json()
    assert mac["visible"] is True
    assert mac["host_family"] == "macos"
    assert mac["backend"] == "avfoundation_cmaf"

    ios_resp = client.get("/api/video/native-capture/backend", params={"host_family": "ios"})
    assert ios_resp.status_code == 200
    assert ios_resp.json()["supports_background_urlsession"] is True

    monkeypatch.setattr(host_platform, "current", lambda: host_platform.GENERIC_POSIX)
    posix_resp = client.get("/api/video/native-capture/backend")
    assert posix_resp.status_code == 400
    assert posix_resp.headers["X-Sharecut-Error-Code"] == "unsupported_platform"
    monkeypatch.setattr(host_platform, "current", lambda: host_platform.MACOS)

    # 2. Session evaluation: critical thermal protects audio while stopping video & flushing
    crit_resp = client.post(
        "/api/video/native-capture/session/evaluate",
        params={"path": str(proj_path)},
        json={
            **_SESSION_PAYLOAD,
            "current_rung": "1080p30",
            "thermal_state": "critical",
            "audio_active": False,
            "remaining_part_numbers": [],
        },
    )
    assert crit_resp.status_code == 200
    crit = crit_resp.json()
    assert crit["audio_protected"] is True
    assert crit["video_active"] is False
    assert crit["flush_required_now"] is True
    assert crit["disable_idle_timer"] is False
    assert crit["thermal"]["target_rung"] == "audio-only"
    assert crit["background_upload"]["action"] == "complete_multipart"

    # 3. Domain 400 + host-path redaction
    bad_domain = client.post(
        "/api/video/native-capture/session/evaluate",
        json={**_SESSION_PAYLOAD, "presigned_at_sec": -1.0},
    )
    assert bad_domain.status_code == 400
    assert bad_domain.headers["X-Sharecut-Error-Code"] == "invalid_arguments"

    monkeypatch.setattr(
        vnc_routes,
        "evaluate_native_capture_session",
        lambda *_a, **_kw: (_ for _ in ()).throw(
            CodedValueError(f"Secret leak at {tmp_path}/capture.json", code="invalid_arguments")
        ),
    )
    redacted = client.post("/api/video/native-capture/session/evaluate", json=_SESSION_PAYLOAD)
    assert redacted.status_code == 400
    assert redacted.headers["X-Sharecut-Error-Code"] == "invalid_arguments"
    assert redacted.json()["detail"] == "Request failed"


def test_ios_privacy_audit_route_files_overrides_and_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    unserved_client = _make_client(served_project=None)
    no_proj = unserved_client.post(
        "/api/video/native-capture/ios-privacy/audit", json=_PRIVACY_PAYLOAD
    )
    assert no_proj.status_code == 400
    assert no_proj.headers["X-Sharecut-Error-Code"] == "no_active_project"

    ws_dir = tmp_path / "ep_ios_route"
    proj_path = _save_project(ws_dir)
    ios_dir = ws_dir / "config" / "ios"
    ios_dir.mkdir(parents=True, exist_ok=True)
    (ios_dir / "Info.plist").write_bytes(plistlib.dumps(_VALID_INFO_PLIST))
    (ios_dir / "PrivacyInfo.xcprivacy").write_bytes(plistlib.dumps(_VALID_PRIVACY_MANIFEST))

    client = _make_client(served_project=proj_path)
    ok_files = client.post(
        "/api/video/native-capture/ios-privacy/audit",
        json={
            "info_plist_path": "config/ios/Info.plist",
            "privacy_manifest_path": "config/ios/PrivacyInfo.xcprivacy",
        },
    )
    assert ok_files.status_code == 200
    body = ok_files.json()
    assert body["valid"] is True
    assert body["info_plist_relpath"] == "config/ios/Info.plist"
    assert body["privacy_manifest_relpath"] == "config/ios/PrivacyInfo.xcprivacy"
    assert str(tmp_path) not in json.dumps(body)

    # Partial spec override: required_info_keys only, keeping default categories
    partial_keys = client.post(
        "/api/video/native-capture/ios-privacy/audit",
        json={**_PRIVACY_PAYLOAD, "required_info_keys": ["NSCameraUsageDescription"]},
    )
    assert partial_keys.status_code == 200
    assert partial_keys.json()["valid"] is True

    # Partial spec override: required_categories only, keeping default info keys
    partial_cats = client.post(
        "/api/video/native-capture/ios-privacy/audit",
        json={
            **_PRIVACY_PAYLOAD,
            "required_categories": ["NSPrivacyAccessedAPICategoryDiskSpace"],
        },
    )
    assert partial_cats.status_code == 200
    assert partial_cats.json()["valid"] is True

    # Missing file -> 404 missing_media; path escape -> 400 invalid_path
    missing_resp = client.post(
        "/api/video/native-capture/ios-privacy/audit",
        json={
            "info_plist_path": "missing/Info.plist",
            "privacy_manifest": _VALID_PRIVACY_MANIFEST,
        },
    )
    assert missing_resp.status_code == 404
    assert missing_resp.headers["X-Sharecut-Error-Code"] == "missing_media"

    escape_resp = client.post(
        "/api/video/native-capture/ios-privacy/audit",
        json={
            "info_plist_path": "../outside.plist",
            "privacy_manifest": _VALID_PRIVACY_MANIFEST,
        },
    )
    assert escape_resp.status_code == 400
    assert escape_resp.headers["X-Sharecut-Error-Code"] == "invalid_path"


@pytest.mark.parametrize(
    ("method", "url", "raw_body"),
    [
        ("GET", "/api/video/native-capture/backend?host_family=android", None),
        (
            "POST",
            "/api/video/native-capture/session/evaluate",
            json.dumps({**_SESSION_PAYLOAD, "extra": 1}),
        ),
        (
            "POST",
            "/api/video/native-capture/session/evaluate",
            json.dumps({**_SESSION_PAYLOAD, "thermal_state": "melting"}),
        ),
        (
            "POST",
            "/api/video/native-capture/session/evaluate",
            json.dumps({**_SESSION_PAYLOAD, "presign_ttl_sec": True}),
        ),
        (
            "POST",
            "/api/video/native-capture/ios-privacy/audit",
            json.dumps({**_PRIVACY_PAYLOAD, "extra": 1}),
        ),
        (
            "POST",
            "/api/video/native-capture/ios-privacy/audit",
            json.dumps({**_PRIVACY_PAYLOAD, "required_info_keys": [123]}),
        ),
    ],
)
def test_hostile_native_capture_payloads_rejected_422(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str, url: str, raw_body: str | None
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    client = _make_client(served_project=_save_project(tmp_path / "ep_422"))
    resp = client.request(
        method,
        url,
        content=raw_body,
        headers={"Content-Type": "application/json"} if raw_body is not None else None,
    )
    assert resp.status_code == 422
    assert resp.headers["X-Sharecut-Error-Code"] == "invalid_request"


def test_host_binding_authz_untrusted_session_and_project_pinning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    monkeypatch.setattr(host_platform, "current", lambda: host_platform.MACOS)
    proj_a = _save_project(tmp_path / "ep_a")
    proj_b = _save_project(tmp_path / "ep_b")
    client = _make_client(served_project=proj_a)

    for method, url, payload in _ALL_ROUTE_SPECS:
        pinned = client.request(method, url, params={"path": str(proj_b)}, json=payload)
        assert pinned.status_code == 403, (method, url)
        assert pinned.headers["X-Sharecut-Error-Code"] == "project_path_not_allowed"

        evil_origin = client.request(
            method, url, json=payload, headers={"Origin": "https://evil.example"}
        )
        assert evil_origin.status_code == 403, (method, url)

        evil_host = client.request(method, url, json=payload, headers={"Host": "evil.example"})
        assert evil_host.status_code == 400, (method, url)

        relayed = client.request(method, url, json=payload, headers={"X-Sharecut-Relayed": "1"})
        assert relayed.status_code == 403, (method, url)
        assert relayed.headers["X-Sharecut-Error-Code"] == "authz_denied"

    monkeypatch.setenv("PODCAST_SESSION_AUTHZ", "strict")
    monkeypatch.setenv("PODCAST_SESSION_TOKEN", "host-secret-token")
    remote_client = TestClient(client.app, client=("203.0.113.10", 50000))

    for method, url, payload in _ALL_ROUTE_SPECS:
        no_tok = remote_client.request(method, url, json=payload)
        assert no_tok.status_code == 403, (method, url)
        assert no_tok.headers["X-Sharecut-Error-Code"] == "authz_denied"

        guest_tok = remote_client.request(
            method, url, json=payload, headers={"X-Podcast-Token": "guest-share-token"}
        )
        assert guest_tok.status_code == 403, (method, url)
        assert guest_tok.headers["X-Sharecut-Error-Code"] == "authz_denied"

        host_tok = remote_client.request(
            method, url, json=payload, headers={"X-Podcast-Token": "host-secret-token"}
        )
        assert host_tok.status_code == 200, (method, url)

    untrusted_platform = type(
        "_Untrusted",
        (),
        {"loopback_is_trusted": False, "kernel": host_platform.current().kernel},
    )()
    monkeypatch.setattr(host_platform, "current", lambda: untrusted_platform)
    untrusted_client = _make_client(served_project=proj_a)
    for method, url, payload in _ALL_ROUTE_SPECS:
        no_cookie = untrusted_client.request(method, url, json=payload)
        assert no_cookie.status_code == 403, (method, url)
        assert no_cookie.headers["X-Sharecut-Error-Code"] == "authz_denied"

"""Host HTTP route tests for video multipart upload plan and bucket evaluation routes (VID-05)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.routes import video_multipart as vm_routes
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import EpisodeProject, save_project
from podcast_mcp.util import host_platform
from podcast_mcp.util.coded_error import CodedValueError

_ALL_ROUTE_SPECS: tuple[tuple[str, str, dict[str, Any]], ...] = (
    (
        "POST",
        "/api/video/multipart/plan",
        {
            "session_id": "sess_1",
            "participant_id": "host_alice",
            "take_id": "take_1",
            "segment_index": 0,
            "total_bytes": 16,
            "projected_session_bytes": 100,
            "part_size_bytes": 10,
        },
    ),
    (
        "POST",
        "/api/video/multipart/bucket/evaluate",
        {
            "provider": "r2",
            "supports_multipart": True,
            "supports_sha256_checksum": True,
            "supports_content_md5": True,
            "cors_allowed_methods": ["PUT", "GET", "HEAD"],
            "cors_expose_headers": ["ETag"],
            "cors_allowed_origins": ["https://app.sharecut.studio"],
        },
    ),
)


def _sha_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _save_project(workspace: Path) -> Path:
    workspace.mkdir(parents=True, exist_ok=True)
    proj = EpisodeProject.create("Multipart Route Ep", str(workspace))
    proj_path = workspace / "podcast.json"
    save_project(proj, proj_path)
    return proj_path


def _make_client(*, served_project: Path | None) -> TestClient:
    return TestClient(create_app(served_project=served_project))


def test_video_disabled_returns_403_on_all_multipart_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "0")
    proj_path = _save_project(tmp_path / "ep_off")
    client = _make_client(served_project=proj_path)

    for method, url, payload in _ALL_ROUTE_SPECS:
        resp = client.request(method, url, json=payload)
        assert resp.status_code == 403, (method, url)
        assert resp.headers["X-Sharecut-Error-Code"] == "video_disabled"


def test_multipart_plan_resume_complete_quota_and_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    client = _make_client(served_project=None)

    part1, part2 = b"A" * 10, b"B" * 6
    sha1, sha2 = _sha_hex(part1), _sha_hex(part2)

    # 1. Partial plan (2 parts, none uploaded yet)
    init_resp = client.post(
        "/api/video/multipart/plan",
        json={
            "session_id": "sess_01",
            "participant_id": "host_alice",
            "take_id": "take_2",
            "segment_index": 3,
            "total_bytes": 16,
            "projected_session_bytes": 100,
            "committed_bytes": 20,
            "part_size_bytes": 10,
            "max_segment_bytes": 100,
        },
    )
    assert init_resp.status_code == 200
    init = init_resp.json()
    assert init["object_key"] == "rec-uploads/sess_01/host_alice/take_2/seg-00003.mp4"
    assert init["checksum_mode"] == "sha256"
    assert init["part_count"] == 2
    assert init["quota"]["allowed"] is True
    assert [p["part_number"] for p in init["missing_parts"]] == [1, 2]
    assert init["ready_to_complete"] is False
    assert init["complete_manifest"] == []

    # 2. Complete plan with uploaded parts & base-10 string checksum keys
    done_resp = client.post(
        "/api/video/multipart/plan",
        json={
            "session_id": "sess_01",
            "participant_id": "host_alice",
            "take_id": "take_2",
            "segment_index": 3,
            "total_bytes": 16,
            "projected_session_bytes": 100,
            "committed_bytes": 20,
            "part_size_bytes": 10,
            "uploaded_parts": [
                {"part_number": 2, "size_bytes": 6, "etag": "e2", "checksum": sha2},
                {
                    "part_number": 1,
                    "size_bytes": 10,
                    "etag": '"e1"',
                    "checksum": sha1,
                    "checksum_mode": "sha256",
                },
            ],
            "expected_checksums": {"1": sha1, "2": sha2},
        },
    )
    assert done_resp.status_code == 200
    done = done_resp.json()
    assert done["ready_to_complete"] is True
    assert done["missing_parts"] == []
    assert [m["part_number"] for m in done["complete_manifest"]] == [1, 2]
    assert done["complete_manifest"][0]["checksum_sha256"] is not None

    # 3. Quota exceeded (409 quota_exceeded when enforce_quota=True, 200 preview when False)
    over_payload = {
        "session_id": "sess_01",
        "participant_id": "host_alice",
        "take_id": "take_2",
        "segment_index": 4,
        "total_bytes": 50,
        "projected_session_bytes": 40,
        "committed_bytes": 40,
    }
    over_fail = client.post("/api/video/multipart/plan", json=over_payload)
    assert over_fail.status_code == 409
    assert over_fail.headers["X-Sharecut-Error-Code"] == "quota_exceeded"

    dry_ok = client.post("/api/video/multipart/plan", json={**over_payload, "enforce_quota": False})
    assert dry_ok.status_code == 200
    assert dry_ok.json()["quota"]["allowed"] is False

    # 4. Invalid / non-canonical / oversized expected_checksums keys -> 400 invalid_arguments
    for bad_key in ("0", "abc", "01", "\u00b2", "\u0661", "1" * 4500):
        bad_cs = client.post(
            "/api/video/multipart/plan",
            json={**_ALL_ROUTE_SPECS[0][2], "expected_checksums": {bad_key: sha1}},
        )
        assert bad_cs.status_code == 400, repr(bad_key)
        assert bad_cs.headers["X-Sharecut-Error-Code"] == "invalid_arguments"


def test_bucket_evaluate_lifecycle_and_error_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_path = _save_project(tmp_path / "ep_eval")
    client = _make_client(served_project=proj_path)

    # 1. Healthy bucket with up-to-date lifecycle rules
    up_to_date = client.post(
        "/api/video/multipart/bucket/evaluate",
        params={"path": str(proj_path)},
        json={
            "provider": "r2",
            "supports_multipart": True,
            "supports_sha256_checksum": True,
            "supports_content_md5": True,
            "cors_allowed_methods": ["PUT", "GET", "HEAD"],
            "cors_expose_headers": ["ETag"],
            "cors_allowed_origins": ["https://app.sharecut.studio"],
            "existing_lifecycle_rules": {
                "Rules": [
                    {
                        "ID": "sharecut-abort-incomplete-multipart",
                        "Status": "Enabled",
                        "Filter": {"Prefix": "rec-uploads/"},
                        "AbortIncompleteMultipartUpload": {"DaysAfterInitiation": 3},
                    },
                    {
                        "ID": "sharecut-expire-rec-uploads",
                        "Status": "Enabled",
                        "Filter": {"Prefix": "rec-uploads/"},
                        "Expiration": {"Days": 14},
                    },
                ]
            },
            "part_limits": {
                "max_part_count": 10000,
                "min_part_size_bytes": 5 * 1024 * 1024,
                "max_part_size_bytes": 5 * 1024 * 1024 * 1024,
            },
        },
    )
    assert up_to_date.status_code == 200
    u = up_to_date.json()
    assert u["ready"] is True
    assert u["checksum_mode"] == "sha256"
    assert u["cors_ok"] is True
    assert u["lifecycle_ok"] is True
    assert u["lifecycle_status"] == "up_to_date"
    assert "secret" not in up_to_date.text.lower()

    # 2. Custom prefix & drifted lifecycle + content_md5 fallback
    drifted = client.post(
        "/api/video/multipart/bucket/evaluate",
        json={
            "provider": "s3",
            "supports_multipart": True,
            "supports_sha256_checksum": False,
            "supports_content_md5": True,
            "cors_allowed_methods": ["PUT", "GET", "HEAD"],
            "cors_expose_headers": ["ETag"],
            "cors_allowed_origins": ["*"],
            "existing_lifecycle_rules": [
                {"ID": "user-keep", "Status": "Enabled", "Filter": {"Prefix": "other/"}}
            ],
            "prefix": "custom-rec/",
            "abort_incomplete_days": 5,
            "expire_days": 30,
        },
    )
    assert drifted.status_code == 200
    d = drifted.json()
    assert d["ready"] is True
    assert d["checksum_mode"] == "content_md5"
    assert d["lifecycle_ok"] is False
    assert d["lifecycle_status"] == "needs_update"
    assert d["lifecycle_prefix"] == "custom-rec/"
    assert d["preserved_rule_count"] == 1
    assert d["merged_rules_count"] == 3
    assert "user-keep" in d["merged_rule_ids"]

    # 3. Domain 400 when expire_days < abort_incomplete_days
    bad_days = client.post(
        "/api/video/multipart/bucket/evaluate",
        json={**_ALL_ROUTE_SPECS[1][2], "abort_incomplete_days": 10, "expire_days": 5},
    )
    assert bad_days.status_code == 400
    assert bad_days.headers["X-Sharecut-Error-Code"] == "invalid_arguments"

    # 4. 409 conflict + host-path redaction
    monkeypatch.setattr(
        vm_routes,
        "evaluate_recording_bucket",
        lambda *_a, **_kw: (_ for _ in ()).throw(
            CodedValueError(f"Bucket conflict at {tmp_path}/creds.json", code="conflict")
        ),
    )
    redacted = client.post("/api/video/multipart/bucket/evaluate", json=_ALL_ROUTE_SPECS[1][2])
    assert redacted.status_code == 409
    assert redacted.headers["X-Sharecut-Error-Code"] == "conflict"
    assert redacted.json()["detail"] == "Request failed"


@pytest.mark.parametrize(
    ("method", "url", "raw_body"),
    [
        (
            "POST",
            "/api/video/multipart/plan",
            json.dumps({**_ALL_ROUTE_SPECS[0][2], "extra": 1}),
        ),
        (
            "POST",
            "/api/video/multipart/plan",
            json.dumps({**_ALL_ROUTE_SPECS[0][2], "segment_index": -1}),
        ),
        (
            "POST",
            "/api/video/multipart/plan",
            json.dumps({**_ALL_ROUTE_SPECS[0][2], "total_bytes": True}),
        ),
        (
            "POST",
            "/api/video/multipart/plan",
            json.dumps({**_ALL_ROUTE_SPECS[0][2], "media_kind": "other"}),
        ),
        (
            "POST",
            "/api/video/multipart/bucket/evaluate",
            json.dumps({**_ALL_ROUTE_SPECS[1][2], "provider": "gcs"}),
        ),
        (
            "POST",
            "/api/video/multipart/bucket/evaluate",
            json.dumps({**_ALL_ROUTE_SPECS[1][2], "supports_multipart": "yes"}),
        ),
        (
            "POST",
            "/api/video/multipart/bucket/evaluate",
            json.dumps({**_ALL_ROUTE_SPECS[1][2], "extra": True}),
        ),
    ],
)
def test_hostile_request_payloads_rejected_422(
    monkeypatch: pytest.MonkeyPatch, method: str, url: str, raw_body: str
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    client = _make_client(served_project=None)

    resp = client.request(
        method, url, content=raw_body, headers={"Content-Type": "application/json"}
    )
    assert resp.status_code == 422
    assert resp.headers["X-Sharecut-Error-Code"] == "invalid_request"


def test_host_binding_authz_untrusted_session_and_project_pinning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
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

    for _method, url, payload in _ALL_ROUTE_SPECS:
        no_tok = remote_client.post(url, json=payload)
        assert no_tok.status_code == 403
        assert no_tok.headers["X-Sharecut-Error-Code"] == "authz_denied"

        guest_tok = remote_client.post(
            url, json=payload, headers={"X-Podcast-Token": "guest-share-token"}
        )
        assert guest_tok.status_code == 403
        assert guest_tok.headers["X-Sharecut-Error-Code"] == "authz_denied"

        host_tok = remote_client.post(
            url, json=payload, headers={"X-Podcast-Token": "host-secret-token"}
        )
        assert host_tok.status_code == 200

    untrusted_platform = type(
        "_Untrusted",
        (),
        {"loopback_is_trusted": False, "kernel": host_platform.current().kernel},
    )()
    monkeypatch.setattr(host_platform, "current", lambda: untrusted_platform)
    untrusted_client = _make_client(served_project=proj_a)
    for _method, url, payload in _ALL_ROUTE_SPECS:
        no_cookie = untrusted_client.post(url, json=payload)
        assert no_cookie.status_code == 403, url
        assert no_cookie.headers["X-Sharecut-Error-Code"] == "authz_denied"

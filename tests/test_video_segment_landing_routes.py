"""Host HTTP route tests for video segment landing, continuity, and reclaim routes (VID-14)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.routes import video_segment_landing as vsl_routes
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import (
    Camera,
    EpisodeProject,
    FrameBox,
    Program,
    SourceRecording,
    Track,
    VideoStreamInfo,
    save_project,
)
from podcast_mcp.models.timeline import MediaAsset
from podcast_mcp.util import host_platform
from podcast_mcp.util.coded_error import CodedValueError

_ZERO_SHA = "0" * 64
_ALL_ROUTE_SPECS: tuple[tuple[str, str, dict[str, Any] | None], ...] = (
    (
        "POST",
        "/api/video/segments/transport",
        {"bucket_configured": False, "relay_pair_detected": True},
    ),
    (
        "POST",
        "/api/video/segments/land",
        {
            "take_id": "take_1",
            "participant_id": "p_host",
            "camera_id": "cam1",
            "segment_index": 0,
            "rung_id": "1080p",
            "width": 1920,
            "height": 1080,
            "fps": 30.0,
            "start_session_sec": 0.0,
            "duration_sec": 10.0,
            "sha256": _ZERO_SHA,
            "segment_path": "raw/segments/s0.mp4",
        },
    ),
    ("GET", "/api/video/cameras/cam1/segments/continuity", None),
    (
        "POST",
        "/api/video/cameras/cam1/segments/reclaim",
        {"take_id": "take_1", "segment_index": 0, "file_ack_received": True},
    ),
)
_PROJECT_MUTATION_SPECS = (_ALL_ROUTE_SPECS[1], _ALL_ROUTE_SPECS[3])


def _write_seg(workspace: Path, rel: str, payload: bytes) -> tuple[str, str, int]:
    path = workspace / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return rel, hashlib.sha256(payload).hexdigest(), len(payload)


def _save_project_fixture(workspace: Path, *, with_video: bool) -> Path:
    workspace.mkdir(parents=True, exist_ok=True)
    proj = EpisodeProject.create("Segment Landing Route Ep", str(workspace))
    proj.sources = [
        SourceRecording(
            id="lead_audio",
            path="raw/lead.wav",
            speaker="Host",
            duration_sec=120.0,
            channels=1,
            sample_rate=48000,
        )
    ]
    proj.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            speaker="Alice Host",
            media=MediaAsset(path="raw/lead.wav", duration_sec=120.0),
        )
    ]
    proj.timeline.duration_sec = 120.0
    if with_video:
        proj.sources.append(
            SourceRecording(
                id="cam1_src",
                path="raw/video/cam1.mp4",
                duration_sec=120.0,
                video=VideoStreamInfo(
                    codec="h264",
                    width=1920,
                    height=1080,
                    fps_num=30,
                    fps_den=1,
                    duration_sec=120.0,
                ),
            )
        )
        proj.timeline.cameras = [
            Camera(
                id="cam1",
                label="Host Cam",
                follows_track_id="host",
                framing={"16:9": FrameBox(aspect="16:9", cx=0.5, cy=0.5, zoom=1.0)},
            )
        ]
        proj.timeline.program = Program()

    proj_path = workspace / "podcast.json"
    save_project(proj, proj_path)
    return proj_path


def _make_client(*, served_project: Path | None) -> TestClient:
    return TestClient(create_app(served_project=served_project))


def test_video_disabled_continuity_hidden_and_mutations_403(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "0")
    proj_path = _save_project_fixture(tmp_path / "ep_off", with_video=True)
    client = _make_client(served_project=proj_path)

    audit = client.get("/api/video/cameras/cam1/segments/continuity")
    assert audit.status_code == 200
    body = audit.json()
    assert body["visible"] is False
    assert body["camera_id"] == ""
    assert body["spans"] == []

    for method, url, payload in (_ALL_ROUTE_SPECS[0], _ALL_ROUTE_SPECS[1], _ALL_ROUTE_SPECS[3]):
        resp = client.request(method, url, json=payload)
        assert resp.status_code == 403, (method, url)
        assert resp.headers["X-Sharecut-Error-Code"] == "video_disabled"


def test_no_active_project_and_audio_only_gating(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    empty_client = _make_client(served_project=None)

    audit_empty = empty_client.get("/api/video/cameras/cam1/segments/continuity")
    assert audit_empty.status_code == 200
    assert audit_empty.json()["visible"] is False
    assert audit_empty.json()["spans"] == []

    transport_empty = empty_client.post(
        "/api/video/segments/transport",
        json={"bucket_configured": False, "relay_pair_detected": True},
    )
    assert transport_empty.status_code == 200
    assert transport_empty.json()["transport"] == "hold_on_device"
    assert transport_empty.json()["notice_code"] == "relay_pair_refused"

    for method, url, payload in _PROJECT_MUTATION_SPECS:
        resp = empty_client.request(method, url, json=payload)
        assert resp.status_code == 400, (method, url)
        assert resp.headers["X-Sharecut-Error-Code"] == "no_active_project"

    audio_proj = _save_project_fixture(tmp_path / "ep_audio", with_video=False)
    audio_client = _make_client(served_project=audio_proj)

    audit_audio = audio_client.get("/api/video/cameras/cam1/segments/continuity")
    assert audit_audio.status_code == 200
    assert audit_audio.json()["visible"] is False
    assert audit_audio.json()["spans"] == []

    transport_audio = audio_client.post(
        "/api/video/segments/transport",
        json={"bucket_configured": True},
    )
    assert transport_audio.status_code == 200
    assert transport_audio.json()["transport"] == "bucket_multipart"

    for method, url, payload in _PROJECT_MUTATION_SPECS:
        resp = audio_client.request(method, url, json=payload)
        assert resp.status_code == 409, (method, url)
        assert resp.headers["X-Sharecut-Error-Code"] == "no_video"


def test_segment_landing_transport_continuity_and_reclaim_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    workspace = tmp_path / "ep_live"
    proj_path = _save_project_fixture(workspace, with_video=True)
    client = _make_client(served_project=proj_path)

    # 1. Transport selection: bucket -> direct verified -> TURN relay refused -> unverified hold
    bucket_res = client.post("/api/video/segments/transport", json={"bucket_configured": True})
    assert bucket_res.status_code == 200
    assert bucket_res.json()["allowed_to_send"] is True
    assert bucket_res.json()["transport"] == "bucket_multipart"

    direct_res = client.post(
        "/api/video/segments/transport",
        json={
            "bucket_configured": False,
            "local_candidate_type": "srflx",
            "remote_candidate_type": "prflx",
            "pair_succeeded": True,
            "pair_nominated": True,
            "relay_pair_detected": False,
        },
    )
    assert direct_res.status_code == 200
    assert direct_res.json()["transport"] == "direct_datachannel"
    assert direct_res.json()["notice_code"] == "direct_pair_verified"

    relay_res = client.post(
        "/api/video/segments/transport",
        json={
            "bucket_configured": False,
            "local_candidate_type": "relay",
            "remote_candidate_type": "relay",
            "pair_succeeded": True,
            "pair_nominated": True,
            "relay_pair_detected": True,
        },
    )
    assert relay_res.status_code == 200
    assert relay_res.json()["allowed_to_send"] is False
    assert relay_res.json()["hold_bytes_on_device"] is True
    assert relay_res.json()["notice_code"] == "relay_pair_refused"

    # 2. Land segment 0 (4K) with ledger anchors and expected_bytes
    rel0, sha0, bytes0 = _write_seg(workspace, "raw/segments/s0.mp4", b"seg0-4k-bytes")
    land0 = client.post(
        "/api/video/segments/land",
        params={"path": str(proj_path)},
        json={
            "take_id": "take_1",
            "participant_id": "p_host",
            "camera_id": "cam1",
            "segment_index": 0,
            "rung_id": "4k",
            "width": 3840,
            "height": 2160,
            "fps": 30.0,
            "start_session_sec": 0.0,
            "duration_sec": 12.0,
            "sha256": sha0,
            "segment_path": rel0,
            "lead_source_id": "lead_audio",
            "ledger_anchors": [
                {"media_pts_sec": 0.0, "lead_sec": 0.25},
                {"media_pts_sec": 10.0, "lead_sec": 10.35},
            ],
            "expected_bytes": bytes0,
            "expected_segment_count": 2,
        },
    )
    assert land0.status_code == 200
    l0 = land0.json()
    assert l0["deduplicated"] is False
    assert l0["sync_method"] == "ledger"
    assert l0["synced"] is True
    assert l0["relpath"] == rel0
    assert l0["durable_bytes"] == bytes0
    assert l0["missing_segment_indices"] == [1]
    assert l0["continuity"]["visible"] is True
    assert str(workspace) not in land0.text

    # 3. Land segment 1 (1080p rung transition)
    rel1, sha1, bytes1 = _write_seg(workspace, "raw/segments/s1.mp4", b"seg1-1080p-bytes")
    land1 = client.post(
        "/api/video/segments/land",
        json={
            "take_id": "take_1",
            "participant_id": "p_host",
            "camera_id": "cam1",
            "segment_index": 1,
            "rung_id": "1080p",
            "width": 1920,
            "height": 1080,
            "fps": 30.0,
            "start_session_sec": 12.0,
            "duration_sec": 8.0,
            "sha256": sha1,
            "segment_path": rel1,
            "expected_segment_count": 2,
        },
    )
    assert land1.status_code == 200
    l1 = land1.json()
    assert l1["missing_segment_indices"] == []
    assert l1["continuity"]["rung_sequence"] == ["4k", "1080p"]
    assert l1["continuity"]["rung_transition_count"] == 1
    assert l1["durable_bytes"] == bytes1

    # 4. Duplicate retry deduplicates cleanly and preserves persisted metadata
    dup0 = client.post(
        "/api/video/segments/land",
        json={
            "take_id": "take_1",
            "participant_id": "p_host",
            "camera_id": "cam1",
            "segment_index": 0,
            "rung_id": "4k",
            "width": 3840,
            "height": 2160,
            "fps": 30.0,
            "start_session_sec": 0.0,
            "duration_sec": 12.0,
            "sha256": sha0,
            "segment_path": rel0,
        },
    )
    assert dup0.status_code == 200
    d0 = dup0.json()
    assert d0["deduplicated"] is True
    assert d0["source_id"] == l0["source_id"]
    assert d0["quick_fp"] == l0["quick_fp"]
    assert d0["durable_bytes"] == bytes0

    # 5. Continuity audit GET with verify_disk=True and expected_segment_count=3
    audit = client.get(
        "/api/video/cameras/cam1/segments/continuity",
        params={
            "take_id": "take_1",
            "expected_segment_count": 3,
            "gap_epsilon_sec": 0.001,
            "verify_disk": "true",
        },
    )
    assert audit.status_code == 200
    au = audit.json()
    assert au["visible"] is True
    assert au["camera_id"] == "cam1"
    assert au["missing_segment_indices"] == [2]
    assert au["has_gaps"] is True
    assert len(au["spans"]) == 2
    assert au["total_playable_duration_sec"] == pytest.approx(20.0)

    # 6. Reclaim authorization: blocked during active capture / missing ack / byte mismatch, then allowed
    active_block = client.post(
        "/api/video/cameras/cam1/segments/reclaim",
        json={
            "take_id": "take_1",
            "segment_index": 0,
            "file_ack_received": True,
            "is_active_capture": True,
        },
    )
    assert active_block.status_code == 200
    assert active_block.json()["reclaimable"] is False
    assert "active_capture_segment" in active_block.json()["blocking_reasons"]

    mismatch_block = client.post(
        "/api/video/cameras/cam1/segments/reclaim",
        json={
            "take_id": "take_1",
            "segment_index": 0,
            "file_ack_received": True,
            "durable_bytes": bytes0 + 1,
        },
    )
    assert mismatch_block.status_code == 200
    assert mismatch_block.json()["reclaimable"] is False
    assert "sha256_unverified" in mismatch_block.json()["blocking_reasons"]

    allowed = client.post(
        "/api/video/cameras/cam1/segments/reclaim",
        json={
            "take_id": "take_1",
            "segment_index": 0,
            "file_ack_received": True,
            "durable_bytes": bytes0,
            "verify_disk_sha256": True,
        },
    )
    assert allowed.status_code == 200
    al = allowed.json()
    assert al["reclaimable"] is True
    assert al["reclaimable_bytes"] == bytes0
    assert al["blocking_reasons"] == []
    assert al["host_landed"] is True
    assert al["sha256_verified"] is True
    assert al["sync_row_recorded"] is True
    assert al["landed_media_id"] == l0["media_id"]


def test_error_mapping_404_409_400_and_host_path_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    workspace = tmp_path / "ep_err"
    proj_path = _save_project_fixture(workspace, with_video=True)
    client = _make_client(served_project=proj_path)

    # 404 missing_media on absent file
    missing = client.post(
        "/api/video/segments/land",
        json={
            "take_id": "t1",
            "participant_id": "p1",
            "camera_id": "cam1",
            "segment_index": 0,
            "rung_id": "1080p",
            "width": 1920,
            "height": 1080,
            "fps": 30.0,
            "start_session_sec": 0.0,
            "duration_sec": 5.0,
            "sha256": _ZERO_SHA,
            "segment_path": "raw/segments/absent.mp4",
        },
    )
    assert missing.status_code == 404
    assert missing.headers["X-Sharecut-Error-Code"] == "missing_media"

    # 400 invalid_path on traversal
    escape = client.post(
        "/api/video/segments/land",
        json={
            "take_id": "t1",
            "participant_id": "p1",
            "camera_id": "cam1",
            "segment_index": 0,
            "rung_id": "1080p",
            "width": 1920,
            "height": 1080,
            "fps": 30.0,
            "start_session_sec": 0.0,
            "duration_sec": 5.0,
            "sha256": _ZERO_SHA,
            "segment_path": "../outside.mp4",
        },
    )
    assert escape.status_code == 400
    assert escape.headers["X-Sharecut-Error-Code"] == "invalid_path"

    # 409 sha256_mismatch on mismatched file hash
    rel, real_sha, _ = _write_seg(workspace, "raw/segments/s0.mp4", b"real-bytes")
    bad_hash = client.post(
        "/api/video/segments/land",
        json={
            "take_id": "t1",
            "participant_id": "p1",
            "camera_id": "cam1",
            "segment_index": 0,
            "rung_id": "1080p",
            "width": 1920,
            "height": 1080,
            "fps": 30.0,
            "start_session_sec": 0.0,
            "duration_sec": 5.0,
            "sha256": "f" * 64,
            "segment_path": rel,
        },
    )
    assert bad_hash.status_code == 409
    assert bad_hash.headers["X-Sharecut-Error-Code"] == "sha256_mismatch"

    # Land valid segment then verify 409 conflict on conflicting SHA for same segment_index
    ok = client.post(
        "/api/video/segments/land",
        json={
            "take_id": "t1",
            "participant_id": "p1",
            "camera_id": "cam1",
            "segment_index": 0,
            "rung_id": "1080p",
            "width": 1920,
            "height": 1080,
            "fps": 30.0,
            "start_session_sec": 0.0,
            "duration_sec": 5.0,
            "sha256": real_sha,
            "segment_path": rel,
        },
    )
    assert ok.status_code == 200

    rel_alt, alt_sha, _ = _write_seg(workspace, "raw/segments/s0_alt.mp4", b"different-bytes")
    conflict = client.post(
        "/api/video/segments/land",
        json={
            "take_id": "t1",
            "participant_id": "p1",
            "camera_id": "cam1",
            "segment_index": 0,
            "rung_id": "1080p",
            "width": 1920,
            "height": 1080,
            "fps": 30.0,
            "start_session_sec": 0.0,
            "duration_sec": 5.0,
            "sha256": alt_sha,
            "segment_path": rel_alt,
        },
    )
    assert conflict.status_code == 409
    assert conflict.headers["X-Sharecut-Error-Code"] == "conflict"

    # 404 camera_absent + host-path redaction
    monkeypatch.setattr(
        vsl_routes,
        "audit_camera_segment_continuity",
        lambda *_a, **_kw: (_ for _ in ()).throw(
            CodedValueError(f"Camera absent in {tmp_path}/raw/s0.mp4", code="camera_absent")
        ),
    )
    cam_abs = client.get("/api/video/cameras/missing_cam/segments/continuity")
    assert cam_abs.status_code == 404
    assert cam_abs.headers["X-Sharecut-Error-Code"] == "camera_absent"
    assert cam_abs.json()["detail"] == "Request failed"


def test_scrub_relpath_branches(tmp_path: Path) -> None:
    workspace = (tmp_path / "ws").resolve()
    workspace.mkdir()
    inside = workspace / "raw" / "segments" / "seg0.mp4"
    outside = tmp_path / "outside" / "secret.mp4"

    assert vsl_routes._scrub_relpath("", workspace) == ""
    assert vsl_routes._scrub_relpath(str(inside), workspace) == "raw/segments/seg0.mp4"
    assert vsl_routes._scrub_relpath(str(outside), workspace) == "secret.mp4"
    assert vsl_routes._scrub_relpath("C:\\Users\\alice\\seg0.mp4", workspace) == "seg0.mp4"
    assert vsl_routes._scrub_relpath("~/secret.mp4", workspace) == "secret.mp4"
    assert vsl_routes._scrub_relpath("../escape/x.mp4", workspace) == "x.mp4"
    assert vsl_routes._scrub_relpath("raw/segments/s1.mp4", workspace) == "raw/segments/s1.mp4"


@pytest.mark.parametrize(
    ("method", "url", "raw_body"),
    [
        (
            "POST",
            "/api/video/segments/transport",
            json.dumps({"bucket_configured": "yes"}),
        ),
        (
            "POST",
            "/api/video/segments/transport",
            json.dumps({"bucket_configured": False, "extra": 1}),
        ),
        (
            "POST",
            "/api/video/segments/land",
            json.dumps(
                {
                    "take_id": "t1",
                    "participant_id": "p1",
                    "camera_id": "cam1",
                    "segment_index": True,
                    "rung_id": "1080p",
                    "width": 1920,
                    "height": 1080,
                    "fps": 30.0,
                    "start_session_sec": 0.0,
                    "duration_sec": 5.0,
                    "sha256": _ZERO_SHA,
                    "segment_path": "raw/s0.mp4",
                }
            ),
        ),
        (
            "POST",
            "/api/video/segments/land",
            (
                '{"take_id":"t1","participant_id":"p1","camera_id":"cam1",'
                '"segment_index":0,"rung_id":"1080p","width":1920,"height":1080,'
                '"fps":NaN,"start_session_sec":0.0,"duration_sec":5.0,'
                f'"sha256":"{_ZERO_SHA}","segment_path":"raw/s0.mp4"}}'
            ),
        ),
        (
            "POST",
            "/api/video/segments/land",
            json.dumps(
                {
                    "take_id": "t1",
                    "participant_id": "p1",
                    "camera_id": "cam1",
                    "segment_index": 0,
                    "rung_id": "1080p",
                    "width": 0,
                    "height": 1080,
                    "fps": 30.0,
                    "start_session_sec": 0.0,
                    "duration_sec": 5.0,
                    "sha256": _ZERO_SHA,
                    "segment_path": "raw/s0.mp4",
                }
            ),
        ),
        (
            "POST",
            "/api/video/cameras/cam1/segments/reclaim",
            json.dumps({"take_id": "t1", "segment_index": -1}),
        ),
        (
            "POST",
            "/api/video/cameras/cam1/segments/reclaim",
            json.dumps({"take_id": "t1", "segment_index": 0, "unknown": True}),
        ),
    ],
)
def test_hostile_request_payloads_rejected_422(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, method: str, url: str, raw_body: str
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_path = _save_project_fixture(tmp_path / "ep_422", with_video=True)
    client = _make_client(served_project=proj_path)

    resp = client.request(
        method, url, content=raw_body, headers={"Content-Type": "application/json"}
    )
    assert resp.status_code == 422
    assert resp.headers["X-Sharecut-Error-Code"] == "invalid_request"


def test_host_binding_authz_untrusted_session_and_project_pinning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_a = _save_project_fixture(tmp_path / "ep_a", with_video=True)
    proj_b = _save_project_fixture(tmp_path / "ep_b", with_video=True)
    client = _make_client(served_project=proj_a)

    for method, url, payload in _ALL_ROUTE_SPECS:
        pinned = client.request(method, url, params={"path": str(proj_b)}, json=payload)
        assert pinned.status_code == 403, (method, url)
        assert pinned.headers["X-Sharecut-Error-Code"] == "project_path_not_allowed"

    for method, url, payload in _ALL_ROUTE_SPECS:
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

    no_tok = remote_client.post(
        "/api/video/segments/transport",
        json={"bucket_configured": False, "relay_pair_detected": True},
    )
    assert no_tok.status_code == 403
    assert no_tok.headers["X-Sharecut-Error-Code"] == "authz_denied"

    guest_tok = remote_client.post(
        "/api/video/segments/transport",
        json={"bucket_configured": False, "relay_pair_detected": True},
        headers={"X-Podcast-Token": "guest-share-token"},
    )
    assert guest_tok.status_code == 403
    assert guest_tok.headers["X-Sharecut-Error-Code"] == "authz_denied"

    host_tok = remote_client.post(
        "/api/video/segments/transport",
        json={"bucket_configured": False, "relay_pair_detected": True},
        headers={"X-Podcast-Token": "host-secret-token"},
    )
    assert host_tok.status_code == 200
    assert host_tok.json()["notice_code"] == "relay_pair_refused"

    untrusted_platform = type(
        "_Untrusted",
        (),
        {"loopback_is_trusted": False, "kernel": host_platform.current().kernel},
    )()
    monkeypatch.setattr(host_platform, "current", lambda: untrusted_platform)
    untrusted_client = _make_client(served_project=proj_a)
    no_cookie = untrusted_client.get("/api/video/cameras/cam1/segments/continuity")
    assert no_cookie.status_code == 403
    assert no_cookie.headers["X-Sharecut-Error-Code"] == "authz_denied"


def test_land_rotated_segment_route_persists_probe_for_camera_listing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    from podcast_mcp.engines.ffmpeg import FFmpegEngine
    from podcast_mcp.engines.video_encoder_tier import probe_video_encoder_tier
    from podcast_mcp.util.binaries import FFmpegPairResolutionError

    try:
        eng = FFmpegEngine()
    except FFmpegPairResolutionError:
        pytest.skip("FFmpeg binary unavailable in this environment")
    probe = probe_video_encoder_tier(eng)
    if probe.tier == "none":
        pytest.skip("No compatible H.264 encoder available in this environment")
    encoder = probe.encoder or "libopenh264"

    monkeypatch.setenv("PODCAST_VIDEO", "1")
    ep_dir = tmp_path / "ep_rot_route"
    proj_path = _save_project_fixture(ep_dir, with_video=True)
    seg_path = ep_dir / "raw/segments/s_rot.mp4"
    seg_path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            eng.ffmpeg,
            "-y",
            "-hide_banner",
            "-loglevel",
            "error",
            "-noautorotate",
            "-display_rotation:v:0",
            "90",
            "-f",
            "lavfi",
            "-i",
            "color=c=navy:s=320x240:r=15:d=0.5",
            "-c:v",
            encoder,
            "-pix_fmt",
            "yuv420p",
            str(seg_path),
        ],
        check=True,
        timeout=30,
    )
    raw = seg_path.read_bytes()
    sha = hashlib.sha256(raw).hexdigest()

    client = _make_client(served_project=proj_path)
    land = client.post(
        "/api/video/segments/land",
        json={
            "take_id": "take_rot",
            "participant_id": "p_host",
            "camera_id": "cam1",
            "segment_index": 0,
            "rung_id": "1080p",
            "width": 1920,
            "height": 1080,
            "fps": 30.0,
            "start_session_sec": 0.0,
            "duration_sec": 0.5,
            "sha256": sha,
            "expected_bytes": len(raw),
            "segment_path": "raw/segments/s_rot.mp4",
        },
    )
    assert land.status_code == 200
    cams = client.get("/api/video/cameras")
    assert cams.status_code == 200
    cam1 = next(c for c in cams.json()["cameras"] if c["camera_id"] == "cam1")
    landed_media = next(m for m in cam1["media"] if m["media_id"] == land.json()["media_id"])
    assert landed_media["rotation"] == 90
    assert landed_media["width"] == 320
    assert landed_media["height"] == 240
    assert landed_media["display_width"] == 240
    assert landed_media["display_height"] == 320
    assert landed_media["codec"] == "h264"

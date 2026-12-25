"""Host HTTP route tests for the video segment continuity route (VID-14)."""

from __future__ import annotations

import hashlib
from pathlib import Path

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
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import (
    LandVideoSegmentResult,
    SegmentLedgerAnchor,
    VideoSegmentSpec,
    land_video_segment,
)
from podcast_mcp.util import host_platform
from podcast_mcp.util.coded_error import CodedValueError

_CONTINUITY_URL = "/api/video/cameras/cam1/segments/continuity"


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


def _land(
    proj_path: Path,
    rel: str,
    sha: str,
    *,
    segment_index: int,
    rung_id: str,
    width: int,
    height: int,
    start_session_sec: float,
    duration_sec: float,
    take_id: str = "take_1",
    lead_source_id: str | None = None,
    ledger_anchors: tuple[SegmentLedgerAnchor, ...] = (),
    expected_bytes: int | None = None,
) -> LandVideoSegmentResult:
    spec = VideoSegmentSpec(
        take_id=take_id,
        participant_id="p_host",
        camera_id="cam1",
        segment_index=segment_index,
        rung_id=rung_id,
        width=width,
        height=height,
        fps=30.0,
        start_session_sec=start_session_sec,
        duration_sec=duration_sec,
        sha256=sha,
        lead_source_id=lead_source_id,
        ledger_anchors=ledger_anchors,
        expected_bytes=expected_bytes,
    )
    return land_video_segment(ProjectWorkspace.open(proj_path), segment=spec, segment_path=rel)


def test_video_disabled_continuity_hidden(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "0")
    proj_path = _save_project_fixture(tmp_path / "ep_off", with_video=True)
    client = _make_client(served_project=proj_path)

    audit = client.get(_CONTINUITY_URL)
    assert audit.status_code == 200
    body = audit.json()
    assert body["visible"] is False
    assert body["camera_id"] == ""
    assert body["spans"] == []


def test_no_active_project_and_audio_only_gating(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    empty_client = _make_client(served_project=None)

    audit_empty = empty_client.get(_CONTINUITY_URL)
    assert audit_empty.status_code == 200
    assert audit_empty.json()["visible"] is False
    assert audit_empty.json()["spans"] == []

    audio_proj = _save_project_fixture(tmp_path / "ep_audio", with_video=False)
    audio_client = _make_client(served_project=audio_proj)

    audit_audio = audio_client.get(_CONTINUITY_URL)
    assert audit_audio.status_code == 200
    assert audit_audio.json()["visible"] is False
    assert audit_audio.json()["spans"] == []


def test_continuity_audit_over_landed_multi_rung_segments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    workspace = tmp_path / "ep_live"
    proj_path = _save_project_fixture(workspace, with_video=True)
    client = _make_client(served_project=proj_path)

    rel0, sha0, bytes0 = _write_seg(workspace, "raw/segments/s0.mp4", b"seg0-4k-bytes")
    _land(
        proj_path,
        rel0,
        sha0,
        segment_index=0,
        rung_id="4k",
        width=3840,
        height=2160,
        start_session_sec=0.0,
        duration_sec=12.0,
        lead_source_id="lead_audio",
        ledger_anchors=(SegmentLedgerAnchor(0.0, 0.25), SegmentLedgerAnchor(10.0, 10.35)),
        expected_bytes=bytes0,
    )
    rel1, sha1, _ = _write_seg(workspace, "raw/segments/s1.mp4", b"seg1-1080p-bytes")
    _land(
        proj_path,
        rel1,
        sha1,
        segment_index=1,
        rung_id="1080p",
        width=1920,
        height=1080,
        start_session_sec=12.0,
        duration_sec=8.0,
    )

    audit = client.get(
        _CONTINUITY_URL,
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
    assert au["take_id"] == "take_1"
    assert au["rung_sequence"] == ["4k", "1080p"]
    assert au["rung_transition_count"] == 1
    assert au["missing_segment_indices"] == [2]
    assert au["has_gaps"] is True
    assert len(au["spans"]) == 2
    assert au["total_playable_duration_sec"] == pytest.approx(20.0)
    assert str(workspace) not in audit.text

    # A file that changed on disk after landing is a 409 when verify_disk is set.
    (workspace / rel1).write_bytes(b"tampered")
    tampered = client.get(_CONTINUITY_URL, params={"take_id": "take_1", "verify_disk": "true"})
    assert tampered.status_code == 409
    assert tampered.headers["X-Sharecut-Error-Code"] == "sha256_mismatch"


def test_continuity_error_mapping_and_host_path_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_path = _save_project_fixture(tmp_path / "ep_err", with_video=True)
    client = _make_client(served_project=proj_path)

    # A camera with no landed segments is a plain 400.
    none_landed = client.get(_CONTINUITY_URL)
    assert none_landed.status_code == 400
    assert none_landed.headers["X-Sharecut-Error-Code"] == "invalid_arguments"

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


def test_host_binding_authz_untrusted_session_and_project_pinning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_a = _save_project_fixture(tmp_path / "ep_a", with_video=True)
    proj_b = _save_project_fixture(tmp_path / "ep_b", with_video=True)
    client = _make_client(served_project=proj_a)

    pinned = client.get(_CONTINUITY_URL, params={"path": str(proj_b)})
    assert pinned.status_code == 403
    assert pinned.headers["X-Sharecut-Error-Code"] == "project_path_not_allowed"

    evil_origin = client.get(_CONTINUITY_URL, headers={"Origin": "https://evil.example"})
    assert evil_origin.status_code == 403

    evil_host = client.get(_CONTINUITY_URL, headers={"Host": "evil.example"})
    assert evil_host.status_code == 400

    relayed = client.get(_CONTINUITY_URL, headers={"X-Sharecut-Relayed": "1"})
    assert relayed.status_code == 403
    assert relayed.headers["X-Sharecut-Error-Code"] == "authz_denied"

    monkeypatch.setenv("PODCAST_SESSION_AUTHZ", "strict")
    monkeypatch.setenv("PODCAST_SESSION_TOKEN", "host-secret-token")
    remote_client = TestClient(client.app, client=("203.0.113.10", 50000))

    no_tok = remote_client.get(_CONTINUITY_URL)
    assert no_tok.status_code == 403
    assert no_tok.headers["X-Sharecut-Error-Code"] == "authz_denied"

    guest_tok = remote_client.get(_CONTINUITY_URL, headers={"X-Podcast-Token": "guest-share-token"})
    assert guest_tok.status_code == 403
    assert guest_tok.headers["X-Sharecut-Error-Code"] == "authz_denied"

    host_tok = remote_client.get(_CONTINUITY_URL, headers={"X-Podcast-Token": "host-secret-token"})
    # Past authz, a camera with no landed segments is the service's plain 400.
    assert host_tok.status_code == 400
    assert host_tok.headers["X-Sharecut-Error-Code"] == "invalid_arguments"

    untrusted_platform = type(
        "_Untrusted",
        (),
        {"loopback_is_trusted": False, "kernel": host_platform.current().kernel},
    )()
    monkeypatch.setattr(host_platform, "current", lambda: untrusted_platform)
    untrusted_client = _make_client(served_project=proj_a)
    no_cookie = untrusted_client.get(_CONTINUITY_URL)
    assert no_cookie.status_code == 403
    assert no_cookie.headers["X-Sharecut-Error-Code"] == "authz_denied"


def test_landed_rotated_segment_probe_shows_in_camera_listing(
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

    landed = _land(
        proj_path,
        "raw/segments/s_rot.mp4",
        sha,
        take_id="take_rot",
        segment_index=0,
        rung_id="1080p",
        width=1920,
        height=1080,
        start_session_sec=0.0,
        duration_sec=0.5,
        expected_bytes=len(raw),
    )
    client = _make_client(served_project=proj_path)
    cams = client.get("/api/video/cameras")
    assert cams.status_code == 200
    cam1 = next(c for c in cams.json()["cameras"] if c["camera_id"] == "cam1")
    landed_media = next(m for m in cam1["media"] if m["media_id"] == landed.media_id)
    assert landed_media["rotation"] == 90
    assert landed_media["width"] == 320
    assert landed_media["height"] == 240
    assert landed_media["display_width"] == 240
    assert landed_media["display_height"] == 320
    assert landed_media["codec"] == "h264"

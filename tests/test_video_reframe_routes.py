"""Host HTTP route tests for video reframe, auto-reframe, and captions (#6198)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.routes import video_reframe as vr_routes
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    Clip,
    EpisodeProject,
    Program,
    Shot,
    SourceRecording,
    Track,
    Transcript,
    TranscriptWord,
    VideoStreamInfo,
    save_project,
)
from podcast_mcp.models.timeline import MediaAsset
from podcast_mcp.util import host_platform
from podcast_mcp.util.coded_error import CodedValueError


def _detection_dict(
    eye_x: float,
    eye_y: float,
    *,
    width: float = 0.16,
    height: float = 0.24,
    score: float = 0.95,
) -> dict[str, Any]:
    return {
        "x": max(0.0, eye_x - 0.5 * width),
        "y": max(0.0, eye_y - 0.3 * height),
        "width": width,
        "height": height,
        "score": score,
        "landmarks": {
            "right_eye": {"x": max(0.0, eye_x - 0.03), "y": eye_y},
            "left_eye": {"x": min(1.0, eye_x + 0.03), "y": eye_y},
            "nose_tip": {"x": eye_x, "y": min(1.0, eye_y + 0.04)},
            "right_mouth": {"x": max(0.0, eye_x - 0.025), "y": min(1.0, eye_y + 0.08)},
            "left_mouth": {"x": min(1.0, eye_x + 0.025), "y": min(1.0, eye_y + 0.08)},
        },
    }


def _save_project_fixture(workspace: Path, *, with_video: bool) -> Path:
    workspace.mkdir(parents=True, exist_ok=True)
    proj = EpisodeProject.create("Reframe Route Ep", str(workspace))
    proj.sources = [
        SourceRecording(
            id="lead", path="raw/lead.wav", speaker="Host", duration_sec=10.0, channels=1
        )
    ]
    proj.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            speaker="Host",
            media=MediaAsset(path="raw/lead.wav", duration_sec=10.0),
        )
    ]
    proj.timeline.clips = [
        Clip(
            id="c1",
            track_id="host",
            source_id="lead",
            source_start=1.0,
            source_end=6.0,
            timeline_start=0.0,
        )
    ]
    proj.timeline.duration_sec = 5.0
    proj.transcript_data.per_track = [
        Transcript(
            track_id="host",
            source_id="lead",
            words=[
                TranscriptWord(text="Trimmed", start=0.2, end=0.5),
                TranscriptWord(text="Hello", start=1.2, end=1.6),
                TranscriptWord(text="ignored", start=2.0, end=2.3, ignored=True),
                TranscriptWord(text="world", start=2.5, end=3.0),
            ],
        )
    ]
    if with_video:
        proj.sources.extend(
            [
                SourceRecording(
                    id="cam1_src",
                    path="raw/video/cam1.mp4",
                    duration_sec=10.0,
                    video=VideoStreamInfo(
                        codec="h264",
                        width=1920,
                        height=1080,
                        fps_num=30,
                        fps_den=1,
                        duration_sec=10.0,
                    ),
                ),
                SourceRecording(
                    id="cam_nometa_src",
                    path="raw/video/cam_nometa.mp4",
                    duration_sec=10.0,
                ),
            ]
        )
        proj.timeline.cameras = [
            Camera(
                id="cam1",
                label="Host Cam",
                follows_track_id="host",
                media=[CameraMedia(id="m1", source_id="cam1_src")],
            ),
            Camera(
                id="cam_nometa",
                label="Unprobed Cam",
                follows_track_id="host",
                media=[CameraMedia(id="m2", source_id="cam_nometa_src")],
            ),
        ]
        proj.timeline.program = Program(
            mode="active_speaker",
            shots=[
                Shot(id="s1", start=0.0, end=2.5, cam="cam1"),
                Shot(id="s2", start=2.5, end=5.0, cam="cam1"),
            ],
        )
    path = workspace / "episode.sharecut"
    save_project(proj, path)
    return path


def _make_client(*, served_project: Path | None = None) -> TestClient:
    app = create_app(served_project=served_project, host_mcp=False)
    return TestClient(app)


_ALL_ROUTE_SPECS: tuple[tuple[str, str, dict[str, Any] | None], ...] = (
    ("POST", "/api/video/cameras/cam1/auto-reframe", {"detections": []}),
    ("POST", "/api/video/captions/render", {"fmt": "ass"}),
)


def test_video_gate_disabled_refuses_all_reframe_and_caption_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "0")
    proj_path = _save_project_fixture(tmp_path / "ep", with_video=True)
    client = _make_client(served_project=proj_path)

    for method, url, payload in _ALL_ROUTE_SPECS:
        res = client.request(method, url, json=payload)
        assert res.status_code == 403, (method, url)
        assert res.headers["X-Sharecut-Error-Code"] == "video_disabled"


def test_no_open_project_and_audio_only_sovereignty(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    unpinned = _make_client(served_project=None)
    for method, url, payload in _ALL_ROUTE_SPECS:
        res = unpinned.request(method, url, json=payload)
        assert res.status_code == 400, (method, url)
        assert res.headers["X-Sharecut-Error-Code"] == "no_active_project"

    audio_path = _save_project_fixture(tmp_path / "audio_ep", with_video=False)
    audio_client = _make_client(served_project=audio_path)
    for method, url, payload in _ALL_ROUTE_SPECS:
        res = audio_client.request(method, url, json=payload)
        assert res.status_code == 409, (method, url)
        assert res.headers["X-Sharecut-Error-Code"] == "no_video"
        assert str(tmp_path) not in res.text


def test_auto_reframe_and_caption_render_only_compute(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_path = _save_project_fixture(tmp_path / "vid_ep", with_video=True)
    # Unpinned app works with explicit ?path= as well as served_project.
    client = _make_client(served_project=None)
    params = {"path": str(proj_path)}

    before = proj_path.read_bytes()
    detections = [
        {"time_sec": 0.0, "detections": [_detection_dict(0.28, 0.32)]},
        {"time_sec": 0.5, "detections": [_detection_dict(0.29, 0.33)]},
        {"time_sec": 1.0, "detections": [_detection_dict(0.27, 0.31)]},
    ]
    dry = client.post(
        "/api/video/cameras/cam1/auto-reframe",
        params=params,
        json={
            "detections": detections,
            "aspect": "4:5",
            "config": {"eye_line_ratio": 0.35, "min_confidence": 0.6, "zoom": 1.1},
        },
    )
    assert dry.status_code == 200
    dry_body = dry.json()
    assert dry_body["source"] == "face"
    assert dry_body["aspect"] == "4:5"
    assert dry_body["face_frames"] == 3
    assert dry_body["pixel_crop"]["width"] % 2 == 0

    centered = client.post(
        "/api/video/cameras/cam1/auto-reframe",
        params=params,
        json={"detections": [], "aspect": "9:16"},
    )
    assert centered.status_code == 200
    assert centered.json()["source"] == "fallback"

    ass = client.post(
        "/api/video/captions/render",
        params=params,
        json={
            "fmt": "ass",
            "aspect": "9:16",
            "width": 1080,
            "height": 1920,
            "highlight_active_word": True,
        },
    )
    assert ass.status_code == 200
    ass_body = ass.json()
    assert ass_body["word_count"] == 2
    assert ass_body["width"] == 1080
    assert len(ass_body["captions_digest"]) == 64
    assert "Trimmed" not in ass_body["text"]
    assert r"{\k" in ass_body["text"]

    srt = client.post("/api/video/captions/render", params=params, json={"fmt": "srt"})
    assert srt.status_code == 200 and "-->" in srt.json()["text"]
    vtt = client.post("/api/video/captions/render", params=params, json={"fmt": "vtt"})
    assert vtt.status_code == 200 and vtt.json()["text"].startswith("WEBVTT\n")
    assert proj_path.read_bytes() == before


def test_error_mapping_and_host_path_scrubbing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_path = _save_project_fixture(tmp_path / "err_ep", with_video=True)
    client = _make_client(served_project=proj_path)

    missing_cam = client.post("/api/video/cameras/missing/auto-reframe", json={})
    assert missing_cam.status_code == 400
    assert missing_cam.headers["X-Sharecut-Error-Code"] == "camera_not_found"

    nometa = client.post(
        "/api/video/cameras/cam_nometa/auto-reframe",
        json={"detections": [], "aspect": "9:16"},
    )
    assert nometa.status_code == 409
    assert nometa.headers["X-Sharecut-Error-Code"] == "video_metadata_missing"

    # Errors whose raw text includes host paths are scrubbed before leaving the route.
    monkeypatch.setattr(
        vr_routes,
        "auto_reframe_camera",
        lambda *_a, **_kw: (_ for _ in ()).throw(
            CodedValueError(f"failed at {proj_path}", code="invalid_arguments")
        ),
    )
    leaked = client.post("/api/video/cameras/cam1/auto-reframe", json={})
    assert leaked.status_code == 400
    assert leaked.json()["detail"] == "Request failed"
    assert str(tmp_path) not in leaked.text


@pytest.mark.parametrize(
    ("method", "url", "raw_body"),
    [
        (
            "POST",
            "/api/video/cameras/cam1/auto-reframe",
            json.dumps({"apply_to_camera": "yes"}),
        ),
        (
            "POST",
            "/api/video/cameras/cam1/auto-reframe",
            json.dumps({"config": {"min_valid_frames": True}}),
        ),
        (
            "POST",
            "/api/video/captions/render",
            json.dumps({"fmt": "ttml"}),
        ),
        (
            "POST",
            "/api/video/captions/render",
            json.dumps({"highlight_active_word": 1}),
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

    # Project pinning refuses another project's path.
    pinned = client.post(
        "/api/video/cameras/cam1/auto-reframe", params={"path": str(proj_b)}, json={}
    )
    assert pinned.status_code == 403
    assert pinned.headers["X-Sharecut-Error-Code"] == "project_path_not_allowed"

    # Evil Origin / Host / X-Sharecut-Relayed blocked across all routes.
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

    # Strict host session token enforcement for remote peers.
    monkeypatch.setenv("PODCAST_SESSION_AUTHZ", "strict")
    monkeypatch.setenv("PODCAST_SESSION_TOKEN", "host-secret-token")
    remote_client = TestClient(client.app, client=("203.0.113.10", 50000))

    no_tok = remote_client.post("/api/video/captions/render", json={})
    assert no_tok.status_code == 403
    assert no_tok.headers["X-Sharecut-Error-Code"] == "authz_denied"

    guest_tok = remote_client.post(
        "/api/video/captions/render", json={}, headers={"X-Podcast-Token": "guest-share-token"}
    )
    assert guest_tok.status_code == 403
    assert guest_tok.headers["X-Sharecut-Error-Code"] == "authz_denied"

    host_tok = remote_client.post(
        "/api/video/captions/render", json={}, headers={"X-Podcast-Token": "host-secret-token"}
    )
    assert host_tok.status_code == 200

    # Untrusted loopback requires an owner session cookie.
    untrusted_platform = type(
        "_Untrusted",
        (),
        {
            "loopback_is_trusted": False,
            "kernel": host_platform.current().kernel,
        },
    )()
    monkeypatch.setattr(host_platform, "current", lambda: untrusted_platform)
    untrusted_client = _make_client(served_project=proj_a)
    no_cookie = untrusted_client.post("/api/video/captions/render", json={"fmt": "ass"})
    assert no_cookie.status_code == 403
    assert no_cookie.headers["X-Sharecut-Error-Code"] == "authz_denied"


def test_auto_reframe_route_with_empty_detections_uses_yunet_and_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.engines.video_face_yunet import FaceDetection, FaceLandmarks, Point2D
    from podcast_mcp.engines.video_reframe import SampledFrameDetections
    from podcast_mcp.services.media import _video_reframe_sample as sample_mod
    from podcast_mcp.services.media import video_reframe as vr_svc

    monkeypatch.setenv("PODCAST_VIDEO", "1")
    monkeypatch.delenv("PODCAST_MCP_YUNET_MODEL", raising=False)
    empty_cache = tmp_path / "empty_cache"
    monkeypatch.setattr(sample_mod, "_cache_root", lambda: empty_cache)

    proj_path = _save_project_fixture(tmp_path / "ep_route_yunet", with_video=True)
    client = _make_client(served_project=proj_path)

    # Empty detections with no model/file falls back without creating cache folders.
    fb = client.post(
        "/api/video/cameras/cam1/auto-reframe",
        params={"path": str(proj_path)},
        json={"detections": [], "aspect": "9:16"},
    )
    assert fb.status_code == 200
    fb_body = fb.json()
    assert fb_body["source"] == "fallback"
    assert fb_body["face_frames"] == 0
    assert not empty_cache.exists()

    # Empty detections with local YuNet detections reports source=="yunet".
    face = FaceDetection(
        x=0.18,
        y=0.28,
        width=0.14,
        height=0.24,
        score=0.95,
        landmarks=FaceLandmarks(
            right_eye=Point2D(0.22, 0.36),
            left_eye=Point2D(0.28, 0.36),
            nose_tip=Point2D(0.25, 0.41),
            right_mouth=Point2D(0.22, 0.45),
            left_mouth=Point2D(0.28, 0.45),
        ),
    )
    monkeypatch.setattr(
        vr_svc,
        "sample_camera_face_detections",
        lambda *_args, **_kwargs: (
            SampledFrameDetections(0.2, (face,)),
            SampledFrameDetections(0.5, (face,)),
        ),
    )
    yn = client.post(
        "/api/video/cameras/cam1/auto-reframe",
        params={"path": str(proj_path)},
        json={"detections": [], "aspect": "9:16"},
    )
    assert yn.status_code == 200
    yn_body = yn.json()
    assert yn_body["source"] == "yunet"
    assert yn_body["face_frames"] == 2
    assert abs(yn_body["cx"] - 0.25) < 0.04

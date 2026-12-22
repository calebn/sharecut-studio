"""Host HTTP route tests for the video overlay list and layout routes."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.routes import video_overlays as vo_routes
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    EpisodeProject,
    FrameBox,
    Overlay,
    Program,
    SourceRecording,
    Track,
    VideoStreamInfo,
    load_project,
    save_project,
)
from podcast_mcp.models.timeline import MediaAsset
from podcast_mcp.util import host_platform
from podcast_mcp.util.coded_error import CodedValueError

_ALL_ROUTE_SPECS: tuple[tuple[str, str, dict[str, Any] | None], ...] = (
    ("GET", "/api/video/overlays", None),
    (
        "POST",
        "/api/video/overlays/layout",
        {"t_sec": 2.0, "aspect": "16:9"},
    ),
)


def _save_project_fixture(workspace: Path, *, with_video: bool) -> Path:
    workspace.mkdir(parents=True, exist_ok=True)
    proj = EpisodeProject.create("Overlays Route Ep", str(workspace))
    proj.sources = [
        SourceRecording(
            id="lead",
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
        broll = workspace / "raw" / "overlays" / "broll_clip.mp4"
        broll.parent.mkdir(parents=True, exist_ok=True)
        broll.write_bytes(b"broll-bytes")
        still = workspace / "raw" / "overlays" / "slide.png"
        still.write_bytes(b"png-bytes")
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
                framing_default=FrameBox(aspect="16:9", cx=0.5, cy=0.5, zoom=1.0),
                media=[CameraMedia(id="m1", source_id="cam1_src")],
            )
        ]
        proj.timeline.program = Program()

    proj_path = workspace / "podcast.json"
    save_project(proj, proj_path)
    return proj_path


def _make_client(*, served_project: Path | None) -> TestClient:
    app = create_app(served_project=served_project)
    return TestClient(app)


def test_video_disabled_list_hidden_and_layout_403(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "0")
    proj_path = _save_project_fixture(tmp_path / "ep_off", with_video=True)
    client = _make_client(served_project=proj_path)

    listed = client.get("/api/video/overlays")
    assert listed.status_code == 200
    body = listed.json()
    assert body["visible"] is False
    assert body["overlays"] == []
    assert body["brand_template"] is None

    for method, url, payload in _ALL_ROUTE_SPECS[1:]:
        resp = client.request(method, url, json=payload)
        assert resp.status_code == 403, (method, url)
        assert resp.headers["X-Sharecut-Error-Code"] == "video_disabled"


def test_no_active_project_list_hidden_and_layout_400(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    client = _make_client(served_project=None)

    listed = client.get("/api/video/overlays")
    assert listed.status_code == 200
    assert listed.json()["visible"] is False
    assert listed.json()["overlays"] == []

    for method, url, payload in _ALL_ROUTE_SPECS[1:]:
        resp = client.request(method, url, json=payload)
        assert resp.status_code == 400, (method, url)
        assert resp.headers["X-Sharecut-Error-Code"] == "no_active_project"


def test_audio_only_project_list_hidden_and_layout_409(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_path = _save_project_fixture(tmp_path / "ep_audio", with_video=False)
    client = _make_client(served_project=proj_path)

    listed = client.get("/api/video/overlays")
    assert listed.status_code == 200
    body = listed.json()
    assert body["visible"] is False
    assert body["overlays"] == []
    assert body["brand_template"] is None

    for method, url, payload in _ALL_ROUTE_SPECS[1:]:
        resp = client.request(method, url, json=payload)
        assert resp.status_code == 409, (method, url)
        assert resp.headers["X-Sharecut-Error-Code"] == "no_video"


def test_list_and_layout_read_the_stored_overlays(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    workspace = tmp_path / "ep_read"
    proj_path = _save_project_fixture(workspace, with_video=True)
    project = load_project(proj_path)
    project.sources += [
        SourceRecording(id="asset_broll", path="raw/overlays/broll_clip.mp4"),
        SourceRecording(id="asset_still", path="raw/overlays/slide.png"),
    ]
    project.timeline.program.overlays = [
        Overlay(id="lt_host", kind="lower_third", start=2.0, end=8.0, ref="host"),
        Overlay(id="broll_1", kind="broll", start=10.0, end=20.0, ref="asset_broll", z=1),
        Overlay(
            id="still_cover",
            kind="still",
            start=12.0,
            end=18.0,
            ref="asset_still",
            z=2,
            framing={"9:16": FrameBox(aspect="9:16", cx=0.5, cy=0.4, zoom=1.2)},
        ),
    ]
    save_project(project, proj_path)
    client = _make_client(served_project=proj_path)

    # List overlays with explicit aspect/width/height
    listed = client.get(
        "/api/video/overlays",
        params={"path": str(proj_path), "aspect": "9:16", "width": 1080, "height": 1920},
    )
    assert listed.status_code == 200
    list_data = listed.json()
    assert list_data["visible"] is True
    assert list_data["total_count"] == 3
    assert list_data["counts_by_kind"] == {"broll": 1, "still": 1, "lower_third": 1}
    assert list_data["aspect"] == "9:16"
    assert list_data["width"] == 1080
    assert list_data["brand_template"]["name"] == "Default Brand"
    assert [o["media_path"] for o in list_data["overlays"]] == [
        None,
        "raw/overlays/broll_clip.mp4",
        "raw/overlays/slide.png",
    ]
    assert list_data["overlays"][2]["framing"]["9:16"]["zoom"] == 1.2
    assert str(workspace) not in listed.text

    # Layout plan at t_sec=13.0 (desktop rows vs phone single row with drop_conflicts)
    desktop_layout = client.post(
        "/api/video/overlays/layout",
        json={"t_sec": 13.0, "aspect": "16:9", "width": 1920, "height": 1080},
    )
    assert desktop_layout.status_code == 200
    dl = desktop_layout.json()
    assert dl["active_count"] == 2
    assert {item["overlay_id"] for item in dl["items"]} == {"broll_1", "still_cover"}

    phone_drop = client.post(
        "/api/video/overlays/layout",
        json={
            "t_sec": 13.0,
            "aspect": "9:16",
            "width": 1080,
            "height": 1920,
            "phone_single_row": True,
            "drop_phone_conflicts": True,
        },
    )
    assert phone_drop.status_code == 200
    assert phone_drop.json()["phone_single_row"] is True
    assert phone_drop.json()["active_count"] == 1

    lt_layout = client.post(
        "/api/video/overlays/layout",
        json={
            "t_sec": 4.0,
            "display_names": {"host": "Override Name"},
            "subtitles": {"host": "CEO"},
        },
    )
    assert lt_layout.status_code == 200
    assert lt_layout.json()["items"][0]["display_name"] == "Override Name"
    assert lt_layout.json()["items"][0]["subtitle"] == "CEO"


def test_a_layout_refusal_keeps_its_code_and_hides_host_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_path = _save_project_fixture(tmp_path / "ep_err", with_video=True)
    client = _make_client(served_project=proj_path)

    for message, detail in (
        ("Rows conflict", "Rows conflict"),
        (f"Conflict on {tmp_path}/raw/clip.mp4", "Request failed"),
    ):
        error = CodedValueError(message, code="invalid_arguments")
        monkeypatch.setattr(vo_routes, "plan_project_overlay_layout", Mock(side_effect=error))
        refused = client.post("/api/video/overlays/layout", json={"phone_single_row": True})
        assert refused.status_code == 400
        assert refused.headers["X-Sharecut-Error-Code"] == "invalid_arguments"
        assert refused.json()["detail"] == detail


def test_scrub_relpath(tmp_path: Path) -> None:
    workspace = (tmp_path / "ws").resolve()
    workspace.mkdir()
    inside = workspace / "raw" / "overlays" / "clip.mp4"
    outside = tmp_path / "outside" / "secret.png"

    assert vo_routes._scrub_relpath("", workspace) == ""
    assert vo_routes._scrub_relpath(str(inside), workspace) == "raw/overlays/clip.mp4"
    assert vo_routes._scrub_relpath(str(outside), workspace) == "secret.png"
    assert vo_routes._scrub_relpath("C:\\Users\\alice\\slide.png", workspace) == "slide.png"
    assert vo_routes._scrub_relpath("~/secret.png", workspace) == "secret.png"
    assert vo_routes._scrub_relpath("../escape/x.mp4", workspace) == "x.mp4"
    assert vo_routes._scrub_relpath("raw/overlays/slide.png", workspace) == "raw/overlays/slide.png"


@pytest.mark.parametrize(
    "raw_body", ['{"fit_mode": "stretch"}', '{"t_sec": NaN}', '{"width": 0}', '{"unexpected": 1}']
)
def test_hostile_request_payloads_rejected_422(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, raw_body: str
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_path = _save_project_fixture(tmp_path / "ep_422", with_video=True)
    client = _make_client(served_project=proj_path)

    resp = client.post(
        "/api/video/overlays/layout",
        content=raw_body,
        headers={"Content-Type": "application/json"},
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

    no_tok = remote_client.post("/api/video/overlays/layout", json={"t_sec": 0.0})
    assert no_tok.status_code == 403
    assert no_tok.headers["X-Sharecut-Error-Code"] == "authz_denied"

    guest_tok = remote_client.post(
        "/api/video/overlays/layout",
        json={"t_sec": 0.0},
        headers={"X-Podcast-Token": "guest-share-token"},
    )
    assert guest_tok.status_code == 403
    assert guest_tok.headers["X-Sharecut-Error-Code"] == "authz_denied"

    host_tok = remote_client.post(
        "/api/video/overlays/layout",
        json={"t_sec": 0.0},
        headers={"X-Podcast-Token": "host-secret-token"},
    )
    assert host_tok.status_code == 200
    assert host_tok.json()["active_count"] == 0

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
    no_cookie = untrusted_client.get("/api/video/overlays")
    assert no_cookie.status_code == 403
    assert no_cookie.headers["X-Sharecut-Error-Code"] == "authz_denied"

"""Host HTTP route tests for video overlays, lower thirds, layout, and ripple routes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.routes import video_overlays as vo_routes
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import (
    Camera,
    CameraMedia,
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

_ALL_ROUTE_SPECS: tuple[tuple[str, str, dict[str, Any] | None], ...] = (
    ("GET", "/api/video/overlays", None),
    (
        "POST",
        "/api/video/overlays",
        {
            "kind": "lower_third",
            "ref": "host",
            "start_sec": 1.0,
            "end_sec": 5.0,
        },
    ),
    (
        "PATCH",
        "/api/video/overlays/ov_missing",
        {"move_to_sec": 2.0},
    ),
    ("DELETE", "/api/video/overlays/ov_missing", None),
    (
        "POST",
        "/api/video/overlays/layout",
        {"t_sec": 2.0, "aspect": "16:9"},
    ),
    (
        "POST",
        "/api/video/overlays/ripple",
        {"edits": [{"start_sec": 0.0, "end_sec": 1.0}]},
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


def test_video_disabled_list_hidden_and_mutations_403(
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


def test_no_active_project_list_hidden_and_mutations_400(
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


def test_audio_only_project_list_hidden_and_mutations_409(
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


def test_overlay_crud_layout_and_ripple_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    workspace = tmp_path / "ep_crud"
    proj_path = _save_project_fixture(workspace, with_video=True)
    client = _make_client(served_project=proj_path)

    # 1. Add lower third with custom BrandTemplate
    add_lt = client.post(
        "/api/video/overlays",
        params={"path": str(proj_path)},
        json={
            "overlay_id": "lt_host",
            "kind": "lower_third",
            "ref": "host",
            "start_sec": 2.0,
            "end_sec": 8.0,
            "z": 0,
            "display_name": "Alice Host",
            "subtitle": "Founder",
            "alignment": "center",
            "template": {
                "name": "Show Brand",
                "font_family": "Space Grotesk",
                "primary_color": "#2563EB",
                "secondary_color": "#111827",
                "text_color": "#FFFFFF",
                "background_color": "#111827E6",
                "background_opacity": 0.9,
                "caption_style_preset": "bold",
                "corner_radius_px": 10,
                "lower_third_duration_sec": 4.0,
            },
        },
    )
    assert add_lt.status_code == 200
    lt_data = add_lt.json()
    assert lt_data["operation"] == "add"
    assert lt_data["overlay_id"] == "lt_host"
    assert lt_data["total_count"] == 1
    assert lt_data["overlay"]["media_path"] is None

    # 2. Add broll registering new workspace media_path + single FrameBox
    add_broll = client.post(
        "/api/video/overlays",
        json={
            "overlay_id": "broll_1",
            "kind": "broll",
            "ref": "asset_broll",
            "start_sec": 10.0,
            "end_sec": 20.0,
            "z": 1,
            "media_path": "raw/overlays/broll_clip.mp4",
            "framing": {"aspect": "16:9", "cx": 0.5, "cy": 0.5, "zoom": 1.1},
        },
    )
    assert add_broll.status_code == 200
    br_data = add_broll.json()
    assert br_data["registered_source_id"] == "asset_broll"
    assert br_data["overlay"]["media_path"] == "raw/overlays/broll_clip.mp4"
    assert str(workspace) not in add_broll.text

    # 3. Add still with dict[WireAspect, FrameBox]
    add_still = client.post(
        "/api/video/overlays",
        json={
            "overlay_id": "still_cover",
            "kind": "still",
            "ref": "asset_still",
            "start_sec": 12.0,
            "end_sec": 18.0,
            "z": 2,
            "media_path": "raw/overlays/slide.png",
            "framing": {
                "9:16": {"aspect": "9:16", "cx": 0.5, "cy": 0.4, "zoom": 1.2},
            },
        },
    )
    assert add_still.status_code == 200
    assert add_still.json()["total_count"] == 3

    # 4. List overlays with explicit aspect/width/height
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

    # 5. Update overlay (trim + framing update + clear_framing)
    trimmed = client.patch(
        "/api/video/overlays/broll_1",
        json={"start_sec": 11.0, "end_sec": 19.0},
    )
    assert trimmed.status_code == 200
    assert trimmed.json()["operation"] == "update"
    assert trimmed.json()["overlay"]["start_sec"] == pytest.approx(11.0)
    assert trimmed.json()["overlay"]["end_sec"] == pytest.approx(19.0)

    cleared = client.patch(
        "/api/video/overlays/broll_1",
        json={"clear_framing": True},
    )
    assert cleared.status_code == 200
    assert cleared.json()["overlay"]["framing"] is None

    # 6. Layout plan at t_sec=13.0 (desktop rows vs phone single row with drop_conflicts)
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

    # 7. Ripple across sequential cut + insert, and original-coordinate cut removing lt_host
    rip_seq = client.post(
        "/api/video/overlays/ripple",
        json={
            "edits": [
                {"start_sec": 0.0, "end_sec": 1.0},
                {"at_sec": 25.0, "delta_sec": 3.0},
            ],
            "coordinate_space": "sequential",
        },
    )
    assert rip_seq.status_code == 200
    assert rip_seq.json()["edit_count"] == 2

    rip_orig = client.post(
        "/api/video/overlays/ripple",
        json={
            "edits": [{"start_sec": 1.0, "end_sec": 9.0}],
            "coordinate_space": "original",
        },
    )
    assert rip_orig.status_code == 200
    assert rip_orig.json()["removed_ids"] == ["lt_host"]
    assert rip_orig.json()["remaining_count"] == 2

    # 8. Delete an existing overlay
    deleted = client.delete("/api/video/overlays/still_cover")
    assert deleted.status_code == 200
    assert deleted.json()["operation"] == "remove"
    assert deleted.json()["overlay"] is None
    assert deleted.json()["total_count"] == 1


def test_error_mapping_404_409_400_and_host_path_redaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    workspace = tmp_path / "ep_err"
    proj_path = _save_project_fixture(workspace, with_video=True)
    client = _make_client(served_project=proj_path)

    # 404 on missing media file inside workspace and on unknown overlay_id
    missing_media = client.post(
        "/api/video/overlays",
        json={
            "kind": "broll",
            "ref": "absent_broll",
            "start_sec": 1.0,
            "end_sec": 3.0,
            "media_path": "raw/overlays/does_not_exist.mp4",
        },
    )
    assert missing_media.status_code == 404
    assert missing_media.headers["X-Sharecut-Error-Code"] == "missing_media"

    absent_patch = client.patch("/api/video/overlays/missing_id", json={"move_to_sec": 2.0})
    assert absent_patch.status_code == 404
    assert absent_patch.headers["X-Sharecut-Error-Code"] == "overlay_absent"

    absent_delete = client.delete("/api/video/overlays/missing_id")
    assert absent_delete.status_code == 404
    assert absent_delete.headers["X-Sharecut-Error-Code"] == "overlay_absent"

    # 400 invalid_path on escaping media_path
    escape = client.post(
        "/api/video/overlays",
        json={
            "kind": "still",
            "ref": "bad_ref",
            "start_sec": 1.0,
            "end_sec": 3.0,
            "media_path": "../outside.png",
        },
    )
    assert escape.status_code == 400
    assert escape.headers["X-Sharecut-Error-Code"] == "invalid_path"

    # 409 conflict codes + host-path redaction
    monkeypatch.setattr(
        vo_routes,
        "add_project_overlay",
        lambda *_a, **_kw: (_ for _ in ()).throw(
            CodedValueError(f"Overlap on {tmp_path}/raw/clip.mp4", code="overlay_overlap")
        ),
    )
    overlap = client.post(
        "/api/video/overlays",
        json={"kind": "lower_third", "ref": "host", "start_sec": 1.0, "end_sec": 3.0},
    )
    assert overlap.status_code == 409
    assert overlap.headers["X-Sharecut-Error-Code"] == "overlay_overlap"
    assert overlap.json()["detail"] == "Request failed"

    monkeypatch.setattr(
        vo_routes,
        "plan_project_overlay_layout",
        lambda *_a, **_kw: (_ for _ in ()).throw(
            CodedValueError("Phone single row conflict", code="phone_single_row")
        ),
    )
    phone_conflict = client.post("/api/video/overlays/layout", json={"phone_single_row": True})
    assert phone_conflict.status_code == 409
    assert phone_conflict.headers["X-Sharecut-Error-Code"] == "phone_single_row"
    assert phone_conflict.json()["detail"] == "Phone single row conflict"


def test_scrub_relpath_and_framing_helpers(tmp_path: Path) -> None:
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
    assert vo_routes._framing_payload(None) is None


@pytest.mark.parametrize(
    ("method", "url", "raw_body"),
    [
        (
            "POST",
            "/api/video/overlays",
            json.dumps({"kind": "audio", "ref": "x", "start_sec": 0.0, "end_sec": 2.0}),
        ),
        (
            "POST",
            "/api/video/overlays",
            json.dumps({"kind": "lower_third", "ref": "host", "start_sec": True, "end_sec": 2.0}),
        ),
        (
            "POST",
            "/api/video/overlays",
            '{"kind":"lower_third","ref":"host","start_sec":0.0,"end_sec":NaN}',
        ),
        (
            "POST",
            "/api/video/overlays",
            json.dumps(
                {
                    "kind": "lower_third",
                    "ref": "host",
                    "start_sec": 0.0,
                    "end_sec": 2.0,
                    "unexpected": 1,
                }
            ),
        ),
        (
            "PATCH",
            "/api/video/overlays/ov1",
            json.dumps({"clear_framing": "yes"}),
        ),
        (
            "PATCH",
            "/api/video/overlays/ov1",
            json.dumps({"width": 0}),
        ),
        (
            "POST",
            "/api/video/overlays/layout",
            json.dumps({"fit_mode": "stretch"}),
        ),
        (
            "POST",
            "/api/video/overlays/ripple",
            json.dumps({"coordinate_space": "invalid"}),
        ),
        (
            "POST",
            "/api/video/overlays/ripple",
            json.dumps({"edits": [{"start_sec": 1.0, "end_sec": 2.0, "at_sec": 3.0}]}),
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

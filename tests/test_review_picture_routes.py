"""Route tests for GET/HEAD /api/review/{token}/picture/{quick_fp}/{asset_path:path}."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.server import create_app
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    MediaStorage,
    Shot,
    SourceRecording,
    Track,
    VideoStreamInfo,
    load_project,
    save_project,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.review_shares import create_listen_share
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import CAP_PLAY
from podcast_mcp.services.media import VideoProxyService

FP_A = "aaaa1111bbbb2222"
FP_OTHER = "cccc3333dddd4444"


def _dist(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    dist.mkdir(exist_ok=True)
    (dist / "index.html").write_text("<html><body>Studio</body></html>", encoding="utf-8")
    return dist


def _seed_camera_episode(minimal_project: Path, sample_wav: Path, *, with_camera: bool = True):
    proj = load_project(minimal_project)
    ws_dir = Path(proj.workspace_dir)
    art = ws_dir / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())

    if with_camera:
        (ws_dir / "raw").mkdir(parents=True, exist_ok=True)
        (ws_dir / "raw" / "cam_a.mp4").write_bytes(b"cam-a")
        proj.timeline.tracks = [Track(id="t1", label="Host")]
        proj.sources.append(
            SourceRecording(
                id="src_cam_a",
                label="Cam A",
                path="raw/cam_a.mp4",
                duration_sec=10.0,
                video=VideoStreamInfo(
                    codec="h264",
                    width=1920,
                    height=1080,
                    fps_num=30,
                    fps_den=1,
                    duration_sec=10.0,
                ),
                storage=MediaStorage(mode="copy", quick_fp=FP_A),
            )
        )
        proj.timeline.cameras = [
            Camera(
                id="cam_a",
                label="Cam A",
                follows_track_id="t1",
                media=[CameraMedia(id="cm_a", source_id="src_cam_a")],
            )
        ]
        proj.timeline.program.shots = [Shot(id="sh_1", start=0.0, end=10.0, cam="cam_a")]

    save_project(proj, minimal_project)
    return ProjectWorkspace.open(minimal_project)


def _populate_cache(ws: ProjectWorkspace) -> Path:
    cache_root = VideoProxyService(ws.path.parent).cache_location().cache_root
    entry = cache_root / FP_A
    for rel, payload in (
        ("proxies/360p/seg_00000.mp4", b"0123456789abcdefghijklmnopqrstuvwxyz"),
        ("proxies/540p/seg_00000.mp4", b"540p-payload-bytes"),
        ("proxies/1080p/seg_00000.mp4", b"local-1080p-only"),
        ("proxies/360p/part-seg_00001.mp4", b"staging-bytes"),
        ("sprites/sheet_0000.jpg", b"\xff\xd8sprite"),
        ("stills/still_0000001000.jpg", b"\xff\xd8still-jpg"),
        ("stills/frame.png", b"\x89PNG\r\n\x1a\nframe"),
    ):
        target = entry / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
    return cache_root


def test_review_picture_gate_auth_range_head_and_bucket_allowlist(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    ws = _seed_camera_episode(minimal_project, sample_wav, with_camera=True)
    cache_root = _populate_cache(ws)
    ver = ReviewService(ws).publish(label="Guest v1")
    token = ShareService(ws).create(review_version_id=ver["id"])["token"]
    listen = create_listen_share(ws.project, review_version_id=ver["id"])

    client = TestClient(create_app(static_dir=_dist(tmp_path)))

    # 1. PODCAST_VIDEO=0 / unset blocks both GET and HEAD with 403 video_disabled.
    monkeypatch.delenv("PODCAST_VIDEO", raising=False)
    off_get = client.get(f"/api/review/{token}/picture/{FP_A}/proxies/360p/seg_00000.mp4")
    off_head = client.head(f"/api/review/{token}/picture/{FP_A}/proxies/360p/seg_00000.mp4")
    assert off_get.status_code == 403
    assert off_get.headers.get("x-sharecut-error-code") == "video_disabled"
    assert off_head.status_code == 403

    monkeypatch.setenv("PODCAST_VIDEO", "1")

    # 2. Deliver Listen links and unknown/revoked tokens are refused without leaking host paths.
    listen_res = client.get(
        f"/api/review/{listen['token']}/picture/{FP_A}/proxies/360p/seg_00000.mp4"
    )
    assert listen_res.status_code == 403
    assert listen_res.headers.get("x-sharecut-error-code") == "deliver_listen_forbidden"

    bad_tok = client.get(f"/api/review/not-a-valid-token/picture/{FP_A}/proxies/360p/seg_00000.mp4")
    assert bad_tok.status_code == 404

    # 3. Unknown / cross-episode quick_fp returns 404 cleanly.
    other_fp = client.get(f"/api/review/{token}/picture/{FP_OTHER}/proxies/360p/seg_00000.mp4")
    assert other_fp.status_code == 404
    assert str(ws.path.parent) not in other_fp.text
    assert str(cache_root) not in other_fp.text

    # 4. 1080p local proxies and sprites are blocked (403); temp/part- and traversal return 400.
    res_1080 = client.get(f"/api/review/{token}/picture/{FP_A}/proxies/1080p/seg_00000.mp4")
    assert res_1080.status_code == 403
    assert str(cache_root) not in res_1080.text

    res_sprite = client.get(f"/api/review/{token}/picture/{FP_A}/sprites/sheet_0000.jpg")
    assert res_sprite.status_code == 403

    res_part = client.get(f"/api/review/{token}/picture/{FP_A}/proxies/360p/part-seg_00001.mp4")
    assert res_part.status_code == 400

    res_trav = client.get(f"/api/review/{token}/picture/{FP_A}/proxies/360p/..%2F..%2Fsecret.mp4")
    assert res_trav.status_code in (400, 404)
    assert str(ws.path.parent) not in res_trav.text

    res_missing = client.get(f"/api/review/{token}/picture/{FP_A}/stills/missing.jpg")
    assert res_missing.status_code == 404

    outside = tmp_path / "host_secret.jpg"
    outside.write_bytes(b"host-secret")
    (cache_root / FP_A / "stills" / "symlink.jpg").symlink_to(outside)
    res_sym = client.get(f"/api/review/{token}/picture/{FP_A}/stills/symlink.jpg")
    assert res_sym.status_code == 400

    # 5. Valid 360p/540p MP4 streaming: 200, byte-range 206, HEAD, and headers.
    expected_360 = b"0123456789abcdefghijklmnopqrstuvwxyz"
    res_360 = client.get(f"/api/review/{token}/picture/{FP_A}/proxies/360p/seg_00000.mp4")
    assert res_360.status_code == 200
    assert res_360.content == expected_360
    assert res_360.headers["content-type"] == "video/mp4"
    assert res_360.headers["accept-ranges"] == "bytes"
    assert res_360.headers["x-content-type-options"] == "nosniff"
    assert res_360.headers["cache-control"] == "private, max-age=300"

    res_540 = client.get(f"/api/review/{token}/picture/{FP_A}/proxies/540p/seg_00000.mp4")
    assert res_540.status_code == 200
    assert res_540.content == b"540p-payload-bytes"

    res_range = client.get(
        f"/api/review/{token}/picture/{FP_A}/proxies/360p/seg_00000.mp4",
        headers={"Range": "bytes=0-15"},
    )
    assert res_range.status_code == 206
    assert res_range.content == expected_360[:16]
    assert res_range.headers["content-range"] == f"bytes 0-15/{len(expected_360)}"

    res_head = client.head(f"/api/review/{token}/picture/{FP_A}/proxies/360p/seg_00000.mp4")
    assert res_head.status_code == 200
    assert res_head.content == b""
    assert int(res_head.headers["content-length"]) == len(expected_360)
    assert res_head.headers["x-content-type-options"] == "nosniff"

    # 6. Valid stills (.jpg and .png).
    res_jpg = client.get(f"/api/review/{token}/picture/{FP_A}/stills/still_0000001000.jpg")
    assert res_jpg.status_code == 200
    assert res_jpg.headers["content-type"] == "image/jpeg"
    assert res_jpg.content == b"\xff\xd8still-jpg"

    res_png = client.get(f"/api/review/{token}/picture/{FP_A}/stills/frame.png")
    assert res_png.status_code == 200
    assert res_png.headers["content-type"] == "image/png"
    assert res_png.content == b"\x89PNG\r\n\x1a\nframe"


def test_review_picture_requires_view_cap_and_cameras(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import podcast_mcp.gui.routes.review_share as review_share

    monkeypatch.setenv("PODCAST_VIDEO", "1")
    ws = _seed_camera_episode(minimal_project, sample_wav, with_camera=False)
    ver = ReviewService(ws).publish(label="Audio Only")
    token = ShareService(ws).create(review_version_id=ver["id"])["token"]
    client = TestClient(create_app(static_dir=_dist(tmp_path)))

    # Audio-only project with no cameras returns 404 cleanly.
    no_cam = client.get(f"/api/review/{token}/picture/{FP_A}/proxies/360p/seg_00000.mp4")
    assert no_cam.status_code == 404
    assert str(ws.path.parent) not in no_cam.text

    # Token missing CAP_VIEW is refused with 403 share_capability_required.
    monkeypatch.setattr(
        review_share,
        "check_share_token",
        lambda tok, **_kw: {"token": tok, "kind": "review", "capabilities": [CAP_PLAY]},
    )
    no_view = client.get(f"/api/review/{token}/picture/{FP_A}/proxies/360p/seg_00000.mp4")
    assert no_view.status_code == 403
    assert no_view.headers.get("x-sharecut-error-code") == "share_capability_required"

"""Route tests for GET/HEAD /api/review/{token}/picture/{quick_fp}/{asset_path:path}."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.video_fixtures import follow_whole_lane

from podcast_mcp.engines.video_cache import ensure_cache_entry
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    FrameBox,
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
from podcast_mcp.services.collaboration.review_shares import create_listen_share, shares_path
from podcast_mcp.services.collaboration.review_versions import (
    TIMELINE_SNAPSHOT_NAME,
    review_artifacts_dir,
)
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import CAP_PLAY
from podcast_mcp.services.collaboration.share_pause import set_share_paused
from podcast_mcp.services.collaboration.share_registry import get_share_registry
from podcast_mcp.services.collaboration.tunnel_http import relayed_headers
from podcast_mcp.services.media import VideoProxyService
from podcast_mcp.services.remote_mcp.limits import (
    get_host_limiters,
    reset_host_limiters_for_tests,
)
from podcast_mcp.util.proxy_paths import VIDEO_SPENT_HEADER

FP_A = "aaaa1111bbbb2222"
FP_OTHER = "cccc3333dddd4444"


def _dist(tmp_path: Path) -> Path:
    dist = tmp_path / "dist"
    dist.mkdir(exist_ok=True)
    (dist / "index.html").write_text("<html><body>Studio</body></html>", encoding="utf-8")
    return dist


def _seed_camera_episode(
    minimal_project: Path, sample_wav: Path, *, with_camera: bool = True
) -> ProjectWorkspace:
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
        follow_whole_lane(proj, offsets={"cm_a": 0.0})

    save_project(proj, minimal_project)
    return ProjectWorkspace.open(minimal_project)


def _populate_cache(ws: ProjectWorkspace) -> Path:
    cache_root = VideoProxyService(ws.path.parent).cache_location().cache_root
    entry = ensure_cache_entry(cache_root, FP_A)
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

    res_jpg = client.get(f"/api/review/{token}/picture/{FP_A}/stills/still_0000001000.jpg")
    assert res_jpg.status_code == 200
    assert res_jpg.headers["content-type"] == "image/jpeg"
    assert res_jpg.content == b"\xff\xd8still-jpg"

    res_png = client.get(f"/api/review/{token}/picture/{FP_A}/stills/frame.png")
    assert res_png.status_code == 403


def test_review_picture_requires_view_cap_and_cameras(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import podcast_mcp.gui.routes.review_picture as review_picture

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
        review_picture,
        "check_share_token",
        lambda tok, **_kw: {"token": tok, "kind": "review", "capabilities": [CAP_PLAY]},
    )
    no_view = client.get(f"/api/review/{token}/picture/{FP_A}/proxies/360p/seg_00000.mp4")
    assert no_view.status_code == 403
    assert no_view.headers.get("x-sharecut-error-code") == "share_capability_required"


def test_review_project_populates_sanitized_review_picture_and_fetches_every_uri(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import json

    from podcast_mcp.services.collaboration import share_project_view
    from podcast_mcp.services.collaboration.review_versions import (
        TIMELINE_SNAPSHOT_FORMAT,
        TIMELINE_SNAPSHOT_NAME,
        review_artifacts_dir,
    )

    ws = _seed_camera_episode(minimal_project, sample_wav, with_camera=True)
    cache_root = _populate_cache(ws)
    ver = ReviewService(ws).publish(label="Picture v1")
    snap_dir = review_artifacts_dir(ws.project) / str(ver["id"])
    snap_dir.mkdir(parents=True, exist_ok=True)
    (snap_dir / TIMELINE_SNAPSHOT_NAME).write_text(
        json.dumps({"format": TIMELINE_SNAPSHOT_FORMAT, "view": {"timeline_duration_sec": 10.0}})
    )

    live_share = ShareService(ws).create(review_version_id=ver["id"], follow_latest=True)
    frozen_share = ShareService(ws).create(review_version_id=ver["id"], follow_latest=False)
    listen_share = create_listen_share(ws.project, review_version_id=ver["id"])
    no_view_share = ShareService(ws).create(
        review_version_id=ver["id"], capabilities=[CAP_PLAY], follow_latest=True
    )
    client = TestClient(create_app(static_dir=_dist(tmp_path)))

    # 1. PODCAST_VIDEO=0 omits review_picture.
    monkeypatch.delenv("PODCAST_VIDEO", raising=False)
    off_res = client.get(f"/api/review/{live_share['token']}/project")
    assert off_res.status_code == 200
    assert off_res.json()["video_enabled"] is False
    assert off_res.json()["review_picture"] is None
    assert "review_picture" not in share_project_view(live_share["token"])

    # 2. PODCAST_VIDEO=1: Deliver Listen and missing-view links still omit review_picture.
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    listen_res = client.get(f"/api/review/{listen_share['token']}/project")
    assert listen_res.status_code == 200
    assert listen_res.json()["review_picture"] is None
    assert "review_picture" not in share_project_view(listen_share["token"])

    no_view_res = client.get(f"/api/review/{no_view_share['token']}/project")
    assert no_view_res.status_code == 200
    assert no_view_res.json()["review_picture"] is None

    # 3. Live review share emits ONLY 360p/540p/stills and every URI returns real 200 + 206 bytes.
    live_res = client.get(f"/api/review/{live_share['token']}/project")
    assert live_res.status_code == 200
    pic = live_res.json()["review_picture"]
    assert pic is not None
    assert pic["enabled"] is True
    assert pic["deliver_listen"] is False
    assert pic["cameraId"] == "cam_a"
    assert pic["aspectRatio"] == "16:9"
    assert "pinnedVersion" not in pic
    assert "egressBudget" not in pic
    assert "frozenManifest" not in pic["versionedManifests"]
    entries = pic["manifest"]["entries"]
    tiers = {e["tier"] for e in entries}
    assert tiers == {"proxy_360p", "proxy_540p", "full_res_still"}
    assert str(cache_root) not in str(pic)
    assert str(ws.path.parent) not in str(pic)
    for entry in entries:
        uri = entry["uri"]
        assert "1080p" not in uri and "sprites" not in uri and "part-" not in uri
        assert uri.startswith(f"/api/review/{live_share['token']}/picture/{FP_A}/")
        full = client.get(uri)
        assert full.status_code == 200
        assert len(full.content) == entry["bytes"]
        ranged = client.get(uri, headers={"Range": "bytes=0-3"})
        assert ranged.status_code == 206
        assert ranged.content == full.content[:4]

    # 4. Pinned/frozen review share emits pinnedVersion + frozenManifest cleanly.
    frozen_res = client.get(f"/api/review/{frozen_share['token']}/project")
    assert frozen_res.status_code == 200
    frozen_body = frozen_res.json()
    assert frozen_body["frozen_review_view"] is True
    fpic = frozen_body["review_picture"]
    assert fpic["pinnedVersion"]["versionId"] == ver["id"]
    assert fpic["pinnedVersion"]["manifestVersion"] == fpic["manifest"]["manifestVersion"]
    assert "frozenManifest" in fpic["versionedManifests"]
    assert "liveManifest" not in fpic["versionedManifests"]
    for entry in fpic["manifest"]["entries"]:
        assert client.get(entry["uri"]).status_code == 200


def test_review_project_omits_review_picture_on_audio_only_episode(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    ws = _seed_camera_episode(minimal_project, sample_wav, with_camera=False)
    ver = ReviewService(ws).publish(label="Audio Only")
    token = ShareService(ws).create(review_version_id=ver["id"])["token"]
    client = TestClient(create_app(static_dir=_dist(tmp_path)))

    res = client.get(f"/api/review/{token}/project")
    assert res.status_code == 200
    assert res.json()["video_enabled"] is True
    assert res.json()["review_picture"] is None


def test_openapi_schema_preserves_nested_guest_review_picture_models() -> None:
    app = create_app()
    schemas = app.openapi()["components"]["schemas"]
    assert "GuestReviewPictureResponse" in schemas
    assert "GuestReviewPictureManifestResponse" in schemas
    assert "GuestReviewPictureManifestEntryResponse" in schemas
    assert "GuestReviewPicturePinnedVersionResponse" in schemas
    assert "GuestReviewPictureVersionedManifestsResponse" in schemas
    props = schemas["GuestReviewPictureResponse"]["properties"]
    assert set(props) >= {
        "enabled",
        "deliver_listen",
        "manifest",
        "pinnedVersion",
        "versionedManifests",
        "cameraId",
        "aspectRatio",
        "egressBudget",
        "egressExhausted",
    }


def test_review_project_emits_canonical_aspect_ratio_over_http(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    ws = _seed_camera_episode(minimal_project, sample_wav, with_camera=True)
    _populate_cache(ws)
    proj = load_project(ws.path)
    source = proj.source_by_id("src_cam_a")
    assert source is not None and source.video is not None
    source.video.rotation = 90
    save_project(proj, ws.path)
    ws = ProjectWorkspace.open(ws.path)
    ver = ReviewService(ws).publish(label="Portrait Cam")
    token = ShareService(ws).create(review_version_id=ver["id"], follow_latest=True)["token"]
    client = TestClient(create_app(static_dir=_dist(tmp_path)))

    res_rot = client.get(f"/api/review/{token}/project")
    assert res_rot.status_code == 200
    assert res_rot.json()["review_picture"]["aspectRatio"] == "9:16"

    proj_after = load_project(ws.path)
    proj_after.timeline.cameras[0].framing = {"16:9": FrameBox(aspect="16:9")}
    save_project(proj_after, ws.path)
    res_framed = client.get(f"/api/review/{token}/project")
    assert res_framed.status_code == 200
    assert res_framed.json()["review_picture"]["aspectRatio"] == "16:9"


def _pictures(client: TestClient, token: str) -> list[tuple[float, float, float]] | None:
    """(timeline start, timeline end, second inside the file) of each 540p entry."""
    res = client.get(f"/api/review/{token}/project")
    assert res.status_code == 200
    picture = res.json()["review_picture"]
    if picture is None:
        return None
    return [
        (e["startSec"], e["endSec"], e.get("mediaStartSec", 0.0))
        for e in picture["manifest"]["entries"]
        if e["tier"] == "proxy_540p"
    ]


def test_published_and_paused_links_keep_their_picture_through_later_edits(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    ws = _seed_camera_episode(minimal_project, sample_wav)
    _populate_cache(ws)
    ver = ReviewService(ws).publish(label="Cut 1")
    shares = ShareService(ws)
    pinned = shares.create(review_version_id=ver["id"], follow_latest=False)["token"]
    live = shares.create(review_version_id=ver["id"], follow_latest=True)["token"]
    paused = shares.create(review_version_id=ver["id"], follow_latest=True)["token"]
    set_share_paused(ws, paused, paused=True)
    client = TestClient(create_app(static_dir=_dist(tmp_path)))
    published = [(0.0, 10.0, 0.0)]
    assert [_pictures(client, t) for t in (pinned, live, paused)] == [published] * 3

    proj = load_project(ws.path)
    clip = proj.timeline.clips[0]
    clip.source_start = 4.0
    save_project(proj, ws.path)
    assert _pictures(client, live) == [(0.0, 6.0, 4.0)]
    assert [_pictures(client, t) for t in (pinned, paused)] == [published] * 2

    proj = load_project(ws.path)
    proj.timeline.cameras = []
    proj.timeline.program.shots = []
    save_project(proj, ws.path)
    assert _pictures(client, live) is None
    assert [_pictures(client, t) for t in (pinned, paused)] == [published] * 2
    asset = f"picture/{FP_A}/proxies/540p/seg_00000.mp4"
    assert client.get(f"/api/review/{live}/{asset}").status_code == 404
    for token in (pinned, paused):
        assert client.get(f"/api/review/{token}/{asset}").content == b"540p-payload-bytes"
        other = asset.replace(FP_A, FP_OTHER)
        assert client.get(f"/api/review/{token}/{other}").status_code == 404


@pytest.mark.parametrize(
    ("stored", "expected"),
    [
        pytest.param(None, [(0.0, 6.0, 4.0)], id="published-before-plans-existed"),
        pytest.param({"files": {}, "pieces": [["x"]], "aspects": {}}, None, id="damaged"),
        pytest.param(
            {"files": {"m": [FP_A, 10**400]}, "pieces": [], "aspects": {}}, None, id="overflow"
        ),
    ],
)
def test_a_version_without_a_readable_plan_still_opens(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    stored: dict[str, Any] | None,
    expected: list[tuple[float, float, float]] | None,
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    ws = _seed_camera_episode(minimal_project, sample_wav)
    _populate_cache(ws)
    ver = ReviewService(ws).publish(label="Cut 1")
    token = ShareService(ws).create(review_version_id=ver["id"], follow_latest=False)["token"]
    timeline = review_artifacts_dir(ws.project) / str(ver["id"]) / TIMELINE_SNAPSHOT_NAME
    snapshot = json.loads(timeline.read_text())
    del snapshot["picture"]
    if stored is not None:
        snapshot["picture"] = stored
    timeline.write_text(json.dumps(snapshot))
    proj = load_project(ws.path)
    proj.timeline.clips[0].source_start = 4.0
    save_project(proj, ws.path)

    assert _pictures(TestClient(create_app(static_dir=_dist(tmp_path))), token) == expected


def _swap_camera_file(ws: ProjectWorkspace, quick_fp: str) -> None:
    proj = load_project(ws.path)
    camera_file = next(src for src in proj.sources if src.id == "src_cam_a")
    camera_file.storage = MediaStorage(mode="copy", quick_fp=quick_fp)
    save_project(proj, ws.path)


@pytest.fixture
def swapped_link(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> tuple[ProjectWorkspace, str, TestClient]:
    """A published link, and an edit whose camera has another file since."""
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    ws = _seed_camera_episode(minimal_project, sample_wav)
    _populate_cache(ws)
    ver = ReviewService(ws).publish(label="Cut 1")
    token = ShareService(ws).create(review_version_id=ver["id"], follow_latest=False)["token"]
    _swap_camera_file(ws, FP_OTHER)
    return ws, token, TestClient(create_app(static_dir=_dist(tmp_path), served_project=ws.path))


def _clear_cache(client: TestClient) -> list[str]:
    """What the status offered to clear must be what clearing removed."""
    offered = client.get("/api/video/storage").json()["reclaimable_bytes"]
    res = client.post("/api/video/storage/evict", json={"target_bytes": 0})
    assert res.status_code == 200
    assert res.json()["bytes_freed"] == offered
    evicted: list[str] = res.json()["evicted_quick_fps"]
    return evicted


def test_clearing_the_cache_keeps_what_a_published_link_still_shows(
    swapped_link: tuple[ProjectWorkspace, str, TestClient],
) -> None:
    ws, token, client = swapped_link
    assert _clear_cache(client) == []
    assert _pictures(client, token) == [(0.0, 10.0, 0.0)]
    ShareService(ws).revoke(token)
    assert _clear_cache(client) == [FP_A]


def test_clearing_the_cache_spares_a_link_whose_revoke_can_be_undone(
    swapped_link: tuple[ProjectWorkspace, str, TestClient],
) -> None:
    ws, token, client = swapped_link
    revoked = datetime.now(UTC)
    shares = ShareService(ws)
    shares.revoke(token, restorable_for=10.0, now=revoked)
    assert _clear_cache(client) == []
    shares.restore(token, now=revoked + timedelta(seconds=5))
    assert _pictures(client, token) == [(0.0, 10.0, 0.0)]

    shares.revoke(token, restorable_for=10.0, now=revoked - timedelta(seconds=60))
    assert _clear_cache(client) == [FP_A]


def test_a_link_to_the_latest_edit_holds_only_what_it_was_paused_on(
    swapped_link: tuple[ProjectWorkspace, str, TestClient],
) -> None:
    ws, token, client = swapped_link
    shares = ShareService(ws)
    version = str(ws.project.review.versions[-1].id)
    latest = shares.create(review_version_id=version, follow_latest=True)["token"]
    shares.revoke(token)
    ws = ProjectWorkspace.open(ws.path)
    assert ReviewService(ws).shared_picture_files() == frozenset()
    assert _clear_cache(client) == [FP_A]

    set_share_paused(ws, latest, paused=True)
    _swap_camera_file(ws, "eeee5555ffff6666")
    assert ReviewService(ProjectWorkspace.open(ws.path)).shared_picture_files() == {FP_OTHER}


def test_clearing_the_cache_goes_by_the_links_that_open(
    swapped_link: tuple[ProjectWorkspace, str, TestClient],
) -> None:
    ws, token, client = swapped_link
    shares_path(ws.project).unlink()
    assert _clear_cache(client) == []
    assert _pictures(client, token) == [(0.0, 10.0, 0.0)]


def test_a_link_this_computer_does_not_know_holds_no_previews(
    swapped_link: tuple[ProjectWorkspace, str, TestClient],
) -> None:
    _ws, token, client = swapped_link
    get_share_registry().release_claim(token)
    assert _clear_cache(client) == [FP_A]


def test_a_camera_added_later_stays_off_links_published_without_one(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    ws = _seed_camera_episode(minimal_project, sample_wav, with_camera=False)
    ver = ReviewService(ws).publish(label="Audio cut")
    shares = ShareService(ws)
    pinned = shares.create(review_version_id=ver["id"], follow_latest=False)["token"]
    live = shares.create(review_version_id=ver["id"], follow_latest=True)["token"]
    paused = shares.create(review_version_id=ver["id"], follow_latest=True)["token"]
    set_share_paused(ws, paused, paused=True)
    _populate_cache(_seed_camera_episode(minimal_project, sample_wav))
    client = TestClient(create_app(static_dir=_dist(tmp_path)))

    assert _pictures(client, live) == [(0.0, 10.0, 0.0)]
    asset = f"picture/{FP_A}/proxies/540p/seg_00000.mp4"
    for token in (pinned, paused):
        assert _pictures(client, token) is None
        assert client.get(f"/api/review/{token}/{asset}").status_code == 404


def test_every_link_stops_video_once_only_sounds_part_of_the_month_is_left(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    monkeypatch.setenv("PODCAST_RATE_LIMIT", "0")
    ws = _seed_camera_episode(minimal_project, sample_wav, with_camera=True)
    _populate_cache(ws)
    ver = ReviewService(ws).publish(label="Guest v1")
    token = ShareService(ws).create(review_version_id=ver["id"])["token"]
    client = TestClient(create_app(static_dir=_dist(tmp_path)))
    base = f"/api/review/{token}"
    video = f"{base}/picture/{FP_A}/proxies/360p/seg_00000.mp4"
    spent = relayed_headers({}, video_spent=True)

    refused = client.get(video, headers=spent)
    assert (refused.status_code, refused.headers["retry-after"]) == (429, "3600")
    picture = client.get(f"{base}/project", headers=spent).json()["review_picture"]
    assert picture["egressExhausted"] is True
    still = f"{base}/picture/{FP_A}/stills/still_0000001000.jpg"
    assert client.get(still, headers=spent).status_code == 200
    assert client.get(f"{base}/audio", headers=spent).status_code == 200

    # The month is the relay's: a guest who comes straight to this computer uses none of it.
    for headers in (relayed_headers({}, video_spent=False), {VIDEO_SPENT_HEADER: "1"}):
        assert client.get(video, headers=headers).status_code == 200
        assert (
            not client.get(f"{base}/project", headers=headers)
            .json()["review_picture"]
            .get("egressExhausted")
        )


def test_a_link_that_sent_its_share_of_video_keeps_stills_and_sound(
    request: pytest.FixtureRequest,
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Any,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    monkeypatch.setenv("PODCAST_REVIEW_PICTURE_BYTES_BURST", "40")
    monkeypatch.setenv("PODCAST_REVIEW_PICTURE_BYTES_RPM", "0")
    request.addfinalizer(reset_host_limiters_for_tests)
    reset_host_limiters_for_tests()
    ws = _seed_camera_episode(minimal_project, sample_wav, with_camera=True)
    _populate_cache(ws)
    shares = ShareService(ws)
    ver = ReviewService(ws).publish(label="Guest v1")
    token, other = (shares.create(review_version_id=ver["id"])["token"] for _ in range(2))
    client = TestClient(create_app(static_dir=_dist(tmp_path)))
    video = f"picture/{FP_A}/proxies/360p/seg_00000.mp4"

    def picture() -> dict[str, Any]:
        return client.get(f"/api/review/{token}/project").json()["review_picture"]

    # A request for part of a file counts that part, and HEAD counts nothing.
    for _ in range(2):
        part = client.get(f"/api/review/{token}/{video}", headers={"Range": "bytes=0-15"})
        assert part.status_code == 206
        assert client.head(f"/api/review/{token}/{video}").status_code == 200
    assert not picture().get("egressExhausted")
    assert client.get(f"/api/review/{token}/{video}").status_code == 200

    gate = get_host_limiters().review_picture_concurrent
    assert all(gate.try_enter(token).allowed for _ in range(gate.limit)), "every slot is free"
    assert all(gate.try_enter(other).allowed for _ in range(gate.limit))
    busy = client.get(f"/api/review/{other}/{video}")
    assert busy.status_code == 429 and "review_picture_concurrent" in busy.text
    assert client.get(f"/api/review/{other}/audio").status_code == 200, "sound has its own places"
    gate.reset()

    refused = client.get(f"/api/review/{token}/{video}")
    assert refused.status_code == 429
    assert int(refused.headers["retry-after"]) >= 1
    assert picture()["egressExhausted"] is True
    still = f"/api/review/{token}/picture/{FP_A}/stills/still_0000001000.jpg"
    assert client.get(still).status_code == 200
    assert client.get(f"/api/review/{token}/audio").status_code == 200
    assert client.get(f"/api/review/{other}/{video}").status_code == 200

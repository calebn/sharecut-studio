"""Host HTTP route tests for video camera import, listing, relink, and sync (#6190)."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.engines.video_ingest_plan import VolumeCapabilities
from podcast_mcp.gui.routes import video_ingest as vi_routes
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import EpisodeProject, SourceRecording, Track, save_project
from podcast_mcp.models.timeline import MediaAsset, TrackRole
from podcast_mcp.models.video import Camera, CameraMedia, MediaStorage, VideoStreamInfo
from podcast_mcp.services.media import (
    ImportVideoCameraResult,
    SyncCameraResult,
    SyncEvidence,
    VideoImportOptions,
)
from podcast_mcp.util import host_platform
from podcast_mcp.util.coded_error import CodedValueError

COPY_VOLUME = VolumeCapabilities(
    supports_clone=False, is_local_fixed=True, is_same_volume=False, free_bytes=10**12
)
FULL_VOLUME = VolumeCapabilities(
    supports_clone=False, is_local_fixed=True, is_same_volume=False, free_bytes=0
)


def _fake_probe(codec: str = "h264", duration: str = "12.0") -> Callable[[Path], dict[str, Any]]:
    def _probe(_path: Path) -> dict[str, Any]:
        return {
            "streams": [
                {
                    "index": 0,
                    "codec_type": "video",
                    "codec_name": codec,
                    "width": 1920,
                    "height": 1080,
                    "r_frame_rate": "30000/1001",
                    "avg_frame_rate": "30000/1001",
                    "pix_fmt": "yuv420p",
                    "color_transfer": "bt709",
                    "duration": duration,
                },
                {
                    "index": 1,
                    "codec_type": "audio",
                    "codec_name": "aac",
                    "sample_rate": "48000",
                    "channels": 2,
                },
            ],
            "format": {"start_time": "0.0"},
        }

    return _probe


def _volume(_src: Path, _dest: Path) -> VolumeCapabilities:
    return COPY_VOLUME


def _full_volume(_src: Path, _dest: Path) -> VolumeCapabilities:
    return FULL_VOLUME


def _save_audio_project(workspace: Path) -> Path:
    workspace.mkdir(parents=True, exist_ok=True)
    proj = EpisodeProject.create("Audio Episode", str(workspace))
    proj.sources = [
        SourceRecording(
            id="lead", path="raw/lead.wav", speaker="Host", duration_sec=30.0, channels=1
        )
    ]
    proj.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            speaker="Host",
            media=MediaAsset(path="raw/lead.wav", duration_sec=30.0),
        ),
        Track(id="bed", label="Music", role=TrackRole.MUSIC),
    ]
    return save_project(proj)


def _save_video_project(
    workspace: Path,
    *,
    external_path: str | None = None,
    empty_media: bool = False,
    missing_source: bool = False,
) -> Path:
    workspace.mkdir(parents=True, exist_ok=True)
    proj = EpisodeProject.create("Video Episode", str(workspace))
    proj.sources = [
        SourceRecording(
            id="lead", path="raw/lead.wav", speaker="Host", duration_sec=30.0, channels=1
        ),
    ]
    if not missing_source:
        proj.sources.append(
            SourceRecording(
                id="cam1_src1",
                path=external_path if external_path is not None else "raw/video/cam1.mov",
                duration_sec=12.0,
                video=VideoStreamInfo(
                    codec="h264", width=1920, height=1080, fps_num=30, fps_den=1, duration_sec=12.0
                ),
                storage=MediaStorage(mode="copy", quick_fp="abcd1234efgh", size_bytes=1024),
            )
        )
    proj.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            speaker="Host",
            media=MediaAsset(path="raw/lead.wav", duration_sec=30.0),
        ),
    ]
    media = [] if empty_media else [CameraMedia(id="cam1_m1", source_id="cam1_src1")]
    proj.timeline.cameras = [
        Camera(id="cam1", label="Host Cam", follows_track_id="host", media=media)
    ]
    return save_project(proj)


def _make_video_file(directory: Path, name: str, payload: bytes = b"video-data-1234") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / name
    target.write_bytes(payload)
    return target


def _make_client(
    *,
    served_project: Path | None = None,
    options: VideoImportOptions | None = None,
) -> tuple[TestClient, Any]:
    app = create_app(served_project=served_project, host_mcp=False)
    if options is not None:
        app.state.video_ingest_options = options
    return TestClient(app), app


# --- PODCAST_VIDEO=0 gate ----------------------------------------------------------------------


def test_video_gate_disabled_hides_cameras_and_refuses_mutations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "0")
    proj_path = _save_video_project(tmp_path / "ep")
    client, _ = _make_client(served_project=proj_path)

    listed = client.get("/api/video/cameras")
    assert listed.status_code == 200
    assert listed.json() == {"visible": False, "cameras": []}

    bare_client, _ = _make_client(served_project=None)
    assert bare_client.get("/api/video/cameras").json() == {"visible": False, "cameras": []}

    for url, payload in (
        (
            "/api/video/cameras/import",
            {"source_paths": ["raw/cam.mov"], "follows_track_id": "host"},
        ),
        ("/api/video/cameras/discover-folder", {"folder_path": "imports"}),
        (
            "/api/video/cameras/cam1/relink",
            {"media_id": "cam1_m1", "search_roots": ["raw"]},
        ),
        ("/api/video/cameras/sync", {}),
    ):
        res = client.post(url, json=payload)
        assert res.status_code == 403, url
        assert res.headers["X-Sharecut-Error-Code"] == "video_disabled"


# --- no open project & audio-only sovereignty --------------------------------------------------


def test_no_open_project_hides_cameras_and_refuses_mutations(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    client, _ = _make_client(served_project=None)

    listed = client.get("/api/video/cameras")
    assert listed.status_code == 200
    assert listed.json() == {"visible": False, "cameras": []}

    for url, payload in (
        (
            "/api/video/cameras/import",
            {"source_paths": ["raw/cam.mov"], "follows_track_id": "host"},
        ),
        ("/api/video/cameras/discover-folder", {"folder_path": "imports"}),
        (
            "/api/video/cameras/cam1/relink",
            {"media_id": "cam1_m1", "search_roots": ["raw"]},
        ),
        ("/api/video/cameras/sync", {}),
    ):
        res = client.post(url, json=payload)
        assert res.status_code == 400, url
        assert res.headers["X-Sharecut-Error-Code"] == "no_active_project"


def test_audio_only_project_hides_cameras_and_refuses_relink_and_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_path = _save_audio_project(tmp_path / "audio_ep")
    client, _ = _make_client(served_project=proj_path)

    listed = client.get("/api/video/cameras")
    assert listed.status_code == 200
    assert listed.json() == {"visible": False, "cameras": []}
    assert not (tmp_path / "audio_ep" / "raw" / "video").exists()

    for url, payload in (
        ("/api/video/cameras/cam1/relink", {"media_id": "cam1_m1", "search_roots": ["raw"]}),
        ("/api/video/cameras/sync", {}),
    ):
        res = client.post(url, json=payload)
        assert res.status_code == 409, url
        assert res.headers["X-Sharecut-Error-Code"] == "no_video"
        assert str(tmp_path) not in res.text


# --- full import -> list -> relink -> sync lifecycle -------------------------------------------


def test_full_import_list_relink_and_sync_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    workspace = tmp_path / "vid_ep"
    proj_path = _save_audio_project(workspace)
    _make_video_file(workspace / "incoming", "host_a.mov", b"host-a-video-bytes-0001")
    cards = tmp_path / "sd_card"
    ch1 = _make_video_file(cards, "GX010007.mov", b"chapter-1-video-bytes-0002")
    ch2 = _make_video_file(cards, "GX020007.mov", b"chapter-2-video-bytes-0003")

    options = VideoImportOptions(probe=_fake_probe(), volume_probe=_volume)
    client, _ = _make_client(served_project=proj_path, options=options)

    # 1. Import cam1 from workspace-relative path (copied into raw/video/).
    imp1 = client.post(
        "/api/video/cameras/import",
        json={
            "source_paths": ["incoming/host_a.mov"],
            "follows_track_id": "host",
            "label": "Host A",
            "storage_mode": "copy",
        },
    )
    assert imp1.status_code == 200
    d1 = imp1.json()
    assert d1["camera_id"] == "cam1"
    assert d1["label"] == "Host A"
    assert d1["follows_track_id"] == "host"
    assert d1["lead_source_id"] == "lead"
    assert len(d1["media"]) == 1
    assert d1["media"][0]["storage_mode"] == "copy"
    assert d1["media"][0]["path"] == "raw/video/host_a.mov"
    assert d1["media"][0]["synced"] is False
    assert str(tmp_path) not in imp1.text

    # 2. Import cam2 from external multi-chapter absolute paths (referenced + manual offset).
    imp2 = client.post(
        "/api/video/cameras/import",
        params={"path": str(proj_path)},
        json={
            "source_paths": [str(ch1), str(ch2)],
            "follows_track_id": "host",
            "storage_mode": "reference",
            "manual_offset_sec": 1.5,
            "lip_offset_ms": 12.0,
        },
    )
    assert imp2.status_code == 200
    d2 = imp2.json()
    assert d2["camera_id"] == "cam2"
    assert [m["media_id"] for m in d2["media"]] == ["cam2_m1", "cam2_m2"]
    assert [m["path"] for m in d2["media"]] == ["GX010007.mov", "GX020007.mov"]
    assert all(m["kind"] == "chapter" for m in d2["media"])
    assert all(m["storage_mode"] == "reference" for m in d2["media"])
    assert all(m["synced"] is True and m["sync_method"] == "manual" for m in d2["media"])
    assert str(tmp_path) not in imp2.text

    # 3. List cameras and verify scrubbed display paths and sync state.
    listed = client.get("/api/video/cameras")
    assert listed.status_code == 200
    body = listed.json()
    assert body["visible"] is True
    assert [c["camera_id"] for c in body["cameras"]] == ["cam1", "cam2"]
    cam1_view, cam2_view = body["cameras"]
    assert cam1_view["media"][0]["display_path"] == "raw/video/host_a.mov"
    assert cam1_view["media"][0]["synced"] is False
    assert cam1_view["media"][0]["width"] == 1920
    assert cam1_view["media"][0]["height"] == 1080
    assert cam1_view["media"][0]["codec"] == "h264"
    assert [m["display_path"] for m in cam2_view["media"]] == ["GX010007.mov", "GX020007.mov"]
    assert all(m["synced"] is True for m in cam2_view["media"])
    assert cam2_view["media"][0]["sync"][0]["lip_offset_ms"] == 12.0
    assert str(tmp_path) not in listed.text

    # 4. Relink moved external chapter via absolute search root.
    moved_dir = tmp_path / "moved_cards"
    moved_dir.mkdir()
    moved_ch1 = moved_dir / "GX010007_moved.mov"
    ch1.rename(moved_ch1)
    relink_ext = client.post(
        "/api/video/cameras/cam2/relink",
        json={"media_id": "cam2_m1", "search_roots": [str(moved_dir)]},
    )
    assert relink_ext.status_code == 200
    re_data = relink_ext.json()
    assert re_data["camera_id"] == "cam2"
    assert re_data["media_id"] == "cam2_m1"
    assert re_data["previous_path"] == "GX010007.mov"
    assert re_data["path"] == "GX010007_moved.mov"
    assert str(tmp_path) not in relink_ext.text

    # 5. Relink copied media via workspace-relative search root.
    reloc_dir = workspace / "archive_video"
    reloc_dir.mkdir()
    (workspace / "raw" / "video" / "host_a.mov").rename(reloc_dir / "host_a_archived.mov")
    relink_rel = client.post(
        "/api/video/cameras/cam1/relink",
        json={"media_id": "cam1_m1", "search_roots": ["archive_video"]},
    )
    assert relink_rel.status_code == 200
    rr_data = relink_rel.json()
    assert rr_data["previous_path"] == "raw/video/host_a.mov"
    assert rr_data["path"] == "archive_video/host_a_archived.mov"
    assert str(tmp_path) not in relink_rel.text

    # 6. Sync single media item.
    sync_one = client.post(
        "/api/video/cameras/sync",
        json={
            "camera_id": "cam1",
            "media_id": "cam1_m1",
            "manual_offset_sec": 0.75,
            "lip_offset_ms": -5.0,
        },
    )
    assert sync_one.status_code == 200
    s1 = sync_one.json()["results"]
    assert len(s1) == 1
    assert s1[0]["camera_id"] == "cam1"
    assert s1[0]["media_id"] == "cam1_m1"
    assert s1[0]["synced"] is True
    assert s1[0]["method"] == "manual"
    assert str(tmp_path) not in sync_one.text

    # 7. Sync whole camera (all media of cam2).
    sync_cam = client.post(
        "/api/video/cameras/sync",
        json={"camera_id": "cam2", "manual_offset_sec": 2.0},
    )
    assert sync_cam.status_code == 200
    s2 = sync_cam.json()["results"]
    assert [(r["camera_id"], r["media_id"]) for r in s2] == [
        ("cam2", "cam2_m1"),
        ("cam2", "cam2_m2"),
    ]
    assert all(r["synced"] is True for r in s2)

    # 8. Sync all cameras (no camera_id / media_id).
    sync_all = client.post(
        "/api/video/cameras/sync",
        json={"manual_offset_sec": -0.5},
    )
    assert sync_all.status_code == 200
    s3 = sync_all.json()["results"]
    assert [(r["camera_id"], r["media_id"]) for r in s3] == [
        ("cam1", "cam1_m1"),
        ("cam2", "cam2_m1"),
        ("cam2", "cam2_m2"),
    ]
    assert all(r["synced"] is True for r in s3)


def test_sync_evidence_seams_static_callable_and_default_options(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_path = _save_video_project(tmp_path / "ep_ev")

    # Default (no video_ingest_options injected) -> honest unsynced row.
    client_default, _ = _make_client(served_project=proj_path)
    res_unsynced = client_default.post("/api/video/cameras/sync", json={})
    assert res_unsynced.status_code == 200
    assert res_unsynced.json()["results"][0]["synced"] is False

    # Static SyncEvidence injected via app.state.video_ingest_options, merged with lip_offset_ms.
    client_static, _ = _make_client(
        served_project=proj_path,
        options=VideoImportOptions(sync_evidence=SyncEvidence(manual_offset_sec=1.25)),
    )
    res_static = client_static.post("/api/video/cameras/sync", json={"lip_offset_ms": 8.0})
    assert res_static.status_code == 200
    assert res_static.json()["results"][0]["synced"] is True
    assert res_static.json()["results"][0]["offset_sec"] == pytest.approx(-1.25)

    # Callable SyncEvidence loader injected via app.state.video_ingest_options.
    calls: list[str] = []

    def _loader(
        _proj: EpisodeProject, _lead: SourceRecording, cam: SourceRecording
    ) -> SyncEvidence:
        calls.append(cam.id)
        return SyncEvidence(manual_offset_sec=3.0)

    client_callable, _ = _make_client(
        served_project=proj_path,
        options=VideoImportOptions(sync_evidence=_loader),
    )
    res_call = client_callable.post("/api/video/cameras/sync", json={"lip_offset_ms": 4.0})
    assert res_call.status_code == 200
    assert calls == ["cam1_src1"]
    assert res_call.json()["results"][0]["synced"] is True
    assert res_call.json()["results"][0]["offset_sec"] == pytest.approx(-3.0)


# --- error status mapping, scrubbing, and edge cases -------------------------------------------


def test_relink_missing_and_ambiguous_and_disk_space_and_codec_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    workspace = tmp_path / "ep_err"
    proj_path = _save_audio_project(workspace)
    src_dir = tmp_path / "src"
    clip = _make_video_file(src_dir, "clip.mov", b"unique-video-payload-9999")

    # Insufficient disk space -> 409 insufficient_disk_space.
    client_full, _ = _make_client(
        served_project=proj_path,
        options=VideoImportOptions(probe=_fake_probe(), volume_probe=_full_volume),
    )
    no_space = client_full.post(
        "/api/video/cameras/import",
        json={
            "source_paths": [str(clip)],
            "follows_track_id": "host",
            "storage_mode": "copy",
        },
    )
    assert no_space.status_code == 409
    assert no_space.headers["X-Sharecut-Error-Code"] == "insufficient_disk_space"

    # Camera-RAW file -> 400 unsupported_codec.
    raw_file = _make_video_file(src_dir, "take.r3d", b"raw-camera-data")
    client, _ = _make_client(
        served_project=proj_path,
        options=VideoImportOptions(probe=_fake_probe(), volume_probe=_volume),
    )
    raw_resp = client.post(
        "/api/video/cameras/import",
        json={"source_paths": [str(raw_file)], "follows_track_id": "host"},
    )
    assert raw_resp.status_code == 400
    assert raw_resp.headers["X-Sharecut-Error-Code"] == "unsupported_codec"

    # Import clip cleanly so we can test relink 404 & 409.
    ok_imp = client.post(
        "/api/video/cameras/import",
        json={
            "source_paths": [str(clip)],
            "follows_track_id": "host",
            "storage_mode": "reference",
        },
    )
    assert ok_imp.status_code == 200

    # Empty search folder -> 404 relink_missing.
    empty_dir = tmp_path / "empty_search"
    empty_dir.mkdir()
    missing = client.post(
        "/api/video/cameras/cam1/relink",
        json={"media_id": "cam1_m1", "search_roots": [str(empty_dir)]},
    )
    assert missing.status_code == 404
    assert missing.headers["X-Sharecut-Error-Code"] == "relink_missing"
    assert str(tmp_path) not in missing.text

    # Two identical copies in search folder -> 409 relink_ambiguous.
    dup_dir = tmp_path / "dup_search"
    _make_video_file(dup_dir, "copy_a.mov", b"unique-video-payload-9999")
    _make_video_file(dup_dir, "copy_b.mov", b"unique-video-payload-9999")
    ambiguous = client.post(
        "/api/video/cameras/cam1/relink",
        json={"media_id": "cam1_m1", "search_roots": [str(dup_dir)]},
    )
    assert ambiguous.status_code == 409
    assert ambiguous.headers["X-Sharecut-Error-Code"] == "relink_ambiguous"
    assert str(tmp_path) not in ambiguous.text


def test_sync_validation_errors_and_empty_camera_media(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_path = _save_video_project(tmp_path / "ep_sync_err")
    client, _ = _make_client(served_project=proj_path)

    for payload in (
        {"media_id": "cam1_m1"},
        {"camera_id": "   "},
        {"camera_id": "cam1", "media_id": "   "},
        {"camera_id": "unknown_cam"},
    ):
        res = client.post("/api/video/cameras/sync", json=payload)
        assert res.status_code == 400, payload
        assert res.headers["X-Sharecut-Error-Code"] == "invalid_arguments"

    empty_proj = _save_video_project(tmp_path / "ep_empty_media", empty_media=True)
    empty_client, _ = _make_client(served_project=empty_proj)

    by_cam = empty_client.post("/api/video/cameras/sync", json={"camera_id": "cam1"})
    assert by_cam.status_code == 400
    assert by_cam.headers["X-Sharecut-Error-Code"] == "invalid_arguments"

    all_cams = empty_client.post("/api/video/cameras/sync", json={})
    assert all_cams.status_code == 409
    assert all_cams.headers["X-Sharecut-Error-Code"] == "no_video"


def test_path_scrubbing_for_errors_warnings_details_and_display_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    workspace = tmp_path / "ep_scrub"

    # Display path scrubbing direct checks (empty, inside workspace, outside, Windows, tilde, ..).
    inside = workspace / "raw" / "video" / "clip.mov"
    assert vi_routes._scrub_display_path("", workspace) == ""
    assert vi_routes._scrub_display_path(str(inside), workspace) == "raw/video/clip.mov"
    assert vi_routes._scrub_display_path(str(tmp_path / "ext" / "a.mov"), workspace) == "a.mov"
    assert vi_routes._scrub_display_path(r"C:\Users\alice\cam.mov", workspace) == "cam.mov"
    assert vi_routes._scrub_display_path("~/Movies/cam.mov", workspace) == "cam.mov"
    assert vi_routes._scrub_display_path("../escape/cam.mov", workspace) == "cam.mov"
    assert vi_routes._scrub_display_path("raw/video/clip.mov", workspace) == "raw/video/clip.mov"

    # Missing source for CameraMedia degrades cleanly in GET /api/video/cameras.
    missing_src_proj = _save_video_project(tmp_path / "ep_nosrc", missing_source=True)
    nosrc_client, _ = _make_client(served_project=missing_src_proj)
    nosrc_resp = nosrc_client.get("/api/video/cameras")
    assert nosrc_resp.status_code == 200
    assert nosrc_resp.json()["cameras"][0]["media"][0]["display_path"] == ""
    assert nosrc_resp.json()["cameras"][0]["media"][0]["duration_sec"] is None

    # Scrubbed error detail, warning, and sync detail when host path appears.
    proj_path = _save_video_project(workspace)
    clip = _make_video_file(workspace / "incoming", "c.mov")

    def _leaking_import(*_args: Any, **_kwargs: Any) -> Any:
        raise CodedValueError(
            f"failed reading {tmp_path}/secret/file.mov", code="invalid_arguments"
        )

    monkeypatch.setattr(vi_routes, "import_video_camera", _leaking_import)
    client, _ = _make_client(served_project=proj_path)
    err = client.post(
        "/api/video/cameras/import",
        json={"source_paths": [str(clip)], "follows_track_id": "host"},
    )
    assert err.status_code == 400
    assert err.json()["detail"] == "Request failed"
    assert str(tmp_path) not in err.text

    def _warn_import(*_args: Any, **_kwargs: Any) -> ImportVideoCameraResult:
        return ImportVideoCameraResult(
            camera_id="cam2",
            label="C",
            follows_track_id="host",
            lead_source_id="lead",
            media=(),
            warnings=(f"low space at {tmp_path}/disk", "safe warning"),
        )

    monkeypatch.setattr(vi_routes, "import_video_camera", _warn_import)
    warn_res = client.post(
        "/api/video/cameras/import",
        json={"source_paths": [str(clip)], "follows_track_id": "host"},
    )
    assert warn_res.status_code == 200
    assert warn_res.json()["warnings"] == ["Warning withheld", "safe warning"]
    assert str(tmp_path) not in warn_res.text

    def _leaking_sync(*_args: Any, **_kwargs: Any) -> SyncCameraResult:
        return SyncCameraResult(
            camera_id="cam1",
            media_id="cam1_m1",
            lead_source_id="lead",
            method="manual",
            confidence=10.0,
            offset_sec=0.0,
            synced=True,
            detail=f"synced {tmp_path}/secret/cam1.mov",
        )

    monkeypatch.setattr(vi_routes, "sync_camera_to_track", _leaking_sync)
    sync_res = client.post("/api/video/cameras/sync", json={})
    assert sync_res.status_code == 200
    assert sync_res.json()["results"][0]["detail"] == "Sync updated"
    assert str(tmp_path) not in sync_res.text


# --- traversal, symlink, and hostile input validation ------------------------------------------


def test_path_traversal_control_chars_and_symlinks_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    workspace = tmp_path / "ep_sec"
    proj_path = _save_video_project(workspace)
    outside = tmp_path / "outside"
    outside_clip = _make_video_file(outside, "secret.mov")
    inside_clip = _make_video_file(workspace / "raw", "real.mov")

    # Direct symlink inside workspace -> inside file.
    (workspace / "raw" / "link_in.mov").symlink_to(inside_clip)
    # Symlinked subdir inside workspace -> outside directory (resolve_within escape).
    (workspace / "raw" / "escape_dir").symlink_to(outside)
    # Absolute symlink outside workspace.
    abs_link = tmp_path / "abs_link.mov"
    abs_link.symlink_to(outside_clip)

    options = VideoImportOptions(probe=_fake_probe(), volume_probe=_volume)
    client, _ = _make_client(served_project=proj_path, options=options)

    for bad_path in (
        "   ",
        "raw/bad\x00.mov",
        "raw/bad\n.mov",
        "../outside/secret.mov",
        r"..\outside\secret.mov",
        "raw/../outside/secret.mov",
        str(workspace / ".." / "outside" / "secret.mov"),
        "raw/link_in.mov",
        "raw/escape_dir/secret.mov",
        str(abs_link),
    ):
        res = client.post(
            "/api/video/cameras/import",
            json={"source_paths": [bad_path], "follows_track_id": "host"},
        )
        assert res.status_code == 400, bad_path
        assert res.headers["X-Sharecut-Error-Code"] == "invalid_arguments"
        assert str(tmp_path) not in res.text

    # Same protections on relink search_roots.
    for bad_root in (
        "   ",
        "raw/\x00dir",
        "../outside",
        "raw/escape_dir",
        str(abs_link),
    ):
        res = client.post(
            "/api/video/cameras/cam1/relink",
            json={"media_id": "cam1_m1", "search_roots": [bad_root]},
        )
        assert res.status_code == 400, bad_root
        assert res.headers["X-Sharecut-Error-Code"] == "invalid_arguments"
        assert str(tmp_path) not in res.text


@pytest.mark.parametrize(
    ("url", "raw_body"),
    [
        ("/api/video/cameras/import", json.dumps({"source_paths": [], "follows_track_id": "host"})),
        (
            "/api/video/cameras/import",
            json.dumps({"source_paths": "raw/a.mov", "follows_track_id": "host"}),
        ),
        (
            "/api/video/cameras/import",
            json.dumps({"source_paths": [123], "follows_track_id": "host"}),
        ),
        (
            "/api/video/cameras/import",
            json.dumps({"source_paths": ["raw/a.mov"], "follows_track_id": ""}),
        ),
        (
            "/api/video/cameras/import",
            json.dumps({"source_paths": ["raw/a.mov"], "follows_track_id": True}),
        ),
        (
            "/api/video/cameras/import",
            json.dumps({"source_paths": ["raw/a.mov"], "follows_track_id": "host", "label": 42}),
        ),
        (
            "/api/video/cameras/import",
            json.dumps(
                {
                    "source_paths": ["raw/a.mov"],
                    "follows_track_id": "host",
                    "storage_mode": "symlink",
                }
            ),
        ),
        (
            "/api/video/cameras/import",
            json.dumps(
                {
                    "source_paths": ["raw/a.mov"],
                    "follows_track_id": "host",
                    "manual_offset_sec": True,
                }
            ),
        ),
        (
            "/api/video/cameras/import",
            '{"source_paths":["raw/a.mov"],"follows_track_id":"host","manual_offset_sec":NaN}',
        ),
        (
            "/api/video/cameras/import",
            '{"source_paths":["raw/a.mov"],"follows_track_id":"host","lip_offset_ms":Infinity}',
        ),
        (
            "/api/video/cameras/import",
            json.dumps(
                {
                    "source_paths": ["raw/a.mov"],
                    "follows_track_id": "host",
                    "lip_offset_ms": "5.0",
                }
            ),
        ),
        (
            "/api/video/cameras/cam1/relink",
            json.dumps({"media_id": "", "search_roots": ["raw"]}),
        ),
        (
            "/api/video/cameras/cam1/relink",
            json.dumps({"media_id": 123, "search_roots": ["raw"]}),
        ),
        (
            "/api/video/cameras/cam1/relink",
            json.dumps({"media_id": "cam1_m1", "search_roots": []}),
        ),
        (
            "/api/video/cameras/cam1/relink",
            json.dumps({"media_id": "cam1_m1", "search_roots": [True]}),
        ),
        ("/api/video/cameras/sync", json.dumps({"camera_id": 123})),
        ("/api/video/cameras/sync", json.dumps({"media_id": True})),
        ("/api/video/cameras/sync", json.dumps({"manual_offset_sec": True})),
        ("/api/video/cameras/sync", '{"manual_offset_sec": NaN}'),
        ("/api/video/cameras/sync", json.dumps({"lip_offset_ms": False})),
        ("/api/video/cameras/discover-folder", json.dumps({"folder_path": ""})),
        ("/api/video/cameras/discover-folder", json.dumps({"folder_path": 123})),
        (
            "/api/video/cameras/discover-folder",
            json.dumps({"folder_path": "imports", "extra": 1}),
        ),
    ],
)
def test_hostile_request_payloads_rejected_422(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, url: str, raw_body: str
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_path = _save_video_project(tmp_path / "ep_422")
    client, _ = _make_client(served_project=proj_path)

    resp = client.post(url, content=raw_body, headers={"Content-Type": "application/json"})
    assert resp.status_code == 422
    assert resp.headers["X-Sharecut-Error-Code"] == "invalid_request"


# --- host-only middleware, authz gates, untrusted session, and project pinning -----------------


def test_host_binding_authz_untrusted_session_and_project_pinning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_a = _save_video_project(tmp_path / "ep_a")
    proj_b = _save_video_project(tmp_path / "ep_b")
    client, _ = _make_client(served_project=proj_a)

    # Project pinning refuses another project's path.
    pinned = client.get("/api/video/cameras", params={"path": str(proj_b)})
    assert pinned.status_code == 403
    assert pinned.headers["X-Sharecut-Error-Code"] == "project_path_not_allowed"

    # Evil Origin / Host / X-Sharecut-Relayed blocked across all 4 routes.
    for method, url, payload in (
        ("GET", "/api/video/cameras", None),
        (
            "POST",
            "/api/video/cameras/import",
            {"source_paths": ["raw/a.mov"], "follows_track_id": "host"},
        ),
        ("POST", "/api/video/cameras/discover-folder", {"folder_path": "imports"}),
        (
            "POST",
            "/api/video/cameras/cam1/relink",
            {"media_id": "cam1_m1", "search_roots": ["raw"]},
        ),
        ("POST", "/api/video/cameras/sync", {}),
    ):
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

    no_tok = remote_client.get("/api/video/cameras")
    assert no_tok.status_code == 403
    assert no_tok.headers["X-Sharecut-Error-Code"] == "authz_denied"

    guest_tok = remote_client.get(
        "/api/video/cameras", headers={"X-Podcast-Token": "guest-share-token"}
    )
    assert guest_tok.status_code == 403
    assert guest_tok.headers["X-Sharecut-Error-Code"] == "authz_denied"

    host_tok = remote_client.get(
        "/api/video/cameras", headers={"X-Podcast-Token": "host-secret-token"}
    )
    assert host_tok.status_code == 200
    assert host_tok.json()["visible"] is True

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
    untrusted_client, _ = _make_client(served_project=proj_a)
    no_cookie = untrusted_client.get("/api/video/cameras")
    assert no_cookie.status_code == 403
    assert no_cookie.headers["X-Sharecut-Error-Code"] == "authz_denied"


def test_list_cameras_exposes_rotation_and_effective_display_dimensions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    workspace = tmp_path / "rot_ep"
    workspace.mkdir(parents=True, exist_ok=True)
    proj = EpisodeProject.create("Rotated Episode", str(workspace))
    proj.sources = [
        SourceRecording(
            id="lead", path="raw/lead.wav", speaker="Host", duration_sec=30.0, channels=1
        ),
        *(
            SourceRecording(
                id=f"src_r{rot}",
                path=f"raw/video/cam_{rot}.mov",
                duration_sec=10.0,
                video=VideoStreamInfo(
                    codec="h264",
                    width=1920,
                    height=1080,
                    fps_num=30,
                    fps_den=1,
                    duration_sec=10.0,
                    rotation=rot,
                ),
            )
            for rot in (0, 90, 180, 270)
        ),
        SourceRecording(id="src_novid", path="raw/video/missing_meta.mov", duration_sec=10.0),
    ]
    proj.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            speaker="Host",
            media=MediaAsset(path="raw/lead.wav", duration_sec=30.0),
        )
    ]
    proj.timeline.cameras = [
        Camera(
            id="cam_rot",
            label="Rotations",
            follows_track_id="host",
            media=[
                CameraMedia(id="m0", source_id="src_r0"),
                CameraMedia(id="m90", source_id="src_r90"),
                CameraMedia(id="m180", source_id="src_r180"),
                CameraMedia(id="m270", source_id="src_r270"),
                CameraMedia(id="mnone", source_id="src_novid"),
            ],
        )
    ]
    proj_path = save_project(proj)
    client, _ = _make_client(served_project=proj_path)

    resp = client.get("/api/video/cameras")
    assert resp.status_code == 200
    items = resp.json()["cameras"][0]["media"]
    by_id = {m["media_id"]: m for m in items}
    assert (
        by_id["m0"]["rotation"],
        by_id["m0"]["display_width"],
        by_id["m0"]["display_height"],
    ) == (
        0,
        1920,
        1080,
    )
    assert (
        by_id["m90"]["rotation"],
        by_id["m90"]["display_width"],
        by_id["m90"]["display_height"],
    ) == (90, 1080, 1920)
    assert (
        by_id["m180"]["rotation"],
        by_id["m180"]["display_width"],
        by_id["m180"]["display_height"],
    ) == (180, 1920, 1080)
    assert (
        by_id["m270"]["rotation"],
        by_id["m270"]["display_width"],
        by_id["m270"]["display_height"],
    ) == (270, 1080, 1920)
    assert (
        by_id["mnone"]["rotation"],
        by_id["mnone"]["display_width"],
        by_id["mnone"]["display_height"],
    ) == (None, None, None)


def test_get_video_cameras_exposes_persisted_framing_default_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    workspace = tmp_path / "ep_framing_roundtrip"
    workspace.mkdir(parents=True, exist_ok=True)
    proj = EpisodeProject.create("Framing Roundtrip Ep", str(workspace))
    proj.sources = [
        SourceRecording(
            id="lead", path="raw/lead.wav", speaker="Host", duration_sec=30.0, channels=1
        ),
        SourceRecording(
            id="cam1_src",
            path="raw/video/cam1.mp4",
            duration_sec=10.0,
            video=VideoStreamInfo(
                codec="h264", width=1920, height=1080, fps_num=30, fps_den=1, duration_sec=10.0
            ),
        ),
    ]
    proj.timeline.tracks = [
        Track(
            id="host",
            label="Host",
            speaker="Host",
            media=MediaAsset(path="raw/lead.wav", duration_sec=30.0),
        )
    ]
    proj.timeline.cameras = [
        Camera(
            id="cam1",
            label="Host Cam",
            follows_track_id="host",
            media=[CameraMedia(id="m1", source_id="cam1_src")],
        )
    ]
    proj_path = save_project(proj)
    client = TestClient(create_app(served_project=proj_path))

    initial = client.get("/api/video/cameras")
    assert initial.status_code == 200
    assert initial.json()["cameras"][0]["framing_default"] is None

    saved = client.put(
        "/api/video/cameras/cam1/reframe",
        json={"framing": {"aspect": "9:16", "cx": 0.42, "cy": 0.35, "zoom": 1.25}},
    )
    assert saved.status_code == 200
    after_put = client.get("/api/video/cameras")
    assert after_put.status_code == 200
    assert after_put.json()["cameras"][0]["framing_default"] == {
        "aspect": "9:16",
        "cx": 0.42,
        "cy": 0.35,
        "zoom": 1.25,
    }

    cleared = client.put("/api/video/cameras/cam1/reframe", json={"framing": None})
    assert cleared.status_code == 200
    after_clear = client.get("/api/video/cameras")
    assert after_clear.status_code == 200
    assert after_clear.json()["cameras"][0]["framing_default"] is None

    auto = client.post(
        "/api/video/cameras/cam1/auto-reframe",
        json={
            "detections": [
                {
                    "time_sec": 0.2,
                    "detections": [
                        {
                            "x": 0.18,
                            "y": 0.28,
                            "width": 0.14,
                            "height": 0.24,
                            "score": 0.95,
                            "landmarks": {
                                "right_eye": {"x": 0.22, "y": 0.36},
                                "left_eye": {"x": 0.28, "y": 0.36},
                                "nose_tip": {"x": 0.25, "y": 0.41},
                                "right_mouth": {"x": 0.225, "y": 0.45},
                                "left_mouth": {"x": 0.275, "y": 0.45},
                            },
                        }
                    ],
                }
            ],
            "aspect": "1:1",
            "apply_to_camera": True,
        },
    )
    assert auto.status_code == 200
    auto_body = auto.json()
    after_auto = client.get("/api/video/cameras")
    assert after_auto.status_code == 200
    assert after_auto.json()["cameras"][0]["framing_default"] == {
        "aspect": auto_body["aspect"],
        "cx": auto_body["cx"],
        "cy": auto_body["cy"],
        "zoom": auto_body["zoom"],
    }


def test_discover_folder_route_works_before_first_camera_import_and_refuses_escapes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    workspace = tmp_path / "ep_discover"
    # Audio-only project has 0 cameras yet (pre-import onboarding).
    proj_path = _save_audio_project(workspace)
    folder = workspace / "imports" / "squadcast_take"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "Host_SquadCast_2026-04-01_video.mp4").write_bytes(b"v1")
    (folder / "Host_SquadCast_2026-04-01_audio.wav").write_bytes(b"a1")
    (folder / "Guest_part_1.mp4").write_bytes(b"g1")
    (folder / "Guest_part_2.mp4").write_bytes(b"g2")
    (folder / "Music_ignored.txt").write_text("m", encoding="utf-8")

    client, _ = _make_client(served_project=proj_path)

    resp = client.post(
        "/api/video/cameras/discover-folder",
        json={"folder_path": str(folder)},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["vendor"] == "squadcast"
    assert body["folder_relpath"] == "imports/squadcast_take"
    assert body["scanned_files"] == 5
    assert body["truncated"] is False
    assert body["unmatched_relpaths"] == ["imports/squadcast_take/Music_ignored.txt"]
    by_label = {p["speaker_label"]: p for p in body["people"]}
    assert set(by_label) == {"Guest Part", "Host"}
    assert by_label["Host"]["suggested_track_id"] == "host"
    assert by_label["Host"]["audio_relpaths"] == [
        "imports/squadcast_take/Host_SquadCast_2026-04-01_audio.wav"
    ]
    assert by_label["Guest Part"]["chapter_groups"][0]["camera_family"] == "chapter_suffix"
    assert str(tmp_path) not in resp.text

    # Escape & missing folder refused cleanly with 400 invalid_arguments and scrubbed error detail.
    outside = tmp_path / "outside"
    outside.mkdir()
    for bad_folder in ("../outside", str(outside), "imports/missing"):
        err = client.post("/api/video/cameras/discover-folder", json={"folder_path": bad_folder})
        assert err.status_code == 400
        assert err.headers["X-Sharecut-Error-Code"] == "invalid_arguments"
        assert str(tmp_path) not in err.text

    # Strict remote authz rejects anonymous & guest tokens while permitting host token.
    monkeypatch.setenv("PODCAST_SESSION_AUTHZ", "strict")
    monkeypatch.setenv("PODCAST_SESSION_TOKEN", "host-secret")
    remote = TestClient(client.app, client=("203.0.113.10", 50000))
    assert (
        remote.post(
            "/api/video/cameras/discover-folder",
            json={"folder_path": "imports/squadcast_take"},
        ).status_code
        == 403
    )
    assert (
        remote.post(
            "/api/video/cameras/discover-folder",
            json={"folder_path": "imports/squadcast_take"},
            headers={"X-Podcast-Token": "guest-share-token"},
        ).status_code
        == 403
    )
    assert (
        remote.post(
            "/api/video/cameras/discover-folder",
            json={"folder_path": "imports/squadcast_take"},
            headers={"X-Podcast-Token": "host-secret"},
        ).status_code
        == 200
    )

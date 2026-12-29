"""Host HTTP route tests for derived video proxies, stills, manifests, and cache storage (#6171)."""

from __future__ import annotations

import json
import subprocess
import threading
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.disk_usage_fake import DiskUsage
from tests.polling import wait_for
from tests.video_fixtures import dialogue_track, lane_clip, lead_source, sync_to

from podcast_mcp.engines.video_cache import ensure_cache_entry
from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import EpisodeProject, SourceRecording, Track, load_project, save_project
from podcast_mcp.models.video import Camera, CameraMedia, MediaStorage, VideoStreamInfo
from podcast_mcp.services.collaboration import ReviewService
from podcast_mcp.services.media import VideoProxyService, _video_file_check, video_prepare_queue
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.export_marker import video_pieces_marker

FP = "abcd1234efgh"
FP_B = "wxyz5678ijkl"
GIB = 1024 * 1024 * 1024
HW = VideoEncoderProbe("hw", "h264_videotoolbox", "hw: h264_videotoolbox", (), (), "sha")


class _FakeRunner:
    def __init__(self, payload_size: int = 1024) -> None:
        self.calls: list[tuple[str, ...]] = []
        self._size = payload_size

    def __call__(self, argv: Sequence[str]) -> None:
        self.calls.append(tuple(argv))
        Path(argv[-1]).write_bytes(b"v" * self._size)


class _FailingRunner:
    def __call__(self, argv: Sequence[str]) -> None:
        raise subprocess.CalledProcessError(1, list(argv))


def _usage(total: int = 100 * GIB, free: int = 50 * GIB) -> Any:
    return lambda _path: DiskUsage(total=total, used=total - free, free=free)


def _save_audio_project(workspace: Path) -> Path:
    workspace.mkdir(parents=True, exist_ok=True)
    proj = EpisodeProject.create("Audio Episode", str(workspace))
    proj.timeline.tracks = [Track(id="t1", label="Host")]
    return save_project(proj)


def _save_video_project(workspace: Path, *, include_bad_meta: bool = False) -> Path:
    workspace.mkdir(parents=True, exist_ok=True)
    proj = EpisodeProject.create("Video Episode", str(workspace))
    proj.timeline.tracks = [Track(id="t1", label="Host")]
    sources = [
        SourceRecording(
            id="s_cam1",
            path="raw/cam1.mov",
            duration_sec=25.0,
            video=VideoStreamInfo(
                codec="h264", width=1920, height=1080, fps_num=30, fps_den=1, duration_sec=25.0
            ),
            storage=MediaStorage(mode="reference", quick_fp=FP),
        ),
        SourceRecording(
            id="s_cam2",
            path="raw/cam2.mov",
            duration_sec=15.0,
            video=VideoStreamInfo(
                codec="h264", width=1280, height=720, fps_num=24, fps_den=1, duration_sec=15.0
            ),
            storage=MediaStorage(mode="copy", quick_fp=FP_B),
        ),
    ]
    media = [
        CameraMedia(id="cm1", source_id="s_cam1"),
        CameraMedia(id="cm2", source_id="s_cam2"),
    ]
    if include_bad_meta:
        sources.append(
            SourceRecording(
                id="s_nometa",
                path="raw/nometa.mov",
                storage=MediaStorage(mode="copy", quick_fp="nometa123456"),
            )
        )
        media.append(CameraMedia(id="cm3", source_id="s_nometa"))
    proj.sources = sources
    proj.timeline.cameras = [
        Camera(id="cam1", label="Host Cam", follows_track_id="t1", media=media)
    ]
    return save_project(proj)


def _make_client(
    tmp_path: Path,
    *,
    served_project: Path | None = None,
    runner: Any = None,
    inject_service: bool = True,
) -> tuple[TestClient, Any]:
    app = create_app(served_project=served_project, host_mcp=False)
    if inject_service and served_project is not None:
        app.state.video_proxy_service = VideoProxyService(
            served_project.parent,
            ffmpeg_bin="ffmpeg-fake",
            probe=HW,
            runner=runner if runner is not None else _FakeRunner(),
            local_cache_base=tmp_path / "local_cache",
            disk_usage=_usage(),
        )
    return TestClient(app), app


def _camera_row(fp: str, state: str, done: int, total: int, **extra: Any) -> dict[str, Any]:
    return {
        "quick_fp": fp,
        "state": state,
        "done": done,
        "total": total,
        "failed": 0,
        "error_code": None,
        "dropped": 0,
        "missing_file": None,
        **extra,
    }


def _wait_prepared(client: TestClient, *, include_1080p: bool = False) -> list[dict[str, Any]]:
    assert wait_for(lambda: video_prepare_queue()._thread is None, timeout=20)
    answer = client.get("/api/video/prepare", params={"include_1080p": include_1080p})
    cameras: list[dict[str, Any]] = answer.json()["cameras"]
    return cameras


@pytest.fixture(autouse=True)
def _stop_prepare_queue() -> Iterator[None]:
    yield
    video_prepare_queue().stop()


# --- PODCAST_VIDEO=0 gate ----------------------------------------------------------------------


def test_video_gate_disabled_hides_storage_and_refuses_operations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "0")
    proj_path = _save_video_project(tmp_path / "ep")
    client, _ = _make_client(tmp_path, served_project=proj_path)

    resp = client.get("/api/video/storage")
    assert resp.status_code == 200
    body = resp.json()
    assert body["visible"] is False
    assert body["total_used_bytes"] == 0
    assert not (tmp_path / "ep" / "artifacts" / "video").exists()

    # Also works with no open project at all when disabled.
    bare_client, _ = _make_client(tmp_path, served_project=None, inject_service=False)
    for url in ("/api/video/storage", "/api/video/prepare", "/api/video/timeline"):
        assert bare_client.get(url).json()["visible"] is False
        assert client.get(url).json()["visible"] is False

    for method, url, payload in (
        ("POST", "/api/video/storage/evict", {}),
        ("GET", f"/api/video/manifest/{FP}", None),
        ("POST", "/api/video/prepare", {}),
        ("POST", "/api/video/prepare/cancel", {}),
        ("GET", f"/api/video/still/{FP}?source_sec=1.0", None),
        ("GET", f"/api/video/assets/{FP}/proxies/540p/seg_00000.mp4", None),
    ):
        res = client.request(method, url, json=payload)
        assert res.status_code == 403, (method, url)
        assert res.headers["X-Sharecut-Error-Code"] == "video_disabled"


# --- no open project & audio-only sovereignty --------------------------------------------------


def test_no_open_project_hides_storage_and_refuses_camera_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    client, _ = _make_client(tmp_path, served_project=None, inject_service=False)

    resp = client.get("/api/video/storage")
    assert resp.status_code == 200
    assert resp.json()["visible"] is False
    hidden: dict[str, Any] = {"visible": False, "cameras": []}
    assert client.get("/api/video/prepare").json() == hidden
    assert client.get("/api/video/timeline").json() == {**hidden, "picture": [], "stand_ins": []}

    for method, url, payload in (
        ("POST", "/api/video/storage/evict", {}),
        ("GET", f"/api/video/manifest/{FP}", None),
        ("POST", "/api/video/prepare", {}),
        ("POST", "/api/video/prepare/cancel", {}),
        ("GET", f"/api/video/still/{FP}?source_sec=1.0", None),
        ("GET", f"/api/video/assets/{FP}/proxies/540p/seg_00000.mp4", None),
    ):
        res = client.request(method, url, json=payload)
        assert res.status_code == 400
        assert res.headers["X-Sharecut-Error-Code"] == "no_active_project"


def test_audio_only_project_hides_storage_and_refuses_without_creating_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_path = _save_audio_project(tmp_path / "audio_ep")
    client, _ = _make_client(tmp_path, served_project=proj_path)

    storage = client.get("/api/video/storage")
    assert storage.status_code == 200
    assert storage.json()["visible"] is False
    assert storage.json()["total_used_bytes"] == 0
    hidden: dict[str, Any] = {"visible": False, "cameras": []}
    assert client.get("/api/video/prepare").json() == hidden
    assert client.get("/api/video/timeline").json() == {**hidden, "picture": [], "stand_ins": []}
    assert not (tmp_path / "audio_ep" / "artifacts" / "video").exists()

    freed = client.post("/api/video/storage/evict", json={}).json()
    assert (freed["bytes_freed"], freed["export_pieces_bytes_freed"]) == (0, 0)
    assert client.post("/api/video/prepare/cancel", json={}).json() == hidden
    assert not (tmp_path / "audio_ep" / "artifacts" / "video").exists()

    for method, url, payload in (
        ("GET", f"/api/video/manifest/{FP}", None),
        ("POST", "/api/video/prepare", {}),
        ("GET", f"/api/video/still/{FP}?source_sec=1.0", None),
        ("GET", f"/api/video/assets/{FP}/proxies/540p/seg_00000.mp4", None),
    ):
        res = client.request(method, url, json=payload)
        assert res.status_code == 409
        assert res.headers["X-Sharecut-Error-Code"] == "no_video"
        assert str(tmp_path) not in res.text


def test_what_the_last_camera_left_can_be_cleared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    episode = _save_video_project(tmp_path / "ep")
    client, _ = _make_client(tmp_path, served_project=episode)
    assert client.post("/api/video/prepare", json={}).status_code == 200
    _wait_prepared(client)
    project = load_project(episode)
    project.timeline.cameras = []
    save_project(project, episode)

    left = client.get("/api/video/storage").json()
    assert left["visible"] is True
    assert left["reclaimable_bytes"] == left["total_used_bytes"] > 0
    freed = client.post("/api/video/storage/evict", json={"target_bytes": 0}).json()
    assert freed["bytes_freed"] == left["total_used_bytes"]
    assert client.get("/api/video/storage").json()["visible"] is False


def test_without_cameras_a_links_own_previews_do_not_keep_the_section(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    episode = _save_video_project(tmp_path / "ep")
    client, app = _make_client(tmp_path, served_project=episode)
    client.post("/api/video/prepare", json={})
    _wait_prepared(client)
    project = load_project(episode)
    project.timeline.cameras = []
    save_project(project, episode)
    monkeypatch.setattr(ReviewService, "shared_picture_files", lambda _self: frozenset({FP}))

    assert client.get("/api/video/storage").json()["visible"] is True  # the other camera's
    client.post("/api/video/storage/evict", json={"target_bytes": 0})
    assert client.get("/api/video/storage").json()["visible"] is False
    service = app.state.video_proxy_service
    assert service.inspect_video_cache_storage().entry_count == 1


def test_clearing_takes_what_a_synced_project_still_has_in_its_own_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    episode = _save_video_project(tmp_path / "Dropbox" / "ep")
    client, app = _make_client(tmp_path, served_project=episode)
    left = episode.parent / "artifacts" / "video"
    for quick_fp in (FP, FP_B):
        ensure_cache_entry(left, quick_fp)
        (left / quick_fp / "proxies/540p/seg_00000.mp4").write_bytes(b"x" * 5000)
    monkeypatch.setattr(ReviewService, "shared_picture_files", lambda _self: frozenset({FP_B}))

    storage = client.get("/api/video/storage").json()
    assert storage["proxies_540p_bytes"] == 10_000
    assert 5000 <= storage["reclaimable_bytes"] < 10_000
    # Both cameras are in use, and a link shows the second one, which only this folder has.
    clear = {"target_bytes": 0, "active_quick_fps": [FP, FP_B]}
    freed = client.post("/api/video/storage/evict", json=clear).json()
    assert freed["bytes_freed"] == storage["reclaimable_bytes"]
    assert [path.name for path in left.iterdir()] == [FP_B]

    service = app.state.video_proxy_service

    def shown_by_the_link() -> bytes:
        found = service.resolve_guest_review_picture_asset(FP_B, "proxies/540p/seg_00000.mp4")
        return bytes(found.path.read_bytes())

    assert shown_by_the_link() == b"x" * 5000
    local = service.cache_location().cache_root
    ensure_cache_entry(local, FP_B)
    (local / FP_B / "proxies/540p/seg_00000.mp4").write_bytes(b"y")
    client.post("/api/video/storage/evict", json=clear)
    assert list(left.iterdir()) == []
    assert shown_by_the_link() == b"y"


# --- full Format 2.22 video lifecycle ----------------------------------------------------------


def test_video_project_full_proxy_manifest_still_storage_and_evict_lifecycle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_path = _save_video_project(tmp_path / "vid_ep")
    runner = _FakeRunner(payload_size=1000)
    client, _ = _make_client(tmp_path, served_project=proj_path, runner=runner)

    initial_storage = client.get("/api/video/storage")
    assert initial_storage.status_code == 200
    s0 = initial_storage.json()
    assert s0["visible"] is True
    assert s0["total_used_bytes"] == 0
    assert "cache_root" not in s0
    assert str(tmp_path) not in initial_storage.text

    assert client.get("/api/video/prepare").json()["cameras"] == [
        _camera_row(FP, "idle", 0, 7),
        _camera_row(FP_B, "idle", 0, 5),
    ]
    prepare = client.post("/api/video/prepare", json={"playhead_sec": 12.0, "include_1080p": True})
    assert prepare.status_code == 200
    assert str(tmp_path) not in prepare.text
    assert _wait_prepared(client, include_1080p=True) == [
        _camera_row(FP, "ready", 10, 10),
        _camera_row(FP_B, "ready", 7, 7),
    ]
    assert len(runner.calls) == 10 + 7
    # A phone never plays the 1080p files, so it does not count them.
    assert client.get("/api/video/prepare").json()["cameras"][0] == _camera_row(FP, "ready", 7, 7)

    # Everything is cached, so a repeat builds nothing.
    client.post("/api/video/prepare", json={"include_1080p": True})
    _wait_prepared(client)
    assert len(runner.calls) == 17

    still1 = client.get(f"/api/video/still/{FP}", params={"source_sec": 4.0})
    assert still1.status_code == 200
    st1 = still1.json()
    assert st1["quick_fp"] == FP
    assert st1["asset_key"] == "stills/still_0000004000.jpg"
    assert st1["pts_ms"] == 4000
    assert st1["byte_size"] == 1000
    assert st1["cached"] is False
    assert "path" not in st1
    assert str(tmp_path) not in still1.text

    still2 = client.get(f"/api/video/still/{FP}", params={"source_sec": 4.0})
    assert still2.status_code == 200
    assert still2.json()["cached"] is True

    manifest = client.get(f"/api/video/manifest/{FP}")
    assert manifest.status_code == 200
    m_data = manifest.json()
    assert m_data["audience"] == "host"
    assert m_data["quick_fp"] == FP
    assert set(m_data["tiers"]) == {"proxy_540p", "proxy_360p", "proxy_1080p_local"}
    assert len(m_data["sprites"]) == 1
    assert len(m_data["stills"]) == 1
    assert m_data["stills"][0]["asset_key"] == "stills/still_0000004000.jpg"
    assert str(tmp_path) not in manifest.text

    after_storage = client.get("/api/video/storage", params={"path": str(proj_path)})
    assert after_storage.status_code == 200
    s1 = after_storage.json()
    assert s1["visible"] is True
    assert s1["entry_count"] == 2
    assert s1["proxies_540p_bytes"] == 5000
    assert s1["proxies_360p_bytes"] == 5000
    assert s1["proxies_1080p_bytes"] == 5000
    assert s1["sprites_bytes"] == 2000
    assert s1["stills_bytes"] == 1000
    assert s1["pinned_bytes"] == s1["total_used_bytes"]
    assert s1["reclaimable_bytes"] == 0
    loose = client.get("/api/video/storage", params={"keep_1080p": False}).json()
    assert loose["reclaimable_bytes"] == 5000

    pinned_evict = client.post(
        "/api/video/storage/evict",
        json={"target_bytes": 0, "active_quick_fps": [FP]},
    )
    assert pinned_evict.status_code == 200
    assert pinned_evict.json()["evicted_quick_fps"] == [FP_B]
    assert pinned_evict.json()["skipped_active_quick_fps"] == [FP]

    evict = client.post("/api/video/storage/evict", json={"target_bytes": 0})
    assert evict.status_code == 200
    e_data = evict.json()
    assert e_data["evicted_quick_fps"] == [FP]
    assert e_data["bytes_freed"] + pinned_evict.json()["bytes_freed"] == s1["total_used_bytes"]
    assert e_data["bytes_after"] == 0


def test_storage_counts_the_finished_export_pieces_and_evict_removes_them(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_path = _save_video_project(tmp_path / "vid_ep")
    client, _ = _make_client(tmp_path, served_project=proj_path)
    piece = proj_path.parent / "cache" / "video_chunks" / f"{'a' * 64}.mp4"
    piece.parent.mkdir(parents=True)
    piece.write_bytes(b"v" * 700)

    status = client.get("/api/video/storage").json()
    assert (status["export_pieces_bytes"], status["export_pieces_in_use"]) == (700, False)

    with video_pieces_marker(proj_path.parent):
        assert client.get("/api/video/storage").json()["export_pieces_in_use"] is True
        kept = client.post("/api/video/storage/evict", json={"target_bytes": 0}).json()
    assert kept["export_pieces_bytes_freed"] == 0
    assert piece.exists()

    freed = client.post("/api/video/storage/evict", json={"target_bytes": 0}).json()
    assert freed["export_pieces_bytes_freed"] == 700
    assert client.get("/api/video/storage").json()["export_pieces_bytes"] == 0


def test_default_service_instantiation_and_path_pinning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_path = _save_video_project(tmp_path / "ep_a")
    other_path = _save_video_project(tmp_path / "ep_b")
    client, _ = _make_client(tmp_path, served_project=proj_path, inject_service=False)

    ok = client.get("/api/video/storage")
    assert ok.status_code == 200
    assert ok.json()["visible"] is True

    forbidden = client.get("/api/video/storage", params={"path": str(other_path)})
    assert forbidden.status_code == 403
    assert forbidden.headers["X-Sharecut-Error-Code"] == "project_path_not_allowed"


# --- error mapping, path scrubbing, and hostile inputs -----------------------------------------


def test_camera_missing_bad_metadata_still_failure_and_path_scrubbing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_path = _save_video_project(tmp_path / "ep_err", include_bad_meta=True)
    client, app = _make_client(tmp_path, served_project=proj_path, runner=_FailingRunner())

    missing = client.get("/api/video/manifest/unknown12345")
    assert missing.status_code == 404
    assert missing.headers["X-Sharecut-Error-Code"] == "camera_media_missing"

    bad_key = client.get("/api/video/manifest/short")
    assert bad_key.status_code == 400
    assert bad_key.headers["X-Sharecut-Error-Code"] == "invalid_video_cache_key"

    bad_meta = client.get("/api/video/manifest/nometa123456")
    assert bad_meta.status_code == 409
    assert bad_meta.headers["X-Sharecut-Error-Code"] == "video_metadata_missing"

    gone = client.get(f"/api/video/still/{FP}", params={"source_sec": 1.0})
    assert (gone.status_code, gone.headers["X-Sharecut-Error-Code"]) == (409, "video_file_missing")
    (proj_path.parent / "raw").mkdir(exist_ok=True)
    (proj_path.parent / "raw/cam1.mov").write_bytes(b"camera")
    monkeypatch.setattr(_video_file_check, "is_another_file", lambda *_: False)
    still_fail = client.get(f"/api/video/still/{FP}", params={"source_sec": 1.0})
    assert still_fail.status_code == 500
    assert still_fail.headers["X-Sharecut-Error-Code"] == "video_still_failed"
    assert str(tmp_path) not in still_fail.text

    for bad_sec in (-1.0, float("nan"), float("inf")):
        bad_q = client.get(f"/api/video/still/{FP}", params={"source_sec": str(bad_sec)})
        assert bad_q.status_code == 400
        assert bad_q.headers["X-Sharecut-Error-Code"] == "invalid_arguments"

    # Error detail containing a host path must be scrubbed.
    def _leaking_inspect(*_args: Any, **_kwargs: Any) -> Any:
        raise CodedValueError(f"failed at {tmp_path}/secret/dir", code="invalid_arguments")

    monkeypatch.setattr(
        app.state.video_proxy_service, "inspect_video_cache_storage", _leaking_inspect
    )
    from podcast_mcp.gui.routes.deps import SCRUBBED_PATH_DETAIL

    scrubbed = client.get("/api/video/storage")
    assert scrubbed.status_code == 400
    assert scrubbed.json()["detail"] == SCRUBBED_PATH_DETAIL
    assert "Request failed" not in scrubbed.text
    assert str(tmp_path) not in scrubbed.text


def test_evict_scrubs_host_path_from_unsafe_cache_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_path = _save_video_project(tmp_path / "ep_sym")
    client, _ = _make_client(tmp_path, served_project=proj_path)

    outside = tmp_path / "outside"
    outside.mkdir()
    artifacts = proj_path.parent / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    (artifacts / "video").symlink_to(outside)

    resp = client.post("/api/video/storage/evict", json={"target_bytes": 0})
    assert resp.status_code == 200
    assert resp.json()["skipped_unsafe_entries"] == ["unsafe_cache_root"]
    assert str(tmp_path) not in resp.text


@pytest.mark.parametrize(
    ("url", "payload"),
    [
        ("/api/video/storage/evict", {"target_bytes": -1}),
        ("/api/video/storage/evict", {"target_bytes": True}),
        ("/api/video/storage/evict", {"target_bytes": 1.5}),
        ("/api/video/storage/evict", {"target_bytes": "10"}),
        ("/api/video/storage/evict", {"active_quick_fps": FP}),
        ("/api/video/storage/evict", {"active_quick_fps": [123]}),
        ("/api/video/prepare", {"playhead_sec": -1.0}),
        ("/api/video/prepare", {"playhead_sec": True}),
        ("/api/video/prepare", {"include_1080p": "true"}),
        ("/api/video/prepare", {"retry": 1}),
    ],
)
def test_hostile_request_payloads_rejected_422(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, url: str, payload: dict[str, Any]
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_path = _save_video_project(tmp_path / "ep_422")
    client, _ = _make_client(tmp_path, served_project=proj_path)

    resp = client.post(
        url, content=json.dumps(payload), headers={"Content-Type": "application/json"}
    )
    assert resp.status_code == 422
    assert resp.headers["X-Sharecut-Error-Code"] == "invalid_request"


def test_evict_rejects_invalid_quick_fp_item_in_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_path = _save_video_project(tmp_path / "ep_badfp")
    client, _ = _make_client(tmp_path, served_project=proj_path)

    resp = client.post("/api/video/storage/evict", json={"active_quick_fps": ["../escape"]})
    assert resp.status_code == 400
    assert resp.headers["X-Sharecut-Error-Code"] == "invalid_video_cache_key"


# --- host-only middleware & authz gates --------------------------------------------------------


def test_host_origin_binding_and_host_gate_enforce_host_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_path = _save_video_project(tmp_path / "ep_auth")
    client, _ = _make_client(tmp_path, served_project=proj_path)

    evil_origin = client.get("/api/video/storage", headers={"Origin": "https://evil.example"})
    assert evil_origin.status_code == 403

    evil_host = client.get("/api/video/storage", headers={"Host": "evil.example"})
    assert evil_host.status_code == 400

    relayed = client.get("/api/video/storage", headers={"X-Sharecut-Relayed": "1"})
    assert relayed.status_code == 403
    assert relayed.headers["X-Sharecut-Error-Code"] == "authz_denied"

    monkeypatch.setenv("PODCAST_SESSION_AUTHZ", "strict")
    monkeypatch.setenv("PODCAST_SESSION_TOKEN", "host-secret-token")
    remote_client = TestClient(client.app, client=("203.0.113.10", 50000))
    no_token = remote_client.get("/api/video/storage")
    assert no_token.status_code == 403
    assert no_token.headers["X-Sharecut-Error-Code"] == "authz_denied"

    wrong_token = remote_client.get(
        "/api/video/storage", headers={"X-Podcast-Token": "guest-share-token"}
    )
    assert wrong_token.status_code == 403
    assert wrong_token.headers["X-Sharecut-Error-Code"] == "authz_denied"

    with_token = remote_client.get(
        "/api/video/storage", headers={"X-Podcast-Token": "host-secret-token"}
    )
    assert with_token.status_code == 200
    assert with_token.json()["visible"] is True


def test_video_asset_serving_ranges_mimes_and_security(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    ep_a = tmp_path / "ep_assets"
    ep_b = tmp_path / "ep_other"
    proj_path = _save_video_project(ep_a)
    other_path = _save_video_project(ep_b)

    def _custom_runner(argv: Sequence[str]) -> None:
        out = Path(argv[-1])
        name = out.name
        if "seg_" in name:
            out.write_bytes(bytes(range(64)))
        elif "sheet_" in name:
            out.write_bytes(b"JPEG-SPRITE-DATA")
        else:
            out.write_bytes(b"JPEG-STILL-DATA")

    client, app = _make_client(tmp_path, served_project=proj_path, runner=_custom_runner)

    assert client.post("/api/video/prepare", json={"include_1080p": True}).status_code == 200
    _wait_prepared(client)
    still_res = client.get(f"/api/video/still/{FP}", params={"source_sec": 1.0})
    assert still_res.status_code == 200
    manifest_res = client.get(f"/api/video/manifest/{FP}")
    assert manifest_res.status_code == 200
    manifest = manifest_res.json()

    mp4_key = manifest["tiers"]["proxy_540p"][0]["asset_key"]
    sprite_key = manifest["sprites"][0]["asset_key"]
    still_key = still_res.json()["asset_key"]

    full = client.get(f"/api/video/assets/{FP}/{mp4_key}")
    assert full.status_code == 200
    assert full.headers["content-type"] == "video/mp4"
    assert full.headers["accept-ranges"] == "bytes"
    assert full.headers["x-content-type-options"] == "nosniff"
    assert full.headers["cache-control"] == "private, max-age=300"
    assert full.content == bytes(range(64))

    head = client.head(f"/api/video/assets/{FP}/{mp4_key}")
    assert head.status_code == 200
    assert head.headers["content-type"] == "video/mp4"
    assert head.headers["content-length"] == "64"
    assert head.content == b""

    ranged = client.get(f"/api/video/assets/{FP}/{mp4_key}", headers={"Range": "bytes=0-15"})
    assert ranged.status_code == 206
    assert ranged.headers["accept-ranges"] == "bytes"
    assert ranged.headers["content-range"] == "bytes 0-15/64"
    assert ranged.headers["content-length"] == "16"
    assert ranged.headers["x-content-type-options"] == "nosniff"
    assert ranged.content == bytes(range(16))

    for key, mime, payload in (
        (sprite_key, "image/jpeg", b"JPEG-SPRITE-DATA"),
        (still_key, "image/jpeg", b"JPEG-STILL-DATA"),
    ):
        img = client.get(f"/api/video/assets/{FP}/{key}")
        assert img.status_code == 200
        assert img.headers["content-type"] == mime
        assert img.headers["x-content-type-options"] == "nosniff"
        assert img.content == payload

    cache_entry = app.state.video_proxy_service.cache_location().cache_root / FP
    (cache_entry / "stills" / "frame.png").write_bytes(b"PNG-DATA")
    (cache_entry / "sprites" / "sheet_0009.webp").write_bytes(b"WEBP-DATA")
    assert (
        client.get(f"/api/video/assets/{FP}/stills/frame.png").headers["content-type"]
        == "image/png"
    )
    assert (
        client.get(f"/api/video/assets/{FP}/sprites/sheet_0009.webp").headers["content-type"]
        == "image/webp"
    )

    # Unknown / cross-project quick_fp refused
    unk = client.get(f"/api/video/assets/unknown12345/{mp4_key}")
    assert unk.status_code == 404
    assert unk.headers["X-Sharecut-Error-Code"] == "camera_media_missing"

    cross_proj = client.get(f"/api/video/assets/{FP}/{mp4_key}", params={"path": str(other_path)})
    assert cross_proj.status_code == 403
    assert cross_proj.headers["X-Sharecut-Error-Code"] == "project_path_not_allowed"

    # Host-only relay header blocked
    relayed = client.get(f"/api/video/assets/{FP}/{mp4_key}", headers={"X-Sharecut-Relayed": "1"})
    assert relayed.status_code == 403
    assert relayed.headers["X-Sharecut-Error-Code"] == "authz_denied"

    # Missing file -> 404 not_found
    missing_asset = client.get(f"/api/video/assets/{FP}/proxies/540p/seg_99999.mp4")
    assert missing_asset.status_code == 404
    assert missing_asset.headers["X-Sharecut-Error-Code"] == "not_found"

    # Directory path, staging part- files, disallowed extensions, traversal -> 400
    (cache_entry / "proxies" / "540p" / "subdir.mp4").mkdir(parents=True, exist_ok=True)
    (cache_entry / "proxies" / "540p" / "part-seg_00000-1234.mp4").write_bytes(b"TEMP-PARTIAL")
    (cache_entry / "stills" / "part-still_1000-99.jpg").write_bytes(b"TEMP-STILL")
    for bad_suffix in (
        "proxies/540p/subdir.mp4",
        "proxies/540p/part-seg_00000-1234.mp4",
        "proxies/540p/PART-seg_00000-1234.mp4",
        "stills/part-still_1000-99.jpg",
        "sprites/manifest.json",
        "stills/notes.txt",
        "proxies/540p/script.py",
        "other/seg_00000.mp4",
        "%2e%2e/secret.mp4",
        "%252e%252e/secret.mp4",
        "/etc/passwd",
        "proxies\\540p\\seg_00000.mp4",
    ):
        bad = client.get(f"/api/video/assets/{FP}/{bad_suffix}")
        assert bad.status_code == 400, (bad_suffix, bad.status_code, bad.text)
        assert str(tmp_path) not in bad.text
    for staging_suffix in ("proxies/540p/part-seg_00000-1234.mp4", "stills/part-still_1000-99.jpg"):
        staged_get = client.get(f"/api/video/assets/{FP}/{staging_suffix}")
        assert staged_get.status_code == 400
        assert staged_get.headers["X-Sharecut-Error-Code"] == "invalid_arguments"
        staged_head = client.head(f"/api/video/assets/{FP}/{staging_suffix}")
        assert staged_head.status_code == 400
        assert staged_head.headers["X-Sharecut-Error-Code"] == "invalid_arguments"

    # Symlink escape pointing outside cache root -> refused cleanly without leaking path
    secret = tmp_path / "host_secret.mp4"
    secret.write_bytes(b"SECRET")
    (cache_entry / "sprites" / "leak.jpg").symlink_to(secret)
    sym = client.get(f"/api/video/assets/{FP}/sprites/leak.jpg")
    assert sym.status_code == 400
    assert sym.headers["X-Sharecut-Error-Code"] == "unsafe_video_cache_path"
    assert str(tmp_path) not in sym.text


def test_prepare_reports_a_failure_until_retry_and_skips_a_camera_without_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_path = _save_video_project(tmp_path / "ep_fail", include_bad_meta=True)
    client, app = _make_client(tmp_path, served_project=proj_path, runner=_FailingRunner())

    client.post("/api/video/prepare", json={})
    failed = [
        _camera_row(FP, "failed", 0, 7, error_code="video_file_missing", missing_file="cam1.mov"),
        _camera_row(FP_B, "failed", 0, 5, error_code="video_file_missing", missing_file="cam2.mov"),
    ]
    assert _wait_prepared(client) == failed
    # Opening the monitor again does not start it over.
    assert client.post("/api/video/prepare", json={}).json()["cameras"] == failed

    app.state.video_proxy_service._runner = _FakeRunner()
    client.post("/api/video/prepare", json={"retry": True})
    assert [row["state"] for row in _wait_prepared(client)] == ["ready", "ready"]


def test_prepare_cancel_keeps_finished_previews(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_path = _save_video_project(tmp_path / "ep_cancel")
    started, release = threading.Event(), threading.Event()
    fake = _FakeRunner()

    def runner(argv: Sequence[str]) -> None:
        if len(fake.calls) == 2:
            started.set()
            assert release.wait(20)
        fake(argv)

    client, _ = _make_client(tmp_path, served_project=proj_path, runner=runner)
    client.post("/api/video/prepare", json={})
    assert started.wait(20)
    cancelled = client.post("/api/video/prepare/cancel")
    release.set()
    assert cancelled.json()["cameras"] == [
        _camera_row(FP, "cancelled", 1, 7),
        _camera_row(FP_B, "cancelled", 1, 5),
    ]


def test_the_timeline_route_and_prepare_follow_cuts_and_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    proj_path = _save_video_project(tmp_path / "ep")
    project = load_project(proj_path)
    camera = project.timeline.cameras[0]
    camera.follows_track_id = "track-0"
    camera.media[0].sync = [sync_to("cm1", "lead-0", 2.0)]
    project.sources.append(lead_source(0, 60.0))
    project.timeline.tracks.append(dialogue_track(0))
    project.timeline.clips = [lane_clip("a", 0.0, 0.0, 4.0), lane_clip("b", 4.0, 10.0, 20.0)]
    save_project(project)
    runner = _FakeRunner()
    client, _ = _make_client(tmp_path, served_project=proj_path, runner=runner)

    assert client.get("/api/video/timeline").json() == {
        "visible": True,
        "cameras": [
            {
                "camera_id": "cam1",
                "synced": True,
                "files": [FP, FP_B],
                "spans": [[0.0, 4.0, 0, 2.0, 1.0], [4.0, 14.0, 0, 12.0, 1.0]],
            }
        ],
        "picture": [[0.0, 14.0, "cam1", []]],
        "stand_ins": [],
    }
    # At 10 s the show reads the camera at 18 s, so its second 10 s file is built first.
    client.post("/api/video/prepare", json={"playhead_sec": 10.0})
    _wait_prepared(client)
    built = [Path(argv[-1]).name for argv in runner.calls if FP in str(argv[-1])]
    assert next(name.split("-")[1] for name in built if "seg" in name) == "seg_00001"

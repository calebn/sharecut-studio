"""B-roll gets previews like a camera, so that it can play in the app's picture (#6045)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from tests.polling import wait_for
from tests.test_video_proxies_routes import FP, FP_B, _FakeRunner, _make_client, _save_video_project

from podcast_mcp.engines.video_identity import compute_quick_fp
from podcast_mcp.gui.routes.review_picture import _live_quick_fp
from podcast_mcp.models import EpisodeProject, Overlay, SourceRecording, load_project, save_project
from podcast_mcp.models.video import VideoStreamInfo
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import (
    preview_places,
    project_clip_files,
    project_preview_sources,
    video_prepare_queue,
)
from podcast_mcp.util.coded_error import CodedFileNotFoundError


@pytest.fixture(autouse=True)
def _stop_prepare_queue() -> Iterator[None]:
    yield
    video_prepare_queue().stop()


def _clip(source_id: str, seconds: float = 600.0, **video: Any) -> SourceRecording:
    info = {"codec": "h264", "width": 1920, "height": 1080, "fps_num": 25, "fps_den": 1, **video}
    return SourceRecording(
        id=source_id,
        path=f"raw/{source_id}.mp4",
        duration_sec=seconds,
        video=VideoStreamInfo(duration_sec=seconds, **info),
    )


@pytest.fixture
def episode(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Two cameras, a ten minute clip used twice in its fourth minute, and a missing one."""
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    path = _save_video_project(tmp_path / "ep")
    project = load_project(path)
    project.sources += [_clip("city", rotation=90), _clip("gone")]
    project.timeline.program.overlays = [
        Overlay(id="b1", kind="broll", start=2.0, end=6.0, ref="city", source_start=185.0),
        Overlay(id="b2", kind="broll", start=12.0, end=15.0, ref="city", source_start=202.0),
        Overlay(id="b3", kind="broll", start=16.0, end=17.0, ref="gone"),
    ]
    save_project(project, path)
    (path.parent / "raw").mkdir(exist_ok=True)
    (path.parent / "raw/city.mp4").write_bytes(b"city" * 1000)
    return path


def _city(project: EpisodeProject, workspace: Path) -> str:
    return project_clip_files(project, workspace)["city"].quick_fp


def test_b_roll_is_prepared_only_where_the_show_uses_it(episode: Path, tmp_path: Path) -> None:
    runner = _FakeRunner()
    client, _ = _make_client(tmp_path, served_project=episode, runner=runner)
    fp = compute_quick_fp(episode.parent / "raw/city.mp4").digest

    assert client.post("/api/video/prepare", json={"playhead_sec": 0.0}).status_code == 200
    assert wait_for(lambda: video_prepare_queue()._thread is None, timeout=20)

    rows = {row["quick_fp"]: row for row in client.get("/api/video/prepare").json()["cameras"]}
    assert list(rows) == [FP, FP_B, fp]
    # 185 to 189 and 202 to 205 s: two pieces of ten seconds, in two sizes, and no filmstrip.
    assert (rows[fp]["state"], rows[fp]["done"], rows[fp]["total"]) == ("ready", 4, 4)
    manifest = client.get(f"/api/video/manifest/{fp}").json()
    assert manifest["duration_sec"] == 600.0
    assert manifest["sprites"] == []
    starts = [part["start_sec"] for part in manifest["tiers"]["proxy_540p"]]
    assert starts == [180.0, 200.0]
    key = manifest["tiers"]["proxy_540p"][0]["asset_key"]
    assert client.get(f"/api/video/assets/{fp}/{key}").status_code == 200


def test_the_overlay_list_names_the_file_of_a_clip_that_is_here(
    episode: Path, tmp_path: Path
) -> None:
    client, _ = _make_client(tmp_path, served_project=episode)
    answer = client.get("/api/video/overlays")
    clips = {row["id"]: row["clip"] for row in answer.json()["overlays"]}
    # As it is shown: this one was filmed upright.
    shown = {"width": 1080, "height": 1920, "duration_sec": 600.0}
    fp = _city(load_project(episode), episode.parent)
    assert clips == {"b1": {"quick_fp": fp, **shown}, "b2": {"quick_fp": fp, **shown}, "b3": None}
    assert str(tmp_path) not in answer.text


def test_a_clip_is_prepared_from_what_shows_now_or_next(episode: Path) -> None:
    project, workspace = load_project(episode), episode.parent
    fp = _city(project, workspace)
    places = [preview_places(project, workspace, sec)[fp] for sec in (0.0, 4.0, 8.0, 99.0)]
    assert [place.sec for place in places] == [185.0, 187.0, 202.0, 185.0]
    assert [place.away_sec for place in places] == [2.0, 0.0, 4.0, 84.0]


def test_a_file_that_is_in_the_project_twice_gets_the_parts_of_both(episode: Path) -> None:
    project, workspace = load_project(episode), episode.parent
    again = _clip("again")
    again.path = "raw/city.mp4"
    project.sources.append(again)
    project.timeline.program.overlays.insert(
        0, Overlay(id="b4", kind="broll", start=8.0, end=10.0, ref="again", source_start=500.0)
    )
    fp = _city(project, workspace)
    parts = {src.quick_fp: src.only_spans for src in project_preview_sources(project, workspace)}
    assert set(parts[fp] or ()) == {(185.0, 189.0), (202.0, 205.0), (500.0, 502.0)}
    at = [preview_places(project, workspace, sec)[fp].sec for sec in (0.0, 7.0, 11.0)]
    assert at == [185.0, 500.0, 202.0]


def test_a_file_that_is_also_a_camera_stays_the_cameras(episode: Path) -> None:
    project, workspace = load_project(episode), episode.parent
    camera = project.source_by_id("s_cam1")
    assert camera is not None and camera.storage is not None
    camera.storage.quick_fp = _city(project, workspace)
    sources = project_preview_sources(project, workspace)
    assert [source.quick_fp for source in sources] == [camera.storage.quick_fp, FP_B]
    assert sources[0].only_spans is None


def test_a_replaced_clip_gets_previews_of_its_own(episode: Path) -> None:
    project, workspace = load_project(episode), episode.parent
    before = _city(project, workspace)
    (workspace / "raw/city.mp4").write_bytes(b"town" * 1000)
    assert _city(project, workspace) != before


def test_making_room_spares_b_roll_in_use(episode: Path, tmp_path: Path) -> None:
    client, _ = _make_client(tmp_path, served_project=episode, runner=_FakeRunner())
    client.post("/api/video/prepare", json={"playhead_sec": 0.0})
    assert wait_for(lambda: video_prepare_queue()._thread is None, timeout=20)
    fp = _city(load_project(episode), episode.parent)

    assert client.get("/api/video/storage").json()["reclaimable_bytes"] == 0
    body = {"target_bytes": 0, "active_quick_fps": [FP]}
    kept = client.post("/api/video/storage/evict", json=body).json()
    assert kept["evicted_quick_fps"] == [FP_B]
    assert set(kept["skipped_active_quick_fps"]) == {FP, fp}
    everything = client.post("/api/video/storage/evict", json={"target_bytes": 0}).json()
    assert set(everything["evicted_quick_fps"]) == {FP, fp}


def test_a_review_link_does_not_serve_the_file_of_a_clip(episode: Path) -> None:
    ws = ProjectWorkspace.open(episode)
    assert _live_quick_fp(ws, FP) == FP
    with pytest.raises(CodedFileNotFoundError) as refused:
        _live_quick_fp(ws, _city(ws.project, episode.parent))
    assert refused.value.code == "camera_media_missing"

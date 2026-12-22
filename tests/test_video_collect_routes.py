"""Host routes for Collect media and the offline slate's file state (#6033, VID-06)."""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.test_video_ingest_routes import _make_client

from podcast_mcp.engines.video_identity import compute_quick_fp
from podcast_mcp.models import EpisodeProject, SourceRecording, Track, save_project
from podcast_mcp.models.timeline import MediaAsset
from podcast_mcp.models.video import (
    Camera,
    CameraMedia,
    MediaStorage,
    RemoteCopy,
    VideoStreamInfo,
)

PAYLOAD = b"camera-frames-" * 512


def _project(
    tmp_path: Path, *, storage: MediaStorage | None = None, path: str | None = None
) -> tuple[Path, Path]:
    card = tmp_path / "card"
    card.mkdir()
    original = card / "cam.mov"
    original.write_bytes(PAYLOAD)
    fp = compute_quick_fp(original)
    workspace = tmp_path / "ep"
    workspace.mkdir()
    proj = EpisodeProject.create("Video Episode", str(workspace))
    proj.sources = [
        SourceRecording(id="lead", path="raw/lead.wav", speaker="Host", duration_sec=30.0),
        SourceRecording(
            id="cam1_src1",
            path=path if path is not None else str(original),
            duration_sec=12.0,
            video=VideoStreamInfo(
                codec="h264", width=64, height=48, fps_num=30, fps_den=1, duration_sec=12.0
            ),
            storage=storage
            or MediaStorage(mode="reference", quick_fp=fp.digest, size_bytes=fp.size_bytes),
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
            media=[CameraMedia(id="cam1_m1", source_id="cam1_src1")],
        )
    ]
    return save_project(proj), original


def _media(client, project: Path) -> dict:  # type: ignore[no-untyped-def,type-arg]
    body = client.get("/api/video/cameras", params={"path": str(project)}).json()
    return body["cameras"][0]["media"][0]


@pytest.fixture(autouse=True)
def _video_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")


def test_collect_plans_then_copies_and_never_shows_a_host_path(tmp_path: Path) -> None:
    project, original = _project(tmp_path)
    client, _ = _make_client(served_project=project)
    assert _media(client, project)["file_state"] == "present"

    dry = client.post("/api/video/cameras/collect", params={"path": str(project)}, json={})
    assert dry.status_code == 200, dry.text
    plan = dry.json()
    assert (plan["apply"], plan["would_collect"], plan["bytes_to_copy"]) == (
        False,
        1,
        len(PAYLOAD),
    )
    (item,) = plan["items"]
    assert item == {
        "path": "cam.mov",
        "status": "would_collect",
        "dest": "raw/video/cam.mov",
        "bytes": len(PAYLOAD),
        "error": None,
    }
    assert str(tmp_path) not in dry.text

    done = client.post(
        "/api/video/cameras/collect", params={"path": str(project)}, json={"apply": True}
    ).json()
    assert done["collected"] == 1 and done["failures"] == 0
    media = _media(client, project)
    assert media["storage_mode"] == "copy" and media["display_path"] == "raw/video/cam.mov"
    assert media["file_state"] == "present"
    assert original.read_bytes() == PAYLOAD


def test_a_missing_original_shows_offline_and_is_not_collected(tmp_path: Path) -> None:
    project, original = _project(tmp_path)
    original.unlink()
    client, _ = _make_client(served_project=project)
    assert _media(client, project)["file_state"] == "missing"
    done = client.post(
        "/api/video/cameras/collect", params={"path": str(project)}, json={"apply": True}
    ).json()
    assert (done["offline"], done["failures"]) == (1, 1)
    assert done["items"][0]["error"] == "storage_collect_offline"
    assert done["items"][0]["path"] == "cam.mov"


def test_a_file_freed_to_the_bucket_reads_as_released(tmp_path: Path) -> None:
    sha = "a" * 64
    remote = RemoteCopy(
        profile="studio",
        key="originals/cam.mov",
        sha256=sha,
        size_bytes=len(PAYLOAD),
        verified_at="2026-12-20T00:00:00+00:00",
        released=True,
    )
    storage = MediaStorage(mode="copy", sha256=sha, size_bytes=len(PAYLOAD), remote=remote)
    project, _ = _project(tmp_path, storage=storage, path="raw/video/cam.mov")
    client, _ = _make_client(served_project=project)
    assert _media(client, project)["file_state"] == "released"


def test_collect_is_refused_with_video_off_and_takes_only_a_bool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, _ = _project(tmp_path)
    client, _ = _make_client(served_project=project)
    bad = client.post(
        "/api/video/cameras/collect", params={"path": str(project)}, json={"apply": "yes"}
    )
    assert bad.status_code == 422
    extra = client.post(
        "/api/video/cameras/collect", params={"path": str(project)}, json={"other": 1}
    )
    assert extra.status_code == 422
    monkeypatch.setenv("PODCAST_VIDEO", "0")
    off = client.post("/api/video/cameras/collect", params={"path": str(project)}, json={})
    assert off.status_code == 403

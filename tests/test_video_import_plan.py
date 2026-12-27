"""The camera import plan: files, sizes, storage and disk space before anything changes (#6033)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.engines.ffmpeg.probe import ProbeIncomplete, ProbeInvalidData
from podcast_mcp.engines.video_identity import compute_quick_fp
from podcast_mcp.engines.video_ingest_plan import VolumeCapabilities
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import EpisodeProject, SourceRecording, Track, save_project
from podcast_mcp.models.video import Camera, CameraMedia, MediaStorage
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import submit_system_mutation
from podcast_mcp.services.media import CameraImportPlan, VideoImportOptions, plan_camera_import
from podcast_mcp.util.coded_error import CodedValueError

MIB = 1 << 20


def _payload(codec: str = "h264", duration: str | None = "60.0") -> dict[str, Any]:
    video: dict[str, Any] = {
        "index": 0,
        "codec_type": "video",
        "codec_name": codec,
        "width": 3840,
        "height": 2160,
        "r_frame_rate": "30/1",
        "avg_frame_rate": "30/1",
        "pix_fmt": "yuv420p",
    }
    if duration is not None:
        video["duration"] = duration
    return {"streams": [video], "format": {"start_time": "0.0"}}


def _volume(
    free: int = 10**12, *, clone: bool = False
) -> Callable[[Path, Path], VolumeCapabilities]:
    return lambda _src, _dest: VolumeCapabilities(
        supports_clone=clone, is_local_fixed=True, is_same_volume=clone, free_bytes=free
    )


def _workspace(root: Path) -> ProjectWorkspace:
    root.mkdir(parents=True, exist_ok=True)
    return ProjectWorkspace.open(save_project(EpisodeProject.create("Plan", str(root))))


def _file(folder: Path, name: str, size: int = 2 * MIB) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / name
    with path.open("wb") as handle:
        handle.write(name.encode())
        handle.truncate(size)
    return path


def _plan(tmp_path: Path, paths: list[Path], **kwargs: Any) -> CameraImportPlan:
    options = VideoImportOptions(
        probe=kwargs.pop("probe", lambda _p: _payload()),
        volume_probe=kwargs.pop("volume", _volume()),
    )
    return plan_camera_import(
        _workspace(tmp_path / "ep"), source_paths=paths, options=options, **kwargs
    )


def test_a_plan_names_every_file_its_storage_and_the_space_it_needs(tmp_path: Path) -> None:
    small = _file(tmp_path / "cards", "cam_part2.mp4")
    large = _file(tmp_path / "cards", "cam_part1.mp4", (1 << 30) + MIB)

    plan = _plan(tmp_path, [small, large])

    # Chapters come back in the order they are joined, not the order they were typed.
    assert [Path(row.path).name for row in plan.files] == ["cam_part1.mp4", "cam_part2.mp4"]
    assert [row.storage_mode for row in plan.files] == ["reference", "copy"]
    assert [(row.display_width, row.display_height) for row in plan.files] == [(3840, 2160)] * 2
    assert plan.source_bytes == (1 << 30) + 3 * MIB
    assert plan.copy_bytes == 2 * MIB
    assert plan.preview_bytes == sum(row.preview_bytes for row in plan.files) > 0
    assert plan.enough_space is True
    assert plan.ready
    # Nothing was copied or saved.
    assert not (tmp_path / "ep" / "raw" / "video").exists()
    assert sorted(p.name for p in (tmp_path / "ep").rglob("*.mp4")) == []


@pytest.mark.parametrize(
    ("mode", "clone", "stored", "copied"),
    [
        ("copy", True, "copy", (1 << 30) + MIB),
        ("reference", False, "reference", 0),
        ("clone", True, "clone", 0),
        # A clone the disk can't make is a real copy, so it has to fit.
        ("clone", False, "copy", (1 << 30) + MIB),
    ],
)
def test_a_chosen_storage_mode_is_what_the_plan_counts(
    tmp_path: Path, mode: str, clone: bool, stored: str, copied: int
) -> None:
    large = _file(tmp_path / "cards", "cam.mp4", (1 << 30) + MIB)
    plan = _plan(tmp_path, [large], storage_mode=mode, volume=_volume(clone=clone))
    assert plan.files[0].storage_mode == stored
    assert plan.copy_bytes == copied


def test_a_file_that_cannot_be_imported_is_listed_with_its_reason(tmp_path: Path) -> None:
    cards = tmp_path / "cards"
    good = _file(cards, "good.mp4")
    broken = _file(cards, "broken.mp4")
    odd = _file(cards, "odd.mov")
    endless = _file(cards, "endless.mp4")
    slow = _file(cards, "slow.mp4")
    locked = _file(cards, "locked.mp4")
    too_long = cards / f"{'n' * 300}.mp4"

    def probe(path: Path) -> dict[str, Any]:
        if path.name == "broken.mp4":
            raise ProbeInvalidData("ffprobe exited with code 1")
        if path.name == "slow.mp4":
            raise ProbeIncomplete("ffprobe failed to execute")
        if path.name == "locked.mp4":
            raise PermissionError(13, "Permission denied", str(path))
        if path.name == "odd.mov":
            return _payload("cinepak")
        return _payload(duration=None) if path.name == "endless.mp4" else _payload()

    plan = _plan(
        tmp_path,
        [good, broken, odd, endless, cards / "gone.mp4", slow, locked, too_long, good],
        probe=probe,
    )

    refusals = [(Path(row.path).name, row.refusal) for row in plan.files]
    reasons = dict(reversed(refusals))
    assert reasons["good.mp4"] is None
    assert reasons["broken.mp4"] == (
        "broken.mp4 can't be read as video. It may be damaged or still copying."
    )
    assert reasons["slow.mp4"] == "slow.mp4 couldn't be checked. Try again."
    assert reasons["locked.mp4"] == "This computer can't open locked.mp4."
    assert reasons[too_long.name] is not None
    assert "cinepak" in (reasons["odd.mov"] or "")
    # Its header has no length, and no picture is in it to measure.
    assert reasons["endless.mp4"] == "endless.mp4 couldn't be checked. Try again."
    assert "not a regular video file" in (reasons["gone.mp4"] or "")
    assert ("good.mp4", "good.mp4 is listed twice.") in refusals
    assert plan.source_bytes == 2 * MIB
    assert not plan.ready


def test_a_file_that_is_there_already_is_listed_with_its_camera(tmp_path: Path) -> None:
    ws = _workspace(tmp_path / "ep")
    cards = tmp_path / "cards"
    first, later = _file(cards, "C0001.MP4"), _file(cards, "C0002.MP4")
    twin = cards / "C0002 copy.MP4"
    twin.write_bytes(later.read_bytes())

    def add_camera(project: EpisodeProject) -> None:
        project.timeline.tracks.append(Track(id="host", label="Host", speaker="Host"))
        source = SourceRecording(
            id="src",
            path=str(first),
            storage=MediaStorage(mode="reference", quick_fp=compute_quick_fp(first).digest),
        )
        project.sources.append(source)
        media = [CameraMedia(id="m1", source_id="src")]
        camera = Camera(id="cam1", label="Wide", follows_track_id="host", media=media)
        project.timeline.cameras.append(camera)

    submit_system_mutation(ws, "camera", add_camera, mode="mutate", client_id="system:test")
    options = VideoImportOptions(probe=lambda _p: _payload(), volume_probe=_volume())
    paths = [first, later, twin]
    plan = plan_camera_import(ws, source_paths=paths, camera_id="cam1", options=options)
    assert [(Path(row.path).name, row.refusal) for row in plan.files] == [
        ("C0002.MP4", None),
        ("C0001.MP4", "C0001.MP4 is already in Wide."),
        ("C0002 copy.MP4", "C0002 copy.MP4 is the same file as C0002.MP4."),
    ]
    assert not plan.ready
    # A new camera may show the same file.
    assert plan_camera_import(ws, source_paths=[first], options=options).ready
    with pytest.raises(CodedValueError, match="Unknown camera"):
        plan_camera_import(ws, source_paths=[first], camera_id="cam9", options=options)


def test_too_little_space_stops_the_import(tmp_path: Path) -> None:
    one = _file(tmp_path / "cards", "wide.mp4")
    full = _plan(tmp_path, [one], volume=_volume(free=MIB))
    assert (full.enough_space, full.free_bytes, full.ready) == (False, MIB, False)


@pytest.mark.parametrize(
    ("starts", "together"),
    [
        pytest.param({"a.mp4": 0, "b.mp4": 61}, False, id="stopped and started again"),
        pytest.param({"a.mp4": 0, "b.mp4": 5}, True, id="two cameras at once"),
        pytest.param({"a.mp4": 0}, False, id="one file without a clock"),
        # Some cameras note when a file was finished: the short one began after the long one.
        pytest.param({"a.mp4": 60, "short.mp4": 75}, False, id="noted at the end"),
        # A camera gives all the chapters of a recording the time it started.
        pytest.param({"GX010007.mp4": 0, "GX020007.mp4": 0, "b.mp4": 125}, False, id="chapters"),
        pytest.param({"GX010007.mp4": 0, "GX020007.mp4": 0, "b.mp4": 5}, True, id="beside them"),
        pytest.param(
            {"GX010007.mp4": 60, "GX020007.mp4": 120, "b.mp4": 121}, True, id="noted one by one"
        ),
    ],
)
def test_files_recorded_at_the_same_time_may_be_two_cameras(
    tmp_path: Path, starts: dict[str, int], together: bool
) -> None:
    def probe(path: Path) -> dict[str, Any]:
        payload = _payload(duration="10.0" if path.name == "short.mp4" else "60.0")
        if path.name in starts:
            noted = datetime(2026, 5, 1, 10, tzinfo=UTC) + timedelta(seconds=starts[path.name])
            payload["format"]["tags"] = {"creation_time": noted.isoformat()}
        return payload

    names = [*starts, *([] if len(starts) > 1 else ["b.mp4"])]
    plan = _plan(tmp_path, [_file(tmp_path / "cards", name) for name in names], probe=probe)
    assert plan.same_time is together
    # The files say when, not whose they are, so the choice stays with the person.
    assert plan.ready


def test_the_route_answers_with_names_and_never_a_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    ws = _workspace(tmp_path / "ep")
    outside = _file(tmp_path / "cards", "cam.mp4")
    app = create_app(served_project=ws.path)
    app.state.video_ingest_options = VideoImportOptions(
        probe=lambda _p: _payload(), volume_probe=_volume()
    )
    client = TestClient(app, client=("127.0.0.1", 50000))
    res = client.post(
        "/api/video/cameras/preflight",
        json={"source_paths": [str(outside), str(tmp_path / "cards" / "gone.mp4")]},
    )
    assert res.status_code == 200
    body = res.json()
    assert [row["path"] for row in body["files"]] == ["cam.mp4", "gone.mp4"]
    assert body["files"][0]["storage_mode"] == "copy"
    assert body["ready"] is False
    assert str(tmp_path) not in res.text

    mixed = client.post(
        "/api/video/cameras/preflight",
        json={"source_paths": ["../cam.mp4", "~nosuchuser/cam.mp4", str(outside)]},
    ).json()
    assert [(row["path"], row["refusal"]) for row in mixed["files"]] == [
        ("cam.mp4", None),
        ("cam.mp4", "Enter the file's full path. Links and '..' don't work here."),
        ("cam.mp4", "Enter the file's full path. Links and '..' don't work here."),
    ]
    assert mixed["ready"] is False

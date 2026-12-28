"""Camera video in the project's own bucket: copied, freed and fetched back like audio (#6785)."""

from __future__ import annotations

import hashlib
import json
import os
import threading
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
from tests.fake_s3_server import FakeS3Server, Fault
from tests.test_storage_release import _release, _remote, _sync
from tests.test_storage_restore import MemStore
from tests.test_storage_restore_on_demand import _dispatcher_grant as _dispatcher_grant
from tests.test_storage_restore_on_demand import host as host
from tests.test_storage_restore_on_demand import profiles as profiles
from tests.test_storage_restore_on_demand import store as store
from tests.test_video_export_master import _PROBE, _Muxed
from tests.test_video_export_master import episode as episode

from podcast_mcp.engines.video_cache import ensure_cache_entry
from podcast_mcp.engines.video_identity import compute_quick_fp
from podcast_mcp.engines.video_plan import _media_key
from podcast_mcp.models import EpisodeProject, load_project, save_project
from podcast_mcp.models.episode import SourceRecording
from podcast_mcp.models.social import SocialClipCandidate
from podcast_mcp.models.storage import ProjectStorage, ProjectStorageMode, StorageTarget
from podcast_mcp.models.video import MediaStorage, Overlay, Shot, VideoStreamInfo
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import (
    SocialClipRenderOptions,
    VideoExportRequest,
    render_video_export,
    restore_freed,
    restore_on_demand,
    storage_release,
    storage_restore,
    storage_sync,
    storage_transfer,
    streamed_download,
    video_clips_export,
    video_render,
)
from podcast_mcp.services.media.storage_picture import IN_PICTURE, NO_PREVIEWS
from podcast_mcp.services.media.storage_profiles import (
    ByoCredentials,
    ByoProfile,
    ByoProfileStore,
)
from podcast_mcp.services.media.storage_summary import read_status
from podcast_mcp.services.media.video_project_cameras import project_camera_sources
from podcast_mcp.services.media.video_proxies import VideoProxyService
from podcast_mcp.services.media.video_render import VideoRenderOptions
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.object_store import MULTIPART_PART_BYTES as PART
from podcast_mcp.util.object_store import ObjectStoreClient, RangeReadError
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.workspace_paths import SourceReleasedError

HYBRID = ProjectStorage(
    mode=ProjectStorageMode.HYBRID, target=StorageTarget.BYO, byo_profile="studio"
)
VIDEO = VideoStreamInfo(codec="h264", width=1920, height=1080, fps_num=30, duration_sec=10.0)


def _edit(path: Path, change: Callable[[EpisodeProject], None]) -> None:
    project = load_project(path)
    change(project)
    save_project(project, path)


@pytest.fixture
def show(episode: ProjectWorkspace, host: ByoProfileStore) -> Path:
    """A show with one track and one camera, kept in a bucket."""

    def keep(project: EpisodeProject) -> None:
        project.storage = HYBRID
        camera = project.source_by_id("cam")
        assert camera is not None
        raw = project.workspace_path() / camera.path
        camera.storage = MediaStorage(mode="copy", quick_fp=compute_quick_fp(raw).digest)

    _edit(episode.path, keep)
    return episode.path


def _make_previews(path: Path) -> None:
    project = load_project(path)
    service = VideoProxyService(path.parent)
    root = service.cache_location().cache_root
    for source in project_camera_sources(project, path.parent):
        entry = ensure_cache_entry(root, source.quick_fp)
        for job in source.previews():
            (entry / job.asset_key).parent.mkdir(parents=True, exist_ok=True)
            (entry / job.asset_key).write_bytes(b"made")


@pytest.fixture
def freed(show: Path, profiles: ByoProfileStore, store: MemStore) -> Path:
    """The same show with both originals only in the bucket."""
    _make_previews(show)
    _sync(show, profiles, store)
    assert _release(show, profiles, store).wire()["released"] == 2
    assert not list((show.parent / "raw").iterdir())
    return show


def _here(path: Path) -> set[str]:
    return {file.name for file in (path.parent / "raw").iterdir()}


def test_a_copy_takes_cameras_in_the_project_and_leaves_those_kept_elsewhere(
    show: Path, tmp_path: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    card = tmp_path / "card.mp4"
    card.write_bytes(b"on a card")
    elsewhere = SourceRecording(
        id="card", path=str(card), video=VIDEO, storage=MediaStorage(mode="reference")
    )
    _edit(show, lambda project: project.sources.append(elsewhere))

    result = _sync(show, profiles, store)

    assert result.wire()["uploaded"] == 2 and result.wire()["failed"] == 0
    assert result.kept_outside == [str(card)]
    assert b"camera" in {data for data, _meta in store.objects.values()}
    files = read_status(str(show), profiles=profiles).files
    assert (files["copied"]["count"], files["outside"]["count"]) == (2, 1)


def test_a_second_copy_reads_no_file_that_was_not_written_since(
    show: Path, profiles: ByoProfileStore, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _sync(show, profiles, store)
    read: list[str] = []
    real = storage_sync.sha256_of
    monkeypatch.setattr(
        storage_sync,
        "sha256_of",
        lambda path, *rest: (read.append(path.name), real(path, *rest))[1],
    )
    _sync(show, profiles, store)
    assert read == []

    camera = show.parent / "raw" / "cam.mp4"
    camera.write_bytes(b"remade")
    os.utime(camera, ns=(1, 1))
    assert _sync(show, profiles, store).wire()["uploaded"] == 1
    assert read == ["cam.mp4"]


def test_a_camera_is_freed_only_once_its_previews_are_made(
    show: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _sync(show, profiles, store)

    kept = {item["path"]: item["error"] for item in _release(show, profiles, store).items}
    assert kept == {"raw/lead.wav": None, "raw/cam.mp4": NO_PREVIEWS}
    assert _here(show) == {"cam.mp4"}
    status = read_status(str(show), profiles=profiles).files
    assert (status["copied"]["count"], status["freeable_bytes"]) == (1, 0)
    assert status["kept_for_picture"] == {"count": 1, "bytes": len(b"camera")}

    _make_previews(show)
    assert read_status(str(show), profiles=profiles).files["freeable_bytes"] == len(b"camera")
    assert _release(show, profiles, store).wire()["released"] == 1
    assert _here(show) == set()


def test_a_picture_that_the_app_shows_from_its_file_is_not_freed(
    show: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    (show.parent / "raw" / "clip.mp4").write_bytes(b"clip")

    def add(project: EpisodeProject) -> None:
        project.sources.append(SourceRecording(id="clip", path="raw/clip.mp4", video=VIDEO))
        project.timeline.program.overlays = [
            Overlay(id="o1", kind="broll", start=1.0, end=2.0, ref="clip")
        ]

    _edit(show, add)
    _make_previews(show)
    _sync(show, profiles, store)

    items = {item["path"]: item["error"] for item in _release(show, profiles, store).items}
    assert items["raw/clip.mp4"] == IN_PICTURE
    assert _here(show) == {"clip.mp4"}


def test_a_picture_added_while_space_is_freed_stays(
    show: Path, profiles: ByoProfileStore, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    (show.parent / "raw" / "clip.mp4").write_bytes(b"clip")
    clip = SourceRecording(id="clip", path="raw/clip.mp4", video=VIDEO)
    _edit(show, lambda project: project.sources.append(clip))
    _make_previews(show)
    _sync(show, profiles, store)
    overlay = Overlay(id="o1", kind="broll", start=1.0, end=2.0, ref="clip")
    look = storage_release._look

    def edited(path: Path, cancel: Any) -> Any:
        if path.name == "clip.mp4":
            _edit(show, lambda project: project.timeline.program.overlays.append(overlay))
        return look(path, cancel)

    monkeypatch.setattr(storage_release, "_look", edited)
    kept = {item["path"]: item["error"] for item in _release(show, profiles, store).items}
    assert kept["raw/clip.mp4"] == IN_PICTURE
    assert _here(show) == {"clip.mp4"}


def test_a_project_that_cannot_be_read_ends_no_run_of_freeing(
    show: Path, profiles: ByoProfileStore, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _make_previews(show)
    _sync(show, profiles, store)

    def unreadable(_ws: ProjectWorkspace) -> EpisodeProject:
        raise PermissionError("held")

    monkeypatch.setattr(ProjectWorkspace, "reload", unreadable)
    result = _release(show, profiles, store)
    assert {item["error"] for item in result.items} == {storage_release.RECORD_FAILED}
    assert _here(show) == {"lead.wav", "cam.mp4"}


def test_playing_fetches_the_sound_and_not_the_camera(freed: Path, store: MemStore) -> None:
    restore_freed(ProjectWorkspace.open(freed))
    assert _here(freed) == {"lead.wav"}
    assert len(store.downloads) == 1


@pytest.fixture
def exports(freed: Path, monkeypatch: pytest.MonkeyPatch) -> ProjectWorkspace:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    ws = ProjectWorkspace.open(freed)
    monkeypatch.setattr(video_render, "_default_runner", _Muxed(ws))
    monkeypatch.setattr(video_render, "probe_video_encoder_tier", lambda _engine: _PROBE)
    return ws


def test_an_export_fetches_the_cameras_it_shows(exports: ProjectWorkspace) -> None:
    def add(project: EpisodeProject) -> None:
        camera = project.source_by_id("cam")
        assert camera is not None
        project.sources.append(camera.model_copy(update={"id": "spare", "path": "raw/spare.mp4"}))

    _edit(exports.path, add)
    render_video_export(exports, VideoExportRequest())
    assert _here(exports.path) == {"lead.wav", "cam.mp4"}


def test_an_export_with_its_own_sound_fetches_only_the_picture(
    exports: ProjectWorkspace, ten_second_silence_wav: Path
) -> None:
    master = exports.path.parent / "export" / "own.wav"
    master.parent.mkdir(exist_ok=True)
    master.write_bytes(ten_second_silence_wav.read_bytes())
    options = VideoRenderOptions(master_audio_path="export/own.wav")
    render_video_export(exports, VideoExportRequest(program=options))
    assert _here(exports.path) == {"cam.mp4"}


def _two_cameras(path: Path, *shots: str) -> None:
    """A second camera that is only in the bucket too, with ten seconds of the show for each shot."""

    def add(project: EpisodeProject) -> None:
        source = project.source_by_id("cam")
        assert source is not None
        project.sources.append(source.model_copy(update={"id": "camb", "path": "raw/camb.mp4"}))
        first = project.timeline.cameras[0]
        media = first.media[0].model_copy(update={"id": "m-b", "source_id": "camb"})
        second = first.model_copy(update={"id": "cam_b", "label": "Wide", "media": [media]})
        project.timeline.cameras.append(second)
        _show(project, first.id if shots == ("a",) else "cam_b")

    _edit(path, add)


def _show(project: EpisodeProject, camera_id: str, end: float = 10.0) -> None:
    project.timeline.program.shots = [Shot(id="s1", cam=camera_id, start=0.0, end=end)]


def test_a_camera_that_runs_on_after_the_show_is_not_fetched(exports: ProjectWorkspace) -> None:
    _two_cameras(exports.path, "b")
    _edit(exports.path, lambda project: _show(project, "cam_b", end=8.0))
    _edit(exports.path, lambda project: setattr(project.timeline, "duration_sec", 8.0))
    exports.reload()
    render_video_export(exports, VideoExportRequest())
    assert _here(exports.path) == {"lead.wav", "camb.mp4"}


def test_a_picture_after_the_end_of_the_show_stops_no_export(exports: ProjectWorkspace) -> None:
    def add(project: EpisodeProject) -> None:
        source = project.source_by_id("cam")
        assert source is not None
        project.sources.append(source.model_copy(update={"id": "late", "path": "raw/late.mp4"}))
        project.timeline.duration_sec = 8.0
        overlay = Overlay(id="o1", kind="broll", start=9.0, end=9.5, ref="late")
        project.timeline.program.overlays.append(overlay)

    _edit(exports.path, add)
    exports.reload()
    render_video_export(exports, VideoExportRequest())
    assert "cam.mp4" in _here(exports.path)


def test_the_empty_file_of_a_killed_restore_is_not_taken_for_the_original(
    freed: Path, store: MemStore
) -> None:
    (freed.parent / "raw" / "lead.wav").touch()
    restore_freed(ProjectWorkspace.open(freed))
    assert (freed.parent / "raw" / "lead.wav").stat().st_size > 0


def test_an_edit_during_the_download_fetches_what_it_shows_too(
    exports: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _two_cameras(exports.path, "a")
    fetch = restore_on_demand._restore

    def edited(*args: Any) -> Mapping[str, str]:
        reasons = fetch(*args)
        _edit(exports.path, lambda project: _show(project, "cam_b"))
        return reasons

    monkeypatch.setattr(restore_on_demand, "_restore", edited)
    render_video_export(exports, VideoExportRequest())
    assert _here(exports.path) == {"lead.wav", "cam.mp4", "camb.mp4"}


def test_an_edit_after_the_download_ends_the_export_with_a_reason(
    exports: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _two_cameras(exports.path, "a")
    ready = video_render.VideoRenderService._validate_readiness

    def edited(service: Any, ws: ProjectWorkspace, *args: Any) -> None:
        if "cam.mp4" in _here(exports.path):
            _edit(exports.path, lambda project: _show(project, "cam_b"))
            ws.reload()
        ready(service, ws, *args)

    monkeypatch.setattr(video_render.VideoRenderService, "_validate_readiness", edited)
    with pytest.raises(CodedValueError, match="Wide are only in your bucket") as refused:
        render_video_export(exports, VideoExportRequest())
    assert refused.value.code == "source_released"


_CLIPS = VideoExportRequest(all_clips=SocialClipRenderOptions(write_sidecar=False))


def _approve(project: EpisodeProject, *starts: float) -> None:
    project.social_clip_candidates = [
        SocialClipCandidate(
            id=f"c{at:g}",
            track_id="host",
            start=at,
            end=at + 1.0,
            title_suggestion=f"At {at:g}",
            approved=True,
        )
        for at in starts
    ]


def _a_clip_of_each_camera(ws: ProjectWorkspace, *lost: str) -> None:
    """Two cameras, with a clip of each, where the bucket has lost the *lost* files."""
    _two_cameras(ws.path, "b")

    def cut(project: EpisodeProject) -> None:
        first = project.timeline.cameras[0].id
        project.timeline.program.shots = [
            Shot(id="s1", cam=first, start=0.0, end=5.0),
            Shot(id="s2", cam="cam_b", start=5.0, end=10.0),
        ]
        for source_id in lost:
            source = project.source_by_id(source_id)
            assert source is not None and source.storage is not None and source.storage.remote
            gone = source.storage.remote.model_copy(update={"key": "lost"})
            source.storage = source.storage.model_copy(update={"remote": gone})
        _approve(project, 1.0, 6.0)

    _edit(ws.path, cut)
    ws.reload()


@pytest.mark.parametrize("claimed", [False, True], ids=["gone", "empty"])
def test_a_picture_that_cannot_be_fetched_stops_only_the_clips_that_show_it(
    exports: ProjectWorkspace, claimed: bool
) -> None:
    _a_clip_of_each_camera(exports, "camb")
    if claimed:  # what a killed fetch leaves on a disk without hard links
        (exports.path.parent / "raw" / "camb.mp4").touch()

    done = render_video_export(exports, _CLIPS).to_dict()

    assert done["summary"] == "Exported 1 of 2 clips."
    assert [clip["title"] for clip in done["clips"]] == ["At 1"]
    assert done["warnings"] == [
        "\"At 6\" wasn't exported: Wide couldn't be fetched from your bucket: the copy is gone "
        "from the bucket."
    ]


_FULL = "couldn't be fetched from your bucket: this computer is out of space."
_GONE = "couldn't be fetched from your bucket: the copy is gone from the bucket."


@pytest.mark.parametrize(
    ("lost", "said"),
    [([], f"Cam A and Wide {_FULL}"), (["camb"], f"Cam A {_FULL} Wide {_GONE}")],
    ids=["one-cause", "two-causes"],
)
def test_a_cause_that_stops_all_clips_is_said_once(
    exports: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch, lost: list[str], said: str
) -> None:
    _a_clip_of_each_camera(exports, *lost)
    monkeypatch.setattr(storage_restore, "_fits", lambda local, _size: local.suffix != ".mp4")
    with pytest.raises(CodedValueError) as refused:
        render_video_export(exports, _CLIPS)
    assert (str(refused.value), refused.value.code) == (said, "source_released")


def test_a_clip_of_a_picture_that_an_edit_brought_in_asks_for_another_export(
    exports: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    _a_clip_of_each_camera(exports, "camb")
    _edit(exports.path, lambda project: _approve(project, 6.0))
    exports.reload()
    held = video_clips_export.held_master

    def edited(ws: ProjectWorkspace, *args: Any, **kwargs: Any) -> Any:
        _edit(exports.path, lambda project: _approve(project, 1.0, 6.0))
        ws.reload()
        return held(ws, *args, **kwargs)

    monkeypatch.setattr(video_clips_export, "held_master", edited)
    with pytest.raises(CodedValueError) as refused:
        render_video_export(exports, _CLIPS)
    assert str(refused.value) == (
        '"At 1" wasn\'t exported: Files of Cam A are only in your bucket. Export again to fetch '
        f'them. If that fails, check the bucket in Storage. "At 6" wasn\'t exported: Wide {_GONE}'
    )


def test_missing_sound_still_stops_all_clips(exports: ProjectWorkspace, store: MemStore) -> None:
    _edit(exports.path, lambda project: _approve(project, 1.0))
    exports.reload()
    store.objects.clear()
    with pytest.raises(SourceReleasedError, match="the copy is gone from the bucket"):
        render_video_export(exports, _CLIPS)


def test_a_preview_of_a_freed_camera_says_where_the_file_is(freed: Path) -> None:
    project = load_project(freed)
    (source,) = project_camera_sources(project, freed.parent)
    service = VideoProxyService(freed.parent, ffmpeg_bin="ffmpeg", runner=lambda _argv: None)
    service.drop_previews(source.quick_fp)
    with pytest.raises(CodedValueError) as refused:
        service.build_camera_proxies(source, max_jobs=1)
    assert refused.value.code == "source_released"


def test_freeing_a_camera_keeps_the_finished_pieces_of_its_export(
    show: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    def key() -> str:
        camera = load_project(show).source_by_id("cam")
        assert camera is not None
        return _media_key(camera)

    before = key()
    _make_previews(show)
    _sync(show, profiles, store)
    _release(show, profiles, store)
    remote = _remote(show, "cam")
    assert remote is not None and remote.sha256 == hashlib.sha256(b"camera").hexdigest()
    assert key() == before


# --- Large files, against a real S3 wire ---------------------------------------------------------


@pytest.fixture
def s3() -> Iterator[FakeS3Server]:
    server = FakeS3Server().start()
    yield server
    server.stop()


def _big_camera(path: Path, parts: int) -> bytes:
    data = b"".join(bytes([number]) * PART for number in range(1, parts)) + b"the rest"
    (path.parent / "raw" / "cam.mp4").write_bytes(data)
    return data


def _ledger(path: Path) -> dict[str, dict[str, object]]:
    file = storage_sync.ledger_path(load_project(path))
    rows: dict[str, dict[str, object]] = json.loads(file.read_text())["entries"]
    return rows


def _parts_sent(s3: FakeS3Server) -> int:
    return sum(method == "PUT" and "partNumber=" in url for method, url in s3.requests)


Sync = Callable[..., storage_sync.SyncResult]


@pytest.fixture
def sync(
    show: Path, profiles: ByoProfileStore, s3: FakeS3Server, monkeypatch: pytest.MonkeyPatch
) -> Sync:
    """Copies the show, one part at a time."""
    monkeypatch.setattr(storage_transfer, "SENDERS", 1)

    def run(stop: Callable[[], bool] | None = None) -> storage_sync.SyncResult:
        return storage_sync.sync_project(
            str(show),
            profiles=profiles,
            client_factory=lambda _config: s3.client(),
            cancel_check=stop,
        )

    return run


def _stop_after(sync: Sync, s3: FakeS3Server, parts: int) -> int:
    before = _parts_sent(s3)
    with pytest.raises(CancelledProgress):
        sync(lambda: _parts_sent(s3) - before >= parts)
    return _parts_sent(s3) - before


def _errors(result: storage_sync.SyncResult) -> list[str]:
    return [item["error"] for item in result.items if item["error"]]


def test_a_stopped_copy_of_a_large_camera_goes_on_where_it_was(
    show: Path,
    sync: Sync,
    profiles: ByoProfileStore,
    s3: FakeS3Server,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    data = _big_camera(show, 6)
    first = _stop_after(sync, s3, 3)
    assert _ledger(show)["raw/cam.mp4"]["upload_id"]

    # A look while the bucket is out of reach forgets nothing.
    s3.faults.append(Fault("HEAD", kind="status", status=503, times=100))
    assert _errors(sync()) == ["storage_sync_head_failed"] * 2
    s3.faults.clear()
    result = sync()

    assert result.wire()["failed"] == 0
    assert first < 6 and _parts_sent(s3) <= first + 6 - 2
    row = _ledger(show)["raw/cam.mp4"]
    assert row["upload_id"] is None and not s3.uploads
    assert s3.client().download_bytes(str(row["key"]), max_bytes=len(data)) == data

    def restore() -> list[str]:
        full = storage_restore.restore_local(
            str(show), profiles=profiles, client_factory=lambda _config: s3.client()
        )
        return [item["error"] for item in full.items if item["error"]]

    (show.parent / "raw" / "cam.mp4").unlink()
    with monkeypatch.context() as small:
        small.setattr(storage_restore, "free_disk_bytes", lambda _folder: len(data))
        assert restore() == [storage_restore.DISK_FULL]
    assert restore() == []
    assert (show.parent / "raw" / "cam.mp4").read_bytes() == data


def test_a_file_that_is_swapped_while_it_is_sent_is_never_taken_for_the_original(
    show: Path, sync: Sync, s3: FakeS3Server, monkeypatch: pytest.MonkeyPatch
) -> None:
    data = _big_camera(show, 6)
    camera, aside = show.parent / "raw" / "cam.mp4", show.parent / "aside.mp4"
    send = ObjectStoreClient.upload_part

    def swap(client: ObjectStoreClient, key: str, upload: str, number: int, body: Any) -> Any:
        if number == 2:
            camera.rename(aside)
            camera.write_bytes(b"x" * len(data))
        return send(client, key, upload, number, body)

    with monkeypatch.context() as during:
        during.setattr(ObjectStoreClient, "upload_part", swap)
        assert _errors(sync()) == ["storage_sync_source_changed"]
    aside.replace(camera)
    assert _errors(sync()) == []
    key = str(_ledger(show)["raw/cam.mp4"]["key"])
    assert s3.client().download_bytes(key, max_bytes=len(data)) == data


def _write_unnoticed(path: Path, data: bytes) -> None:
    """Write the camera, and make the ledger take it for the file it knew."""
    camera = path.parent / "raw" / "cam.mp4"
    camera.write_bytes(data)
    file = storage_sync.ledger_path(load_project(path))
    ledger = json.loads(file.read_text())
    stat = camera.stat()
    row = ledger["entries"]["raw/cam.mp4"]
    row["mtime_ns"], row["ctime_ns"] = stat.st_mtime_ns, stat.st_ctime_ns
    file.write_text(json.dumps(ledger))


@pytest.mark.parametrize("changed", [0, -4], ids=["a-part-already-sent", "a-part-to-send"])
def test_a_copy_never_mixes_two_versions_of_a_file(
    show: Path, sync: Sync, s3: FakeS3Server, changed: int
) -> None:
    data = bytearray(_big_camera(show, 6))
    _stop_after(sync, s3, 3)
    data[changed] ^= 0xFF
    _write_unnoticed(show, bytes(data))

    assert _errors(sync()) == ["storage_sync_source_changed"]
    assert _errors(sync()) == []

    row = _ledger(show)["raw/cam.mp4"]
    assert row["sha256"] == hashlib.sha256(data).hexdigest()
    assert s3.client().download_bytes(str(row["key"]), max_bytes=len(data)) == data
    assert not s3.uploads


def test_an_edit_that_keeps_the_time_of_a_file_is_copied(
    show: Path, sync: Sync, s3: FakeS3Server
) -> None:
    camera = show.parent / "raw" / "cam.mp4"
    sync()
    stat = camera.stat()
    camera.write_bytes(b"CAMERA")
    os.utime(camera, ns=(stat.st_atime_ns, stat.st_mtime_ns))
    assert _errors(sync()) == []
    assert _ledger(show)["raw/cam.mp4"]["sha256"] == hashlib.sha256(b"CAMERA").hexdigest()


def test_a_file_that_freeing_finds_changed_is_read_by_the_next_copy(
    show: Path, sync: Sync, profiles: ByoProfileStore, s3: FakeS3Server
) -> None:
    sync()
    _make_previews(show)
    _write_unnoticed(show, b"CAMERA")

    def free() -> set[str]:
        storage_release.release_local(
            str(show), apply=True, profiles=profiles, client_factory=lambda _config: s3.client()
        )
        return _here(show)

    assert free() == {"cam.mp4"}
    sync()
    assert free() == set()


def test_a_drop_of_the_connection_does_not_end_a_long_download(
    show: Path, sync: Sync, profiles: ByoProfileStore, s3: FakeS3Server, monkeypatch: Any
) -> None:
    data = _big_camera(show, 6)
    sync()
    camera = show.parent / "raw" / "cam.mp4"
    camera.unlink()
    monkeypatch.setattr(streamed_download, "RANGE_BACKOFF_S", 0.001)
    read, drops = ObjectStoreClient.get_range, iter(range(20))

    def dropped(client: ObjectStoreClient, key: str, start: int, end: int, **kw: Any) -> Any:
        if start and next(drops, None) is not None:
            raise RangeReadError("down")
        return read(client, key, start, end, **kw)

    def restore(stop: Callable[[], bool] | None = None) -> None:
        storage_restore.restore_local(
            str(show),
            profiles=profiles,
            client_factory=lambda _config: s3.client(),
            cancel_check=stop,
        )

    monkeypatch.setattr(ObjectStoreClient, "get_range", dropped)
    restore()
    assert camera.read_bytes() == data

    camera.unlink()
    down = threading.Event()

    def gone(*_args: Any, **_kw: Any) -> Any:
        down.set()
        raise RangeReadError("down")

    monkeypatch.setattr(ObjectStoreClient, "get_range", gone)
    with pytest.raises(CancelledProgress):
        restore(down.is_set)
    assert _here(show) == {"lead.wav"}


def test_a_key_that_may_not_list_parts_starts_the_upload_over(
    show: Path, sync: Sync, s3: FakeS3Server
) -> None:
    _big_camera(show, 6)
    _stop_after(sync, s3, 2)
    s3.faults.append(Fault("GET", "uploadId", "status", status=403, times=100))
    assert _errors(sync()) == []
    assert not s3.uploads


def test_an_unfinished_upload_ends_when_its_file_changes_or_leaves(
    show: Path, sync: Sync, s3: FakeS3Server
) -> None:
    camera = show.parent / "raw" / "cam.mp4"
    first = camera.read_bytes()
    sync()
    _big_camera(show, 6)
    _stop_after(sync, s3, 2)
    assert len(s3.uploads) == 1
    camera.write_bytes(first)  # the bucket has this one already
    assert _errors(sync()) == []
    assert not s3.uploads

    _big_camera(show, 5)
    _stop_after(sync, s3, 2)
    assert len(s3.uploads) == 1

    def remove(project: EpisodeProject) -> None:
        project.timeline.cameras = []
        project.sources = [source for source in project.sources if source.id != "cam"]

    _edit(show, remove)
    sync()
    assert not s3.uploads


def test_an_unfinished_upload_ends_when_the_show_moves_to_another_bucket(
    show: Path, sync: Sync, profiles: ByoProfileStore, s3: FakeS3Server
) -> None:
    _big_camera(show, 6)
    _stop_after(sync, s3, 2)
    assert len(s3.uploads) == 1
    other = ByoProfile("other", "https://other.example.test", "auto", "media")
    profiles.add(other, ByoCredentials("an-id", "a-secret"))
    storage = HYBRID.model_copy(update={"byo_profile": "other"})
    _edit(show, lambda project: setattr(project, "storage", storage))
    sync()
    assert not s3.uploads

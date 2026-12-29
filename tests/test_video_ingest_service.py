"""The video camera import, relink and sync service on a real project workspace."""

from __future__ import annotations

import ctypes
import errno
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from podcast_mcp.engines.camera_frame import CameraFrame
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.video_cache import ensure_cache_entry
from podcast_mcp.engines.video_identity import compute_quick_fp
from podcast_mcp.engines.video_ingest_plan import (
    VolumeCapabilities,
    estimate_preview_disk_bytes,
)
from podcast_mcp.engines.video_sync import (
    CameraSyncMeasurement,
    ClapFlashEvidence,
    LedgerAnchor,
    SyncStep,
    sound_measurement,
    timecode_measurement,
)
from podcast_mcp.models import Clip, EpisodeProject, SourceRecording, Track
from podcast_mcp.models.project_format import SUPPORTED_PROJECT_VERSION
from podcast_mcp.models.timeline import MediaAsset, TrackRole
from podcast_mcp.models.video import MAX_SYNC_STEPS
from podcast_mcp.models.video import SyncStep as SavedStep
from podcast_mcp.project.invariants import project_invariant_violations
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import submit_system_mutation
from podcast_mcp.services.media import (
    _camera_files,
    camera_relink,
    plan_camera_import,
    relink_camera_media,
    remove_camera,
)
from podcast_mcp.services.media import video_ingest as vi
from podcast_mcp.services.media._camera_files import FileToRead, ready_files
from podcast_mcp.services.media.camera_sync import (
    SyncCameraResult,
    SyncEvidence,
    sync_camera_to_track,
    sync_row,
)
from podcast_mcp.services.media.video_ingest import (
    VideoImportOptions,
    import_video_camera,
)
from podcast_mcp.services.media.video_program import set_program_mode
from podcast_mcp.services.media.video_proxies import VideoProxyService
from podcast_mcp.util import host_platform
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.workspace_admission import (
    WorkspaceBusyError,
    capture_workspace,
    exclusive_relocation,
)
from podcast_mcp.util.write_failure import ProjectWriteFailedError

FFMPEG = shutil.which("ffmpeg")
FFPROBE = shutil.which("ffprobe")
COPY_VOLUME = VolumeCapabilities(
    supports_clone=False, is_local_fixed=True, is_same_volume=False, free_bytes=10**12
)


def _fake_payload(codec: str = "h264", duration: str | None = "2.0") -> dict[str, Any]:
    video: dict[str, Any] = {
        "index": 0,
        "codec_type": "video",
        "codec_name": codec,
        "width": 64,
        "height": 48,
        "r_frame_rate": "30000/1001",
        "avg_frame_rate": "30000/1001",
        "pix_fmt": "yuv420p",
        "color_transfer": "bt709",
    }
    if duration is not None:
        video["duration"] = duration
    audio = {"index": 1, "codec_type": "audio", "codec_name": "aac", "sample_rate": "48000"}
    audio["channels"] = 2
    return {"streams": [video, audio], "format": {"start_time": "0.0"}}


def _fake_probe(codec: str = "h264", duration: str | None = "2.0") -> Callable[[Path], Any]:
    return lambda _path: _fake_payload(codec, duration)


def _volume(_src: Path, _dest: Path) -> VolumeCapabilities:
    return COPY_VOLUME


def _workspace(tmp_path: Path) -> ProjectWorkspace:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.create(tmp_path / "ep")
    submit_system_mutation(ws, "seeded", _seed_project, mode="mutate", client_id="system:test")
    return ws


def _seed_project(project: EpisodeProject) -> None:
    project.sources.append(
        SourceRecording(
            id="lead", path="raw/lead.wav", speaker="Host", duration_sec=5.0, channels=1
        )
    )
    project.timeline.tracks.append(
        Track(
            id="host",
            label="Host",
            speaker="Host",
            media=MediaAsset(path="raw/lead.wav", duration_sec=5.0),
        )
    )
    project.timeline.tracks.append(Track(id="bed", label="Bed", role=TrackRole.MUSIC))


def _fake_file(directory: Path, name: str, payload: bytes = b"video-bytes") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_bytes(payload)
    return path


def _opts(**kwargs: Any) -> VideoImportOptions:
    return VideoImportOptions(
        probe=kwargs.pop("probe", None) or _fake_probe(),
        **{"volume_probe": _volume, **kwargs},
    )


def _import(ws: ProjectWorkspace, paths: list[Path], **kwargs: Any) -> vi.ImportVideoCameraResult:
    probe = kwargs.pop("probe", None)
    options = kwargs.pop("options", None) or _opts()
    if probe is not None:
        options = replace(options, probe=probe)
    kwargs.setdefault("follows_track_id", "host")
    return import_video_camera(ws, source_paths=paths, options=options, **kwargs)


def _source(ws: ProjectWorkspace, source_id: str) -> SourceRecording:
    source = ws.project.source_by_id(source_id)
    assert source is not None
    return source


def _code(exc: pytest.ExceptionInfo[CodedValueError]) -> str:
    return str(exc.value.code)


# ---------------------------------------------------------------- real ffmpeg clips


def _ffprobe_json(path: Path) -> dict[str, Any]:
    assert FFPROBE is not None
    done = subprocess.run(
        [
            FFPROBE,
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
        timeout=60,
    )
    return json.loads(done.stdout)


def _make_clip(path: Path, tone_hz: int) -> Path:
    if FFMPEG is None or FFPROBE is None:
        pytest.skip("ffmpeg and ffprobe are not installed")
    argv = [FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", "testsrc=size=64x48:rate=10"]
    argv += ["-f", "lavfi", "-i", f"sine=frequency={tone_hz}:sample_rate=8000"]
    argv += ["-t", "1", "-c:v", "prores_ks", "-c:a", "pcm_s16le", str(path)]
    done = subprocess.run(argv, capture_output=True, text=True, timeout=120, check=False)
    if done.returncode != 0:
        pytest.skip(f"no ProRes encoder in this ffmpeg: {done.stderr[:120]}")
    return path


@pytest.fixture
def clips(tmp_path: Path) -> list[Path]:
    folder = tmp_path / "cards"
    folder.mkdir()
    return [_make_clip(folder / "GX010007.mov", 440), _make_clip(folder / "GX020007.mov", 660)]


def test_real_import_saves_reloads_and_undoes(tmp_path: Path, clips: list[Path]) -> None:
    ws = _workspace(tmp_path)
    result = import_video_camera(
        ws,
        source_paths=clips[:1],
        follows_track_id="host",
        storage_mode="reference",
    )
    assert result.camera_id == "cam1" and result.lead_source_id == "lead"
    (media,) = result.media
    assert media.storage_mode == "reference" and media.kind == "file"
    assert not media.synced and media.sync_confidence == 0.0

    reloaded = ProjectWorkspace.open(ws.path).project
    saved = json.loads(ws.path.read_text(encoding="utf-8"))
    assert saved["version"] == SUPPORTED_PROJECT_VERSION
    (camera,) = reloaded.timeline.cameras
    assert camera.follows_track_id == "host" and camera.media[0].source_id == media.source_id
    row = camera.media[0].sync_for("lead")
    assert row is not None and row.unsynced and row.confidence < 3.0
    source = reloaded.source_by_id(media.source_id)
    assert source is not None and source.video is not None and source.storage is not None
    assert source.video.codec == "prores" and (source.video.width, source.video.height) == (64, 48)
    assert source.storage.size_bytes == clips[0].stat().st_size
    assert source.storage.quick_fp == media.quick_fp and source.storage.sha256 == media.sha256
    assert project_invariant_violations(reloaded) == []

    with write_grant(WriteGrantKind.DISPATCHER):
        ws.undo()
    assert ws.project.timeline.cameras == []
    assert [s.id for s in ws.project.sources] == ["lead"]
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.redo()
    assert [c.id for c in ws.project.timeline.cameras] == ["cam1"]
    assert ws.project.source_by_id(media.source_id) is not None


def test_real_import_with_default_video_import_options_and_mp4(tmp_path: Path) -> None:
    if FFMPEG is None or FFPROBE is None:
        pytest.skip("ffmpeg and ffprobe are not installed")
    clip = tmp_path / "cards" / "cam_a.mp4"
    clip.parent.mkdir()
    done = subprocess.run(
        [
            FFMPEG,
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc=size=64x48:rate=30",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:sample_rate=48000",
            "-t",
            "1",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            str(clip),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    if done.returncode != 0:
        pytest.skip(f"h264 mp4 encoder unavailable: {done.stderr[:120]}")

    ws = _workspace(tmp_path)
    result = import_video_camera(
        ws,
        source_paths=[clip],
        follows_track_id="host",
        options=VideoImportOptions(),
        storage_mode="copy",
    )
    assert result.media[0].storage_mode == "copy"
    reloaded = ProjectWorkspace.open(ws.path).project
    source = reloaded.source_by_id(result.media[0].source_id)
    assert source is not None and source.video is not None
    assert source.video.codec == "h264" and (source.video.width, source.video.height) == (64, 48)
    assert project_invariant_violations(reloaded) == []


def test_real_chapters_group_into_one_camera_and_copy(tmp_path: Path, clips: list[Path]) -> None:
    ws = _workspace(tmp_path)
    result = import_video_camera(
        ws,
        source_paths=[clips[1], clips[0]],
        follows_track_id="host",
        options=VideoImportOptions(probe=_ffprobe_json),
        label="Wide",
        storage_mode="copy",
    )
    assert [m.kind for m in result.media] == ["chapter", "chapter"]
    assert [m.media_id for m in result.media] == ["cam1_m1", "cam1_m2"]
    assert result.label == "Wide"
    copied = [ws.project.workspace_path() / m.path for m in result.media]
    assert [p.name for p in copied] == ["GX010007.mov", "GX020007.mov"]
    assert all(p.parent.name == "video" and p.is_file() for p in copied)
    assert copied[0].read_bytes() == clips[0].read_bytes()
    assert {m.storage_mode for m in result.media} == {"copy"}
    assert not list(copied[0].parent.glob("*.tmp*"))


def test_real_relink_follows_a_moved_file_and_undoes(tmp_path: Path, clips: list[Path]) -> None:
    ws = _workspace(tmp_path)
    result = import_video_camera(
        ws,
        source_paths=clips[:1],
        follows_track_id="host",
        options=VideoImportOptions(probe=_ffprobe_json),
        storage_mode="reference",
    )
    media = result.media[0]
    moved = tmp_path / "elsewhere" / "deep"
    moved.mkdir(parents=True)
    shutil.move(str(clips[0]), str(moved / "renamed.mov"))
    done = relink_camera_media(
        ws, camera_id="cam1", media_id="cam1_m1", search_roots=[tmp_path / "elsewhere"]
    )
    assert Path(done.path) == (moved / "renamed.mov").resolve()
    assert done.previous_path == media.path and done.verified_by == "sha256"
    assert done.to_dict()["media_id"] == "cam1_m1"
    assert _source(ws, media.source_id).path == done.path
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.undo()
    assert _source(ws, media.source_id).path == media.path


# ---------------------------------------------------------------- import on fake probes


def test_fake_import_copy_clone_and_reference_modes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        _camera_files, "_clone", lambda source, dest: bool(shutil.copy(source, dest))
    )
    ws = _workspace(tmp_path)
    card = tmp_path / "card"
    a = _fake_file(card, "a.mp4", b"A" * 5000)
    b = _fake_file(card, "b.mp4", b"B" * 5000)
    c = _fake_file(card, "c.mp4", b"C" * 5000)
    ref = _import(ws, [a], storage_mode="reference")
    copied = _import(ws, [b], storage_mode="copy")
    cloned = _import(
        ws,
        [c],
        storage_mode="clone",
        options=_opts(volume_probe=_volume),
    )
    assert [r.media[0].storage_mode for r in (ref, copied, cloned)] == [
        "reference",
        "copy",
        "clone",
    ]
    assert Path(ref.media[0].path) == a.resolve()
    assert (ws.project.workspace_path() / copied.media[0].path).read_bytes() == b"B" * 5000
    assert [c_.id for c_ in ws.project.timeline.cameras] == ["cam1", "cam2", "cam3"]
    assert project_invariant_violations(ws.project) == []


def test_auto_mode_uses_the_engine_choice_and_default_materializer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _workspace(tmp_path)
    clone_volume = VolumeCapabilities(
        supports_clone=True, is_local_fixed=True, is_same_volume=True, free_bytes=10**12
    )
    path = _fake_file(tmp_path / "card", "a.mp4", b"apfs-clone-bytes")
    with host_platform.using(host_platform.LINUX, real_syscalls=False):
        lin_res = _import(ws, [path], options=_opts(volume_probe=lambda *_: clone_volume))
        assert lin_res.media[0].storage_mode == "copy"
    dest_lin = ws.project.workspace_path() / lin_res.media[0].path
    assert dest_lin.read_bytes() == b"apfs-clone-bytes"

    path_b = _fake_file(tmp_path / "card", "b.mp4", b"apfs-darwin-bytes")

    def fake_cdll(*_args: Any, **_kwargs: Any) -> Any:
        class _FakeLib:
            class _Clone:
                argtypes: Any = None
                restype: Any = None

                def __call__(self, src: bytes, dst: bytes, _flags: int) -> int:
                    Path(dst.decode("utf-8")).write_bytes(Path(src.decode("utf-8")).read_bytes())
                    return 0

            clonefile = _Clone()

        return _FakeLib()

    with host_platform.using(host_platform.MACOS, real_syscalls=False):
        monkeypatch.setattr(ctypes, "CDLL", fake_cdll)
        mac_res = _import(ws, [path_b], options=_opts(volume_probe=lambda *_: clone_volume))
    assert mac_res.media[0].storage_mode == "clone"
    dest_mac = ws.project.workspace_path() / mac_res.media[0].path
    assert dest_mac.read_bytes() == b"apfs-darwin-bytes"
    assert not [p for p in dest_mac.parent.iterdir() if p.name.startswith(".clone-")]


def test_a_disk_that_can_not_clone_gets_a_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src = _fake_file(tmp_path / "card", "clip.mp4", b"payload-cow")
    os.utime(src, (1_000_000, 1_000_000))

    class _Refused:
        argtypes: Any = None
        restype: Any = None

        def __call__(self, *_a: Any) -> int:
            return -1

    class _Raises(_Refused):
        def __call__(self, *_a: Any) -> int:
            raise OSError(errno.ENOTSUP, "not supported")

    libraries = [
        SimpleNamespace(clonefile=_Refused()),  # as across two disks
        SimpleNamespace(clonefile=_Raises()),
        SimpleNamespace(),  # a system without it
    ]
    for n, library in enumerate(libraries):
        monkeypatch.setattr(ctypes, "CDLL", lambda *_a, _library=library, **_k: _library)
        folder = tmp_path / str(n)
        with (
            host_platform.using(host_platform.MACOS, real_syscalls=False),
            ready_files([FileToRead(src, "clone", 11)], folder, lambda _read: None) as (ready,),
        ):
            assert ready.mode == "copy"
            assert ready.staged is not None
            assert ready.staged.read_bytes() == b"payload-cow"
            assert ready.staged.stat().st_mtime == 1_000_000
            assert ready.sha256 == hashlib.sha256(b"payload-cow").hexdigest()
        assert list(folder.iterdir()) == []


def test_a_name_clash_in_the_media_folder_gets_the_source_id_prefix(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    first = _fake_file(tmp_path / "one", "clip.mp4", b"1" * 100)
    second = _fake_file(tmp_path / "two", "clip.mp4", b"2" * 100)
    one = _import(ws, [first], storage_mode="copy")
    two = _import(ws, [second], storage_mode="copy")
    assert Path(one.media[0].path).name == "clip.mp4"
    assert Path(two.media[0].path).name == f"{two.media[0].source_id}_clip.mp4"


def test_a_file_never_takes_the_name_of_one_that_is_missing(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    one = _import(ws, [_fake_file(tmp_path / "one", "a.MP4", b"1")], storage_mode="copy")
    lost = ws.path.parent / one.media[0].path
    lost.unlink()
    two = _import(ws, [_fake_file(tmp_path / "two", "A.mp4", b"2")], storage_mode="copy")
    lost.symlink_to(tmp_path / "unplugged" / "a.MP4")
    three = _import(ws, [_fake_file(tmp_path / "three", "a.MP4", b"3")], storage_mode="copy")
    paths = [result.media[0].path for result in (one, two, three)]
    assert [Path(path).name for path in paths] == ["a.MP4", "cam2_src1_A.mp4", "cam3_src1_a.MP4"]
    assert lost.is_symlink()


@pytest.mark.parametrize("track", ["host", "guest"])
def test_files_never_land_in_a_camera_that_took_the_id_of_theirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, track: str
) -> None:
    ws = _workspace(tmp_path)
    submit_system_mutation(
        ws,
        "a guest",
        lambda project: project.timeline.tracks.append(
            Track(
                id="guest",
                label="Guest",
                speaker="Guest",
                media=MediaAsset(path="raw/guest.wav", duration_sec=5.0),
            )
        ),
        mode="mutate",
        client_id="test",
    )
    _import(ws, [_fake_file(tmp_path, "a.mp4", b"1")], storage_mode="reference")
    copy = _camera_files._copy

    def replaced(*args: Any) -> Any:
        monkeypatch.setattr(_camera_files, "_copy", copy)
        other = ProjectWorkspace.open(ws.path)
        with write_grant(WriteGrantKind.DISPATCHER):
            other.undo()
        new = _fake_file(tmp_path, "b.mp4", b"2")
        assert _import(other, [new], follows_track_id=track).camera_id == "cam1"
        return copy(*args)

    monkeypatch.setattr(_camera_files, "_copy", replaced)
    with pytest.raises(CodedValueError, match="was removed or replaced while its files were read"):
        _import(
            ws,
            [_fake_file(tmp_path, "c.mp4", b"3")],
            camera_id="cam1",
            follows_track_id=None,
            storage_mode="copy",
        )


def test_a_failed_chapter_copy_removes_the_earlier_copies_and_the_edit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _workspace(tmp_path)
    card = tmp_path / "card"
    files = [
        _fake_file(card, "GX010009.mp4", b"1" * 99),
        _fake_file(card, "GX020009.mp4", b"2" * 99),
    ]
    copy = _camera_files._copy
    calls: list[Path] = []

    def full(source: Path, dest: Path, on_bytes: Any) -> Any:
        calls.append(source)
        if len(calls) == 2:
            raise OSError(errno.ENOSPC, "No space left on device")
        return copy(source, dest, on_bytes)

    monkeypatch.setattr(_camera_files, "_copy", full)
    with pytest.raises(ProjectWriteFailedError, match="disk is full"):
        _import(ws, files, storage_mode="copy", options=_opts(volume_probe=_volume))
    assert calls == [path.resolve() for path in files]
    assert list((ws.project.raw_dir() / vi.VIDEO_DIR).iterdir()) == []
    assert ws.project.timeline.cameras == [] and [s.id for s in ws.project.sources] == ["lead"]


def test_the_show_can_be_edited_while_a_camera_file_is_copied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _workspace(tmp_path)
    copy = _camera_files._copy

    def with_an_edit(source: Path, dest: Path, on_bytes: Any) -> Any:
        other = ProjectWorkspace.open(ws.path)
        submit_system_mutation(
            other,
            "rename",
            lambda project: setattr(project, "name", "Edited"),
            mode="mutate",
            client_id="test",
        )
        return copy(source, dest, on_bytes)

    monkeypatch.setattr(_camera_files, "_copy", with_an_edit)
    _import(ws, [_fake_file(tmp_path / "card", "a.mp4", b"a")], storage_mode="copy")
    saved = ProjectWorkspace.open(ws.path).project
    assert (saved.name, len(saved.timeline.cameras)) == ("Edited", 1)


def test_a_show_that_was_saved_keeps_the_files_of_an_import_that_failed_after_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _workspace(tmp_path)
    submit = vi.submit_camera_mutation

    def fails_after(*args: Any, **kwargs: Any) -> None:
        submit(*args, **kwargs)
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(vi, "submit_camera_mutation", fails_after)
    with pytest.raises(ProjectWriteFailedError):
        _import(ws, [_fake_file(tmp_path / "card", "a.mp4")], storage_mode="copy")
    assert (ws.project.raw_dir() / vi.VIDEO_DIR / "a.mp4").read_bytes() == b"video-bytes"


@pytest.mark.parametrize("mode", ["copy", "reference"])
def test_a_card_that_fails_is_not_called_a_problem_of_the_project_disk(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    ws = _workspace(tmp_path)

    class Broken(io.BytesIO):
        def read(self, *_a: Any) -> bytes:
            raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(_camera_files, "open", lambda *_a: Broken(), raising=False)
    with pytest.raises(CodedValueError, match=r"^a\.mp4 can't be read\. Check the card"):
        _import(ws, [_fake_file(tmp_path / "card", "a.mp4")], storage_mode=mode)
    assert ws.project.timeline.cameras == []


@pytest.mark.parametrize("mode", ["copy", "reference"])
def test_a_file_that_is_still_being_written_stays_out(tmp_path: Path, mode: str) -> None:
    ws = _workspace(tmp_path)
    path = _fake_file(tmp_path / "card", "a.mp4")

    def grow(_path: Path) -> Any:
        path.write_bytes(b"video-bytes and more")
        return _fake_payload()

    with pytest.raises(CodedValueError, match="may still be copying"):
        _import(ws, [path], storage_mode=mode, probe=grow)
    assert ws.project.timeline.cameras == []


def test_a_copy_can_be_removed_although_the_card_is_read_only(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    path = _fake_file(tmp_path / "card", "a.mp4")
    path.chmod(0o444)
    _import(ws, [path], storage_mode="copy")
    assert (ws.project.raw_dir() / vi.VIDEO_DIR / "a.mp4").stat().st_mode & 0o200


def test_what_an_import_left_when_the_app_quit_is_removed_by_the_next(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    folder = ws.project.raw_dir() / vi.VIDEO_DIR
    gone = subprocess.Popen([sys.executable, "-c", ""])
    gone.wait()
    old = time.time() - 7200
    for name, dated in (
        (f".import-{gone.pid}-old", True),
        (f".import-{gone.pid}-fresh", False),
        (f".import-{os.getpid()}-running", True),
    ):
        part = _fake_file(folder / name, "0.part")
        for path in (part, part.parent) if dated else ():
            os.utime(path, (old, old))
    _import(ws, [_fake_file(tmp_path / "card", "a.mp4")], storage_mode="copy")
    assert sorted(path.name for path in folder.iterdir()) == sorted(
        [f".import-{gone.pid}-fresh", f".import-{os.getpid()}-running", "a.mp4"]
    )


def test_the_project_is_not_moved_while_a_camera_file_is_copied(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _workspace(tmp_path)
    show = capture_workspace(ws.path.parent)
    copy = _camera_files._copy

    def with_a_move(source: Path, dest: Path, on_bytes: Any) -> Any:
        assert dest.suffix != source.suffix, "a search for moved files would find it"

        def move() -> None:
            with (
                pytest.raises(WorkspaceBusyError),
                exclusive_relocation(show, tmp_path / "moved", timeout=0.05),
            ):
                pass

        with ThreadPoolExecutor(1) as other:
            other.submit(move).result()
        return copy(source, dest, on_bytes)

    monkeypatch.setattr(_camera_files, "_copy", with_a_move)
    result = _import(ws, [_fake_file(tmp_path / "card", "a.mp4")], storage_mode="copy")
    assert result.media[0].storage_mode == "copy"


def test_progress_covers_every_file_and_can_stop_a_copy(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    files = [_fake_file(tmp_path / "card", f"{n}.mp4", str(n).encode() * 50_000) for n in range(2)]
    told: list[tuple[float, str]] = []
    _import(
        ws, files, storage_mode="copy", options=_opts(on_progress=lambda *now: told.append(now))
    )
    assert told == [
        (0.0, "Copying 0.mp4, 0 of 50 KB"),
        (0.5, "Copying 0.mp4, 50 of 50 KB"),
        (0.5, "Copying 1.mp4, 0 of 50 KB"),
        (1.0, "Copying 1.mp4, 50 of 50 KB"),
        (1.0, "Saving the show"),
    ]

    class Stop(Exception):
        pass

    def stop(share: float, _text: str) -> None:
        if share >= 1.0:
            raise Stop

    before = sorted(p.name for p in (ws.project.raw_dir() / vi.VIDEO_DIR).iterdir())
    with pytest.raises(Stop):
        _import(ws, files, storage_mode="copy", options=_opts(on_progress=stop))
    assert sorted(p.name for p in (ws.project.raw_dir() / vi.VIDEO_DIR).iterdir()) == before


def test_a_camera_can_have_several_recordings_and_get_more(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    card = tmp_path / "card"
    names = ["C0002.MP4", "GX020007.mp4", "GX010007.mp4"]
    files = [_fake_file(card, name, name.encode()) for name in names]
    first = _import(ws, files, label="Wide", storage_mode="reference")
    assert [(m.media_id, Path(m.path).name, m.kind) for m in first.media] == [
        ("cam1_m1", "C0002.MP4", "file"),
        ("cam1_m2", "GX010007.mp4", "chapter"),
        ("cam1_m3", "GX020007.mp4", "chapter"),
    ]

    later = _fake_file(card, "C0003.MP4", b"later")
    added = _import(ws, [later], camera_id="cam1", follows_track_id=None, storage_mode="copy")
    assert (added.camera_id, added.label, added.follows_track_id) == ("cam1", "Wide", "host")
    assert [m.media_id for m in added.media] == ["cam1_m4"]
    [camera] = ws.project.timeline.cameras
    assert [m.label for m in camera.media][-1] == "C0003.MP4"

    for refused in ({"follows_track_id": "host"}, {"follows_track_id": None, "label": "Other"}):
        with pytest.raises(CodedValueError, match="keep its track and label"):
            _import(ws, [_fake_file(card, "d.mp4", b"d")], camera_id="cam1", **refused)
    with pytest.raises(CodedValueError, match=r"C0003\.MP4 is already in Wide"):
        _import(ws, [later], camera_id="cam1", follows_track_id=None)
    copy = _fake_file(card, "copy.mp4", b"e")
    with pytest.raises(CodedValueError, match=r"copy\.mp4 is the same file as e\.mp4"):
        _import(ws, [_fake_file(card, "e.mp4", b"e"), copy], label="Close")
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.undo()
    assert len(ws.project.timeline.cameras[0].media) == 3


def test_a_refused_file_is_not_read_in_full(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _workspace(tmp_path)
    path = _fake_file(tmp_path / "card", "a.mp4")
    _import(ws, [path], storage_mode="reference")
    monkeypatch.setattr(vi, "ready_files", lambda *_a: pytest.fail("read in full"))
    with pytest.raises(CodedValueError, match="is already in a"):
        _import(ws, [path], camera_id="cam1", follows_track_id=None)


def test_a_typed_offset_counts_on_through_the_chapters(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    card = tmp_path / "card"
    files = [_fake_file(card, f"GX0{n}0007.mp4", str(n).encode()) for n in (1, 2, 3)]

    def probe(path: Path) -> dict[str, Any]:
        # The second chapter's clock carries on from the first one, which is 2 seconds long.
        payload = _fake_payload()
        if path == files[1]:
            payload["format"]["start_time"] = "2.0"
        return payload

    typed = _opts(probe=probe, sync_evidence=SyncEvidence(manual_offset_sec=1.0))
    _import(ws, files, options=typed, storage_mode="reference")
    camera = ws.project.timeline.cameras[0]
    assert [media.sync[0].offset_sec for media in camera.media] == [-1.0, -1.0, -5.0]
    with pytest.raises(CodedValueError, match="chapter between these files is missing"):
        _import(ws, [files[0], files[2]], options=typed)


def test_import_saves_a_typed_offset(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    typed = SyncEvidence(manual_offset_sec=0.25, lip_offset_ms=12.0)
    path = _fake_file(tmp_path / "card", "a.mp4")
    result = _import(
        ws,
        [path],
        storage_mode="reference",
        options=_opts(sync_evidence=typed, volume_probe=_volume),
    )
    media = result.media[0]
    assert media.synced and media.sync_method == "manual"
    row = ws.project.timeline.cameras[0].media[0].sync[0]
    assert (row.offset_sec, row.lip_offset_ms, row.confirmed) == (-0.25, 12.0, True)
    assert ws.project.timeline.cameras[0].unsynced_for("lead") is False


def test_result_dicts_are_plain_data(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    path = _fake_file(tmp_path / "card", "a.mp4")
    result = _import(ws, [path], storage_mode="reference")
    wire = result.to_dict()
    assert wire["camera_id"] == "cam1" and wire["media"][0]["media_id"] == "cam1_m1"
    assert json.dumps(wire)
    assert result.media[0].to_dict()["synced"] is False


def test_the_lead_comes_from_the_speaker_when_the_track_has_no_clips(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)

    def add_clip(project: EpisodeProject) -> None:
        project.timeline.clips.append(
            Clip(
                id="c1",
                track_id="host",
                source_id="lead",
                source_start=0,
                source_end=1,
                timeline_start=0,
            )
        )

    submit_system_mutation(ws, "clipped", add_clip, mode="mutate", client_id="system:test")
    path = _fake_file(tmp_path / "card", "a.mp4")
    assert _import(ws, [path], storage_mode="reference").lead_source_id == "lead"


# ---------------------------------------------------------------- import guards


def test_import_guards_refuse_with_coded_errors(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    card = tmp_path / "card"
    good = _fake_file(card, "good.mp4")
    link = card / "link.mp4"
    link.symlink_to(good)
    missing = card / "gone.mp4"
    text = _fake_file(card, "notes.txt")
    raw = _fake_file(card, "shot.braw")
    other = _fake_file(card, "other.mp4")
    bad_str: Any = str(good)
    typed = _opts(sync_evidence=SyncEvidence(manual_offset_sec=1.0))
    tiny_fps = _fake_payload()
    tiny_fps["streams"][0]["r_frame_rate"] = "1/10000"
    tiny_fps["streams"][0]["avg_frame_rate"] = "1/10000"
    cases: list[tuple[str, Any, dict[str, Any]]] = [
        ("invalid_arguments", bad_str, {}),
        ("invalid_arguments", bytearray(b"abc"), {}),
        ("invalid_arguments", [123], {}),
        ("invalid_arguments", [True], {}),
        ("invalid_arguments", [b"a.mp4"], {}),
        ("invalid_arguments", [card / ".." / "card" / "good.mp4"], {}),
        ("invalid_arguments", [good, good], {}),
        ("invalid_arguments", [good], {"label": "   "}),
        ("invalid_arguments", [good], {"follows_track_id": ""}),
        ("invalid_arguments", [good], {"follows_track_id": "nobody"}),
        ("invalid_arguments", [good], {"follows_track_id": "bed"}),
        ("invalid_arguments", [good], {"storage_mode": "teleport"}),
        ("invalid_arguments", [good], {"storage_mode": []}),
        ("invalid_arguments", [link], {}),
        ("invalid_arguments", [missing], {}),
        ("invalid_arguments", [text], {}),
        ("unsupported_codec", [raw], {}),
        ("invalid_arguments", [good, other], {"options": typed}),
        ("invalid_arguments", [good], {"camera_id": "cam9", "follows_track_id": None}),
        ("unsupported_codec", [good], {"probe": _fake_probe("prores_raw")}),
        ("unsupported_codec", [good], {"probe": _fake_probe("mpeg4")}),
        ("probe_failed", [good], {"probe": _fake_probe(duration=None)}),
        ("invalid_arguments", [good], {"probe": lambda _p: tiny_fps}),
    ]
    for code, paths, kwargs in cases:
        with pytest.raises(CodedValueError) as refusal:
            _import(ws, paths, **kwargs)
        assert _code(refusal) == code
    assert ws.project.timeline.cameras == []


def test_a_track_without_audio_cannot_host_a_camera(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)

    def add_mute_track(project: EpisodeProject) -> None:
        project.timeline.tracks.append(Track(id="guest", label="Guest", speaker="Guest"))

    submit_system_mutation(ws, "tracked", add_mute_track, mode="mutate", client_id="system:test")
    with pytest.raises(CodedValueError) as refusal:
        _import(ws, [_fake_file(tmp_path / "card", "a.mp4")], follows_track_id="guest")
    assert _code(refusal) == "invalid_arguments"


def test_import_refuses_when_the_copy_does_not_fit(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    tight = VolumeCapabilities(
        supports_clone=False, is_local_fixed=True, is_same_volume=False, free_bytes=10
    )
    path = _fake_file(tmp_path / "card", "a.mp4")
    with pytest.raises(CodedValueError) as refusal:
        _import(
            ws,
            [path],
            storage_mode="copy",
            options=_opts(volume_probe=lambda *_: tight),
        )
    assert _code(refusal) == "insufficient_disk_space"


def test_the_space_check_counts_the_chosen_storage_mode(tmp_path: Path) -> None:
    path = _fake_file(tmp_path / "card", "a.mp4")
    # Room for the previews and no more: a clone or a reference fits, a copy doesn't.
    room = estimate_preview_disk_bytes(duration_sec=2.0, size_bytes=path.stat().st_size)
    volume = VolumeCapabilities(
        supports_clone=True, is_local_fixed=True, is_same_volume=True, free_bytes=room
    )
    options = _opts(volume_probe=lambda *_: volume)
    with pytest.raises(CodedValueError) as refusal:
        _import(_workspace(tmp_path / "copy"), [path], storage_mode="copy", options=options)
    assert _code(refusal) == "insufficient_disk_space"
    kept = _import(_workspace(tmp_path / "kept"), [path], storage_mode="reference", options=options)
    assert kept.media[0].storage_mode == "reference"


@pytest.mark.parametrize("mode", ["copy", "clone"])
def test_a_removed_camera_comes_back_on_a_disk_without_room_for_a_second_copy(
    tmp_path: Path, mode: str
) -> None:
    ws = _workspace(tmp_path)
    path = _fake_file(tmp_path / "card", "a.mp4")
    first = _import(ws, [path], storage_mode="copy")
    remove_camera(ws, camera_id=first.camera_id)
    room = estimate_preview_disk_bytes(duration_sec=2.0, size_bytes=path.stat().st_size)
    volume = VolumeCapabilities(
        supports_clone=False, is_local_fixed=True, is_same_volume=False, free_bytes=room
    )
    options = _opts(volume_probe=lambda *_: volume)
    plan = plan_camera_import(ws, source_paths=[path], storage_mode=mode, options=options)
    assert (plan.copy_bytes, plan.enough_space, plan.ready) == (0, True, True)
    again = _import(ws, [path], storage_mode=mode, options=options)
    assert again.media[0].path == first.media[0].path

    other = _fake_file(tmp_path / "card", "b.mp4", b"other-bytes")
    plan = plan_camera_import(ws, source_paths=[other], storage_mode=mode, options=options)
    assert (plan.copy_bytes, plan.enough_space) == (other.stat().st_size, False)


def test_a_disk_that_is_nearly_big_enough_is_not_said_to_be(tmp_path: Path) -> None:
    path = _fake_file(tmp_path / "card", "a.mp4")
    need = estimate_preview_disk_bytes(duration_sec=2.0, size_bytes=path.stat().st_size)
    volume = VolumeCapabilities(
        supports_clone=False, is_local_fixed=True, is_same_volume=False, free_bytes=need - 10_000
    )
    with pytest.raises(CodedValueError) as refusal:
        _import(
            _workspace(tmp_path),
            [path],
            storage_mode="reference",
            options=_opts(volume_probe=lambda *_: volume),
        )
    assert str(refusal.value) == (
        "There isn't enough disk space. It needs 5.55 MB, and 5.54 MB is free."
    )


# ---------------------------------------------------------------- relink guards


def _referenced(ws: ProjectWorkspace, directory: Path, payload: bytes = b"V" * 4096) -> Path:
    path = _fake_file(directory, "cam.mp4", payload)
    _import(ws, [path], storage_mode="reference")
    return path


def test_relink_finds_the_moved_copy_by_fingerprint(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    original = _referenced(ws, tmp_path / "card")
    target = tmp_path / "backup"
    target.mkdir()
    original.rename(target / "cam-copy.mp4")
    done = relink_camera_media(ws, camera_id="cam1", media_id="cam1_m1", search_roots=[target])
    assert done.verified_by == "sha256" and Path(done.path).name == "cam-copy.mp4"


def test_relink_drops_previews_only_where_another_file_took_the_place(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    original = _referenced(ws, tmp_path / "card")
    quick_fp = compute_quick_fp(original).digest
    cache = VideoProxyService(ws.path.parent).cache_location().cache_root
    preview = ensure_cache_entry(cache, quick_fp) / "proxies/540p/seg_00000.mp4"
    preview.write_bytes(b"which film?")
    moved = [tmp_path / name / "cam.mp4" for name in ("backup", "again")]
    for place in moved:
        place.parent.mkdir()

    def relink(place: Path) -> None:
        relink_camera_media(ws, camera_id="cam1", media_id="cam1_m1", search_roots=[place.parent])

    original.rename(moved[0])
    relink(moved[0])
    assert preview.exists()  # it only moved

    moved[0].rename(moved[1])
    moved[0].write_bytes(b"another film")
    relink(moved[1])
    assert not preview.exists()

    ensure_cache_entry(cache, quick_fp)
    preview.write_bytes(b"which film?")
    relink(moved[1])  # the right one is back where it was
    assert not preview.exists()


def test_relink_refuses_unknown_ids_roots_and_unmatched_files(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    _referenced(ws, tmp_path / "card")
    empty = tmp_path / "empty"
    empty.mkdir()
    plain = _fake_file(tmp_path / "plain", "file.txt")
    link_root = tmp_path / "linked"
    link_root.symlink_to(empty)
    bad_media: dict[str, Any] = {"camera_id": "cam1", "media_id": "nope", "search_roots": [empty]}
    bad_roots: Any = str(empty)
    cases: list[tuple[str, dict[str, Any]]] = [
        (
            "invalid_arguments",
            {"camera_id": "cam1", "media_id": "cam1_m1", "search_roots": bad_roots},
        ),
        (
            "invalid_arguments",
            {"camera_id": "nope", "media_id": "cam1_m1", "search_roots": [empty]},
        ),
        ("invalid_arguments", bad_media),
        ("invalid_arguments", {"camera_id": "cam1", "media_id": "cam1_m1", "search_roots": []}),
        (
            "invalid_arguments",
            {"camera_id": "cam1", "media_id": "cam1_m1", "search_roots": [plain]},
        ),
        (
            "invalid_arguments",
            {"camera_id": "cam1", "media_id": "cam1_m1", "search_roots": [link_root]},
        ),
        (
            "invalid_arguments",
            {"camera_id": "cam1", "media_id": "cam1_m1", "search_roots": [empty / ".." / "empty"]},
        ),
        ("relink_missing", {"camera_id": "cam1", "media_id": "cam1_m1", "search_roots": [empty]}),
    ]
    for code, kwargs in cases:
        with pytest.raises(CodedValueError) as refusal:
            relink_camera_media(ws, **kwargs)
        assert _code(refusal) == code


def test_relink_needs_a_recorded_fingerprint(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    _referenced(ws, tmp_path / "card")

    def forget(project: EpisodeProject) -> None:
        source = project.sources[-1]
        assert source.storage is not None
        source.storage.quick_fp = None

    submit_system_mutation(ws, "forgot", forget, mode="mutate", client_id="system:test")
    with pytest.raises(CodedValueError) as refusal:
        relink_camera_media(
            ws, camera_id="cam1", media_id="cam1_m1", search_roots=[tmp_path / "card"]
        )
    assert _code(refusal) == "invalid_arguments"


def test_a_match_must_be_a_plain_file_inside_the_roots_with_the_same_fingerprint(
    tmp_path: Path,
) -> None:
    ws = _workspace(tmp_path)
    original = _referenced(ws, tmp_path / "card")
    stored = ws.project.sources[-1].storage
    assert stored is not None
    root = (tmp_path / "card").resolve()
    other = _fake_file(tmp_path / "other", "o.mp4", b"V" * 4096)
    link = root / "link.mp4"
    link.symlink_to(original)
    sub_real = _fake_file(tmp_path / "sub_real", "real.mp4", b"V" * 4096)
    sub_link = root / "sub_link"
    sub_link.symlink_to(sub_real.parent)
    creds = _fake_file(tmp_path / "spoof", "credentials.sqlite", b"V" * 4096)
    spoof = creds.parent / "decoy.mp4"
    spoof.symlink_to(creds)
    changed = _fake_file(root, "changed.mp4", b"W" * 4096)
    mid_swapped = _fake_file(root, "mid.mp4", original.read_bytes())
    bad_mid = _fake_file(root, "bad_mid.mp4", b"V" * 100 + b"X" + b"V" * (4096 - 101))
    assert camera_relink._verified_match(original, [root], stored, None) == original.resolve()
    assert camera_relink._verified_match(mid_swapped, [root], stored, None) == mid_swapped.resolve()
    for bad in (link, sub_link / "real.mp4", creds, spoof, other, changed, root / "absent.mp4"):
        with pytest.raises(CodedValueError):
            camera_relink._verified_match(bad, [root, creds.parent], stored, None)
    bad_roots_val: Any = [123]
    bad_cam_id: Any = 123
    for bad_kw in (
        {"camera_id": "cam1", "media_id": "cam1_m1", "search_roots": [creds.parent]},
        {"camera_id": "cam1", "media_id": "cam1_m1", "search_roots": bad_roots_val},
        {"camera_id": bad_cam_id, "media_id": "cam1_m1", "search_roots": [root]},
    ):
        with pytest.raises(CodedValueError):
            relink_camera_media(ws, **bad_kw)
    with pytest.raises(CodedValueError) as sample_exc:
        camera_relink._verified_match(bad_mid, [root], stored, None)
    assert _code(sample_exc) == "relink_missing"
    # Written to while it was read, where no sample shows it.
    read_at = file_stamp(original)
    assert camera_relink._verified_match(original, [root], stored, read_at) == original.resolve()
    os.utime(original, ns=(0, read_at.mtime_ns + 1_000_000_000))
    with pytest.raises(CodedValueError) as written_exc:
        camera_relink._verified_match(original, [root], stored, read_at)
    assert _code(written_exc) == "relink_missing"


# ---------------------------------------------------------------- the sync waterfall


def _heard(offset_sec: float, confidence: float = 8.0) -> SyncEvidence:
    return SyncEvidence(
        sound=sound_measurement("cam1_m1", "lead", 0.0, offset_sec, confidence, "heard", 0.0, ())
    )


@pytest.fixture
def imported(tmp_path: Path) -> ProjectWorkspace:
    ws = _workspace(tmp_path)
    _import(ws, [_fake_file(tmp_path / "card", "a.mp4")], storage_mode="reference")
    return ws


def _sync(ws: ProjectWorkspace, evidence: Any) -> SyncCameraResult:
    return sync_camera_to_track(ws, camera_id="cam1", media_id="cam1_m1", evidence=evidence)


def test_a_heard_sound_syncs_and_undo_restores_the_unsynced_row(
    imported: ProjectWorkspace,
) -> None:
    done = _sync(imported, _heard(-0.5))
    assert done.synced and done.method == "audio" and done.confidence >= 3.0
    assert abs(done.offset_sec - 0.5) < 0.01
    rows = imported.project.timeline.cameras[0].media[0].sync
    assert len(rows) == 1 and rows[0].usable and rows[0].id == "cam1_m1_sync"
    assert done.to_dict()["lead_source_id"] == "lead"
    with write_grant(WriteGrantKind.DISPATCHER):
        imported.undo()
    assert imported.project.timeline.cameras[0].media[0].sync[0].unsynced


def test_a_typed_offset_near_the_one_found_keeps_its_pauses_and_drift(
    imported: ProjectWorkspace,
) -> None:
    def pause(project: EpisodeProject) -> None:
        row = project.timeline.cameras[0].media[0].sync[0]
        row.offset_sec, row.confidence, row.drift_ppm = 0.5, 8.0, 40.0
        row.steps = [SavedStep(at_sec=0.05, delta_sec=-2.0), SavedStep(at_sec=9.0, delta_sec=-3.0)]

    submit_system_mutation(imported, "paused", pause, mode="mutate", client_id="system:test")
    _sync(imported, SyncEvidence(manual_offset_sec=-0.6))
    row = imported.project.timeline.cameras[0].media[0].sync[0]
    assert (row.method, row.drift_ppm) == ("manual", 40.0)
    # The first pause is before the start now, so it is in the offset.
    assert row.offset_sec == pytest.approx(0.6 - 2.0, abs=1e-3)
    assert [(s.at_sec, s.delta_sec) for s in row.steps] == [(pytest.approx(8.9), -3.0)]
    _sync(imported, SyncEvidence(manual_offset_sec=-30.0))
    row = imported.project.timeline.cameras[0].media[0].sync[0]
    assert (row.offset_sec, row.drift_ppm, row.steps) == (30.0, 0.0, [])


def test_a_camera_that_comes_in_or_moves_is_seen_while_the_director_is_on(
    tmp_path: Path,
) -> None:
    ws = _workspace(tmp_path)
    at_zero = SyncEvidence(manual_offset_sec=0.0)

    def add(name: str, track: str) -> None:
        _import(
            ws,
            [_fake_file(tmp_path / "card", name, name.encode())],
            options=_opts(probe=_fake_probe(duration="10.0"), sync_evidence=at_zero),
            storage_mode="reference",
            follows_track_id=track,
        )

    def guest(project: EpisodeProject) -> None:
        host = project.timeline.tracks[0]
        project.timeline.tracks.append(host.model_copy(update={"id": "guest", "speaker": "G"}))
        project.sources.append(
            SourceRecording(id="lead2", path="raw/guest.wav", speaker="G", duration_sec=60.0)
        )
        project.timeline.clips = [
            Clip(
                id=f"c{n}",
                track_id=track,
                source_id=source,
                source_start=n * 3,
                source_end=n * 3 + 3,
                timeline_start=n * 3,
            )
            for n, (track, source) in enumerate([("host", "lead"), ("guest", "lead2")])
        ]

    submit_system_mutation(ws, "guest", guest, mode="mutate", client_id="system:test")
    add("a.mp4", "host")
    set_program_mode(ws, mode="auto")

    def shown() -> list[str]:
        return [shot.cam for shot in ws.project.timeline.program.shots]

    assert set(shown()) == {"cam1"}
    add("b.mp4", "guest")
    assert shown() == ["cam1", "cam2"]
    # Moved out of the show it is not seen, and an undo has it back.
    away = SyncEvidence(manual_offset_sec=500.0)
    sync_camera_to_track(ws, camera_id="cam2", media_id="cam2_m1", evidence=away)
    assert set(shown()) == {"cam1"}
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.undo()
    assert shown() == ["cam1", "cam2"]


@pytest.mark.parametrize(
    ("evidence", "method", "lead_t", "expected_pts"),
    [
        (
            SyncEvidence(ledger_anchors=[LedgerAnchor(1.0, 2.5), LedgerAnchor(9.0, 10.5)]),
            "ledger",
            3.0,
            1.5,
        ),
        (
            SyncEvidence(
                clap=ClapFlashEvidence(
                    lead_audio_peaks_sec=(1.0, 2.0, 3.5), cam_audio_peaks_sec=(1.5, 2.5, 4.0)
                )
            ),
            "clap",
            1.0,
            1.5,
        ),
        (
            SyncEvidence(
                timecode=timecode_measurement("cam1_m1", "lead", 0.0, 2.0, 0.0, confirmed=True)
            ),
            "timecode",
            2.5,
            0.5,
        ),
        (SyncEvidence(manual_offset_sec=-0.4), "manual", 0.5, 0.9),
    ],
)
def test_every_waterfall_method_reaches_the_project(
    imported: ProjectWorkspace,
    evidence: SyncEvidence,
    method: str,
    lead_t: float,
    expected_pts: float,
) -> None:
    def seed_clip(project: EpisodeProject) -> None:
        project.timeline.clips.append(
            Clip(
                id="c1",
                track_id="host",
                source_id="lead",
                source_start=0,
                source_end=5,
                timeline_start=0,
            )
        )

    submit_system_mutation(imported, "clipped", seed_clip, mode="mutate", client_id="system:test")
    done = _sync(imported, evidence)
    assert done.synced and done.method == method
    row = imported.project.timeline.cameras[0].media[0].sync_for("lead")
    assert (
        row is not None
        and row.method == method
        and row.usable
        and row.offset_sec == done.offset_sec
    )
    frame = SessionTimeline(imported.project).camera_frame_at("cam1", lead_t)
    assert isinstance(frame, CameraFrame) and abs(frame.pts_sec - expected_pts) < 1e-3


def test_weak_evidence_stays_unsynced(imported: ProjectWorkspace) -> None:
    done = _sync(imported, _heard(0.0, confidence=1.0))
    assert not done.synced and done.confidence < 3.0
    assert imported.project.timeline.cameras[0].media[0].sync[0].unsynced


def test_no_evidence_is_an_honest_unsynced_row(imported: ProjectWorkspace) -> None:
    done = _sync(imported, None)
    assert not done.synced and done.confidence == 0.0 and done.detail
    assert len(imported.project.timeline.cameras[0].media[0].sync) == 1


def test_a_new_lead_adds_a_second_sync_row(imported: ProjectWorkspace) -> None:
    def second_lead(project: EpisodeProject) -> None:
        project.sources.append(SourceRecording(id="lead2", path="raw/l2.wav", speaker="Host"))
        project.timeline.clips.append(
            Clip(
                id="c2",
                track_id="host",
                source_id="lead2",
                source_start=0,
                source_end=1,
                timeline_start=0,
            )
        )

    submit_system_mutation(imported, "swapped", second_lead, mode="mutate", client_id="system:test")
    done = _sync(imported, SyncEvidence(manual_offset_sec=1.0))
    assert done.lead_source_id == "lead2"
    rows = imported.project.timeline.cameras[0].media[0].sync
    assert sorted(r.lead_source_id for r in rows) == ["lead", "lead2"]


def test_sync_refuses_unknown_camera_and_media(imported: ProjectWorkspace) -> None:
    for camera_id, media_id in (("nope", "cam1_m1"), ("cam1", "nope")):
        with pytest.raises(CodedValueError) as refusal:
            sync_camera_to_track(imported, camera_id=camera_id, media_id=media_id)
        assert _code(refusal) == "invalid_arguments"


def test_a_clip_on_a_camera_recording_is_never_the_lead(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)
    first = _import(ws, [_fake_file(tmp_path / "card", "a.mp4")], storage_mode="reference")

    def clip_the_camera(project: EpisodeProject) -> None:
        project.timeline.clips.append(
            Clip(
                id="cv",
                track_id="host",
                source_id=first.media[0].source_id,
                source_start=0,
                source_end=1,
                timeline_start=0,
            )
        )

    submit_system_mutation(ws, "clipped", clip_the_camera, mode="mutate", client_id="system:test")
    second = _import(ws, [_fake_file(tmp_path / "card", "b.mp4", b"b")], storage_mode="reference")
    assert second.lead_source_id == "lead"


def test_lead_resolution_handles_track_media_pad_clips_and_undo(tmp_path: Path) -> None:
    ws = _workspace(tmp_path)

    def setup_tracks(project: EpisodeProject) -> None:
        project.sources.append(
            SourceRecording(id="room-tone-host", path="raw/rt.wav", speaker="Host")
        )
        project.timeline.clips.append(
            Clip(
                id="pad",
                track_id="host",
                source_id="room-tone-host",
                source_start=0,
                source_end=1,
                timeline_start=0,
            )
        )
        project.timeline.tracks.append(
            Track(
                id="t_vid03",
                label="Guest",
                speaker=None,
                media=MediaAsset(path="raw/lead.wav", duration_sec=5.0),
            )
        )
        project.timeline.clips.append(
            Clip(
                id="c_vid03",
                track_id="t_vid03",
                source_id="room-tone-host",
                source_start=0,
                source_end=1,
                timeline_start=0,
            )
        )
        project.timeline.tracks.append(
            Track(
                id="t_new",
                label="New",
                speaker="New",
                media=MediaAsset(
                    path="raw/new.wav", duration_sec=5.0, sample_rate=48000, channels=1
                ),
            )
        )
        project.timeline.clips.append(
            Clip(
                id="c_new",
                track_id="t_new",
                source_id=None,
                source_start=0,
                source_end=5,
                timeline_start=0,
            )
        )

    submit_system_mutation(ws, "tracks", setup_tracks, mode="mutate", client_id="system:test")
    card = tmp_path / "card"
    assert (
        _import(
            ws, [_fake_file(card, "a.mp4")], follows_track_id="t_vid03", storage_mode="reference"
        ).lead_source_id
        == "lead"
    )
    res = _import(
        ws,
        [_fake_file(card, "b.mp4", b"b")],
        follows_track_id="t_new",
        storage_mode="reference",
        options=_opts(sync_evidence=SyncEvidence(manual_offset_sec=-0.2)),
    )
    assert res.lead_source_id == "t_new_src1"
    frame = SessionTimeline(ws.project).camera_frame_at(res.camera_id, 0.5)
    assert isinstance(frame, CameraFrame) and abs(frame.pts_sec - 0.7) < 1e-6
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.undo()
    assert ws.project.source_by_id("t_new_src1") is None


def test_sync_inversion_handles_steps_drift_and_post_callback_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = sync_row(
        CameraSyncMeasurement(
            media_id="m",
            lead_source_id="lead",
            offset_sec=2.0,
            drift_ppm=-1000.0,
            steps=(SyncStep(-3.0, 0.2), SyncStep(10.0, 0.5), SyncStep(10.2, -0.5)),
            method="manual",
            confidence=3.0,
            confirmed=True,
        ),
        "r1",
    )
    assert row.drift_ppm == 1000.0 and len(row.steps) == 1
    with pytest.raises(CodedValueError):
        sync_row(
            CameraSyncMeasurement(media_id="m", lead_source_id="l", offset_sec=0.0, drift_ppm=-2e6),
            "r",
        )
    with pytest.raises(CodedValueError):
        many = tuple(SyncStep(float(i), 0.1) for i in range(1, MAX_SYNC_STEPS + 2))
        sync_row(
            CameraSyncMeasurement(media_id="m", lead_source_id="l", offset_sec=0.0, steps=many),
            "r",
        )

    ws = _workspace(tmp_path)
    monkeypatch.setattr(
        vi,
        "submit_camera_mutation",
        lambda w, _b, _a, fn, **_k: (
            fn(w.project),
            (_ for _ in ()).throw(CodedValueError("err", code="io_failed")),
        ),
    )
    with pytest.raises(CodedValueError):
        _import(ws, [_fake_file(tmp_path / "card", "c.mp4")], storage_mode="copy")
    assert list((ws.project.raw_dir() / vi.VIDEO_DIR).glob("*.mp4")) == []

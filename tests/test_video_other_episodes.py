"""One limit for the camera previews of all episodes that this computer knows (#6034)."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, closing, nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from tests.disk_usage_fake import DiskUsage, fake_disk_usage
from tests.polling import wait_for
from tests.test_video_proxies_service import HW, FakeRunner
from tests.video_fixtures import follow_whole_lane
from typer.testing import CliRunner

from podcast_mcp.cli.main import app as cli
from podcast_mcp.engines.video_cache import (
    cache_in_project,
    ensure_cache_entry,
    resolve_video_cache_location,
)
from podcast_mcp.engines.video_identity import compute_quick_fp
from podcast_mcp.gui.bind import build_gui_server
from podcast_mcp.gui.routes import video_proxies
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    EpisodeProject,
    MediaStorage,
    SourceRecording,
    Track,
    VideoStreamInfo,
    load_project,
    save_project,
)
from podcast_mcp.models.video import Overlay
from podcast_mcp.services.app import (
    ProjectWorkspace,
    StudioHost,
    announce_studio_host,
    move_project,
)
from podcast_mcp.services.app.recent_projects import (
    forget_recent,
    hide_recent,
    known_projects,
    record_recent,
)
from podcast_mcp.services.collaboration import ReviewService, ShareService
from podcast_mcp.services.collaboration.share_pause import set_share_paused
from podcast_mcp.services.media import (
    ClearedPreviews,
    OtherPreviews,
    VideoPrepareQueue,
    VideoProxyService,
    _video_file_check,
    _video_other_count,
    _video_preview_room,
    clear_other_previews,
    other_previews,
    video_other_episodes,
    video_prepare,
)
from podcast_mcp.services.media._video_preview_room import NO_BYTES, PreviewBytes
from podcast_mcp.services.media.video_other_episodes import free_other_episodes, other_episodes_left
from podcast_mcp.services.media.video_project_cameras import project_camera_sources
from podcast_mcp.services.session_sync import cached_sync_store, sync_db_path_for_workspace
from podcast_mcp.util.export_marker import export_marker, video_pieces_marker
from podcast_mcp.util.relocation_intent import clear_relocation_intent, record_relocation_intent
from podcast_mcp.util.workspace_admission import WorkspaceBusyError, operation
from podcast_mcp.util.workspace_idle import exclusive_if_idle, exclusive_while_gone

SEG = "proxies/540p/seg_00000.mp4"
OLD_MS = 1_700_000_000_000
START = datetime(2026, 1, 1, tzinfo=UTC)


class Shows:
    """Episodes on this computer, each with one camera and one preview of it."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.opened = 0

    def add(self, name: str, size: int = 10_000, *, listed: bool = True) -> Path:
        folder = self.root / name
        camera = folder / "raw" / "cam.mov"
        camera.parent.mkdir(parents=True)
        camera.write_bytes(name.encode() * 100)
        quick_fp = compute_quick_fp(camera).digest
        project = EpisodeProject.create(name, str(folder))
        video = VideoStreamInfo(
            codec="h264", width=1920, height=1080, fps_num=30, fps_den=1, duration_sec=25.0
        )
        project.timeline.tracks = [Track(id="t1", label="Host")]
        project.sources = [
            SourceRecording(
                id="cam",
                path="raw/cam.mov",
                duration_sec=25.0,
                video=video,
                storage=MediaStorage(
                    mode="copy", quick_fp=quick_fp, size_bytes=camera.stat().st_size
                ),
            )
        ]
        project.timeline.cameras = [
            Camera(
                id="cam_a",
                label="Cam A",
                follows_track_id="t1",
                media=[CameraMedia(id="cm", source_id="cam")],
            )
        ]
        path = save_project(project)
        self.preview(path, size)
        if listed:
            self.open(path)
        return path

    def open(self, path: Path) -> None:
        self.opened += 1
        record_recent(path, now=START + timedelta(days=self.opened))

    def preview(self, path: Path, size: int, quick_fp: str | None = None) -> Path:
        fp = quick_fp or self.camera(path)
        root = resolve_video_cache_location(path.parent).cache_root
        file = ensure_cache_entry(root, fp, now_ms=OLD_MS, workspace_root=path.parent) / SEG
        file.write_bytes(b"x" * size)
        return file

    def camera(self, path: Path) -> str:
        storage = load_project(path).sources[0].storage
        assert storage is not None and storage.quick_fp
        return storage.quick_fp

    def has(self, path: Path) -> bool:
        root = resolve_video_cache_location(path.parent).cache_root
        return (root / self.camera(path) / SEG).is_file()


@pytest.fixture
def shows(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Shows]:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    monkeypatch.setattr(video_other_episodes, "_OTHERS", video_other_episodes.OtherEpisodes())
    monkeypatch.setattr(video_other_episodes, "KEEP_SEC", 0.0)  # each look counts again
    yield Shows(tmp_path / "shows")
    assert _others_settled()


def _others_settled() -> bool:
    """Wait for what goes on in other episodes after the open one has gone on."""
    job = video_other_episodes._OTHERS._job
    return job is None or bool(wait_for(lambda: not job.is_alive(), timeout=20))


def _on_another_disk(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    for module in (video_other_episodes, _video_other_count):
        monkeypatch.setattr(module, "disk_of", lambda path: int(name in path.parts))


def _free(open_episode: Path, everywhere: int, on_disk: int = 0) -> PreviewBytes:
    """Have the others give up that much of what they take now."""
    location = resolve_video_cache_location(open_episode.parent)
    other_previews(open_episode.parent)
    before = other_episodes_left(location)
    return free_other_episodes(
        location,
        lambda others: PreviewBytes(everywhere, on_disk) - (before - others),
        lambda: False,
    )


def test_the_episode_not_opened_for_the_longest_goes_first(shows: Shows) -> None:
    first, second, third, mine = (shows.add(name) for name in ("one", "two", "three", "mine"))
    shows.open(first)  # again, so it is the newest one now

    left = _free(mine, 1)
    assert [shows.has(show) for show in (first, second, third, mine)] == [True, False, True, True]
    assert left.everywhere == left.on_disk == other_previews(mine.parent).bytes

    _free(mine, 10**9)
    assert [shows.has(show) for show in (first, second, third, mine)] == [False, False, False, True]


def test_nothing_goes_while_there_is_room_or_after_a_stop(shows: Shows) -> None:
    other, mine = shows.add("other"), shows.add("mine")
    _free(mine, 0)
    _free(mine, -5)
    location = resolve_video_cache_location(mine.parent)
    free_other_episodes(location, lambda _others: PreviewBytes(10**9, 0), lambda: True)
    assert shows.has(other)


def test_only_an_episode_on_the_same_disk_makes_room_on_that_disk(
    shows: Shows, monkeypatch: pytest.MonkeyPatch
) -> None:
    away, near, mine = (shows.add(name) for name in ("away", "near", "mine"))
    _on_another_disk(monkeypatch, "away")

    left = _free(mine, -1, on_disk=1)
    assert (shows.has(away), shows.has(near)) == (True, False)
    assert left.on_disk == 0 < left.everywhere
    _free(mine, 1, on_disk=-1)
    assert not shows.has(away)


def _share(path: Path, sound: Path, *, follow_latest: bool) -> str:
    """Publish the episode and link to that version, or to the edit as it is from then on."""
    premix = path.parent / "artifacts" / "premix.wav"
    shutil.copy(sound, premix)
    project = load_project(path)
    follow_whole_lane(project, offsets={"cm": 0.0})
    save_project(project, path)
    ws = ProjectWorkspace.open(path)
    version = ReviewService(ws).publish(label="Cut 1")
    share = ShareService(ws).create(review_version_id=version["id"], follow_latest=follow_latest)
    return share["token"]


@pytest.mark.parametrize("what", ["live", "published", "paused"])
def test_what_a_review_link_shows_stays(
    shows: Shows, sample_wav: Path, tmp_workspace: object, what: str
) -> None:
    other, mine = shows.add("other"), shows.add("mine")
    token = _share(other, sample_wav, follow_latest=what != "published")
    if what == "paused":
        set_share_paused(ProjectWorkspace.open(other), token, paused=True)
    if what != "live":  # what such a link shows does not have to be in the edit
        project = load_project(other)
        project.timeline.cameras = []
        save_project(project, other)
    unused = shows.preview(other, 7000, "nobodyneeds1")

    before = other_previews(mine.parent)
    freed = clear_other_previews(mine.parent).bytes_freed
    assert shows.has(other)
    assert not unused.exists()
    assert before.freeable_bytes == freed >= 7000

    ShareService(ProjectWorkspace.open(other)).revoke(token)
    clear_other_previews(mine.parent)
    assert not shows.has(other)


def test_a_camera_file_that_is_not_here_keeps_its_previews(shows: Shows) -> None:
    other, mine = shows.add("other"), shows.add("mine")
    (other.parent / "raw" / "cam.mov").unlink()
    assert other_previews(mine.parent).freeable_bytes == 0
    assert clear_other_previews(mine.parent).bytes_freed == 0
    assert shows.has(other)


def test_another_file_in_the_place_of_a_camera_file_keeps_its_previews(
    shows: Shows, monkeypatch: pytest.MonkeyPatch
) -> None:
    other, mine = shows.add("other"), shows.add("mine")
    (other.parent / "raw" / "cam.mov").write_bytes(b"the next card, with the same names")

    def read(path: Path) -> None:
        raise AssertionError(f"read {path}, which can download it from a cloud drive")

    monkeypatch.setattr(_video_file_check, "compute_quick_fp", read)
    assert other_previews(mine.parent).freeable_bytes == 0
    assert clear_other_previews(mine.parent).bytes_freed == 0
    assert shows.has(other)


def _studio(path: Path) -> AbstractContextManager[object]:
    announce_studio_host(path, StudioHost("run", os.getpid(), "127.0.0.1", 8765, "t", "1"))
    return nullcontext()


def _window(path: Path) -> AbstractContextManager[object]:
    store = cached_sync_store(sync_db_path_for_workspace(path.parent), enforce_command_ids=True)
    store.touch_client("window-1", role="human")
    with closing(sqlite3.connect(sync_db_path_for_workspace(path.parent))) as conn, conn:
        # A browser lets a hidden tab say so only now and then.
        conn.execute("UPDATE clients SET last_seen_ns = last_seen_ns - ?", (70 * 10**9,))
    return nullcontext()


def _just_used(path: Path) -> AbstractContextManager[object]:
    root = resolve_video_cache_location(path.parent).cache_root
    manifest = next(root.glob("*/manifest.json"))
    body = json.loads(manifest.read_text()) | {"last_accessed_ms": int(time.time() * 1000)}
    manifest.write_text(json.dumps(body))
    return nullcontext()


@pytest.mark.parametrize(
    "use",
    [
        _studio,
        _window,
        _just_used,
        lambda path: export_marker(load_project(path)),
        lambda path: video_pieces_marker(path.parent),
    ],
    ids=["studio", "window", "just used", "export", "video export"],
)
def test_an_episode_in_use_keeps_all(
    shows: Shows, use: Callable[[Path], AbstractContextManager[object]]
) -> None:
    other, mine = shows.add("other"), shows.add("mine")
    with use(other):
        assert other_previews(mine.parent).freeable_bytes == 0
        assert clear_other_previews(mine.parent).bytes_freed == 0
    assert shows.has(other)


def test_an_episode_that_this_studio_still_prepares_keeps_all(
    shows: Shows, monkeypatch: pytest.MonkeyPatch
) -> None:
    other, mine = shows.add("other"), shows.add("mine")
    queue = VideoPrepareQueue()
    monkeypatch.setattr(video_other_episodes, "video_prepare_queue", lambda: queue)
    monkeypatch.setattr(queue, "_run", lambda: None)
    service = VideoProxyService(other.parent, ffmpeg_bin="none", probe=HW, runner=FakeRunner())
    sources = project_camera_sources(load_project(other), other.parent)
    queue.request(service, sources, workspace=other.parent)
    assert clear_other_previews(mine.parent).bytes_freed == 0
    queue.stop()
    assert clear_other_previews(mine.parent).bytes_freed > 0


def test_a_job_that_runs_there_is_not_waited_for(shows: Shows) -> None:
    other, mine = shows.add("other"), shows.add("mine")
    hold = (
        "import sys, pathlib\n"
        "from podcast_mcp.util.workspace_admission import operation\n"
        "with operation(pathlib.Path(sys.argv[1])):\n"
        "    print('in', flush=True)\n"
        "    sys.stdin.read()\n"
    )
    with subprocess.Popen(
        [sys.executable, "-c", hold, str(other.parent)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as job:
        assert job.stdout is not None and job.stdin is not None
        assert job.stdout.readline().strip() == "in"
        with pytest.raises(WorkspaceBusyError), exclusive_if_idle(other.parent):
            pass
        assert clear_other_previews(mine.parent).bytes_freed == 0
        assert shows.has(other)
        job.stdin.close()
    assert clear_other_previews(mine.parent).bytes_freed > 0


def test_an_idle_folder_is_owned_for_the_block_and_free_after(shows: Shows) -> None:
    folder = shows.add("other").parent
    with exclusive_if_idle(folder) as ref, operation(ref):
        assert load_project(folder / "episode.sharecut").name == "other"
    with operation(ref):
        pass
    with pytest.raises(FileNotFoundError), exclusive_if_idle(folder / "gone"):
        pass


def test_two_programs_clear_at_the_same_time(shows: Shows) -> None:
    others = [shows.add(f"show {n}") for n in range(6)]
    mine = shows.add("mine")
    clear = (
        "import sys, pathlib\n"
        "from podcast_mcp.services.media import clear_other_previews\n"
        "print('ready', flush=True)\n"
        "sys.stdin.readline()\n"
        "print(clear_other_previews(pathlib.Path(sys.argv[1])).bytes_freed)\n"
    )
    total = other_previews(mine.parent).bytes
    jobs = [
        subprocess.Popen(
            [sys.executable, "-c", clear, str(mine.parent)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(2)
    ]
    for job in jobs:
        assert job.stdout is not None and job.stdout.readline().strip() == "ready"
    for job in jobs:
        assert job.stdin is not None
        job.stdin.write("go\n")
        job.stdin.flush()
    answers = [job.communicate(timeout=60) for job in jobs]
    assert [job.returncode for job in jobs] == [0, 0], answers
    assert sum(int(out) for out, _err in answers) == total
    assert not any(shows.has(show) for show in others)
    assert shows.has(mine)


def test_a_drive_that_is_not_connected_is_passed_over(shows: Shows) -> None:
    gone, other, mine = shows.add("gone"), shows.add("other"), shows.add("mine")
    unplugged = gone.parent.rename(shows.root / "unplugged")
    counted = other_previews(mine.parent)
    assert counted.episodes == 1
    clear_other_previews(mine.parent)
    assert not shows.has(other)
    assert list(unplugged.rglob("seg_*"))
    assert str(gone) in {entry.path for entry in known_projects()}


def test_a_folder_that_is_not_a_project_any_more_is_left_alone(shows: Shows) -> None:
    other, mine = shows.add("other"), shows.add("mine")
    other.unlink()
    assert other_previews(mine.parent).episodes == 0
    assert clear_other_previews(mine.parent).bytes_freed == 0
    assert list(other.parent.rglob("seg_*"))


def test_a_project_that_can_not_be_read_keeps_its_previews(shows: Shows) -> None:
    broken, other, mine = shows.add("broken"), shows.add("other"), shows.add("mine")
    broken.write_text("{")
    counted = other_previews(mine.parent)
    assert counted.episodes == 2
    assert counted.freeable_bytes == clear_other_previews(mine.parent).bytes_freed < counted.bytes
    assert list(broken.parent.rglob("seg_*"))
    assert not shows.has(other)


def test_two_copies_of_a_folder_count_and_go_by_themselves(
    shows: Shows, sample_wav: Path, tmp_workspace: object
) -> None:
    original, mine = shows.add("original"), shows.add("mine")
    _share(original, sample_wav, follow_latest=True)
    copy = shows.root / "copy" / original.name
    shutil.copytree(original.parent, copy.parent)
    shows.open(copy)
    assert other_previews(mine.parent).episodes == 2
    clear_other_previews(mine.parent)
    assert shows.has(original), "its link shows it"
    assert not shows.has(copy), "the copy has no link"


@pytest.mark.skipif(os.name == "nt", reason="needs symlinks")
def test_a_folder_behind_a_link_counts_once(shows: Shows, tmp_path: Path) -> None:
    other, mine = shows.add("other"), shows.add("mine")
    moved = tmp_path / "bigger disk" / "other"
    moved.parent.mkdir()
    size = other_previews(mine.parent).bytes
    other.parent.rename(moved)
    other.parent.symlink_to(moved, target_is_directory=True)
    shows.open(moved / other.name)
    assert len(known_projects()) == 3
    counted = other_previews(mine.parent)
    assert (counted.episodes, counted.bytes) == (1, size)
    # The open episode is not another one either, by whatever name it is on the list.
    assert other_previews(moved).episodes == 1

    clear_other_previews(mine.parent)
    assert not shows.has(moved / other.name)
    assert (moved / "raw" / "cam.mov").is_file()


@pytest.mark.skipif(os.name == "nt", reason="needs symlinks")
def test_a_preview_folder_that_leads_elsewhere_is_not_followed(
    shows: Shows, tmp_path: Path
) -> None:
    other, mine = shows.add("other"), shows.add("mine")
    videos = cache_in_project(other.parent)
    elsewhere = videos.rename(tmp_path / "elsewhere")
    videos.symlink_to(elsewhere, target_is_directory=True)
    assert other_previews(mine.parent).episodes == 0
    assert clear_other_previews(mine.parent).bytes_freed == 0
    assert list(elsewhere.rglob("seg_*"))


def test_nothing_but_previews_goes(shows: Shows) -> None:
    other, mine = shows.add("other"), shows.add("mine")
    folder = other.parent
    mine_too = [
        folder / "raw" / "cam.mov",
        folder / "export" / "episode.mp4",
        folder / "artifacts" / "video" / "my titles" / "final.mov",
        folder / "artifacts" / "video" / "looksright1" / "notes.txt",
    ]
    for file in mine_too[1:]:
        file.parent.mkdir(parents=True)
        file.write_bytes(b"mine")
    clear_other_previews(mine.parent)
    assert not shows.has(other)
    assert all(file.is_file() for file in mine_too)


def test_a_synced_episode_gives_up_what_this_computer_and_its_folder_hold(
    shows: Shows, monkeypatch: pytest.MonkeyPatch
) -> None:
    other, mine = shows.add("Dropbox/other"), shows.add("mine")
    in_folder = ensure_cache_entry(cache_in_project(other.parent), "leftbehind12", now_ms=OLD_MS)
    (in_folder / SEG).write_bytes(b"x" * 3000)
    counted = other_previews(mine.parent)
    assert counted.episodes == 1
    assert counted.bytes > 13_000
    assert clear_other_previews(mine.parent).bytes_freed == counted.freeable_bytes == counted.bytes
    assert not in_folder.exists()


def test_a_file_that_windows_keeps_open_does_not_stop_the_rest(
    shows: Shows, monkeypatch: pytest.MonkeyPatch
) -> None:
    played, other, mine = shows.add("played"), shows.add("other"), shows.add("mine")
    unlink = Path.unlink

    def locked(path: Path, missing_ok: bool = False) -> None:
        if "played" in path.parts and path.suffix == ".mp4":
            raise PermissionError(13, "in use", str(path))
        unlink(path, missing_ok=missing_ok)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", locked)
        clear_other_previews(mine.parent)
        assert (shows.has(played), shows.has(other)) == (True, False)
        assert other_previews(mine.parent).episodes == 1, "it still counts"
    clear_other_previews(mine.parent)
    assert not shows.has(played)


def test_a_synced_episode_gives_up_what_its_folder_holds_first(shows: Shows) -> None:
    other, mine = shows.add("Dropbox/other"), shows.add("mine")
    in_folder = ensure_cache_entry(cache_in_project(other.parent), "leftbehind12", now_ms=OLD_MS)
    (in_folder / SEG).write_bytes(b"x" * 3000)
    _free(mine, 1)
    assert not in_folder.exists()
    assert shows.has(other)
    _free(mine, 1)
    assert not shows.has(other)


def test_what_a_missing_broll_file_may_need_stays(shows: Shows) -> None:
    other, mine = shows.add("other"), shows.add("mine")
    clip = other.parent / "raw" / "broll.mov"
    clip.write_bytes(b"clip" * 500)
    project = load_project(other)
    project.sources.append(
        SourceRecording(
            id="clip",
            path="raw/broll.mov",
            duration_sec=25.0,
            video=project.sources[0].video,
            storage=MediaStorage(mode="copy"),
        )
    )
    project.timeline.program.overlays = [
        Overlay(id="ov", kind="broll", ref="clip", start=0, end=5, source_start=0)
    ]
    save_project(project, other)
    preview = shows.preview(other, 5000, compute_quick_fp(clip).digest)
    clip.rename(shows.root / "broll.mov")
    before = other_previews(mine.parent).freeable_bytes
    assert clear_other_previews(mine.parent).bytes_freed == before > 0
    assert preview.exists(), "nothing else can make it again"
    assert not shows.has(other), "its camera file is here"

    (shows.root / "broll.mov").rename(clip)
    assert clear_other_previews(mine.parent).bytes_freed > 5000
    assert not preview.exists()


def _swapped_for_a_link(shows: Shows, other: Path) -> Path:
    unlisted = shows.add("unlisted", listed=False)
    other.parent.rename(shows.root / "away")
    other.parent.symlink_to(unlisted.parent, target_is_directory=True)
    return unlisted


def _replaced(shows: Shows, other: Path) -> Path:
    other.parent.rename(shows.root / "away")
    return shows.add("other", listed=False)


def _used_again(shows: Shows, other: Path) -> Path:
    manifest = next(cache_in_project(other.parent).glob("*/manifest.json"))
    body = json.loads(manifest.read_text())
    # Long enough ago to be idle again.
    used = int(time.time() * 1000) - 10 * 60 * 1000
    manifest.write_text(json.dumps(body | {"last_accessed_ms": used}))
    return other


@pytest.mark.parametrize("change", [_swapped_for_a_link, _replaced, _used_again])
def test_a_folder_that_changed_since_the_count_is_left_alone(
    shows: Shows, monkeypatch: pytest.MonkeyPatch, change: Callable[[Shows, Path], Path]
) -> None:
    other, mine = shows.add("other"), shows.add("mine")
    remove = video_other_episodes._remove
    there: list[Path] = []

    def late(*args: Any) -> PreviewBytes | None:
        if not there:
            there.append(change(shows, other))
        return remove(*args)

    monkeypatch.setattr(video_other_episodes, "_remove", late)
    assert clear_other_previews(mine.parent).bytes_freed == 0
    assert shows.has(there[0])


def test_the_cache_of_a_deleted_synced_episode_goes(shows: Shows) -> None:
    gone, mine = shows.add("Dropbox/gone"), shows.add("mine")
    root = resolve_video_cache_location(gone.parent).cache_root
    shutil.rmtree(gone.parent)
    left_behind = [".DS_Store", "desktop.ini", *([] if os.name == "nt" else ["Icon\r"])]
    for name in left_behind:  # by a file browser
        (shows.root / "Dropbox" / name).touch()
    assert other_previews(mine.parent).episodes == 0, "its drive may not be connected"
    (shows.root / "Dropbox" / "notes").mkdir()
    counted = other_previews(mine.parent)
    assert counted.episodes == 1
    assert (
        clear_other_previews(mine.parent).bytes_freed
        == counted.freeable_bytes
        == counted.bytes
        > 10_000
    )
    assert not root.exists()


@pytest.fixture
def gone(shows: Shows) -> Path:
    """A synced episode whose previews nothing can make again."""
    path = shows.add("Dropbox/gone")
    (path.parent / "raw" / "cam.mov").unlink()
    (shows.root / "Dropbox" / "Season 2").mkdir()
    return path


def _cached(path: Path) -> bool:
    return any(resolve_video_cache_location(path.parent).cache_root.rglob("seg_*"))


def test_the_previews_of_an_episode_go_along_while_others_are_cleared(
    shows: Shows, gone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine = shows.add("mine")
    rebase = move_project.rebase_media
    cleared: list[ClearedPreviews] = []

    def meanwhile(old: Path, new: Path) -> None:
        cleared.append(clear_other_previews(mine.parent))
        rebase(old, new)

    monkeypatch.setattr(move_project, "rebase_media", meanwhile)
    moved = move_project.move_episode_folder(
        gone,
        str(shows.root / "Dropbox" / "Season 2"),
        jobs=None,
        caller_client_id=None,
        serve=lambda _path: None,
    )
    assert cleared == [ClearedPreviews(0, 0)]
    assert shows.has(moved.project_path)
    shutil.rmtree(resolve_video_cache_location(moved.project_path.parent).cache_root)


def test_a_move_that_was_cut_off_keeps_the_previews_until_it_is_settled(
    shows: Shows, gone: Path
) -> None:
    mine = shows.add("mine")
    target = gone.parent.rename(shows.root / "Dropbox" / "Season 2" / "gone")
    intent = record_relocation_intent(
        source_path=gone.parent,
        target_path=target,
        directory_identity="1:2:3",
        source_generation="a",
        target_generation="b",
        phase="renamed",
    )
    assert other_previews(mine.parent).freeable_bytes == 0
    assert clear_other_previews(mine.parent).bytes_freed == 0
    clear_relocation_intent(intent.intent_id)
    with exclusive_while_gone(gone.parent):
        assert clear_other_previews(mine.parent).bytes_freed == 0
    assert _cached(gone)
    assert clear_other_previews(mine.parent).bytes_freed > 0
    assert not _cached(gone)


def test_a_link_to_an_episode_that_is_gone_keeps_its_previews(
    shows: Shows, sample_wav: Path, tmp_workspace: object
) -> None:
    renamed, mine = shows.add("Dropbox/renamed"), shows.add("mine")
    (renamed.parent / "artifacts").mkdir(exist_ok=True)
    (shows.root / "Dropbox" / "Season 2").mkdir()
    token = _share(renamed, sample_wav, follow_latest=False)
    away = renamed.parent.rename(shows.root / "Dropbox" / "another name")
    assert other_previews(mine.parent).freeable_bytes == 0
    assert clear_other_previews(mine.parent).bytes_freed == 0
    assert _cached(renamed)
    away.rename(renamed.parent)
    ShareService(ProjectWorkspace.open(renamed)).revoke(token)
    shutil.rmtree(renamed.parent)
    assert clear_other_previews(mine.parent).bytes_freed > 0


@pytest.mark.parametrize("change", ["back", "off the list"])
def test_a_folder_that_is_not_gone_for_good_by_then_keeps_its_previews(
    shows: Shows, gone: Path, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    mine = shows.add("mine")
    away = gone.parent.rename(shows.root / "away")
    remove = video_other_episodes._remove

    def late(*args: Any) -> PreviewBytes | None:
        if change == "back":
            away.rename(gone.parent)
        else:
            assert forget_recent(gone)
        return remove(*args)

    monkeypatch.setattr(video_other_episodes, "_remove", late)
    assert clear_other_previews(mine.parent).bytes_freed == 0
    assert _cached(gone)
    shutil.rmtree(resolve_video_cache_location(gone.parent).cache_root)


# --- Slow drives and kept counts ----------------------------------------------------------------


def _count_calls(monkeypatch: pytest.MonkeyPatch, name: str) -> list[object]:
    calls: list[object] = []
    real = getattr(video_other_episodes, name)

    def counted(arg: object, *rest: object) -> object:
        calls.append(arg)
        return real(arg, *rest)

    monkeypatch.setattr(video_other_episodes, name, counted)
    return calls


def test_sizes_and_what_cannot_go_are_kept_for_some_minutes(
    shows: Shows, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(video_other_episodes, "KEEP_SEC", 300.0)
    other, mine = shows.add("other"), shows.add("mine")
    (other.parent / "raw" / "cam.mov").unlink()
    counts = _count_calls(monkeypatch, "count_episode")
    kept = _count_calls(monkeypatch, "_kept_files")
    _free(mine, 1)
    assert len(kept) == 1
    counts.clear()
    for _ in range(5):
        _free(mine, 1)
        assert other_previews(mine.parent).freeable_bytes == 0
    assert not counts
    assert len(kept) == 1
    other_previews(mine.parent, again=True)
    assert len(counts) == 1


def test_a_count_reads_each_folder_once(shows: Shows, monkeypatch: pytest.MonkeyPatch) -> None:
    other, mine = shows.add("other"), shows.add("mine")
    read: list[str] = []
    scandir = os.scandir

    def noted(path: Any) -> Any:
        read.append(str(path))
        return scandir(path)

    monkeypatch.setattr(os, "scandir", noted)
    assert other_previews(mine.parent).bytes > 10_000
    folders = [path for path in read if Path(path).is_relative_to(cache_in_project(other.parent))]
    assert len(folders) == len(set(folders)) > 5


class _SlowDrive:
    """A drive that holds the episode *path*, and that answers once it is released."""

    def __init__(self, path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.asked = threading.Event()
        self.released = threading.Event()
        real = video_other_episodes.count_episode

        def count(found: Path) -> object:
            if found == path:
                self.asked.set()
                assert self.released.wait(60)
            return real(found)

        monkeypatch.setattr(video_other_episodes, "count_episode", count)
        monkeypatch.setattr(video_other_episodes, "ANSWER_SEC", 3600.0)


@pytest.mark.parametrize("full", [False, True], ids=["room", "full"])
def test_a_drive_that_does_not_answer_holds_nothing_up(
    shows: Shows, queue: VideoPrepareQueue, monkeypatch: pytest.MonkeyPatch, full: bool
) -> None:
    slow, mine = shows.add("nas/slow"), shows.add("mine", 1000)
    drive = _SlowDrive(slow, monkeypatch)
    monkeypatch.setattr(video_other_episodes, "WAIT_SEC", 0.3 if full else 60.0)
    free = 0 if full else 10**9
    service = VideoProxyService(
        mine.parent,
        ffmpeg_bin="ffmpeg-fake",
        probe=HW,
        runner=FakeRunner(),
        disk_usage=lambda _path: DiskUsage(10**10, 0, free or 10**5),
    )
    sources = project_camera_sources(load_project(mine), mine.parent)
    try:
        queue.request(service, sources, workspace=mine.parent)
        assert drive.asked.wait(20)
        assert wait_for(lambda: queue._thread is None, timeout=20), "it goes on by the last count"
        if not full:
            assert _state(queue, service, mine) == ("ready", None)
    finally:
        drive.released.set()


@pytest.mark.parametrize("how", ["move", "cancel", "stop"])
def test_a_wait_for_room_ends_at_once(
    shows: Shows, queue: VideoPrepareQueue, monkeypatch: pytest.MonkeyPatch, how: str
) -> None:
    slow, mine = shows.add("nas/slow"), shows.add("mine", 1000)
    drive = _SlowDrive(slow, monkeypatch)
    monkeypatch.setattr(video_other_episodes, "WAIT_SEC", 3600.0)
    service = VideoProxyService(
        mine.parent,
        ffmpeg_bin="ffmpeg-fake",
        probe=HW,
        runner=FakeRunner(),
        disk_usage=lambda _path: DiskUsage(10**10, 0, 10**5),
    )
    sources = project_camera_sources(load_project(mine), mine.parent)
    try:
        queue.request(service, sources, workspace=mine.parent)
        assert drive.asked.wait(20)
        if how == "move":
            assert queue.drain(mine.parent, deadline=time.monotonic() + 20)
        elif how == "cancel":
            queue.cancel(mine.parent)
        else:
            queue.stop()
        assert wait_for(lambda: queue._thread is None, timeout=20)
    finally:
        drive.released.set()


def test_the_other_drives_are_counted_while_one_does_not_answer(
    shows: Shows, monkeypatch: pytest.MonkeyPatch
) -> None:
    shows.add("other")
    beside, slow, mine = shows.add("nas/beside"), shows.add("nas/slow"), shows.add("mine")
    drive = _SlowDrive(slow, monkeypatch)
    monkeypatch.setattr(video_other_episodes, "ANSWER_SEC", 0.2)
    try:
        counted = other_previews(mine.parent)
        assert (counted.episodes, counted.episodes_not_counted) == (1, 2)
        cleared = clear_other_previews(mine.parent)
        assert cleared.bytes_freed == counted.freeable_bytes > 0
        assert cleared.episodes_not_reached == 2
        assert shows.has(beside), "what is on the same drive isn't asked for either"
    finally:
        drive.released.set()
    assert wait_for(lambda: other_previews(mine.parent).episodes == 2)
    assert other_previews(mine.parent).episodes_not_counted == 0


class _SlowToClear:
    """The drive of the episode *path*, which removes nothing before it is released."""

    def __init__(self, path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.asked = threading.Event()
        self.released = threading.Event()
        real = video_other_episodes.evict_lru

        def evict(root: Path, **how: Any) -> object:
            if root.is_relative_to(path.parent):
                self.asked.set()
                assert self.released.wait(60)
            return real(root, **how)

        monkeypatch.setattr(video_other_episodes, "evict_lru", evict)


def test_a_clearing_goes_on_for_as_long_as_folders_answer(
    shows: Shows, monkeypatch: pytest.MonkeyPatch
) -> None:
    others = [shows.add(f"nas/{n}") for n in range(3)]
    mine = shows.add("mine")
    now = [0.0]
    looked = threading.Event()

    def monotonic() -> float:
        if threading.current_thread() is threading.main_thread():
            looked.set()
        return now[0]

    clock = SimpleNamespace(monotonic=monotonic, time=time.time, time_ns=time.time_ns)
    monkeypatch.setattr(video_other_episodes, "time", clock)
    real = video_other_episodes.evict_lru

    def evict(root: Path, **how: Any) -> object:
        now[0] += 0.9 * video_other_episodes.CLEAR_SEC
        looked.clear()
        assert looked.wait(20), "the one that waits sees how late it is"
        return real(root, **how)

    monkeypatch.setattr(video_other_episodes, "evict_lru", evict)
    size = other_previews(mine.parent).bytes
    assert clear_other_previews(mine.parent) == ClearedPreviews(size, 0)
    assert not any(shows.has(other) for other in others)


def test_a_clearing_says_how_many_it_did_not_reach(
    shows: Shows, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The one that was not opened for the longest has its turn first.
    slow, beside, other = (shows.add(name) for name in ("nas/slow", "nas/beside", "other"))
    mine = shows.add("mine")
    monkeypatch.setattr(video_other_episodes, "CLEAR_SEC", 0.2)
    drive = _SlowToClear(slow, monkeypatch)
    try:
        cleared = clear_other_previews(mine.parent)
        assert cleared.bytes_freed > 0
        assert cleared.episodes_not_reached == 2
        assert not shows.has(other)
    finally:
        drive.released.set()
    assert wait_for(lambda: not list(cache_in_project(slow.parent).rglob("seg_*")))
    assert shows.has(beside), "nothing more begins after the answer"


def test_no_other_episode_goes_while_one_is_still_being_cleared(
    shows: Shows, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second, mine = shows.add("a/first"), shows.add("b/second"), shows.add("mine")
    monkeypatch.setattr(video_other_episodes, "CLEAR_SEC", 0.2)
    drive = _SlowToClear(first, monkeypatch)
    try:
        _free(mine, 1)
        assert _others_settled()
        assert drive.asked.is_set()
    finally:
        drive.released.set()
    assert wait_for(lambda: not list(cache_in_project(first.parent).rglob("seg_*")))
    assert shows.has(second)


@pytest.mark.parametrize("what", ["count", "clear"])
def test_closing_studio_does_not_wait_for_a_drive(
    shows: Shows, monkeypatch: pytest.MonkeyPatch, what: str
) -> None:
    slow, mine = shows.add("nas/slow"), shows.add("mine")
    app = create_app(served_project=mine, host_mcp=False)
    server = build_gui_server(app, cast(Any, SimpleNamespace(getsockname=lambda: ("", 0))))
    client = TestClient(app)
    url = "/api/video/storage/others"
    monkeypatch.setattr(video_other_episodes, "CLEAR_SEC", 3600.0)
    drive: _SlowDrive | _SlowToClear
    drive = _SlowDrive(slow, monkeypatch) if what == "count" else _SlowToClear(slow, monkeypatch)
    answers: list[Any] = []
    asks = threading.Thread(
        target=lambda: answers.append(
            client.get(url) if what == "count" else client.post(f"{url}/clear")
        )
    )
    asks.start()
    try:
        assert drive.asked.wait(20)
        assert not answers
        server.should_exit = True
        asks.join(20)
        assert not asks.is_alive()
    finally:
        drive.released.set()
    left = "episodes_not_counted" if what == "count" else "episodes_not_reached"
    assert answers[0].json()[left] == 1


def test_a_count_after_one_that_was_stopped_is_whole(
    shows: Shows, monkeypatch: pytest.MonkeyPatch
) -> None:
    shows.add("nas/beside")
    slow, mine = shows.add("nas/slow"), shows.add("mine")
    drive = _SlowDrive(slow, monkeypatch)
    stopped = other_previews(mine.parent, should_stop=drive.asked.is_set)
    assert stopped.episodes_not_counted == 2
    # Settings was opened again while the drive still had to answer.
    counted = other_previews(mine.parent, should_stop=lambda: bool(drive.released.set()))
    assert (counted.episodes, counted.episodes_not_counted) == (2, 0)


def test_nothing_more_goes_after_a_stop_between_two_episodes(
    shows: Shows, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second, mine = shows.add("first"), shows.add("second"), shows.add("mine")
    other_previews(mine.parent)
    location = resolve_video_cache_location(mine.parent)
    preview = next(cache_in_project(first.parent).rglob("seg_*"))
    free_other_episodes(
        location, lambda _others: PreviewBytes(10**9, 0), lambda: not preview.exists()
    )
    assert _others_settled()
    assert (shows.has(first), shows.has(second)) == (False, True)


# --- The open episode ---------------------------------------------------------------------------


@pytest.fixture
def queue(monkeypatch: pytest.MonkeyPatch) -> Iterator[VideoPrepareQueue]:
    made = VideoPrepareQueue()
    yield made
    made.stop()


def _prepare(queue: VideoPrepareQueue, path: Path, limit: int) -> VideoProxyService:
    """Prepare *path* on a disk of which previews may take *limit*."""
    service = VideoProxyService(
        path.parent,
        ffmpeg_bin="ffmpeg-fake",
        probe=HW,
        runner=FakeRunner(),
        disk_usage=lambda _path: DiskUsage(limit * 10, 0, limit * 9),
    )
    sources = project_camera_sources(load_project(path), path.parent)
    queue.request(service, sources, workspace=path.parent)
    assert wait_for(lambda: queue._thread is None, timeout=20)
    assert _others_settled()
    return service


def _state(queue: VideoPrepareQueue, service: VideoProxyService, path: Path) -> tuple[str, object]:
    sources = project_camera_sources(load_project(path), path.parent)
    row = queue.status(service, sources, workspace=path.parent)[0]
    return row.state, row.error_code


def test_opening_an_episode_makes_room_in_the_others(
    shows: Shows, queue: VideoPrepareQueue
) -> None:
    oldest, newer, mine = shows.add("oldest"), shows.add("newer"), shows.add("mine", 1000)
    service = _prepare(queue, mine, 28_000)
    assert _state(queue, service, mine) == ("ready", None)
    assert (shows.has(oldest), shows.has(newer)) == (False, True)
    used = service.inspect_video_cache_storage().total_used_bytes
    assert used + other_previews(mine.parent).bytes <= 28_000


def test_one_limit_holds_over_several_disks(
    shows: Shows, queue: VideoPrepareQueue, monkeypatch: pytest.MonkeyPatch
) -> None:
    oldest, mine = shows.add("oldest"), shows.add("mine", 1000)
    _on_another_disk(monkeypatch, "oldest")
    _prepare(queue, mine, 10**9)
    assert shows.has(oldest)
    shutil.rmtree(cache_in_project(mine.parent))
    shows.preview(mine, 1000)
    monkeypatch.setattr(_video_preview_room, "MAX_CACHE_BUDGET_BYTES", 15_000)
    _prepare(queue, mine, 10**9)
    assert not shows.has(oldest)


def test_a_low_disk_takes_the_room_of_others_first(shows: Shows, queue: VideoPrepareQueue) -> None:
    other, mine = shows.add("other"), shows.add("mine", 1000)
    service = VideoProxyService(
        mine.parent,
        ffmpeg_bin="ffmpeg-fake",
        probe=HW,
        runner=FakeRunner(),
        disk_usage=lambda _path: DiskUsage(
            10**9, 0, 5 * 10**7 + (10**5 if not shows.has(other) else 0)
        ),
    )
    sources = project_camera_sources(load_project(mine), mine.parent)
    queue.request(service, sources, workspace=mine.parent)
    assert wait_for(lambda: queue._thread is None, timeout=20)
    assert not shows.has(other)
    assert _state(queue, service, mine) == ("ready", None)


def test_kept_previews_of_others_leave_the_open_episode_half_the_limit(
    shows: Shows, queue: VideoPrepareQueue
) -> None:
    others = [shows.add(f"show {n}", 20_000) for n in range(3)]
    for other in others:
        (other.parent / "raw" / "cam.mov").unlink()
    mine = shows.add("mine", 1000)
    service = _prepare(queue, mine, 30_000)
    assert _state(queue, service, mine) == ("ready", None)
    assert all(shows.has(other) for other in others)

    # What is over half the limit has to wait, since the others already take all of it.
    cramped = _prepare(video_prepare.VideoPrepareQueue(), shows.add("next", 1000), 8000)
    assert cramped.inspect_video_cache_storage().total_used_bytes <= 5000


def test_two_open_episodes_count_each_other(
    shows: Shows, queue: VideoPrepareQueue, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(video_other_episodes, "KEEP_SEC", 300.0)
    one, two = shows.add("one", 1000), shows.add("two", 1000)
    places = {path: resolve_video_cache_location(path.parent) for path in (one, two)}
    for path in (one, two, one, two):
        _window(path)
        free_other_episodes(places[path], lambda _others: NO_BYTES, lambda: False)
        assert _others_settled()
    shows.preview(two, 5000)
    # By the last count, and after it by a new one.
    assert 1000 < other_episodes_left(places[one]).everywhere < 5000
    free_other_episodes(places[one], lambda _others: NO_BYTES, lambda: False)
    assert _others_settled()
    assert other_episodes_left(places[one]).everywhere > 5000


def _fill_the_limit(shows: Shows, queue: VideoPrepareQueue) -> tuple[Path, Path, VideoProxyService]:
    """Open an episode whose previews don't fit beside those of one that has a window open."""
    other, mine = shows.add("other", 60_000), shows.add("mine", 1000)
    _window(other)
    other_previews(mine.parent)
    service = _prepare(queue, mine, 9000)
    assert _state(queue, service, mine) == ("failed", "video_cache_full")
    return other, mine, service


def _ask_again(queue: VideoPrepareQueue, service: VideoProxyService, path: Path) -> None:
    """What an open screen does about every minute."""
    sources = project_camera_sources(load_project(path), path.parent)
    queue.request(service, sources, workspace=path.parent)
    assert wait_for(lambda: queue._thread is None, timeout=20)
    assert _others_settled()


def _close_windows(path: Path) -> None:
    with closing(sqlite3.connect(sync_db_path_for_workspace(path.parent))) as conn, conn:
        conn.execute("UPDATE clients SET last_seen_ns = 1")


def test_a_stopped_episode_goes_on_after_the_others_were_cleared(
    shows: Shows, queue: VideoPrepareQueue, monkeypatch: pytest.MonkeyPatch
) -> None:
    other, mine, service = _fill_the_limit(shows, queue)
    monkeypatch.setattr(video_other_episodes, "KEEP_SEC", 300.0)
    before = service.inspect_video_cache_storage().total_used_bytes
    _ask_again(queue, service, mine)
    assert _state(queue, service, mine) == ("failed", "video_cache_full")

    _close_windows(other)
    assert clear_other_previews(mine.parent).bytes_freed > 60_000
    _ask_again(queue, service, mine)
    assert service.inspect_video_cache_storage().total_used_bytes > before


def test_a_stopped_episode_goes_on_after_the_window_of_another_closed(
    shows: Shows, queue: VideoPrepareQueue, monkeypatch: pytest.MonkeyPatch
) -> None:
    other, mine, service = _fill_the_limit(shows, queue)
    monkeypatch.setattr(video_other_episodes, "KEEP_SEC", 300.0)
    before = service.inspect_video_cache_storage().total_used_bytes
    _close_windows(other)
    _ask_again(queue, service, mine)  # it looks again at the others, and they make room
    assert not shows.has(other)
    _ask_again(queue, service, mine)
    assert service.inspect_video_cache_storage().total_used_bytes > before


# --- Settings and the command line --------------------------------------------------------------


def test_settings_count_and_clear_the_others(shows: Shows) -> None:
    other, mine = shows.add("other"), shows.add("mine")
    client = TestClient(create_app(served_project=mine, host_mcp=False))
    answer = client.get("/api/video/storage/others", params={"path": str(mine)}).json()
    size = answer["bytes"]
    assert size > 10_000
    assert answer == {
        "episodes": 1,
        "bytes": size,
        "freeable_bytes": size,
        "counted_bytes": size,
        "episodes_not_counted": 0,
    }
    cleared = client.post("/api/video/storage/others/clear")
    assert cleared.json() == {"bytes_freed": size, "episodes_not_reached": 0}
    assert (shows.has(other), shows.has(mine)) == (False, True)
    assert client.get("/api/video/storage/others").json()["episodes"] == 0


@pytest.mark.parametrize(
    ("method", "url"),
    [("GET", "/api/video/storage/others"), ("POST", "/api/video/storage/others/clear")],
)
def test_the_routes_need_video_and_an_open_episode(
    shows: Shows, monkeypatch: pytest.MonkeyPatch, method: str, url: str
) -> None:
    other = shows.add("other")
    client = TestClient(create_app(host_mcp=False))
    assert client.request(method, url).headers["X-Sharecut-Error-Code"] == "no_active_project"
    monkeypatch.setenv("PODCAST_VIDEO", "0")
    refused = client.request(method, url, params={"path": str(other)})
    assert refused.headers["X-Sharecut-Error-Code"] == "video_disabled"


def test_only_those_on_the_disk_count_against_its_share(
    shows: Shows, monkeypatch: pytest.MonkeyPatch
) -> None:
    away, near, mine = (shows.add(name) for name in ("away", "near", "mine"))
    _on_another_disk(monkeypatch, "away")
    small = other_previews(mine.parent, disk_usage=fake_disk_usage(10**9, 10**8))
    large = other_previews(mine.parent, disk_usage=fake_disk_usage(10**12, 10**8))
    assert small.counted_bytes < small.bytes == large.counted_bytes
    assert shows.has(away) and shows.has(near)


def test_the_command_line_shows_and_clears_them(shows: Shows) -> None:
    other, mine = shows.add("other"), shows.add("mine")
    size = other_previews(mine.parent).bytes
    run = CliRunner()
    shown = run.invoke(cli, ["storage", "previews", str(mine)])
    assert shown.exit_code == 0, shown.output
    assert f"other episodes: {size} bytes in 1 episode, {size} can be cleared" in shown.output
    listed = json.loads(run.invoke(cli, ["storage", "previews", str(mine), "--json"]).output)
    assert listed["other_episodes"]["bytes"] == size
    assert listed["bytes"] > 10_000

    dry = run.invoke(cli, ["storage", "clear-other-previews", str(mine)])
    assert f"Would clear {size} bytes" in dry.output and "--apply" in dry.output
    assert shows.has(other)
    done = run.invoke(cli, ["storage", "clear-other-previews", str(mine), "--apply", "--json"])
    assert json.loads(done.output) == {
        "applied": True,
        "bytes": size,
        "episodes_not_reached": 0,
    }
    assert (shows.has(other), shows.has(mine)) == (False, True)
    again = run.invoke(cli, ["storage", "clear-other-previews", str(mine), "--apply"])
    assert "Cleared 0 bytes" in again.output


def test_the_command_line_says_which_drives_did_not_answer(
    shows: Shows, monkeypatch: pytest.MonkeyPatch
) -> None:
    slow, mine = shows.add("nas/slow"), shows.add("mine")
    drive = _SlowDrive(slow, monkeypatch)
    monkeypatch.setattr(video_other_episodes, "ANSWER_SEC", 0.2)
    clear = ["clear-other-previews", str(mine)]
    advice = "Check that the drive is connected, then run this again."
    try:
        for args, words in (
            (["previews", str(mine)], "Couldn't count 1 episode."),
            (clear, "Couldn't count 1 episode."),
            ([*clear, "--apply"], "Couldn't reach 1 episode."),
        ):
            said = CliRunner().invoke(cli, ["storage", *args]).output
            assert f"{words} {advice}" in said
        done = CliRunner().invoke(cli, ["storage", *clear, "--apply", "--json"])
        assert json.loads(done.output)["episodes_not_reached"] == 1
    finally:
        drive.released.set()


def test_the_count_stops_when_settings_closes(
    shows: Shows, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine = shows.add("mine")
    monkeypatch.setattr(video_proxies, "_GONE_CHECK_SEC", 0.01)
    monkeypatch.setattr(video_proxies, "_open_workspace", lambda _request, _path: mine.parent)
    stopped = threading.Event()

    def count(workspace: Path, *, again: bool, should_stop: Callable[[], bool]) -> OtherPreviews:
        assert (workspace, again) == (mine.parent, True)
        if wait_for(should_stop, timeout=20):
            stopped.set()
        return OtherPreviews(0, 0, 0, 0)

    monkeypatch.setattr(video_proxies, "other_previews", count)

    class Closed:
        app = SimpleNamespace(state=SimpleNamespace())

        async def is_disconnected(self) -> bool:
            return True

    asyncio.run(video_proxies.video_other_previews(cast(Any, Closed()), None, True))
    assert stopped.is_set()


def test_an_episode_removed_from_home_still_counts(shows: Shows) -> None:
    other, mine = shows.add("other"), shows.add("mine")
    hide_recent(other)
    assert other_previews(mine.parent).episodes == 1
    clear_other_previews(mine.parent)
    assert not shows.has(other)

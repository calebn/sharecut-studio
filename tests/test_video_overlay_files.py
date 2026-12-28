"""Choosing the picture or video of an overlay and keeping it with the show (#6045)."""

from __future__ import annotations

import errno
import os
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.test_video_overlays_service import _png_bytes
from tests.test_video_sound import beep, video_with
from tests.video_fixtures import talk_project

from podcast_mcp.gui.host_file_dialog import HostPickResult
from podcast_mcp.gui.routes import video_overlay_files as routes
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync.host_submit import submit_host_command_result
from podcast_mcp.services.media import (
    keep_overlay_file,
    overlay_file_types,
    read_overlay_file,
    video_overlay_files,
)
from podcast_mcp.services.media._camera_files import HowFar
from podcast_mcp.util import process
from podcast_mcp.util.binaries import resolve_ffmpeg
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import CancelledProgress

HERE = ("127.0.0.1", 50000)


def _film(path: Path, codec: str) -> Path:
    """Two seconds of video."""
    argv = [resolve_ffmpeg(), "-v", "error", "-f", "lavfi", "-i", "testsrc=s=64x36:r=10:d=2"]
    process.run([*argv, "-c:v", codec, str(path)], check=True, capture_output=True)
    return path


@pytest.fixture
def show(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    project = talk_project(enabled=False)
    folder = tmp_path / "show"
    folder.mkdir()
    project.meta.workspace_dir = str(folder.resolve())
    return save_project(project)


@pytest.fixture
def picture(tmp_path: Path) -> Path:
    made = tmp_path / "Downloads" / "Beach day: 1.PNG"
    made.parent.mkdir()
    made.write_bytes(_png_bytes(1600, 900))
    return made


def _keep(show: Path, file: Path, kind: Any = "still", *, anywhere: bool = True) -> Any:
    return keep_overlay_file(ProjectWorkspace.open(show), file, kind, anywhere=anywhere)


def _add(show: Path, kept: Any, start: float) -> None:
    payload = {"kind": kept.kind, "ref": kept.ref, "media_path": kept.media_path}
    submit_host_command_result(show, "AddOverlay", {**payload, "start": start, "end": start + 4.0})


def test_the_window_offers_what_an_overlay_can_show() -> None:
    assert {".png", ".jpeg", ".webp"} <= overlay_file_types("still")
    assert ".mp4" not in overlay_file_types("still")
    assert {".mp4", ".mov"} <= overlay_file_types("broll")
    assert overlay_file_types(None) == overlay_file_types("still") | overlay_file_types("broll")


def test_a_file_is_read_by_what_is_in_it(tmp_path: Path, picture: Path) -> None:
    found = read_overlay_file(picture)
    assert (found.kind, found.duration_sec) == ("still", None)
    # A phone can name a picture wrongly, which changes nothing about it.
    odd = tmp_path / "shot.mov"
    odd.write_bytes(picture.read_bytes())
    assert read_overlay_file(odd).kind == "still"
    with pytest.raises(CodedValueError, match=r"is a picture\. Choose a video"):
        read_overlay_file(picture, "broll")


def test_a_video_tells_its_length(tmp_path: Path) -> None:
    clip = _film(tmp_path / "clip.mov", "prores")
    found = read_overlay_file(clip)
    assert (found.kind, found.duration_sec) == ("broll", 2.0)
    with pytest.raises(CodedValueError, match=r"is a video\. Choose a picture"):
        read_overlay_file(clip, "still")


@pytest.mark.parametrize(
    ("name", "content", "why"),
    [
        ("notes.txt", b"hello", "isn't a picture or video that ShareCut can show"),
        ("photo.heic", b"\x00\x00\x00\x18ftypheic", "Use a PNG, JPEG or WebP picture"),
        ("broken.mp4", b"not a video", "has no video that ShareCut can read"),
    ],
)
def test_a_file_that_would_not_show_is_refused(
    tmp_path: Path, name: str, content: bytes, why: str
) -> None:
    file = tmp_path / name
    file.write_bytes(content)
    with pytest.raises(CodedValueError, match=why) as refused:
        read_overlay_file(file)
    assert refused.value.code == "unsupported_media"
    with pytest.raises(CodedValueError, match="isn't a file"):
        read_overlay_file(tmp_path / "gone.png")


def test_a_video_of_a_kind_no_camera_may_have_is_refused(tmp_path: Path) -> None:
    clip = _film(tmp_path / "old.mp4", "mpeg4")
    with pytest.raises(CodedValueError, match="Unsupported video codec"):
        read_overlay_file(clip)


def test_a_file_from_elsewhere_is_copied_once(show: Path, picture: Path) -> None:
    kept = _keep(show, picture)
    assert (kept.ref, kept.media_path) == ("beach-day-1", "raw/overlays/Beach day_ 1.PNG")
    copied = show.parent / kept.media_path
    assert copied.read_bytes() == picture.read_bytes()
    _add(show, kept, 10.0)
    again = _keep(show, picture)
    assert again == kept
    _add(show, again, 20.0)
    project = load_project(show)
    assert [o.ref for o in project.timeline.program.overlays] == ["beach-day-1"] * 2
    assert [p.name for p in copied.parent.iterdir()] == [copied.name]


def test_another_file_of_the_same_name_gets_its_own(show: Path, picture: Path) -> None:
    _add(show, _keep(show, picture), 10.0)
    picture.write_bytes(_png_bytes(800, 600))
    other = _keep(show, picture)
    assert (other.ref, other.media_path) == ("beach-day-1-2", "raw/overlays/Beach day_ 1_2.PNG")


def test_a_file_in_the_project_folder_stays_where_it_is(show: Path, picture: Path) -> None:
    inside = show.parent / "art" / "logo.png"
    inside.parent.mkdir()
    shutil.copy(picture, inside)
    kept = _keep(show, inside, anywhere=False)
    assert (kept.ref, kept.media_path) == ("logo", "art/logo.png")
    assert not (show.parent / "raw" / "overlays").exists()
    link = show.parent / "art" / "link.png"
    link.symlink_to(picture)
    with pytest.raises(CodedValueError, match="inside the project folder"):
        _keep(show, link, anywhere=False)


def test_a_name_a_program_would_misread_is_made_plain(show: Path, picture: Path) -> None:
    # An older FFmpeg takes %20d for the number of a frame.
    odd = picture.with_name("Beach%20day.png")
    picture.rename(odd)
    assert _keep(show, odd).media_path == "raw/overlays/Beach_20day.png"


def test_two_files_with_the_longest_name_both_fit(show: Path, picture: Path) -> None:
    long = picture.with_name("é" * 125 + ".png")
    picture.rename(long)
    first = _keep(show, long)
    long.write_bytes(_png_bytes(20, 20))
    second = _keep(show, long)
    assert first.media_path == f"raw/overlays/{'é' * 100}.png"
    assert second.media_path == f"raw/overlays/{'é' * 100}_2.png"


@pytest.mark.parametrize(
    ("number", "status", "said"),
    [
        (errno.ENOSPC, 507, "disk is full"),
        (errno.EACCES, 500, "could not write to the project folder"),
        (errno.EMFILE, 400, "could not be copied into the project folder"),
    ],
)
def test_a_copy_that_fails_says_why(
    show: Path, picture: Path, monkeypatch: pytest.MonkeyPatch, number: int, status: int, said: str
) -> None:
    def fails(*_args: Any) -> None:
        raise OSError(number, "no")

    monkeypatch.setattr(video_overlay_files, "publish_completed_file", fails)
    here = TestClient(create_app(served_project=show, host_mcp=False), client=HERE)
    told = here.post("/api/video/overlays/files", json={"file": str(picture), "kind": "still"})
    assert told.status_code == status
    assert said in told.json()["detail"]
    assert list((show.parent / "raw" / "overlays").iterdir()) == []


@pytest.mark.parametrize(
    ("typed", "said"),
    [
        ("x" * 300 + ".png", "can be read"),
        (f"{os.sep}{'x' * 300}.png", "can't be read"),
        ("~nobody-has-this-name/x.png", "unknown account"),
        ("art/gone.png", "isn't a file"),
    ],
)
def test_a_typed_path_that_leads_nowhere_says_so(show: Path, typed: str, said: str) -> None:
    here = TestClient(create_app(served_project=show, host_mcp=False), client=HERE)
    told = here.post("/api/video/overlays/files", json={"file": typed, "kind": "still"})
    assert told.status_code == 400
    assert said in told.json()["detail"]


def test_a_file_that_may_not_be_opened_says_so(
    picture: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def closed(self: Path, *_args: Any, **_kw: Any) -> Any:
        raise PermissionError(errno.EPERM, "Operation not permitted", str(self))

    monkeypatch.setattr(Path, "open", closed)
    with pytest.raises(CodedValueError, match="ShareCut may open it"):
        read_overlay_file(picture)


def test_a_failing_card_is_blamed_and_not_the_project_folder(
    show: Path, picture: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(_path: Path) -> Any:
        raise OSError(errno.EIO, "Input/output error")

    monkeypatch.setattr(video_overlay_files, "compute_quick_fp", fails)
    with pytest.raises(CodedValueError, match="the disk it is on") as refused:
        _keep(show, picture)
    assert refused.value.code == "source_unreadable"


def test_a_full_disk_stops_the_copy(
    show: Path, picture: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    full = SimpleNamespace(disk_usage=lambda _folder: SimpleNamespace(free=10))
    monkeypatch.setattr(video_overlay_files, "shutil", full)
    with pytest.raises(CodedValueError, match="has no room") as refused:
        _keep(show, picture)
    assert refused.value.code == "insufficient_disk_space"
    assert not (show.parent / "raw" / "overlays").exists()


def test_choosing_then_adding_through_the_studio(
    show: Path, picture: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    here = TestClient(create_app(served_project=show, host_mcp=False), client=HERE)
    asked: list[Any] = []

    def window(title: str, *, kind: str, extensions: Any, several: bool) -> HostPickResult:
        asked.append((title, kind, ".mp4" in extensions, several))
        return HostPickResult(paths=(str(picture),))

    monkeypatch.setattr(routes, "pick_files", window)
    pick = "/api/video/overlays/pick"
    chosen = here.post(pick, json={}).json()
    assert chosen == {
        "path": str(picture.resolve()),
        "kind": "still",
        "duration_sec": None,
        "has_sound": False,
    }
    assert here.post(pick, json={"kind": "still"}).json() == chosen
    assert asked == [
        ("Choose a picture or video", "Pictures and videos", True, False),
        ("Choose a picture", "Pictures", False, False),
    ]
    wrong = here.post(pick, json={"kind": "broll"})
    assert (wrong.status_code, wrong.json()["detail"]) == (
        400,
        "Beach day: 1.PNG is a picture. Choose a video.",
    )
    # Choosing alone leaves nothing in the show.
    assert not (show.parent / "raw" / "overlays").exists()

    kept = here.post("/api/video/overlays/files", json={"file": chosen["path"], "kind": "still"})
    assert kept.json() == {
        "ref": "beach-day-1",
        "media_path": "raw/overlays/Beach day_ 1.PNG",
        "kind": "still",
        "note": None,
    }
    typed = here.post(
        "/api/video/overlays/files", json={"file": kept.json()["media_path"], "kind": "still"}
    )
    assert typed.json() == kept.json()


def test_a_copy_says_how_far_it_is_and_ends_on_request(
    show: Path, picture: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    here = TestClient(create_app(served_project=show, host_mcp=False), client=HERE)
    named = "/api/video/overlays/files/copy-of-beach"
    size = picture.stat().st_size
    told: list[Any] = []

    def looks_in_the_middle(files: Any, folder: Path, on_bytes: Any) -> Any:
        told.append(here.get(named).json())
        told.append(here.delete(named).json())
        with pytest.raises(CancelledProgress):
            on_bytes(HowFar("beach.png", False, 7, size, 7))
        told.append(here.get(named).json())
        on_bytes(HowFar("beach.png", False, 7, size, 7))

    monkeypatch.setattr(video_overlay_files, "ready_files", looks_in_the_middle)
    body = {"file": str(picture), "kind": "still", "copy_id": "copy-of-beach"}
    ended = here.post("/api/video/overlays/files", json=body)
    assert (ended.status_code, ended.json()["detail"]) == (409, "Copying the file was cancelled.")
    before = {"read_bytes": 0, "total_bytes": size}
    assert told == [before, before, {"read_bytes": 7, "total_bytes": size}]
    for gone in (here.get(named), here.delete(named)):
        assert gone.status_code == 404


def test_a_video_with_sound_gets_it_ready_and_a_stop_leaves_nothing(
    show: Path, tmp_path: Path
) -> None:
    film = video_with(tmp_path / "Tea: a trailer.mov", beep(3.0), beep(3.0), codec="pcm_s16le")
    mute = video_with(tmp_path / "mute.mov")
    assert [read_overlay_file(path).has_sound for path in (film, mute)] == [True, False]
    folder = show.parent / "raw" / "overlays"

    def files() -> list[str]:
        return sorted(p.name for p in folder.rglob("*")) if folder.exists() else []

    def keep(stop_after: float = 2.0, file: Path = film) -> Any:
        def on_bytes(done: int, of: int) -> None:
            seen.append((done, of))
            if done / of >= stop_after:
                raise CancelledProgress

        seen.clear()
        ws = ProjectWorkspace.open(show)
        return keep_overlay_file(ws, file, "broll", anywhere=True, sound=True, on_bytes=on_bytes)

    seen: list[tuple[int, int]] = []
    # While the sound is taken out, and once the video is on its way too.
    for stop_after in (0.0, 0.95):
        with pytest.raises(CancelledProgress):
            keep(stop_after)
        assert files() == []
    with pytest.raises(CodedValueError, match=r"^mute\.mov has no sound, so there is none"):
        keep(file=mute)
    assert files() == []

    kept = keep()
    assert kept.note == "Tea: a trailer.mov has 2 sound tracks, and ShareCut uses number 1."
    assert kept.media_path == "raw/overlays/Tea_ a trailer.mov"
    wav, video = files()
    assert video == "Tea_ a trailer.mov" and wav.startswith("Tea_ a trailer-sound-")
    # One bar for both, that only goes up.
    assert seen == sorted(seen) and len({of for _, of in seen}) == 1
    assert (
        seen[-1][0] == seen[-1][1] == sum((folder / name).stat().st_size for name in files()) - 44
    )

    times = {"start": 2.0, "end": 4.0, "sound": True}
    given = {"kind": "broll", "ref": kept.ref, "media_path": kept.media_path}
    submit_host_command_result(show, "AddOverlay", {**given, **times})
    assert files() == [wav, video]


def test_a_cancel_after_the_last_byte_still_leaves_nothing(show: Path, picture: Path) -> None:
    reads: list[int] = []

    def on_bytes(read: int, total: int) -> None:
        reads.append(read)
        if read == total and reads.count(total) == 2:
            raise CancelledProgress

    ws = ProjectWorkspace.open(show)
    with pytest.raises(CancelledProgress):
        keep_overlay_file(ws, picture, "still", anywhere=True, on_bytes=on_bytes)
    assert list((show.parent / "raw" / "overlays").iterdir()) == []


def test_another_device_takes_only_what_the_project_folder_has(
    show: Path, picture: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    away = TestClient(
        create_app(served_project=show, host_mcp=False), client=("192.168.1.9", 50000)
    )
    refused = away.post("/api/video/overlays/pick", json={})
    assert refused.status_code == 403
    files = "/api/video/overlays/files"
    refused = away.post(files, json={"file": str(picture), "kind": "still"})
    assert refused.status_code == 400
    assert "inside the project folder" in refused.json()["detail"]
    assert not (show.parent / "raw" / "overlays").exists()
    up = away.post(files, json={"file": f"..{os.sep}Downloads{os.sep}x.png", "kind": "still"})
    assert up.status_code == 400
    monkeypatch.setenv("PODCAST_VIDEO", "0")
    assert away.post(files, json={"file": "a.png", "kind": "still"}).status_code == 403

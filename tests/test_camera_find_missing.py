"""Finding every missing camera file at once, as after a drive was renamed (#6033)."""

from __future__ import annotations

import json
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from tests.test_camera_cli import _cli
from tests.test_camera_whole_read import Heard, _edit, _while_reading
from tests.test_video_ingest_routes import _make_client
from tests.test_video_ingest_service import _fake_file, _import, _workspace

from podcast_mcp.cli.cancel import CANCELLED_EXIT_CODE
from podcast_mcp.engines import video_identity
from podcast_mcp.engines.video_identity import DEFAULT_STREAM_CHUNK_BYTES
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync.host_submit import submit_host_document_command
from podcast_mcp.services.media import (
    camera_relink,
    find_missing_media,
    list_cameras,
    relink_camera_media,
    remove_camera,
)
from podcast_mcp.services.media.camera_relink import FindMissingResult, StillMissingFile
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import CancelledProgress, bind_progress

BODY = b"V" * (2 * DEFAULT_STREAM_CHUNK_BYTES)
#: Ann's camera has two files. Bob's card gave his only one the name of her first.
FILES = {
    "ann/C0001.MP4": b"a" + BODY,
    "ann/C0002.MP4": b"bb" + BODY,
    "bob/C0001.MP4": b"ccc" + BODY,
}


@pytest.fixture
def drive(tmp_path: Path) -> Path:
    """The drive under its new name: every file the show has is in there, and nothing where it was."""
    old = tmp_path / "old"
    for name, body in FILES.items():
        _fake_file((old / name).parent, Path(name).name, body)
    return old


@pytest.fixture
def ws(tmp_path: Path, drive: Path) -> ProjectWorkspace:
    ws = _workspace(tmp_path)
    ann = [drive / "ann/C0001.MP4", drive / "ann/C0002.MP4"]
    _import(ws, ann, storage_mode="reference", label="Ann")
    _import(ws, [drive / "bob/C0001.MP4"], storage_mode="reference", label="Bob")
    drive.rename(tmp_path / "new")
    return ProjectWorkspace.open(ws.path)


def _states(ws: ProjectWorkspace) -> dict[str, str]:
    project = ProjectWorkspace.open(ws.path).project
    return {f.media_id: f.state for c in list_cameras(project, ws.path.parent) for f in c.files}


def _steps(ws: ProjectWorkspace) -> int:
    return len(ProjectWorkspace.open(ws.path).project.history.entries)


def _search(ws: ProjectWorkspace, *roots: Path, **given: Any) -> FindMissingResult:
    return find_missing_media(ws, search_roots=roots, **given)


ALL_MISSING = {"cam1_m1": "missing", "cam1_m2": "missing", "cam2_m1": "missing"}
ALL_HERE = dict.fromkeys(ALL_MISSING, "present")


def test_all_are_found_in_one_undo_step(ws: ProjectWorkspace, tmp_path: Path) -> None:
    assert _states(ws) == ALL_MISSING
    before = ProjectWorkspace.open(ws.path).project.sources
    # A copy of one of them, such as a backup on the drive, is no reason to stop.
    _fake_file(tmp_path / "new" / "a backup", "again.mp4", FILES["ann/C0002.MP4"])

    done = _search(ws, tmp_path / "new")

    assert done.lines == ["Found 3 camera files. The show uses them."]
    assert [Path(file.path).relative_to(tmp_path / "new").as_posix() for file in done.found] == [
        *FILES
    ]
    assert [(file.previous_path, Path(file.path)) for file in done.found] == [
        (str(tmp_path / "old" / name), tmp_path / "new" / name) for name in FILES
    ]
    assert _states(ws) == ALL_HERE
    head = ProjectWorkspace.open(ws.path).project.history.head_id()
    submit_host_document_command(ws.path, "UndoHistory", {"expected_head_id": head})
    assert ProjectWorkspace.open(ws.path).project.sources == before


def test_what_is_found_stays_when_the_rest_is_not_there(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    (tmp_path / "new/bob/C0001.MP4").write_bytes(b"ccd" + BODY)  # as large, and another film
    done = _search(ws, tmp_path / "new")
    # Ann has a file of that name too.
    assert done.lines == ["Found 2 of 3 camera files. Still missing: C0001.MP4 of Bob."]
    assert _states(ws) == {**ALL_HERE, "cam2_m1": "missing"}

    # Only what is missing is looked for the next time.
    (tmp_path / "bobs").mkdir()
    again = _search(ProjectWorkspace.open(ws.path), tmp_path / "bobs")
    assert again.lines == [
        "C0001.MP4 of Bob isn't there. Only the same file counts, not a new export of it."
    ]


def test_nothing_found_makes_no_undo_step(ws: ProjectWorkspace, tmp_path: Path) -> None:
    (tmp_path / "empty").mkdir()
    steps = _steps(ws)
    assert _search(ws, tmp_path / "empty").lines == [
        "None of the 3 camera files is there. Only the same files count, not new exports of them."
    ]
    assert _steps(ws) == steps


def test_a_file_that_can_not_be_told_apart_says_what_to_do(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    def forget(project: EpisodeProject) -> None:
        for source in project.sources[1:]:
            assert source.storage is not None
            source.storage.sha256 = None
        assert project.sources[1].storage is not None
        project.sources[1].storage.quick_fp = None

    _edit(ws, forget)
    twin = bytearray(FILES["ann/C0002.MP4"])
    twin[2 * 1024 * 1024] ^= 1  # between the samples
    _fake_file(tmp_path / "new" / "x", "twin.mp4", bytes(twin))
    done = _search(ProjectWorkspace.open(ws.path), tmp_path / "new")
    assert done.lines == [
        "Found 1 of 3 camera files. Still missing: C0001.MP4 of Ann and C0002.MP4.",
        "C0001.MP4 of Ann: ShareCut has no record of this file to know it again by. "
        "Remove it and import it again.",
        "C0002.MP4: Search a folder that holds only the right file. It could be any of these "
        "different files: ann/C0002.MP4, x/twin.mp4.",
    ]


def test_long_answers_are_cut_and_say_so() -> None:
    def left(count: int, reason: str | None) -> FindMissingResult:
        files = [StillMissingFile("cam1", f"m{n}", f"C{n}", reason) for n in range(count)]
        return FindMissingResult((), tuple(files))

    (names, *why) = left(12, "Why.").lines
    assert names.endswith("Still missing: C0, C1, C2, C3, C4, C5, C6, C7, C8 and 3 more.")
    assert why[-1] == "To see why for 9 more files, press Find beside each."
    assert len(why) == 4


def test_the_bar_runs_once_over_all_files(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("podcast_mcp.util.progress.task.PROGRESS_UPDATE_MIN_INTERVAL_SEC", 0)
    heard = Heard()
    with bind_progress(heard):
        _search(ws, tmp_path / "new")
    assert heard.said[0] == "Looking for 3 camera files"
    assert "1 of 3: Reading C0001.MP4, 4 of 8 MB" in heard.said
    assert "3 of 3: Reading C0001.MP4, 8 of 8 MB" in heard.said
    steps = [current for current, _ in heard.steps]
    assert steps == sorted(steps)
    assert (steps[0], steps[-1]) == (16, 100)


def test_a_cancel_changes_nothing(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stopped: list[bool] = []
    before = ws.path.read_bytes()
    _while_reading(monkeypatch, lambda: stopped.append(True))
    with pytest.raises(CancelledProgress):
        _search(ws, tmp_path / "new", cancel_check=lambda: bool(stopped))
    assert ws.path.read_bytes() == before


def test_a_camera_that_went_meanwhile_does_not_lose_the_others(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _while_reading(
        monkeypatch,
        lambda: remove_camera(ProjectWorkspace.open(ws.path), camera_id="cam2") and None,
    )
    done = _search(ws, tmp_path / "new")
    assert done.lines == ["Found 2 camera files. The show uses them."]
    assert _states(ws) == {"cam1_m1": "present", "cam1_m2": "present"}


def test_a_camera_that_went_meanwhile_is_not_missing_where_nothing_was_found(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "empty").mkdir()

    def remove(_roots: object) -> list[Path]:
        for camera in gone:
            remove_camera(ProjectWorkspace.open(ws.path), camera_id=camera)
        return []

    monkeypatch.setattr(camera_relink, "_gone", remove)
    gone = ["cam2"]
    assert _search(ws, tmp_path / "empty").lines == [
        "None of the 2 camera files is there. Only the same files count, not new exports of them."
    ]
    gone = ["cam1"]
    left = _search(ProjectWorkspace.open(ws.path), tmp_path / "empty")
    assert (left.lines, left.still_missing) == (["No camera file is missing any more."], ())


def _refusing(
    monkeypatch: pytest.MonkeyPatch, module: Any, name: str, bad: Callable[[Path], bool]
) -> None:
    """The computer answers with an error where *bad* is true of a path."""
    real = getattr(module, name)

    def refuse(path: Any, *args: Any, **kwargs: Any) -> Any:
        if bad(Path(path)):
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(module, name, refuse)


@pytest.mark.parametrize("when", [video_identity, camera_relink])
def test_a_file_that_can_not_be_read_does_not_lose_the_others(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, when: ModuleType
) -> None:
    """While its samples are compared, or when it is checked once more."""
    _refusing(monkeypatch, when, "compute_quick_fp", lambda path: path.name == "C0002.MP4")
    done = _search(ws, tmp_path / "new")
    why = (
        "Check the drive or the file permissions, then try again. "
        "The right file could be ann/C0002.MP4, which can't be read."
    )
    assert done.lines == [
        "Found 2 of 3 camera files. Still missing: C0002.MP4.",
        f"C0002.MP4: {why}",
    ]
    assert _states(ws) == {**ALL_HERE, "cam1_m2": "missing"}
    with pytest.raises(CodedValueError, match=r"ann/C0002\.MP4, which can't be read\.$"):
        relink_camera_media(
            ProjectWorkspace.open(ws.path),
            camera_id="cam1",
            media_id="cam1_m2",
            search_roots=[tmp_path / "new"],
        )


def test_a_folder_that_can_not_be_read_is_named(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    new = tmp_path / "new"
    # Every drive has some of these, and no camera file is in them.
    for name in (".Trashes/501", "System Volume Information"):
        (new / name).mkdir(parents=True)
    locked = {"501", "System Volume Information", "bob"}
    _refusing(monkeypatch, os, "scandir", lambda path: path.name in locked)
    again = "Check the drive or the permissions, then try again."

    done = _search(ws, new)
    assert done.lines == [
        "Found 2 of 3 camera files. Still missing: C0001.MP4 of Bob.",
        f"ShareCut couldn't read bob, where it could be. {again}",
    ]
    assert done.to_dict()["unread_folders"] == [str(new / "bob")]
    said = f"ShareCut couldn't read bob, where C0001.MP4 of Bob could be. {again}"
    now = ProjectWorkspace.open(ws.path)
    assert _search(now, new).lines == [said]
    with pytest.raises(CodedValueError) as refused:
        relink_camera_media(now, camera_id="cam2", media_id="cam2_m1", search_roots=[new])
    assert str(refused.value) == said.replace(" of Bob", "")
    locked.remove("bob")
    (new / "bob").rename(tmp_path / "bob")
    assert _search(now, new).lines == [
        "C0001.MP4 of Bob isn't there. Only the same file counts, not a new export of it."
    ]


def test_a_drive_that_is_pulled_out_is_named(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    new = tmp_path / "new"
    again = "Check the drive or the permissions, then try again."

    def pull(folder: Path) -> None:
        shutil.move(folder, tmp_path / "pulled")

    with monkeypatch.context() as patched:
        _while_reading(patched, lambda: pull(new))
        done = _search(ws, new)
    assert done.lines == [f"ShareCut couldn't read new, where the 3 camera files could be. {again}"]
    shutil.move(tmp_path / "pulled", new)
    with monkeypatch.context() as patched:
        _while_reading(patched, lambda: pull(new))
        with pytest.raises(CodedValueError) as refused:
            relink_camera_media(ws, camera_id="cam1", media_id="cam1_m1", search_roots=[new])
    assert str(refused.value) == f"ShareCut couldn't read new, where C0001.MP4 could be. {again}"


def test_a_refusal_that_names_folders_is_never_cut() -> None:
    folders = [Path("/", f"{n}{'f' * 90}") for n in range(12)]
    for some in (folders[:2], folders):
        said = camera_relink._not_read(some, f"{'n' * 30} could be")
        assert len(said) <= 200, said
        assert said.endswith("then try again.")


def test_the_app_runs_it_as_a_job(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    client, app = _make_client(served_project=ws.path)
    run = "/api/video/cameras/relink/run"
    assert client.post(run, json={"search_roots": []}).status_code == 422
    gone = client.post(run, json={"search_roots": [str(tmp_path / "gone")]})
    assert (gone.status_code, gone.json()["detail"][:28]) == (400, "ShareCut can't search gone. ")

    started = client.post(run, json={"search_roots": [str(tmp_path / "new")]})
    assert started.status_code == 200, started.text
    assert started.json()["job"]["kind"] == "video_relink"
    jobs = app.state.jobs
    done = jobs.wait(jobs.get_job(started.json()["job_id"]), timeout=20).snapshot()
    assert (done["status"], done["message"]) == ("ok", "Camera files looked for")
    assert done["result"] == {
        "found": 3,
        "lines": ["Found 3 camera files. The show uses them."],
    }
    assert _states(ws) == ALL_HERE
    nothing = client.post(run, json={"search_roots": [str(tmp_path / "new")]})
    assert (nothing.status_code, nothing.json()["detail"]) == (400, "No camera file is missing.")


def test_the_command_line_finds_them_too(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    new = tmp_path / "new"

    def interrupt() -> None:
        raise CancelledProgress("stop")

    with monkeypatch.context() as patched:
        _while_reading(patched, interrupt)
        said = _cli(ws, "relink", new, exit_code=CANCELLED_EXIT_CODE)
    assert "Cancelled. The cameras stay as they were." in said
    _cli(ws, "relink", new, "--camera", "cam1", exit_code=2)
    _cli(ws, "relink", "--use-changed", exit_code=2)

    said = _cli(ws, "relink", new / "ann", exit_code=1)
    assert said.endswith("Found 2 of 3 camera files. Still missing: C0001.MP4 of Bob.\n")
    done = json.loads(_cli(ws, "relink", new, "--json"))
    assert [file["media_id"] for file in done["found"]] == ["cam2_m1"]
    assert done["still_missing"] == []
    assert _states(ws) == ALL_HERE


def test_a_folder_that_can_not_be_searched_is_refused(ws: ProjectWorkspace, tmp_path: Path) -> None:
    with pytest.raises(CodedValueError, match="ShareCut can't search nowhere"):
        _search(ws, tmp_path / "nowhere")

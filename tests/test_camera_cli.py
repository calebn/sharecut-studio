"""The cameras of a show from the command line, and what an assistant sees of them (#6033)."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest
from tests.test_camera_sound_sync import NOTHING_ELSE, _camera, _file_second_at, ws
from tests.test_video_sound_sync import heard, lead_part
from typer.testing import CliRunner

from podcast_mcp.cli.cancel import CANCELLED_EXIT_CODE
from podcast_mcp.cli.main import app
from podcast_mcp.mcp.tools.video_camera import video_cameras_tool
from podcast_mcp.models import load_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import (
    _video_file_check,
    _video_import_plan,
    _video_ingest_folder,
    camera_batch_import,
)
from podcast_mcp.services.media._video_export_paths import camera_source_path
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import CancelledProgress

__all__ = ["ws"]


def _cli(ws: ProjectWorkspace, *args: object, exit_code: int = 0) -> str:
    argv = ["video", "camera", *map(str, args), "--project", str(ws.path)]
    result = CliRunner().invoke(app, argv)
    assert result.exit_code == exit_code, result.output
    return result.output


def _tool(ws: ProjectWorkspace, **given: Any) -> dict[str, Any]:
    return json.loads(video_cameras_tool(str(ws.path), **given))


def _in(ws: ProjectWorkspace, path: Path, *args: object) -> dict[str, Any]:
    said = _cli(ws, "import", path, "--track", "host", "--storage", "reference", "--json", *args)
    return json.loads(said)


def test_a_camera_comes_in_lined_up_and_goes_again(ws: ProjectWorkspace, tmp_path: Path) -> None:
    assert _cli(ws, "list") == "No cameras yet.\n"
    ann = _camera(tmp_path / "ann.mov", heard(lead_part(10.0, 60.0)))

    done = _in(ws, ann, "--label", "Ann")
    camera, media = done["camera_id"], done["media"][0]["media_id"]
    assert done["sound"] == {"synced": ["Ann"], **NOTHING_ELSE}

    (row,) = _tool(ws)["cameras"]
    assert json.loads(_cli(ws, "list", "--json"))["cameras"] == [row]
    (file,) = row["files"]
    assert (row["label"], file["state"], file["synced"]) == ("Ann", "present", True)
    assert file["starts_at_sec"] == pytest.approx(10.0, abs=0.01)
    assert file["path"] == "ann.mov"  # not where it is on this computer
    assert f"{camera}  Ann  follows host" in _cli(ws, "list")

    assert _cli(ws, "sync") == "Nothing to line up: every camera has a sync.\n"
    assert (
        _cli(ws, "sync", "--camera", camera, "--offset", "2.5") == f"{camera} {media} at 2.500s\n"
    )
    assert _tool(ws)["cameras"][0]["files"][0]["starts_at_sec"] == 2.5
    assert _cli(ws, "sync", "--camera", camera) == "In sync: Ann\n"  # one by name is heard again
    assert _tool(ws)["cameras"][0]["files"][0]["starts_at_sec"] == pytest.approx(10.0, abs=0.01)
    assert _cli(ws, "remove", "--camera", camera) == "Removed 1 file(s) of Ann\n"
    assert _tool(ws) == {"cameras": []}
    assert ann.exists()


@pytest.mark.parametrize("record", ["kept", "none"])
@pytest.mark.parametrize("storage", ["reference", "copy"])
def test_another_file_of_the_same_size_shows_as_changed_and_does_not_export(
    ws: ProjectWorkspace,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    storage: str,
    record: str,
) -> None:
    ann = _camera(tmp_path / "ann.mov", heard(lead_part(10.0, 60.0)))
    _cli(ws, "import", ann, "--track", "host", "--storage", storage)
    source = next(s for s in load_project(ws.path).sources if s.video is not None)
    kept = ws.path.parent / source.path
    if record == "none":
        next(ws.path.parent.glob("artifacts/video/*/verified.json")).unlink()
    _video_file_check._QUICK_FP.clear()

    def downloads_it(_path: Path) -> None:
        raise AssertionError("a cloud drive would download the file now")

    with monkeypatch.context() as patched:
        patched.setattr(_video_file_check, "compute_quick_fp", downloads_it)
        assert _tool(ws)["cameras"][0]["files"][0]["state"] == "present"
    assert camera_source_path(ws.path.parent, source, "cam1") == kept.resolve()

    swapped = bytearray(kept.read_bytes())
    swapped[-1] ^= 1
    other = tmp_path / "other.mov"
    other.write_bytes(swapped)
    prev_mtime_ns = kept.stat().st_mtime_ns
    os.replace(other, kept)
    os.utime(kept, ns=(kept.stat().st_atime_ns, prev_mtime_ns + 10_000_000_000))

    _video_file_check._QUICK_FP.clear()
    assert _tool(ws)["cameras"][0]["files"][0]["state"] == "changed"
    with pytest.raises(CodedValueError, match="changed since it was imported"):
        camera_source_path(ws.path.parent, source, "cam1")
    _video_file_check._QUICK_FP.clear()
    assert _tool(ws)["cameras"][0]["files"][0]["state"] == "changed"


def test_a_touched_camera_file_without_a_record_is_read_once(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ann = _camera(tmp_path / "ann.mov", heard(lead_part(10.0, 60.0)))
    _cli(ws, "import", ann, "--track", "host", "--storage", "reference")
    next(ws.path.parent.glob("artifacts/video/*/verified.json")).unlink()
    prev_stat = ann.stat()
    os.utime(ann, ns=(prev_stat.st_atime_ns, prev_stat.st_mtime_ns + 10_000_000_000))
    _video_file_check._QUICK_FP.clear()
    assert _tool(ws)["cameras"][0]["files"][0]["state"] == "present"
    _video_file_check._QUICK_FP.clear()

    def downloads_it(_path: Path) -> None:
        raise AssertionError("a cloud drive would download the file now")

    monkeypatch.setattr(_video_file_check, "compute_quick_fp", downloads_it)
    assert _tool(ws)["cameras"][0]["files"][0]["state"] == "present"


def test_one_offset_needs_one_file(ws: ProjectWorkspace, tmp_path: Path) -> None:
    done = _in(ws, _camera(tmp_path / "a.mov", None), "--offset", "1")
    assert done["sound"] is None
    camera = done["camera_id"]
    more = _camera(tmp_path / "b.mov", heard(lead_part(10.0, 60.0)))
    _cli(ws, "import", more, "--camera", camera, "--storage", "reference")
    said = _cli(ws, "sync", "--camera", camera, "--offset", "-1", exit_code=1)
    assert "one file" in said
    _cli(ws, "sync", "--offset", "1", exit_code=2)
    _cli(ws, "import", more, exit_code=2)


def test_a_moved_file_is_found_again(ws: ProjectWorkspace, tmp_path: Path) -> None:
    clip = _camera(tmp_path / "ann.mov", heard(lead_part(10.0, 60.0)))
    done = _in(ws, clip)
    (new := tmp_path / "moved").mkdir()
    clip.rename(new / "ann.mov")
    assert _tool(ws)["cameras"][0]["files"][0]["state"] == "missing"
    camera, media = done["camera_id"], done["media"][0]["media_id"]
    _cli(ws, "relink", new, "--camera", camera, "--file", media)
    assert _tool(ws)["cameras"][0]["files"][0]["state"] == "present"


def test_a_folder_brings_in_whose_track_is_clear(ws: ProjectWorkspace, tmp_path: Path) -> None:
    folder = tmp_path / "riverside"
    folder.mkdir()
    _camera(folder / "Host.mov", heard(lead_part(10.0, 60.0)))
    _camera(folder / "Stranger.mov", None)
    assert "No camera files here." in _cli(ws, "import", tmp_path / "ep" / "raw", exit_code=1)

    plan = _tool(ws, action="check", paths=[str(folder)])
    assert [row["label"] for row in plan["cameras"]] == ["Host"]
    assert [row["label"] for row in plan["left_out"]] == ["Stranger"]
    assert "Stranger: not taken." in _cli(ws, "check", folder)
    assert _tool(ws) == {"cameras": []}

    said = _cli(ws, "import", folder, "--storage", "reference", exit_code=1)
    assert "Imported: Host" in said
    assert "Stranger: not taken." in said
    assert "In sync: Host" in said
    _cli(ws, "import", folder, "--track", "host", exit_code=2)


def test_check_says_why_a_file_can_not_come_in(ws: ProjectWorkspace, tmp_path: Path) -> None:
    good = _camera(tmp_path / "good.mov", None)
    (bad := tmp_path / "bad.mov").write_bytes(b"not a video")
    assert _tool(ws, action="check", paths=[str(good)])["ready"] is True
    plan = _tool(ws, action="check", paths=[str(good), str(bad)])
    assert plan["ready"] is False
    assert [bool(row["refusal"]) for row in plan["files"]] == [False, True]
    assert "bad.mov" in _cli(ws, "check", good, bad, exit_code=1)
    with pytest.raises(CodedValueError, match="needs paths"):
        _tool(ws, action="check")


def test_a_cancel_and_a_sync_that_breaks_off(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clip = _camera(tmp_path / "ann.mov", None)

    def fails(*_args: object, **_kwargs: object) -> None:
        raise OSError("the disk went away")

    monkeypatch.setattr(camera_batch_import, "sync_cameras_from_sound", fails)
    assert _in(ws, clip)["sync_failed"] is True

    def cancelled(*_args: object, **_kwargs: object) -> None:
        raise CancelledProgress("stop")

    monkeypatch.setattr(camera_batch_import, "import_video_camera", cancelled)
    said = _cli(ws, "import", clip, "--track", "host", exit_code=CANCELLED_EXIT_CODE)
    assert "Cancelled." in said


def test_a_folder_says_who_can_not_come_in(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (folder := tmp_path / "zoom").mkdir()
    (folder / "Host.mov").write_bytes(b"not a video")
    said = _cli(ws, "check", folder, exit_code=1)
    assert "Host: not taken. Host.mov can't be read" in said

    monkeypatch.setattr(_video_ingest_folder, "_MAX_SCANNED_FILES", 1)
    _camera(folder / "Host-2.mov", None)
    for command in ("check", "import"):
        assert "more than 1 files" in _cli(ws, command, folder, exit_code=1)


@pytest.mark.parametrize("typed_later", [False, True])
def test_an_offset_is_where_the_file_starts_whatever_its_clock_says(
    ws: ProjectWorkspace, tmp_path: Path, typed_later: bool
) -> None:
    clip = _camera(tmp_path / "late.mov", heard(lead_part(10.0, 60.0)), clock=5.0)
    done = _in(ws, clip, *([] if typed_later else ["--offset", "10"]))
    row = _tool(ws)["cameras"][0]["files"][0]
    assert row["starts_at_sec"] == pytest.approx(10.0, abs=0.1)
    if typed_later:
        _cli(ws, "sync", "--camera", done["camera_id"], "--offset", "10")
    assert _file_second_at(ws, done["camera_id"], 30.0) == pytest.approx(20.0, abs=0.15)


def test_files_recorded_at_the_same_time_may_be_two_cameras(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sound = heard(lead_part(10.0, 60.0))
    files = [_camera(tmp_path / "a.mov", sound), _camera(tmp_path / "b.mov", None)]
    monkeypatch.setattr(_video_import_plan, "_recorded_together", lambda _groups: True)
    assert "If they are two cameras" in _cli(ws, "check", *files)
    said = _cli(ws, "import", *files, "--track", "host", "--storage", "reference")
    assert "Warning: Some were recorded at the same time." in said


def test_a_path_may_go_up(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _camera(tmp_path / "ann.mov", None)
    monkeypatch.chdir(ws.path.parent)
    assert "ann.mov: " in _cli(ws, "check", "../ann.mov")

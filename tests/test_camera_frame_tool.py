from __future__ import annotations

import json
from pathlib import Path

import pytest
from tests.video_fixtures import (
    CAMERA_ID,
    lane_clip,
    lane_project,
    make_camera,
    media_file,
    strip_video,
    sync_to,
)
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.mcp.tools.video import camera_frame_tool
from podcast_mcp.models.episode import EpisodeProject, save_project
from podcast_mcp.util.coded_error import CodedError, CodedKeyError, CodedValueError

runner = CliRunner()


def _saved(tmp_path: Path, project: EpisodeProject) -> Path:
    project.meta.workspace_dir = str(tmp_path.resolve())
    return save_project(project)


def _synced(tmp_path: Path) -> Path:
    clip = lane_clip("c1", 10.0, 0.0, 100.0)
    return _saved(tmp_path, lane_project([clip]))


def _unsynced(tmp_path: Path) -> Path:
    media = media_file("cam0-m0", sync_to("cam0-m0", confidence=0.1))
    cam = make_camera(CAMERA_ID, [media])
    return _saved(tmp_path, lane_project([lane_clip("c1", 10.0, 0.0, 100.0)], cameras=[cam]))


def test_mcp_returns_the_mapped_frame_and_the_picture(tmp_path: Path) -> None:
    out = json.loads(camera_frame_tool(str(_synced(tmp_path)), CAMERA_ID, 20.0))
    assert out["kind"] == "frame"
    assert out["result"]["media_id"] == "cam0-m0"
    assert out["result"]["pts_sec"] == pytest.approx(12.0)
    assert out["result"]["how"] == "mapped"
    assert out["picture"]["kind"] == "frame"
    assert out["picture"]["camera_id"] == CAMERA_ID


def test_cli_prints_the_frame_as_json_and_as_text(tmp_path: Path) -> None:
    path = _synced(tmp_path)
    base = ["video", "frame", "--project", str(path), "--camera", CAMERA_ID, "--at", "20"]
    as_json = runner.invoke(app, [*base, "--json"])
    assert as_json.exit_code == 0
    assert json.loads(as_json.stdout)["result"]["pts_sec"] == pytest.approx(12.0)
    text = runner.invoke(app, base)
    assert text.exit_code == 0
    assert "frame" in text.stdout
    assert f"picture: frame {CAMERA_ID}" in text.stdout


def test_an_unsynced_camera_answers_with_a_hole_and_no_picture(tmp_path: Path) -> None:
    out = json.loads(camera_frame_tool(str(_unsynced(tmp_path)), CAMERA_ID, 20.0))
    assert out["kind"] == "hole"
    assert out["result"]["reason"] == "unsynced"
    assert out["picture"]["kind"] == "no_camera"
    assert out["picture"]["camera_id"] is None
    result = runner.invoke(
        app,
        [
            "video",
            "frame",
            "--project",
            str(_unsynced(tmp_path)),
            "--camera",
            CAMERA_ID,
            "--at",
            "20",
        ],
    )
    assert result.exit_code == 0
    assert "picture: no_camera -" in result.stdout


def test_an_unknown_camera_is_refused_by_both_surfaces(tmp_path: Path) -> None:
    path = _synced(tmp_path)
    with pytest.raises(CodedKeyError) as raised:
        camera_frame_tool(str(path), "nope", 20.0)
    assert raised.value.code == "camera_not_found"
    result = runner.invoke(
        app, ["video", "frame", "--project", str(path), "--camera", "nope", "--at", "20"]
    )
    assert result.exit_code != 0
    assert "camera_not_found" in result.output


def test_a_project_with_no_video_is_refused_by_both_surfaces(tmp_path: Path) -> None:
    path = _saved(tmp_path, strip_video(lane_project([lane_clip("c1", 10.0, 0.0, 100.0)])))
    with pytest.raises(CodedValueError) as raised:
        camera_frame_tool(str(path), CAMERA_ID, 20.0)
    assert raised.value.code == "project_has_no_video"
    result = runner.invoke(
        app, ["video", "frame", "--project", str(path), "--camera", CAMERA_ID, "--at", "20"]
    )
    assert result.exit_code != 0
    assert "project_has_no_video" in result.output


@pytest.mark.parametrize("at_sec", [-1.0, float("nan"), float("inf")])
def test_a_bad_at_sec_is_refused_before_the_project_is_read(tmp_path: Path, at_sec: float) -> None:
    with pytest.raises(CodedValueError) as raised:
        camera_frame_tool(str(tmp_path / "missing.sharecut"), CAMERA_ID, at_sec)
    assert raised.value.code == "invalid_time"


def test_the_probe_leaves_the_project_file_untouched(tmp_path: Path) -> None:
    path = _synced(tmp_path)
    before = path.read_bytes()
    camera_frame_tool(str(path), CAMERA_ID, 20.0)
    runner.invoke(
        app, ["video", "frame", "--project", str(path), "--camera", CAMERA_ID, "--at", "20"]
    )
    assert path.read_bytes() == before


def _with_corrupt_history(tmp_path: Path) -> Path:
    path = _synced(tmp_path)
    history = path.parent / "history"
    history.mkdir(exist_ok=True)
    (history / "index.json").write_text("{garbage", encoding="utf-8")
    return path


def test_a_corrupt_history_index_is_a_coded_error_on_both_surfaces(tmp_path: Path) -> None:
    path = _with_corrupt_history(tmp_path)
    with pytest.raises(CodedError) as raised:
        camera_frame_tool(str(path), CAMERA_ID, 20.0)
    assert raised.value.code == "project_unreadable"
    result = runner.invoke(
        app, ["video", "frame", "--project", str(path), "--camera", CAMERA_ID, "--at", "20"]
    )
    assert result.exit_code == 1
    assert "project_unreadable" in result.output
    assert "Traceback" not in result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)

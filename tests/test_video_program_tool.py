from __future__ import annotations

import json
from pathlib import Path

import pytest
from tests.video_fixtures import strip_video, talk_project
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.mcp.tools.video import video_program_tool
from podcast_mcp.models import EpisodeProject, load_project, save_project
from podcast_mcp.util.coded_error import CodedValueError

runner = CliRunner()


def _saved(tmp_path: Path, project: EpisodeProject) -> Path:
    project.meta.workspace_dir = str(tmp_path.resolve())
    return save_project(project)


def _manual(tmp_path: Path) -> Path:
    project = talk_project(enabled=False)
    shots = project.timeline.program.shots
    shots[0] = shots[0].model_copy(update={"source": "pinned", "also": ["camB"]})
    return _saved(tmp_path, project)


def _cli(*args: str) -> str:
    result = runner.invoke(app, ["video", "program", *args])
    assert result.exit_code == 0, result.output
    return result.stdout


def test_mcp_show_reads_the_program_and_adds_no_history(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    entries = len(load_project(path).history.entries)

    view = json.loads(video_program_tool(str(path), "show"))

    assert view["mode"] == "manual"
    assert view["director"]["recut_window_sec"] == 12.0
    first = view["shots"][0]
    assert (first["locked_by"], first["layout"], first["also"]) == ("pin", 2, ["camB"])
    assert view["shots"][1]["locked_by"] is None
    assert view["unreviewed_ids"] == [s["id"] for s in view["shots"][1:]]
    assert view["unsynced_camera_ids"] == []
    assert view["summary"] == f"Director made {view['switch_count']} switches"
    assert len(load_project(path).history.entries) == entries


def test_mcp_mode_and_params_change_the_program(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    reply = json.loads(video_program_tool(str(path), "mode", mode="auto"))
    assert reply["changed"] is True
    assert json.loads(video_program_tool(str(path), "show"))["mode"] == "auto"

    reply = json.loads(video_program_tool(str(path), "params", director={"lead_in_sec": 0.2}))
    assert reply["changed"] is True
    assert load_project(path).timeline.program.director.lead_in_sec == 0.2


@pytest.mark.parametrize("action", ["mode", "params"])
def test_mcp_names_the_missing_argument(tmp_path: Path, action: str) -> None:
    with pytest.raises(CodedValueError) as raised:
        video_program_tool(str(_manual(tmp_path)), action)
    assert raised.value.code == "invalid_arguments"
    assert action in str(raised.value)


def test_show_refuses_a_project_with_no_video(tmp_path: Path) -> None:
    path = _saved(tmp_path, strip_video(talk_project()))
    with pytest.raises(CodedValueError) as raised:
        video_program_tool(str(path), "show")
    assert raised.value.code == "project_has_no_video"


def test_cli_show_json_equals_mcp_show(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    assert json.loads(_cli("show", "--project", str(path), "--json")) == json.loads(
        video_program_tool(str(path), "show")
    )
    assert _cli("show", "--project", str(path)).startswith("director manual · Director made ")


def test_cli_mode_and_params_print_one_line(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    line = _cli("mode", "auto", "--project", str(path))
    assert line.startswith("director auto · Director made ")
    assert line.count("\n") == 1
    again = json.loads(_cli("mode", "auto", "--project", str(path), "--json"))
    assert again["changed"] is False

    line = _cli("params", "--project", str(path), "--recut-window", "8", "--lead-in", "0.1")
    assert line.startswith("director settings · Director made ")
    director = load_project(path).timeline.program.director
    assert (director.recut_window_sec, director.lead_in_sec) == (8.0, 0.1)

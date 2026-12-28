from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest
from tests.video_fixtures import alike, strip_video, talk_project
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.mcp.tools.video import video_program_tool
from podcast_mcp.mcp.tools.video_camera import video_cameras_tool
from podcast_mcp.models import EpisodeProject, TimelineComment, load_project, save_project
from podcast_mcp.util.coded_error import CodedError, CodedValueError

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
    assert [(c["id"], c["synced"]) for c in view["cameras"]] == [("camA", True), ("camB", True)]
    assert "unsynced_camera_ids" not in view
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


def test_mcp_and_cli_say_which_camera_shows_everyone(tmp_path: Path) -> None:
    path = _manual(tmp_path)

    def wide() -> list[bool]:
        return [cam.wide for cam in load_project(path).timeline.cameras]

    assert _mcp(path, "wide", cam="camB")["changed"] is True
    assert wide() == [False, True]
    assert _cli("wide", "camB", "--off", "--project", str(path)).startswith("camB is not the wide")
    assert _cli("wide", "camA", "--project", str(path)).startswith("camA is the wide")
    assert wide() == [True, False]
    assert _mcp(path, "not_wide", cam="camA")["changed"] is True
    assert wide() == [False, False]
    with pytest.raises(CodedValueError, match="cam"):
        _mcp(path, "wide")


def test_mcp_and_cli_choose_the_track_a_camera_follows(tmp_path: Path) -> None:
    path = _manual(tmp_path)

    def follows() -> list[str]:
        return [cam.follows_track_id for cam in load_project(path).timeline.cameras]

    assert _mcp(path, "follow", cam="camB", track_id="track-0")["changed"] is True
    assert follows() == ["track-0", "track-0"]
    line = _cli("follow", "camB", "track-1", "--project", str(path))
    assert line.startswith("camB follows track-1")
    assert follows() == ["track-0", "track-1"]
    with pytest.raises(CodedValueError, match="track_id"):
        _mcp(path, "follow", cam="camB")


def test_mcp_and_cli_rename_a_camera(tmp_path: Path) -> None:
    path = _manual(tmp_path)

    def labels() -> list[str]:
        return [cam.label for cam in load_project(path).timeline.cameras]

    def rename(*args: str) -> str:
        argv = ["video", "camera", "rename", *args, "--project", str(path)]
        result = runner.invoke(app, argv)
        assert result.exit_code == 0, result.output
        return result.stdout

    def ask(**given: str) -> dict[str, Any]:
        return dict(json.loads(video_cameras_tool(str(path), "rename", **given)))

    assert ask(camera_id="camB", name="Side cam")["changed"] is True
    assert labels() == ["camA", "Side cam"]
    assert rename("camB", "Wide") == "camB is now called Wide\n"
    assert rename("camB", "Wide") == "camB is already called Wide\n"
    assert json.loads(rename("camA", "Ann", "--json"))["changed"] is True
    assert labels() == ["Ann", "Wide"]
    with pytest.raises(CodedValueError, match="name"):
        ask(camera_id="camB")


def test_mcp_and_cli_send_the_name_that_a_camera_has(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _manual(tmp_path)
    sent: list[dict[str, Any]] = []

    def submit(_path: object, _command: str, payload: dict[str, Any]) -> dict[str, Any]:
        sent.append(payload)
        return {"changed": True}

    monkeypatch.setattr("podcast_mcp.mcp.tools.video_camera.submit_host_command_result", submit)
    monkeypatch.setattr("podcast_mcp.cli.video_camera.submit_host_command_result", submit)
    video_cameras_tool(str(path), "rename", camera_id="camB", name="Side cam")
    argv = ["video", "camera", "rename", "camB", "Side cam", "--project", str(path)]
    assert runner.invoke(app, argv).exit_code == 0
    assert sent == [{"camera_id": "camB", "label": "Side cam", "instead_of": "camB"}] * 2


def _program(path: Path) -> str:
    program = load_project(path).timeline.program
    return program.model_copy(update={"shots": alike(program.shots)}).model_dump_json()


def _mcp(path: Path, action: str, **kwargs: Any) -> dict[str, Any]:
    return json.loads(video_program_tool(str(path), action, **kwargs))


def test_mcp_steers_the_picture_one_step_at_a_time(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    pinned = _mcp(path, "pin", cam="camB", start=14.0, end=16.0)
    assert pinned["changed"] is True
    shots = load_project(path).timeline.program.shots
    pin = next(s for s in shots if s.start == 14.0)
    assert (pin.cam, pin.source, pin.end) == ("camB", "pinned", 16.0)

    angled = _mcp(path, "angle", shot_ids=["shot-0001"], cam="camB", also=["camA"])
    assert angled["changed"] is True
    reviewed = _mcp(path, "review", shot_ids=["shot-0003"])
    assert reviewed["changed"] is True
    unpinned = _mcp(path, "unpin", shot_ids=[pin.id, "shot-0001"])
    assert unpinned["still_locked"] == []
    final = load_project(path).timeline.program.shots
    assert [s.id for s in final if s.source == "pinned"] == []
    assert [s.id for s in final if s.reviewed] == ["shot-0003"]


@pytest.mark.parametrize(
    ("action", "kwargs", "needs"),
    [
        ("pin", {"cam": "camB"}, "needs start"),
        ("angle", {"shot_ids": ["shot-0001"]}, "cam"),
        ("angle", {"cam": "camA"}, "shot_ids"),
        ("angle", {"shot_ids": ["a", "b"], "cam": "camA"}, "one shot"),
    ],
)
def test_mcp_names_the_missing_steering_argument(
    tmp_path: Path, action: str, kwargs: dict[str, Any], needs: str
) -> None:
    with pytest.raises(CodedValueError) as raised:
        video_program_tool(str(_manual(tmp_path)), action, **kwargs)
    assert raised.value.code == "invalid_arguments"
    assert needs in str(raised.value)


def test_mcp_and_cli_pin_without_an_end_runs_to_the_next_cut(tmp_path: Path) -> None:
    by_tool = _manual(tmp_path / "tool")
    by_cli = _manual(tmp_path / "cli")
    reply = _mcp(by_tool, "pin", cam="camB", start=14.0)
    _cli("pin", "camB", "--project", str(by_cli), "--start", "14")
    assert _program(by_tool) == _program(by_cli)
    pin = next(s for s in load_project(by_tool).timeline.program.shots if s.id == reply["shot_id"])
    assert (pin.start, pin.end, pin.source) == (14.0, 18.0, "pinned")


def test_mcp_unpin_needs_ids_or_a_range(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    with pytest.raises(CodedError) as raised:
        video_program_tool(str(path), "unpin")
    assert raised.value.code == "invalid_payload"
    assert _mcp(path, "unpin", start=100.0, end=101.0)["changed"] is False


def test_mcp_and_cli_steer_to_the_same_program(tmp_path: Path) -> None:
    by_tool = _manual(tmp_path / "tool")
    by_cli = _manual(tmp_path / "cli")
    _mcp(by_tool, "pin", cam="camB", start=14.0, end=16.0, also=["camA"])
    _mcp(by_tool, "angle", shot_ids=["shot-0001"], cam="camB")
    _mcp(by_tool, "review", shot_ids=["shot-0003"])
    _mcp(by_tool, "review")
    _mcp(by_tool, "unpin", start=0.0, end=7.0)

    _cli("pin", "camB", "--project", str(by_cli), "--start", "14", "--end", "16", "--also", "camA")
    _cli("angle", "shot-0001", "camB", "--project", str(by_cli))
    _cli("review", "--project", str(by_cli), "--shot", "shot-0003")
    _cli("review", "--project", str(by_cli))
    _cli("unpin", "--project", str(by_cli), "--start", "0", "--end", "7")

    assert _program(by_tool) == _program(by_cli)
    shots = load_project(by_cli).timeline.program.shots
    assert not any(s.source == "pinned" and s.start < 7.0 for s in shots)
    assert all(s.reviewed for s in shots if s.source == "auto" and s.start >= 7.0)


def test_cli_json_equals_the_mcp_reply_and_lines_are_one_line(tmp_path: Path) -> None:
    by_tool = _manual(tmp_path / "tool")
    by_cli = _manual(tmp_path / "cli")
    expected = _mcp(by_tool, "pin", cam="camB", start=14.0, end=16.0)
    got = json.loads(
        _cli("pin", "camB", "--project", str(by_cli), "--start", "14", "--end", "16", "--json")
    )
    assert set(got) == set(expected)
    assert (got["changed"], got["switch_count"]) == (expected["changed"], expected["switch_count"])

    line = _cli("angle", "shot-0001", "camB", "--project", str(by_cli))
    assert line.startswith("shot-0001 on camB · Director made ")
    assert line.count("\n") == 1


def test_cli_unpin_says_which_shots_are_still_locked(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    _mcp(path, "angle", shot_ids=["shot-0002"], cam="camA")
    project = load_project(path)
    project.review.comments.append(
        TimelineComment(
            id="c-1",
            body="note",
            author="host",
            created_at="2026-12-01T00:00:00Z",
            timeline_start=7.0,
            timeline_end=8.0,
        )
    )
    save_project(project)
    out = _cli("unpin", "--project", str(path), "--shot", "shot-0002")
    assert out.splitlines()[-1] == "still locked: shot-0002"


def test_mcp_refuses_an_unknown_action_and_reviews_nothing(tmp_path: Path) -> None:
    path = _manual(tmp_path)
    with pytest.raises(CodedValueError) as raised:
        video_program_tool(str(path), cast(Any, "bogus"))
    assert raised.value.code == "invalid_arguments"
    assert not any(s.reviewed for s in load_project(path).timeline.program.shots)

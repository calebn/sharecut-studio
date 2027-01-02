from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from actors import HOST_AGENT
from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp.server import pipeline_set_config_tool
from podcast_mcp.models import load_project, save_project
from podcast_mcp.models.actor import acting_as
from podcast_mcp.models.project_format import SUPPORTED_PROJECT_VERSION
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import HeldForHost, submit_host_command_result
from podcast_mcp.services.pipeline import PipelineService, run_defaults_for, tool_orchestration
from podcast_mcp.services.pipeline import config as config_mod
from podcast_mcp.services.pipeline.agent_runs import plan_agent_run, rebuild_config

STEP = "extract_room_tone_beds"


@pytest.fixture
def episode(minimal_project: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(config_mod, "_STORE", config_mod.PipelineConfigStore())
    return minimal_project


def restart(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config_mod, "_STORE", config_mod.PipelineConfigStore())


def studio() -> TestClient:
    return TestClient(create_app(), client=("127.0.0.1", 50000))


def studio_config(path: Path) -> dict:
    reply = studio().get("/api/pipeline/config", params={"path": str(path)})
    assert reply.status_code == 200, reply.text
    return reply.json()


def switch_in_studio(path: Path, on: bool) -> None:
    current = studio_config(path)
    config = current["config"]
    config["room_tone"]["extract_bed"] = on
    steps = [s for s in current["enabled_steps"] if s != STEP] + ([STEP] if on else [])
    reply = studio().put(
        "/api/pipeline/config",
        json={"path": str(path), "config": config, "enabled_steps": steps},
    )
    assert reply.status_code == 200, reply.text


def extracts(path: Path) -> bool:
    return run_defaults_for(path)["room_tone"]["extract_bed"]


def test_switch_off_in_studio_survives_a_restart(
    episode: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch_in_studio(episode, False)
    restart(monkeypatch)
    after = studio_config(episode)
    assert after["config"]["room_tone"]["extract_bed"] is False
    assert STEP not in after["enabled_steps"]
    assert extracts(episode) is False


def test_switch_off_over_mcp_survives_a_restart(
    episode: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipeline_set_config_tool(str(episode), config={"room_tone": {"extract_bed": False}})
    restart(monkeypatch)
    assert extracts(episode) is False


def test_cli_saves_the_switch_for_later_runs(
    episode: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = CliRunner().invoke(
        cli_app,
        ["episode", "set-room-tone-extract", "--project", str(episode), "--mode", "off"],
        env={"PODCAST_ACTOR": "host"},
    )
    assert result.exit_code == 0, result.output
    restart(monkeypatch)
    assert extracts(episode) is False


def test_a_run_given_other_settings_keeps_the_saved_switch(
    episode: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    switch_in_studio(episode, False)
    restart(monkeypatch)
    seen: list[bool] = []
    monkeypatch.setattr(
        PipelineService,
        "_run_effective",
        lambda self, *, defaults, **_: seen.append(defaults["room_tone"]["extract_bed"]),
    )
    service = PipelineService(ProjectWorkspace.open(episode))
    service.run()
    service.run(config={"focus": {"enabled": True}})
    service.run(config={"room_tone": {"extract_bed": True}})
    assert seen == [False, False, True]
    assert extracts(episode) is False


def test_an_untouched_switch_saved_from_studio_leaves_no_field_in_the_project(
    episode: Path,
) -> None:
    current = studio_config(episode)
    reply = studio().put(
        "/api/pipeline/config",
        json={
            "path": str(episode),
            "config": current["config"],
            "enabled_steps": current["enabled_steps"],
        },
    )
    assert reply.status_code == 200, reply.text
    assert "room_tone_extract_bed" not in json.loads(episode.read_text())["meta"]


@pytest.mark.parametrize("on", [False, True])
def test_a_choice_matching_this_computers_default_is_saved(
    episode: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, on: bool
) -> None:
    own = tmp_path / "own-defaults.yaml"
    own.write_text(f"room_tone:\n  extract_bed: {str(on).lower()}\n")
    with monkeypatch.context() as computer:
        computer.setenv("PODCAST_MCP_PIPELINE_DEFAULTS", str(own))
        submit_host_command_result(episode, "SetRoomToneExtract", {"enabled": on})
    restart(monkeypatch)
    assert saved(episode) is on
    assert extracts(episode) is on


def saved(path: Path) -> object:
    return json.loads(path.read_text())["meta"].get("room_tone_extract_bed")


def set_agent_review(path: Path, mode: str) -> None:
    project = load_project(path)
    project.meta.agent_review = mode
    save_project(project)


def agent_switches_off(path: Path) -> None:
    with acting_as(HOST_AGENT), pytest.raises(HeldForHost):
        pipeline_set_config_tool(str(path), config={"room_tone": {"extract_bed": False}})


@pytest.mark.parametrize("mode", ["required", "off"])
def test_an_assistant_change_waits_for_the_host_at_either_review_setting(
    episode: Path, mode: str
) -> None:
    set_agent_review(episode, mode)
    agent_switches_off(episode)
    assert extracts(episode) is False
    assert saved(episode) is None
    current = studio_config(episode)
    reply = studio().put(
        "/api/pipeline/config", json={"path": str(episode), "config": current["config"]}
    )
    assert reply.status_code == 200, reply.text
    assert saved(episode) is None


def test_the_host_approving_an_assistant_change_saves_it(episode: Path) -> None:
    agent_switches_off(episode)
    held = ProjectWorkspace.open(episode).project.edit_decisions
    submit_host_command_result(episode, "ApproveEdits", {"ids": [held[0].id]})
    assert saved(episode) is False


def test_studio_reset_returns_to_the_shipped_default(episode: Path) -> None:
    switch_in_studio(episode, False)
    reply = studio().put("/api/pipeline/config", json={"path": str(episode), "reset": True})
    assert reply.status_code == 200, reply.text
    assert reply.json()["config"]["room_tone"]["extract_bed"] is True
    assert saved(episode) is None


def test_a_change_from_the_cli_reaches_an_open_studio(episode: Path) -> None:
    switch_in_studio(episode, False)
    submit_host_command_result(episode, "SetRoomToneExtract", {"enabled": True})
    assert studio_config(episode)["config"]["room_tone"]["extract_bed"] is True


def test_a_failed_save_leaves_the_switch_to_be_saved_again(
    episode: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args: object) -> None:
        raise ValueError("busy")

    with monkeypatch.context() as broken:
        broken.setattr(tool_orchestration, "_save_room_tone_switch", fail)
        with pytest.raises(AssertionError):
            switch_in_studio(episode, False)
    assert extracts(episode) is True
    switch_in_studio(episode, False)
    assert saved(episode) is False


def test_a_held_run_keeps_the_saved_switch(episode: Path) -> None:
    switch_in_studio(episode, False)
    planned = plan_agent_run(
        run_defaults_for(episode),
        from_step=STEP,
        only_step=STEP,
        skip_steps=None,
    )
    assert rebuild_config(planned["settings"])["room_tone"]["extract_bed"] is False


def test_undo_does_not_move_the_switch(episode: Path) -> None:
    submit_host_command_result(episode, "RenameProject", {"name": "other"})
    switch_in_studio(episode, False)
    result = CliRunner().invoke(cli_app, ["undo", "--project", str(episode)])
    assert result.exit_code == 0, result.output
    assert load_project(episode).meta.name != "other"
    assert saved(episode) is False


def test_the_cli_shows_the_saved_switch(episode: Path) -> None:
    switch_in_studio(episode, False)
    result = CliRunner().invoke(
        cli_app, ["pipeline", "config", "--project", str(episode), "--json"]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["config"]["room_tone"]["extract_bed"] is False


def test_a_project_from_the_previous_format_opens_and_extracts(episode: Path) -> None:
    document = json.loads(episode.read_text())
    document["version"] = "2.41"
    episode.write_text(json.dumps(document))
    project = load_project(episode)
    assert project.version == SUPPORTED_PROJECT_VERSION == "2.45"
    assert project.meta.room_tone_extract_bed is None
    assert extracts(episode) is True

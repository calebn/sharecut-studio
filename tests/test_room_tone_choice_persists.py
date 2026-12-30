from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp.server import pipeline_set_config_tool
from podcast_mcp.models import load_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.pipeline import PipelineService, run_defaults_for
from podcast_mcp.services.pipeline import config as config_mod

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
    monkeypatch.setenv("PODCAST_ACTOR", "host")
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


def test_switching_back_on_leaves_no_field_in_the_project(episode: Path) -> None:
    switch_in_studio(episode, False)
    assert load_project(episode).meta.model_dump()["room_tone_extract_bed"] is False
    switch_in_studio(episode, True)
    assert "room_tone_extract_bed" not in json.loads(episode.read_text())["meta"]

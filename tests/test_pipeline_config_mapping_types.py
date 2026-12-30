from __future__ import annotations

import copy
from pathlib import Path

import pytest
from typer.testing import CliRunner

from podcast_mcp.cli.pipeline import _overrides
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.services.jobs import JobManager
from podcast_mcp.services.jobs.setup_runs import SetupRun, SetupRunQueue
from podcast_mcp.services.pipeline import config as pc
from podcast_mcp.services.pipeline.settings_text import parse_config_assignments

runner = CliRunner()


def _project(tmp_path: Path) -> Path:
    proj = tmp_path / "ep.project.json"
    proj.write_text("{}", encoding="utf-8")
    return proj


def test_pipeline_config_functions_return_plain_dicts(tmp_path: Path) -> None:
    proj = _project(tmp_path)
    assert type(pc.merge_pipeline_config({})) is dict
    assert type(pc.run_defaults_for(proj)) is dict
    assert type(parse_config_assignments(["focus.enabled=true"])) is dict
    assert type(pc.whitelist_overrides({"focus": {"enabled": True}})) is dict
    assert type(pc.whitelist_overrides(None)) is dict
    assert type(pc.transcribe_run_config({}, force=True)) is dict
    assert type(pc.transcribe_run_config({}, force=False, retime_words=True)) is dict
    assert type(_overrides(["focus.enabled=true"])) is dict


def test_transcribe_run_config_passes_the_config_through_untouched() -> None:
    cfg = {"transcribe": {"model": "small.en"}}
    snapshot = copy.deepcopy(cfg)
    assert pc.transcribe_run_config(cfg, force=False) is cfg
    assert pc.transcribe_run_config(None, force=False) is None
    forced = pc.transcribe_run_config(cfg, force=True)
    retimed = pc.transcribe_run_config(cfg, force=False, retime_words=True)
    assert forced is not cfg
    assert retimed is not cfg
    assert cfg == snapshot


def test_merge_leaves_base_and_overrides_unchanged() -> None:
    base = load_defaults()
    overrides = {"transcribe": {"model": "small.en"}}
    base_snapshot = copy.deepcopy(base)
    overrides_snapshot = copy.deepcopy(overrides)
    merged = pc.merge_pipeline_config(overrides, base=base)
    assert base == base_snapshot
    assert overrides == overrides_snapshot
    assert merged["transcribe"]["model"] == "small.en"
    assert merged["transcribe"] is not base["transcribe"]
    assert merged["transcribe"] is not overrides["transcribe"]
    assert all(merged[key] is not base[key] for key in base if isinstance(base[key], dict))


def test_run_defaults_are_independent_of_the_staged_config(tmp_path: Path) -> None:
    proj = _project(tmp_path)
    store = pc.config_store()
    store.put(proj, reset=True)
    store.put(proj, config={"transcribe": {"model": "small.en"}})
    staged = store.peek(proj).config
    snapshot = copy.deepcopy(staged)
    result = pc.run_defaults_for(proj)
    result["transcribe"]["model"] = "x"
    assert store.peek(proj).config == snapshot
    assert result is not staged


def test_run_defaults_are_fresh_on_each_call_when_nothing_is_staged(tmp_path: Path) -> None:
    proj = _project(tmp_path)
    first = pc.run_defaults_for(proj)
    second = pc.run_defaults_for(proj)
    assert first == second
    assert first is not second
    assert first["transcribe"] is not second["transcribe"]


def test_staged_config_is_the_live_working_set_config(tmp_path: Path) -> None:
    proj = _project(tmp_path)
    store = pc.config_store()
    assert pc._staged_config(proj) is None
    store.get(proj)
    assert pc._staged_config(proj) is None
    store.put(proj, config={"transcribe": {"model": "small.en"}})
    assert pc._staged_config(proj) is store.peek(proj).config


def test_setup_run_model_resolution_still_leaves_the_entry_config_untouched(tmp_path: Path) -> None:
    entry = SetupRun(
        path=_project(tmp_path),
        created_at="t",
        config={"transcribe": {"model": "base.en"}},
        skip_steps=None,
        unattended=False,
    )
    snapshot = copy.deepcopy(entry.config)
    queue = SetupRunQueue(JobManager(), tmp_path / "setup-runs.json")
    resolved = queue._resolve_model(entry, "small.en")
    assert resolved.config["transcribe"]["model"] == "small.en"
    assert entry.config == snapshot


@pytest.fixture
def idle_manager(monkeypatch: pytest.MonkeyPatch) -> JobManager:
    mgr = JobManager()
    monkeypatch.setattr(mgr, "_run_job", lambda job: None)
    return mgr


def test_job_manager_start_still_stores_an_independent_copy(
    idle_manager: JobManager, tmp_path: Path
) -> None:
    cfg = {"transcribe": {"model": "small.en"}}
    snapshot = copy.deepcopy(cfg)
    job = idle_manager.start(_project(tmp_path), config=cfg)
    assert job.config == cfg
    assert job.config is not cfg
    assert job.config["transcribe"] is not cfg["transcribe"]
    assert cfg == snapshot


def test_job_manager_start_keeps_none_and_empty_config_distinct(
    idle_manager: JobManager, tmp_path: Path
) -> None:
    proj = _project(tmp_path)
    assert idle_manager.start(proj, config=None).config is None
    idle_manager._catalog._job = None
    empty = idle_manager.start(proj, config={}).config
    assert empty == {}
    assert empty is not None
    assert type(empty) is dict

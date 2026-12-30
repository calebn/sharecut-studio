"""The shipped default YAMLs resolve from a checkout and are mapped into the wheel (#1879)."""

from __future__ import annotations

import tomllib
from pathlib import Path

from podcast_mcp.config import defaults as config
from podcast_mcp.project.transcript_context import _GLOBAL_DEFAULTS_PATH

ROOT = Path(__file__).resolve().parents[1]


def test_a_checkout_reads_the_repo_defaults() -> None:
    assert config.defaults_dir() == ROOT / ".agents" / "defaults"
    assert (config.defaults_dir() / "pipeline.yaml").is_file()
    assert config.defaults_dir() / "transcript_glossary.yaml" == _GLOBAL_DEFAULTS_PATH
    assert _GLOBAL_DEFAULTS_PATH.is_file()


def test_the_packaged_directory_wins_when_it_exists(monkeypatch) -> None:
    packaged = Path(config.__file__).resolve().parents[1] / "defaults"
    real_is_dir = Path.is_dir
    monkeypatch.setattr(
        Path, "is_dir", lambda self: True if self == packaged else real_is_dir(self)
    )
    assert config.defaults_dir() == packaged


def test_the_wheel_maps_the_defaults_next_to_the_code() -> None:
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    mapping = pyproject["tool"]["hatch"]["build"]["targets"]["wheel"]["force-include"]
    assert mapping[".agents/defaults"] == "podcast_mcp/defaults"


def test_load_defaults_memoizes_in_frozen_state_and_run_defaults_stays_fresh(
    tmp_path: Path, monkeypatch
) -> None:
    from podcast_mcp.engines.models import whisper as whisper_mod
    from podcast_mcp.services.pipeline.config import config_store, run_defaults_for
    from podcast_mcp.util.batch_scope import frozen_state

    monkeypatch.setenv("PODCAST_MCP_CACHE", str(tmp_path / "cache"))
    calls = 0
    real_apply = whisper_mod.apply_whisper_model_to_defaults

    def counted_apply(data: dict) -> dict:
        nonlocal calls
        calls += 1
        return real_apply(data)

    monkeypatch.setattr(whisper_mod, "apply_whisper_model_to_defaults", counted_apply)

    with frozen_state():
        d1 = config.load_defaults()
        d1["transcribe"]["model"] = "mutated"
        d2 = config.load_defaults()
        assert d2["transcribe"]["model"] != "mutated"
    assert calls == 1

    proj = tmp_path / "ep" / "episode.sharecut"
    proj.parent.mkdir(parents=True)
    with frozen_state():
        assert (
            run_defaults_for(proj)["master"]["integrated_lufs"]
            == config.load_defaults()["master"]["integrated_lufs"]
        )
        config_store().put(proj, config={"master": {"integrated_lufs": -14.0}})
        assert run_defaults_for(proj)["master"]["integrated_lufs"] == -14.0
    config_store().forget(proj)

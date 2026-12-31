from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from podcast_mcp.config.defaults import load_defaults, repo_root
from podcast_mcp.effects.presets import (
    _BUILTIN_PRESETS,
    add_effect,
    apply_preset_to_chain,
    get_preset,
    list_presets,
    list_track_effects,
    remove_effect,
    resolve_presets,
)
from podcast_mcp.engines.ffmpeg.render_filters import track_filter_af
from podcast_mcp.models import EpisodeProject, ProcessingChain, ProcessingEffect
from podcast_mcp.util.coded_error import CodedValueError


def test_list_and_apply_preset() -> None:
    names = list_presets(defaults=load_defaults())
    assert "noise_reduction" in names
    assert "noise_reduction_rnnoise" in names
    effects = get_preset("deess", defaults=load_defaults())
    assert effects[0]["effect"] == "deesser"
    rnnoise = get_preset("noise_reduction_rnnoise", defaults=load_defaults())
    assert rnnoise[0]["effect"] == "arnndn"
    # Removed preset: gone from builtins, and repo YAMLs cannot redefine it.
    assert "deess_legacy_notch" not in names
    with pytest.raises(ValueError, match="unknown effect preset"):
        get_preset("deess_legacy_notch", defaults=load_defaults())

    p = EpisodeProject.create("fx", "/tmp")
    p.timeline.tracks = []
    chain = apply_preset_to_chain(p, "host", "gate", defaults=load_defaults())
    assert any(e.effect == "agate" for e in chain.effects)


def test_set_effect_bypass_and_list() -> None:
    from podcast_mcp.effects.presets import (
        add_effect,
        list_track_effects,
        set_effect_bypass,
    )

    p = EpisodeProject.create("fx_bypass", "/tmp")
    add_effect(p, "host", "highpass", {"frequency": 80})
    add_effect(p, "host", "agate", {"threshold_db": -30})
    listed = list_track_effects(p, "host")
    assert len(listed) == 2
    assert listed[0]["bypass"] is False

    out = set_effect_bypass(p, "host", 1, True)
    assert out.bypass is True
    assert out.effect == "agate"
    assert len(out.effects) == 2
    assert list_track_effects(p, "host")[1]["bypass"] is True
    assert list_track_effects(p, "host")[0]["bypass"] is False

    try:
        set_effect_bypass(p, "host", 9, True)
    except ValueError as exc:
        assert "out of range" in str(exc)
    else:
        raise AssertionError("expected ValueError")

    try:
        set_effect_bypass(p, "missing", 0, True)
    except ValueError as exc:
        assert "out of range" in str(exc)
    else:
        raise AssertionError("expected ValueError")


def test_unsupported_effects_are_refused_before_creating_a_chain() -> None:
    from podcast_mcp.effects.presets import add_effect, apply_specs_to_chain

    project = EpisodeProject.create("unsupported_fx", "/tmp")
    with pytest.raises(ValueError, match=r"supported effects:.*highpass"):
        add_effect(project, "host", "volume")
    with pytest.raises(ValueError, match="unsupported effect 'volume'"):
        apply_specs_to_chain(
            project,
            "host",
            [
                {"effect": "highpass", "params": {}},
                {"effect": "volume", "params": {}},
            ],
        )
    assert project.processing_chains == []


def test_legacy_effect_list_warns_and_presets_share_renderer_capabilities() -> None:
    from podcast_mcp.effects.presets import list_track_effects
    from podcast_mcp.engines.effect_filters import supported_effect_names
    from podcast_mcp.models import ProcessingChain, ProcessingEffect

    project = EpisodeProject.create("legacy_fx", "/tmp")
    project.processing_chains.append(
        ProcessingChain(
            track_id="host",
            effects=[ProcessingEffect(effect="volume", params={})],
        )
    )
    row = list_track_effects(project, "host")[0]
    assert row["supported"] is False
    assert "will not be rendered" in row["warning"]
    assert "remove it" in row["warning"].lower()
    assert supported_effect_names() == (
        "acompressor",
        "afftdn",
        "agate",
        "arnndn",
        "bandreject",
        "deesser",
        "equalizer",
        "highpass",
        "loudnorm",
    )


_YAML_SCAN_ROOTS = (".agents", "config", "deploy", "tests/fixtures")
_PIPELINE_DEFAULTS_YAMLS = frozenset(
    {
        ".agents/defaults/pipeline.yaml",
        "tests/fixtures/e2e_pipeline.yaml",
        "tests/fixtures/synthetic_bleed_e2e_pipeline.yaml",
    }
)
_UNRELATED_EFFECTS_YAMLS: frozenset[str] = frozenset()


def _repo_yaml_paths() -> list[Path]:
    """Every git-tracked YAML under the roots where pipeline defaults can live (recursive).

    Uses ``git ls-files`` so untracked or gitignored local files (for example a
    developer's ``config/relay.yaml``) never change the result. Falls back to
    ``rglob`` on disk only when git is unavailable.
    """
    root = repo_root()
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z", "--", *_YAML_SCAN_ROOTS],
            capture_output=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        found: set[Path] = set()
        for rel in _YAML_SCAN_ROOTS:
            base = root / rel
            if base.is_dir():
                for pattern in ("*.yaml", "*.yml"):
                    found.update(base.rglob(pattern))
        return sorted(found)
    paths = (
        root / os.fsdecode(raw) for raw in out.split(b"\0") if raw.endswith((b".yaml", b".yml"))
    )
    return sorted(p for p in paths if p.is_file())


def test_repo_yaml_scan_includes_known_pipeline_defaults() -> None:
    rel = {p.relative_to(repo_root()).as_posix() for p in _repo_yaml_paths()}
    assert rel >= _PIPELINE_DEFAULTS_YAMLS


def _pipeline_effects_overlay(rel: str, data: object) -> dict | None:
    if rel not in _PIPELINE_DEFAULTS_YAMLS:
        assert (
            rel in _UNRELATED_EFFECTS_YAMLS or not isinstance(data, dict) or "effects" not in data
        ), (
            f"{rel}: unclassified YAML with top-level effects:; classify it as "
            "pipeline defaults or unrelated effects YAML"
        )
        return None
    assert isinstance(data, dict) and "effects" in data, (
        f"{rel}: allowlisted pipeline defaults must contain an effects: mapping"
    )
    overlay = data["effects"]
    assert isinstance(overlay, dict), f"{rel}: effects: must be a mapping"
    return overlay


def test_pipeline_effects_overlay_requires_classification(monkeypatch) -> None:
    with pytest.raises(AssertionError, match="unclassified YAML"):
        _pipeline_effects_overlay("config/unrelated.yaml", {"effects": {"gate": []}})
    assert _pipeline_effects_overlay("config/unrelated.yaml", {"services": {}}) is None
    monkeypatch.setattr(
        sys.modules[__name__],
        "_UNRELATED_EFFECTS_YAMLS",
        frozenset({"config/unrelated.yaml"}),
    )
    assert _pipeline_effects_overlay("config/unrelated.yaml", {"effects": {"gate": []}}) is None


def test_pipeline_effects_overlay_guards_allowlisted_files() -> None:
    rel = ".agents/defaults/pipeline.yaml"
    assert _pipeline_effects_overlay(rel, {"effects": {}}) == {}
    with pytest.raises(AssertionError, match="must contain an effects: mapping"):
        _pipeline_effects_overlay(rel, {"render": {}})
    with pytest.raises(AssertionError, match="effects: must be a mapping"):
        _pipeline_effects_overlay(rel, {"effects": []})


@pytest.mark.parametrize(
    "path",
    _repo_yaml_paths(),
    ids=lambda p: p.relative_to(repo_root()).as_posix(),
)
def test_repo_pipeline_yamls_do_not_redefine_builtin_presets(path: Path) -> None:
    data = yaml.safe_load(path.read_text())
    overlay = _pipeline_effects_overlay(path.relative_to(repo_root()).as_posix(), data)
    if overlay is None:
        return  # scanned YAML classified as unrelated to pipeline defaults
    collisions = set(overlay) & set(_BUILTIN_PRESETS)
    assert not collisions, (
        f"{path}: effects: redefines builtin preset name(s) {sorted(collisions)}; "
        "builtins are defined once in effects/presets.py and repo YAMLs may only "
        "add new preset names, not override builtins"
    )


def test_defaults_overlay_overrides_and_extends_by_name(tmp_path, monkeypatch) -> None:
    custom = tmp_path / "custom_pipeline.yaml"
    custom.write_text(
        yaml.safe_dump(
            {
                "effects": {
                    "deess": [{"effect": "bandreject", "params": {"f": 6500, "w": 3000}}],
                    "my_chain": [{"effect": "highpass", "params": {"frequency": 100}}],
                }
            }
        )
    )
    monkeypatch.setenv("PODCAST_MCP_PIPELINE_DEFAULTS", str(custom))

    names = list_presets(defaults=load_defaults())
    assert "my_chain" in names
    for builtin_name in _BUILTIN_PRESETS:
        assert builtin_name in names

    assert get_preset("deess", defaults=load_defaults())[0]["effect"] == "bandreject"
    assert get_preset("my_chain", defaults=load_defaults())[0]["params"] == {"frequency": 100}
    assert get_preset("gate", defaults=load_defaults()) == _BUILTIN_PRESETS["gate"]


def test_get_preset_returns_independent_copy() -> None:
    preset = get_preset("gate", defaults=load_defaults())
    preset[0]["params"]["threshold_db"] = 0
    assert _BUILTIN_PRESETS["gate"][0]["params"]["threshold_db"] == -30
    assert get_preset("gate", defaults=load_defaults())[0]["params"]["threshold_db"] == -30


def test_resolve_presets_ignores_malformed_overlay() -> None:
    assert resolve_presets({"effects": ["x"]}) == _BUILTIN_PRESETS
    assert resolve_presets({}) == _BUILTIN_PRESETS


def test_gui_effect_params_fixture_matches_builtin_presets() -> None:
    """gui/web effectParams.test.ts formats every builtin preset from this fixture."""
    fixture = repo_root() / "gui/web/src/utils/builtinEffectPresets.fixture.json"
    assert json.loads(fixture.read_text(encoding="utf-8")) == _BUILTIN_PRESETS


def test_removing_an_effect_that_is_not_there_changes_nothing(tmp_path) -> None:
    project = EpisodeProject.create("t", str(tmp_path))
    before = project.model_dump(mode="json")
    assert remove_effect(project, "host", "agate") == []
    assert project.model_dump(mode="json") == before


def test_a_saved_value_that_stops_the_mix_names_its_track(tmp_path) -> None:
    project = EpisodeProject.create("t", str(tmp_path))
    chain = ProcessingChain(
        track_id="guest",
        effects=[ProcessingEffect(effect="acompressor", params={"makeup_db": 40})],
    )
    project.processing_chains = [chain]
    [row] = list_track_effects(project, "guest")
    assert row["supported"]
    assert row["warning"] == (
        "The mix can't be made with this effect: invalid acompressor parameter 'makeup_db': "
        "must be between 0 and 36. Turn it off or remove it."
    )
    with pytest.raises(CodedValueError, match="on track guest: turn it off or remove it"):
        track_filter_af(chain)
    chain.effects[0].bypass = True
    assert track_filter_af(chain) == "anull"


def test_a_noise_model_that_is_not_there_is_refused(tmp_path) -> None:
    project = EpisodeProject.create("t", str(tmp_path))
    gone = tmp_path / "voice.rnnn"
    not_a_model = "must be the path of an RNNoise model"
    with pytest.raises(CodedValueError, match=not_a_model) as missing:
        add_effect(project, "host", "arnndn", {"model": str(gone)})
    voice = {"effects": {"mine": [{"effect": "arnndn", "params": {"model": str(gone)}}]}}
    with pytest.raises(CodedValueError, match=not_a_model):
        apply_preset_to_chain(project, "host", "mine", defaults={**load_defaults(), **voice})
    with pytest.raises(CodedValueError, match=not_a_model):
        add_effect(project, "host", "arnndn", {"model": "m" * 5000})
    assert list_track_effects(project, "host") == []
    # What a path outside the project holds, or whether it's there, is not for the asker to know.
    for content in (b"root:x:0:0", b"", b"\xff\xfe", b"rnnoise-nu model file version 10\n"):
        gone.write_bytes(content)
        with pytest.raises(CodedValueError) as wrong:
            add_effect(project, "host", "arnndn", {"model": str(gone)})
        assert str(wrong.value) == str(missing.value)
        assert "voice.rnnn" not in str(wrong.value)
    with pytest.raises(CodedValueError, match=not_a_model):
        add_effect(project, "host", "arnndn", {"model": str(tmp_path)})
    with pytest.raises(CodedValueError, match=not_a_model):
        add_effect(project, "host", "arnndn", {"model": "sha256_voice"})
    gone.write_text("rnnoise-nu model file version 1\n42 24 0\n")
    chain = add_effect(project, "host", "arnndn", {"model": str(gone)})
    gone.write_text("something else")
    with pytest.raises(CodedValueError, match=not_a_model):
        track_filter_af(chain)
    gone.unlink()
    with pytest.raises(CodedValueError, match=not_a_model):
        track_filter_af(chain)

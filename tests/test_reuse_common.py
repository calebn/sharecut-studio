from __future__ import annotations

import math
from pathlib import Path
from typing import Any

import pytest

from podcast_mcp.edits import gate_fill_reuse, precorrect_reuse, reconcile_reuse, reuse_common
from podcast_mcp.models import EpisodeProject, ProjectMeta

MOVED = (
    "sidecar_parent_has_symlink",
    "has_workspace_symlink",
    "resolve_regular_entry",
    "resolve_regular_file",
    "resolve_regular_dir",
    "json_safe_value",
    "json_safe_mapping",
    "UnserializableConfigError",
    "decoder_id",
)


@pytest.fixture
def project(tmp_path: Path) -> EpisodeProject:
    ws = tmp_path / "ws"
    (ws / "raw").mkdir(parents=True)
    (ws / "raw" / "host.wav").write_bytes(b"x")
    return EpisodeProject(meta=ProjectMeta(name="reuse-common", workspace_dir=str(ws)))


def test_relative_symlink_segment_is_flagged(project: EpisodeProject) -> None:
    ws = project.workspace_path()
    (ws / "link").symlink_to(ws / "raw")
    assert reuse_common.has_workspace_symlink(project, "link/host.wav")
    assert not reuse_common.has_workspace_symlink(project, "raw/host.wav")


def test_absolute_path_outside_workspace_is_flagged(
    project: EpisodeProject, tmp_path: Path
) -> None:
    outside = tmp_path / "outside.wav"
    outside.write_bytes(b"x")
    assert reuse_common.has_workspace_symlink(project, outside)
    assert not reuse_common.has_workspace_symlink(project, project.workspace_path() / "raw")


def test_parent_escape_is_flagged_and_benign_dotdot_is_not(project: EpisodeProject) -> None:
    ws = project.workspace_path()
    (ws / "raw" / "sub").mkdir()
    assert reuse_common.has_workspace_symlink(project, "../outside.wav")
    assert reuse_common.has_workspace_symlink(project, "raw/../../outside.wav")
    assert not reuse_common.has_workspace_symlink(project, "raw/sub/../host.wav")


def test_resolve_regular_file_cases(project: EpisodeProject) -> None:
    ws = project.workspace_path()
    (ws / "raw" / "link.wav").symlink_to(ws / "raw" / "host.wav")
    assert reuse_common.resolve_regular_file(project, "raw/host.wav") == ws / "raw" / "host.wav"
    assert reuse_common.resolve_regular_file(project, "raw/link.wav") is None
    assert reuse_common.resolve_regular_file(project, "raw") is None
    assert reuse_common.resolve_regular_file(project, "raw/missing.wav") is None
    assert reuse_common.resolve_regular_file(project, "") is None


def test_resolve_regular_dir_accepts_only_directories(project: EpisodeProject) -> None:
    ws = project.workspace_path()
    assert reuse_common.resolve_regular_dir(project, "raw") == ws / "raw"
    assert reuse_common.resolve_regular_dir(project, "raw/host.wav") is None


def test_sidecar_parent_symlink(project: EpisodeProject) -> None:
    ws = project.workspace_path()
    real = ws / "real"
    real.mkdir()
    (ws / "linked").symlink_to(real)
    assert not reuse_common.sidecar_parent_has_symlink(project, ws / "raw" / "reuse.json")
    assert reuse_common.sidecar_parent_has_symlink(project, ws / "linked" / "reuse.json")


@pytest.mark.parametrize("bad", [math.nan, math.inf, object(), {"k": {1, 2}}])
def test_json_safe_value_rejects_unserializable(bad: Any) -> None:
    with pytest.raises(reuse_common.UnserializableConfigError):
        reuse_common.json_safe_value(bad)


def test_json_safe_mapping_skips_private_keys_and_normalizes() -> None:
    raw = {"a": (1, 2.5, None), "_private": object(), "nested": {"b": True, "_x": math.nan}}
    assert reuse_common.json_safe_mapping(raw) == {
        "a": [1, 2.5, None],
        "nested": {"b": True},
    }
    assert reuse_common.json_safe_mapping(None) == {}
    with pytest.raises(reuse_common.UnserializableConfigError):
        reuse_common.json_safe_mapping({1: "non-string key"})
    with pytest.raises(reuse_common.UnserializableConfigError):
        reuse_common.json_safe_mapping([1])


@pytest.mark.parametrize("module", [precorrect_reuse, reconcile_reuse])
def test_reuse_modules_do_not_redefine_moved_helpers(module: Any) -> None:
    for name in MOVED:
        assert not hasattr(module, f"_{name}")
        local = getattr(module, name, None)
        assert local is None or local is getattr(reuse_common, name)


def test_gate_fill_resolve_rejects_absolute_path_outside_workspace(
    project: EpisodeProject, tmp_path: Path
) -> None:
    outside = tmp_path / "outside.wav"
    outside.write_bytes(b"x")
    assert gate_fill_reuse._resolve_regular_file(project, str(outside)) is None
    resolved = gate_fill_reuse._resolve_regular_file(project, "raw/host.wav")
    assert resolved is not None
    assert resolved[0] == project.workspace_path() / "raw" / "host.wav"


def test_gate_fill_reuse_uses_shared_symlink_guard() -> None:
    assert not hasattr(gate_fill_reuse, "_has_workspace_symlink")
    assert gate_fill_reuse.has_workspace_symlink is reuse_common.has_workspace_symlink

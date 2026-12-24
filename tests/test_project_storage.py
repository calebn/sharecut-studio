from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from pydantic import ValidationError

from podcast_mcp.models import EpisodeProject, load_project, save_project
from podcast_mcp.models.episode import ProjectUnreadableError
from podcast_mcp.models.history import ProjectStateSnapshot
from podcast_mcp.models.storage import (
    ProjectStorage,
    ProjectStorageMode,
    StorageTarget,
    effective_mode,
    stored_mode,
)

ROOT = Path(__file__).resolve().parents[1]
PREVIOUS = ROOT / "tests/fixtures/project_compat/released/develop-2-20"
LOCAL, HYBRID, VAULT = ProjectStorageMode
HOSTED, BYO = StorageTarget


def _copy(tmp_path: Path, source: Path = PREVIOUS) -> Path:
    workspace = tmp_path / "ws"
    shutil.copytree(source, workspace)
    return workspace / "episode.sharecut"


def test_a_project_saved_by_the_previous_version_opens_as_local(tmp_path: Path) -> None:
    path = _copy(tmp_path)
    assert json.loads(path.read_text(encoding="utf-8"))["version"] == "2.20"
    project = load_project(path)
    assert project.version == "2.34"
    assert project.storage is None
    assert stored_mode(project.storage) is LOCAL
    assert effective_mode(project.storage, ceiling=VAULT) is LOCAL


def test_a_project_without_storage_saves_without_the_key(tmp_path: Path) -> None:
    path = _copy(tmp_path)
    save_project(load_project(path))
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert "storage" not in saved
    assert saved["version"] == "2.34"
    assert "storage" not in json.loads(load_project(path).model_dump_json())


def test_a_saved_storage_block_round_trips_byte_identical(tmp_path: Path) -> None:
    path = _copy(tmp_path)
    project = load_project(path)
    project.storage = ProjectStorage(mode=HYBRID, target=BYO, byo_profile="studio-bucket")
    save_project(project)
    first = path.read_bytes()
    assert json.loads(first)["storage"] == {
        "mode": "hybrid",
        "target": "byo",
        "workspace_id": None,
        "byo_profile": "studio-bucket",
    }
    reloaded = load_project(path)
    assert reloaded.storage == project.storage
    save_project(reloaded)
    assert path.read_bytes() == first


def test_a_new_project_defaults_to_local(tmp_path: Path) -> None:
    project = EpisodeProject.create("fresh", str(tmp_path))
    assert project.storage is None
    assert "storage" not in json.loads(save_project(project).read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"mode": "local", "target": "hosted"},
        {"mode": "local", "target": "byo", "byo_profile": "b"},
        {"mode": "hybrid", "target": "hosted", "workspace_id": "ws_1"},
        {"mode": "vault", "target": "hosted", "workspace_id": "ws_1"},
        {"mode": "hybrid", "target": "byo", "byo_profile": "b"},
        {"mode": "vault", "target": "byo", "byo_profile": "b"},
        {"mode": "local", "target": "hosted", "workspace_id": "ws_1"},
    ],
)
def test_every_legal_shape_is_accepted(fields: dict[str, str]) -> None:
    storage = ProjectStorage.model_validate(fields)
    assert ProjectStorage.model_validate(storage.model_dump(mode="json")) == storage


@pytest.mark.parametrize(
    "fields",
    [
        {"target": "byo", "workspace_id": "ws_1"},
        {"mode": "hybrid", "target": "hosted"},
        {"mode": "vault", "target": "hosted"},
        {"mode": "hybrid", "target": "byo"},
        {"target": "byo"},
        {"mode": "hybrid", "target": "hosted", "byo_profile": "b"},
        {"mode": "hybrid", "target": "hosted", "workspace_id": ""},
        {"mode": "hybrid", "target": "byo", "byo_profile": ""},
        {"mode": "bogus"},
        {"target": "elsewhere"},
        {"mode": "hybrid", "target": "byo", "byo_profile": "b", "access_key": "AKIA"},
        {"mode": "hybrid", "target": "byo", "byo_profile": "b", "secret": "s"},
        {"mode": "hybrid", "target": "byo", "byo_profile": "b", "credentials": {"k": "v"}},
    ],
)
def test_every_illegal_shape_is_rejected_on_set(fields: dict[str, str]) -> None:
    with pytest.raises(ValidationError):
        ProjectStorage.model_validate(fields)


def test_an_illegal_block_is_rejected_on_load_without_echoing_it(tmp_path: Path) -> None:
    path = _copy(tmp_path)
    document = json.loads(path.read_text(encoding="utf-8"))
    document["storage"] = {"mode": "hybrid", "target": "hosted", "secret_key": "hunter2"}
    path.write_text(json.dumps(document, indent=2), encoding="utf-8")
    with pytest.raises(ProjectUnreadableError) as refusal:
        load_project(path)
    assert "hunter2" not in str(refusal.value)


def test_no_credential_reaches_the_project_file_or_a_snapshot(tmp_path: Path) -> None:
    path = _copy(tmp_path)
    project = load_project(path)
    project.storage = ProjectStorage(mode=HYBRID, target=BYO, byo_profile="studio-bucket")
    save_project(project)
    saved = set(json.loads(path.read_text(encoding="utf-8"))["storage"])
    names = set(ProjectStorage.model_fields)
    assert saved <= names
    assert "storage" not in ProjectStateSnapshot.model_fields
    assert names == {"mode", "target", "workspace_id", "byo_profile"}
    for forbidden in ("secret", "key", "token", "password", "credential"):
        assert not any(forbidden in name for name in names)


@pytest.mark.parametrize(
    ("asked", "ceiling", "expected"),
    [
        (LOCAL, LOCAL, LOCAL),
        (LOCAL, VAULT, LOCAL),
        (HYBRID, LOCAL, LOCAL),
        (HYBRID, HYBRID, HYBRID),
        (HYBRID, VAULT, HYBRID),
        (VAULT, LOCAL, LOCAL),
        (VAULT, HYBRID, HYBRID),
        (VAULT, VAULT, VAULT),
    ],
)
def test_the_effective_mode_is_the_lesser_of_the_ask_and_the_ceiling(
    asked: ProjectStorageMode, ceiling: ProjectStorageMode, expected: ProjectStorageMode
) -> None:
    storage = ProjectStorage(mode=asked, target=BYO, byo_profile="b")
    assert effective_mode(storage, ceiling=ceiling) is expected
    assert storage.mode is asked


def test_the_effective_mode_of_no_block_is_local_under_any_ceiling() -> None:
    assert effective_mode(None, ceiling=VAULT) is LOCAL


def test_a_built_storage_block_is_frozen() -> None:
    storage = ProjectStorage(mode=HYBRID, target=BYO, byo_profile="b")
    with pytest.raises(ValidationError):
        storage.target = HOSTED


def test_the_effective_mode_needs_a_ceiling() -> None:
    with pytest.raises(TypeError):
        effective_mode(*[None])

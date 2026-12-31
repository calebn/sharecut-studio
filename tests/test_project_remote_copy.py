from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from podcast_mcp.models import load_project, save_project
from podcast_mcp.models.episode import ProjectUnreadableError
from podcast_mcp.models.project_format import (
    SUPPORTED_PROJECT_VERSION,
    migrate_document,
)
from podcast_mcp.models.video import MediaStorage, RemoteCopy
from podcast_mcp.project.transcript_objects import take_migrated_objects

ROOT = Path(__file__).resolve().parents[1]
RELEASED = ROOT / "tests/fixtures/project_compat/released"
DEVELOP_2_22 = RELEASED / "develop-2-22"
DEVELOP_2_20 = RELEASED / "develop-2-20"
SHA = "a" * 64
OTHER_SHA = "b" * 64
STAMP = "2026-12-19T10:00:00+00:00"


def _remote(**changes: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "profile": "studio-bucket",
        "key": "originals/abc/aaaa.wav",
        "sha256": SHA,
        "size_bytes": 1234,
        "verified_at": STAMP,
    }
    return fields | changes


def _storage(**changes: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {"mode": "copy", "sha256": SHA, "size_bytes": 1234}
    return fields | {"remote": _remote()} | changes


def _workspace(tmp_path: Path, source: Path) -> Path:
    workspace = tmp_path / "ws"
    shutil.copytree(source, workspace)
    return workspace / "episode.sharecut"


def test_a_2_22_project_reloads_and_saves_without_a_remote_record(tmp_path: Path) -> None:
    path = _workspace(tmp_path, DEVELOP_2_22)
    before = json.loads(path.read_text(encoding="utf-8"))
    assert before["version"] == "2.22"
    project = load_project(path)
    assert project.version == SUPPORTED_PROJECT_VERSION == "2.45"
    assert all(source.storage is None for source in project.sources)
    save_project(project)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["version"] == "2.45"
    assert "remote" not in path.read_text(encoding="utf-8")
    assert saved["sources"] == before["sources"]
    assert saved["timeline"] == before["timeline"]


def test_a_frozen_2_22_fixture_is_never_rewritten_by_opening_it() -> None:
    path = DEVELOP_2_22 / "episode.sharecut"
    before = path.read_bytes()
    load_project(path)
    assert path.read_bytes() == before


def test_a_2_23_file_without_a_record_round_trips_byte_identical(tmp_path: Path) -> None:
    path = _workspace(tmp_path, DEVELOP_2_22)
    save_project(load_project(path))
    first = path.read_bytes()
    save_project(load_project(path))
    assert path.read_bytes() == first


def test_a_remote_record_round_trips_byte_identical(tmp_path: Path) -> None:
    path = _workspace(tmp_path, DEVELOP_2_22)
    project = load_project(path)
    project.sources[0].storage = MediaStorage.model_validate(
        _storage(remote=_remote(released=True))
    )
    save_project(project)
    first = path.read_bytes()
    stored = json.loads(first)["sources"][0]["storage"]
    assert stored["remote"] == _remote(released=True)
    reloaded = load_project(path)
    assert reloaded.sources[0].storage == project.sources[0].storage
    save_project(reloaded)
    assert path.read_bytes() == first


def test_an_unreleased_record_leaves_released_out_of_the_file(tmp_path: Path) -> None:
    path = _workspace(tmp_path, DEVELOP_2_22)
    project = load_project(path)
    project.sources[0].storage = MediaStorage.model_validate(_storage())
    save_project(project)
    stored = json.loads(path.read_text(encoding="utf-8"))["sources"][0]["storage"]
    assert stored["remote"] == _remote()
    reloaded = load_project(path).sources[0].storage
    assert reloaded is not None
    assert reloaded.remote is not None
    assert reloaded.remote.released is False


@pytest.mark.parametrize(
    "storage",
    [
        _storage(),
        _storage(sha256=None, size_bytes=None),
        _storage(mode="clone", remote=_remote(released=True)),
        _storage(mode="reference"),
        _storage(mode="reference", sha256=None, size_bytes=None),
    ],
)
def test_every_legal_shape_is_accepted(storage: dict[str, Any]) -> None:
    assert MediaStorage.model_validate(storage).remote is not None


@pytest.mark.parametrize(
    "storage",
    [
        _storage(mode="reference", remote=_remote(released=True)),
        _storage(sha256=None, remote=_remote(released=True)),
        _storage(size_bytes=None, remote=_remote(released=True)),
        _storage(sha256=None, size_bytes=None, remote=_remote(released=True)),
        _storage(sha256=OTHER_SHA, remote=_remote(released=True)),
        _storage(size_bytes=99, remote=_remote(released=True)),
        _storage(sha256=OTHER_SHA),
        _storage(size_bytes=99),
        _storage(remote=_remote(profile="")),
        _storage(remote=_remote(key="")),
        _storage(remote=_remote(sha256="A" * 64)),
        _storage(remote=_remote(sha256="a" * 63)),
        _storage(remote=_remote(sha256="g" * 64)),
        _storage(remote=_remote(size_bytes=-1)),
        _storage(remote=_remote(verified_at="yesterday")),
        _storage(remote=_remote(verified_at="")),
        _storage(remote=_remote(secret_access_key="hunter2")),
        _storage(remote=_remote(endpoint="https://example.invalid")),
    ],
)
def test_every_illegal_shape_is_rejected(storage: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        MediaStorage.model_validate(storage)


def test_a_built_remote_copy_is_frozen() -> None:
    copy = RemoteCopy.model_validate(_remote())
    with pytest.raises(ValidationError):
        copy.released = True


def test_an_illegal_record_is_refused_on_load_without_echoing_a_credential(tmp_path: Path) -> None:
    path = _workspace(tmp_path, DEVELOP_2_22)
    document = json.loads(path.read_text(encoding="utf-8"))
    document["version"] = "2.45"
    document["sources"][0]["storage"] = _storage(remote=_remote(secret_access_key="hunter2"))
    path.write_text(json.dumps(document, indent=2), encoding="utf-8")
    with pytest.raises(ProjectUnreadableError) as refusal:
        load_project(path)
    assert "hunter2" not in str(refusal.value)


def test_no_credential_field_exists_and_none_reaches_the_file(tmp_path: Path) -> None:
    names = set(RemoteCopy.model_fields)
    assert names == {"profile", "key", "sha256", "size_bytes", "verified_at", "released"}
    for forbidden in ("secret", "token", "password", "credential", "access"):
        assert not any(forbidden in name for name in names)
    path = _workspace(tmp_path, DEVELOP_2_22)
    project = load_project(path)
    project.sources[0].storage = MediaStorage.model_validate(_storage())
    save_project(project)
    saved = json.loads(path.read_text(encoding="utf-8"))["sources"][0]["storage"]["remote"]
    assert set(saved) <= names


@pytest.mark.parametrize("source", [DEVELOP_2_20, DEVELOP_2_22])
def test_older_versions_migrate_to_2_23_changing_only_the_version(source: Path) -> None:
    document = json.loads((source / "episode.sharecut").read_text(encoding="utf-8"))
    before = json.loads(json.dumps(document))
    migrate_document(document, source.parent)
    take_migrated_objects(document)
    assert document["version"] == "2.45"
    before["version"] = "2.45"
    # The 2.30 step moves the transcripts out of the document; nothing else changes.
    assert {k: v for k, v in document.items() if k != "transcripts"} == {
        k: v for k, v in before.items() if k != "transcripts"
    }


@pytest.mark.parametrize("version", ["2.46", "2.46.1"])
def test_a_newer_file_is_refused_as_project_version_newer(tmp_path: Path, version: str) -> None:
    path = _workspace(tmp_path, DEVELOP_2_22)
    document = json.loads(path.read_text(encoding="utf-8"))
    document["version"] = version
    path.write_text(json.dumps(document), encoding="utf-8")
    with pytest.raises(Exception) as refusal:
        load_project(path)
    assert getattr(refusal.value, "code", None) == "project_version_newer"

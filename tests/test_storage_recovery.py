"""Ways out of a held bucket: a proven relocation, and lost projects forgotten only on request."""

from __future__ import annotations

import re
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from tests.test_storage_restore import ALPHA, BRAVO, MemStore, _make
from tests.test_storage_safety import (
    CREDS,
    STUDIO,
    _dispatcher_grant,
    _raw,
    _release,
    profiles,
    project,
    store,
    synced,
)
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.services.media import storage_relocate
from podcast_mcp.services.media.storage_profiles import ByoProfile, ByoProfileStore
from podcast_mcp.services.media.storage_restore import restore_local
from podcast_mcp.services.media.storage_sync import sync_project

__all__ = ["_dispatcher_grant", "profiles", "project", "store", "synced"]

MOVED = "https://moved.example.test"


def _cli(*args: str) -> Any:
    return CliRunner().invoke(
        app, ["storage", *args], env={"PODCAST_STORAGE_SECRET_ACCESS_KEY": "s3cret"}
    )


def _repoint(*extra: str, endpoint: str = MOVED, bucket: str = "media") -> Any:
    return _cli(
        "byo", "add", "studio", "--endpoint", endpoint, "--bucket", bucket,
        "--access-key-id", "new-id", "--replace", *extra,
    )  # fmt: skip


def _code(result: Any) -> str | None:
    found = re.search(r"\(code ([a-z_]+)\)", result.output)
    return found[1] if found else None


def _bucket_at_new_address(monkeypatch: pytest.MonkeyPatch, bucket: MemStore) -> None:
    monkeypatch.setattr(storage_relocate, "ObjectStoreClient", lambda _config: bucket)


def _copy_of(store: MemStore) -> MemStore:
    made = MemStore()
    made.objects = dict(store.objects)
    return made


def _unreachable(*_args: Any, **_kwargs: Any) -> Any:
    raise ConnectionError("offline")


def test_replace_moves_a_held_bucket_when_every_object_is_there(
    synced: Path, profiles: ByoProfileStore, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _release(synced)
    moved = _copy_of(store)
    _bucket_at_new_address(monkeypatch, moved)

    result = _repoint()

    assert result.exit_code == 0, result.output
    assert profiles.get("studio") == ByoProfile("studio", MOVED, "auto", "media")
    assert restore_local(str(synced), client_factory=lambda _c: moved).wire()["restored"] == 2


def _drop_one(bucket: MemStore) -> None:
    bucket.objects.pop(next(iter(bucket.objects)))


def _wrong_checksum(bucket: MemStore) -> None:
    key, (data, _meta) = next(iter(bucket.objects.items()))
    bucket.objects[key] = (data, {"sha256": "0" * 64})


def _wrong_size(bucket: MemStore) -> None:
    key, (data, meta) = next(iter(bucket.objects.items()))
    bucket.objects[key] = (data + b"x", meta)


def _offline(bucket: MemStore) -> None:
    bucket.head_object = _unreachable  # type: ignore[method-assign]


@pytest.mark.parametrize("damage", [_drop_one, _wrong_checksum, _wrong_size, _offline])
def test_replace_keeps_a_held_bucket_unless_the_new_place_proves_every_object(
    synced: Path,
    profiles: ByoProfileStore,
    store: MemStore,
    monkeypatch: pytest.MonkeyPatch,
    damage: Callable[[MemStore], None],
) -> None:
    _release(synced)
    moved = _copy_of(store)
    damage(moved)
    _bucket_at_new_address(monkeypatch, moved)

    result = _repoint()

    assert _code(result) == "storage_profile_in_use"
    assert "new address" in result.output
    assert profiles.get("studio") == STUDIO
    config = profiles.object_store_config("studio")
    assert config is not None and config.secret_access_key == CREDS.secret_access_key


def test_replace_keeps_a_held_bucket_when_a_held_project_cannot_be_read(
    synced: Path, profiles: ByoProfileStore, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _release(synced)
    _bucket_at_new_address(monkeypatch, _copy_of(store))
    synced.write_text("{not json")

    assert _code(_repoint()) == "storage_profile_in_use"
    assert profiles.get("studio") == STUDIO


def test_holds_still_guard_the_bucket_after_the_profiles_file_is_removed(
    synced: Path, profiles: ByoProfileStore, store: MemStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _release(synced)
    (profiles._profiles).unlink()
    _bucket_at_new_address(monkeypatch, MemStore())

    typo = _repoint(bucket="typo")

    assert _code(typo) == "storage_profile_in_use"
    assert profiles.get("studio") is None

    _bucket_at_new_address(monkeypatch, store)
    assert _repoint(endpoint=STUDIO.endpoint_url).exit_code == 0
    assert profiles.get("studio") == STUDIO


def _lost_project(tmp_path: Path, profiles: ByoProfileStore, store: MemStore) -> Path:
    """A second episode that freed its originals and whose folder is then deleted."""
    other = _make(tmp_path / "lost" / "episode", {"c.wav": b"charlie" * 100})
    sync_project(str(other), client_factory=lambda _c: store)
    assert _release(other).wire()["released"] == 1
    shutil.rmtree(other.parent)
    return other


def test_remove_forgets_a_deleted_episode_only_when_asked(
    tmp_path: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    lost = _lost_project(tmp_path, profiles, store)

    plain = _cli("byo", "remove", "studio")

    assert _code(plain) == "storage_released_sources"
    assert "--forget-missing" in plain.output
    assert profiles.holds("studio") == (str(lost),)

    forced = _cli("byo", "remove", "studio", "--forget-missing")

    assert forced.exit_code == 0, forced.output
    assert str(lost) in forced.output
    assert profiles.get("studio") is None
    assert profiles.holds("studio") == ()


def test_forget_missing_changes_nothing_while_another_project_needs_the_bucket(
    synced: Path, tmp_path: Path, profiles: ByoProfileStore, store: MemStore
) -> None:
    _release(synced)
    _lost_project(tmp_path, profiles, store)
    held = profiles.holds("studio")

    result = _cli("byo", "remove", "studio", "--forget-missing")

    assert _code(result) == "storage_released_sources"
    assert profiles.holds("studio") == held


def test_forget_missing_does_not_forget_a_project_that_cannot_be_read(
    synced: Path, profiles: ByoProfileStore
) -> None:
    _release(synced)
    synced.write_text("{not json")

    result = _cli("byo", "remove", "studio", "--forget-missing")

    assert _code(result) == "storage_released_sources"
    assert profiles.holds("studio") == (str(synced.resolve()),)


def test_replace_can_forget_a_deleted_episode_and_still_proves_the_others(
    synced: Path,
    tmp_path: Path,
    profiles: ByoProfileStore,
    store: MemStore,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _release(synced)
    lost = _lost_project(tmp_path, profiles, store)
    _bucket_at_new_address(monkeypatch, _copy_of(store))

    assert _code(_repoint()) == "storage_profile_in_use"
    result = _repoint("--forget-missing")

    assert result.exit_code == 0, result.output
    assert str(lost) in result.output
    assert profiles.holds("studio") == (str(synced.resolve()),)


def test_a_lost_hold_after_a_failed_move_can_be_forgotten(
    synced: Path,
    profiles: ByoProfileStore,
    store: MemStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from podcast_mcp.services.app.move_project import move_episode_folder

    _release(synced)
    monkeypatch.setattr(ByoProfileStore, "rebase_holds", _unreachable)
    dest = tmp_path / "elsewhere"
    dest.mkdir()
    moved = move_episode_folder(
        synced, str(dest), jobs=None, caller_client_id=None, serve=lambda _path: None
    ).project_path
    assert restore_local(str(moved), client_factory=lambda _c: store).wire()["restored"] == 2

    assert _code(_cli("byo", "remove", "studio")) == "storage_released_sources"
    assert _cli("byo", "remove", "studio", "--forget-missing").exit_code == 0
    assert (_raw(moved) / "a.wav").read_bytes() == ALPHA
    assert (_raw(moved) / "b.wav").read_bytes() == BRAVO

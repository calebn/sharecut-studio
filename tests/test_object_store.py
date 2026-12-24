from __future__ import annotations

import hashlib
import os
import tracemalloc
import zlib
from pathlib import Path

import pytest

from podcast_mcp.project import object_store as store_module
from podcast_mcp.project.object_store import (
    MAX_OBJECT_BYTES,
    ObjectStore,
    ObjectUnavailableError,
    inflate,
    object_sha256,
)

BLOB = b'{"format":"words/1","count":1,"text":["a"],"start":[0.0],"end":[1.0]}'


@pytest.fixture
def store(tmp_path: Path) -> ObjectStore:
    return ObjectStore(tmp_path)


def test_put_names_the_blob_by_its_uncompressed_bytes_and_compresses_at_rest(
    store: ObjectStore,
) -> None:
    data = b"word " * 10_000
    sha = store.put(data)

    assert sha == hashlib.sha256(data).hexdigest()
    assert store.path(sha).name == sha
    assert zlib.decompress(store.path(sha).read_bytes()) == data
    assert store.path(sha).stat().st_size < len(data) // 10
    assert store.get(sha) == data
    assert store.exists(sha)


def test_put_is_idempotent_and_only_refreshes_a_clean_object(store: ObjectStore) -> None:
    sha = store.put(BLOB)
    path = store.path(sha)
    os.utime(path, (1_000_000, 1_000_000))
    inode = path.stat().st_ino

    assert store.put(BLOB) == sha
    assert path.stat().st_ino == inode
    assert path.stat().st_mtime > 1_000_000
    assert sorted(p.name for p in store.directory.iterdir()) == [sha]


def test_get_and_exists_for_a_missing_object(store: ObjectStore) -> None:
    sha = object_sha256(BLOB)
    assert not store.exists(sha)
    with pytest.raises(ObjectUnavailableError) as caught:
        store.get(sha)
    assert caught.value.code == "project_unreadable"


@pytest.mark.parametrize("name", ["", "abc", "../escape", "G" * 64, "A" * 64, "a" * 63])
def test_a_name_that_is_not_a_sha256_is_refused(store: ObjectStore, name: str) -> None:
    with pytest.raises(ObjectUnavailableError):
        store.get(name)
    assert not store.directory.exists()


def test_a_damaged_object_is_refused_and_rewritten_by_the_next_put(store: ObjectStore) -> None:
    sha = store.put(BLOB)
    path = store.path(sha)
    good = path.read_bytes()

    for damage in (b"", good[: len(good) // 2], b"not zlib at all", good + b"junk"):
        path.write_bytes(damage)
        assert not store.exists(sha)
        with pytest.raises(ObjectUnavailableError):
            store.get(sha)
        assert store.put(BLOB) == sha
        assert store.get(sha) == BLOB


def test_an_object_whose_content_does_not_match_its_name_is_refused(store: ObjectStore) -> None:
    sha = store.put(BLOB)
    store.path(sha).write_bytes(zlib.compress(b"other bytes"))
    with pytest.raises(ObjectUnavailableError, match="does not match"):
        store.get(sha)
    assert store.put(BLOB) == sha
    assert store.get(sha) == BLOB


def test_inflating_is_capped_so_a_bomb_cannot_exhaust_memory(
    store: ObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store_module, "MAX_OBJECT_BYTES", 1024)
    bomb = zlib.compress(b"\0" * 1_000_000, 9)
    sha = object_sha256(b"\0" * 1_000_000)
    store.directory.mkdir()
    store.path(sha).write_bytes(bomb)
    with pytest.raises(ObjectUnavailableError, match="too large"):
        store.get(sha)
    with pytest.raises(ObjectUnavailableError):
        store.put(b"x" * 2048)


def test_the_cap_is_64_mib() -> None:
    assert MAX_OBJECT_BYTES == 64 * 1024 * 1024


@pytest.mark.parametrize("size", [0, 1023, 1024])
def test_inflate_accepts_a_whole_stream_up_to_the_limit(size: int) -> None:
    assert inflate(zlib.compress(b"a" * size, 9), 1024) == b"a" * size


@pytest.mark.parametrize(
    ("blob", "reason"),
    [
        (zlib.compress(b"a" * 1025), "too large"),
        (zlib.compress(b"a" * 100)[:-1], "cut short"),
        (b"", "cut short"),
        (zlib.compress(b"a") + b"x", "after its end"),
        (b"not zlib", "not valid compressed data"),
    ],
)
def test_inflate_refuses_anything_but_one_whole_stream(blob: bytes, reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        inflate(blob, 1024)


def test_refusing_a_bomb_never_holds_more_than_about_the_cap(
    store: ObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    limit = 1024 * 1024
    monkeypatch.setattr(store_module, "MAX_OBJECT_BYTES", limit)
    raw = b"\0" * (32 * limit)
    sha = object_sha256(raw)
    store.directory.mkdir()
    store.path(sha).write_bytes(zlib.compress(raw, 9))
    del raw
    tracemalloc.start()
    try:
        with pytest.raises(ObjectUnavailableError, match="too large"):
            store.get(sha)
        _, peak = tracemalloc.get_traced_memory()
    finally:
        tracemalloc.stop()
    assert peak < 4 * limit


def test_a_crash_before_the_rename_leaves_no_object_and_no_partial_file(
    store: ObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    def crash(temp: Path, dest: Path, **_: object) -> Path:
        raise KeyboardInterrupt("killed")

    monkeypatch.setattr("podcast_mcp.util.atomic_file.publish_completed_file", crash)
    with pytest.raises(KeyboardInterrupt):
        store.put(BLOB)

    assert not store.exists(object_sha256(BLOB))
    assert list(store.directory.iterdir()) == []
    monkeypatch.undo()
    assert store.get(store.put(BLOB)) == BLOB


def test_a_crash_never_replaces_a_good_object_with_a_partial_one(
    store: ObjectStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    sha = store.put(BLOB)
    store.path(sha).write_bytes(b"damaged")

    def crash(temp: Path, dest: Path, **_: object) -> Path:
        raise OSError("disk full")

    monkeypatch.setattr("podcast_mcp.util.atomic_file.publish_completed_file", crash)
    with pytest.raises(OSError, match="disk full"):
        store.put(BLOB)
    assert store.path(sha).read_bytes() == b"damaged"
    assert [p.name for p in store.directory.iterdir()] == [sha]


def test_a_symlinked_objects_folder_is_refused(tmp_path: Path) -> None:
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "objects").symlink_to(elsewhere, target_is_directory=True)
    store = ObjectStore(workspace)

    with pytest.raises(ObjectUnavailableError, match="symbolic link"):
        store.put(BLOB)
    with pytest.raises(ObjectUnavailableError, match="symbolic link"):
        store.get(object_sha256(BLOB))
    with pytest.raises(ObjectUnavailableError, match="symbolic link"):
        store.exists(object_sha256(BLOB))
    assert list(elsewhere.iterdir()) == []


def test_a_symlinked_object_file_is_never_followed(store: ObjectStore, tmp_path: Path) -> None:
    sha = object_sha256(BLOB)
    outside = tmp_path / "outside"
    outside.write_bytes(zlib.compress(BLOB))
    store.directory.mkdir()
    store.path(sha).symlink_to(outside)

    with pytest.raises(ObjectUnavailableError, match="symbolic link"):
        store.get(sha)
    assert store.put(BLOB) == sha
    assert not store.path(sha).is_symlink()
    assert outside.read_bytes() == zlib.compress(BLOB)

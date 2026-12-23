from __future__ import annotations

import os
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from podcast_mcp.project.object_store import ObjectStore
from podcast_mcp.util import atomic_file, atomic_json
from podcast_mcp.util.atomic_json import (
    copy_file_atomic,
    load_json_object,
    write_bytes_atomic,
    write_json_atomic,
    write_text_atomic,
)
from podcast_mcp.util.host_platform import LINUX, WINDOWS, using


def test_write_text_atomic_replaces_and_fsyncs_directory(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "context.yaml"
    with patch.object(atomic_file.os, "fsync", wraps=atomic_file.os.fsync) as fsync:
        write_text_atomic(target, "terms: [A]\n")
    assert target.read_text(encoding="utf-8") == "terms: [A]\n"
    assert fsync.call_count >= 2
    assert list(target.parent.glob(".context.yaml.*.tmp")) == []


def test_write_text_atomic_removes_temp_on_failure(tmp_path: Path) -> None:
    target = tmp_path / "context.yaml"
    with (
        patch.object(atomic_file.os, "replace", side_effect=OSError("disk")),
        pytest.raises(OSError),
    ):
        write_text_atomic(target, "x")
    assert list(tmp_path.glob(".context.yaml.*.tmp")) == []


def test_write_bytes_atomic_replaces_whole_file(tmp_path: Path) -> None:
    target = tmp_path / "nested" / "clip.wav"
    target.parent.mkdir()
    target.write_bytes(b"old-and-longer")
    write_bytes_atomic(target, b"RIFF\x00")
    assert target.read_bytes() == b"RIFF\x00"
    assert list(target.parent.glob(".clip.wav.*.tmp")) == []


def test_write_json_atomic_roundtrip(tmp_path: Path) -> None:
    target = tmp_path / "status.json"
    write_json_atomic(target, {"a": 1})
    assert load_json_object(target) == {"a": 1}


def test_write_json_atomic_formats_lists_and_unicode(tmp_path: Path) -> None:
    target = tmp_path / "rows.json"
    write_json_atomic(target, [{"label": "Café"}], ensure_ascii=False)
    assert target.read_text(encoding="utf-8") == '[\n  {\n    "label": "Café"\n  }\n]\n'
    write_json_atomic(target, [{"label": "Café"}], compact=True)
    assert target.read_text(encoding="utf-8") == '[{"label":"Caf\\u00e9"}]\n'


def test_write_json_atomic_creation_mode_follows_the_caller(tmp_path: Path) -> None:
    private = tmp_path / "private.json"
    shared = tmp_path / "shared.json"
    previous = os.umask(0o022)
    try:
        write_json_atomic(private, {})
        write_json_atomic(shared, {}, creation_mode=0o666)
    finally:
        os.umask(previous)
    assert private.stat().st_mode & 0o777 == 0o600
    assert shared.stat().st_mode & 0o777 == 0o644


def test_copy_file_atomic_replaces_whole_file(tmp_path: Path) -> None:
    src = tmp_path / "src.wav"
    src.write_bytes(b"new-bytes")
    src.chmod(0o640)
    os.utime(src, (1_000_000_000, 1_000_000_000))
    dest = tmp_path / "nested" / "dest.wav"
    dest.parent.mkdir()
    dest.write_bytes(b"old-bytes-that-are-longer")

    result = copy_file_atomic(src, dest)

    assert result == dest
    assert dest.read_bytes() == b"new-bytes"
    assert list(dest.parent.glob(".dest.wav.*.tmp")) == []
    assert (dest.stat().st_mode & 0o777) == 0o640
    assert int(dest.stat().st_mtime) == 1_000_000_000


def test_copy_file_atomic_keeps_previous_on_failure(tmp_path: Path) -> None:
    src = tmp_path / "src.wav"
    src.write_bytes(b"new-bytes")
    dest = tmp_path / "dest.wav"
    dest.write_bytes(b"old-bytes")

    def partial_copy(fsrc: Any, fdst: Any, length: int = 0) -> None:
        fdst.write(b"partial")
        raise OSError("disk full")

    with (
        patch.object(atomic_json.shutil, "copyfileobj", side_effect=partial_copy),
        pytest.raises(OSError),
    ):
        copy_file_atomic(src, dest)

    assert dest.read_bytes() == b"old-bytes"
    assert list(tmp_path.glob(".dest.wav.*.tmp")) == []


def test_copy_file_atomic_keeps_previous_when_copystat_fails(tmp_path: Path) -> None:
    src = tmp_path / "src.wav"
    src.write_bytes(b"new-bytes")
    dest = tmp_path / "dest.wav"
    dest.write_bytes(b"old-bytes")

    with (
        patch.object(atomic_json.shutil, "copystat", side_effect=OSError("EPERM")),
        pytest.raises(OSError),
    ):
        copy_file_atomic(src, dest)

    assert dest.read_bytes() == b"old-bytes"
    assert list(tmp_path.glob(".dest.wav.*.tmp")) == []


@pytest.fixture
def held_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A JSON file that refuses to open *times* times, as Windows does while it is replaced."""
    path = tmp_path / "index.json"
    path.write_text('{"head": 1}', encoding="utf-8")
    real_read = Path.read_text
    refusals = {"left": 0, "seen": 0}

    def read(self: Path, *args: Any, **kwargs: Any) -> str:
        if self == path and refusals["left"]:
            refusals["left"] -= 1
            refusals["seen"] += 1
            raise PermissionError(13, "Permission denied", str(self))
        return real_read(self, *args, **kwargs)

    clock = {"now": 0.0}

    def sleep(seconds: float) -> None:
        clock["now"] += seconds

    monkeypatch.setattr(Path, "read_text", read)
    monkeypatch.setattr(atomic_file.time, "sleep", sleep)
    monkeypatch.setattr(atomic_file.time, "monotonic", lambda: clock["now"])
    return path, refusals


def test_a_file_being_replaced_on_windows_is_read_a_moment_later(held_file) -> None:
    path, refusals = held_file
    refusals["left"] = 3
    with using(WINDOWS, real_syscalls=False):
        assert load_json_object(path) == {"head": 1}
    assert refusals["seen"] == 3


def test_a_real_denial_on_windows_is_raised_after_two_seconds(held_file) -> None:
    path, refusals = held_file
    refusals["left"] = 10_000
    with (
        using(WINDOWS, real_syscalls=False),
        pytest.raises(ValueError, match="unreadable JSON sidecar"),
    ):
        load_json_object(path)
    assert 90 <= refusals["seen"] <= 110


def test_a_denial_elsewhere_is_raised_at_once(held_file) -> None:
    path, refusals = held_file
    refusals["left"] = 1
    with using(LINUX, real_syscalls=False), pytest.raises(ValueError, match="unreadable"):
        load_json_object(path)
    assert refusals["seen"] == 1


def test_a_stored_object_held_on_windows_is_read_a_moment_later(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = ObjectStore(tmp_path)
    path = store.path(store.put(b"words"))
    real_read = Path.read_bytes
    held = {"left": 3}

    def read(self: Path) -> bytes:
        if self == path and held["left"]:
            held["left"] -= 1
            raise PermissionError(13, "Permission denied", str(self))
        return real_read(self)

    monkeypatch.setattr(Path, "read_bytes", read)
    monkeypatch.setattr(atomic_file.time, "sleep", lambda _seconds: None)
    with using(WINDOWS, real_syscalls=False):
        assert store.get(path.name) == b"words"
    assert held["left"] == 0

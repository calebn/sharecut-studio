from __future__ import annotations

import os
import zlib
from pathlib import Path
from unittest.mock import patch

import pytest

from podcast_mcp.project.history.manager import snapshot_from_project, write_snapshot
from podcast_mcp.project.snapshot_objects import snapshot_json_chunks
from podcast_mcp.project.store import ProjectStore, history_index_path, history_snapshot_path
from podcast_mcp.util import atomic_file


def _umask() -> int:
    current = os.umask(0)
    os.umask(current)
    return current


def _leftovers(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir() if p.name.endswith(".tmp"))


def test_write_snapshot_bytes_and_mode_match_plain_write(minimal_project) -> None:
    project = ProjectStore(minimal_project).load()
    snapshot = snapshot_from_project(project)
    rel = write_snapshot(project, snapshot, "entry-a")
    path = project.workspace_path() / rel
    expected = b"".join(snapshot_json_chunks(snapshot))
    assert zlib.decompress(path.read_bytes()) == expected
    assert expected.startswith(b'{"version":"') and b"\n" not in expected
    plain = path.with_name("plain.json")
    plain.write_bytes(expected)
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == plain.stat().st_mode & 0o777 == 0o666 & ~_umask()


def test_write_snapshot_failure_keeps_previous_and_leaves_no_temp(minimal_project) -> None:
    project = ProjectStore(minimal_project).load()
    snapshot = snapshot_from_project(project)
    path = history_snapshot_path(history_index_path(project), "entry-b")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("previous", encoding="utf-8")
    with (
        patch.object(atomic_file.os, "replace", side_effect=OSError("disk full")),
        pytest.raises(OSError),
    ):
        write_snapshot(project, snapshot, "entry-b")
    assert path.read_text(encoding="utf-8") == "previous"
    assert _leftovers(path.parent) == []

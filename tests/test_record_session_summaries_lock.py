"""Cross-process locking, transient OSError safety, and corruption quarantine for summaries (#6905)."""

from __future__ import annotations

import errno
import json
import os
import subprocess
import sys
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from filelock import Timeout

from podcast_mcp.models import EpisodeProject, load_project
from podcast_mcp.services.record import sessions
from podcast_mcp.services.record.inbox.facts import FactsUnreadable, session_state
from podcast_mcp.util import host_platform
from podcast_mcp.util.atomic_json import write_json_atomic
from podcast_mcp.util.project_state import (
    record_session_summaries_lock,
    record_session_summaries_lock_path,
)

ID_A = "rec-aaaaaaaaaaaa-0001"
ID_B = "rec-bbbbbbbbbbbb-0001"
ID_C = "rec-cccccccccccc-0001"

_SNAPSHOT_STUB: dict[str, Any] = {
    "state": "stopped",
    "target": {"kind": "end"},
    "takes": [
        {
            "take_index": 0,
            "session_start_wall_ms": 1_000,
            "session_start_iso": "2026-01-01T00:00:01Z",
            "stopped_wall_ms": 2_000,
            "pauses": [],
            "consented_participant_ids": ["p_aa"],
            "segment_reports": {},
        }
    ],
    "participants": [
        {
            "participant_id": "p_aa",
            "display_name": "Guest",
            "role": "guest",
            "removed": False,
            "consented": True,
            "consented_wall_ms": 550,
            "joined_wall_ms": 500,
        }
    ],
}


def _seed_workspace(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[EpisodeProject, Path, Path]:
    project = load_project(minimal_project)
    workspace = project.workspace_path()
    workspace.mkdir(parents=True, exist_ok=True)
    path = sessions._summaries_path(workspace)
    seed = {
        ID_A: {
            "session_id": ID_A,
            "takes": [{"take_index": 0, "recording_ms": 1_000}],
            "participants": [
                {
                    "participant_id": "p_aa",
                    "display_name": "Guest",
                    "role": "guest",
                    "track_id": None,
                }
            ],
        }
    }
    write_json_atomic(path, seed, ensure_ascii=False)
    monkeypatch.setattr(sessions, "_snapshot", lambda *_a, **_k: (_SNAPSHOT_STUB, {}))
    return project, workspace, path


def _corrupt_files(path: Path) -> list[Path]:
    return sorted(path.parent.glob(f"{path.name}.corrupt-*"))


def test_cross_process_lock_blocks_other_process_and_preserves_both_writes(
    minimal_project: Path,
) -> None:
    project = load_project(minimal_project)
    workspace = project.workspace_path()

    child_code = (
        "from pathlib import Path\n"
        "from podcast_mcp.models import load_project\n"
        "from podcast_mcp.services.record.sessions import record_session_landed_origin_s\n"
        f"project = load_project(Path({str(minimal_project)!r}))\n"
        "print('READY', flush=True)\n"
        f"record_session_landed_origin_s(project, {ID_B!r}, 25.5)\n"
        "print('DONE', flush=True)\n"
    )

    with record_session_summaries_lock(workspace, timeout=5.0):
        proc = subprocess.Popen(
            [sys.executable, "-c", child_code],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            assert proc.stdout is not None
            assert proc.stdout.readline().strip() == "READY"
            with pytest.raises(subprocess.TimeoutExpired):
                proc.wait(timeout=0.15)
            sessions.record_session_landed_origin_s(project, ID_A, 10.0)
        except BaseException:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            raise

    stdout, stderr = proc.communicate(timeout=15.0)
    assert proc.returncode == 0, f"child failed:\nstdout={stdout}\nstderr={stderr}"
    assert "DONE" in stdout

    saved = json.loads(sessions._summaries_path(workspace).read_text(encoding="utf-8"))
    assert saved[ID_A]["landed_origin_s"] == 10.0
    assert saved[ID_B]["landed_origin_s"] == 25.5
    assert record_session_summaries_lock_path(workspace).exists()
    assert _corrupt_files(sessions._summaries_path(workspace)) == []


def test_cross_process_concurrent_persist_and_origin_do_not_clobber(
    minimal_project: Path,
) -> None:
    project = load_project(minimal_project)
    workspace = project.workspace_path()

    ids_a = [f"rec-aaaaaaaaaa{i:02d}-0001" for i in range(6)]
    ids_b = [f"rec-bbbbbbbbbb{i:02d}-0001" for i in range(6)]

    worker_a = (
        "import sys\n"
        "from pathlib import Path\n"
        "from podcast_mcp.models import load_project\n"
        "from podcast_mcp.services.record import sessions\n"
        f"snap = {_SNAPSHOT_STUB!r}\n"
        "sessions._snapshot = lambda *_a, **_k: (snap, {})\n"
        f"project = load_project(Path({str(minimal_project)!r}))\n"
        "print('READY', flush=True)\n"
        "sys.stdin.readline()\n"
        f"for sid in {ids_a!r}:\n"
        "    sessions.persist_session_summary(project, sid)\n"
    )
    worker_b = (
        "import sys\n"
        "from pathlib import Path\n"
        "from podcast_mcp.models import load_project\n"
        "from podcast_mcp.services.record import sessions\n"
        f"project = load_project(Path({str(minimal_project)!r}))\n"
        "print('READY', flush=True)\n"
        "sys.stdin.readline()\n"
        f"for idx, sid in enumerate({ids_b!r}):\n"
        "    sessions.record_session_landed_origin_s(project, sid, float(idx) + 1.5)\n"
    )

    proc_a = subprocess.Popen(
        [sys.executable, "-c", worker_a],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    proc_b = subprocess.Popen(
        [sys.executable, "-c", worker_b],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc_a.stdout is not None and proc_b.stdout is not None
        assert proc_a.stdin is not None and proc_b.stdin is not None
        assert proc_a.stdout.readline().strip() == "READY"
        assert proc_b.stdout.readline().strip() == "READY"
        proc_a.stdin.write("GO\n")
        proc_b.stdin.write("GO\n")
        proc_a.stdin.flush()
        proc_b.stdin.flush()
        out_a, err_a = proc_a.communicate(timeout=20.0)
        out_b, err_b = proc_b.communicate(timeout=20.0)
    finally:
        for proc in (proc_a, proc_b):
            if proc.poll() is None:
                proc.kill()
                proc.wait()

    assert proc_a.returncode == 0, f"worker_a failed:\n{out_a}\n{err_a}"
    assert proc_b.returncode == 0, f"worker_b failed:\n{out_b}\n{err_b}"

    saved = json.loads(sessions._summaries_path(workspace).read_text(encoding="utf-8"))
    assert set(ids_a).issubset(saved)
    assert set(ids_b).issubset(saved)
    for sid in ids_a:
        assert len(saved[sid]["takes"]) == 1
    for idx, sid in enumerate(ids_b):
        assert saved[sid]["landed_origin_s"] == float(idx) + 1.5
    assert _corrupt_files(sessions._summaries_path(workspace)) == []


def test_concurrent_threads_serialize_and_preserve_all_entries(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, _workspace, path = _seed_workspace(minimal_project, monkeypatch)
    barrier = threading.Barrier(2)
    real_write = sessions.write_json_atomic
    active = 0
    max_active = 0
    probe_guard = threading.Lock()
    ids_p = [f"rec-1111111111{i:02d}-0001" for i in range(6)]
    ids_o = [f"rec-2222222222{i:02d}-0001" for i in range(6)]

    def wrapped_write(*args: Any, **kwargs: Any) -> Any:
        nonlocal active, max_active
        with probe_guard:
            active += 1
            max_active = max(max_active, active)
        try:
            return real_write(*args, **kwargs)
        finally:
            with probe_guard:
                active -= 1

    monkeypatch.setattr(sessions, "write_json_atomic", wrapped_write)
    errors: list[BaseException] = []

    def run_persist() -> None:
        try:
            barrier.wait(timeout=5.0)
            for sid in ids_p:
                sessions.persist_session_summary(project, sid)
            sessions.persist_session_summary(project, ID_C)
        except BaseException as exc:
            errors.append(exc)

    def run_origin() -> None:
        try:
            barrier.wait(timeout=5.0)
            for idx, sid in enumerate(ids_o):
                sessions.record_session_landed_origin_s(project, sid, float(idx) + 1.0)
            sessions.record_session_landed_origin_s(project, ID_C, 33.25)
        except BaseException as exc:
            errors.append(exc)

    t1 = threading.Thread(target=run_persist)
    t2 = threading.Thread(target=run_origin)
    t1.start()
    t2.start()
    t1.join(timeout=10.0)
    t2.join(timeout=10.0)

    assert not errors
    assert max_active == 1
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert {ID_A, ID_C, *ids_p, *ids_o} == set(saved)
    assert len(saved[ID_C]["takes"]) == 1
    assert saved[ID_C]["landed_origin_s"] == 33.25
    assert _corrupt_files(path) == []


@pytest.mark.parametrize(
    "exc",
    [
        PermissionError(errno.EACCES, "permission denied"),
        OSError(errno.EIO, "transient i/o error"),
    ],
)
def test_transient_oserror_does_not_quarantine_or_wipe_summaries(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch, exc: OSError
) -> None:
    project, workspace, path = _seed_workspace(minimal_project, monkeypatch)
    before = path.read_bytes()

    def fail_read(_path: Path, **_kwargs: Any) -> str:
        raise exc

    monkeypatch.setattr(sessions, "read_text_shared", fail_read)

    with pytest.raises(OSError):
        sessions._read_summaries(workspace)
    assert sessions.session_summaries_readable(project) is False
    with pytest.raises(FactsUnreadable):
        session_state(project, ID_A)
    assert sessions._load_summaries(workspace) == {}

    sessions.persist_session_summary(project, ID_B)
    sessions.record_session_landed_origin_s(project, ID_B, 14.0)

    assert path.read_bytes() == before
    assert _corrupt_files(path) == []


@pytest.mark.skipif(
    not host_platform.current().is_posix or (hasattr(os, "geteuid") and os.geteuid() == 0),
    reason="requires non-root POSIX chmod enforcement",
)
def test_chmod_000_does_not_quarantine_or_wipe_summaries(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, workspace, path = _seed_workspace(minimal_project, monkeypatch)
    before = path.read_bytes()
    path.chmod(0o000)
    try:
        assert sessions.session_summaries_readable(project) is False
        assert sessions._load_summaries(workspace) == {}
        sessions.persist_session_summary(project, ID_B)
        sessions.record_session_landed_origin_s(project, ID_B, 19.0)
        assert _corrupt_files(path) == []
    finally:
        path.chmod(0o600)

    assert path.read_bytes() == before
    assert _corrupt_files(path) == []


def test_lock_timeout_does_not_quarantine_or_raise(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project, workspace, path = _seed_workspace(minimal_project, monkeypatch)
    before = path.read_bytes()

    @contextmanager
    def fail_lock(_workspace: Path, *, timeout: float = 10.0) -> Iterator[None]:
        raise Timeout(str(record_session_summaries_lock_path(workspace)))
        yield

    monkeypatch.setattr(sessions, "record_session_summaries_lock", fail_lock)

    sessions.persist_session_summary(project, ID_B)
    sessions.record_session_landed_origin_s(project, ID_B, 8.5)

    assert path.read_bytes() == before
    assert _corrupt_files(path) == []


@pytest.mark.parametrize(
    "corrupt_bytes",
    [
        b"{not valid json",
        b"\xff\xfe\x00\x80",
        b"[1, 2, 3]",
    ],
)
def test_genuine_corruption_quarantines_cleanly_on_persist_and_origin(
    minimal_project: Path, monkeypatch: pytest.MonkeyPatch, corrupt_bytes: bytes
) -> None:
    project, workspace, path = _seed_workspace(minimal_project, monkeypatch)
    path.write_bytes(corrupt_bytes)

    assert sessions._read_summaries(workspace) is None
    assert sessions.session_summaries_readable(project) is False
    assert sessions._load_summaries(workspace) == {}

    sessions.persist_session_summary(project, ID_B)
    aside = _corrupt_files(path)
    assert len(aside) == 1
    assert aside[0].read_bytes() == corrupt_bytes
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert list(saved) == [ID_B]
    assert len(saved[ID_B]["takes"]) == 1

    aside[0].unlink()
    path.write_bytes(corrupt_bytes)
    sessions.record_session_landed_origin_s(project, ID_C, 7.5)
    aside2 = _corrupt_files(path)
    assert len(aside2) == 1
    assert aside2[0].read_bytes() == corrupt_bytes
    saved2 = json.loads(path.read_text(encoding="utf-8"))
    assert list(saved2) == [ID_C]
    assert saved2[ID_C]["landed_origin_s"] == 7.5

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import MagicMock

import pytest

from process_helpers import close_queue, reap, reap_all


class _FakeProcess:
    def __init__(self, pid: int | None, *, alive_after_first_join: bool = True) -> None:
        self.pid: int | None = pid
        self.name = f"fake-{pid}"
        self._alive = True
        self._alive_after_first_join = alive_after_first_join
        self.join_calls: list[float | None] = []
        self.kill_calls = 0

    def is_alive(self) -> bool:
        return self._alive

    def join(self, timeout: float | None = None) -> None:
        self.join_calls.append(timeout)
        if not self._alive_after_first_join:
            self._alive = False

    def kill(self) -> None:
        self.kill_calls += 1
        self._alive = False


def test_reap_unstarted_process_returns_true() -> None:
    proc = _FakeProcess(None)
    assert reap(cast(Any, proc), 5) is True
    assert proc.join_calls == []
    assert proc.kill_calls == 0


def test_reap_kills_and_reraises_on_interrupt() -> None:
    proc = _FakeProcess(101)

    def interrupted_join(timeout: float | None = None) -> None:
        proc.join_calls.append(timeout)
        if len(proc.join_calls) == 1:
            raise TimeoutError("alarm")

    proc.join = interrupted_join
    with pytest.raises(TimeoutError, match="alarm"):
        reap(cast(Any, proc), 120)

    assert proc.kill_calls == 1
    assert proc.join_calls == [120, 5]


def test_reap_timeout_kills_and_uses_bounded_join() -> None:
    proc = _FakeProcess(102, alive_after_first_join=True)
    assert reap(cast(Any, proc), 5) is False
    assert proc.kill_calls == 1
    assert proc.join_calls == [5, 5]


def test_reap_all_kills_remaining_processes_if_interrupted() -> None:
    first = _FakeProcess(201, alive_after_first_join=True)
    second = _FakeProcess(202, alive_after_first_join=True)

    def interrupted_join(timeout: float | None = None) -> None:
        first.join_calls.append(timeout)
        if len(first.join_calls) == 1:
            raise KeyboardInterrupt

    first.join = interrupted_join
    with pytest.raises(KeyboardInterrupt):
        reap_all(cast(list[Any], [first, second]), 15)

    assert first.kill_calls == 1
    assert second.kill_calls == 1
    assert second.join_calls == [5]


def test_close_queue_cancels_feeder_join_and_closes() -> None:
    q = MagicMock()
    close_queue(q)
    q.cancel_join_thread.assert_called_once_with()
    q.close.assert_called_once_with()


def test_no_leaked_child_processes_kills_and_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    import conftest

    leaked = _FakeProcess(999, alive_after_first_join=True)
    snapshots = [[], [leaked]]
    with monkeypatch.context() as m:
        m.setattr(conftest.mp, "active_children", lambda: snapshots.pop(0))
        gen = conftest._no_leaked_child_processes.__wrapped__()
        next(gen)
        with pytest.raises(AssertionError, match="fake-999"):
            next(gen)

    assert leaked.kill_calls == 1
    assert leaked.join_calls == [5]


def test_arm_shutdown_faulthandler_handles_valid_and_closed_stderr(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import conftest

    calls: list[tuple[str, int, float | None]] = []
    monkeypatch.setattr(conftest.faulthandler, "is_enabled", lambda: False)
    monkeypatch.setattr(
        conftest.faulthandler, "enable", lambda *, file: calls.append(("en", file, None))
    )
    monkeypatch.setattr(
        conftest.faulthandler,
        "dump_traceback_later",
        lambda sec, *, repeat, file, exit: calls.append(("arm", file, sec)),
    )
    monkeypatch.setattr(conftest.sys, "__stderr__", SimpleNamespace(closed=False, fileno=lambda: 7))
    conftest._arm_shutdown_faulthandler(12.5)
    assert calls == [("en", 7, None), ("arm", 7, 12.5)]

    calls.clear()
    monkeypatch.setattr(conftest.sys, "__stderr__", SimpleNamespace(closed=True, fileno=lambda: 7))
    conftest._arm_shutdown_faulthandler()
    assert calls == []


def test_pytest_unconfigure_arms_shutdown_faulthandler_when_enabled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import conftest

    armed: list[bool] = []
    monkeypatch.setattr(conftest, "_arm_shutdown_faulthandler", lambda: armed.append(True))

    conftest.pytest_unconfigure(cast(Any, SimpleNamespace(getini=lambda _name: 0.0)))
    assert armed == []

    conftest.pytest_unconfigure(cast(Any, SimpleNamespace(getini=lambda _name: 120.0)))
    assert armed == [True]


def test_arm_shutdown_faulthandler_dumps_hung_thread_at_python_exit() -> None:
    tests_dir = str(Path(__file__).resolve().parent)
    src_dir = str(Path(__file__).resolve().parents[1] / "src")
    script = (
        "import threading, time, conftest\n"
        "def hung_worker():\n"
        "    time.sleep(0.5)\n"
        "conftest._arm_shutdown_faulthandler(0.15)\n"
        "threading.Thread(target=hung_worker, daemon=False).start()\n"
    )
    env = dict(os.environ, PYTHONPATH=f"{src_dir}{os.pathsep}{tests_dir}")
    res = subprocess.run(
        [sys.executable, "-c", script],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
    )
    assert res.returncode == 0, res.stderr
    assert "Timeout (" in res.stderr
    assert "_shutdown" in res.stderr
    assert "hung_worker" in res.stderr

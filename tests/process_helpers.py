"""Shared cleanup for tests that spawn child processes."""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager, suppress
from multiprocessing.process import BaseProcess
from multiprocessing.synchronize import Event
from typing import Any
from unittest.mock import patch

from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.file_locks import shared_file_lock
from podcast_mcp.util.project_state import project_commit_lock_path


@contextmanager
def observe_failed_commit_lock_attempt(project: EpisodeProject, observed: Event) -> Iterator[None]:
    lock = shared_file_lock(project_commit_lock_path(project))
    original = lock._acquire_with_fork_tracking

    def attempt() -> None:
        original()
        if not lock.is_locked:
            observed.set()

    with patch.object(lock, "_acquire_with_fork_tracking", attempt):
        yield


def reap(proc: BaseProcess, timeout: float) -> bool:
    """Join ``proc``; kill and reap it if it still runs after ``timeout`` or on interrupt.

    Returns True when it exited on its own. A child killed here exits with SIGKILL's code
    (TerminateProcess on win32), so a test that expects a killed child asserts this result,
    not only the exit code. A child stuck holding the project lock or a ``document.db``
    handle must not outlive its test. If an interrupt (such as pytest-timeout's SIGALRM)
    fires during ``proc.join(timeout)``, the child is killed and reaped before re-raising
    so no non-daemon child survives to hang ``multiprocessing`` ``atexit`` shutdown.
    """
    if proc.pid is None:
        return True
    try:
        proc.join(timeout)
    except BaseException:
        if proc.is_alive():
            with suppress(OSError, ValueError):
                proc.kill()
        with suppress(OSError, ValueError):
            proc.join(5)
        raise
    if not proc.is_alive():
        return True
    with suppress(OSError, ValueError):
        proc.kill()
    with suppress(OSError, ValueError):
        proc.join(5)
    return False


def reap_all(procs: Iterable[BaseProcess], timeout: float) -> list[bool]:
    """Reap every started child in ``procs``, ensuring later children still get reaped on interrupt."""
    proc_list = [proc for proc in procs if proc.pid is not None]
    results: list[bool] = []
    for index, proc in enumerate(proc_list):
        try:
            results.append(reap(proc, timeout))
        except BaseException:
            for remaining in proc_list[index + 1 :]:
                if remaining.is_alive():
                    with suppress(OSError, ValueError):
                        remaining.kill()
                with suppress(OSError, ValueError):
                    remaining.join(5)
            raise
    return results


def close_queue(q: Any) -> None:
    """Detach and close a ``multiprocessing.Queue`` so its feeder thread cannot hang ``atexit``."""
    with suppress(OSError, ValueError):
        q.cancel_join_thread()
    with suppress(OSError, ValueError):
        q.close()

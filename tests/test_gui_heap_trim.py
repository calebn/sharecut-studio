"""The served app hands freed heap back to the OS while it runs (#4461)."""

from __future__ import annotations

import asyncio
import ctypes
import subprocess
import sys
import threading
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui import heap_trim
from podcast_mcp.gui.server import create_app


def _has_malloc_trim() -> bool:
    try:
        return hasattr(ctypes.CDLL(None), "malloc_trim")
    except (OSError, TypeError):
        return False


# Its own process: the heap of a long test run is not a known starting point.
_FREE_THEN_SERVE = """
import ctypes, time
from fastapi.testclient import TestClient
from podcast_mcp.gui import heap_trim
from podcast_mcp.gui.server import create_app

def anon_mb():
    with open("/proc/self/status") as status:
        line = next(line for line in status if line.startswith("RssAnon:"))
    return int(line.split()[1]) // 1024

libc = ctypes.CDLL(None)
libc.malloc.argtypes, libc.malloc.restype = [ctypes.c_size_t], ctypes.c_void_p
libc.free.argtypes, libc.free.restype = [ctypes.c_void_p], None
heap_trim.TRIM_INTERVAL_SEC = 0.05
app = create_app()
blocks = [libc.malloc(65536) for _ in range(3200)]
for block in blocks:
    ctypes.memset(block, 1, 65536)
# The last block stays, so free() cannot shrink the top of the heap by itself.
for block in blocks[:-1]:
    libc.free(block)
freed = anon_mb()
with TestClient(app):
    deadline = time.monotonic() + 10
    while freed - anon_mb() <= 100 and time.monotonic() < deadline:
        time.sleep(0.02)
    print(freed, anon_mb())
"""


@pytest.mark.skipif(
    not (_has_malloc_trim() and sys.platform.startswith("linux")),
    reason="needs glibc malloc_trim and /proc",
)
def test_serving_app_returns_freed_heap_to_the_os(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("MALLOC_ARENA_MAX", "MALLOC_MMAP_THRESHOLD_", "GLIBC_TUNABLES"):
        monkeypatch.delenv(name, raising=False)

    out = subprocess.run(
        [sys.executable, "-c", _FREE_THEN_SERVE],
        capture_output=True,
        text=True,
        check=True,
        timeout=50,
    ).stdout

    freed, trimmed = (int(value) for value in out.split()[-2:])
    assert freed > 180, "the frees alone gave the memory back, so the test proves nothing"
    assert freed - trimmed > 100


def _raises(error: type[Exception]) -> Any:
    def load(_name: str | None) -> Any:
        raise error

    return load


@pytest.mark.parametrize(
    "cdll",
    [lambda _name: SimpleNamespace(), _raises(OSError), _raises(TypeError)],
    ids=["no-symbol", "static-libc", "windows"],
)
def test_app_serves_where_there_is_no_malloc_trim(
    monkeypatch: pytest.MonkeyPatch, cdll: Any
) -> None:
    monkeypatch.setattr(heap_trim, "ctypes", SimpleNamespace(CDLL=cdll))

    with TestClient(create_app()) as client:
        assert client.get("/api/health").status_code == 200


def test_trims_repeat_while_serving_despite_a_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[int] = []
    third = threading.Event()

    def trim(pad: int) -> int:
        calls.append(pad)
        if len(calls) >= 3:
            third.set()
        if len(calls) == 1:
            raise RuntimeError("no thread available")
        return 1

    monkeypatch.setattr(heap_trim, "_malloc_trim", lambda: trim)
    monkeypatch.setattr(heap_trim, "TRIM_INTERVAL_SEC", 0.01)

    with TestClient(create_app()):
        assert third.wait(10)

    assert set(calls) == {0}


def test_requests_are_served_while_a_trim_is_in_flight(monkeypatch: pytest.MonkeyPatch) -> None:
    started, release, finished = threading.Event(), threading.Event(), threading.Event()
    released_in_time: list[bool] = []

    def slow_trim(_pad: int) -> int:
        started.set()
        released_in_time.append(release.wait(5))
        finished.set()
        return 1

    monkeypatch.setattr(heap_trim, "_malloc_trim", lambda: slow_trim)
    monkeypatch.setattr(heap_trim, "TRIM_INTERVAL_SEC", 0.01)

    with TestClient(create_app()) as client:
        assert started.wait(10)
        assert client.get("/api/health").status_code == 200
        release.set()
        assert finished.wait(10)

    assert released_in_time[0], "the request waited for the trim to give up"


def test_no_trim_runs_after_exit_while_the_loop_lives(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    first, again = threading.Event(), threading.Event()
    limit = sys.maxsize

    def trim(pad: int) -> int:
        calls.append(pad)
        first.set()
        if len(calls) >= limit:
            again.set()
        return 1

    monkeypatch.setattr(heap_trim, "_malloc_trim", lambda: trim)
    monkeypatch.setattr(heap_trim, "TRIM_INTERVAL_SEC", 0.01)

    async def scenario() -> None:
        nonlocal limit
        async with heap_trim.trimming():
            assert await asyncio.to_thread(first.wait, 10)
        # One trim may still be in its thread at exit; a second one means the task survived.
        limit = len(calls) + 2
        assert not await asyncio.to_thread(again.wait, 0.2), "trims went on after exit"

    asyncio.run(scenario())

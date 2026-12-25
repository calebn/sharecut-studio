from __future__ import annotations

import subprocess
import sys
from dataclasses import replace

import pytest

from podcast_mcp.util import heap, host_platform, parallel

# Free one large buffer (glibc then raises its mmap threshold past the sizes used next), ask for
# analysis threads, then free eight buffers that sit under a live allocation.
_SCRIPT = """
import numpy as np
from podcast_mcp.util import parallel

def resident_mib():
    with open("/proc/self/status") as status:
        return next(int(line.split()[1]) // 1024 for line in status if line.startswith("VmRSS"))

parallel.cpu_budget = lambda: 4
parallel.available_ram_bytes = lambda: 1 << 34
np.ones(30 << 20, dtype=np.uint8)
assert parallel.ram_bounded_workers(4, 1) == 4
before = resident_mib()
large = [np.ones(8 << 20, dtype=np.uint8) for _ in range(8)]
pin = np.ones(64 << 10, dtype=np.uint8)
del large
print(resident_mib() - before)
"""


@pytest.mark.skipif(
    host_platform.current().kernel != "linux", reason="reads /proc and tunes glibc only"
)
def test_buffers_freed_after_threaded_analysis_leave_the_process() -> None:
    done = subprocess.run(
        [sys.executable, "-c", _SCRIPT], capture_output=True, text=True, check=True, timeout=60
    )

    assert int(done.stdout) < 16


@pytest.mark.parametrize("kernel", ["darwin", "nt", "other"])
def test_other_kernels_are_left_alone(kernel: str, monkeypatch: pytest.MonkeyPatch) -> None:
    row = replace(host_platform.current(), kernel=kernel)
    monkeypatch.setattr(heap.host_platform, "current", lambda: row)
    monkeypatch.setattr(heap.ctypes, "CDLL", lambda _name: pytest.fail("loaded a C library"))

    heap.return_large_frees_to_os()


@pytest.mark.parametrize(("items", "asked"), [(1, 0), (4, 1)])
def test_only_threaded_analysis_tunes_the_allocator(
    items: int, asked: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[None] = []
    monkeypatch.setattr(parallel, "cpu_budget", lambda: 4)
    monkeypatch.setattr(parallel, "available_ram_bytes", lambda: 1 << 34)
    monkeypatch.setattr(parallel, "return_large_frees_to_os", lambda: calls.append(None))

    assert parallel.ram_bounded_workers(items, 1) == items
    assert len(calls) == asked

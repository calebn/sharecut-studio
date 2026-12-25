"""What this process's C allocator keeps of the memory it frees."""

from __future__ import annotations

import ctypes

from podcast_mcp.util import host_platform

_M_MMAP_THRESHOLD = -3
# Under a memory limit, 8 MiB and up still got the run killed; 128 KiB cost more analysis time.
_MMAP_THRESHOLD_BYTES = 1 << 20


def return_large_frees_to_os() -> None:
    """Keep glibc giving each large buffer's memory back when the buffer is freed.

    glibc raises its mmap threshold (to at most 32 MiB) as large buffers are freed, and later
    buffers under it stay in the heap or in a worker thread's arena after they are freed. Threaded
    audio analysis left enough there to get a run killed under a memory limit that the serial
    pass fits. Setting the threshold holds it for the rest of the process. No-op on other C
    libraries.
    """
    if host_platform.current().kernel != "linux":
        return
    libc = ctypes.CDLL(None)
    if getattr(libc, "gnu_get_libc_version", None) is not None:
        libc.mallopt(_M_MMAP_THRESHOLD, _MMAP_THRESHOLD_BYTES)

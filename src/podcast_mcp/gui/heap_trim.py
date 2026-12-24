"""Give freed heap back to the OS while Studio runs (#4461).

glibc keeps what a render or a replaced project frees inside its arenas, so an idle server stays
large until ``malloc_trim`` is called. A libc without the symbol gets no task.
"""

from __future__ import annotations

import asyncio
import contextlib
import ctypes
import logging
from collections.abc import AsyncIterator, Callable

log = logging.getLogger(__name__)

TRIM_INTERVAL_SEC = 30.0


def _malloc_trim() -> Callable[[int], int] | None:
    """``malloc_trim`` of the running libc. The symbol decides, so no platform is asked."""
    try:
        trim = ctypes.CDLL(None).malloc_trim
    except (AttributeError, OSError, TypeError):
        # No symbol (macOS, musl), no handle (static libc), or no CDLL(None) at all (Windows).
        return None
    trim.argtypes, trim.restype = [ctypes.c_size_t], ctypes.c_int
    return trim


@contextlib.asynccontextmanager
async def trimming() -> AsyncIterator[None]:
    """Call ``malloc_trim(0)`` every ``TRIM_INTERVAL_SEC``, off the event loop."""
    trim = _malloc_trim()
    if trim is None:
        yield
        return

    async def run(trim: Callable[[int], int]) -> None:
        while True:
            await asyncio.sleep(TRIM_INTERVAL_SEC)
            try:
                await asyncio.to_thread(trim, 0)
            except Exception:
                log.warning("Could not return freed memory to the OS", exc_info=True)

    task = asyncio.create_task(run(trim), name="heap-trim")
    try:
        yield
    finally:
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task

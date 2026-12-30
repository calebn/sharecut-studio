"""How guest video gives way while a take runs: it waits between reads, and nothing is
cancelled (#6521). The live call and the host's own recording come first."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable

from podcast_mcp.services.media import DownloadCancelled
from podcast_mcp.util.object_store import ObjectHead, ObjectRange, StoredObjects

#: Bytes a second that hashing and copying on this computer may read while a take runs.
LOCAL_RATE = 64 * 1024**2
#: One connection and ranges of this size while a take runs. A range comes in as fast as the
#: line allows until the receive buffer is full, however slowly it is read, so a large one
#: fills the line's queue and delays the call.
LIVE_RANGE_BYTES = 256 * 1024
#: How often a download looks at the free space, in bytes read.
CHECK_BYTES = 32 * 1024**2
#: The longest one sleep, so that a new rate or a cancel is soon heard.
SLICE_SEC = 0.5


class Pacer:
    """Called after each read with its size; returns once the rate allows the next one, or raises
    ``DownloadCancelled`` when *cancel* says so while it waits.

    *rate* gives bytes a second at this moment: None is no limit, 0 is none for now. Time
    that nothing was read in is not saved up. Calls from several threads share the rate.
    """

    def __init__(
        self,
        rate: Callable[[], float | None],
        *,
        cancel: Callable[[], bool],
        took: Callable[[int], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._rate = rate
        self._cancel = cancel
        self._took = took
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._credit = 0.0
        self._at = clock()

    def __call__(self, count: int) -> None:
        with self._lock:
            if self._took is not None:
                self._took(count)
            spent = False
            while True:
                rate = self._rate()
                now = self._clock()
                if rate is None:
                    self._credit, self._at = 0.0, now
                    return
                self._credit += (now - self._at) * rate
                self._at = now
                if not spent:
                    self._credit = min(self._credit, count) - count
                    spent = True
                # Under a byte short is paid.
                if self._credit > -1:
                    return
                # Only a wait is cut short: what need not wait ends as it would without this.
                if self._cancel():
                    raise DownloadCancelled("The download was cancelled.")
                self._sleep(min(SLICE_SEC, -self._credit / rate) if rate > 0 else SLICE_SEC)


def watching(
    pace: Callable[[int], None], check: Callable[[], None], *, every: int | None = None
) -> Callable[[int], None]:
    """*pace*, with *check* run after each *every* bytes."""
    lock = threading.Lock()
    since = 0

    def read(count: int) -> None:
        nonlocal since
        pace(count)
        with lock:
            since += count
            due = since >= (every or CHECK_BYTES)
            if due:
                since = 0
        if due:
            check()

    return read


class CancellableObjects:
    """The staged objects, read until *cancel* says stop."""

    def __init__(
        self, client: StoredObjects, cancel: Callable[[], bool], on_read: Callable[[int], None]
    ) -> None:
        self._client = client
        self._cancel = cancel
        self._on_read = on_read

    def get_range(
        self,
        object_key: str,
        start: int,
        end: int,
        *,
        if_match: str,
        into: memoryview,
        on_read: Callable[[int], None] | None = None,
    ) -> ObjectRange:
        if self._cancel():
            raise DownloadCancelled("The download was cancelled.")
        return self._client.get_range(
            object_key, start, end, if_match=if_match, into=into, on_read=on_read or self._on_read
        )

    def head_object(self, object_key: str) -> ObjectHead | None:
        return self._client.head_object(object_key)

    def delete_object(self, object_key: str) -> None:
        self._client.delete_object(object_key)


__all__ = [
    "CHECK_BYTES",
    "LIVE_RANGE_BYTES",
    "LOCAL_RATE",
    "SLICE_SEC",
    "CancellableObjects",
    "Pacer",
    "watching",
]

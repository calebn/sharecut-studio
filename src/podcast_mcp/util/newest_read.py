"""Share a slow read of something that keeps changing between everyone who asks for it."""

from __future__ import annotations

import threading
from collections.abc import Callable, Hashable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Generic, TypeVar

_K = TypeVar("_K", bound=Hashable)
_V = TypeVar("_V")


@dataclass(slots=True, eq=False)
class _Read(Generic[_V]):
    state: Hashable
    run: Callable[[], _V]
    answer: Future[_V] = field(init=False)


class NewestRead(Generic[_K, _V]):
    """At most one read runs and one waits for each key, however often it is asked for.

    Whoever asks for the state that is being read gets that answer. For any other state one
    read waits, which answers everyone who came meanwhile: a read looks at the thing when it
    starts, so it never gives something older than what they asked for. Nothing is kept once
    it is answered, and no lock is held while a read runs.
    """

    def __init__(self, name: str) -> None:
        # One thread, since reads that compute in Python only slow each other down.
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix=name)
        self._lock = threading.Lock()
        self._running: dict[_K, _Read[_V]] = {}
        self._waiting: dict[_K, _Read[_V]] = {}

    def ask(self, key: _K, state: Hashable, read: Callable[[], _V]) -> Future[_V]:
        """The answer of *read*, or of another for *key* that is as new as *state*."""
        with self._lock:
            running = self._running.get(key)
            if running is not None and running.state == state:
                return running.answer
            waiting = self._waiting.get(key)
            if waiting is not None:
                waiting.state = state
                return waiting.answer
            asked = _Read(state, read)
            # First, so that nobody waits for a read that this computer had no thread for.
            asked.answer = self._pool.submit(self._run, key, asked)
            self._waiting[key] = asked
            return asked.answer

    def drop_waiting(self) -> None:
        """Cancel the reads that have not begun, so that quitting doesn't wait for them."""
        with self._lock:
            for asked in self._waiting.values():
                asked.answer.cancel()
            self._waiting.clear()

    def _run(self, key: _K, asked: _Read[_V]) -> _V:
        with self._lock:
            if self._waiting.get(key) is asked:
                del self._waiting[key]
            self._running[key] = asked
        try:
            return asked.run()
        finally:
            with self._lock:
                del self._running[key]

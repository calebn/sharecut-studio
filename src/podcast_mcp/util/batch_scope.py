"""Work shared by every step of one batch of edits, freed when the batch ends."""

from __future__ import annotations

import threading
from collections.abc import Callable, Hashable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from pathlib import Path
from typing import Any, TypeVar, cast

from podcast_mcp.util.fingerprint import file_stamp

T = TypeVar("T")
_MISSING = object()


class _ScopeStore:
    """Thread-safe key/value store for one batch scope or frozen block.

    Uses per-key single-flight events so concurrent worker threads share one
    computation for the same key while distinct keys (including nested worker
    calls spawned from inside ``make``) proceed concurrently without deadlocking.
    """

    __slots__ = ("_data", "_inflight", "_lock")

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._data: dict[Hashable, Any] = {}
        self._inflight: dict[Hashable, tuple[int, threading.Event]] = {}

    def __iter__(self) -> Iterator[Hashable]:
        with self._lock:
            keys = list(self._data)
        return iter(keys)

    def __len__(self) -> int:
        with self._lock:
            return len(self._data)

    def __contains__(self, key: object) -> bool:
        with self._lock:
            return key in self._data

    def get(self, key: Hashable, default: Any = None) -> Any:
        with self._lock:
            return self._data.get(key, default)

    def get_or_make(self, key: Hashable, make: Callable[[], T]) -> T:
        # _data is append-only while the scope lives, so a hit avoids lock overhead.
        cached = self._data.get(key, _MISSING)
        if cached is not _MISSING:
            return cast(T, cached)
        tid = threading.get_ident()
        while True:
            with self._lock:
                if key in self._data:
                    return cast(T, self._data[key])
                pending = self._inflight.get(key)
                if pending is None:
                    event = threading.Event()
                    self._inflight[key] = (tid, event)
                    owner = True
                elif pending[0] == tid:
                    return make()
                else:
                    event = pending[1]
                    owner = False
            if owner:
                try:
                    value = make()
                except BaseException:
                    with self._lock:
                        self._inflight.pop(key, None)
                        event.set()
                    raise
                with self._lock:
                    self._data[key] = value
                    self._inflight.pop(key, None)
                    event.set()
                return value
            event.wait()


# A batch scope, a frozen block, and registered extra context var values.
BatchState = tuple[
    _ScopeStore | None,
    _ScopeStore | None,
    tuple[tuple[ContextVar[Any], Any], ...],
]
_scope: ContextVar[_ScopeStore | None] = ContextVar("batch_scope", default=None)
_extra_vars: list[ContextVar[Any]] = []
# Values that batches running at the same time share; the last batch to end frees them.
_shared: dict[Hashable, Any] = {}
_shared_lock = threading.Lock()
_open_batches = 0


@contextmanager
def batch_scope() -> Iterator[None]:
    """Compute each unchanging input once while a batch of edits runs.

    A batch such as Approve all proves every cut against the same stems and the same
    workspace. Inside the scope a repeat decode of an unchanged file, the level caches built
    from it, a repeat path resolution, and each recording's identity stat are the first
    one's, so the batch pays one pass per file, not one per edit. A nested scope shares the
    outer one. Everything is freed on exit, except what :func:`shared_while_batching` holds
    for a batch still running.
    """
    if _scope.get() is not None:
        yield
        return
    global _open_batches
    token = _scope.set(_ScopeStore())
    with _shared_lock:
        _open_batches += 1
    try:
        yield
    finally:
        _scope.reset(token)
        with _shared_lock:
            _open_batches -= 1
            if not _open_batches:
                _shared.clear()


@contextmanager
def unscoped() -> Iterator[None]:
    """Run without the batch scope, so the scope keeps nothing created inside the block.

    Use this for work on a temporary file, because a cache entry keyed by the file's path
    would outlive the file.
    """
    token = _scope.set(None)
    try:
        yield
    finally:
        _scope.reset(token)


def scoped(key: Hashable, make: Callable[[], T]) -> T:
    """``make()``, or the scope's earlier result for ``key``. Outside a scope, ``make()``."""
    scope = _scope.get()
    if scope is None:
        return make()
    return scope.get_or_make(key, make)


def scoped_get(key: Hashable, default: Any = None) -> Any:
    """Return the active scope's value for ``key`` without inserting, else ``default``."""
    scope = _scope.get()
    if scope is None:
        return default
    return scope.get(key, default)


def shared_while_batching(key: Hashable, make: Callable[[], T]) -> T:
    """:func:`scoped`, but shared by batches running at once; the last to end frees it.

    For content-keyed work that an approval and its background warm would both build.
    """
    if _scope.get() is None:
        return make()
    with _shared_lock:
        if key not in _shared:
            _shared[key] = make()
        return _shared[key]


def scoped_by_file(kind: str, path: Path, extra: Hashable, make: Callable[[], T]) -> T:
    """:func:`scoped` keyed by the file's path, mtime and size, so a rewritten file misses."""
    if _scope.get() is None:
        return make()
    stamp = file_stamp(path)
    return scoped((kind, str(path), stamp.mtime_ns, stamp.size, extra), make)


def scoped_by_file_if_held(kind: str, path: Path, extra: Hashable) -> Any | None:
    """The scope's value that :func:`scoped_by_file` holds for these arguments, else ``None``.

    Never computes: a caller that can do without the value (it has a streaming path) takes
    what the batch already decoded and otherwise does its own work.
    """
    scope = _scope.get()
    if scope is None:
        return None
    try:
        stamp = file_stamp(path)
    except OSError:
        return None
    return scope.get((kind, str(path), stamp.mtime_ns, stamp.size, extra))


_frozen: ContextVar[_ScopeStore | None] = ContextVar("frozen_state", default=None)


@contextmanager
def frozen_state(*, fresh: bool = False) -> Iterator[None]:
    """Reads of project state inside this block may be shared; the caller promises not to mutate it.

    Proving one cut reads the same stems dozens of times before anything changes, and
    each read fingerprints a track whose clips have not moved. A block that only reads the
    project lets those repeats share the first result; leaving the block drops them, so the
    next mutation is never read through a stale entry. A nested block shares the outer one
    unless it marks a separate observation with ``fresh=True``.
    """
    if not fresh and _frozen.get() is not None:
        yield
        return
    token = _frozen.set(_ScopeStore())
    try:
        yield
    finally:
        _frozen.reset(token)


def frozen(key: Hashable, make: Callable[[], T], *, keep: object = None) -> T:
    """``make()``, or this read-only block's earlier result for ``key``. Outside a block, ``make()``.

    ``keep`` is held with the result so an object whose ``id`` is in ``key`` cannot be freed
    and have its id reused while the entry lives.
    """
    block = _frozen.get()
    if block is None:
        return make()
    return cast(T, block.get_or_make(key, lambda: (keep, make()))[1])


def carry_context_var(var: ContextVar[Any]) -> None:
    """Register an extra ``ContextVar`` whose non-``None`` value is carried into workers."""
    with _shared_lock:
        if var not in _extra_vars:
            _extra_vars.append(var)


@contextmanager
def carried(state: BatchState) -> Iterator[None]:
    """Run a worker thread inside the caller's batch scope, frozen block, and extra context vars.

    A thread pool starts its threads in an empty context, so without this the pool's work
    would pay for every decode and path resolution the caller's scope already shares.
    """
    scope, block, extras = state
    tokens: list[tuple[ContextVar[Any], Token[Any]]] = []
    try:
        if scope is not None:
            tokens.append((_scope, _scope.set(scope)))
        if block is not None:
            tokens.append((_frozen, _frozen.set(block)))
        for var, val in extras:
            tokens.append((var, var.set(val)))
        yield
    finally:
        for var, token in reversed(tokens):
            var.reset(token)


def snapshot() -> BatchState:
    """The caller's current batch scope, frozen block, and extra context vars, for :func:`carried`."""
    with _shared_lock:
        extra_vars = tuple(_extra_vars)
    extras = tuple((var, val) for var in extra_vars if (val := var.get()) is not None)
    return _scope.get(), _frozen.get(), extras

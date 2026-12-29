"""Workspace-scoped SQLite store caching, operation pins, and clean cache drain."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path
from typing import TypeVar, cast
from weakref import WeakKeyDictionary, WeakValueDictionary

from podcast_mcp.models.episode import EPISODE_PROJECT_FILENAME
from podcast_mcp.services.app import assert_workspace_admitted, normalize_workspace_path
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.workspace_admission import WorkspaceRef, operation

_StoreT = TypeVar("_StoreT")
_DRAIN_CANCEL_STEP_SEC = 0.05


def _workspace_root(workspace: WorkspaceRef | Path | None) -> Path | None:
    if workspace is None:
        return None
    raw = workspace.path if isinstance(workspace, WorkspaceRef) else workspace
    return normalize_workspace_path(raw)


@contextmanager
def _track_store_op(workspace: WorkspaceRef | Path | None) -> Iterator[None]:
    root = _workspace_root(workspace)
    if root is None:
        yield
        return
    raw_depths = getattr(_THREAD_STORE_OPS, "depths", None)
    if raw_depths is None:
        depths: dict[Path, int] = {}
        _THREAD_STORE_OPS.depths = depths
    else:
        depths = cast("dict[Path, int]", raw_depths)
    prev_depth = depths.get(root, 0)
    with _STORE_CACHE_LOCK:
        if prev_depth == 0:
            assert_workspace_admitted(root)
        _ACTIVE_STORE_OPS[root] = _ACTIVE_STORE_OPS.get(root, 0) + 1
    depths[root] = prev_depth + 1
    try:
        yield
    finally:
        if prev_depth == 0:
            depths.pop(root, None)
        else:
            depths[root] = prev_depth
        with _STORE_CACHE_LOCK:
            remaining = _ACTIVE_STORE_OPS.get(root, 1) - 1
            if remaining <= 0:
                _ACTIVE_STORE_OPS.pop(root, None)
                _STORE_ACTIVITY_COND.notify_all()
            else:
                _ACTIVE_STORE_OPS[root] = remaining


def register_workspace_store(store: object, workspace: WorkspaceRef | Path | None) -> None:
    """Remember a live SQLite store under ``workspace`` so drain closes uncached owners too."""
    root = _workspace_root(workspace)
    if root is None:
        return
    with _STORE_CACHE_LOCK:
        _LIVE_STORES[store] = root


class StoreCachePin:
    """Hold a workspace's cached SQLite stores open until released."""

    def __init__(self, paths: tuple[Path, ...]) -> None:
        self._paths = paths
        self._released = False

    def release(self) -> None:
        with _STORE_CACHE_LOCK:
            if self._released:
                return
            self._released = True
            for path in self._paths:
                current = _PINNED_STORES.get(path)
                if current is None:
                    continue
                count, stores = current
                if count == 1:
                    del _PINNED_STORES[path]
                else:
                    _PINNED_STORES[path] = (count - 1, stores)
            _STORE_ACTIVITY_COND.notify_all()


def pin_cached_stores(paths: Iterable[Path]) -> StoreCachePin:
    """Pin cached stores for ``paths`` against GC eviction while held."""
    resolved = tuple(dict.fromkeys(path.resolve() for path in paths))
    with _STORE_CACHE_LOCK:
        for path in resolved:
            ws = _workspace_root(store_workspace(path, None))
            if ws is not None:
                assert_workspace_admitted(ws)
        for path in resolved:
            current = _PINNED_STORES.get(path)
            if current is not None:
                _PINNED_STORES[path] = (current[0] + 1, current[1])
                continue
            stores = {
                id(store): store for key, store in list(_STORE_CACHE.items()) if key[0] == path
            }
            _PINNED_STORES[path] = (1, stores)
    return StoreCachePin(resolved)


def store_workspace(
    db_path: Path, workspace_ref: WorkspaceRef | Path | None
) -> WorkspaceRef | Path | None:
    """Identify explicitly bound stores and path-only workspace SQLite callers."""
    if workspace_ref is not None:
        return workspace_ref
    session = db_path.parent
    if session.name == "session" and session.parent.name == "artifacts":
        return session.parent.parent
    return None


def store_operation(
    workspace: WorkspaceRef | Path | None,
) -> AbstractContextManager[WorkspaceRef | None]:
    """Admit one workspace store operation when ``workspace`` is bound."""
    return operation(workspace) if workspace is not None else nullcontext()


@contextmanager
def open_store_operation(
    db_path: Path, workspace_ref: WorkspaceRef | Path | None
) -> Iterator[WorkspaceRef | None]:
    """Track an opening SQLite operation and return the admitted WorkspaceRef if any."""
    workspace = store_workspace(db_path, workspace_ref)
    with _track_store_op(workspace), store_operation(workspace) as admitted:
        if isinstance(workspace_ref, WorkspaceRef):
            yield workspace_ref
        elif admitted is not None and (admitted.path / EPISODE_PROJECT_FILENAME).is_file():
            yield WorkspaceRef(admitted.path, admitted.generation, EPISODE_PROJECT_FILENAME)
        else:
            yield admitted


@contextmanager
def store_access(workspace_ref: WorkspaceRef | None, lock: threading.RLock) -> Iterator[None]:
    """Acquire active-op tracking, workspace admission, and the store's re-entrant lock."""
    with _track_store_op(workspace_ref), store_operation(workspace_ref), lock:
        yield


def cached_store(
    path: Path,
    *,
    kind: str,
    variant: str = "",
    factory: Callable[[], _StoreT],
    create: bool = True,
    workspace_ref: WorkspaceRef | Path | None = None,
) -> _StoreT | None:
    """Return a cached workspace-admitted SQLite store instance, creating when allowed."""
    workspace = store_workspace(path, workspace_ref)
    if not create and isinstance(workspace, Path) and not workspace.is_dir():
        return None
    with _track_store_op(workspace), store_operation(workspace) as admitted:
        resolved = path.resolve()
        key = (resolved, kind, variant, admitted)
        with _STORE_CACHE_LOCK:
            store = _STORE_CACHE.get(key)
            if store is None:
                if not create and not resolved.is_file():
                    return None
                store = factory()
                _STORE_CACHE[key] = store
                root = _workspace_root(admitted or workspace)
                if root is not None:
                    _LIVE_STORES[store] = root
                pinned = _PINNED_STORES.get(resolved)
                if pinned is not None:
                    pinned[1][id(store)] = store
            return cast(_StoreT, store)


def drop_cached_stores_for_tests(*, kind: str, variant: str | None = None) -> list[object]:
    """Close and evict cached stores matching ``kind`` (and optional ``variant``) for tests."""
    with _STORE_CACHE_LOCK:
        keys = [
            key
            for key in list(_STORE_CACHE)
            if key[1] == kind and (variant is None or key[2] == variant)
        ]
        if any(_PINNED_STORES.get(key[0]) for key in keys):
            raise RuntimeError("cannot drop cached stores while a workspace is pinned")
        stores = [_STORE_CACHE.pop(key) for key in keys]
    for store in stores:
        close = getattr(store, "close", None)
        if close is not None:
            close()
    return stores


def drop_cached_stores_under(workspace: Path) -> None:
    """Close and forget the cached stores of one workspace's files, so none holds them open.

    Pinned stores go too: after a move their path is stale, so no owner can keep using them.
    """
    root = normalize_workspace_path(workspace)
    with _STORE_CACHE_LOCK:
        keys = [
            key
            for key in list(_STORE_CACHE)
            if normalize_workspace_path(key[0]).is_relative_to(root)
        ]
        stores = [_STORE_CACHE.pop(key, None) for key in keys]
    for store in stores:
        close = getattr(store, "close", None)
        if close is not None:
            close()


def _has_active_pins_under(root: Path) -> bool:
    return any(
        normalize_workspace_path(pin_path).is_relative_to(root) for pin_path in _PINNED_STORES
    )


def wait_store_operations_idle(
    workspace: Path,
    *,
    deadline: float,
    cancel_check: Callable[[], bool] | None = None,
) -> bool:
    """Wait until every in-flight SQLite store operation under ``workspace`` finishes."""
    root = normalize_workspace_path(workspace)
    with _STORE_CACHE_LOCK:
        while _ACTIVE_STORE_OPS.get(root, 0) > 0:
            if cancel_check is not None and cancel_check():
                raise CancelledProgress("cancelled while waiting for SQLite store operations")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            step = remaining if cancel_check is None else min(remaining, _DRAIN_CANCEL_STEP_SEC)
            _STORE_ACTIVITY_COND.wait(timeout=step)
        return True


def drain_cached_stores_under(
    workspace: Path,
    *,
    deadline: float,
    cancel_check: Callable[[], bool] | None = None,
) -> bool:
    """Wait for all pins and active SQLite ops under ``workspace`` to finish, then close cleanly.

    Returns ``False`` if any pin or active store operation remains when ``deadline`` expires,
    leaving connections untouched instead of force-closing an in-flight transaction.
    """
    root = normalize_workspace_path(workspace)
    with _STORE_CACHE_LOCK:
        while _ACTIVE_STORE_OPS.get(root, 0) > 0 or _has_active_pins_under(root):
            if cancel_check is not None and cancel_check():
                raise CancelledProgress("cancelled while draining workspace SQLite stores")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            step = remaining if cancel_check is None else min(remaining, _DRAIN_CANCEL_STEP_SEC)
            _STORE_ACTIVITY_COND.wait(timeout=step)

        keys = [
            key
            for key in list(_STORE_CACHE)
            if normalize_workspace_path(key[0]).is_relative_to(root)
        ]
        by_id: dict[int, object] = {}
        for key in keys:
            store = _STORE_CACHE.pop(key, None)
            if store is not None:
                by_id[id(store)] = store
        for store, owner_root in list(_LIVE_STORES.items()):
            if owner_root == root or owner_root.is_relative_to(root):
                by_id[id(store)] = store
                _LIVE_STORES.pop(store, None)
        stores = list(by_id.values())

    for store in stores:
        close = getattr(store, "close", None)
        if close is not None:
            close()
    return True


_STORE_CACHE: WeakValueDictionary[tuple[Path, str, str, WorkspaceRef | None], object] = (
    WeakValueDictionary()
)
_STORE_CACHE_LOCK = threading.RLock()
_STORE_ACTIVITY_COND = threading.Condition(_STORE_CACHE_LOCK)
_PINNED_STORES: dict[Path, tuple[int, dict[int, object]]] = {}
_ACTIVE_STORE_OPS: dict[Path, int] = {}
_LIVE_STORES: WeakKeyDictionary[object, Path] = WeakKeyDictionary()
_THREAD_STORE_OPS = threading.local()

"""Bridge other processes' sync.db / document.db writes into this process's hub (#695).

Stdio ``podcast-mcp``, the ``podcast session`` / ``podcast play`` CLIs and
``podcast record land`` journal rows into the shared ``artifacts/session/`` stores,
but their hub publish reaches their own, empty hub. While at least one GUI socket
(host ``/api/host/ws``, guest ``/daw/ws``) holds a lease on
a workspace, one daemon thread polls both journals' ``server_seq`` every
``CROSS_PROCESS_POLL_S`` (a parse-free read, the same one the meta routes use) and
republishes rows this process did not publish itself
(``SessionHub.unpublished_seqs``) through the services' ``publish_cross_process_head``.
No lease, no thread.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import threading
import time
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from anyio import CancelScope

from podcast_mcp.services.app import (
    ProjectWorkspace,
    WorkspaceQuiescingError,
    is_workspace_admitting,
    normalize_workspace_path,
)
from podcast_mcp.services.document_sync import (
    DocumentSyncService,
    document_db_path,
    document_hub_key,
    document_server_seq_at,
)
from podcast_mcp.services.session_sync import (
    SessionSyncService,
    StoreCachePin,
    get_hub,
    pin_cached_stores,
    session_server_seq_at,
    sync_db_path,
)
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.workspace_admission import WorkspaceRef, operation, project_ref

log = logging.getLogger(__name__)
_BACKGROUND_RELEASES: set[asyncio.Task[None]] = set()

CROSS_PROCESS_POLL_S = 0.5
"""Watcher cadence: another process's journal write reaches open tabs within about this long.

Costs two single-row reads per tick per workspace with an open socket (none without one);
a host holding hundreds of workspaces open would want per-workspace backoff or one
shared probe."""

_PUBLISH_ATTEMPTS = 3
"""Ticks a failing cross-process publish is tried on before its rows are left to the sanity poll."""


@dataclass
class _Plane:
    """One journal the watcher follows."""

    name: str
    hub_key: str
    read_seq: Callable[[], int | None]
    publish_head: Callable[[int | None], Mapping[str, Any] | None]
    seen: int | None = None
    failures: int = 0

    def baseline(self) -> None:
        self.seen = self.read_seq()

    def poll(self) -> Mapping[str, Any] | None:
        current = self.read_seq()
        if current is None:  # unreadable this tick; best_effort_meta logged it
            return None
        after = self.seen
        if current == after:
            return None
        self.seen = current
        if current == 0:
            return None
        # after is None when the baseline read failed: publish_head checks the head alone.
        if not get_hub().unpublished_seqs(self.hub_key, after, current):
            return None  # every row since the last tick was written and published here
        try:
            event = self.publish_head(after)
        except Exception:
            self.failures += 1
            if self.failures < _PUBLISH_ATTEMPTS:
                self.seen = after  # retry these rows on the next tick
            else:
                self.failures = 0  # give up; the sanity poll converges the tabs
            raise
        self.failures = 0
        return event


_STOP_JOIN_SEC = 1.0
_DRAIN_CANCEL_STEP_SEC = 0.05


class CrossProcessWatcher:
    """Polls one workspace's two journals on a daemon thread until ``stop``."""

    def __init__(self, ws: ProjectWorkspace, *, interval: float) -> None:
        project = ws.project
        self._project_path = ws.path
        self._workspace_dir = normalize_workspace_path(project.workspace_path())
        self._workspace = project_ref(project)
        self._interval = interval
        self._stop = threading.Event()
        self._start_cond = threading.Condition()
        self._starting = False
        self._started = False
        self._exit_lock = threading.Lock()
        self._on_exit: list[Callable[[], None]] = []
        self._exited = False
        self._document: DocumentSyncService | None = None
        self._project = project
        self._session_hub_key = str(project.workspace_path().resolve())
        self._approval_fp: str | None = None
        session = SessionSyncService(project)
        self.planes = (
            _Plane(
                "session",
                str(project.workspace_path()),
                lambda: session_server_seq_at(sync_db_path(project), workspace_ref=self._workspace),
                session.publish_cross_process_head,
            ),
            _Plane(
                "document",
                document_hub_key(project),
                lambda: document_server_seq_at(
                    document_db_path(project), workspace_ref=self._workspace
                ),
                self._publish_document_head,
            ),
        )
        self._thread = threading.Thread(target=self._run, name="cross-process-sync", daemon=True)

    def start(self) -> None:
        """Baseline both planes, then start polling. Idempotent; blocking (store reads)."""
        with self._start_cond:
            while self._starting:
                self._start_cond.wait()
            if self._started:
                return
            if not is_workspace_admitting(self._workspace_dir):
                raise WorkspaceQuiescingError(workspace=self._workspace_dir)
            if self._stop.is_set():
                return
            self._starting = True
        started = False
        try:
            with operation(self._workspace):
                for plane in self.planes:
                    if not is_workspace_admitting(self._workspace_dir):
                        raise WorkspaceQuiescingError(workspace=self._workspace_dir)
                    if self._stop.is_set():
                        return
                    plane.baseline()
                self._approval_fp = self._read_approval_fingerprint()
                with self._start_cond:
                    if not is_workspace_admitting(self._workspace_dir):
                        raise WorkspaceQuiescingError(workspace=self._workspace_dir)
                    if self._stop.is_set():
                        return
                    if not self._started:
                        self._thread.start()
                        self._started = True
                        started = True
        finally:
            with self._start_cond:
                self._starting = False
                self._start_cond.notify_all()
            if not started and self._stop.is_set():
                self.close_stores()
                self._fire_exit_callbacks()

    def stop(self) -> None:
        """Ask the thread to exit after its current tick (non-blocking)."""
        self._stop.set()

    def is_alive(self) -> bool:
        """True while the polling thread is still running."""
        return self._started and self._thread.is_alive()

    def is_active(self) -> bool:
        """True while ``start()`` is in flight or the polling thread is alive."""
        with self._start_cond:
            return self._starting or (self._started and self._thread.is_alive())

    def close_stores(self) -> None:
        """Release cached service/store references held by this watcher."""
        self._document = None

    def add_exit_callback(self, callback: Callable[[], None]) -> None:
        """Run ``callback`` once the watcher thread has exited (immediately if already dead)."""
        run_now = False
        with self._exit_lock:
            if self._exited or (not self._starting and not self.is_alive()):
                run_now = True
            else:
                self._on_exit.append(callback)
        if run_now:
            callback()

    def _fire_exit_callbacks(self) -> None:
        with self._exit_lock:
            self._exited = True
            callbacks = list(self._on_exit)
            self._on_exit.clear()
        for callback in callbacks:
            with contextlib.suppress(Exception):
                callback()

    def join(self, timeout: float | None = None) -> None:  # tests
        deadline = None if timeout is None else time.monotonic() + max(0.0, timeout)
        with self._start_cond:
            while self._starting:
                if deadline is None:
                    self._start_cond.wait()
                else:
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        return
                    self._start_cond.wait(timeout=remaining)
            started = self._started
        if started:
            if deadline is None:
                self._thread.join()
            else:
                remaining = deadline - time.monotonic()
                if remaining > 0:
                    self._thread.join(timeout=remaining)

    def wait_stopped(
        self, *, deadline: float, cancel_check: Callable[[], bool] | None = None
    ) -> bool:
        """Wait until ``start()`` and the polling thread have exited before ``deadline``."""
        with self._start_cond:
            while self._starting:
                if cancel_check is not None and cancel_check():
                    raise CancelledProgress("cancelled while draining cross-process watcher")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                step = remaining if cancel_check is None else min(remaining, _DRAIN_CANCEL_STEP_SEC)
                self._start_cond.wait(timeout=step)
            started = self._started

        if started:
            while self._thread.is_alive():
                if cancel_check is not None and cancel_check():
                    raise CancelledProgress("cancelled while draining cross-process watcher")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                step = remaining if cancel_check is None else min(remaining, _DRAIN_CANCEL_STEP_SEC)
                self._thread.join(timeout=step)
        return not self.is_alive()

    def tick(self) -> None:
        if self._stop.is_set() or not is_workspace_admitting(self._workspace_dir):
            return
        hub = get_hub()
        if all(hub.listener_count(plane.hub_key) == 0 for plane in self.planes):
            return  # nothing subscribed (e.g. a socket between unsubscribe and release)
        for plane in self.planes:
            if self._stop.is_set() or not is_workspace_admitting(self._workspace_dir):
                return
            try:
                plane.poll()
            except WorkspaceQuiescingError:
                return
            except Exception:
                log.warning(
                    "Cross-process %s sync failed for %s; tabs fall back to the sanity poll",
                    plane.name,
                    self._project_path,
                    exc_info=True,
                )
        self._poll_live_approvals(hub)

    def _read_approval_fingerprint(self) -> str | None:
        from podcast_mcp.services.collaboration import LiveApprovalService

        try:
            return LiveApprovalService.sync_fingerprint(
                self._project, workspace_ref=self._workspace
            )
        except WorkspaceQuiescingError:
            raise
        except Exception:
            log.debug(
                "Cross-process live approval fingerprint failed for %s",
                self._project_path,
                exc_info=True,
            )
            return self._approval_fp

    def _poll_live_approvals(self, hub: Any) -> None:
        if self._stop.is_set() or not is_workspace_admitting(self._workspace_dir):
            return
        if hub.listener_count(self._session_hub_key) == 0:
            return
        try:
            current = self._read_approval_fingerprint()
        except WorkspaceQuiescingError:
            return
        if current != self._approval_fp:
            self._approval_fp = current
            hub.publish(
                self._session_hub_key,
                {
                    "type": "ReviewApprovalChanged",
                    "at": datetime.now(UTC).isoformat(),
                },
            )

    def _publish_document_head(self, after: int | None) -> Mapping[str, Any] | None:
        with operation(self._workspace):
            if self._document is None:
                self._document = DocumentSyncService.open(self._project_path)
            return self._document.publish_cross_process_head(after)

    def _run(self) -> None:
        try:
            while not self._stop.wait(self._interval):
                self.tick()
        finally:
            self.close_stores()
            self._fire_exit_callbacks()


@dataclass
class _Entry:
    watcher: CrossProcessWatcher
    cache_pin: StoreCachePin
    workspace: WorkspaceRef
    refs: int = 0


class CrossProcessLease:
    """One socket's hold on a workspace watcher; ``release`` is idempotent and never raises."""

    def __init__(
        self, bridge: CrossProcessBridge | None, key: str, watcher: CrossProcessWatcher | None
    ) -> None:
        self._bridge = bridge
        self._key = key
        self._watcher = watcher

    def release(self) -> None:
        bridge, self._bridge = self._bridge, None
        if bridge is not None and self._watcher is not None:
            bridge.release(self._key, self._watcher)


class CrossProcessBridge:
    """Refcounted watchers, one per workspace with at least one leased socket."""

    def __init__(self, *, interval: float | None = None) -> None:
        self._interval = interval
        self._lock = threading.Lock()
        self._entries: dict[str, _Entry] = {}
        self._detached: list[_Entry] = []

    def acquire(self, ws: ProjectWorkspace) -> CrossProcessLease:
        """Lease the watcher for ``ws`` (starting it on first use). Blocking: call from a
        worker thread, after subscribing to the hub and before reading the hello snapshot,
        so a write between the two is either in the snapshot or published. Never raises: a
        failure logs and returns a no-op lease (tabs keep the 30 s sanity poll)."""
        key: str | None = None
        watcher: CrossProcessWatcher | None = None
        retired: _Entry | None = None
        try:
            workspace_dir = ws.project.workspace_path()
            key = str(workspace_dir)
            if not is_workspace_admitting(workspace_dir):
                log.debug("Refusing cross-process watcher acquire while %s is quiescing", ws.path)
                return CrossProcessLease(None, key, None)
            with operation(project_ref(ws.project)) as workspace, self._lock:
                if not is_workspace_admitting(workspace_dir):
                    log.debug(
                        "Refusing cross-process watcher acquire while %s is quiescing", ws.path
                    )
                    return CrossProcessLease(None, key, None)
                entry = self._entries.get(key)
                if entry is not None and entry.workspace != workspace:
                    retired = self._entries.pop(key)
                    retired.watcher.stop()
                    entry = None
                if entry is None:
                    project = ws.project
                    cache_pin = pin_cached_stores(
                        (sync_db_path(project), document_db_path(project))
                    )
                    interval = (
                        self._interval if self._interval is not None else CROSS_PROCESS_POLL_S
                    )
                    try:
                        entry = _Entry(
                            CrossProcessWatcher(ws, interval=interval), cache_pin, workspace
                        )
                    except Exception:
                        cache_pin.release()
                        raise
                    self._entries[key] = entry
                entry.refs += 1
                watcher = entry.watcher
            watcher.start()
        except WorkspaceQuiescingError:
            log.debug("Cross-process watcher acquire deferred while %s is quiescing", ws.path)
            if key is not None and watcher is not None:
                self.release(key, watcher)
            return CrossProcessLease(None, key or "", None)
        except Exception:
            log.warning(
                "Could not watch %s for cross-process writes; tabs fall back to the sanity poll",
                ws.path,
                exc_info=True,
            )
            if key is not None and watcher is not None:
                self.release(key, watcher)
            return CrossProcessLease(None, key or "", None)
        finally:
            if retired is not None:
                retired.watcher.join(timeout=_STOP_JOIN_SEC)
                retired.watcher.close_stores()
                retired.cache_pin.release()
        return CrossProcessLease(self, key, watcher)

    def release(self, key: str, watcher: CrossProcessWatcher) -> None:
        entry: _Entry | None = None
        with self._lock:
            entry = self._entries.get(key)
            if entry is None or entry.watcher is not watcher:
                return
            entry.refs -= 1
            if entry.refs > 0:
                return
            del self._entries[key]
        watcher.stop()
        watcher.join()
        watcher.close_stores()
        entry.cache_pin.release()

    def drain_workspace(
        self,
        key: str,
        *,
        deadline: float,
        cancel_check: Callable[[], bool] | None = None,
    ) -> bool:
        """Stop the watcher for ``key``, wait until dead before ``deadline``, then release its pin."""
        target = normalize_workspace_path(key)
        matching: list[_Entry] = []
        with self._lock:
            for entry_key in list(self._entries):
                if entry_key == key or normalize_workspace_path(entry_key) == target:
                    matching.append(self._entries.pop(entry_key))
            for entry in list(self._detached):
                if entry.watcher._workspace_dir == target:
                    matching.append(entry)
        if not matching:
            return True

        for entry in matching:
            entry.watcher.stop()

        def _register_detached_cleanup(detached_entry: _Entry) -> None:
            with self._lock:
                if detached_entry not in self._detached:
                    self._detached.append(detached_entry)

            def _cleanup() -> None:
                detached_entry.watcher.close_stores()
                detached_entry.cache_pin.release()
                with self._lock, contextlib.suppress(ValueError):
                    self._detached.remove(detached_entry)

            detached_entry.watcher.add_exit_callback(_cleanup)

        all_stopped = True
        for index, entry in enumerate(matching):
            try:
                stopped = entry.watcher.wait_stopped(deadline=deadline, cancel_check=cancel_check)
            except CancelledProgress:
                for pending in matching[index:]:
                    if pending.watcher.is_active():
                        _register_detached_cleanup(pending)
                    else:
                        pending.watcher.close_stores()
                        pending.cache_pin.release()
                        with self._lock, contextlib.suppress(ValueError):
                            self._detached.remove(pending)
                raise
            if not stopped or entry.watcher.is_active():
                all_stopped = False
                _register_detached_cleanup(entry)
                continue
            entry.watcher.close_stores()
            entry.cache_pin.release()
            with self._lock, contextlib.suppress(ValueError):
                self._detached.remove(entry)
        return all_stopped

    def stop_workspace(self, key: str) -> None:
        """Stop the watcher of one workspace whatever its leases; their later releases are no-ops."""
        with self._lock:
            entry = self._entries.pop(key, None)
        if entry is None:
            return
        entry.watcher.stop()
        # A tick may be waiting on a lock the caller holds; give up the wait rather than deadlock.
        entry.watcher.join(timeout=_STOP_JOIN_SEC)
        entry.watcher.close_stores()
        entry.cache_pin.release()

    def watching(self, key: str) -> bool:
        with self._lock:
            return key in self._entries

    def stop_all(self) -> None:
        with self._lock:
            entries = list(self._entries.values())
            detached = list(self._detached)
            self._entries.clear()
            self._detached.clear()
        combined = [*entries, *detached]
        for entry in combined:
            entry.watcher.stop()
        for entry in combined:
            entry.watcher.join()
            entry.watcher.close_stores()
            entry.cache_pin.release()


_BRIDGE = CrossProcessBridge()


def cross_process_bridge() -> CrossProcessBridge:
    return _BRIDGE


def watch_cross_process_writes(ws: ProjectWorkspace) -> CrossProcessLease:
    """Lease the process-wide bridge for ``ws`` (see ``CrossProcessBridge.acquire``)."""
    return _BRIDGE.acquire(ws)


@contextlib.asynccontextmanager
async def cross_process_lease(ws: ProjectWorkspace) -> AsyncIterator[None]:
    """Hold a bridge lease on ``ws`` for the ``async with`` body (#695).

    Enter it after ``hub.subscribe(...)`` and before reading the hello snapshot. It
    acquires off the event loop and releases in its own ``finally``, so a raising
    cleanup step, or a cancellation mid-acquire, never pins the workspace watcher.
    """
    acquiring = asyncio.ensure_future(asyncio.to_thread(watch_cross_process_writes, ws))
    try:
        lease = await asyncio.shield(acquiring)
    except asyncio.CancelledError:
        acquiring.add_done_callback(_release_late_lease)
        raise
    try:
        yield
    finally:
        releasing = asyncio.ensure_future(asyncio.to_thread(lease.release))
        _BACKGROUND_RELEASES.add(releasing)
        releasing.add_done_callback(_BACKGROUND_RELEASES.discard)
        cancelled = False
        with CancelScope(shield=True):
            while not releasing.done():
                try:
                    await asyncio.shield(releasing)
                except asyncio.CancelledError:
                    cancelled = True
        if cancelled:
            if not releasing.cancelled():
                releasing.exception()
            raise asyncio.CancelledError


def _release_late_lease(acquiring: asyncio.Future[CrossProcessLease]) -> None:
    """Release a lease whose acquire finished after the socket task was cancelled."""
    if not acquiring.cancelled() and acquiring.exception() is None:
        task = asyncio.create_task(asyncio.to_thread(acquiring.result().release))
        _BACKGROUND_RELEASES.add(task)
        task.add_done_callback(_BACKGROUND_RELEASES.discard)

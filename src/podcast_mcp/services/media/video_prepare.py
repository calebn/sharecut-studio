"""Background preparation of camera previews: sprites, then proxies outward from the playhead (#6034).

One worker thread per process, alive only while there is work, builds one asset at a time at a
lower CPU priority. It takes turns between cameras, so every angle gets a preview near the playhead
before any angle is finished. What is built is always read back from the cache; the queue only
remembers what is running and what stopped, so a restart loses nothing.

A camera or b-roll that the project no longer shows is dropped before its next asset, whatever
took it out.

Each asset holds the workspace lease and the camera's lock on previews for that asset alone. A
full-resolution still has a lock of its own and waits for none of them. A cancel, a Move (`drain`) and a Duplicate
(`paused`) end that run instead of waiting for it.
"""

from __future__ import annotations

import logging
import threading
import time
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from podcast_mcp.models import load_project
from podcast_mcp.models.episode import project_file_path
from podcast_mcp.services.app import is_workspace_warmup_suspended, normalize_workspace_path
from podcast_mcp.services.media._video_proxies_build import CameraVideoSource
from podcast_mcp.services.media.video_clip_previews import project_preview_quick_fps
from podcast_mcp.services.media.video_proxies import NO_ROOM_CODES, VideoProxyService
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.fingerprint import FileStamp, file_stamp
from podcast_mcp.util.process import low_priority
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.project_state import render_cancel_scope
from podcast_mcp.util.workspace_admission import (
    StaleWorkspaceError,
    WorkspaceAuthorityError,
    WorkspaceBusyError,
    WorkspaceRef,
    operation,
)

log = logging.getLogger(__name__)

PrepareState = Literal["idle", "building", "ready", "failed", "cancelled"]

MAX_CONSECUTIVE_FAILURES = 3  # a missing file or encoder fails every asset; do not try them all
ROOM_CHECK_EVERY = 20  # built assets between cache budget checks
LEASE_TIMEOUT_SEC = 1.0
BUSY_RETRY_SEC = 1.0
STOP_JOIN_SEC = 10.0
PAUSE_WAIT_SEC = 10.0


@dataclass(frozen=True, slots=True)
class CameraPrepareStatus:
    """How much of one camera's previews exist, and what the queue is doing about the rest."""

    quick_fp: str
    state: PrepareState
    done: int
    total: int
    failed: int
    error_code: str | None


@dataclass(slots=True, eq=False)
class _Preparation:
    source: CameraVideoSource
    service: VideoProxyService
    workspace: WorkspaceRef | Path
    keep_quick_fps: tuple[str, ...]
    playhead_sec: float
    include_1080p: bool
    state: Literal["building", "failed", "cancelled"] = "building"
    failed_keys: set[str] = field(default_factory=set)
    error_code: str | None = None
    consecutive_failures: int = 0
    built: int = 0
    #: The project file that the last look for this source read.
    project_stamp: FileStamp | None = None
    #: The path and stamp of the file that the last build read.
    read: tuple[Path, FileStamp | None] | None = None
    stop: threading.Event = field(default_factory=threading.Event)


_Key = tuple[Path, str]


def _stamp_of(path: Path) -> FileStamp | None:
    try:
        return file_stamp(path)
    except OSError:
        return None


def _workspace_path(workspace: WorkspaceRef | Path) -> Path:
    return normalize_workspace_path(
        workspace.path if isinstance(workspace, WorkspaceRef) else workspace
    )


class VideoPrepareQueue:
    """Queue of cameras whose previews are being built, keyed by workspace and ``quick_fp``."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._items: OrderedDict[_Key, _Preparation] = OrderedDict()
        self._active: Path | None = None
        self._paused: Counter[Path] = Counter()
        self._thread: threading.Thread | None = None

    def request(
        self,
        service: VideoProxyService,
        sources: Sequence[CameraVideoSource],
        *,
        workspace: WorkspaceRef | Path,
        playhead_sec: float = 0.0,
        file_sec: Mapping[str, float] | None = None,
        include_1080p: bool = False,
        retry: bool = False,
        also_keep: Iterable[str] = (),
    ) -> None:
        """Prepare what *sources* still miss. Safe to repeat.

        *file_sec* gives, by ``quick_fp``, the second of a camera file to build outward from; a
        file it leaves out uses *playhead_sec*.
        *include_1080p* adds those files, last; another screen that does not ask for them leaves
        them in the queue, and `leave_out_1080p` takes them out.
        A camera already building only follows the new playhead, and b-roll what it shows by
        now. One that failed or was cancelled stays stopped until *retry*, so reopening the
        monitor never restarts it. One that ran out of room is tried again, because room may
        have appeared since, and so is one that failed on another file than it has now.
        *also_keep* names camera files outside *sources* whose previews making room must spare.
        """
        ws = _workspace_path(workspace)
        if is_workspace_warmup_suspended(ws):
            return
        keep = (*(source.quick_fp for source in sources), *also_keep)
        newest = {source.quick_fp: source for source in sources}
        missing = []
        for source in sources:
            done, total = service.preview_counts(source, include_1080p_local=include_1080p)
            if done < total:
                missing.append(source)
        files = {
            source.quick_fp: (source.source_path, _stamp_of(source.source_path))
            for source in missing
        }
        with self._cond:
            for (item_ws, fp), item in self._items.items():
                if item_ws == ws:
                    item.keep_quick_fps = keep
                    item.source = newest.get(fp, item.source)  # b-roll may show other parts by now
            for source in missing:
                key = (ws, source.quick_fp)
                near = (file_sec or {}).get(source.quick_fp, playhead_sec)
                current = self._items.get(key)
                if current is not None and current.state == "building":
                    current.playhead_sec = near
                    current.include_1080p |= include_1080p
                elif (
                    current is None
                    or retry
                    or current.error_code in NO_ROOM_CODES
                    or (current.state == "failed" and current.read != files[source.quick_fp])
                ):
                    self._items[key] = _Preparation(
                        source, service, workspace, keep, near, include_1080p
                    )
            if self._thread is None and self._building_locked():
                self._thread = threading.Thread(target=self._run, name="video-prepare", daemon=True)
                self._thread.start()
            self._cond.notify_all()  # the worker may be waiting out another workspace's pause

    def status(
        self,
        service: VideoProxyService,
        sources: Iterable[CameraVideoSource],
        *,
        workspace: WorkspaceRef | Path,
        include_1080p: bool = False,
    ) -> tuple[CameraPrepareStatus, ...]:
        """Per-camera progress, counted from the cache rather than from this process's memory.

        Counts the 1080p files only with *include_1080p*, so a screen that never plays them does
        not wait for them.
        """
        ws = _workspace_path(workspace)
        rows = []
        for source in sources:
            with self._cond:
                item = self._items.get((ws, source.quick_fp))
                state: PrepareState = item.state if item is not None else "idle"
                failed = len(item.failed_keys) if item is not None else 0
                error_code = item.error_code if item is not None else None
            done, total = service.preview_counts(source, include_1080p_local=include_1080p)
            if done == total:
                state, failed, error_code = "ready", 0, None
            rows.append(
                CameraPrepareStatus(source.quick_fp, state, done, total, failed, error_code)
            )
        return tuple(rows)

    def cancel(self, workspace: WorkspaceRef | Path) -> None:
        """Stop every camera of *workspace*, keeping what is already built."""
        ws = _workspace_path(workspace)
        with self._cond:
            for (item_ws, _fp), item in self._items.items():
                if item_ws == ws and item.state == "building":
                    item.state = "cancelled"
                    item.stop.set()
            self._cond.notify_all()

    def leave_out_1080p(self) -> None:
        """Build no more 1080p files for any project: the setting is not one project's own."""
        with self._cond:
            for item in self._items.values():
                item.include_1080p = False  # the worker leaves after the file it is on

    @contextmanager
    def paused(self, workspace: WorkspaceRef | Path) -> Iterator[None]:
        """Leave *workspace* alone for the block, then carry on where the build was.

        The running asset is stopped and built again later. For work that needs the workspace to
        itself, such as copying it.
        """
        ws = _workspace_path(workspace)
        with self._cond:
            self._paused[ws] += 1
            self._cond.wait_for(lambda: self._active != ws, PAUSE_WAIT_SEC)
        try:
            yield
        finally:
            with self._cond:
                self._paused[ws] -= 1
                if not self._paused[ws]:
                    del self._paused[ws]
                self._cond.notify_all()

    def drain(
        self,
        workspace: WorkspaceRef | Path,
        *,
        deadline: float,
        cancel_check: Callable[[], bool] | None = None,
    ) -> bool:
        """Forget *workspace* and wait until the worker has left it; ``False`` after *deadline*."""
        ws = _workspace_path(workspace)
        with self._cond:
            self._forget_locked(lambda key: key[0] == ws)
            while self._active == ws:
                if cancel_check is not None and cancel_check():
                    raise CancelledProgress("cancelled while draining video preparation")
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(remaining if cancel_check is None else min(remaining, 0.05))
        return True

    def stop(self) -> None:
        """Stop all work (Studio is closing)."""
        with self._cond:
            self._forget_locked(lambda _key: True)
            thread = self._thread
        if thread is not None:
            thread.join(STOP_JOIN_SEC)

    def _forget_locked(self, matches: Callable[[_Key], bool]) -> None:
        for key in [key for key in self._items if matches(key)]:
            self._items.pop(key).stop.set()
        self._cond.notify_all()

    def _building_locked(self) -> list[_Key]:
        return [key for key, item in self._items.items() if item.state == "building"]

    def _run(self) -> None:
        while True:
            with self._cond:
                building = self._building_locked()
                if not building:
                    self._thread = None
                    return
                key = next((key for key in building if key[0] not in self._paused), None)
                if key is None:
                    self._cond.wait()
                    continue
                item = self._items[key]
                self._items.move_to_end(key)
                self._active = key[0]
            busy = False
            try:
                self._step(key, item)
            except WorkspaceBusyError:
                busy = True
            except (StaleWorkspaceError, WorkspaceAuthorityError):
                self._settle(key, item, None)
            except CancelledProgress:
                log.debug("video preparation stopped for %s", key[1])
            except CodedValueError as exc:
                self._settle(key, item, exc.code)
            except Exception as exc:
                log.warning("video preparation failed (%s)", type(exc).__name__)
                self._settle(key, item, "video_prepare_failed")
            finally:
                with self._cond:
                    self._active = None
                    self._cond.notify_all()
                    if busy:
                        self._cond.wait(BUSY_RETRY_SEC)

    def _settle(
        self,
        key: _Key,
        item: _Preparation,
        error_code: str | None,
        *,
        gone: bool = False,
        asked_1080p: bool = True,
        asked_source: CameraVideoSource | None = None,
    ) -> None:
        """End *item*: remember a failure, forget a finished camera (the cache now shows it).

        *gone* means that the project was read without this source. *asked_1080p* and
        *asked_source* are what the last look for missing files went by.
        """
        with self._cond:
            if self._items.get(key) is not item or item.state != "building":
                return
            if gone and _stamp_of(project_file_path(key[0])) != item.project_stamp:
                return  # saved since then, such as by an undo, so look again
            if item.include_1080p and not asked_1080p:
                return  # switched on since then, so look again
            if asked_source is not None and item.source != asked_source:
                return  # other parts of the file are shown since then, so look again
            if error_code is None:
                del self._items[key]
            else:
                item.state = "failed"
                item.error_code = error_code

    @staticmethod
    def _still_shown(key: _Key, item: _Preparation) -> bool:
        """Whether the project still has the file; it is read again only after a save."""
        workspace, quick_fp = key
        project_file = project_file_path(workspace)
        stamp = _stamp_of(project_file)
        if stamp != item.project_stamp:
            project = load_project(project_file)
            item.project_stamp = stamp
            return quick_fp in project_preview_quick_fps(project, workspace)
        return True

    def _step(self, key: _Key, item: _Preparation) -> None:
        """Build the next missing asset of *item*."""
        include_1080p, source = item.include_1080p, item.source
        item.read = (source.source_path, _stamp_of(source.source_path))
        with (
            low_priority(),
            render_cancel_scope(lambda: item.stop.is_set() or key[0] in self._paused),
            operation(item.workspace, timeout=LEASE_TIMEOUT_SEC),
        ):
            if is_workspace_warmup_suspended(key[0]):
                self._settle(key, item, None)
                return
            if not self._still_shown(key, item):
                self._settle(key, item, None, gone=True)
                return
            if item.built % ROOM_CHECK_EVERY == 0:
                done, total = item.service.preview_counts(source)
                no_room = item.service.make_room(item.keep_quick_fps, keep_1080p=done == total)
                if no_room is not None:
                    self._settle(key, item, no_room)
                    return
            result = item.service.build_camera_proxies(
                source,
                playhead_sec=item.playhead_sec,
                include_1080p_local=include_1080p,
                max_jobs=1,
                skip_keys=item.failed_keys,
            )
        if result.cancelled:
            return
        outcome = next((o for o in result.outcomes if o.status != "cached"), None)
        if outcome is None:
            error_code = item.error_code if item.failed_keys else None
            self._settle(key, item, error_code, asked_1080p=include_1080p, asked_source=source)
        elif outcome.status == "built":
            item.built += 1
            item.consecutive_failures = 0
        else:
            with self._cond:
                item.failed_keys.add(outcome.asset_key)
                item.error_code = outcome.reason
                item.consecutive_failures += 1
            if item.consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                self._settle(key, item, outcome.reason)


_QUEUE = VideoPrepareQueue()


def video_prepare_queue() -> VideoPrepareQueue:
    """The process-wide queue the Studio host and a workspace move share."""
    return _QUEUE


__all__ = [
    "CameraPrepareStatus",
    "PrepareState",
    "VideoPrepareQueue",
    "video_prepare_queue",
]

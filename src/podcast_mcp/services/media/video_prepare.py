"""Background preparation of camera previews: sprites, then proxies outward from the playhead (#6034).

One worker thread per process, alive only while there is work, builds one asset at a time at a
lower CPU priority. It takes turns between cameras, so every angle gets a preview near the playhead
before any angle is finished. What is built is always read back from the cache; the queue only
remembers what is running and what stopped, so a restart loses nothing.

A camera or b-roll that the project no longer shows is dropped before its next asset, whatever
took it out.

When there is no room for every preview, the ones near the playhead win: the queue leaves out what
there is no room for, and goes on once the playhead has moved (``_video_preview_room.py``). Other
episodes give way before this one does (``video_other_episodes.py``).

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
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal

from podcast_mcp.engines.video_preview_room import PreviewPlace
from podcast_mcp.models import load_project
from podcast_mcp.models.episode import project_file_path
from podcast_mcp.services.app import is_workspace_warmup_suspended, normalize_workspace_path
from podcast_mcp.services.media._video_file_check import VIDEO_FILE_MISSING
from podcast_mcp.services.media._video_prepare_snapshot import (
    LoadProjectFn,
    VideoPrepareSnapshot,
    VideoPrepareSnapshotCache,
)
from podcast_mcp.services.media._video_preview_room import (
    NO_BYTES,
    NO_ROOM_CODES,
    PreviewRoom,
    PreviewWish,
)
from podcast_mcp.services.media._video_proxies_build import CameraVideoSource
from podcast_mcp.services.media.video_clip_previews import project_preview_quick_fps
from podcast_mcp.services.media.video_proxies import VideoProxyService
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
ROOM_CHECK_EVERY = 20  # built assets of a project between cache budget checks
LEASE_TIMEOUT_SEC = 1.0
BUSY_RETRY_SEC = 1.0
STOP_JOIN_SEC = 10.0
PAUSE_WAIT_SEC = 10.0
#: A screen that wasn't heard for this long is gone. An open one says where its playhead is at
#: least once a minute while previews lack room, though browsers slow down a hidden tab.
SCREEN_GONE_SEC = 150.0


@dataclass(frozen=True, slots=True)
class CameraPrepareStatus:
    """How much of one camera's previews exist, and what the queue is doing about the rest."""

    quick_fp: str
    state: PrepareState
    done: int
    total: int
    failed: int
    #: Why it stopped, or while it builds, why some previews are left out.
    error_code: str | None
    #: How many previews made room for others. A list read at another count is an old one.
    dropped: int = 0
    #: The name of the file, where it stopped because that isn't where it was.
    missing_file: str | None = None


@dataclass(frozen=True, slots=True)
class _Screen:
    """Where the playhead of one window or phone was, and when it said so."""

    name: str
    places: Mapping[str, PreviewPlace]
    heard_at: float = field(default_factory=time.monotonic)


@dataclass(slots=True, eq=False)
class _Asked:
    """What the screens of one workspace asked for last, and what there is room for."""

    wish: PreviewWish
    room: PreviewRoom
    #: Files made since the last look at the room; None before the first one.
    built: int | None = None
    #: The camera files that were there at a cancel. They stay as they are until a retry.
    cancelled: frozenset[str] = frozenset()
    screens: tuple[_Screen, ...] = ()

    def other_screens(self, name: str) -> tuple[_Screen, ...]:
        since = time.monotonic() - SCREEN_GONE_SEC
        return tuple(
            screen for screen in self.screens if screen.name != name and screen.heard_at > since
        )


@dataclass(slots=True, eq=False)
class _Preparation:
    source: CameraVideoSource
    service: VideoProxyService
    workspace: WorkspaceRef | Path
    include_1080p: bool
    state: Literal["building", "failed", "cancelled"] = "building"
    failed_keys: set[str] = field(default_factory=set)
    error_code: str | None = None
    consecutive_failures: int = 0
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
        self._asked: dict[Path, _Asked] = {}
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
        places: Mapping[str, PreviewPlace] | None = None,
        include_1080p: bool = False,
        retry: bool = False,
        also_keep: Iterable[str] = (),
        screen: str = "",
    ) -> None:
        """Prepare what *sources* still miss. Safe to repeat.

        *places* gives, by ``quick_fp``, where the playhead is for a camera file, to build outward
        from; a file it leaves out uses *playhead_sec*.
        *include_1080p* adds those files, last; another screen that does not ask for them leaves
        them in the queue, and `leave_out_1080p` takes them out.
        A camera already building only follows the new playhead, and b-roll what it shows by
        now. One that failed or was cancelled stays stopped until *retry*, so reopening the
        monitor never restarts it. One that ran out of room goes on when there is room for a
        preview that is worth more here than one that is there. So does one that failed on another
        file than it has now. *also_keep* names the camera files that review links show: making
        room leaves those a picture. *screen* tells the windows and phones that show the project
        apart: what is near the playhead of one is not removed for another.
        """
        ws = _workspace_path(workspace)
        if is_workspace_warmup_suspended(ws):
            return
        given = places or {}
        here = {
            source.quick_fp: given.get(source.quick_fp, PreviewPlace(playhead_sec))
            for source in sources
        }
        wish = PreviewWish(
            tuple(sources), here, linked=frozenset(also_keep), include_1080p=include_1080p
        )
        with self._cond:
            last = self._asked.get(ws)
            if last is not None and not retry:
                wish = self._with_others_locked(ws, wish, last, screen)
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
        goes_on = (
            retry
            or last is None
            or not last.room.left_out
            or self._has_room_by_now(ws, service, wish)
        )
        with self._cond:
            for (item_ws, fp), item in self._items.items():
                if item_ws == ws:
                    item.source = newest.get(fp, item.source)  # b-roll may show other parts by now
            # Again, since another screen may have asked or pressed Cancel meanwhile.
            asked = self._asked.get(ws) or _Asked(wish, PreviewRoom())
            if retry:
                asked.cancelled = frozenset()
            for source in missing:
                key = (ws, source.quick_fp)
                current = self._items.get(key)
                if current is not None and current.state == "building":
                    current.include_1080p |= include_1080p
                elif (
                    retry
                    or (
                        goes_on
                        and source.quick_fp not in asked.cancelled
                        and (current is None or current.error_code in NO_ROOM_CODES)
                    )
                    or (
                        current is not None
                        and current.state == "failed"
                        and current.read != files[source.quick_fp]
                    )
                ):
                    self._items[key] = _Preparation(source, service, workspace, include_1080p)
                    if current is not None and current.error_code in NO_ROOM_CODES and not retry:
                        self._items[key].failed_keys = current.failed_keys
                    asked.cancelled -= {source.quick_fp}
            self._asked[ws] = _Asked(
                self._with_others_locked(ws, wish, asked, screen),
                asked.room,
                cancelled=asked.cancelled,
                screens=(*asked.other_screens(screen), _Screen(screen, here)),
            )
            if self._thread is None and self._building_locked():
                self._thread = threading.Thread(target=self._run, name="video-prepare", daemon=True)
                self._thread.start()
            self._cond.notify_all()  # the worker may be waiting out another workspace's pause

    def _has_room_by_now(self, ws: Path, service: VideoProxyService, wish: PreviewWish) -> bool:
        """Whether a build that ran out of room can go on.

        If not, other episodes are looked at again, for the next time that a screen asks: their
        previews may have been cleared, or their window closed.
        """
        # Not at the top: the list of known episodes imports this queue.
        from podcast_mcp.services.media.video_other_episodes import (
            free_other_episodes,
            other_episodes_left,
        )

        location = service.cache_location()
        others = other_episodes_left(location)
        if service.has_better_previews(wish, files_ahead=ROOM_CHECK_EVERY, others=others):
            return True
        missing = service.missing_room(wish, files_ahead=ROOM_CHECK_EVERY)
        free_other_episodes(location, missing, lambda: ws not in self._asked, wait=False)
        return False

    def _with_others_locked(
        self, ws: Path, wish: PreviewWish, asked: _Asked, screen: str
    ) -> PreviewWish:
        """*wish* with the other screens of *ws*, and without what won't be made."""
        failed = {
            fp: frozenset(item.failed_keys)
            for (item_ws, fp), item in self._items.items()
            if item_ws == ws and item.failed_keys
        }
        others = tuple(other.places for other in asked.other_screens(screen))
        return replace(wish, other_places=others, cancelled=asked.cancelled, failed=failed)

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
                asked = self._asked.get(ws)
                if asked is not None and state in ("building", "idle"):
                    no_room = asked.room.code_for(source.quick_fp, include_1080p=include_1080p)
                    error_code = no_room or error_code
                    if item is None and source.quick_fp in asked.cancelled:
                        state, error_code = "cancelled", None
                    elif no_room and item is None:
                        state = "failed"  # it had them all until another camera needed the room
            dropped = service.previews_dropped(source.quick_fp)
            done, total = service.preview_counts(source, include_1080p_local=include_1080p)
            if done == total:
                state, failed, error_code = "ready", 0, None
            missing = source.source_path.name if error_code == VIDEO_FILE_MISSING else None
            rows.append(
                CameraPrepareStatus(
                    source.quick_fp, state, done, total, failed, error_code, dropped, missing
                )
            )
        return tuple(rows)

    def cancel(self, workspace: WorkspaceRef | Path) -> None:
        """Stop every camera of *workspace*, keeping what is already built."""
        ws = _workspace_path(workspace)
        with self._cond:
            for (item_ws, _fp), item in self._items.items():
                out_of_room = item.error_code in NO_ROOM_CODES  # it would go on by itself
                if item_ws == ws and (item.state == "building" or out_of_room):
                    item.state = "cancelled"
                    item.error_code = None
                    item.stop.set()
            asked = self._asked.get(ws)
            if asked is not None:  # also those that are ready, and may lose previews later
                asked.cancelled = frozenset(source.quick_fp for source in asked.wish.sources)
            self._cond.notify_all()

    def is_preparing(self, workspace: Path) -> bool:
        """Whether previews of *workspace* are being made, or wait for their turn."""
        ws = _workspace_path(workspace)
        with self._cond:
            return self._active == ws or any(key[0] == ws for key in self._building_locked())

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
        for workspace in [ws for ws in self._asked if not any(key[0] == ws for key in self._items)]:
            del self._asked[workspace]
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
                item, asked = self._items[key], self._asked[key[0]]
                self._items.move_to_end(key)
                self._active = key[0]
            busy = False
            try:
                self._step(key, item, asked)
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
        asked: _Asked | None = None,
    ) -> None:
        """End *item*: remember a failure, forget a finished camera (the cache now shows it).

        *gone* means that the project was read without this source. *asked* is what the last look
        for missing files went by.
        """
        with self._cond:
            if self._items.get(key) is not item or item.state != "building":
                return
            if gone and _stamp_of(project_file_path(key[0])) != item.project_stamp:
                return  # saved since then, such as by an undo, so look again
            if asked is not None and self._asked.get(key[0]) is not asked:
                return  # the playhead, the parts shown or 1080p changed since then, so look again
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

    def _step(self, key: _Key, item: _Preparation, asked: _Asked) -> None:
        """Build the next missing asset of *item*."""
        from podcast_mcp.services.media.video_other_episodes import free_other_episodes

        include_1080p, source = item.include_1080p, item.source
        item.read = (source.source_path, _stamp_of(source.source_path))

        def stopped() -> bool:
            return item.stop.is_set() or key[0] in self._paused

        wish = replace(asked.wish, include_1080p=include_1080p)
        built = ROOM_CHECK_EVERY if asked.built is None else asked.built
        others = NO_BYTES
        if built >= ROOM_CHECK_EVERY:  # before the lease, since it needs those of other episodes
            missing = item.service.missing_room(wish, files_ahead=ROOM_CHECK_EVERY)
            others = free_other_episodes(item.service.cache_location(), missing, stopped)
            if stopped():
                return
        with (
            low_priority(),
            render_cancel_scope(stopped),
            operation(item.workspace, timeout=LEASE_TIMEOUT_SEC),
        ):
            if is_workspace_warmup_suspended(key[0]):
                self._settle(key, item, None)
                return
            if not self._still_shown(key, item):
                self._settle(key, item, None, gone=True)
                return
            if built >= ROOM_CHECK_EVERY:
                asked.room = item.service.make_room(
                    wish, files_ahead=ROOM_CHECK_EVERY, others=others
                )
                asked.built = built = 0
            left_out = asked.room.left_out.get(key[1], frozenset())
            result = item.service.build_camera_proxies(
                source,
                playhead_sec=asked.wish.places.get(key[1], PreviewPlace()).sec,
                include_1080p_local=include_1080p,
                max_jobs=1,
                skip_keys=item.failed_keys | left_out,
            )
        if result.cancelled:
            return
        outcome = next((o for o in result.outcomes if o.status != "cached"), None)
        if outcome is None:
            no_room = asked.room.code_for(key[1], include_1080p=include_1080p)
            error_code = item.error_code if item.failed_keys else None
            self._settle(key, item, no_room or error_code, asked=asked)
        elif outcome.status == "built":
            asked.built = built + 1
            item.consecutive_failures = 0
        else:
            with self._cond:
                item.failed_keys.add(outcome.asset_key)
                item.error_code = outcome.reason
                item.consecutive_failures += 1
            if item.consecutive_failures >= MAX_CONSECUTIVE_FAILURES:
                self._settle(key, item, outcome.reason)

    def snapshot_for_state(
        self,
        app_state: Any,
        project_path: Path,
        *,
        load_project_fn: LoadProjectFn,
    ) -> VideoPrepareSnapshot:
        """Return an app-scoped cached prepare snapshot for *project_path*."""
        cache = getattr(app_state, "video_prepare_snapshot_cache", None)
        if not isinstance(cache, VideoPrepareSnapshotCache):
            with self._cond:
                cache = getattr(app_state, "video_prepare_snapshot_cache", None)
                if not isinstance(cache, VideoPrepareSnapshotCache):
                    cache = VideoPrepareSnapshotCache()
                    app_state.video_prepare_snapshot_cache = cache
        return cache.get_or_load(
            project_path,
            load_project_fn=load_project_fn,
        )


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

"""One limit for the camera previews of all episodes that this computer knows (#6034).

The episodes are those in the app's own list of opened ones. When the open episode needs room,
the previews of the one that was not opened for the longest go first. Only folders that ShareCut
made for previews are ever removed, by the rules of ``engines.video_cache``: of an episode whose
project file is there, or of a synced one that was deleted, whose cache is all that is left. One
that is being moved isn't deleted. A drive that isn't connected is passed over.

An episode in use keeps all its previews. Every other one keeps those that a review link shows
and those of a video file that isn't here, or has another one in its place, since nothing can make
them again.

The folders of other episodes can be on a slow drive, or on one that is gone and never answers.
So they are read on threads of their own, sizes are kept for some minutes, and the open episode
waits a few seconds at most, and only when it has no room.
"""

from __future__ import annotations

import logging
import math
import queue
import shutil
import sqlite3
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import closing, contextmanager, suppress
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TypeVar

from podcast_mcp.engines.video_cache import (
    CACHE_BUDGET_VOLUME_FRACTION,
    MAX_CACHE_BUDGET_BYTES,
    DiskUsageFn,
    VideoCacheLocation,
    compute_cache_budget_bytes,
    evict_lru,
    resolve_video_cache_location,
)
from podcast_mcp.engines.video_cache_project import previews_left_in_project
from podcast_mcp.models import load_project
from podcast_mcp.services.app import ProjectWorkspace, known_projects, read_studio_host
from podcast_mcp.services.collaboration import ReviewService, get_share_registry
from podcast_mcp.services.media._video_file_check import looks_changed
from podcast_mcp.services.media._video_other_count import (
    EpisodePreviews,
    PreviewFolder,
    count_episode,
    disk_of,
    folder_id,
)
from podcast_mcp.services.media._video_preview_room import NO_BYTES, PreviewBytes
from podcast_mcp.services.media.video_clip_previews import (
    clip_files_here,
    project_preview_quick_fps,
)
from podcast_mcp.services.media.video_prepare import SCREEN_GONE_SEC, video_prepare_queue
from podcast_mcp.services.media.video_project_cameras import (
    project_camera_quick_fps,
    project_camera_sources,
)
from podcast_mcp.services.session_sync import connect_session_db, sync_db_path_for_workspace
from podcast_mcp.util.export_marker import export_in_progress, video_pieces_in_use
from podcast_mcp.util.process import pid_is_alive
from podcast_mcp.util.relocation_intent import is_relocating
from podcast_mcp.util.workspace_admission import WorkspaceBusyError
from podcast_mcp.util.workspace_idle import exclusive_if_idle, exclusive_while_gone

log = logging.getLogger(__name__)

T = TypeVar("T")

#: How long a count is good for, and the answer that nothing of an episode can go.
KEEP_SEC = 5 * 60.0
#: The same for a count when the open episode has stopped for want of room.
KEEP_FULL_SEC = 30.0
#: The longest that the open episode waits for others to make room.
WAIT_SEC = 5.0
#: How long nothing may be heard while episodes are counted, and while they are cleared.
ANSWER_SEC = 10.0
CLEAR_SEC = 60.0
#: Another process that prepares an episode notes its use with every file it makes.
_IN_USE_MS = 2 * 60 * 1000

_ALL = PreviewBytes(sys.maxsize, sys.maxsize)


@dataclass(frozen=True, slots=True)
class OtherPreviews:
    """The previews of every episode but the open one."""

    episodes: int
    bytes: int
    #: What `clear_other_previews` can remove now.
    freeable_bytes: int
    #: What all others take, by the last count, of the limit that the open episode has.
    counted_bytes: int
    #: Those whose drive didn't answer. They are in none of the figures above but the last.
    episodes_not_counted: int = 0


@dataclass(frozen=True, slots=True)
class ClearedPreviews:
    """What a clearing of the other episodes freed."""

    bytes_freed: int
    #: Those whose drive didn't answer, so theirs may still be there.
    episodes_not_reached: int


def _window_open(workspace: Path) -> bool:
    """Whether a window shows the episode, whatever process serves it."""
    db_path = sync_db_path_for_workspace(workspace)
    if not db_path.is_file():
        return False
    try:
        with closing(connect_session_db(db_path, create=False)) as conn:
            if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'clients'").fetchone():
                since = time.time_ns() - int(SCREEN_GONE_SEC * 1e9)
                newest = conn.execute("SELECT MAX(last_seen_ns) FROM clients").fetchone()[0]
                return newest is not None and newest >= since
            return False
    except sqlite3.Error:
        return True  # it can't be told, such as while it is written


def _in_use(episode: EpisodePreviews) -> bool:
    """Whether the episode is open somewhere, or is prepared or exported now."""
    if abs(time.time() * 1000 - episode.last_used_ms) < _IN_USE_MS:
        return True
    if episode.folder_id is None:
        return False
    workspace = episode.location.workspace_root
    studio = read_studio_host(episode.project_file)
    return (
        video_prepare_queue().is_preparing(workspace)
        or (studio is not None and pid_is_alive(studio.pid))
        or video_pieces_in_use(workspace)
        or export_in_progress(workspace)
        or _window_open(workspace)
    )


def _nothing_leads_to(episode: EpisodePreviews) -> bool:
    """Whether an episode whose folder is gone was deleted, and not moved or renamed."""
    folder = episode.location.workspace_root
    return (
        any(entry.path == str(episode.project_file) for entry in known_projects())
        and not is_relocating(folder)
        and not get_share_registry().list_active_for_workspace(str(folder))
    )


def _kept_files(episode: EpisodePreviews) -> frozenset[str]:
    """The files whose previews stay: what links show, and what can't be prepared again."""
    if episode.folder_id is None:
        return frozenset() if _nothing_leads_to(episode) else episode.files
    folder = episode.location.workspace_root
    project = load_project(episode.project_file)
    review = ReviewService(ProjectWorkspace(episode.project_file, project))
    kept = review.shared_picture_files()
    if review.shows_live_picture():
        kept |= frozenset(project_preview_quick_fps(project, folder))
    sizes = {
        source.storage.quick_fp: source.storage.size_bytes
        for source in project.sources
        if source.storage is not None
    }
    here = {
        source.quick_fp
        for source in project_camera_sources(project, folder)
        if source.source_path.is_file()
        and not looks_changed(source.source_path, source.quick_fp, sizes[source.quick_fp])
    }
    kept |= frozenset(project_camera_quick_fps(project)) - here
    clips, missing = clip_files_here(project, folder)
    if missing:  # the key of a b-roll file is read from the file, so any unknown one may be its
        known = {
            source.storage.quick_fp
            for source in project.sources
            if source.id not in missing and source.storage is not None
        }
        kept |= episode.files - known - clips
    return kept


def _spared(
    episode: EpisodePreviews, folder: PreviewFolder, kept: frozenset[str]
) -> frozenset[str]:
    """What stays in *folder* when *kept* has to stay."""
    if folder.root == episode.location.cache_root:
        return kept
    left = previews_left_in_project(episode.location, kept)
    return frozenset(left[1]) if left is not None else kept


def _needed(short: PreviewBytes, folder: PreviewFolder, disk: int) -> int:
    """How much of *short* the previews in *folder* could make up for."""
    return max(short.everywhere, short.on_disk if folder.disk == disk else 0)


def _remove(episode: EpisodePreviews, short: PreviewBytes, disk: int) -> PreviewBytes | None:
    """Remove what can go of *episode* until *short* is made up for.

    Return what that freed, or None while the episode is in use.
    """
    freed = NO_BYTES
    workspace = episode.location.workspace_root
    deleted = episode.folder_id is None
    try:
        if _in_use(episode):
            return None
        with exclusive_while_gone(workspace) if deleted else exclusive_if_idle(workspace):
            if not episode.is_unchanged():
                return freed
            if _in_use(episode):
                return None
            kept = _kept_files(episode)
            for folder in episode.folders:
                needed = _needed(short - freed, folder, disk)
                if needed <= 0:
                    continue
                done = evict_lru(
                    folder.root,
                    target_bytes=max(0, sum(folder.sizes.values()) - needed),
                    active_quick_fps=_spared(episode, folder, kept),
                    workspace_root=workspace,
                )
                freed += folder.takes(done.bytes_freed, disk)
                if deleted:
                    with suppress(OSError):  # not empty
                        folder.root.rmdir()
    except WorkspaceBusyError:
        return None
    except Exception as exc:  # what can't be read stays, and must not stop the open episode
        log.warning("kept the previews of another episode (%s)", type(exc).__name__)
    return freed


def _removable(episode: EpisodePreviews) -> int:
    """How much `_remove` could free of an episode that isn't in use."""
    try:
        kept = _kept_files(episode)
        return sum(
            size
            for folder in episode.folders
            for spared in (_spared(episode, folder, kept),)
            for fp, size in folder.sizes.items()
            if fp not in spared
        )
    except Exception as exc:  # it can't be read, so it stays
        log.warning("cannot tell which previews an episode needs (%s)", type(exc).__name__)
        return 0


@dataclass(slots=True)
class _Look:
    """What was found at one entry of the list, and when."""

    at: float
    opened_at: str
    episode: EpisodePreviews | None
    #: What of it can go while it isn't in use, and when that was found out.
    can_go: int | None = None
    can_go_at: float = 0.0

    def can_go_by_now(self) -> int | None:
        return self.can_go if time.monotonic() - self.can_go_at < KEEP_SEC else None

    def say_can_go(self, size: int) -> None:
        self.can_go, self.can_go_at = size, time.monotonic()


class OtherEpisodes:
    """The other episodes as this process knows them, by their path on the list."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._looks: dict[str, _Look] = {}
        #: Held for a count or a clearing, so that two don't read the same folders.
        self._turn = threading.Lock()
        #: By the folder that holds the episodes, a thread that was still at work there when nobody
        #: waited for it any more, and since when nothing had been heard by then.
        self._left: dict[Path, tuple[threading.Thread, float]] = {}
        self._counted_for: Path | None = None
        self._counted_at = 0.0
        self._job: threading.Thread | None = None
        self._job_began = 0.0

    # --- What is known ---------------------------------------------------------------------------

    def _others(self, open_episode: VideoCacheLocation) -> list[tuple[str, _Look, EpisodePreviews]]:
        """The other episodes that have previews, the one not opened for the longest first."""
        with self._lock:
            looks = list(self._looks.items())
        found = [
            (path, look, look.episode)
            for path, look in looks
            if look.episode is not None
            and look.episode.location.workspace_root != open_episode.workspace_root
        ]
        return sorted(found, key=lambda row: (row[1].opened_at, row[2].last_used_ms))

    def left(self, open_episode: VideoCacheLocation) -> PreviewBytes:
        """What the others take by the last count. Reads none of their folders."""
        disk = disk_of(open_episode.cache_root)
        return sum(
            (episode.takes(disk) for _path, _look, episode in self._others(open_episode)), NO_BYTES
        )

    # --- Reading and clearing their folders ------------------------------------------------------

    def _is_stuck(self, path: str) -> bool:
        """Whether the drive still owes an answer from before, for *path* or an episode beside it."""
        thread, since = self._left.get(Path(path).parent.parent, (None, 0.0))
        late = time.monotonic() - since >= ANSWER_SEC
        return thread is not None and thread.is_alive() and late

    def _ask(
        self,
        works: Mapping[str, Callable[[], T]],
        quiet_sec: float,
        should_stop: Callable[[], bool],
    ) -> Mapping[str, T | None]:
        """Do each of *works* in the folder of its episode, and return the answers by path.

        Episodes in the same folder have their turn one after the other, and all such folders at
        once, so a drive that doesn't answer keeps only one thread and what is beside it. This
        waits as long as answers come: until there was none for *quiet_sec*, or *should_stop*.
        What had no turn by then gets none, and a path that isn't in the result gave no answer.
        """
        folders: dict[Path, list[str]] = {}
        for path in works:
            if not self._is_stuck(path):
                folders.setdefault(Path(path).parent.parent, []).append(path)
        heard: queue.SimpleQueue[tuple[str, T | None]] = queue.SimpleQueue()
        over = threading.Event()

        def work(before: threading.Thread | None, paths: list[str]) -> None:
            if before is not None:
                before.join()
            for path in paths:
                if over.is_set():
                    return
                answer = None
                try:
                    answer = works[path]()
                except Exception as exc:
                    log.warning("cannot look at another episode (%s)", type(exc).__name__)
                heard.put((path, answer))

        threads = {
            folder: threading.Thread(
                target=work,
                args=(self._left.pop(folder, (None,))[0], paths),
                name="other-previews",
                daemon=True,
            )
            for folder, paths in folders.items()
        }
        for thread in threads.values():
            thread.start()
        answers: dict[str, T | None] = {}
        asked = sum(map(len, folders.values()))
        last = time.monotonic()
        while len(answers) < asked and not should_stop():
            try:
                path, answer = heard.get(timeout=0.1)
            except queue.Empty:
                if time.monotonic() - last >= quiet_sec:
                    break
            else:
                answers[path] = answer
                last = time.monotonic()
        over.set()
        self._left.update(
            (folder, (threads[folder], last))
            for folder, paths in folders.items()
            if any(path not in answers for path in paths)
        )
        return answers

    @contextmanager
    def _my_turn(self, should_stop: Callable[[], bool]) -> Iterator[bool]:
        """Wait for the turn; False when *should_stop* came first."""
        while not (mine := self._turn.acquire(timeout=0.1)):
            if should_stop():
                break
        try:
            yield mine
        finally:
            if mine:
                self._turn.release()

    def _look_at(self, path: str, opened_at: str) -> None:
        episode = count_episode(Path(path))
        look = _Look(time.monotonic(), opened_at, episode)
        with self._lock:
            last = self._looks.get(path)
            if last is not None and last.episode == episode:
                look.can_go, look.can_go_at = last.can_go, last.can_go_at
            self._looks[path] = look

    def _count(
        self,
        open_episode: VideoCacheLocation,
        max_age: float,
        should_stop: Callable[[], bool],
        *,
        quiet_sec: float,
    ) -> set[str]:
        """Count every episode whose last count is older than *max_age* seconds.

        Return the paths of those that didn't answer. What they had by an older count still stands.
        """
        try:
            open_id = folder_id(open_episode.workspace_root)
        except OSError:
            return set()  # it was moved meanwhile, and might be on the list by its new name
        known = known_projects()
        with self._lock:
            paths = {entry.path for entry in known}
            self._looks = {path: look for path, look in self._looks.items() if path in paths}
        others = []
        works = {}
        for entry in known:
            look = self._looks.get(entry.path)
            if Path(entry.path).parent == open_episode.workspace_root:
                if look is not None:  # it changes while it is open, so count it when another asks
                    look.at = -math.inf
                continue
            others.append(entry)
            if look is None or time.monotonic() - look.at >= max_age:
                works[entry.path] = partial(self._look_at, entry.path, entry.opened_at)
        silent = works.keys() - self._ask(works, quiet_sec, should_stop).keys()
        seen = {open_id}
        for entry in others:
            look = self._looks.get(entry.path)
            if look is None:
                continue
            look.opened_at = entry.opened_at
            found = look.episode.folder_id if look.episode is not None else None
            if found in seen:  # by another name, such as through a link
                look.episode = None
            elif found is not None:
                seen.add(found)
        if not should_stop():
            self._counted_for, self._counted_at = open_episode.workspace_root, time.monotonic()
        return silent

    def _clear(self, path: str, look: _Look, short: PreviewBytes, disk: int) -> PreviewBytes:
        episode = look.episode
        freed = _remove(episode, short, disk) if episode is not None else None
        if freed is None:
            return NO_BYTES
        self._look_at(path, look.opened_at)
        now = self._looks.get(path)
        if now is not None and now.episode == episode:
            now.say_can_go(0)
        elif now is not None:
            now.can_go = None
        return freed

    def _free(
        self,
        open_episode: VideoCacheLocation,
        missing: Callable[[PreviewBytes], PreviewBytes],
        should_stop: Callable[[], bool],
    ) -> None:
        disk = disk_of(open_episode.cache_root)
        for path, look, episode in self._others(open_episode):
            short = missing(self.left(open_episode))
            if should_stop() or not _is_short(short):
                return
            helps = any(_needed(short, folder, disk) > 0 for folder in episode.folders)
            if not helps or look.can_go_by_now() == 0 or self._is_stuck(path):
                continue
            clear = partial(self._clear, path, look, short, disk)
            if not self._ask({path: clear}, CLEAR_SEC, should_stop):
                return  # it may still make the room, so no other one has to

    # --- For the open episode --------------------------------------------------------------------

    def make_room(
        self,
        open_episode: VideoCacheLocation,
        missing: Callable[[PreviewBytes], PreviewBytes],
        should_stop: Callable[[], bool],
        *,
        wait: bool,
    ) -> PreviewBytes:
        max_age = KEEP_SEC if wait else KEEP_FULL_SEC
        started = False
        while True:
            left = self.left(open_episode)
            short = _is_short(missing(left))
            with self._lock:
                job = self._job
                if job is None or not job.is_alive():
                    old = (
                        self._counted_for != open_episode.workspace_root
                        or time.monotonic() - self._counted_at >= max_age
                    )
                    if started or should_stop() or not (short or old):
                        return left
                    self._job = job = threading.Thread(
                        target=self._work,
                        args=(open_episode, missing, should_stop, max_age),
                        name="other-previews-room",
                        daemon=True,
                    )
                    self._job_began = time.monotonic()
                    started = True
                    job.start()
                waited = time.monotonic() - self._job_began
            if not (wait and short) or should_stop() or waited >= WAIT_SEC:
                return left
            job.join(0.05)

    def _work(
        self,
        open_episode: VideoCacheLocation,
        missing: Callable[[PreviewBytes], PreviewBytes],
        should_stop: Callable[[], bool],
        max_age: float,
    ) -> None:
        with self._my_turn(should_stop) as mine:
            if mine:
                with suppress(OSError):  # the open episode was moved meanwhile
                    self._count(open_episode, max_age, should_stop, quiet_sec=ANSWER_SEC)
                    self._free(open_episode, missing, should_stop)

    # --- For Settings and the command line -------------------------------------------------------

    def tell(
        self,
        open_episode: VideoCacheLocation,
        *,
        again: bool,
        should_stop: Callable[[], bool],
        disk_usage: DiskUsageFn,
    ) -> OtherPreviews:
        with self._my_turn(should_stop) as mine:
            max_age = 0.0 if again else KEEP_SEC
            silent: set[str] = set()
            if mine:
                silent = self._count(open_episode, max_age, should_stop, quiet_sec=ANSWER_SEC)
            others = self._others(open_episode)
            works = {
                path: partial(self._can_go, look, episode, again) for path, look, episode in others
            }
            can_go = self._ask(works, ANSWER_SEC, should_stop) if mine else {}
        silent |= works.keys() - can_go.keys()
        disk = disk_of(open_episode.cache_root)
        sizes = [episode.takes(disk).everywhere for path, _, episode in others if path in can_go]
        total = self.left(open_episode)
        volume = compute_cache_budget_bytes(open_episode.cache_root, disk_usage=disk_usage)[1]
        disk_limits = volume * CACHE_BUDGET_VOLUME_FRACTION < MAX_CACHE_BUDGET_BYTES
        return OtherPreviews(
            episodes=len(sizes),
            bytes=sum(sizes),
            freeable_bytes=sum(size or 0 for size in can_go.values()),
            counted_bytes=total.on_disk if disk_limits else total.everywhere,
            episodes_not_counted=len(silent),
        )

    @staticmethod
    def _can_go(look: _Look, episode: EpisodePreviews, again: bool) -> int:
        if _in_use(episode):
            return 0
        size = None if again else look.can_go_by_now()
        if size is None:
            look.say_can_go(size := _removable(episode))
        return size

    def clear(
        self, open_episode: VideoCacheLocation, should_stop: Callable[[], bool]
    ) -> ClearedPreviews:
        with self._my_turn(should_stop) as mine:
            if not mine:
                return ClearedPreviews(0, 0)
            silent = self._count(open_episode, 0.0, should_stop, quiet_sec=CLEAR_SEC)
            disk = disk_of(open_episode.cache_root)
            works = {
                path: partial(self._clear, path, look, _ALL, disk)
                for path, look, _episode in self._others(open_episode)
            }
            freed = self._ask(works, CLEAR_SEC, should_stop)
        silent |= works.keys() - freed.keys()
        done = sum(size.everywhere for size in freed.values() if size is not None)
        return ClearedPreviews(done, len(silent))


def _is_short(short: PreviewBytes) -> bool:
    return max(short.everywhere, short.on_disk) > 0


_OTHERS = OtherEpisodes()


def other_episodes_left(open_episode: VideoCacheLocation) -> PreviewBytes:
    """What the other episodes take by the last count: nothing before the first one."""
    return _OTHERS.left(open_episode)


def free_other_episodes(
    open_episode: VideoCacheLocation,
    missing: Callable[[PreviewBytes], PreviewBytes],
    should_stop: Callable[[], bool],
    *,
    wait: bool = True,
) -> PreviewBytes:
    """Make room for the open episode, and return what the others take by now.

    *missing* tells how much has to go when the others take that much. The work is done on
    another thread, and goes on there after this returned. With *wait*, this waits for it while
    room is missing, but no longer than `WAIT_SEC`.
    """
    return _OTHERS.make_room(open_episode, missing, should_stop, wait=wait)


def other_previews(
    workspace: Path,
    *,
    again: bool = False,
    should_stop: Callable[[], bool] = lambda: False,
    disk_usage: DiskUsageFn = shutil.disk_usage,
) -> OtherPreviews:
    """How much the previews of the other episodes take, and what of that can go now.

    Sizes that were counted in the last minutes are used, but not with *again*. After
    *should_stop* the answer is not whole.
    """
    return _OTHERS.tell(
        resolve_video_cache_location(workspace),
        again=again,
        should_stop=should_stop,
        disk_usage=disk_usage,
    )


def clear_other_previews(
    workspace: Path, *, should_stop: Callable[[], bool] = lambda: False
) -> ClearedPreviews:
    """Remove the previews of all other episodes that nothing needs.

    It goes on for as long as folders answer. After *should_stop* only what was begun is finished.
    """
    return _OTHERS.clear(resolve_video_cache_location(workspace), should_stop)


__all__ = [
    "ClearedPreviews",
    "OtherPreviews",
    "clear_other_previews",
    "free_other_episodes",
    "other_episodes_left",
    "other_previews",
]

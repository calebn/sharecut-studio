"""Makes room for camera previews near the playhead, at the cost of the farthest ones (#6034)."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Mapping
from contextlib import suppress
from dataclasses import dataclass, field

from podcast_mcp.engines.video_cache import (
    CACHE_BUCKET_RELPATHS,
    CACHE_BUDGET_VOLUME_FRACTION,
    MAX_CACHE_BUDGET_BYTES,
    CacheBucket,
    DiskUsageFn,
    EvictionResult,
    VideoCacheLocation,
    compute_cache_budget_bytes,
    missing_free_bytes,
    resolve_cache_bucket_path,
    scan_cache_entries,
)
from podcast_mcp.engines.video_preview_room import (
    PreviewFile,
    PreviewPlace,
    PreviewRoomPlan,
    plan_preview_room,
)
from podcast_mcp.engines.video_proxy_plan import (
    PROXY_TIER_SPECS,
    ProxyBuildJob,
    plan_proxy_build_queue,
)
from podcast_mcp.services.media._video_proxies_build import CameraVideoSource

CACHE_FULL = "video_cache_full"
DISK_LOW = "video_disk_low"
NO_ROOM_CODES = frozenset({CACHE_FULL, DISK_LOW})

_1080P = "/".join(CACHE_BUCKET_RELPATHS["proxies_1080p"]) + "/"
_540P, _360P = ("/".join(CACHE_BUCKET_RELPATHS[b]) for b in ("proxies_540p", "proxies_360p"))

#: Previews of other episodes that have to stay can fill the limit. The open episode gets half of
#: it even then: it could not play its video otherwise.
_OWN_PART = 2

#: By cache folder and camera file, how many previews were removed to make room.
_dropped: Counter[tuple[str, str]] = Counter()


@dataclass(frozen=True, slots=True)
class PreviewBytes:
    """Bytes of previews on this computer, and of those the ones on the open episode's disk."""

    everywhere: int = 0
    on_disk: int = 0

    def __add__(self, more: PreviewBytes) -> PreviewBytes:
        return PreviewBytes(self.everywhere + more.everywhere, self.on_disk + more.on_disk)

    def __sub__(self, less: PreviewBytes) -> PreviewBytes:
        return PreviewBytes(self.everywhere - less.everywhere, self.on_disk - less.on_disk)


NO_BYTES = PreviewBytes()


@dataclass(frozen=True, slots=True)
class PreviewWish:
    """What a project wants previews of, and where its playhead is."""

    sources: tuple[CameraVideoSource, ...]
    places: Mapping[str, PreviewPlace] = field(default_factory=dict)
    #: The same for the other screens that show the project now.
    other_places: tuple[Mapping[str, PreviewPlace], ...] = ()
    #: Camera files that review links show, also ones that the project no longer has.
    linked: frozenset[str] = frozenset()
    include_1080p: bool = False
    #: Camera files that get no more previews. What they have stays while there is room.
    cancelled: frozenset[str] = frozenset()
    #: By camera file, the previews that can't be made.
    failed: Mapping[str, frozenset[str]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class PreviewRoom:
    """The previews that there is no room for, by camera file, and why."""

    left_out: Mapping[str, frozenset[str]] = field(default_factory=dict)
    code: str | None = None

    def code_for(self, quick_fp: str, *, include_1080p: bool) -> str | None:
        """Why *quick_fp* stays without some previews, or None when it can have them all."""
        keys = self.left_out.get(quick_fp, ())
        missing = any(include_1080p or not key.startswith(_1080P) for key in keys)
        return self.code if missing else None


def previews_dropped(loc: VideoCacheLocation, quick_fp: str) -> int:
    """How many previews of *quick_fp* made room for others since Studio started."""
    return _dropped[str(loc.cache_root), quick_fp]


@dataclass(frozen=True, slots=True)
class PreviewRoomKeeper:
    """Fits the previews of one workspace into the cache budget and the space on its disk."""

    loc: VideoCacheLocation
    disk_usage: DiskUsageFn
    #: The previews of a camera file that are there, with their sizes.
    cached: Callable[[str], Mapping[str, int]]
    #: Evicts entries outside the given camera files down to the given bytes.
    evict: Callable[[int, Iterable[str]], EvictionResult]

    def missing(
        self, wish: PreviewWish, *, files_ahead: int
    ) -> Callable[[PreviewBytes], PreviewBytes]:
        """Tell from what other episodes take how much of it has to go.

        That is so that this episode's previews and the next *files_ahead* fit without any of
        them going, inside the limit for all episodes, the share of this disk and its free space.
        """
        files = self._files(wish)
        space = self._space(wish, NO_BYTES)
        room = space.budget - space.held + sum(file.size for file in files)
        coming = plan_preview_room(files, room, files_ahead=files_ahead).coming_bytes
        wanted = space.used + coming
        too_full = missing_free_bytes(self.loc.cache_root, disk_usage=self.disk_usage) + coming

        def missing(others: PreviewBytes) -> PreviewBytes:
            return PreviewBytes(
                wanted + others.everywhere - MAX_CACHE_BUDGET_BYTES,
                max(wanted + others.on_disk - space.disk_share, too_full),
            )

        return missing

    def make(
        self, wish: PreviewWish, *, files_ahead: int, others: PreviewBytes = NO_BYTES
    ) -> PreviewRoom:
        """Make room for the next *files_ahead* previews, and say which ones to leave out.

        *others* is what other episodes still take, after they made room as far as they could.
        Cameras that are not in use give way first. Then this project's own files go: the largest
        size first, and the farthest from the playhead first. What may be playing, what a review
        link needs and what can't be made again stays.
        """
        files = self._files(wish)
        space = self._space(wish, others)
        room = space.limit - space.held + sum(file.size for file in files)
        plan = plan_preview_room(files, room, files_ahead=files_ahead)
        target = max(0, space.for_all - plan.coming_bytes)
        after = self.evict(target, space.in_use).bytes_after
        stuck = after - space.held if after > target else 0
        if stuck > 0:  # a player holds on to files of a show that should have gone
            plan = plan_preview_room(files, room - stuck, files_ahead=files_ahead)
        gone = self._drop(plan, after + plan.coming_bytes - space.limit)
        left_out: dict[str, set[str]] = {}
        for file in (*plan.left_out, *gone):
            left_out.setdefault(file.quick_fp, set()).add(file.asset_key)
        kept_out = {fp: frozenset(keys) for fp, keys in left_out.items()}
        return PreviewRoom(kept_out, space.code)

    def has_better(self, wish: PreviewWish, *, files_ahead: int, others: PreviewBytes) -> bool:
        """Whether a build that ran out of room has something worth making by now."""
        files = self._files(wish)
        space = self._space(wish, others)
        room = space.limit - space.held + sum(file.size for file in files)
        plan = plan_preview_room(files, room, files_ahead=files_ahead)
        return plan.worth_a_run(files_ahead)

    def _space(self, wish: PreviewWish, others: PreviewBytes) -> _Space:
        root = self.loc.cache_root
        in_use = frozenset({*(source.quick_fp for source in wish.sources), *wish.linked})
        _root, entries, _unsafe = scan_cache_entries(
            root, active_quick_fps=in_use, workspace_root=self.loc.workspace_root
        )
        used = sum(entry.buckets.total_bytes for entry in entries)
        held = sum(entry.buckets.total_bytes for entry in entries if entry.pinned)
        full, total, _free = compute_cache_budget_bytes(root, disk_usage=self.disk_usage)
        share = int(CACHE_BUDGET_VOLUME_FRACTION * total)
        left = min(MAX_CACHE_BUDGET_BYTES - others.everywhere, share - others.on_disk)
        budget = max(left, full // _OWN_PART)
        on_disk = used - missing_free_bytes(root, disk_usage=self.disk_usage)
        # A disk that is too full gets nothing more, but near previews can still replace far ones.
        limit = min(budget, max(held, on_disk))
        code = CACHE_FULL if limit == budget else DISK_LOW
        return _Space(in_use, used, held, budget, share, limit, min(budget, on_disk), code)

    def _files(self, wish: PreviewWish) -> list[PreviewFile]:
        files: list[PreviewFile] = []
        for source in wish.sources:
            files.extend(self._source_files(source, wish))
        for fp in sorted(wish.linked - {source.quick_fp for source in wish.sources}):
            files.extend(  # no link plays these
                PreviewFile(fp, key, "proxies_1080p", math.inf, size, needed=False)
                for key, size in self.cached(fp).items()
                if key.startswith(_1080P)
            )
        return files

    def _source_files(self, source: CameraVideoSource, wish: PreviewWish) -> Iterator[PreviewFile]:
        fp = source.quick_fp
        cached = self.cached(fp)
        here = source.source_path.is_file()
        jobs: tuple[ProxyBuildJob, ...] = ()
        distances: dict[str, float] = {}
        for places in (wish.places, *wish.other_places):
            place = places.get(fp, PreviewPlace())
            jobs = plan_proxy_build_queue(
                fp, source.duration_sec, playhead_sec=place.sec, include_1080p_local=True
            )
            for job in jobs:
                away = job.distance_from_playhead + place.away_files
                distances[job.asset_key] = min(away, distances.get(job.asset_key, math.inf))
        for job in jobs:
            key = job.asset_key
            size = cached.get(key, 0)
            needed = source.needs(job) and (wish.include_1080p or not key.startswith(_1080P))
            made = here and fp not in wish.cancelled and key not in wish.failed.get(fp, ())
            if not size and not (needed and made):
                continue
            yield PreviewFile(
                fp,
                key,
                _bucket_of(job),
                distances[key],
                size,
                needed,
                stays=not here or (fp in wish.linked and _link_needs(key, cached)),
            )

    def _drop(self, plan: PreviewRoomPlan, too_much: int) -> list[PreviewFile]:
        gone: list[PreviewFile] = []
        for file in plan.spare:
            if too_much <= 0:
                break
            path = resolve_cache_bucket_path(
                self.loc.cache_root,
                file.quick_fp,
                file.bucket,
                file.asset_key.rsplit("/", 1)[1],
                workspace_root=self.loc.workspace_root,
            )
            with suppress(OSError):  # a player is using it; the next look tries again
                path.unlink(missing_ok=True)
                too_much -= file.size
                gone.append(file)
        for fp, count in Counter(file.quick_fp for file in gone).items():
            _dropped[str(self.loc.cache_root), fp] += count
        return gone


@dataclass(frozen=True, slots=True)
class _Space:
    in_use: frozenset[str]
    #: What the previews of this episode take.
    used: int
    #: What those of the camera files in use take.
    held: int
    #: What the other episodes leave of the limit.
    budget: int
    #: The most that the previews of all episodes may take of this disk.
    disk_share: int
    #: The most that they may take.
    limit: int
    #: The most that this episode may take with the cameras that are not in use.
    for_all: int
    code: str


def _bucket_of(job: ProxyBuildJob) -> CacheBucket:
    return "sprites" if job.tier is None else PROXY_TIER_SPECS[job.tier].cache_bucket


def _link_needs(asset_key: str, cached: Mapping[str, int]) -> bool:
    """Whether a review link would lose its picture of this place without *asset_key*."""
    folder, name = asset_key.rsplit("/", 1)
    return folder == _360P or (folder == _540P and f"{_360P}/{name}" not in cached)


__all__ = [
    "CACHE_FULL",
    "DISK_LOW",
    "NO_BYTES",
    "NO_ROOM_CODES",
    "PreviewBytes",
    "PreviewRoom",
    "PreviewRoomKeeper",
    "PreviewWish",
    "previews_dropped",
]

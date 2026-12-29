"""Previews that a project's own folder holds, when it moves or a cloud drive syncs it (#6034)."""

from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import replace
from pathlib import Path

from podcast_mcp.engines.video_cache import (
    CacheBucket,
    EvictionResult,
    VideoCacheEntryInfo,
    VideoCacheLocation,
    bucket_files,
    cache_in_project,
    drop_entry,
    evict_lru,
    is_entry,
    missing_free_bytes,
    read_entry_timestamps,
    resolve_video_cache_location,
    scan_cache_entries,
    validate_cache_root,
)

#: What a review link plays. The stills beside it only stand in for a pause.
_LINK_BUCKETS: tuple[CacheBucket, ...] = ("proxies_540p", "proxies_360p")
_PART = ".previews-"


def last_used_ms(cache_root: Path, *, workspace_root: Path) -> int:
    """When any previews in *cache_root* were last used, without measuring them; 0 for none."""
    if not cache_root.exists():
        return 0
    root = validate_cache_root(cache_root, workspace_root)
    return max(
        (read_entry_timestamps(entry)[0] for entry in root.iterdir() if is_entry(entry)), default=0
    )


def move_previews(
    old_workspace: Path, new_workspace: Path, *, local_cache_base: Path | None = None
) -> None:
    """Take a project's previews along after its folder moved.

    Those in the project folder went with it, and leave it when a cloud drive syncs the new
    place: one that can't, such as to another disk, stays and links read it there. Nothing would
    find one that stays in this computer's cache, so those are copied where a rename fails.
    """
    old, new = (
        resolve_video_cache_location(workspace, local_cache_base=local_cache_base)
        for workspace in (old_workspace, new_workspace)
    )
    was_in_project = not old.redirected_for_cloud_sync
    old_root = cache_in_project(new.workspace_root) if was_in_project else old.cache_root
    if old_root == new.cache_root:
        return
    root, entries, _ = scan_cache_entries(old_root, workspace_root=new.workspace_root)
    if root is None or not entries:
        return
    new_root = validate_cache_root(new.cache_root, new.workspace_root, create=True)
    for part in new_root.glob(f"{_PART}*"):  # of a copy that was killed
        shutil.rmtree(part, ignore_errors=True)
    for entry in entries:
        fp = entry.quick_fp
        target = new_root / fp
        here = _link_files(root, fp)
        with suppress(OSError):
            if not os.path.lexists(target) or _link_files(new_root, fp) < here:
                _move_entry(entry, target, new.workspace_root, copy=not was_in_project)
            if not was_in_project and here <= _link_files(new_root, fp):
                drop_entry(root, fp, workspace_root=new.workspace_root)
    with suppress(OSError):  # not empty
        root.rmdir()


def _move_entry(entry: VideoCacheEntryInfo, target: Path, workspace: Path, *, copy: bool) -> None:
    """Put *entry* at *target*, in place of a lesser one there, or raise.

    With *copy*, a copy that is whole will do as well where a rename fails.
    """
    root = target.parent
    if not copy or _same_disk(entry.path, root):
        drop_entry(root, target.name, workspace_root=workspace)
    try:
        entry.path.rename(target)
    except OSError:
        if not copy or missing_free_bytes(root) + entry.buckets.total_bytes > 0:
            raise
        with tempfile.TemporaryDirectory(prefix=_PART, dir=root) as part:
            whole = shutil.copytree(entry.path, Path(part, target.name), symlinks=True)
            drop_entry(root, target.name, workspace_root=workspace)
            whole.rename(target)


def _same_disk(one: Path, other: Path) -> bool:
    return one.stat().st_dev == other.stat().st_dev


def _link_files(cache_root: Path, quick_fp: str) -> set[tuple[CacheBucket, str]]:
    return {
        (bucket, file.name)
        for bucket in _LINK_BUCKETS
        for file in bucket_files(cache_root, cache_root / quick_fp, bucket, "seg_*")
    }


def previews_left_in_project(
    location: VideoCacheLocation, linked_quick_fps: Iterable[str]
) -> tuple[Path, tuple[str, ...]] | None:
    """Where a synced project still has previews from before, and which of them to spare.

    Only review links read them there, so those of cameras in use can go too. What a link shows
    stays while this computer's cache lacks it: without the camera nothing can make it again.
    """
    if not location.redirected_for_cloud_sync:
        return None
    root = cache_in_project(location.workspace_root)
    return root, tuple(
        fp
        for fp in linked_quick_fps
        if not _link_files(root, fp) <= _link_files(location.cache_root, fp)
    )


def link_location(location: VideoCacheLocation, quick_fp: str) -> VideoCacheLocation:
    """Where a review link reads *quick_fp*: what `previews_left_in_project` spares, or the cache."""
    root, spared = previews_left_in_project(location, (quick_fp,)) or (None, ())
    return replace(location, cache_root=root) if root is not None and spared else location


def drop_everywhere(location: VideoCacheLocation, quick_fp: str) -> None:
    """Remove the previews of *quick_fp* from the cache and from a synced project's folder."""
    for root in (location.cache_root, cache_in_project(location.workspace_root)):
        drop_entry(root, quick_fp, workspace_root=location.workspace_root)


def clear_left_in_project(
    location: VideoCacheLocation,
    linked_quick_fps: Iterable[str],
    done: EvictionResult,
    *,
    keep_1080p: bool = True,
) -> EvictionResult:
    """Remove what `previews_left_in_project` does not spare, and add it to *done*."""
    left = previews_left_in_project(location, linked_quick_fps)
    if left is None:
        return done
    more = evict_lru(
        left[0],
        target_bytes=0,
        active_quick_fps=left[1],
        workspace_root=location.workspace_root,
        keep_1080p=keep_1080p,
    )
    return replace(
        done,
        evicted_quick_fps=tuple(dict.fromkeys(done.evicted_quick_fps + more.evicted_quick_fps)),
        skipped_active_quick_fps=tuple(
            sorted({*done.skipped_active_quick_fps, *more.skipped_active_quick_fps})
        ),
        skipped_unsafe_entries=done.skipped_unsafe_entries + more.skipped_unsafe_entries,
        bytes_freed=done.bytes_freed + more.bytes_freed,
        bytes_before=done.bytes_before + more.bytes_before,
        bytes_after=done.bytes_after + more.bytes_after,
    )

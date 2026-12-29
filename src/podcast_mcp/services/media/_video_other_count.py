"""Counts the camera previews of one episode that isn't the open one (#6034)."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.engines.video_cache import (
    VideoCacheLocation,
    cache_in_project,
    resolve_video_cache_location,
    scan_cache_entries,
)
from podcast_mcp.engines.video_cache_project import last_used_ms
from podcast_mcp.services.media._video_preview_room import NO_BYTES, PreviewBytes


@dataclass(frozen=True, slots=True)
class PreviewFolder:
    """A folder with previews of an episode: their sizes by ``quick_fp``, and its disk."""

    root: Path
    disk: int
    sizes: Mapping[str, int]

    def takes(self, size: int, disk: int) -> PreviewBytes:
        return PreviewBytes(size, size if self.disk == disk else 0)


@dataclass(frozen=True, slots=True)
class EpisodePreviews:
    """What another episode had when it was counted."""

    project_file: Path
    location: VideoCacheLocation
    #: Its folder's device and inode, or None once the folder was deleted.
    folder_id: tuple[int, int] | None
    #: What a synced episode still has in its own folder comes first, then its cache.
    folders: tuple[PreviewFolder, ...]
    last_used_ms: int

    @property
    def files(self) -> frozenset[str]:
        return frozenset(fp for folder in self.folders for fp in folder.sizes)

    def takes(self, disk: int) -> PreviewBytes:
        """What the previews take, with *disk* the one of the open episode's previews."""
        sizes = (folder.takes(sum(folder.sizes.values()), disk) for folder in self.folders)
        return sum(sizes, NO_BYTES)

    def is_unchanged(self) -> bool:
        """Whether the same folder is still there, and its previews weren't used since."""
        folder = self.location.workspace_root
        if self.folder_id is None:
            same = _was_deleted(folder)
        else:
            same = (
                folder.resolve(strict=True) == folder
                and folder_id(folder) == self.folder_id
                and self.project_file.is_file()
            )
        return same and self.last_used_ms >= max(
            last_used_ms(found.root, workspace_root=folder) for found in self.folders
        )


def folder_id(folder: Path) -> tuple[int, int]:
    info = folder.stat()
    return info.st_dev, info.st_ino


def disk_of(path: Path) -> int:
    while not path.exists() and path != path.parent:
        path = path.parent
    return path.stat().st_dev


#: What Finder and Explorer leave in a folder, also in one where a drive goes.
_LEFT_BY_FILE_BROWSERS = frozenset({".ds_store", "desktop.ini", "icon\r"})


def _was_deleted(folder: Path) -> bool:
    """Whether *folder* is gone while its drive is there.

    A folder above it with nothing of its own can be where a drive goes that isn't connected.
    """
    above = folder.parent
    return (
        not os.path.lexists(folder)
        and above.resolve(strict=True) == above
        and any(item.name.lower() not in _LEFT_BY_FILE_BROWSERS for item in above.iterdir())
    )


def _in_folder(root: Path, workspace: Path) -> tuple[PreviewFolder, int]:
    entries = scan_cache_entries(root, workspace_root=workspace)[1]
    sizes = {entry.quick_fp: entry.buckets.total_bytes for entry in entries}
    used = max((entry.last_accessed_ms for entry in entries), default=0)
    return PreviewFolder(root, disk_of(root), sizes), used


def count_episode(path: Path) -> EpisodePreviews | None:
    """Count the previews of the episode that *path* on the list names.

    None when it has none, or isn't here: it was moved, or its drive isn't connected. The cache of
    a synced episode is named after the episode's folder, so it is found after that was deleted.
    """
    try:
        if os.path.lexists(path.parent):
            project_file = path.resolve(strict=True)
            if not project_file.is_file():
                return None
            location = resolve_video_cache_location(project_file.parent)
            found_id = folder_id(location.workspace_root)
        elif _was_deleted(path.parent):
            project_file, found_id = path, None
            location = resolve_video_cache_location(path.parent)
        else:
            return None
        workspace = location.workspace_root
        roots = [location.cache_root]
        if location.redirected_for_cloud_sync and found_id is not None:
            roots.insert(0, cache_in_project(workspace))
        found = [_in_folder(root, workspace) for root in roots]
    except (OSError, RuntimeError, ValueError):  # not here, or a loop of links
        return None
    folders = tuple(folder for folder, _used in found if folder.sizes)
    if not folders:
        return None
    used = max(used for _folder, used in found)
    return EpisodePreviews(project_file, location, found_id, folders, used)


__all__ = ["EpisodePreviews", "PreviewFolder", "count_episode", "disk_of", "folder_id"]

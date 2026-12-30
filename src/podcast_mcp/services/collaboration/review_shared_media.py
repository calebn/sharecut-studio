"""Give a new review version the mix of an earlier one that froze the same bytes.

A committed version's files are never written again, so two versions can be hard links to one
file. Where that is not possible (another drive, a file system without links) nothing is
staged and the caller copies as usual. The MP3 is always encoded again: no hash of it is kept,
and it is what guests hear.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Callable
from pathlib import Path

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.collaboration.review_versions_lookup import (
    MediaIdentity,
    _trusted_dir,
    version_audio_path,
)
from podcast_mcp.util.fingerprint import stamped_sha256
from podcast_mcp.util.pinned_media import open_nofollow_dir


def _is_ours(info: os.stat_result) -> bool:
    """Whether nobody else can write to the file, as to one that is made here."""
    return stat.S_ISREG(info.st_mode) and info.st_uid == os.geteuid() and not info.st_mode & 0o022


def _link_into_stage(version_dir: Path, name: str, stage_fd: int) -> bool:
    try:
        version_fd = open_nofollow_dir(version_dir)
        try:
            if not _trusted_dir(os.fstat(version_fd), private=True):
                return False
            os.link(name, name, src_dir_fd=version_fd, dst_dir_fd=stage_fd, follow_symlinks=False)
        finally:
            os.close(version_fd)
    except OSError:
        return False
    if _is_ours(os.stat(name, dir_fd=stage_fd, follow_symlinks=False)):
        return True
    os.unlink(name, dir_fd=stage_fd)
    return False


def link_same_mix(
    project: EpisodeProject,
    src: Path,
    stage_fd: int,
    hash_stage: Callable[[], tuple[str, MediaIdentity]],
) -> tuple[str, MediaIdentity] | None:
    """Stage ``mix.wav`` as a link to the newest version that froze the bytes of *src*.

    Returns what ``hash_stage`` read back, or None.
    """
    size = src.stat().st_size
    for version in reversed(project.review.versions):
        try:
            mix = version_audio_path(project, version.id)
            if mix.stat().st_size != size or version.sha256 != stamped_sha256(src):
                continue
        except (OSError, ValueError):
            continue
        if not _link_into_stage(mix.parent, "mix.wav", stage_fd):
            continue
        try:
            staged = hash_stage()
        except (OSError, RuntimeError):
            staged = None
        if staged is not None and staged[0] == version.sha256:
            return staged
        os.unlink("mix.wav", dir_fd=stage_fd)  # that version's file is damaged on disk
    return None

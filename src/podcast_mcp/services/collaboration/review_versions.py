"""Freeze review mix versions under artifacts/review/{id}/."""

from __future__ import annotations

import ctypes
import errno
import hashlib
import heapq
import json
import logging
import os
import shutil
import stat
import tempfile
import time
import uuid
from collections.abc import Callable, Mapping
from contextlib import suppress
from pathlib import Path
from threading import Lock
from typing import Any, NotRequired, cast

from typing_extensions import TypedDict

from podcast_mcp.util import host_platform
from podcast_mcp.util.fingerprint import file_stamp

if host_platform.current().is_posix:
    import fcntl

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.play_audit import (
    mastered_is_fresh,
    mastered_path,
    premix_is_stale,
    premix_path,
    read_mastered_hash,
)
from podcast_mcp.models import EpisodeProject, ReviewMixVersion
from podcast_mcp.util.atomic_directory import rename_noreplace
from podcast_mcp.util.atomic_file import publish_completed_file
from podcast_mcp.util.coded_error import CodedFileNotFoundError, CodedKeyError, CodedValueError
from podcast_mcp.util.datetime_utils import now_iso as _now_iso
from podcast_mcp.util.file_locks import flock_exclusive_nonblocking
from podcast_mcp.util.pinned_media import (
    descriptor_walk_supported,
    open_nofollow_dir,
    open_pinned_media,
)
from podcast_mcp.util.project_state import project_commit_lock
from podcast_mcp.util.review_privacy_error import ReviewPrivacyError, ReviewPrivacyReason
from podcast_mcp.util.workspace_paths import resolve_within

log = logging.getLogger(__name__)

_REVIEW_MP3_BITRATE_KBPS = 128
_STALE_MP3_TEMP_AGE_SECONDS = 24 * 60 * 60
_STALE_MP3_TEMP_CLEANUP_LIMIT = 32
_SAFE_STALE_CLEANUP_SUPPORTED = (
    descriptor_walk_supported()
    and os.scandir in os.supports_fd
    and os.stat in os.supports_dir_fd
    and os.unlink in os.supports_dir_fd
)
_SAFE_FAILED_CLEANUP_SUPPORTED = (
    _SAFE_STALE_CLEANUP_SUPPORTED
    and os.rename in os.supports_dir_fd
    and os.mkdir in os.supports_dir_fd
    and os.rmdir in os.supports_dir_fd
    and shutil.rmtree.avoids_symlink_attacks
)
REVIEW_ARTIFACTS_RELDIR = "artifacts/review"

DirectoryIdentity = tuple[int, int]


_QUARANTINE_PREFIX = ".failed-review-"
_QUARANTINE_ENTRY = "media"
_STAGING_PREFIX = ".staging-review-"
_CLEANUP_MARKER = ".failed-review-owner"
_STALE_QUARANTINE_AGE_SECONDS = 24 * 60 * 60
_STALE_QUARANTINE_LIMIT = 32
_active_stage_leases: dict[DirectoryIdentity, int] = {}
_stage_leases_lock = Lock()

MediaIdentity = tuple[int, int, int, int, int]


def _dir_identity(metadata: os.stat_result) -> DirectoryIdentity:
    """``(st_dev, st_ino)``; valid only while the entry exists (inode numbers can be reused)."""
    return (metadata.st_dev, metadata.st_ino)


def _is_created_dir(metadata: os.stat_result, identity: DirectoryIdentity) -> bool:
    return stat.S_ISDIR(metadata.st_mode) and _dir_identity(metadata) == identity


def _media_identity(metadata: os.stat_result) -> MediaIdentity:
    return file_stamp(metadata)


def _trusted_dir(metadata: os.stat_result, *, private: bool = False) -> bool:
    forbidden = 0o077 if private else 0o022
    return (
        stat.S_ISDIR(metadata.st_mode)
        and metadata.st_uid == os.geteuid()
        and not metadata.st_mode & forbidden
    )


def _require_trusted_dir(metadata: os.stat_result, path: Path, *, private: bool = False) -> None:
    """Refuse (``ReviewPrivacyError``) a review folder another user owns or can write."""
    if _trusted_dir(metadata, private=private):
        return
    foreign = metadata.st_uid != os.geteuid()
    if private:
        reason = ReviewPrivacyReason.STAGING_OWNER if foreign else ReviewPrivacyReason.STAGING_MODE
    else:
        reason = (
            ReviewPrivacyReason.ARTIFACTS_OWNER
            if foreign
            else ReviewPrivacyReason.ARTIFACTS_WRITABLE
        )
    raise ReviewPrivacyError(path, reason, mode=metadata.st_mode)


def _release_stage_lease(identity: DirectoryIdentity) -> None:
    with _stage_leases_lock:
        stage_fd = _active_stage_leases.pop(identity, None)
    if stage_fd is not None:
        os.close(stage_fd)


def _hash_stage_wav(staging_dir: Path, identity: DirectoryIdentity) -> tuple[str, MediaIdentity]:
    """Hash through a pinned no-follow fd outside the project commit lock."""
    stage_fd = open_nofollow_dir(staging_dir)
    try:
        if not _is_created_dir(os.fstat(stage_fd), identity):
            raise RuntimeError("review staging directory changed before hashing")
        media_fd = os.open("mix.wav", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=stage_fd)
        try:
            before = os.fstat(media_fd)
            if not stat.S_ISREG(before.st_mode):
                raise RuntimeError("review mix changed before hashing")
            digest = hashlib.sha256()
            while chunk := os.read(media_fd, 1024 * 1024):
                digest.update(chunk)
            after = os.fstat(media_fd)
            if _media_identity(after) != _media_identity(before):
                raise RuntimeError("review mix changed during hashing")
            return digest.hexdigest(), _media_identity(after)
        finally:
            os.close(media_fd)
    finally:
        os.close(stage_fd)


def _created_dir_identity(version_dir: Path) -> DirectoryIdentity:
    """Record the identity through a pinned descriptor before media is written."""
    root_fd = open_nofollow_dir(version_dir.parent)
    try:
        staging_fd = open_nofollow_dir(version_dir.name, dir_fd=root_fd)
        try:
            identity = _dir_identity(os.fstat(staging_fd))
            current = os.stat(version_dir.name, dir_fd=root_fd, follow_symlinks=False)
            if not _is_created_dir(current, identity):
                raise RuntimeError("review staging directory changed during identity read")
            return identity
        finally:
            os.close(staging_fd)
    finally:
        os.close(root_fd)


def promote_staged_version(
    staging_dir: Path,
    identity: DirectoryIdentity,
    version_id: str,
    *,
    expected_media: MediaIdentity,
) -> Path:
    """Publish complete media with one no-replace rename under the caller's commit lock."""
    if not _SAFE_FAILED_CLEANUP_SUPPORTED:
        raise OSError(errno.ENOTSUP, "safe review publication requires directory descriptors")
    root_fd = open_nofollow_dir(staging_dir.parent)
    try:
        root_stat = os.fstat(root_fd)
        _require_trusted_dir(root_stat, staging_dir.parent)
        current = os.stat(staging_dir.name, dir_fd=root_fd, follow_symlinks=False)
        if not _is_created_dir(current, identity) or not _trusted_dir(current, private=True):
            raise RuntimeError("review staging directory changed before publication")
        rename_noreplace(staging_dir.name, version_id, root_fd)
        promoted_fd = open_nofollow_dir(version_id, dir_fd=root_fd)
        try:
            promoted = os.fstat(promoted_fd)
            current = os.stat(version_id, dir_fd=root_fd, follow_symlinks=False)
            if (
                not _is_created_dir(promoted, identity)
                or not _is_created_dir(current, identity)
                or not _trusted_dir(promoted, private=True)
            ):
                raise RuntimeError("review staging directory changed during publication")
            media_fd = os.open("mix.wav", os.O_RDONLY | os.O_NOFOLLOW, dir_fd=promoted_fd)
            try:
                media_stat = os.fstat(media_fd)
                current_media = os.stat("mix.wav", dir_fd=promoted_fd, follow_symlinks=False)
                if (
                    not stat.S_ISREG(media_stat.st_mode)
                    or _media_identity(media_stat) != expected_media
                    or _media_identity(current_media) != expected_media
                ):
                    raise RuntimeError("review mix changed during publication")
            finally:
                os.close(media_fd)
        finally:
            os.close(promoted_fd)
        return staging_dir.with_name(version_id)
    finally:
        os.close(root_fd)
        _release_stage_lease(identity)


def _new_id() -> str:
    return uuid.uuid4().hex[:12]


class MixUnavailableError(CodedValueError):
    """No current mix can be published; ``code`` is the typed reason (HTTP 409)."""


class StaleMixError(MixUnavailableError):
    """A preview or master no longer represents the current mix."""


class NoMixError(MixUnavailableError):
    """The project has no rendered premix or master yet."""

    def __init__(self, message: str) -> None:
        super().__init__(message, code="no_mix")


def resolve_source_mix(
    project: EpisodeProject,
    *,
    prefer: str = "premix",
    defaults: EffectiveConfig,
) -> tuple[Path, str]:
    """Return (absolute wav path, source label). Prefer premix, else mastered.

    Refuses a premix that's behind the project (a volume, mute or edit since the
    last Refresh) and a master that wasn't mastered from the current premix, so a
    review version never freezes an outdated mix. While ``premix.wav`` exists, a
    master with no ``mastered.hash`` (mastered before it existed) or whose premix
    was re-mixed, copied or restored since is refused until export re-masters it.
    With no premix (an imported or legacy episode that only has ``mastered.wav``)
    there is nothing to compare against, so that master publishes as-is.
    """
    if premix_is_stale(project, defaults=defaults):
        raise StaleMixError(
            "premix.wav is out of date (edits, volume or mute changed since the last "
            "Refresh), and so is any master built from it; Refresh (render-preview) "
            "before publishing a review version, then export for a mastered one",
            code="stale_mix",
        )
    paths = {"premix": premix_path(project), "mastered": mastered_path(project)}
    order = [prefer, "mastered", "premix"] if prefer == "mastered" else ["premix", "mastered"]
    seen: set[str] = set()
    for name in order:
        if name in seen:
            continue
        seen.add(name)
        path = paths[name]
        if not path.is_file():
            continue
        if name == "mastered" and paths["premix"].is_file() and not mastered_is_fresh(project):
            if read_mastered_hash(project) is None:
                raise StaleMixError(
                    "mastered.wav has no record of the premix it was mastered from "
                    "(mastered before that was tracked, or its last master failed); "
                    "export (or re-run master_loudness) to re-master it, or publish the premix",
                    code="stale_master",
                )
            raise StaleMixError(
                "mastered.wav wasn't mastered from the current premix (re-mixed, copied or "
                "restored since); export (or re-run master_loudness) first, or publish the premix",
                code="stale_master",
            )
        return path.resolve(), name
    raise NoMixError(
        "this project has no mix yet (no premix.wav or mastered.wav); Refresh "
        "(render-preview) to render one before publishing a review version"
    )


def list_versions(project: EpisodeProject) -> list[ReviewMixVersion]:
    return list(project.review.versions)


def get_version(project: EpisodeProject, version_id: str) -> ReviewMixVersion:
    for v in project.review.versions:
        if v.id == version_id:
            return v
    raise CodedKeyError(f"review version not found: {version_id}", code="review_version_not_found")


def review_artifacts_dir(project: EpisodeProject) -> Path:
    """Root that every frozen review mix must resolve inside (same dir writers use)."""
    return project.workspace_path() / REVIEW_ARTIFACTS_RELDIR


class TimelineSnapshot(TypedDict):
    """``timeline.json``: the guest-sanitized ProjectView a version was published with."""

    format: int
    view: dict[str, Any]
    picture: NotRequired[Mapping[str, Any]]  # a PicturePlan; older versions have none


TIMELINE_SNAPSHOT_NAME = "timeline.json"
TIMELINE_SNAPSHOT_FORMAT = 1
_TIMELINE_SNAPSHOT_MAX_BYTES = 64 * 1024 * 1024

_MISSING_ERRNOS = frozenset({errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.ENAMETOOLONG})


def _resolve_review_media(
    project: EpisodeProject, stored: str, *, version_id: str, field: str
) -> Path:
    """Resolve a persisted review-media relpath; reject escapes from artifacts/review/."""
    try:
        return resolve_within(review_artifacts_dir(project), stored, base=project.workspace_path())
    except ValueError:
        log.warning(
            "Refusing review version %s %s outside %s/", version_id, field, REVIEW_ARTIFACTS_RELDIR
        )
        raise CodedValueError(
            f"review version {version_id}: {field} must stay under {REVIEW_ARTIFACTS_RELDIR}/",
            code="review_media_outside_workspace",
        ) from None
    except RuntimeError as exc:
        raise _unresolvable(version_id, field, exc) from None
    except OSError as exc:
        if exc.errno not in _MISSING_ERRNOS:
            raise
        raise _unresolvable(version_id, field, exc) from None


def _unresolvable(version_id: str, field: str, exc: BaseException) -> CodedFileNotFoundError:
    log.warning("Cannot resolve review version %s %s", version_id, field, exc_info=exc)
    return CodedFileNotFoundError(
        f"review version {version_id}: {field} cannot be resolved",
        code="review_media_not_found",
    )


def _is_file(path: Path) -> bool:
    try:
        return path.is_file()
    except OSError as exc:
        if exc.errno in _MISSING_ERRNOS:
            return False
        raise


def version_audio_path(project: EpisodeProject, version_id: str) -> Path:
    """Return the absolute frozen mix.wav; ValueError if it escapes artifacts/review/."""
    ver = get_version(project, version_id)
    path = _resolve_review_media(
        project, ver.audio_relpath, version_id=version_id, field="audio_relpath"
    )
    if not _is_file(path):
        raise CodedFileNotFoundError(
            f"review mix missing: {path}",
            code="review_media_not_found",
        )
    return path


def has_version_audio(project: EpisodeProject, version_id: str) -> bool:
    """Whether the frozen mix.wav is on disk; a path escaping artifacts/review/ still raises.

    Duplicated and downloaded projects carry the versions without their files.
    """
    try:
        version_audio_path(project, version_id)
    except CodedFileNotFoundError:
        return False
    return True


def version_mp3_path(project: EpisodeProject, version_id: str) -> Path | None:
    """Return absolute mix.mp3 path when present and resolvable, else None; ValueError if it escapes artifacts/review/."""
    ver = get_version(project, version_id)
    if not ver.mp3_relpath:
        return None
    try:
        path = _resolve_review_media(
            project, ver.mp3_relpath, version_id=version_id, field="mp3_relpath"
        )
    except CodedFileNotFoundError:
        return None
    if not _is_file(path):
        return None
    return path


def _clean_stale_mp3_temps(version_dir: Path) -> None:
    """Bound best-effort cleanup to old regular retry files in one pinned version dir."""
    if not _SAFE_STALE_CLEANUP_SUPPORTED:
        log.debug("Skipping stale review MP3 cleanup without descriptor-relative file operations")
        return
    cutoff = time.time() - _STALE_MP3_TEMP_AGE_SECONDS
    inspected = 0
    directory_fd = -1
    try:
        directory_fd = open_nofollow_dir(version_dir.anchor)
        for component in version_dir.parts[1:]:
            child_fd = open_nofollow_dir(component, dir_fd=directory_fd)
            os.close(directory_fd)
            directory_fd = child_fd
        with os.scandir(directory_fd) as entries:
            for entry in entries:
                if inspected >= _STALE_MP3_TEMP_CLEANUP_LIMIT:
                    break
                if not (entry.name.startswith(".mix-") and entry.name.endswith(".mp3")):
                    continue
                inspected += 1
                try:
                    metadata = os.stat(entry.name, dir_fd=directory_fd, follow_symlinks=False)
                    if not stat.S_ISREG(metadata.st_mode) or metadata.st_mtime > cutoff:
                        continue
                    current = os.stat(entry.name, dir_fd=directory_fd, follow_symlinks=False)
                    if _dir_identity(current) != _dir_identity(metadata):
                        continue
                    os.unlink(entry.name, dir_fd=directory_fd)
                except OSError:
                    log.warning("Could not remove stale review MP3 %s", entry.name, exc_info=True)
    except OSError:
        log.warning("Could not scan review MP3 retries in %s", version_dir, exc_info=True)
    finally:
        if directory_fd >= 0:
            os.close(directory_fd)


def clean_created_version(
    version_dir: Path, identity: DirectoryIdentity, *, project: EpisodeProject | None = None
) -> None:
    """Clean by identity; acquire the project lock when the caller supplies its project."""
    if project is None:
        # Callers either own the commit lock or are cleaning a private stage.
        _clean_created_version_locked(version_dir, identity)
    else:
        with project_commit_lock(project):
            _clean_created_version_locked(version_dir, identity)


def _clean_created_version_locked(version_dir: Path, identity: DirectoryIdentity) -> None:
    if not _SAFE_FAILED_CLEANUP_SUPPORTED:
        log.warning("Safe review cleanup is unavailable; keeping %s", version_dir)
        return
    root = version_dir.parent
    root_fd: int | None = None
    quarantine_fd: int | None = None
    quarantine: Path | None = None
    media_moved = False
    try:
        root_fd = open_nofollow_dir(root)
        public = version_dir.name
        try:
            current = os.stat(public, dir_fd=root_fd, follow_symlinks=False)
        except FileNotFoundError:
            log.debug("Review version directory already removed: %s", version_dir)
            return
        if not _is_created_dir(current, identity):
            log.warning("Review version directory changed; keeping %s", version_dir)
            return
        quarantine_name = f"{_QUARANTINE_PREFIX}{uuid.uuid4().hex}"
        os.mkdir(quarantine_name, dir_fd=root_fd)
        quarantine = root / quarantine_name
        quarantine_fd = open_nofollow_dir(quarantine_name, dir_fd=root_fd)
        moved = _QUARANTINE_ENTRY
        marker = {"name": version_dir.name, "dev": identity[0], "ino": identity[1]}
        marker_fd = os.open(
            _CLEANUP_MARKER,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=quarantine_fd,
        )
        try:
            payload = json.dumps(marker).encode()
            if os.write(marker_fd, payload) != len(payload):
                raise OSError(errno.EIO, "incomplete review cleanup marker")
        finally:
            os.close(marker_fd)
        os.rename(public, moved, src_dir_fd=root_fd, dst_dir_fd=quarantine_fd)
        media_moved = True
        after = os.stat(moved, dir_fd=quarantine_fd, follow_symlinks=False)
        if not _is_created_dir(after, identity):
            restored = False
            with suppress(OSError):
                # Return a replacement to its public name only when vacant. Never
                # overwrite the directory another writer may have placed there.
                rename_noreplace(f"{quarantine_name}/{_QUARANTINE_ENTRY}", public, root_fd)
                restored = True
            if restored:
                os.unlink(_CLEANUP_MARKER, dir_fd=quarantine_fd)
            log.warning(
                "Review version directory changed during quarantine; keeping %s", quarantine
            )
            return
        shutil.rmtree(moved, dir_fd=quarantine_fd)
        os.unlink(_CLEANUP_MARKER, dir_fd=quarantine_fd)
    finally:
        if quarantine_fd is not None and not media_moved:
            with suppress(OSError):
                os.unlink(_CLEANUP_MARKER, dir_fd=quarantine_fd)
        for fd in (quarantine_fd,):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    log.warning("Could not close review cleanup descriptor %d", fd, exc_info=True)
        if quarantine is not None and root_fd is not None:
            try:
                os.rmdir(quarantine.name, dir_fd=root_fd)
            except OSError:
                # A changed directory or failed removal stays available for inspection.
                log.warning("Keeping failed review quarantine %s", quarantine)
        if root_fd is not None:
            try:
                os.close(root_fd)
            except OSError:
                log.warning("Could not close review cleanup descriptor %d", root_fd, exc_info=True)


def _eligible_quarantine(quarantine_fd: int, cutoff: float) -> bool:
    with os.scandir(quarantine_fd) as contents:
        names: set[str] = set()
        for item in contents:
            names.add(item.name)
            if len(names) > 2:
                return False
        if names != {_CLEANUP_MARKER, _QUARANTINE_ENTRY}:
            return False
    marker_stat = os.stat(_CLEANUP_MARKER, dir_fd=quarantine_fd, follow_symlinks=False)
    if (
        not stat.S_ISREG(marker_stat.st_mode)
        or marker_stat.st_uid != os.geteuid()
        or marker_stat.st_mode & 0o077
        or marker_stat.st_mtime > cutoff
    ):
        return False
    marker_fd = os.open(_CLEANUP_MARKER, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=quarantine_fd)
    try:
        marker = json.loads(os.read(marker_fd, 512))
    finally:
        os.close(marker_fd)
    media_stat = os.stat(_QUARANTINE_ENTRY, dir_fd=quarantine_fd, follow_symlinks=False)
    return (
        _is_created_dir(media_stat, (marker["dev"], marker["ino"]))
        and media_stat.st_uid == os.geteuid()
        and isinstance(marker["name"], str)
    )


def sweep_stale_quarantines(project: EpisodeProject) -> None:
    """Stream candidates with bounded memory; delete outside project locks."""
    if not _SAFE_FAILED_CLEANUP_SUPPORTED:
        return
    root = review_artifacts_dir(project)
    if not root.is_dir():
        return
    root_fd = open_nofollow_dir(root.resolve(strict=True))
    try:
        root_stat = os.fstat(root_fd)
        # An untrusted writer must not be able to forge cleanup authority.
        if root_stat.st_uid != os.geteuid() or root_stat.st_mode & 0o022:
            return
        cutoff = time.time() - _STALE_QUARANTINE_AGE_SECONDS
        oldest: list[tuple[float, str]] = []
        with os.scandir(root_fd) as entries:
            for entry in entries:
                name = entry.name
                if not name.startswith((_QUARANTINE_PREFIX, _STAGING_PREFIX)):
                    continue
                candidate_fd: int | None = None
                try:
                    candidate_fd = open_nofollow_dir(name, dir_fd=root_fd)
                    directory = os.fstat(candidate_fd)
                    if not _trusted_dir(directory):
                        continue
                    current = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
                    if not _is_created_dir(current, _dir_identity(directory)):
                        continue
                    if name.startswith(_STAGING_PREFIX):
                        if not _trusted_dir(directory, private=True) or directory.st_mtime > cutoff:
                            continue
                        try:
                            flock_exclusive_nonblocking(candidate_fd)
                        except BlockingIOError:
                            continue
                    elif not _eligible_quarantine(candidate_fd, cutoff):
                        continue
                    item = (-directory.st_mtime, name)
                    if len(oldest) < _STALE_QUARANTINE_LIMIT:
                        heapq.heappush(oldest, item)
                    elif item > oldest[0]:
                        heapq.heapreplace(oldest, item)
                except (OSError, ValueError, KeyError, TypeError):
                    log.warning("Keeping unsafe review quarantine %s", name, exc_info=True)
                finally:
                    if candidate_fd is not None:
                        os.close(candidate_fd)
        for _, name in sorted(oldest, reverse=True):
            quarantine_fd: int | None = None
            try:
                quarantine_fd = open_nofollow_dir(name, dir_fd=root_fd)
                dir_stat = os.fstat(quarantine_fd)
                current = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
                if not _is_created_dir(current, _dir_identity(dir_stat)) or not _trusted_dir(
                    dir_stat
                ):
                    continue
                if name.startswith(_STAGING_PREFIX):
                    if not _trusted_dir(dir_stat, private=True) or dir_stat.st_mtime > cutoff:
                        continue
                    try:
                        flock_exclusive_nonblocking(quarantine_fd)
                    except BlockingIOError:
                        continue
                    # Stage names are private and never referenced by a committed project.
                    _clean_created_version_locked(root / name, _dir_identity(dir_stat))
                    continue
                if not _eligible_quarantine(quarantine_fd, cutoff):
                    continue
                shutil.rmtree(_QUARANTINE_ENTRY, dir_fd=quarantine_fd)
                os.unlink(_CLEANUP_MARKER, dir_fd=quarantine_fd)
                os.rmdir(name, dir_fd=root_fd)
            except (OSError, ValueError, KeyError, TypeError):
                log.warning("Keeping unsafe review quarantine %s", name, exc_info=True)
            finally:
                if quarantine_fd is not None:
                    os.close(quarantine_fd)
    finally:
        os.close(root_fd)


def discard_created_version(
    version_dir: Path, identity: DirectoryIdentity, *, project: EpisodeProject | None = None
) -> None:
    """Best-effort ``clean_created_version`` for error paths; logs a failure, never raises.

    Callers are already propagating an error, so a cleanup failure must not mask it.
    """
    try:
        clean_created_version(version_dir, identity, project=project)
    except BaseException:
        log.warning("Could not remove review version directory %s", version_dir, exc_info=True)
    finally:
        _release_stage_lease(identity)


def _clone_pinned_wav(source_fd: int, snapshot: Path) -> bool:
    """Clone from the pinned source descriptor into a separate inode when supported."""
    try:
        kernel = host_platform.syscall_kernel()
        if kernel == "darwin":
            libc = ctypes.CDLL(None, use_errno=True)
            clone = libc.fclonefileat
            clone.argtypes = (ctypes.c_int, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32)
            clone.restype = ctypes.c_int
            directory_fd = open_nofollow_dir(snapshot.parent)
            try:
                if clone(source_fd, directory_fd, os.fsencode(snapshot.name), 0) != 0:
                    raise OSError(ctypes.get_errno(), "fclonefileat failed")
            finally:
                os.close(directory_fd)
            return True
        if kernel == "linux":
            with snapshot.open("xb") as output:
                fcntl.ioctl(output.fileno(), 0x40049409, source_fd)  # FICLONE
            return True
    except (OSError, AttributeError):
        snapshot.unlink(missing_ok=True)
    return False


def encode_version_mp3(
    project: EpisodeProject,
    version_id: str,
    *,
    eng: FFmpegEngine | None = None,
) -> Path:
    """Ensure ``mix.mp3`` exists for *version_id*; update ``mp3_relpath``."""
    ver = get_version(project, version_id)
    existing = version_mp3_path(project, version_id)
    if existing is not None:
        return existing
    wav = version_audio_path(project, version_id)
    review_root = review_artifacts_dir(project)
    resolved_root = review_root.resolve(strict=True)
    if not wav.is_relative_to(resolved_root):
        raise RuntimeError("review artifacts directory changed during MP3 retry")
    mp3_rel = f"{REVIEW_ARTIFACTS_RELDIR}/{version_id}/mix.mp3"
    version_dir = (resolved_root / version_id).resolve()
    if not version_dir.is_relative_to(resolved_root):
        raise CodedValueError(
            "review version directory must stay under artifacts/review/",
            code="review_media_outside_workspace",
        )
    version_dir.mkdir(parents=True, exist_ok=True)
    mp3_path = version_dir / "mix.mp3"
    engine = eng or FFmpegEngine()
    _clean_stale_mp3_temps(version_dir)
    with tempfile.NamedTemporaryFile(
        prefix=".mix-", suffix=".mp3", dir=version_dir, delete=False
    ) as temporary:
        temporary_path = Path(temporary.name)
    try:
        # FFmpeg needs a path with an inode independent of the mutable source.
        # Clone from the pinned descriptor when possible, otherwise copy it.
        with tempfile.TemporaryDirectory(prefix="review-source-") as source_dir:
            snapshot = Path(source_dir) / "mix.wav"
            with open_pinned_media(wav) as source_file:
                if not _clone_pinned_wav(source_file.fileno(), snapshot):
                    with snapshot.open("xb") as snapshot_file:
                        shutil.copyfileobj(source_file, snapshot_file, length=1024 * 1024)
            engine.export_mp3(snapshot, temporary_path, bitrate_kbps=_REVIEW_MP3_BITRATE_KBPS)

        def check_review_root() -> None:
            if review_root.resolve(strict=True) != resolved_root:
                raise RuntimeError("review artifacts directory changed during MP3 retry")

        publish_completed_file(temporary_path, mp3_path, before_replace=check_review_root)
        check_review_root()
    finally:
        try:
            temporary_path.unlink(missing_ok=True)
        except OSError:
            log.warning("Could not remove temporary review MP3 %s", temporary_path, exc_info=True)
    ver.mp3_relpath = mp3_rel
    return mp3_path.resolve()


def stage_version(
    project: EpisodeProject,
    *,
    label: str,
    prefer: str = "premix",
    eng: FFmpegEngine | None = None,
    on_media_created: Callable[[Path, DirectoryIdentity], None],
    on_media_ready: Callable[[MediaIdentity], None] | None = None,
    defaults: EffectiveConfig,
    timeline_snapshot: Callable[[], TimelineSnapshot] | None = None,
) -> ReviewMixVersion:
    """Copy current premix/mastered into private staging (+ mix.mp3).

    ``timeline_snapshot`` builds the guest-sanitized timeline frozen beside the mix as
    ``timeline.json`` (#3605); a failure discards the stage like any other media step.

    Creates media only; ``project.review`` is untouched until ``attach_version``.

    ``on_media_created(version_dir, identity)`` is required: it hands the caller
    the private stage needed to promote or discard media and release its lease.
    """
    text = (label or "").strip()
    if not text:
        raise CodedValueError("label is required. Name the review version.", code="empty_text")
    src, source = resolve_source_mix(project, prefer=prefer, defaults=defaults)
    if not _SAFE_FAILED_CLEANUP_SUPPORTED:
        raise OSError(errno.ENOTSUP, "safe review publication requires directory descriptors")
    vid = _new_id()
    rel = f"{REVIEW_ARTIFACTS_RELDIR}/{vid}/mix.wav"
    review_root = review_artifacts_dir(project)
    review_root.mkdir(parents=True, exist_ok=True)
    resolved_root = review_root.resolve(strict=True)
    version_dir = resolved_root / f"{_STAGING_PREFIX}{uuid.uuid4().hex}"
    root_fd = open_nofollow_dir(resolved_root)
    initial_identity: DirectoryIdentity
    stage_fd: int | None = None
    leased = False
    made_stage = False
    try:
        _require_trusted_dir(os.fstat(root_fd), resolved_root)
        os.mkdir(version_dir.name, 0o700, dir_fd=root_fd)
        made_stage = True
        stage_fd = open_nofollow_dir(version_dir.name, dir_fd=root_fd)
        os.fchmod(stage_fd, 0o700)
        _require_trusted_dir(os.fstat(stage_fd), version_dir, private=True)
        try:
            initial_identity = _dir_identity(
                os.stat(version_dir.name, dir_fd=root_fd, follow_symlinks=False)
            )
        except OSError:
            initial_identity = _dir_identity(os.fstat(stage_fd))
        flock_exclusive_nonblocking(stage_fd)
        with _stage_leases_lock:
            _active_stage_leases[initial_identity] = stage_fd
        leased = True
    except BaseException:
        if made_stage:
            try:
                cleanup_identity = _dir_identity(
                    os.fstat(stage_fd)
                    if stage_fd is not None
                    else os.stat(version_dir.name, dir_fd=root_fd, follow_symlinks=False)
                )
            except OSError:
                log.warning(
                    "Could not identify new review stage %s; keeping for sweep", version_dir
                )
            else:
                discard_created_version(version_dir, cleanup_identity)
        raise
    finally:
        os.close(root_fd)
        if stage_fd is not None and not leased:
            os.close(stage_fd)
    try:
        created_identity = _created_dir_identity(version_dir)
        if created_identity != initial_identity:
            raise RuntimeError("review staging directory changed during creation")
    except BaseException:
        discard_created_version(version_dir, initial_identity)
        raise
    dest = version_dir / "mix.wav"
    mp3_rel = f"{REVIEW_ARTIFACTS_RELDIR}/{vid}/mix.mp3"
    mp3_path = version_dir / "mix.mp3"
    try:
        on_media_created(version_dir, created_identity)
        assert stage_fd is not None
        wav_fd = os.open(
            "mix.wav",
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=stage_fd,
        )
        with os.fdopen(wav_fd, "wb") as staged_file, src.open("rb") as source_file:
            shutil.copyfileobj(source_file, staged_file)
        mp3_fd = os.open(
            "mix.mp3",
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
            0o600,
            dir_fd=stage_fd,
        )
        os.close(mp3_fd)
        engine = eng or FFmpegEngine()
        engine.export_mp3(dest, mp3_path, bitrate_kbps=_REVIEW_MP3_BITRATE_KBPS)
        mp3_stat = os.stat("mix.mp3", dir_fd=stage_fd, follow_symlinks=False)
        if not stat.S_ISREG(mp3_stat.st_mode):
            raise RuntimeError("review MP3 changed during staging")
        if timeline_snapshot is not None:
            _write_timeline_snapshot(stage_fd, timeline_snapshot())
        wav_hash, media_identity = _hash_stage_wav(version_dir, created_identity)
        ver = ReviewMixVersion(
            id=vid,
            label=text,
            created_at=_now_iso(),
            audio_relpath=rel,
            sha256=wav_hash,
            source=source,
            mp3_relpath=mp3_rel,
        )
        if review_root.resolve(strict=True) != resolved_root:
            raise RuntimeError("review artifacts directory changed during publication")
        if on_media_ready is not None:
            on_media_ready(media_identity)
    except BaseException:
        discard_created_version(version_dir, created_identity)
        raise
    return ver


def _write_timeline_snapshot(stage_fd: int, snapshot: TimelineSnapshot) -> None:
    """Write ``timeline.json`` through the pinned stage descriptor, private and exclusive.

    A snapshot over the read cap is not written: the reader would refuse it for every
    guest for good, so the version publishes without one and plays live, as before.
    """
    payload = json.dumps(snapshot, sort_keys=True, separators=(",", ":")).encode()
    if len(payload) > _TIMELINE_SNAPSHOT_MAX_BYTES:
        log.warning(
            "Review timeline snapshot is %d bytes, over the %d byte cap; publishing without it",
            len(payload),
            _TIMELINE_SNAPSHOT_MAX_BYTES,
        )
        return
    fd = os.open(
        TIMELINE_SNAPSHOT_NAME,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
        0o600,
        dir_fd=stage_fd,
    )
    try:
        # os.write, not a file object: durable writes elsewhere are ratcheted (test_raw_durable_writes).
        view = memoryview(payload)
        while view:
            view = view[os.write(fd, view) :]
        os.fsync(fd)
    finally:
        os.close(fd)


def _read_pinned_timeline(directory: Path) -> bytes:
    dir_fd = open_nofollow_dir(directory)
    try:
        fd = os.open(TIMELINE_SNAPSHOT_NAME, os.O_RDONLY | os.O_NOFOLLOW, dir_fd=dir_fd)
    finally:
        os.close(dir_fd)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise OSError(errno.EINVAL, "review timeline is not a regular file")
        data = handle.read(_TIMELINE_SNAPSHOT_MAX_BYTES + 1)
    if len(data) > _TIMELINE_SNAPSHOT_MAX_BYTES:
        raise OSError(errno.EFBIG, "review timeline snapshot is too large")
    return data


def version_timeline_snapshot(project: EpisodeProject, version_id: str) -> TimelineSnapshot | None:
    """The frozen timeline of *version_id*, or None for an absent or damaged (logged) file."""
    try:
        get_version(project, version_id)
    except KeyError:
        return None
    return read_review_timeline_snapshot(review_artifacts_dir(project) / version_id)


def read_review_timeline_snapshot(directory: Path) -> TimelineSnapshot | None:
    """Read a validated snapshot from the directory of an already resolved version."""
    version_id = directory.name
    try:
        data = _read_pinned_timeline(directory)
    except OSError as exc:
        if exc.errno not in _MISSING_ERRNOS:
            log.warning("Cannot read review timeline of version %s: %s", version_id, exc)
        return None
    try:
        snapshot = json.loads(data)
    except ValueError:
        log.warning("Review timeline snapshot of version %s is not valid JSON", version_id)
        return None
    view = snapshot.get("view") if isinstance(snapshot, dict) else None
    duration = view.get("timeline_duration_sec") if isinstance(view, dict) else None
    if (
        not isinstance(snapshot, dict)
        or snapshot.get("format") != TIMELINE_SNAPSHOT_FORMAT
        or not isinstance(view, dict)
        or isinstance(duration, bool)
        or not isinstance(duration, int | float)
    ):
        log.warning("Review timeline snapshot of version %s has an unknown shape", version_id)
        return None
    return cast(TimelineSnapshot, snapshot)


def attach_version(
    project: EpisodeProject, ver: ReviewMixVersion, *, set_active: bool = True
) -> ReviewMixVersion:
    """Record an already-promoted version on the project."""
    audio = review_artifacts_dir(project) / ver.id / "mix.wav"
    if not audio.is_file():
        raise FileNotFoundError(f"review version has not been promoted: {ver.id}")
    project.review.versions.append(ver)
    if set_active:
        project.review.active_version_id = ver.id
    return ver


def publish_version(
    project: EpisodeProject,
    *,
    label: str,
    prefer: str = "premix",
    set_active: bool = True,
    eng: FFmpegEngine | None = None,
    on_media_created: Callable[[Path, DirectoryIdentity], None] | None = None,
    defaults: EffectiveConfig,
) -> ReviewMixVersion:
    """Stage media, then attach it to the project in one call.

    Convenience wrapper for callers without a cross-process commit (tests, scripts).
    Services call ``stage_version`` outside ``project_commit_lock`` and
    ``attach_version`` inside the commit (see ``ReviewService.publish``).
    """
    created: tuple[Path, DirectoryIdentity] | None = None
    media_identity: MediaIdentity | None = None

    def remember(path: Path, identity: DirectoryIdentity) -> None:
        nonlocal created
        created = (path, identity)
        if on_media_created is not None:
            on_media_created(path, identity)

    def remember_media(identity: MediaIdentity) -> None:
        nonlocal media_identity
        media_identity = identity

    sweep_stale_quarantines(project)
    ver = stage_version(
        project,
        label=label,
        prefer=prefer,
        eng=eng,
        on_media_created=remember,
        on_media_ready=remember_media,
        defaults=defaults,
    )
    assert created is not None
    assert media_identity is not None
    try:
        with project_commit_lock(project):
            try:
                promote_staged_version(
                    created[0], created[1], ver.id, expected_media=media_identity
                )
                return attach_version(project, ver, set_active=set_active)
            except BaseException:
                discard_created_version(created[0], created[1])
                discard_created_version(created[0].with_name(ver.id), created[1])
                raise
    except BaseException:
        discard_created_version(created[0], created[1])
        raise


def set_active_version(
    project: EpisodeProject,
    version_id: str | None,
) -> str | None:
    if version_id is None or version_id == "":
        project.review.active_version_id = None
        return None
    get_version(project, version_id)
    project.review.active_version_id = version_id
    return version_id

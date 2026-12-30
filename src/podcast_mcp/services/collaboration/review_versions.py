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
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from threading import Lock

from podcast_mcp.util import host_platform

if host_platform.current().is_posix:
    import fcntl

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.models import EpisodeProject, ReviewMixVersion
from podcast_mcp.services.collaboration.review_shared_media import link_same_mix
from podcast_mcp.services.collaboration.review_versions_lookup import (
    _TIMELINE_SNAPSHOT_MAX_BYTES,
    REVIEW_ARTIFACTS_RELDIR,
    TIMELINE_SNAPSHOT_FORMAT,
    TIMELINE_SNAPSHOT_NAME,
    DirectoryIdentity,
    MediaIdentity,
    MixUnavailableError,
    NoMixError,
    StaleMixError,
    TimelineSnapshot,
    _created_dir_identity,
    _dir_identity,
    _is_created_dir,
    _media_identity,
    _require_trusted_dir,
    _trusted_dir,
    attach_version,
    get_version,
    list_versions,
    read_review_timeline_snapshot,
    resolve_source_mix,
    review_artifacts_dir,
    set_active_version,
    version_audio_path,
    version_mp3_path,
    version_timeline_snapshot,
)

__all__ = [
    "REVIEW_ARTIFACTS_RELDIR",
    "TIMELINE_SNAPSHOT_FORMAT",
    "TIMELINE_SNAPSHOT_NAME",
    "DirectoryIdentity",
    "MediaIdentity",
    "MixUnavailableError",
    "NoMixError",
    "StaleMixError",
    "TimelineSnapshot",
    "attach_version",
    "clean_created_version",
    "discard_created_version",
    "encode_version_mp3",
    "get_version",
    "list_versions",
    "promote_staged_version",
    "publish_version",
    "read_review_timeline_snapshot",
    "resolve_source_mix",
    "review_artifacts_dir",
    "set_active_version",
    "stage_version",
    "sweep_stale_quarantines",
    "version_audio_path",
    "version_mp3_path",
    "version_timeline_snapshot",
]
from podcast_mcp.util.atomic_directory import rename_noreplace
from podcast_mcp.util.atomic_file import publish_completed_file
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.datetime_utils import now_iso as _now_iso
from podcast_mcp.util.file_locks import flock_exclusive_nonblocking
from podcast_mcp.util.pinned_media import (
    descriptor_walk_supported,
    open_nofollow_dir,
    open_pinned_media,
)
from podcast_mcp.util.project_state import project_commit_lock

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
_QUARANTINE_PREFIX = ".failed-review-"
_QUARANTINE_ENTRY = "media"
_STAGING_PREFIX = ".staging-review-"
_CLEANUP_MARKER = ".failed-review-owner"
_STALE_QUARANTINE_AGE_SECONDS = 24 * 60 * 60
_STALE_QUARANTINE_LIMIT = 32
_active_stage_leases: dict[DirectoryIdentity, int] = {}
_stage_leases_lock = Lock()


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


def _acquire_stage_directory(
    resolved_root: Path,
    version_dir: Path,
) -> tuple[int, DirectoryIdentity]:
    """Create, trust-check, lock, and verify an exclusive private staging directory."""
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
    assert stage_fd is not None
    return stage_fd, created_identity


def _create_staged(stage_fd: int, name: str) -> int:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
    return os.open(name, flags, 0o600, dir_fd=stage_fd)


def _populate_staged_media(
    project: EpisodeProject,
    stage_fd: int,
    version_dir: Path,
    created_identity: DirectoryIdentity,
    src: Path,
    *,
    eng: FFmpegEngine | None,
    timeline_snapshot: Callable[[], TimelineSnapshot] | None,
) -> tuple[str, MediaIdentity]:
    """Fill the stage with mix.wav, mix.mp3 and optionally timeline.json, and hash the WAV.

    A mix that a committed version already froze is linked to that version's file.
    """
    dest = version_dir / "mix.wav"
    same = link_same_mix(
        project, src, stage_fd, lambda: _hash_stage_wav(version_dir, created_identity)
    )
    if same is None:
        wav_fd = _create_staged(stage_fd, "mix.wav")
        with os.fdopen(wav_fd, "wb") as staged_file, src.open("rb") as source_file:
            shutil.copyfileobj(source_file, staged_file)
    os.close(_create_staged(stage_fd, "mix.mp3"))
    engine = eng or FFmpegEngine()
    engine.export_mp3(dest, version_dir / "mix.mp3", bitrate_kbps=_REVIEW_MP3_BITRATE_KBPS)
    mp3_stat = os.stat("mix.mp3", dir_fd=stage_fd, follow_symlinks=False)
    if not stat.S_ISREG(mp3_stat.st_mode):
        raise RuntimeError("review MP3 changed during staging")
    if timeline_snapshot is not None:
        _write_timeline_snapshot(stage_fd, timeline_snapshot())
    return same or _hash_stage_wav(version_dir, created_identity)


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
    """Copy current premix/mastered (or link the same frozen mix) into private staging (+ mix.mp3).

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
    mp3_rel = f"{REVIEW_ARTIFACTS_RELDIR}/{vid}/mix.mp3"
    review_root = review_artifacts_dir(project)
    review_root.mkdir(parents=True, exist_ok=True)
    resolved_root = review_root.resolve(strict=True)
    version_dir = resolved_root / f"{_STAGING_PREFIX}{uuid.uuid4().hex}"
    stage_fd, created_identity = _acquire_stage_directory(resolved_root, version_dir)
    try:
        on_media_created(version_dir, created_identity)
        wav_hash, media_identity = _populate_staged_media(
            project,
            stage_fd,
            version_dir,
            created_identity,
            src,
            eng=eng,
            timeline_snapshot=timeline_snapshot,
        )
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
    fd = _create_staged(stage_fd, TIMELINE_SNAPSHOT_NAME)
    try:
        # os.write, not a file object: durable writes elsewhere are ratcheted (test_raw_durable_writes).
        view = memoryview(payload)
        while view:
            view = view[os.write(fd, view) :]
        os.fsync(fd)
    finally:
        os.close(fd)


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

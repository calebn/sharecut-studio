"""Read-only lookup, trust checks, and metadata resolution for review mix versions."""

from __future__ import annotations

import errno
import json
import logging
import os
import stat
from collections.abc import Mapping
from pathlib import Path
from typing import Any, NotRequired

from typing_extensions import TypedDict

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.play_audit import (
    mastered_is_fresh,
    mastered_path,
    premix_is_stale,
    premix_path,
    read_mastered_hash,
)
from podcast_mcp.models import EpisodeProject, ReviewMixVersion
from podcast_mcp.services.collaboration import timeline_format
from podcast_mcp.util.coded_error import CodedFileNotFoundError, CodedKeyError, CodedValueError
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.pinned_media import open_nofollow_dir
from podcast_mcp.util.review_privacy_error import ReviewPrivacyError, ReviewPrivacyReason
from podcast_mcp.util.workspace_paths import resolve_within

log = logging.getLogger(__name__)

REVIEW_ARTIFACTS_RELDIR = "artifacts/review"

DirectoryIdentity = tuple[int, int]
MediaIdentity = tuple[int, int, int, int, int]

TIMELINE_SNAPSHOT_NAME = "timeline.json"
TIMELINE_SNAPSHOT_FORMAT = timeline_format.TIMELINE_SNAPSHOT_FORMAT
_TIMELINE_SNAPSHOT_MAX_BYTES = 64 * 1024 * 1024

_MISSING_ERRNOS = frozenset({errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.ENAMETOOLONG})


def _dir_identity(metadata: os.stat_result) -> DirectoryIdentity:
    """``(st_dev, st_ino)``; valid only while the entry exists (inode numbers can be reused)."""
    return (metadata.st_dev, metadata.st_ino)


def _is_created_dir(metadata: os.stat_result, identity: DirectoryIdentity) -> bool:
    return stat.S_ISDIR(metadata.st_mode) and _dir_identity(metadata) == identity


def _media_identity(metadata: os.stat_result) -> MediaIdentity:
    stamp = file_stamp(metadata)
    # Each version that links or drops a shared file moves its ctime, with the bytes unchanged.
    return stamp if metadata.st_nlink == 1 else stamp._replace(ctime_ns=0)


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
    heard: NotRequired[Mapping[str, list[tuple[float, float]]]]
    drawn: NotRequired[Mapping[str, list[tuple[float, float]]]]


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
    """Read a validated snapshot of a resolved version, upgrading an older format in memory."""
    version_id = directory.name
    try:
        data = _read_pinned_timeline(directory)
    except OSError as exc:
        if exc.errno not in _MISSING_ERRNOS:
            log.warning("Cannot read review timeline of version %s: %s", version_id, exc)
        return None
    try:
        snapshot = timeline_format.upgrade_timeline_snapshot(json.loads(data))
    except ValueError:
        log.warning("Review timeline snapshot of version %s is not valid JSON", version_id)
        return None
    view = snapshot.get("view") if snapshot is not None else None
    duration = view.get("timeline_duration_sec") if isinstance(view, dict) else None
    if (
        snapshot is None
        or not isinstance(view, dict)
        or isinstance(duration, bool)
        or not isinstance(duration, int | float)
    ):
        log.warning("Review timeline snapshot of version %s has an unknown shape", version_id)
        return None
    return snapshot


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

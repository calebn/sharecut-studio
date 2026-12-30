"""The project-file record of a source's bucket copy: ``sources[].storage.remote``.

``podcast storage release-local`` writes it with ``released`` true before it deletes a file, and
``restore-local`` flips ``released`` back after a verified restore. Both go through the project
write path, under the project lock, never a raw write. The profile store keeps a hold per profile
naming each project that has freed originals there, written before the record and dropped once
the project has none left, so ``byo remove`` can refuse without opening every project. The copy in the bucket is a fact about the
world, so the record names a bucket profile and an object key and never a credential.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from podcast_mcp.engines.track_media import register_media_sources
from podcast_mcp.models import EpisodeProject, load_project
from podcast_mcp.models.storage import ProjectStorageMode, StorageTarget
from podcast_mcp.models.storage_carry import without_copy
from podcast_mcp.models.timeline import SourceRecording
from podcast_mcp.models.video import MediaStorage, RemoteCopy, StorageMode
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.storage_ledger import LedgerEntry
from podcast_mcp.services.media.storage_profiles import (
    BucketLocation,
    ByoProfileError,
    ByoProfileStore,
)
from podcast_mcp.util.coded_error import CodedValueError

log = logging.getLogger(__name__)

CLIENT_ID = "system:storage"
PROJECT_CHANGED = "storage_release_project_changed"


class StorageRecordError(CodedValueError):
    code = PROJECT_CHANGED


def released_paths(project: EpisodeProject) -> set[str]:
    return {
        source.path
        for source in project.sources
        if source.storage is not None and source.storage.remote and source.storage.remote.released
    }


def heard_paths(project: EpisodeProject) -> set[str]:
    """The files the episode's sound is played from."""
    used = {clip.source_id for clip in project.clips if clip.source_id}
    return {track.media.path for track in project.tracks if track.media is not None} | {
        source.path for source in project.sources if source.id in used
    }


def freed_sound_paths(project: EpisodeProject) -> set[str]:
    """The freed originals that sound needs: not the picture of a camera."""
    freed = released_paths(project)
    if not freed:
        return freed
    heard = heard_paths(project)
    seen_only = {s.path for s in project.sources if s.video is not None and s.path not in heard}
    return freed - seen_only


def _owned_mode(storage: MediaStorage | None) -> StorageMode:
    return "clone" if storage is not None and storage.mode == "clone" else "copy"


def _released(storage: MediaStorage | None, remote: RemoteCopy) -> MediaStorage:
    return MediaStorage(
        mode=_owned_mode(storage),
        quick_fp=None if storage is None else storage.quick_fp,
        sha256=remote.sha256,
        size_bytes=remote.size_bytes,
        bookmark=None if storage is None else storage.bookmark,
        remote=remote,
    )


def _refuse(path: str) -> StorageRecordError:
    return StorageRecordError(
        f"The project changed while {path} was being checked, so nothing was recorded for it."
    )


def _project_file(ws: ProjectWorkspace) -> str:
    return str(Path(ws.path).resolve())


def _still_uses(project: EpisodeProject, profile: str) -> bool:
    storage = project.storage
    return (
        storage is not None
        and storage.mode is not ProjectStorageMode.LOCAL
        and storage.target is StorageTarget.BYO
        and storage.byo_profile == profile
    )


def record_missing_sources(ws: ProjectWorkspace) -> None:
    """Give track audio imported before imports had a source one, so a sync copies it.

    Project metadata, not an undo step: nothing is written when every track is covered.
    """
    if not register_media_sources(ws.project.model_copy(deep=True)):
        return

    def write(project: EpisodeProject) -> None:
        register_media_sources(project)

    _submit(ws, "record imported audio", write)


def forget_replaced_copies(
    ws: ProjectWorkspace, entries: Mapping[str, LedgerEntry], read_here: Mapping[str, str | None]
) -> None:
    """Drop the record of each original that came back and holds other sound since.

    ``read_here`` has the files that a sync just read on this computer and found in the bucket, each
    with the sha256 that its row had before. The record names the version before that, which a
    restore would bring back. A freed original keeps its record, and so does a camera file, whose
    sha256 says which file it is. A bed that was replaced keeps the id of its source, so a record
    that only another file's row named is that file's, for when an undo brings it back.
    """

    def replaced(source: SourceRecording) -> bool:
        remote = None if source.storage is None else source.storage.remote
        if remote is None or remote.released or source.video is not None:
            return False
        if source.path not in read_here or entries[source.path].sha256 == remote.sha256:
            return False
        return read_here[source.path] == remote.sha256 or all(
            path == source.path or entry.sha256 != remote.sha256 for path, entry in entries.items()
        )

    if not any(replaced(source) for source in ws.project.sources):
        return

    def write(project: EpisodeProject) -> None:
        for source in project.sources:
            if replaced(source) and source.storage is not None:
                source.storage = without_copy(source.storage)

    _submit(ws, "record changed audio", write)


def record_release(
    ws: ProjectWorkspace,
    path: str,
    remote: RemoteCopy,
    profiles: ByoProfileStore,
    location: BucketLocation,
) -> None:
    """Save ``remote`` (released) on every source with ``path``, refusing if the project moved on.

    Refused when the project no longer keeps its originals in ``remote.profile``, or the profile
    no longer points at ``location``.
    """

    def write(project: EpisodeProject) -> None:
        matching = [s for s in project.sources if s.path == path]
        if not matching or not _still_uses(project, remote.profile):
            raise _refuse(path)
        for source in matching:
            storage = source.storage
            if storage is not None and (
                storage.mode == "reference"
                or storage.sha256 not in (None, remote.sha256)
                or storage.size_bytes not in (None, remote.size_bytes)
            ):
                raise _refuse(path)
        for source in matching:
            source.storage = _released(source.storage, remote)

    project_file = _project_file(ws)
    try:
        profiles.hold(
            remote.profile,
            project_file,
            location=location,
            record=lambda: _submit(ws, "free up space", write),
        )
    except Exception:
        profiles.unhold(
            remote.profile,
            project_file,
            unless=partial(still_freed, project_file, remote.profile),
        )
        raise


def freed_remotes(project: EpisodeProject) -> list[RemoteCopy]:
    return [
        source.storage.remote
        for source in project.sources
        if source.storage is not None and source.storage.remote and source.storage.remote.released
    ]


def hold_freed_originals(project_path: Path) -> None:
    """Keep the profiles that a new copy of a show needs: its freed originals are only there.

    Best effort: the copy is made already, and good without it.
    """
    profiles = ByoProfileStore()
    for name in {remote.profile for remote in freed_remotes(load_project(project_path))}:
        try:
            profile = profiles.get(name)
            if profile is not None:
                profiles.hold(name, str(project_path.resolve()), location=profile.location)
        except (ByoProfileError, OSError) as exc:  # a lock that stays taken is an OSError
            log.warning("no hold on storage profile %s: %s", name, type(exc).__name__)


def clear_released(ws: ProjectWorkspace, paths: Collection[str], profiles: ByoProfileStore) -> None:
    """Mark the sources at ``paths`` as present on this computer again; the bucket copy stays."""
    cleared: set[str] = set()

    def write(project: EpisodeProject) -> None:
        cleared.clear()
        for source in project.sources:
            storage = source.storage
            remote = None if storage is None else storage.remote
            if (
                storage is not None
                and remote is not None
                and remote.released
                and source.path in paths
            ):
                kept = remote.model_copy(update={"released": False})
                source.storage = storage.model_copy(update={"remote": kept})
                cleared.add(remote.profile)

    _submit(ws, "restore originals", write)
    project_file = _project_file(ws)
    for profile in cleared:
        profiles.unhold(profile, project_file, unless=partial(still_freed, project_file, profile))


def still_freed(project_file: str, profile: str) -> bool:
    """Whether the project file still has an original freed to ``profile``; true when it cannot be read."""
    try:
        project = ProjectWorkspace.open(project_file, adopt=False).project
    except Exception:
        log.warning("Could not read project %s to decide its hold", project_file, exc_info=True)
        return True
    return any(r.profile == profile for r in freed_remotes(project))


@dataclass(frozen=True)
class HeldProject:
    """A project file with a hold, read now. ``problem`` is why its originals are unknown."""

    path: str
    copies: tuple[RemoteCopy, ...] = ()
    problem: str | None = None
    missing: bool = False


def held_project(profile: str, path: str) -> HeldProject:
    """What ``path`` still has freed to ``profile``.

    A file gone from a folder that still exists has nothing freed. One whose folder is gone too
    is ``missing``: deleted, moved, or on a disk that is not connected.
    """
    unreachable = HeldProject(path, problem="not reachable")
    try:
        os.stat(path)
    except FileNotFoundError:
        if Path(path).parent.is_dir():
            return HeldProject(path)
        return HeldProject(path, problem="not reachable", missing=True)
    except OSError:
        return unreachable
    try:
        project = ProjectWorkspace.open(path, adopt=False).project
    except Exception:
        log.warning("Could not read project %s to check its hold", path, exc_info=True)
        return HeldProject(path, problem="could not be read")
    return HeldProject(path, tuple(r for r in freed_remotes(project) if r.profile == profile))


def _submit(ws: ProjectWorkspace, label: str, write: Callable[[EpisodeProject], None]) -> None:
    from podcast_mcp.services.document_sync import submit_system_mutation

    submit_system_mutation(ws, label, write, mode="save", client_id=CLIENT_ID)


__all__ = [
    "PROJECT_CHANGED",
    "HeldProject",
    "StorageRecordError",
    "clear_released",
    "forget_replaced_copies",
    "freed_remotes",
    "freed_sound_paths",
    "held_project",
    "record_missing_sources",
    "record_release",
    "released_paths",
    "still_freed",
]

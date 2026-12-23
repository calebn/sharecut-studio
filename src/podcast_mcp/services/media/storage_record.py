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
from collections.abc import Callable, Collection
from functools import partial
from pathlib import Path

from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.storage import ProjectStorageMode, StorageTarget
from podcast_mcp.models.video import MediaStorage, RemoteCopy, StorageMode
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.storage_profiles import BucketLocation, ByoProfileStore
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


def _submit(ws: ProjectWorkspace, label: str, write: Callable[[EpisodeProject], None]) -> None:
    from podcast_mcp.services.document_sync import submit_system_mutation

    submit_system_mutation(ws, label, write, mode="save", client_id=CLIENT_ID)


__all__ = [
    "PROJECT_CHANGED",
    "StorageRecordError",
    "clear_released",
    "freed_remotes",
    "record_release",
    "released_paths",
    "still_freed",
]

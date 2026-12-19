"""The project-file record of a source's bucket copy: ``sources[].storage.remote``.

``podcast storage release-local`` writes it with ``released`` true before it deletes a file, and
``restore-local`` flips ``released`` back after a verified restore. Both go through the project
write path, under the project lock, never a raw write. The copy in the bucket is a fact about the
world, so the record names a bucket profile and an object key and never a credential.
"""

from __future__ import annotations

from collections.abc import Callable, Collection

from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.video import MediaStorage, RemoteCopy, StorageMode
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.util.coded_error import CodedValueError

CLIENT_ID = "system:storage"
PROJECT_CHANGED = "storage_release_project_changed"


class StorageRecordError(CodedValueError):
    code = PROJECT_CHANGED


def released_paths(project: EpisodeProject) -> list[str]:
    """The source paths whose original this project has freed from this computer."""
    seen: dict[str, None] = {}
    for source in project.sources:
        remote = source.storage.remote if source.storage is not None else None
        if remote is not None and remote.released:
            seen.setdefault(source.path)
    return list(seen)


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
        f"The project changed while {path} was being checked, so nothing was recorded for it.",
        code=PROJECT_CHANGED,
    )


def record_release(ws: ProjectWorkspace, path: str, remote: RemoteCopy) -> None:
    """Save ``remote`` (released) on every source with ``path``, refusing if the project moved on."""

    def write(project: EpisodeProject) -> None:
        matching = [s for s in project.sources if s.path == path]
        if not matching:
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

    _submit(ws, "free up space", write)


def clear_released(ws: ProjectWorkspace, paths: Collection[str]) -> None:
    """Mark the sources at ``paths`` as present on this computer again; the bucket copy stays."""

    def write(project: EpisodeProject) -> None:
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

    _submit(ws, "restore originals", write)


def _submit(ws: ProjectWorkspace, label: str, write: Callable[[EpisodeProject], None]) -> None:
    from podcast_mcp.services.document_sync import submit_system_mutation

    submit_system_mutation(ws, label, write, mode="save", client_id=CLIENT_ID)


__all__ = [
    "PROJECT_CHANGED",
    "StorageRecordError",
    "clear_released",
    "record_release",
    "released_paths",
]

"""What a project's originals are doing: ``podcast storage status`` and ``storage_status_tool``.

Built from the project file, the sync ledger and one ``stat`` per file. Nothing is hashed and no
bucket is called, so a same-size edit of a copied file is not seen here; ``sync`` reads
a file again when its times changed, and ``release-local`` reads every file it deletes.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from typing_extensions import TypedDict

from podcast_mcp.engines.track_media import is_regenerated_path, uncovered_tracks
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.storage import ProjectStorage, ProjectStorageMode, StorageTarget
from podcast_mcp.models.timeline import SourceRecording
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.storage_modes import StorageStatus, StorageStatusWire, status_of
from podcast_mcp.services.media.storage_picture import kept_for_picture
from podcast_mcp.services.media.storage_profiles import ByoProfileStore
from podcast_mcp.services.media.storage_record import heard_paths, released_paths
from podcast_mcp.services.media.storage_release import linked_in_place
from podcast_mcp.services.media.storage_sync import (
    LedgerEntry,
    SyncState,
    byo_target,
    ledger_path,
    read_ledger,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.workspace_paths import resolve_under_workspace


class FileState(StrEnum):
    """Where one original stands. Each has exactly one."""

    HERE = "here"
    COPIED = "copied"
    CHANGED = "changed"
    FAILED = "failed"
    CLOUD_ONLY = "cloud_only"
    MISSING = "missing"
    OUTSIDE = "outside"


class FileTally(TypedDict):
    count: int
    bytes: int


class StorageFiles(TypedDict):
    here: FileTally
    copied: FileTally
    changed: FileTally
    failed: FileTally
    cloud_only: FileTally
    missing: FileTally
    outside: FileTally
    #: Copied originals that stay for now, since the picture is made from the file itself.
    kept_for_picture: FileTally
    freeable_bytes: int
    last_checked_at: str | None


class StorageReportWire(StorageStatusWire):
    files: StorageFiles


@dataclass(frozen=True, kw_only=True)
class StorageReport(StorageStatus):
    files: StorageFiles

    def wire(self) -> StorageReportWire:
        return {**super().wire(), "files": self.files}


@dataclass(frozen=True)
class _Bucket:
    profile: str | None
    bucket_id: str | None


@dataclass(frozen=True)
class _Original:
    state: FileState
    size: int
    freeable: bool = False
    in_picture: bool = False
    checked_at: str | None = None
    error: str | None = None


class FileProblem(TypedDict):
    name: str
    state: str
    code: str | None


def _bucket_of(storage: ProjectStorage | None, profiles: ByoProfileStore) -> _Bucket:
    if (
        storage is None
        or storage.mode is ProjectStorageMode.LOCAL
        or storage.target is not StorageTarget.BYO
    ):
        return _Bucket(None, None)
    profile = profiles.get(storage.byo_profile or "")
    return _Bucket(storage.byo_profile, None if profile is None else profile.location.bucket_id())


def _size_of(path: Path) -> int | None:
    try:
        return os.stat(path).st_size
    except OSError:
        return None


def _recorded_size(sources: Sequence[SourceRecording], entry: LedgerEntry | None) -> int:
    for source in sources:
        storage = source.storage
        if storage is None:
            continue
        if storage.remote is not None:
            return storage.remote.size_bytes
        if storage.size_bytes is not None:
            return storage.size_bytes
    return (entry.size_bytes if entry is not None else None) or 0


def _absent(
    sources: Sequence[SourceRecording], entry: LedgerEntry | None, bucket: _Bucket
) -> _Original:
    """``cloud_only`` needs a bucket this project can name and no record that its copy is bad."""
    ours = (
        entry is not None
        and entry.profile == bucket.profile
        and entry.bucket_id in (None, bucket.bucket_id)
    )
    state = entry.state if ours and entry is not None else None
    there = bucket.bucket_id is not None and (
        state is SyncState.STORED
        or (
            state is not SyncState.FAILED
            and any(
                s.storage is not None
                and s.storage.remote is not None
                and s.storage.remote.profile == bucket.profile
                for s in sources
            )
        )
    )
    return _Original(
        FileState.CLOUD_ONLY if there else FileState.MISSING, _recorded_size(sources, entry)
    )


def _present(
    size: int, entry: LedgerEntry | None, bucket: _Bucket, *, deletable: bool, in_picture: bool
) -> _Original:
    if (
        entry is None
        or bucket.bucket_id is None
        or (entry.profile, entry.bucket_id) != (bucket.profile, bucket.bucket_id)
    ):
        return _Original(FileState.HERE, size)
    if entry.state is SyncState.FAILED:
        return _Original(FileState.FAILED, size, error=entry.error)
    if entry.state is not SyncState.STORED:
        return _Original(FileState.HERE, size)
    if entry.size_bytes != size:
        return _Original(FileState.CHANGED, size)
    return _Original(
        FileState.COPIED,
        size,
        freeable=deletable and not in_picture,
        in_picture=in_picture,
        checked_at=entry.verified_at,
    )


def _original(
    project: EpisodeProject,
    path: str,
    sources: Sequence[SourceRecording],
    entry: LedgerEntry | None,
    bucket: _Bucket,
    kept: Collection[str],
) -> _Original:
    try:
        local = resolve_under_workspace(project, path)
    except ValueError:
        return _Original(FileState.OUTSIDE, _size_of(project.workspace_path() / path) or 0)
    size = _size_of(local)
    if size is None:
        return _absent(sources, entry, bucket)
    kept_in_place = any(s.storage is not None and s.storage.mode == "reference" for s in sources)
    deletable = not kept_in_place and not linked_in_place(project.workspace_path(), path, local)
    return _present(size, entry, bucket, deletable=deletable, in_picture=path in kept)


def _uncovered(project: EpisodeProject) -> Mapping[str, _Original]:
    """Track audio no source names yet. The next sync records one and copies it, when it can."""
    root = project.workspace_path().resolve()
    found: dict[str, _Original] = {}
    for _track, media in uncovered_tracks(project):
        try:
            local = resolve_under_workspace(project, media.path)
        except ValueError:
            found[media.path] = _Original(FileState.OUTSIDE, _size_of(root / media.path) or 0)
            continue
        size = _size_of(local)
        if size is None:
            found[media.path] = _Original(FileState.MISSING, 0)
        elif not is_regenerated_path(root, local):
            found[media.path] = _Original(FileState.HERE, size)
    return found


def _originals(
    project: EpisodeProject, profiles: ByoProfileStore, *, to_free: bool = False
) -> tuple[dict[str, _Original], list[str]]:
    """Each original by path, and the ledger's warnings.

    Only *to_free* looks for the previews of every camera.
    """
    entries, warnings = read_ledger(ledger_path(project))
    bucket = _bucket_of(project.storage, profiles)
    grouped: dict[str, list[SourceRecording]] = {}
    for source in project.sources:
        grouped.setdefault(source.path, []).append(source)
    kept = kept_for_picture(project) if to_free else ()
    originals = {
        path: _original(project, path, sources, entries.get(path), bucket, kept)
        for path, sources in grouped.items()
    }
    originals.update(_uncovered(project))
    return originals, warnings


def cloud_only_paths(project: EpisodeProject, profiles: ByoProfileStore) -> set[str]:
    """The originals that are not here and are in the project's bucket."""
    originals = _originals(project, profiles)[0]
    return {path for path, o in originals.items() if o.state is FileState.CLOUD_ONLY}


def missing_recordings(project: EpisodeProject) -> tuple[int, tuple[str, ...]]:
    """How many recordings the sound is played from, and those not found that nobody freed."""
    used = heard_paths(project)

    def is_here(path: str) -> bool:
        try:
            return resolve_under_workspace(project, path).is_file()
        except ValueError:
            return False

    gone = sorted(path for path in used - released_paths(project) if not is_here(path))
    return len(used), tuple(gone)


def uncopied(project: EpisodeProject, profiles: ByoProfileStore) -> FileTally:
    """The originals here that have no current copy in the bucket."""
    states = (FileState.HERE, FileState.CHANGED, FileState.FAILED)
    return _tally(o for o in _originals(project, profiles)[0].values() if o.state in states)


def tally_of(
    project: EpisodeProject, profiles: ByoProfileStore, paths: Collection[str]
) -> FileTally:
    originals = _originals(project, profiles)[0]
    return _tally(originals[path] for path in paths if path in originals)


def freeable_paths(project: EpisodeProject, profiles: ByoProfileStore | None = None) -> list[str]:
    """The originals "Free up space" deletes: copied, inside the project, and not linked."""
    originals = _originals(project, profiles or ByoProfileStore(), to_free=True)[0]
    return [path for path, o in originals.items() if o.freeable]


def file_problems(project: EpisodeProject, profiles: ByoProfileStore) -> list[FileProblem]:
    """The originals a person has to hear about by name: failed to copy, or changed since."""
    originals = _originals(project, profiles)[0]
    return [
        FileProblem(name=Path(path).name, state=o.state.value, code=o.error)
        for path, o in originals.items()
        if o.state in (FileState.FAILED, FileState.CHANGED)
    ]


def originals_to_copy(
    project: EpisodeProject, profiles: ByoProfileStore | None = None
) -> tuple[bool, frozenset[tuple[str, int]]]:
    """Whether a copy can run here, and each original no checked copy covers, with its size."""
    store = profiles or ByoProfileStore()
    try:
        byo_target(project.storage, store, None)
        usable = True
    except CodedValueError:
        usable = False
    waiting = (FileState.HERE, FileState.CHANGED, FileState.FAILED)
    originals = _originals(project, store)[0]
    return usable, frozenset((path, o.size) for path, o in originals.items() if o.state in waiting)


def _tally(originals: Iterable[_Original]) -> FileTally:
    sizes = [o.size for o in originals]
    return {"count": len(sizes), "bytes": sum(sizes)}


def summarize_files(
    project: EpisodeProject, profiles: ByoProfileStore, *, can_free: bool
) -> tuple[StorageFiles, list[str]]:
    """Every original in one state, and the ledger's warnings."""
    by_path, warnings = _originals(project, profiles, to_free=can_free)
    originals = list(by_path.values())

    def tally(state: FileState) -> FileTally:
        return _tally(o for o in originals if o.state is state)

    files: StorageFiles = {
        "here": tally(FileState.HERE),
        "copied": tally(FileState.COPIED),
        "changed": tally(FileState.CHANGED),
        "failed": tally(FileState.FAILED),
        "cloud_only": tally(FileState.CLOUD_ONLY),
        "missing": tally(FileState.MISSING),
        "outside": tally(FileState.OUTSIDE),
        "kept_for_picture": _tally(o for o in originals if o.in_picture),
        "freeable_bytes": sum(o.size for o in originals if o.freeable) if can_free else 0,
        "last_checked_at": max((o.checked_at for o in originals if o.checked_at), default=None),
    }
    return files, warnings


def read_status(
    project_path: str,
    *,
    profiles: ByoProfileStore | None = None,
    features: Collection[str] | None = None,
) -> StorageReport:
    store = profiles or ByoProfileStore()
    project = ProjectWorkspace.open(project_path, adopt=False).project
    status = status_of(project.storage, profiles=store, features=features)
    files, warnings = summarize_files(
        project,
        store,
        can_free=status.effective_mode != ProjectStorageMode.LOCAL.value,
    )
    return StorageReport(
        stored_mode=status.stored_mode,
        effective_mode=status.effective_mode,
        target=status.target,
        byo_profile=status.byo_profile,
        workspace_id=status.workspace_id,
        warnings=[*status.warnings, *warnings],
        reason=status.reason,
        files=files,
    )


class StoragePanel(TypedDict):
    """What Studio's Storage sheet reads about one project, beside its status."""

    status: StorageReportWire
    problems: list[FileProblem]
    free_bytes: int | None
    freeable_count: int


def read_panel(project_path: str, *, profiles: ByoProfileStore | None = None) -> StoragePanel:
    store = profiles or ByoProfileStore()
    project = ProjectWorkspace.open(project_path, adopt=False).project
    try:
        free: int | None = shutil.disk_usage(project.workspace_path()).free
    except OSError:
        free = None
    status = read_status(project_path, profiles=store)
    local = status.effective_mode == ProjectStorageMode.LOCAL.value
    return StoragePanel(
        status=status.wire(),
        problems=file_problems(project, store),
        free_bytes=free,
        freeable_count=0 if local else len(freeable_paths(project, store)),
    )


__all__ = [
    "FileProblem",
    "FileState",
    "FileTally",
    "StorageFiles",
    "StoragePanel",
    "StorageReport",
    "StorageReportWire",
    "cloud_only_paths",
    "file_problems",
    "freeable_paths",
    "originals_to_copy",
    "read_panel",
    "read_status",
    "summarize_files",
]

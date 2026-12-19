"""Bring a project's media originals back from its bring-your-own bucket.

``podcast storage restore-local`` and ``storage_restore_tool`` call ``restore_local``. A source
is restorable when the sync ledger says it is ``stored`` or its ``storage.remote`` record names a
copy. A local file that already has the recorded sha256 and size is left alone. A local file with
other bytes is never overwritten: the user may have edited it. A missing file is downloaded to a
temporary file beside it, checked against the recorded sha256 and size, and only then moved into
place. Nothing here deletes a local original, releases one, or writes the project file or the
sync ledger.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import secrets
from collections.abc import Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from typing_extensions import TypedDict

from podcast_mcp.config.runtime import ObjectStoreConfig
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.video import MediaStorage
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.storage_profiles import ByoProfileStore
from podcast_mcp.services.media.storage_sync import (
    SHA256_METADATA,
    ClientFactory,
    LedgerEntry,
    SyncState,
    SyncStore,
    byo_target,
    ledger_path,
    read_ledger,
    sha256_of,
)
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.object_store import ByteSink, ObjectStoreClient
from podcast_mcp.util.workspace_paths import resolve_under_workspace

log = logging.getLogger(__name__)

RestoreStatus = Literal[
    "present",
    "restored",
    "would_restore",
    "missing_remote",
    "checksum_mismatch",
    "local_changed",
    "skipped_reference",
    "failed",
]
_FAILURES: frozenset[RestoreStatus] = frozenset(
    {"missing_remote", "checksum_mismatch", "local_changed", "failed"}
)
_COUNTED: tuple[RestoreStatus, ...] = (
    "present",
    "restored",
    "would_restore",
    "missing_remote",
    "checksum_mismatch",
    "local_changed",
    "skipped_reference",
    "failed",
)

REMOTE_MISSING = "storage_restore_remote_missing"
CHECKSUM_MISMATCH = "storage_restore_checksum_mismatch"
LOCAL_CHANGED = "storage_restore_local_changed"
HEAD_FAILED = "storage_restore_head_failed"
DOWNLOAD_FAILED = "storage_restore_download_failed"
PROFILE_MISMATCH = "storage_restore_profile_mismatch"
OUTSIDE_WORKSPACE = "storage_restore_source_outside_workspace"


class RestoreItem(TypedDict):
    path: str
    status: RestoreStatus
    key: str | None
    error: str | None


class RestoreResultWire(TypedDict):
    profile: str
    verify_only: bool
    present: int
    restored: int
    would_restore: int
    missing_remote: int
    checksum_mismatch: int
    local_changed: int
    skipped_reference: int
    failed: int
    failures: int
    warnings: list[str]
    items: list[RestoreItem]


@dataclass(frozen=True)
class RestoreResult:
    profile: str
    verify_only: bool
    items: list[RestoreItem]
    warnings: list[str] = field(default_factory=list)

    @property
    def failures(self) -> int:
        return sum(1 for item in self.items if item["status"] in _FAILURES)

    def wire(self) -> RestoreResultWire:
        counts = {s: sum(1 for item in self.items if item["status"] == s) for s in _COUNTED}
        return {
            "profile": self.profile,
            "verify_only": self.verify_only,
            "present": counts["present"],
            "restored": counts["restored"],
            "would_restore": counts["would_restore"],
            "missing_remote": counts["missing_remote"],
            "checksum_mismatch": counts["checksum_mismatch"],
            "local_changed": counts["local_changed"],
            "skipped_reference": counts["skipped_reference"],
            "failed": counts["failed"],
            "failures": self.failures,
            "warnings": list(self.warnings),
            "items": list(self.items),
        }


@dataclass(frozen=True)
class _Target:
    path: str
    key: str
    sha256: str
    size_bytes: int
    profile: str


class _Mismatch(Exception):
    pass


class _HashingWriter:
    def __init__(self, out: ByteSink, limit: int) -> None:
        self._out = out
        self._limit = limit
        self._digest = hashlib.sha256()
        self.total = 0

    def write(self, data: bytes) -> int:
        self.total += len(data)
        if self.total > self._limit:
            raise _Mismatch
        self._digest.update(data)
        return self._out.write(data)

    def hexdigest(self) -> str:
        return self._digest.hexdigest()


def _target_of(
    path: str, storage: MediaStorage | None, entries: dict[str, LedgerEntry]
) -> _Target | None:
    remote = storage.remote if storage is not None else None
    if remote is not None:
        return _Target(path, remote.key, remote.sha256, remote.size_bytes, remote.profile)
    entry = entries.get(path)
    if (
        entry is not None
        and entry.state is SyncState.STORED
        and entry.key is not None
        and entry.sha256 is not None
        and entry.size_bytes is not None
    ):
        return _Target(path, entry.key, entry.sha256, entry.size_bytes, entry.profile)
    return None


def _local_state(path: Path, target: _Target) -> Literal["absent", "same", "changed"]:
    try:
        before = file_stamp(path).content
    except FileNotFoundError:
        return "absent"
    except OSError:
        return "changed"
    try:
        sha256, size = sha256_of(path)
        after = file_stamp(path).content
    except OSError:
        return "changed"
    if after != before:
        return "changed"
    return "same" if (sha256, size) == (target.sha256, target.size_bytes) else "changed"


def _sync_directory(directory: Path) -> None:
    with contextlib.suppress(OSError):
        fd = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


class _Run:
    def __init__(
        self,
        project: EpisodeProject,
        profile: str,
        make_client: ClientFactory,
        config: ObjectStoreConfig,
        verify_only: bool,
    ) -> None:
        self.project = project
        self.profile = profile
        self.verify_only = verify_only
        self._make_client = make_client
        self._config = config
        self._client: SyncStore | None = None
        self.items: list[RestoreItem] = []

    def client(self) -> SyncStore:
        if self._client is None:
            self._client = self._make_client(self._config)
        return self._client

    def add(self, path: str, status: RestoreStatus, key: str | None, error: str | None) -> None:
        self.items.append(RestoreItem(path=path, status=status, key=key, error=error))

    def visit(self, path: str, reference: bool, target: _Target | None) -> None:
        key = target.key if target is not None else None
        if reference:
            return self.add(path, "skipped_reference", key, None)
        if target is None:
            return
        try:
            local = resolve_under_workspace(self.project, path)
        except ValueError:
            return self.add(path, "failed", key, OUTSIDE_WORKSPACE)
        state = _local_state(local, target)
        if state == "same":
            return self.add(path, "present", key, None)
        if state == "changed":
            return self.add(path, "local_changed", key, LOCAL_CHANGED)
        if target.profile != self.profile:
            return self.add(path, "failed", key, PROFILE_MISMATCH)
        self.fetch(local, target)

    def fetch(self, local: Path, target: _Target) -> None:
        path, key = target.path, target.key
        try:
            head = self.client().head_object(key)
        except Exception as exc:
            log.warning("storage restore head failed: %s", type(exc).__name__)
            return self.add(path, "failed", key, HEAD_FAILED)
        if head is None:
            return self.add(path, "missing_remote", key, REMOTE_MISSING)
        remote_sha = head.metadata.get(SHA256_METADATA)
        if head.size != target.size_bytes or remote_sha not in (None, target.sha256):
            return self.add(path, "checksum_mismatch", key, CHECKSUM_MISMATCH)
        if self.verify_only:
            return self.add(path, "would_restore", key, None)
        status, error = self.download(local, target)
        self.add(path, status, key, error)

    def download(self, local: Path, target: _Target) -> tuple[RestoreStatus, str | None]:
        temp = local.with_name(f".{local.name}.restore-{secrets.token_hex(8)}")
        placed = False
        try:
            local.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
        except OSError as exc:
            log.warning("storage restore could not start: %s", type(exc).__name__)
            return "failed", DOWNLOAD_FAILED
        try:
            with os.fdopen(fd, "wb") as out:
                writer = _HashingWriter(out, target.size_bytes)
                self.client().download_file(target.key, writer)
                out.flush()
                os.fsync(out.fileno())
            if writer.total != target.size_bytes or writer.hexdigest() != target.sha256:
                return "checksum_mismatch", CHECKSUM_MISMATCH
            if os.path.lexists(local):
                return "local_changed", LOCAL_CHANGED
            os.replace(temp, local)
            placed = True
            _sync_directory(local.parent)
            return "restored", None
        except _Mismatch:
            return "checksum_mismatch", CHECKSUM_MISMATCH
        except FileNotFoundError:
            return "missing_remote", REMOTE_MISSING
        except Exception as exc:
            log.warning("storage restore download failed: %s", type(exc).__name__)
            return "failed", DOWNLOAD_FAILED
        finally:
            if not placed:
                temp.unlink(missing_ok=True)


def restore_local(
    project_path: str,
    *,
    profiles: ByoProfileStore | None = None,
    client_factory: ClientFactory | None = None,
    verify_only: bool = False,
    features: Collection[str] | None = None,
) -> RestoreResult:
    """Download the originals this computer lacks from the project's bucket, checked by sha256.

    Refuses with ``storage_sync_local`` unless the project is Hybrid or Vault on a bring-your-own
    bucket that this computer can use. ``verify_only`` reports what would be restored and writes
    nothing. A failed file is reported and the rest continue; run it again to retry.
    """
    store = profiles or ByoProfileStore()
    project = ProjectWorkspace.open(project_path, adopt=False).project
    name, config = byo_target(project.storage, store, features)
    entries, warnings = read_ledger(ledger_path(project))
    run = _Run(project, name, client_factory or ObjectStoreClient, config, verify_only)
    seen: set[str] = set()
    for source in project.sources:
        if source.path in seen:
            continue
        seen.add(source.path)
        reference = source.storage is not None and source.storage.mode == "reference"
        run.visit(source.path, reference, _target_of(source.path, source.storage, entries))
    return RestoreResult(name, verify_only, run.items, warnings)


__all__ = [
    "CHECKSUM_MISMATCH",
    "RestoreItem",
    "RestoreResult",
    "RestoreResultWire",
    "RestoreStatus",
    "restore_local",
]

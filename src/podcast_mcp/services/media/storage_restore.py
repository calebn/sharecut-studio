"""Bring a project's media originals back from its bring-your-own bucket.

``podcast storage restore-local`` and ``storage_restore_tool`` call ``restore_local``. A source
is restorable when the sync ledger says it is ``stored`` or its ``storage.remote`` record names a
copy. A local file that already has the recorded sha256 and size is left alone. A local file with
other bytes is never overwritten: the user may have edited it. A missing file is downloaded to a
staged file beside it, checked against the recorded sha256 and size, and only then put into
place, which fails if anything appeared there meanwhile. Nothing here deletes a local original
or writes the sync ledger. The one project write is clearing ``storage.remote.released`` for a
freed source once its file is verified back on this computer (restored, or already there after a
crash between release's record and its delete); the bucket record stays.
"""

from __future__ import annotations

import hashlib
import logging
import stat
from collections.abc import Callable, Collection, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Literal, get_args

from typing_extensions import TypedDict

from podcast_mcp.config.runtime import ObjectStoreConfig
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.video import MediaStorage
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.storage_profiles import ByoProfileStore
from podcast_mcp.services.media.storage_record import clear_released, released_paths
from podcast_mcp.services.media.storage_sync import (
    SHA256_METADATA,
    ClientFactory,
    LedgerEntry,
    SyncState,
    SyncStore,
    adopt_missing_copies,
    byo_target,
    ledger_path,
    location_of,
    read_ledger,
    sha256_of,
)
from podcast_mcp.services.media.streamed_download import (
    DISK_RESERVE_BYTES,
    RANGE_BYTES,
    DownloadCancelled,
    free_disk_bytes,
    stream_object,
)
from podcast_mcp.util.atomic_file import atomic_create_new
from podcast_mcp.util.file_locks import hold_shared_file_lock
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.object_store import (
    ByteSink,
    ObjectChangedError,
    ObjectHead,
    ObjectStoreClient,
)
from podcast_mcp.util.progress import CancelledProgress, raise_if_cancel_requested
from podcast_mcp.util.workspace_paths import resolve_under_workspace
from podcast_mcp.util.write_failure import is_disk_full

log = logging.getLogger(__name__)

RestoreStatus = Literal[
    "present",
    "restored",
    "would_restore",
    "missing_remote",
    "checksum_mismatch",
    "local_changed",
    "skipped_reference",
    "not_synced",
    "failed",
]
_FAILURES: frozenset[RestoreStatus] = frozenset(
    {"missing_remote", "checksum_mismatch", "local_changed", "not_synced", "failed"}
)

REMOTE_MISSING = "storage_restore_remote_missing"
CHECKSUM_MISMATCH = "storage_restore_checksum_mismatch"
LOCAL_CHANGED = "storage_restore_local_changed"
HEAD_FAILED = "storage_restore_head_failed"
DOWNLOAD_FAILED = "storage_restore_download_failed"
PROFILE_MISMATCH = "storage_restore_profile_mismatch"
OUTSIDE_WORKSPACE = "storage_restore_source_outside_workspace"
NOT_SYNCED = "storage_restore_not_synced"
DISK_FULL = "storage_restore_disk_full"
RECORD_FAILED = "storage_restore_record_failed"


_announce: ContextVar[Callable[[str], None] | None] = ContextVar("restore_announce", default=None)


@contextmanager
def announcing_restores(line: Callable[[str], None]) -> Iterator[None]:
    token = _announce.set(line)
    try:
        yield
    finally:
        _announce.reset(token)


@dataclass(frozen=True)
class RestoreStep:
    index: int
    files: int
    path: str
    done_bytes: int
    total_bytes: int

    def message(self) -> str:
        return (
            f"Fetching original {self.index} of {self.files}: {Path(self.path).name}, "
            f"{self.done_bytes / 1e6:.1f} of {self.total_bytes / 1e6:.1f} MB"
        )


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
    not_synced: int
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
        counts = {
            s: sum(1 for item in self.items if item["status"] == s) for s in get_args(RestoreStatus)
        }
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
            "not_synced": counts["not_synced"],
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
    #: The project freed the file, so what is at its path is not the original.
    released: bool = False


#: How much of a large file comes between two looks at a cancel.
_STEP_BYTES = 8 * 1024 * 1024
#: How long the bucket may be out of reach before hours of a download are given up.
_PATIENCE_SEC = 300.0


class _RemoteGone(Exception):
    pass


class _Mismatch(Exception):
    pass


class _HashingWriter:
    def __init__(self, out: ByteSink, limit: int, on_bytes: Callable[[int], None]) -> None:
        self._out = out
        self._on_bytes = on_bytes
        self._limit = limit
        self._digest = hashlib.sha256()
        self.total = 0

    def write(self, data: bytes | memoryview) -> int:
        self.total += len(data)
        if self.total > self._limit:
            raise _Mismatch
        self._digest.update(data)
        written = self._out.write(data)
        self._on_bytes(len(data))
        return written

    def hexdigest(self) -> str:
        return self._digest.hexdigest()


def _target_of(
    path: str, storage: MediaStorage | None, entries: dict[str, LedgerEntry]
) -> _Target | None:
    remote = storage.remote if storage is not None else None
    if remote is not None:
        return _Target(
            path, remote.key, remote.sha256, remote.size_bytes, remote.profile, remote.released
        )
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


def _local_state(
    path: Path, target: _Target, cancel_check: Callable[[], bool] | None
) -> Literal["absent", "same", "changed"]:
    try:
        before = file_stamp(path).content
    except FileNotFoundError:
        return "absent"
    except OSError:
        return "changed"
    try:
        sha256, size = sha256_of(path, cancel_check)
        after = file_stamp(path).content
    except OSError:
        return "changed"
    if after != before:
        return "changed"
    return "same" if (sha256, size) == (target.sha256, target.size_bytes) else "changed"


def empty_claim(local: Path) -> bool:
    """Whether the file of a freed original is only the name that a killed restore took.

    A disk without hard links gets an empty file first (``publish_no_clobber``).
    """
    try:
        found = local.lstat()
    except OSError:
        return False
    return stat.S_ISREG(found.st_mode) and found.st_size == 0


def _fits(local: Path, size: int) -> bool:
    folder = local.parent
    while not folder.exists():
        folder = folder.parent
    reserve = min(size, DISK_RESERVE_BYTES) if size > RANGE_BYTES else 0
    try:
        return free_disk_bytes(folder) >= size + reserve
    except OSError:
        return True


class _Run:
    def __init__(
        self,
        project: EpisodeProject,
        profile: str,
        make_client: ClientFactory,
        config: ObjectStoreConfig,
        verify_only: bool,
        cancel_check: Callable[[], bool] | None,
        on_step: Callable[[RestoreStep], None] | None,
    ) -> None:
        self._cancel_check = cancel_check
        self._on_step = on_step
        self.files = 0
        self.total_bytes = 0
        self._index = 0
        self._done_bytes = 0
        self._path = ""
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

    def stop_if_cancelled(self) -> None:
        raise_if_cancel_requested(self._cancel_check)

    def expect(self, path: str, reference: bool, target: _Target | None) -> None:
        if reference or target is None or target.profile != self.profile:
            return
        try:
            local = resolve_under_workspace(self.project, path)
        except ValueError:
            return
        if not local.exists():
            self.files += 1
            self.total_bytes += target.size_bytes

    def _report(self) -> None:
        if self._on_step is not None:
            self._on_step(self._step())

    def _step(self) -> RestoreStep:
        return RestoreStep(self._index, self.files, self._path, self._done_bytes, self.total_bytes)

    def _received(self, size: int) -> None:
        self._done_bytes += size
        self._report()
        self.stop_if_cancelled()

    def _begin(self, path: str) -> None:
        self._index += 1
        self._path = path
        announce = _announce.get()
        if announce is not None:
            announce(self._step().message())
        self._report()

    def visit(self, path: str, reference: bool, target: _Target | None) -> None:
        key = target.key if target is not None else None
        if reference:
            return self.add(path, "skipped_reference", key, None)
        try:
            local = resolve_under_workspace(self.project, path)
        except ValueError:
            return self.add(path, "failed", key, OUTSIDE_WORKSPACE)
        if target is None:
            if not local.is_symlink() and not local.exists():
                self.add(path, "not_synced", None, NOT_SYNCED)
            return
        if target.released and not self.verify_only and empty_claim(local):
            local.unlink(missing_ok=True)
        state = _local_state(local, target, self._cancel_check)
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
        if not _fits(local, target.size_bytes):
            return self.add(path, "failed", key, DISK_FULL)
        self._begin(path)
        status, error = self.download(local, target, head)
        self.add(path, status, key, error)

    def download(
        self, local: Path, target: _Target, head: ObjectHead
    ) -> tuple[RestoreStatus, str | None]:
        def write(handle: IO[bytes]) -> None:
            writer = _HashingWriter(handle, target.size_bytes, self._received)
            try:
                if head.size > RANGE_BYTES:
                    stream_object(
                        self.client(),
                        target.key,
                        writer.write,
                        size=head.size,
                        etag=head.etag,
                        range_bytes=_STEP_BYTES,
                        cancel=self._cancel_check,
                        patience_s=_PATIENCE_SEC,
                    )
                else:
                    self.client().download_file(target.key, writer)
            except DownloadCancelled as exc:
                raise CancelledProgress(str(exc)) from exc
            except FileNotFoundError as exc:
                raise _RemoteGone from exc
            except ObjectChangedError as exc:
                raise _Mismatch from exc
            if writer.total != target.size_bytes or writer.hexdigest() != target.sha256:
                raise _Mismatch

        try:
            atomic_create_new(local, write, creation_mode=0o666, claim=True)
        except _Mismatch:
            return "checksum_mismatch", CHECKSUM_MISMATCH
        except _RemoteGone:
            return "missing_remote", REMOTE_MISSING
        except FileExistsError:
            return "local_changed", LOCAL_CHANGED
        except CancelledProgress:
            raise
        except Exception as exc:
            if is_disk_full(exc):
                return "failed", DISK_FULL
            log.warning("storage restore download failed: %s", type(exc).__name__)
            return "failed", DOWNLOAD_FAILED
        return "restored", None


def restore_local(
    project_path: str,
    *,
    profiles: ByoProfileStore | None = None,
    client_factory: ClientFactory | None = None,
    verify_only: bool = False,
    features: Collection[str] | None = None,
    only_paths: Collection[str] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    on_step: Callable[[RestoreStep], None] | None = None,
) -> RestoreResult:
    """Download the originals this computer lacks from the project's bucket, checked by sha256.

    Refuses with ``storage_sync_local`` unless the project is Hybrid or Vault on a bring-your-own
    bucket that this computer can use. ``verify_only`` reports what would be restored and writes
    nothing. A failed file is reported and the rest continue; run it again to retry. A freed
    source verified back on this computer is recorded as no longer released. ``only_paths``
    limits the run to those source paths. ``cancel_check`` stops between chunks: the file in
    flight is discarded, files already verified stay, and ``CancelledProgress`` is raised.
    """
    store = profiles or ByoProfileStore()
    project = ProjectWorkspace.open(project_path, adopt=False).project
    with nullcontext() if verify_only else restore_lock(project):
        return _restore(
            project_path,
            store,
            client_factory,
            verify_only,
            features,
            only_paths,
            cancel_check,
            on_step,
        )


def restore_lock(project: EpisodeProject, *, timeout: float = -1) -> AbstractContextManager[object]:
    """One holder per project across threads and processes; ``release-local`` takes it too."""
    return hold_shared_file_lock(project.artifacts_dir() / "storage-restore.lock", timeout=timeout)


def _restore(
    project_path: str,
    store: ByoProfileStore,
    client_factory: ClientFactory | None,
    verify_only: bool,
    features: Collection[str] | None,
    only_paths: Collection[str] | None,
    cancel_check: Callable[[], bool] | None,
    on_step: Callable[[RestoreStep], None] | None,
) -> RestoreResult:
    project = ProjectWorkspace.open(project_path, adopt=False).project
    name, config = byo_target(project.storage, store, features)
    entries, warnings = read_ledger(ledger_path(project))
    run = _Run(
        project,
        name,
        client_factory or ObjectStoreClient,
        config,
        verify_only,
        cancel_check,
        on_step,
    )
    if (
        not verify_only
        and only_paths is None
        and adopt_missing_copies(
            project_path, project, name, entries, run.client, store, location_of(config)
        )
    ):
        project = ProjectWorkspace.open(project_path, adopt=False).project
        run.project = project
    visits: dict[str, tuple[bool, _Target | None]] = {}
    for source in project.sources:
        if source.path in visits or (only_paths is not None and source.path not in only_paths):
            continue
        reference = source.storage is not None and source.storage.mode == "reference"
        visits[source.path] = (reference, _target_of(source.path, source.storage, entries))
    if not verify_only:
        for path, (reference, target) in visits.items():
            run.expect(path, reference, target)
    try:
        for path, (reference, target) in visits.items():
            run.stop_if_cancelled()
            run.visit(path, reference, target)
    except (CancelledProgress, KeyboardInterrupt):
        _record_present(project_path, project, run.items, store)
        raise
    items = run.items if verify_only else _record_present(project_path, project, run.items, store)
    return RestoreResult(name, verify_only, items, warnings)


def _record_present(
    project_path: str, project: EpisodeProject, items: list[RestoreItem], profiles: ByoProfileStore
) -> list[RestoreItem]:
    freed = released_paths(project)
    back = {
        i["path"] for i in items if i["status"] in ("restored", "present") and i["path"] in freed
    }
    if not back:
        return items
    try:
        clear_released(ProjectWorkspace.open(project_path, adopt=True), back, profiles)
    except Exception as exc:
        log.warning("storage restore could not update the project record: %s", type(exc).__name__)
        return [
            RestoreItem(path=i["path"], status="failed", key=i["key"], error=RECORD_FAILED)
            if i["path"] in back
            else i
            for i in items
        ]
    return items


__all__ = [
    "RestoreItem",
    "RestoreResult",
    "RestoreResultWire",
    "RestoreStatus",
    "RestoreStep",
    "announcing_restores",
    "empty_claim",
    "restore_local",
]

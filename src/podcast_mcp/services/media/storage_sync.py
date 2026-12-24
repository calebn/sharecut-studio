"""Copy a project's media originals to its bring-your-own bucket and verify them.

``podcast storage sync``, ``storage_sync_tool`` and Studio's ``storage_sync`` job call
``sync_project``. A file is ``stored``
only after a HEAD on its content-addressed key shows the same size and the same sha256 in the
object metadata. The per-file state lives in ``artifacts/storage/sync-ledger.json`` in the
project workspace, never in the project file; it is derived, so deleting it only means every
file is checked again with a HEAD and nothing is uploaded twice. Nothing here unlinks, moves or
rewrites a local file.
"""

from __future__ import annotations

import hashlib
import logging
import mimetypes
import os
import re
import threading
from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import Literal, Protocol

from filelock import Timeout
from typing_extensions import TypedDict

from podcast_mcp.config.runtime import ObjectStoreConfig
from podcast_mcp.models import EpisodeProject, workspace_artifacts_dir
from podcast_mcp.models.storage import ProjectStorage, ProjectStorageMode, StorageTarget
from podcast_mcp.models.timeline import SourceRecording
from podcast_mcp.models.video import RemoteCopy
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.storage_modes import status_of
from podcast_mcp.services.media.storage_profiles import BucketLocation, ByoProfileStore
from podcast_mcp.services.media.storage_record import (
    record_missing_sources,
    record_release,
    released_paths,
)
from podcast_mcp.util.atomic_json import load_json_object, write_json_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.datetime_utils import now_iso
from podcast_mcp.util.file_locks import acquire_file_lock, shared_file_lock
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.object_store import ByteSink, ObjectHead, ObjectStoreClient
from podcast_mcp.util.progress import CancelledProgress, raise_if_cancel_requested
from podcast_mcp.util.workspace_paths import resolve_under_workspace

log = logging.getLogger(__name__)

LEDGER_RELPATH = Path("storage") / "sync-ledger.json"
LEDGER_VERSION = 1
SHA256_METADATA = "sha256"
_HASH_CHUNK = 1024 * 1024
_SAFE_SUFFIX = re.compile(r"\.[a-z0-9]{1,8}")

SyncAction = Literal["uploaded", "already_stored", "verified", "failed", "pending", "missing_local"]


class SyncState(StrEnum):
    UPLOADING = "uploading"
    STORED = "stored"
    FAILED = "failed"


class StorageSyncError(CodedValueError):
    code = "storage_sync_refused"


class SyncStore(Protocol):
    def head_object(self, object_key: str) -> ObjectHead | None: ...

    def download_file(self, object_key: str, dest: ByteSink) -> None: ...

    def upload_file(
        self,
        local_path: Path,
        object_key: str,
        *,
        content_type: str = ...,
        metadata: Mapping[str, str] | None = ...,
        on_bytes: Callable[[int], None] | None = ...,
    ) -> None: ...

    def delete_object(self, object_key: str) -> None: ...


ClientFactory = Callable[[ObjectStoreConfig], SyncStore]


@dataclass(frozen=True)
class SyncStep:
    """Where a running sync is: the original in hand and the bytes done of all of them."""

    index: int
    files: int
    done_bytes: int
    total_bytes: int


class SyncItem(TypedDict):
    path: str
    state: str
    action: SyncAction
    key: str | None
    error: str | None


class SyncResultWire(TypedDict):
    profile: str
    verify_only: bool
    uploaded: int
    already_stored: int
    verified: int
    failed: int
    pending: int
    missing_local: int
    skipped_video: list[str]
    warnings: list[str]
    items: list[SyncItem]


class LedgerRow(TypedDict):
    size_bytes: int | None
    sha256: str | None
    key: str | None
    profile: str
    state: str
    verified_at: str | None
    error: str | None
    bucket_id: str | None


@dataclass(frozen=True)
class LedgerEntry:
    path: str
    size_bytes: int | None
    sha256: str | None
    key: str | None
    profile: str
    state: SyncState
    verified_at: str | None = None
    error: str | None = None
    bucket_id: str | None = None

    def wire(self) -> LedgerRow:
        return {
            "size_bytes": self.size_bytes,
            "sha256": self.sha256,
            "key": self.key,
            "profile": self.profile,
            "state": self.state.value,
            "verified_at": self.verified_at,
            "error": self.error,
            "bucket_id": self.bucket_id,
        }


@dataclass(frozen=True)
class SyncResult:
    profile: str
    verify_only: bool
    items: list[SyncItem]
    skipped_video: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def _count(self, action: SyncAction) -> int:
        return sum(1 for item in self.items if item["action"] == action)

    def wire(self) -> SyncResultWire:
        return {
            "profile": self.profile,
            "verify_only": self.verify_only,
            "uploaded": self._count("uploaded"),
            "already_stored": self._count("already_stored"),
            "verified": self._count("verified"),
            "failed": self._count("failed"),
            "pending": self._count("pending"),
            "missing_local": self._count("missing_local"),
            "skipped_video": list(self.skipped_video),
            "warnings": list(self.warnings),
            "items": list(self.items),
        }


def ledger_path(project: EpisodeProject) -> Path:
    return workspace_artifacts_dir(project.workspace_path()) / LEDGER_RELPATH


def _entry_from_row(path: str, row: object) -> LedgerEntry | None:
    if not isinstance(row, Mapping):
        return None
    try:
        state = SyncState(str(row.get("state")))
    except ValueError:
        return None
    size = row.get("size_bytes")
    sha256, key, profile = row.get("sha256"), row.get("key"), row.get("profile")
    verified_at, error = row.get("verified_at"), row.get("error")
    bucket_id = row.get("bucket_id")
    optional = (sha256, key, verified_at, error, bucket_id)
    if (
        not isinstance(profile, str)
        or (size is not None and not isinstance(size, int))
        or any(v is not None and not isinstance(v, str) for v in optional)
    ):
        return None
    return LedgerEntry(path, size, sha256, key, profile, state, verified_at, error, bucket_id)


def read_ledger(path: Path) -> tuple[dict[str, LedgerEntry], list[str]]:
    """The ledger's entries, and a coded warning when the file cannot be used."""
    try:
        data = load_json_object(path)
    except ValueError:
        return {}, [
            "storage_sync_ledger_unreadable: the sync record could not be read, so every file "
            "is checked again. Nothing is uploaded twice."
        ]
    rows = (data or {}).get("entries")
    entries: dict[str, LedgerEntry] = {}
    for name, row in (rows if isinstance(rows, Mapping) else {}).items():
        entry = _entry_from_row(str(name), row)
        if entry is not None:
            entries[entry.path] = entry
    return entries, []


def _write_ledger(path: Path, entries: Mapping[str, LedgerEntry]) -> None:
    write_json_atomic(
        path,
        {
            "version": LEDGER_VERSION,
            "entries": {name: entries[name].wire() for name in sorted(entries)},
        },
    )


def sync_lock_path(project: EpisodeProject) -> Path:
    return project.artifacts_dir() / "storage-sync.lock"


@contextmanager
def sole_sync(project: EpisodeProject) -> Iterator[None]:
    """One sync or release per project across threads and processes.

    No sync drops another's ledger rows, and none records a file ``release-local`` just freed as
    failed.
    """
    lock = shared_file_lock(sync_lock_path(project))
    try:
        acquire_file_lock(lock, timeout=0)
    except Timeout as exc:
        raise StorageSyncError(
            "A sync or release of this project's originals is running. Run this again when it "
            "finishes.",
            code="storage_sync_running",
        ) from exc
    try:
        yield
    finally:
        lock.release()


def location_of(config: ObjectStoreConfig) -> BucketLocation:
    return BucketLocation.of(config.endpoint_url, config.region, config.bucket)


def byo_target(
    storage: ProjectStorage | None, profiles: ByoProfileStore, features: Collection[str] | None
) -> tuple[str, ObjectStoreConfig]:
    if storage is None or storage.mode is ProjectStorageMode.LOCAL:
        raise StorageSyncError(
            "This project is Local, so there is nothing to sync. "
            "Move it to your own bucket first: podcast storage set-mode",
            code="storage_sync_local",
        )
    if storage.target is StorageTarget.HOSTED:
        raise StorageSyncError(
            "Hosted storage needs a ShareCut account and is not available yet. "
            "Use your own bucket: --target byo --profile NAME.",
            code="storage_hosted_unavailable",
        )
    status = status_of(storage, profiles=profiles, features=features)
    name = storage.byo_profile or ""
    config = profiles.object_store_config(name)
    if status.effective_mode == ProjectStorageMode.LOCAL.value or config is None:
        detail = " ".join(status.warnings)
        raise StorageSyncError(
            f"This project works as Local on this computer, so it is not synced. {detail}".strip(),
            code="storage_sync_local",
        )
    return name, config


@dataclass(frozen=True)
class _Original:
    path: str
    abs_path: Path | None


def local_originals(project: EpisodeProject) -> tuple[list[_Original], list[str]]:
    """The audio originals the project references, and the video ones left for Vault."""
    found: dict[str, _Original] = {}
    video: list[str] = []
    for source in project.sources:
        if source.video is not None:
            video.append(source.path)
            continue
        try:
            resolved: Path | None = resolve_under_workspace(project, source.path)
        except ValueError:
            resolved = None
        found.setdefault(source.path, _Original(source.path, resolved))
    return list(found.values()), video


def sha256_of(path: Path, cancel_check: Callable[[], bool] | None = None) -> tuple[str, int]:
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as handle:
        while chunk := handle.read(_HASH_CHUNK):
            raise_if_cancel_requested(cancel_check)
            digest.update(chunk)
            total += len(chunk)
    return digest.hexdigest(), total


def _project_key(project: EpisodeProject) -> str:
    return hashlib.sha256(project.meta.created_at.encode("utf-8")).hexdigest()[:20]


def remote_key(project: EpisodeProject, sha256: str, local_name: str) -> str:
    suffix = Path(local_name).suffix.lower()
    return f"originals/{_project_key(project)}/{sha256}{suffix if _SAFE_SUFFIX.fullmatch(suffix) else ''}"


def _matches(head: ObjectHead, size: int | None, sha256: str | None) -> bool:
    return sha256 is not None and head.size == size and head.metadata.get(SHA256_METADATA) == sha256


def adopt_missing_copies(
    project_path: str,
    project: EpisodeProject,
    profile: str,
    entries: Mapping[str, LedgerEntry],
    client: Callable[[], SyncStore],
    profiles: ByoProfileStore,
    location: BucketLocation,
) -> set[str]:
    """Record the bucket copy of each absent original the ledger holds ``stored`` but the project does not.

    Undo to a snapshot taken before the sources existed, then redo, brings a source back with no
    ``storage.remote``. A fresh HEAD must show the ledger's size and sha256 before the copy is
    recorded (released, as it is not on this computer); any doubt leaves the project as it is.
    """
    by_path: dict[str, list[SourceRecording]] = {}
    for source in project.sources:
        by_path.setdefault(source.path, []).append(source)
    ws: ProjectWorkspace | None = None
    adopted: set[str] = set()
    for path, sources in by_path.items():
        entry = entries.get(path)
        if (
            entry is None
            or entry.state is not SyncState.STORED
            or entry.profile != profile
            or entry.key is None
            or entry.sha256 is None
            or entry.size_bytes is None
            or any(s.video is not None for s in sources)
            or any(
                s.storage is not None and (s.storage.remote or s.storage.mode == "reference")
                for s in sources
            )
        ):
            continue
        try:
            local = resolve_under_workspace(project, path)
        except ValueError:
            continue
        if os.path.lexists(local):
            continue
        try:
            head = client().head_object(entry.key)
            if head is None or not _matches(head, entry.size_bytes, entry.sha256):
                continue
            ws = ws or ProjectWorkspace.open(project_path, adopt=True)
            copy = RemoteCopy(
                profile=profile,
                key=entry.key,
                sha256=entry.sha256,
                size_bytes=entry.size_bytes,
                verified_at=now_iso(),
                released=True,
            )
            record_release(ws, path, copy, profiles, location)
        except Exception as exc:
            log.warning("storage could not re-adopt a freed original: %s", type(exc).__name__)
            continue
        adopted.add(path)
    return adopted


class _Run:
    def __init__(
        self,
        project: EpisodeProject,
        profile: str,
        client: SyncStore,
        progress: Callable[[SyncItem], None] | None,
        bucket_id: str,
        cancel_check: Callable[[], bool] | None = None,
        on_step: Callable[[SyncStep], None] | None = None,
    ) -> None:
        self.project = project
        self.profile = profile
        self.client = client
        self.progress = progress
        self.bucket_id = bucket_id
        self.ledger_file = ledger_path(project)
        self.entries, self.warnings = read_ledger(self.ledger_file)
        self.items: list[SyncItem] = []
        self.cancel_check = cancel_check
        self.on_step = on_step
        self._index = self._files = self._done = self._total = self._sent = 0
        self._sent_lock = threading.Lock()

    def visit_all(
        self, originals: list[_Original], act: Callable[[_Original], Callable[[_Original], None]]
    ) -> None:
        sizes = [_size_or_zero(o.abs_path) for o in originals]
        self._files, self._total = len(originals), sum(sizes)
        for index, (original, size) in enumerate(zip(originals, sizes, strict=True), 1):
            raise_if_cancel_requested(self.cancel_check)
            self._index, self._sent = index, 0
            self._step(0)
            act(original)(original)
            self._done += size

    def _step(self, sent: int) -> None:
        if self.on_step is not None:
            done = min(self._done + sent, self._total)
            self.on_step(SyncStep(self._index, self._files, done, self._total))

    def sent(self, amount: int) -> None:
        """One uploaded chunk. boto3 calls this from its own threads."""
        raise_if_cancel_requested(self.cancel_check)
        with self._sent_lock:
            self._sent = max(0, self._sent + amount)
            self._step(self._sent)

    def persist(self, entry: LedgerEntry) -> None:
        self.entries[entry.path] = entry
        _write_ledger(self.ledger_file, self.entries)

    def record(self, entry: LedgerEntry, action: SyncAction) -> None:
        self.persist(entry)
        self._item(entry, action)

    def _item(self, entry: LedgerEntry, action: SyncAction) -> None:
        item = SyncItem(
            path=entry.path,
            state=entry.state.value,
            action=action,
            key=entry.key,
            error=entry.error,
        )
        self.items.append(item)
        if self.progress is not None:
            self.progress(item)

    def fail(self, entry: LedgerEntry, code: str) -> None:
        self.record(replace(entry, state=SyncState.FAILED, error=code, verified_at=None), "failed")

    def discard(self, key: str) -> None:
        try:
            self.client.delete_object(key)
        except Exception as exc:
            log.warning("storage sync could not remove a stale upload: %s", type(exc).__name__)

    def head(
        self, entry: LedgerEntry, keep: LedgerEntry | None = None
    ) -> tuple[ObjectHead | None, bool]:
        """HEAD ``entry``'s object. An unreachable bucket says nothing, so ``keep`` stays as it is."""
        assert entry.key is not None
        try:
            return self.client.head_object(entry.key), True
        except Exception as exc:
            log.warning("storage sync head failed: %s", type(exc).__name__)
            code = "storage_sync_head_failed"
            if keep is not None and keep.state is SyncState.STORED:
                self._item(replace(keep, error=code), "failed")
            else:
                self.fail(entry, code)
            return None, False

    def sync(self, original: _Original) -> None:
        base = LedgerEntry(
            original.path,
            None,
            None,
            None,
            self.profile,
            SyncState.FAILED,
            bucket_id=self.bucket_id,
        )
        if original.abs_path is None:
            return self.fail(base, "storage_sync_source_outside_workspace")
        try:
            before = file_stamp(original.abs_path).content
            sha256, size = sha256_of(original.abs_path, self.cancel_check)
        except FileNotFoundError:
            stored = self.entries.get(original.path)
            if stored is not None and stored.state is SyncState.STORED:
                return self._item(stored, "missing_local")
            return self.fail(base, "storage_sync_source_missing")
        except OSError:
            return self.fail(base, "storage_sync_source_missing")
        key = remote_key(self.project, sha256, original.path)
        entry = replace(base, size_bytes=size, sha256=sha256, key=key)
        known = self.entries.get(original.path)
        same = known is not None and known.key == key and known.bucket_id in (None, self.bucket_id)
        head, ok = self.head(entry, keep=known if same else None)
        if not ok:
            return
        action: SyncAction = "already_stored"
        if head is None:
            self.persist(replace(entry, state=SyncState.UPLOADING, error=None))
            try:
                self.client.upload_file(
                    original.abs_path,
                    key,
                    content_type=mimetypes.guess_type(original.path)[0]
                    or "application/octet-stream",
                    metadata={SHA256_METADATA: sha256},
                    on_bytes=self.sent,
                )
            except CancelledProgress:
                raise
            except Exception as exc:
                raise_if_cancel_requested(self.cancel_check)
                log.warning("storage sync upload failed: %s", type(exc).__name__)
                return self.fail(entry, "storage_sync_upload_failed")
            head, ok = self.head(entry)
            if not ok:
                return
            action = "uploaded"
        if head is None:
            return self.fail(entry, "storage_sync_verify_failed")
        if not _matches(head, size, sha256):
            return self.fail(entry, "storage_sync_remote_mismatch")
        try:
            after = file_stamp(original.abs_path).content
        except OSError:
            return self.fail(entry, "storage_sync_source_changed")
        if after != before:
            if action == "uploaded":
                self.discard(key)
            return self.fail(entry, "storage_sync_source_changed")
        self.record(
            replace(entry, state=SyncState.STORED, error=None, verified_at=now_iso()), action
        )

    def verify(self, original: _Original) -> None:
        entry = self.entries.get(original.path)
        # A failed row of a file that is not here is checked again: nothing else can heal it.
        absent = original.abs_path is None or not original.abs_path.exists()
        checkable = entry is not None and (
            entry.state is SyncState.STORED
            or (absent and entry.state is SyncState.FAILED and entry.sha256 is not None)
        )
        if entry is None or not checkable or entry.key is None:
            known = entry or LedgerEntry(
                original.path, None, None, None, self.profile, SyncState.FAILED
            )
            self._item(known, "pending")
            return
        head, ok = self.head(entry, keep=entry)
        if not ok:
            return
        if head is None:
            return self.fail(entry, "storage_sync_remote_missing")
        if not _matches(head, entry.size_bytes, entry.sha256):
            return self.fail(entry, "storage_sync_remote_mismatch")
        self.record(
            replace(
                entry,
                state=SyncState.STORED,
                profile=self.profile,
                bucket_id=self.bucket_id,
                error=None,
                verified_at=now_iso(),
            ),
            "verified",
        )


def _size_or_zero(path: Path | None) -> int:
    try:
        return 0 if path is None else os.stat(path).st_size
    except OSError:
        return 0


def sync_project(
    project_path: str,
    *,
    profiles: ByoProfileStore | None = None,
    client_factory: ClientFactory | None = None,
    verify_only: bool = False,
    progress: Callable[[SyncItem], None] | None = None,
    features: Collection[str] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    on_step: Callable[[SyncStep], None] | None = None,
) -> SyncResult:
    """Copy the project's audio originals to its bucket and verify each one.

    Refuses with ``storage_sync_local`` unless the project is Hybrid or Vault on a bring-your-own
    bucket that this computer can use, and with ``storage_sync_running`` while another sync or a
    release of the project runs. ``verify_only`` re-checks files already stored and uploads
    nothing, and so does a freed original (``release-local``) that is not on this computer. A
    failed file is recorded and the rest continue; run it again to retry. ``cancel_check`` stops
    between chunks and raises ``CancelledProgress``: finished copies stay recorded, the file in
    flight stays ``uploading`` and the next run heals it. ``on_step`` hears the byte progress.
    """
    store = profiles or ByoProfileStore()
    project = ProjectWorkspace.open(project_path, adopt=False).project
    name, config = byo_target(project.storage, store, features)
    with sole_sync(project):
        if not verify_only:
            ws = ProjectWorkspace.open(project_path, adopt=True)
            record_missing_sources(ws)
            project = ws.project
        originals, skipped_video = local_originals(project)
        client = (client_factory or ObjectStoreClient)(config)
        location = location_of(config)
        run = _Run(project, name, client, progress, location.bucket_id(), cancel_check, on_step)
        freed = released_paths(project)
        if not verify_only:
            freed |= adopt_missing_copies(
                project_path, project, name, run.entries, lambda: client, store, location
            )

        def act(original: _Original) -> Callable[[_Original], None]:
            gone = original.path in freed and (
                original.abs_path is None or not original.abs_path.exists()
            )
            return run.verify if verify_only or gone else run.sync

        run.visit_all(originals, act)
    return SyncResult(name, verify_only, run.items, skipped_video, run.warnings)


__all__ = [
    "LEDGER_RELPATH",
    "SHA256_METADATA",
    "ClientFactory",
    "LedgerEntry",
    "StorageSyncError",
    "SyncItem",
    "SyncResult",
    "SyncResultWire",
    "SyncState",
    "SyncStep",
    "SyncStore",
    "adopt_missing_copies",
    "byo_target",
    "ledger_path",
    "local_originals",
    "location_of",
    "read_ledger",
    "remote_key",
    "sha256_of",
    "sole_sync",
    "sync_lock_path",
    "sync_project",
]

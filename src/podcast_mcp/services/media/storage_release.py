"""Free the disk space a synced original takes: ``podcast storage release-local``.

``release_local`` is a dry run unless ``apply`` is true. A source is freed only when every check
holds now: the project is Hybrid or Vault on a bucket this computer can use, the source is not a
reference or a link, the picture is not made from the file itself, the sync ledger holds it ``stored``, the local file hashes to the ledger's
sha256 and size and does not change while it is read, and a fresh HEAD shows the same size and
sha256 in the bucket object's metadata. Any doubt skips the source with a coded reason. The
project record (``storage.remote.released``) is saved first and the one verified file is
unlinked second; a crash between leaves a present file marked released, which the next release
or restore run heals. Proxies, waveforms and every other file stay where they are,
and Studio goes on drawing a freed original's waveform from its pyramid.
"""

from __future__ import annotations

import logging
import os
import stat
from collections.abc import Callable, Collection, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Literal, get_args

from filelock import Timeout
from typing_extensions import TypedDict

from podcast_mcp.config.runtime import ObjectStoreConfig
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.timeline import SourceRecording
from podcast_mcp.models.video import RemoteCopy
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.storage_ledger import write_ledger
from podcast_mcp.services.media.storage_picture import kept_for_picture
from podcast_mcp.services.media.storage_profiles import ByoProfileStore
from podcast_mcp.services.media.storage_record import clear_released, record_release
from podcast_mcp.services.media.storage_restore import restore_lock
from podcast_mcp.services.media.storage_sync import (
    SHA256_METADATA,
    ClientFactory,
    LedgerEntry,
    StorageSyncError,
    SyncState,
    SyncStore,
    byo_target,
    ledger_path,
    location_of,
    read_ledger,
    sha256_of,
    sole_sync,
)
from podcast_mcp.util.datetime_utils import now_iso
from podcast_mcp.util.fingerprint import FileStamp, file_stamp
from podcast_mcp.util.object_store import ObjectStoreClient
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.project_state import (
    RENDER_LOCK_TIMEOUT_SEC,
    current_cancel_check,
    render_lock,
)
from podcast_mcp.util.workspace_paths import resolve_under_workspace

log = logging.getLogger(__name__)

ReleaseStatus = Literal[
    "would_release",
    "released",
    "already_released",
    "skipped_reference",
    "skipped_picture",
    "local_missing",
    "not_synced",
    "local_changed",
    "missing_remote",
    "checksum_mismatch",
    "failed",
]
_FAILURES: frozenset[ReleaseStatus] = frozenset(
    {"not_synced", "local_changed", "missing_remote", "checksum_mismatch", "failed"}
)

REMOTE_MISSING = "storage_release_remote_missing"
CHECKSUM_MISMATCH = "storage_release_checksum_mismatch"
LOCAL_CHANGED = "storage_release_local_changed"
LOCAL_MISSING = "storage_release_local_missing"
NOT_SYNCED = "storage_release_not_synced"
LINKED = "storage_release_linked"
HEAD_FAILED = "storage_release_head_failed"
PROFILE_MISMATCH = "storage_release_profile_mismatch"
OUTSIDE_WORKSPACE = "storage_release_source_outside_workspace"
RECORD_FAILED = "storage_release_record_failed"
UNLINK_FAILED = "storage_release_unlink_failed"
UNKNOWN_SOURCE = "storage_release_unknown_source"
RESTORING = "storage_release_restoring"
RENDER_BUSY = "storage_release_render_busy"
ON_DEMAND = (
    "storage_release_on_demand: a freed original is fetched back from your bucket when you play, "
    "export or render, so your bucket must be reachable then. podcast storage restore-local "
    "brings every freed original back now."
)
# Brief holds (Studio's playback proxy check after each project write) pass unremarked. After a
# longer one (a render, or Studio's background transcript reconcile) the run says it is waiting,
# waits, and checks the file again, so a delete never rests on a check made before the wait.
_RENDER_GRACE_SEC = 5.0
_RENDER_WAIT_SEC = RENDER_LOCK_TIMEOUT_SEC
STOPPED = "storage_release_stopped: stopped early. The files not listed were not touched."


class StorageReleaseError(StorageSyncError):
    code = "storage_release_refused"


class ReleaseItem(TypedDict):
    path: str
    status: ReleaseStatus
    key: str | None
    bytes: int
    error: str | None


class ReleaseResultWire(TypedDict):
    profile: str
    apply: bool
    would_release: int
    released: int
    already_released: int
    skipped_reference: int
    skipped_picture: int
    local_missing: int
    not_synced: int
    local_changed: int
    missing_remote: int
    checksum_mismatch: int
    failed: int
    failures: int
    bytes_freed: int
    bytes_to_free: int
    warnings: list[str]
    items: list[ReleaseItem]


@dataclass(frozen=True)
class ReleaseResult:
    profile: str
    apply: bool
    items: list[ReleaseItem]
    warnings: list[str] = field(default_factory=list)
    #: ``cancel_check`` kept at least one file the run would otherwise have looked at.
    stopped: bool = False

    @property
    def failures(self) -> int:
        return sum(1 for item in self.items if item["status"] in _FAILURES)

    @property
    def failed_run(self) -> bool:
        return self.apply and self.failures > 0

    def _bytes(self, status: ReleaseStatus) -> int:
        return sum(item["bytes"] for item in self.items if item["status"] == status)

    def wire(self) -> ReleaseResultWire:
        counts = {
            s: sum(1 for item in self.items if item["status"] == s) for s in get_args(ReleaseStatus)
        }
        return {
            "profile": self.profile,
            "apply": self.apply,
            "would_release": counts["would_release"],
            "released": counts["released"],
            "already_released": counts["already_released"],
            "skipped_reference": counts["skipped_reference"],
            "skipped_picture": counts["skipped_picture"],
            "local_missing": counts["local_missing"],
            "not_synced": counts["not_synced"],
            "local_changed": counts["local_changed"],
            "missing_remote": counts["missing_remote"],
            "checksum_mismatch": counts["checksum_mismatch"],
            "failed": counts["failed"],
            "failures": self.failures,
            "bytes_freed": self._bytes("released"),
            "bytes_to_free": self._bytes("would_release"),
            "warnings": list(self.warnings),
            "items": list(self.items),
        }


@dataclass(frozen=True)
class ReleaseStep:
    """Where a run is, said before each file and around a wait.

    Bytes are the sizes on disk when the run started.
    """

    index: int
    files: int
    done_bytes: int
    total_bytes: int
    #: The render lock is held elsewhere and the run is waiting for it.
    waiting: bool = False


@dataclass(frozen=True)
class _Seen:
    sha256: str
    size: int
    stamp: FileStamp


_Looked = _Seen | Literal["absent", "changed"]


def linked_in_place(root: Path, relative: str, resolved: Path) -> bool:
    current = root
    for part in Path(relative).parts:
        current = current / part
        if current.is_symlink():
            return True
    try:
        info = os.lstat(resolved)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_nlink > 1


def _look(path: Path, cancel_check: Callable[[], bool] | None) -> _Looked:
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return "changed"
        before = file_stamp(path)
        sha256, size = sha256_of(path, cancel_check)
        after = file_stamp(path)
    except FileNotFoundError:
        return "absent"
    except OSError:
        return "changed"
    if after != before or size != after.size:
        return "changed"
    return _Seen(sha256, size, after)


class _Run:
    def __init__(
        self,
        ws: ProjectWorkspace,
        profile: str,
        make_client: ClientFactory,
        config: ObjectStoreConfig,
        apply: bool,
        profiles: ByoProfileStore,
        cancel_check: Callable[[], bool] | None,
    ) -> None:
        self.ws = ws
        self.profiles = profiles
        self.project: EpisodeProject = ws.project
        self.profile = profile
        self.apply = apply
        self._make_client = make_client
        self._config = config
        self._client: SyncStore | None = None
        self.entries, self.warnings = read_ledger(ledger_path(self.project))
        self.items: list[ReleaseItem] = []
        self.picture = kept_for_picture(self.project)
        self.cancel_check = cancel_check
        self.stopped = False
        self.lock_timed_out = False

    def client(self) -> SyncStore:
        if self._client is None:
            self._client = self._make_client(self._config)
        return self._client

    def add(
        self,
        path: str,
        status: ReleaseStatus,
        key: str | None = None,
        size: int = 0,
        error: str | None = None,
    ) -> None:
        self.items.append(ReleaseItem(path=path, status=status, key=key, bytes=size, error=error))

    def cancelled(self) -> bool:
        return self.cancel_check is not None and self.cancel_check()

    def visit(
        self, path: str, sources: Sequence[SourceRecording], say: Callable[[bool], None]
    ) -> None:
        storages = [s.storage for s in sources]
        if any(st is not None and st.mode == "reference" for st in storages):
            return self.add(path, "skipped_reference")
        remote = next((st.remote for st in storages if st is not None and st.remote), None)
        try:
            local = resolve_under_workspace(self.project, path)
        except ValueError:
            return self.add(path, "failed", error=OUTSIDE_WORKSPACE)
        if linked_in_place(self.project.workspace_path(), path, local):
            return self.add(path, "skipped_reference", error=LINKED)
        if path in self.picture and os.path.lexists(local):
            return self.add(path, "skipped_picture", error=self.picture[path])
        if self.lock_timed_out and os.path.lexists(local):
            return self.add(path, "failed", error=RENDER_BUSY)
        try:
            while True:
                try:
                    return self.look_and_free(local, path, remote)
                except Timeout:
                    say(True)
                    with render_lock(
                        self.project, timeout=_RENDER_WAIT_SEC, cancel_check=self.cancel_check
                    ):
                        pass
                    say(False)
        except CancelledProgress:
            self.stopped = True
        except Timeout:
            self.lock_timed_out = True
            self.add(path, "failed", error=RENDER_BUSY)

    def look_and_free(self, local: Path, path: str, remote: RemoteCopy | None) -> None:
        looked = _look(local, self.cancel_check)
        if looked == "absent":
            if remote is not None and remote.released:
                return self.add(path, "already_released", remote.key, remote.size_bytes)
            return self.add(path, "local_missing", error=LOCAL_MISSING)
        if looked == "changed":
            return self.add(path, "local_changed", error=LOCAL_CHANGED)
        assert isinstance(looked, _Seen)
        self.check_bucket(local, path, looked, remote)

    def check_bucket(
        self,
        local: Path,
        path: str,
        seen: _Seen,
        remote: RemoteCopy | None,
    ) -> None:
        entry = self.entries.get(path)
        if not _stored(entry):
            return self.add(path, "not_synced", error=NOT_SYNCED)
        assert entry is not None and entry.key is not None
        key = entry.key
        if entry.profile != self.profile:
            return self.add(path, "failed", key, error=PROFILE_MISMATCH)
        if (seen.sha256, seen.size) != (entry.sha256, entry.size_bytes):
            if self.apply:  # the ledger took it for the file it knew, so a sync has to read it
                self.entries[path] = replace(entry, mtime_ns=None)
                write_ledger(ledger_path(self.project), self.entries)
            return self.add(path, "local_changed", key, error=LOCAL_CHANGED)
        if remote is not None and (remote.key, remote.sha256, remote.size_bytes) != (
            key,
            seen.sha256,
            seen.size,
        ):
            return self.add(path, "checksum_mismatch", key, error=CHECKSUM_MISMATCH)
        try:
            head = self.client().head_object(key)
        except Exception as exc:
            log.warning("storage release head failed: %s", type(exc).__name__)
            return self.add(path, "failed", key, error=HEAD_FAILED)
        if head is None:
            return self.add(path, "missing_remote", key, error=REMOTE_MISSING)
        if head.size != seen.size or head.metadata.get(SHA256_METADATA) != seen.sha256:
            return self.add(path, "checksum_mismatch", key, error=CHECKSUM_MISMATCH)
        if not self.apply:
            return self.add(path, "would_release", key, seen.size)
        self.free(local, path, key, seen, remote)

    def free(
        self, local: Path, path: str, key: str, seen: _Seen, remote: RemoteCopy | None
    ) -> None:
        """Record and delete one verified file while this run holds the render lock."""
        with render_lock(self.project, timeout=_RENDER_GRACE_SEC, cancel_check=self.cancel_check):
            self._record_and_delete(local, path, key, seen, remote)

    def keep_waveform_stamp(self, path: str, seen: _Seen) -> None:
        entry = self.entries[path]
        stamp = (seen.stamp.mtime_ns, seen.stamp.ctime_ns)
        if (entry.mtime_ns, entry.ctime_ns) != stamp:
            self.entries[path] = replace(entry, mtime_ns=stamp[0], ctime_ns=stamp[1])
            write_ledger(ledger_path(self.project), self.entries)

    def still_here(self, path: str) -> None:
        """Take back the record of a file that wasn't deleted, since people can change it."""
        try:
            clear_released(self.ws, {path}, self.profiles)
        except Exception as exc:
            log.warning("storage release could not clear its record: %s", type(exc).__name__)

    def _record_and_delete(
        self, local: Path, path: str, key: str, seen: _Seen, remote: RemoteCopy | None
    ) -> None:
        if self.cancelled():
            self.stopped = True
            return
        # Reading the file and waiting for the lock can take an hour, in which people edit.
        try:
            needed = kept_for_picture(self.ws.reload(), path)
        except (Timeout, CancelledProgress):
            raise
        except Exception as exc:
            log.warning("storage release could not read the project: %s", type(exc).__name__)
            return self.add(path, "failed", key, error=RECORD_FAILED)
        if path in needed:
            return self.add(path, "skipped_picture", error=needed[path])
        self.keep_waveform_stamp(path, seen)
        if remote is None or not remote.released:
            copy = RemoteCopy(
                profile=self.profile,
                key=key,
                sha256=seen.sha256,
                size_bytes=seen.size,
                verified_at=now_iso(),
                released=True,
            )
            try:
                record_release(self.ws, path, copy, self.profiles, location_of(self._config))
            except Exception as exc:
                log.warning("storage release record failed: %s", type(exc).__name__)
                return self.add(path, "failed", key, error=RECORD_FAILED)
        try:
            unchanged = file_stamp(local) == seen.stamp
        except OSError:
            unchanged = False
        stop = self.cancelled()
        if stop or not unchanged:
            self.still_here(path)
            if stop:
                self.stopped = True
                return
            return self.add(path, "local_changed", key, error=LOCAL_CHANGED)
        try:
            local.unlink()
        except FileNotFoundError:
            pass
        except OSError as exc:
            log.warning("storage release unlink failed: %s", type(exc).__name__)
            self.still_here(path)
            return self.add(path, "failed", key, error=UNLINK_FAILED)
        self.add(path, "released", key, seen.size)


def _stored(entry: LedgerEntry | None) -> bool:
    return (
        entry is not None
        and entry.state is SyncState.STORED
        and entry.key is not None
        and entry.sha256 is not None
        and entry.size_bytes is not None
    )


def _size_here(project: EpisodeProject, path: str) -> int:
    try:
        return os.stat(project.workspace_path() / path).st_size
    except OSError:
        return 0


def check_can_release(project: EpisodeProject) -> None:
    """Refuse, with ``release_local``'s codes, a project with no usable bucket."""
    byo_target(project.storage, ByoProfileStore(), None)


def _groups(project: EpisodeProject) -> Mapping[str, list[SourceRecording]]:
    grouped: dict[str, list[SourceRecording]] = {}
    for source in project.sources:
        grouped.setdefault(source.path, []).append(source)
    return grouped


@contextmanager
def _no_restore(project: EpisodeProject) -> Iterator[None]:
    """Hold the restore lock. Only taking it can refuse the run, so no freed file goes unreported."""
    lock: AbstractContextManager[object] = restore_lock(project, timeout=0)
    try:
        lock.__enter__()
    except Timeout as exc:
        raise StorageReleaseError(
            "A restore of this project's originals is running, so nothing was freed. "
            "Run this again when it finishes.",
            code=RESTORING,
        ) from exc
    try:
        yield
    finally:
        lock.__exit__(None, None, None)


def _visit(
    run: _Run,
    paths: Sequence[str],
    grouped: Mapping[str, list[SourceRecording]],
    on_step: Callable[[ReleaseStep], None] | None,
) -> bool:
    """Look at each file in turn; true when a cancel made the run keep any of them."""
    sizes = [_size_here(run.project, path) for path in paths]
    done = 0
    for index, (path, size) in enumerate(zip(paths, sizes, strict=True), start=1):
        if run.cancelled():
            return True
        step = ReleaseStep(index, len(paths), done, sum(sizes))

        def say(waiting: bool, step: ReleaseStep = step) -> None:
            if on_step is not None:
                on_step(replace(step, waiting=waiting))

        say(False)
        run.visit(path, grouped[path], say)
        if run.stopped:
            return True
        done += size
    return False


def release_local(
    project_path: str,
    *,
    sources: Collection[str] | None = None,
    apply: bool = False,
    profiles: ByoProfileStore | None = None,
    client_factory: ClientFactory | None = None,
    features: Collection[str] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    on_step: Callable[[ReleaseStep], None] | None = None,
) -> ReleaseResult:
    """Free the originals this project has safely copied to its bucket; a dry run unless ``apply``.

    Refuses with ``storage_sync_local`` unless the project is Hybrid or Vault on a bring-your-own
    bucket that this computer can use, and with ``storage_release_unknown_source`` for a ``sources``
    path the project does not have. With ``apply`` it is refused while a sync
    (``storage_sync_running``) or a restore (``storage_release_restoring``) of the project runs.
    A file is recorded and deleted only while this run holds the render lock, which stem, mix and
    master renders and Studio's background transcript reconcile take (previews, bounce and video
    export do not). A held lock, or a project move, is waited out; only one still held after an
    hour keeps the files left on disk with ``storage_release_render_busy``.
    Each source is checked on its own and a skipped one carries a coded reason; the rest continue.
    ``cancel_check`` (by default the request's own) is read before each file and again before its
    delete, and ends the wait, keeping every file not yet deleted.
    """
    store = profiles or ByoProfileStore()
    ws = ProjectWorkspace.open(project_path, adopt=apply)
    name, config = byo_target(ws.project.storage, store, features)
    grouped = _groups(ws.project)
    wanted = list(grouped) if sources is None else list(dict.fromkeys(sources))
    unknown = [path for path in wanted if path not in grouped]
    if unknown:
        raise StorageReleaseError(
            f"The project has no source at {', '.join(unknown)}.", code=UNKNOWN_SOURCE
        )
    run = _Run(
        ws,
        name,
        client_factory or ObjectStoreClient,
        config,
        apply,
        store,
        cancel_check or current_cancel_check(),
    )
    with (
        sole_sync(ws.project) if apply else nullcontext(),
        _no_restore(ws.project) if apply else nullcontext(),
    ):
        if apply:  # read the ledger only once no sync can be changing it
            run.entries, run.warnings = read_ledger(ledger_path(ws.project))
        stopped = _visit(run, wanted, grouped, on_step)
    warnings = list(run.warnings)
    if stopped:
        warnings.append(STOPPED)
    if any(i["status"] in ("would_release", "released", "already_released") for i in run.items):
        warnings.append(ON_DEMAND)
    return ReleaseResult(name, apply, run.items, warnings, stopped)


__all__ = [
    "ReleaseItem",
    "ReleaseResult",
    "ReleaseResultWire",
    "ReleaseStatus",
    "ReleaseStep",
    "StorageReleaseError",
    "check_can_release",
    "linked_in_place",
    "release_local",
]

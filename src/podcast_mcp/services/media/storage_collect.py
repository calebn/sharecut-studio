"""Copy referenced originals into the project so it moves as one folder (#6033, VID-06).

``podcast storage collect`` is the **Collect media** step. A large camera file is often kept in
place (storage mode ``reference``) rather than copied at import, so the project points outside
its own folder. Collecting copies each such file into ``raw/`` (``raw/video/`` for video),
checks the copy, and points the source at it with storage mode ``copy``.

A dry run unless ``apply``. Before anything is copied, the whole run must fit on the project's
disk; otherwise nothing is copied. A file is copied only when it is a regular file that still
matches the size and quick fingerprint recorded at import; a source whose file is gone is
``offline`` (relink it first) and one whose bytes changed is ``changed``. Each copy is checked
against the recorded SHA-256, or hashed now when none was recorded, and the original must not
change while it is read. A copy is created under a free name and never replaces a file that
is already there. All moved sources are saved in one project write, which is one undo step;
undo points them back at the originals and leaves the copies on disk, where the next collect
reuses one whose sha256 is known. Originals are never changed or deleted, and a copy is
removed only when this run created it and the saved project does not point at it. A cancel
counts until the copies are saved: it removes what the run made and changes nothing.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import math
import os
import shutil
import stat
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Literal, get_args

from typing_extensions import TypedDict

from podcast_mcp.engines.video_identity import StreamHashCancelled, compute_quick_fp, stream_sha256
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.timeline import SourceRecording
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media.media_store import is_reserved_raw_path, reserved_raw_paths
from podcast_mcp.util.atomic_file import NoClobberUnsupported, atomic_create_new
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.progress import CancelledProgress, ProgressTask, resolve_progress_task
from podcast_mcp.util.progress.task import raise_if_cancel_requested
from podcast_mcp.util.project_state import project_commit_lock
from podcast_mcp.util.workspace_paths import workspace_relpath

log = logging.getLogger(__name__)

CollectStatus = Literal[
    "would_collect",
    "collected",
    "inside",
    "offline",
    "changed",
    "not_file",
    "no_space",
    "failed",
]
_FAILURES: frozenset[CollectStatus] = frozenset(
    {"offline", "changed", "not_file", "no_space", "failed"}
)

OFFLINE = "storage_collect_offline"
CHANGED = "storage_collect_changed"
NOT_FILE = "storage_collect_not_file"
NO_SPACE = "storage_collect_no_space"
COPY_FAILED = "storage_collect_copy_failed"
VERIFY_FAILED = "storage_collect_verify_failed"
PUBLISH_UNSUPPORTED = "storage_collect_publish_unsupported"
RECORD_FAILED = "storage_collect_record_failed"
PROJECT_CHANGED = "storage_collect_project_changed"
PLAN_CHANGED = "collect_plan_changed"

DiskFreeFn = Callable[[Path], int]
_COPY_CHUNK = 16 * 1024 * 1024
_MEGABYTE = 1_000_000
_CANCELLED = "Collect media cancelled"


class CollectItem(TypedDict):
    path: str
    status: CollectStatus
    dest: str | None
    bytes: int
    error: str | None


class CollectCounts(TypedDict):
    apply: bool
    would_collect: int
    collected: int
    inside: int
    offline: int
    changed: int
    not_file: int
    no_space: int
    failed: int
    failures: int
    bytes_to_copy: int
    bytes_copied: int
    free_bytes: int | None


class CollectResultWire(CollectCounts):
    items: list[CollectItem]


@dataclass(frozen=True)
class CollectResult:
    apply: bool
    items: list[CollectItem]
    free_bytes: int | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def failures(self) -> int:
        return sum(1 for item in self.items if item["status"] in _FAILURES)

    @property
    def failed_run(self) -> bool:
        return self.apply and self.failures > 0

    def wire(self) -> CollectResultWire:
        return {**self.counts(), "items": list(self.items)}

    def counts(self) -> CollectCounts:
        """The result without the files' names."""
        counts = {
            s: sum(1 for item in self.items if item["status"] == s) for s in get_args(CollectStatus)
        }
        return {
            "apply": self.apply,
            "would_collect": counts["would_collect"],
            "collected": counts["collected"],
            "inside": counts["inside"],
            "offline": counts["offline"],
            "changed": counts["changed"],
            "not_file": counts["not_file"],
            "no_space": counts["no_space"],
            "failed": counts["failed"],
            "failures": self.failures,
            "bytes_to_copy": sum(i["bytes"] for i in self.items if i["status"] == "would_collect"),
            "bytes_copied": sum(i["bytes"] for i in self.items if i["status"] == "collected"),
            "free_bytes": self.free_bytes,
        }


@dataclass
class _Pending:
    path: str
    original: Path
    sources: list[SourceRecording]
    size: int
    quick_fp: str
    sha256: str | None
    dest: Path | None = None
    reused: bool = False
    copied: bool = False


def _referenced(project: EpisodeProject) -> Mapping[str, list[SourceRecording]]:
    grouped: dict[str, list[SourceRecording]] = {}
    for source in project.sources:
        if source.storage is not None and source.storage.mode == "reference":
            grouped.setdefault(source.path, []).append(source)
    return grouped


def _original(project: EpisodeProject, stored: str) -> Path:
    path = Path(stored).expanduser()
    return path if path.is_absolute() else project.workspace_path() / path


def _inside(project: EpisodeProject, path: Path) -> bool:
    try:
        return path.resolve().is_relative_to(project.workspace_path().resolve())
    except OSError:
        return False


def _recorded(sources: list[SourceRecording]) -> tuple[int | None, str | None, str | None]:
    storage = next(s.storage for s in sources if s.storage is not None)
    return storage.size_bytes, storage.quick_fp, storage.sha256


def _disk_free(directory: Path) -> int:
    probe = directory
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    return int(shutil.disk_usage(probe).free)


def _matches(path: Path, pending: _Pending, cancel_check: Callable[[], bool] | None) -> bool:
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            return False
        fp = compute_quick_fp(path)
        if (fp.digest, fp.size_bytes) != (pending.quick_fp, pending.size):
            return False
        return (
            pending.sha256 is None
            or stream_sha256(path, should_cancel=cancel_check).sha256 == pending.sha256
        )
    except StreamHashCancelled as exc:
        raise CancelledProgress(_CANCELLED) from exc
    except OSError:
        return False


def _candidates(project: EpisodeProject, pending: _Pending) -> list[Path]:
    video = any(s.video is not None for s in pending.sources)
    directory = project.raw_dir() / "video" if video else project.raw_dir()
    name, sid = pending.original.name, pending.sources[0].id
    names = [name, f"{sid}_{name}"] + [f"{sid}_{n}_{name}" for n in range(2, 100)]
    # A source whose file is absent (freed to the bucket) still owns its name.
    own = {source.path for source in pending.sources}
    reserved = reserved_raw_paths(project) - own
    return [
        path
        for path in (directory / n for n in names)
        if path.exists()
        or not is_reserved_raw_path(path.relative_to(project.raw_dir().parent).as_posix(), reserved)
    ]


def _key(path: Path) -> str:
    # Names that differ only by case are one file on default APFS and NTFS.
    return str(path).casefold()


def _reusable(
    project: EpisodeProject,
    path: Path,
    pending: _Pending,
    cancel_check: Callable[[], bool] | None,
) -> bool:
    """An identical copy an earlier collect left in the project, safe to point at.

    Needs a recorded sha256 to prove the bytes, and must be a plain file of the project's
    own: not a link, not reached through a linked folder, and not the original itself.
    """
    if pending.sha256 is None:
        return False
    try:
        info = os.lstat(path)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            return False
        if not path.resolve().is_relative_to(project.workspace_path().resolve()):
            return False
        if os.path.samefile(path, pending.original):
            return False
    except OSError:
        return False
    return _matches(path, pending, cancel_check)


class _Mismatch(Exception):
    """The bytes read from the original are not the ones recorded at import."""


def _copy_hashing(
    original: Path, out: IO[bytes], on_bytes: Callable[[int], None]
) -> tuple[str, int]:
    """Copy ``original`` into ``out``; returns the sha256 and size of what was written.

    ``on_bytes`` gets the size so far before each read, and may raise to stop the copy.
    """
    digest, size = hashlib.sha256(), 0
    with open(original, "rb") as source:
        on_bytes(size)
        while chunk := source.read(_COPY_CHUNK):
            out.write(chunk)
            digest.update(chunk)
            size += len(chunk)
            on_bytes(size)
    return digest.hexdigest(), size


class _Run:
    def __init__(
        self,
        ws: ProjectWorkspace,
        apply: bool,
        disk_free: DiskFreeFn,
        cancel_check: Callable[[], bool] | None,
    ) -> None:
        self.ws = ws
        self.project = ws.project
        self.apply = apply
        self.disk_free = disk_free
        self.cancel_check = cancel_check
        self.items: list[CollectItem] = []
        self.pending: list[_Pending] = []
        self.claimed: set[str] = set()

    def add(
        self,
        path: str,
        status: CollectStatus,
        size: int = 0,
        error: str | None = None,
        dest: str | None = None,
    ) -> None:
        self.items.append(CollectItem(path=path, status=status, dest=dest, bytes=size, error=error))

    def look(self, path: str, sources: list[SourceRecording]) -> None:
        original = _original(self.project, path)
        if _inside(self.project, original) and not original.is_symlink():
            return self.add(path, "inside")
        size, quick_fp, sha256 = _recorded(sources)
        try:
            info = os.lstat(original)
        except FileNotFoundError:
            return self.add(path, "offline", size or 0, OFFLINE)
        except OSError:
            return self.add(path, "failed", size or 0, COPY_FAILED)
        if not stat.S_ISREG(info.st_mode):
            return self.add(path, "not_file", info.st_size, NOT_FILE)
        try:
            fp = compute_quick_fp(original)
        except OSError:
            return self.add(path, "failed", info.st_size, COPY_FAILED)
        if (size is not None and fp.size_bytes != size) or (
            quick_fp is not None and fp.digest != quick_fp
        ):
            return self.add(path, "changed", fp.size_bytes, CHANGED)
        self.pending.append(_Pending(path, original, sources, fp.size_bytes, fp.digest, sha256))

    def plan(self) -> int | None:
        """Find copies to reuse and the bytes to copy; None when the run does not fit on disk.

        The destinations shown here are a forecast: a copy takes its name only when it is
        created, and never replaces a file that is already there.
        """
        need = 0
        for pending in list(self.pending):
            raise_if_cancel_requested(self.cancel_check, _CANCELLED)
            candidates = [
                c for c in _candidates(self.project, pending) if _key(c) not in self.claimed
            ]
            reuse = next(
                (c for c in candidates if _reusable(self.project, c, pending, self.cancel_check)),
                None,
            )
            if reuse is not None:
                pending.dest, pending.reused = reuse, True
                self.claimed.add(_key(reuse))
                continue
            free_name = next((c for c in candidates if not c.exists() and not c.is_symlink()), None)
            if free_name is None:
                self.pending.remove(pending)
                self.add(pending.path, "failed", pending.size, COPY_FAILED)
                continue
            pending.dest = free_name
            if not self.apply:
                self.claimed.add(_key(free_name))
            need += pending.size
        free = self.disk_free(self.project.raw_dir())
        if need > free:
            for pending in self.pending:
                self.add(pending.path, "no_space", pending.size, NO_SPACE)
            self.pending = []
            return None
        return free

    def dry(self) -> None:
        for p in self.pending:
            self.add(p.path, "would_collect", p.size, dest=self._rel(p))

    def copy(self) -> None:
        todo = [p for p in self.pending if not p.reused]
        total = sum(p.size for p in todo)
        before = 0
        with resolve_progress_task(
            "storage_collect", "Collect media", total=math.ceil(total / _MEGABYTE) or None
        ) as task:
            try:
                for n, pending in enumerate(todo, start=1):
                    task.message(f"Copying file {n} of {len(todo)}")
                    error = self._copy_one(pending, before, task)
                    before += pending.size
                    if error is not None:
                        self.pending.remove(pending)
                        status: CollectStatus = "changed" if error == CHANGED else "failed"
                        self.add(pending.path, status, pending.size, error)
                raise_if_cancel_requested(self.cancel_check, _CANCELLED)
            except Exception:
                self._drop_unsaved(todo)
                raise

    def _publish(self, pending: _Pending, on_bytes: Callable[[int], None]) -> str | None:
        """Stage, check and publish the copy under the first free name.

        The bytes are hashed as they are copied and checked before anything is published,
        and the publish is a hard link that never replaces a file already at the name.
        """
        seen: list[str] = []

        def write(out: IO[bytes]) -> None:
            digest, size = _copy_hashing(pending.original, out, on_bytes)
            if size != pending.size or pending.sha256 not in (None, digest):
                raise _Mismatch
            seen.append(digest)

        for dest in _candidates(self.project, pending):
            if _key(dest) in self.claimed or dest.exists() or dest.is_symlink():
                continue
            self.claimed.add(_key(dest))
            try:
                atomic_create_new(dest, write, creation_mode=0o666)
            except FileExistsError:
                continue
            except _Mismatch:
                return VERIFY_FAILED
            except NoClobberUnsupported:
                return PUBLISH_UNSUPPORTED
            except OSError as exc:
                log.warning("storage collect copy failed: %s", type(exc).__name__)
                return COPY_FAILED
            pending.dest, pending.copied, pending.sha256 = dest, True, seen[-1]
            return None
        return COPY_FAILED

    def _copy_one(self, pending: _Pending, before_bytes: int, task: ProgressTask) -> str | None:
        def on_bytes(done: int) -> None:
            raise_if_cancel_requested(self.cancel_check, _CANCELLED)
            task.advance_to((before_bytes + done) // _MEGABYTE)

        try:
            before = file_stamp(pending.original)
        except OSError:
            return COPY_FAILED
        error = self._publish(pending, on_bytes)
        if error is not None:
            return error
        assert pending.dest is not None
        try:
            changed = file_stamp(pending.original) != before
            fp = compute_quick_fp(pending.dest)
        except OSError as exc:
            log.warning("storage collect could not check a copy: %s", type(exc).__name__)
            self._drop_unsaved([pending])
            return VERIFY_FAILED
        # As an import's copy does: the date is how people find their footage again.
        with contextlib.suppress(OSError):
            os.utime(pending.dest, ns=(before.mtime_ns, before.mtime_ns))
        if changed:
            self._drop_unsaved([pending])
            return CHANGED
        if (fp.digest, fp.size_bytes) != (pending.quick_fp, pending.size):
            self._drop_unsaved([pending])
            return VERIFY_FAILED
        return None

    def record(self) -> None:
        if not self.pending:
            return
        moved: dict[str, _Pending] = {p.path: p for p in self.pending}
        done: set[str] = set()
        referenced: set[str] = set()
        committed = False

        def write(project: EpisodeProject) -> None:
            done.clear()
            for source in project.sources:
                pending = moved.get(source.path)
                storage = source.storage
                if pending is None or storage is None or storage.mode != "reference":
                    continue
                if pending.dest is None or not _holds(pending.dest, pending.size):
                    pending.copied = False  # another collect took it back, or it is not ours now
                    continue
                source.path = workspace_relpath(project, pending.dest)
                source.storage = storage.model_copy(
                    update={
                        "mode": "copy",
                        "sha256": pending.sha256,
                        "size_bytes": pending.size,
                        "quick_fp": pending.quick_fp,
                        "bookmark": None,
                    }
                )
                done.add(pending.path)
            referenced.clear()
            referenced.update(s.path for s in project.sources)

        def saved(_revision: object) -> None:
            nonlocal committed
            committed = True

        try:
            _submit(self.ws, len(moved), write, saved)
        except Exception as exc:
            log.warning("storage collect record failed: %s", type(exc).__name__)
            if not committed:
                return self._settle_failed_record()
        for p in self.pending:
            if p.path in done:
                self.add(p.path, "collected", p.size, dest=self._rel(p))
                continue
            if self._rel(p) not in referenced:
                self._drop(p)
            self.add(p.path, "failed", p.size, PROJECT_CHANGED)

    def _settle_failed_record(self) -> None:
        """A failed save may still have replaced the project file, so read what landed.

        A source the saved file points at a copy is collected; any other copy this run
        made is removed. When the file cannot be read, every copy stays.
        """
        landed = self._drop_unsaved(self.pending)
        for p in self.pending:
            if self._rel(p) in landed:
                self.add(p.path, "collected", p.size, dest=self._rel(p))
            else:
                self.add(p.path, "failed", p.size, RECORD_FAILED)

    def _drop_unsaved(self, copies: list[_Pending]) -> set[str | None]:
        """Remove the *copies* that the saved project does not point at; returns what it does.

        Another collect can have saved a copy of this run, so no save lands between the look
        and the removal. When the file cannot be read, every copy stays.
        """
        try:
            with project_commit_lock(self.project):
                saved = ProjectWorkspace.open(self.ws.path, adopt=False).project
                landed: set[str | None] = {s.path for s in saved.sources}
                for p in copies:
                    if self._rel(p) not in landed:
                        self._drop(p)
        except Exception as exc:
            log.warning("storage collect could not reread the project: %s", type(exc).__name__)
            return set()
        return landed

    def _rel(self, pending: _Pending) -> str | None:
        return None if pending.dest is None else workspace_relpath(self.project, pending.dest)

    def _drop(self, pending: _Pending) -> None:
        """Remove a copy this run created; a reused copy from an earlier run stays."""
        if pending.dest is None or not pending.copied or pending.reused:
            return
        pending.copied = False  # from here the name can be someone else's
        try:
            pending.dest.unlink(missing_ok=True)
        except OSError as exc:
            log.warning("storage collect cleanup failed: %s", type(exc).__name__)


def _holds(copy: Path, size: int) -> bool:
    try:
        info = os.lstat(copy)
    except OSError:
        return False
    return stat.S_ISREG(info.st_mode) and info.st_size == size


def _submit(
    ws: ProjectWorkspace,
    count: int,
    write: Callable[[EpisodeProject], None],
    saved: Callable[[object], None],
) -> None:
    from podcast_mcp.services.document_sync import SystemHistorySpec, submit_system_mutation

    label = f"collect {count} file{'s' if count != 1 else ''} into the project"
    submit_system_mutation(
        ws,
        label,
        write,
        mode="mutate",
        client_id="system:storage",
        projection="full",
        history=SystemHistorySpec(
            before=f"before {label}", after=label, operation="storage_collect"
        ),
        on_committed=saved,
    )


def collect_media(
    project_path: str,
    *,
    apply: bool = False,
    disk_free: DiskFreeFn | None = None,
    expect_files: int | None = None,
    expect_bytes: int | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> CollectResult:
    """Copy every referenced original into the project; a dry run unless ``apply``.

    Each source kept in place (storage mode ``reference``) is reported with a status; on
    ``apply`` the ones that pass every check are copied, verified and saved in one undo step.
    ``expect_files`` and ``expect_bytes`` are the plan a person confirmed: an apply whose
    plan now differs copies nothing and raises ``collect_plan_changed``. A ``cancel_check`` that
    turns true raises ``CancelledProgress`` and leaves no copy behind.
    """
    ws = ProjectWorkspace.open(project_path, adopt=apply)
    run = _Run(ws, apply, disk_free or _disk_free, cancel_check)
    for path, sources in _referenced(ws.project).items():
        run.look(path, sources)
    free = run.plan() if run.pending else None
    if apply and (expect_files is not None or expect_bytes is not None):
        files, size = len(run.pending), sum(p.size for p in run.pending)
        if (expect_files is not None and files != expect_files) or (
            expect_bytes is not None and size != expect_bytes
        ):
            raise CodedValueError(
                "The files to collect changed since the plan was shown. Check again.",
                code=PLAN_CHANGED,
            )
    if not apply:
        run.dry()
    else:
        run.copy()
        run.record()
    warnings = []
    if any(i["status"] == "offline" for i in run.items):
        warnings.append(
            "Some originals are offline. Relink them, then collect again: "
            "nothing was copied for those."
        )
    return CollectResult(apply, run.items, free, warnings)


__all__ = [
    "CollectCounts",
    "CollectItem",
    "CollectResult",
    "CollectResultWire",
    "CollectStatus",
    "collect_media",
]

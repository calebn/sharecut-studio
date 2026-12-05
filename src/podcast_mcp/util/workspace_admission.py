"""Own an episode location before opening handles or changing files inside it."""

from __future__ import annotations

import asyncio
import ctypes
import functools
import hashlib
import os
import shutil
import sqlite3
import stat
import struct
import threading
import time
import uuid
import weakref
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Generic, ParamSpec, Protocol, TypeVar, cast

from filelock import FileLock, Timeout

from podcast_mcp.util import host_platform
from podcast_mcp.util.coded_error import CodedFileNotFoundError, CodedValueError
from podcast_mcp.util.file_locks import persistent_file_lock
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.sqlite_open import open_lock_sqlite

P = ParamSpec("P")
T = TypeVar("T")
_DEFAULT_TIMEOUT = 30.0
_CURRENT = threading.local()
_filesystem_kernel = host_platform.syscall_kernel


@dataclass(frozen=True)
class WorkspaceRef:
    path: Path
    generation: str
    entry: str | None = field(default=None, compare=False)


class WorkspaceProject(Protocol):
    @property
    def workspace_ref(self) -> WorkspaceRef | None: ...

    def workspace_path(self) -> Path: ...


class WorkspaceBusyError(Timeout):
    def __init__(self) -> None:
        super().__init__("workspace admission")

    def __str__(self) -> str:
        return "This project is busy; try again."


class StaleWorkspaceError(CodedFileNotFoundError):
    """An operation still points to a workspace which has gone or changed."""


def _not_found() -> StaleWorkspaceError:
    return StaleWorkspaceError(
        "That episode has moved or changed. Open it again.", code="project_not_found"
    )


class WorkspaceAuthorityError(CodedValueError):
    """The local authority cannot safely coordinate access to this location."""


class WorkspaceCrossVolumeError(WorkspaceAuthorityError):
    """The relocation destination resides on a different local NTFS volume."""

    def __init__(self, message: str = "That folder is on a different drive.") -> None:
        super().__init__(message, code="move_cross_volume")


def _unavailable() -> WorkspaceAuthorityError:
    return WorkspaceAuthorityError(
        "This episode's workspace could not be coordinated.", code="project_unreadable"
    )


def _windows_account_dir() -> Path:
    win_dll = getattr(ctypes, "WinDLL")  # noqa: B009 - available only on Windows
    kernel = win_dll("kernel32", use_last_error=True)
    c_ptr, c_u32, c_int = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_int
    current = kernel.GetCurrentProcess
    current.argtypes, current.restype = (), c_ptr
    close = kernel.CloseHandle
    close.argtypes, close.restype = (c_ptr,), c_int
    open_token = win_dll("advapi32", use_last_error=True).OpenProcessToken
    open_token.argtypes, open_token.restype = (c_ptr, c_u32, c_ptr), c_int
    lookup = win_dll("userenv", use_last_error=True).GetUserProfileDirectoryW
    lookup.argtypes, lookup.restype = (c_ptr, ctypes.c_wchar_p, c_ptr), c_int
    token = ctypes.c_void_p()
    if not open_token(current(), 0x0008, ctypes.byref(token)):  # TOKEN_QUERY
        raise _unavailable()
    try:
        profile = ctypes.create_unicode_buffer(32768)
        length = ctypes.c_uint32(len(profile))
        if not lookup(token, profile, ctypes.byref(length)):
            raise _unavailable()
        return Path(profile.value) / "AppData" / "Local"
    finally:
        close(token)


def _windows_local_ntfs(path: Path) -> str:
    win_dll = getattr(ctypes, "WinDLL")  # noqa: B009 - available only on Windows
    kernel = win_dll("kernel32", use_last_error=True)
    c_str, c_u32, c_ptr = ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_void_p
    volume_path = kernel.GetVolumePathNameW
    volume_path.argtypes, volume_path.restype = (c_str, c_str, c_u32), ctypes.c_int
    drive_type = kernel.GetDriveTypeW
    drive_type.argtypes, drive_type.restype = (c_str,), c_u32
    volume_information = kernel.GetVolumeInformationW
    volume_information.argtypes = (c_str, c_str, c_u32, c_ptr, c_ptr, c_ptr, c_str, c_u32)
    volume_information.restype = ctypes.c_int
    volume_name = kernel.GetVolumeNameForVolumeMountPointW
    volume_name.argtypes, volume_name.restype = (c_str, c_str, c_u32), ctypes.c_int
    if path.drive.startswith("\\\\"):
        raise _unavailable()
    while not path.exists() and path != path.parent:
        path = path.parent
    root = ctypes.create_unicode_buffer(32768)
    filesystem = ctypes.create_unicode_buffer(32)
    identifier = ctypes.create_unicode_buffer(128)
    if (
        not volume_path(str(path), root, len(root))
        or drive_type(root) != 3  # DRIVE_FIXED
        or not volume_information(root, None, 0, None, None, None, filesystem, len(filesystem))
        or filesystem.value.casefold() != "ntfs"
        or not volume_name(root, identifier, len(identifier))
    ):
        raise _unavailable()
    return identifier.value.casefold()


def _authority_root() -> Path:
    platform = host_platform.current()
    if _filesystem_kernel() == "nt":
        home = _windows_account_dir() / "ShareCut Studio"
    elif platform.app_container:
        home = Path.home() / "Library" / "Application Support" / "ShareCut Studio"
    else:
        import pwd

        home = Path(pwd.getpwuid(os.geteuid()).pw_dir) / ".podcast_mcp"
    root = home / "workspace-admission-v1"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return root


def _location(path: Path) -> Path:
    try:
        return Path(os.path.normcase(path.resolve()))
    except (OSError, RuntimeError) as exc:
        raise _unavailable() from exc


def _scope(path: Path) -> str:
    return hashlib.sha256(os.fsencode(path)).hexdigest()


# Linux UAPI statx mask (STATX_BTIME), fixed 256-byte result and birth field at 0x50.
_STATX_BTIME = 0x800


@functools.lru_cache(maxsize=1)
def _linux_statx() -> Callable[..., int] | None:
    lookup = getattr(ctypes.CDLL(None, use_errno=True), "statx", None)
    if lookup is None:
        return None
    lookup.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_uint, ctypes.c_void_p)
    lookup.restype = ctypes.c_int
    return cast("Callable[..., int]", lookup)


def _birth_ns(path: Path, info: os.stat_result) -> int | None:
    native_ns = getattr(info, "st_birthtime_ns", None)
    if isinstance(native_ns, int):
        return native_ns
    birth_time = getattr(info, "st_birthtime", None)
    if isinstance(birth_time, float):
        return round(birth_time * 1_000_000_000)
    kernel = _filesystem_kernel()
    if kernel == "nt":
        # Python 3.11 reports the Windows creation time in st_ctime_ns.
        return info.st_ctime_ns
    lookup = _linux_statx() if kernel == "linux" else None
    response = ctypes.create_string_buffer(256)
    if lookup is None or lookup(-100, os.fsencode(path), 0, _STATX_BTIME, response):
        return None
    mask = struct.unpack_from("=I", response, 0)[0]
    if not mask & _STATX_BTIME:
        return None
    seconds, nanos = struct.unpack_from("=qI", response, 0x50)
    return seconds * 1_000_000_000 + nanos


def _directory_identity(path: Path, *, require_birth: bool = False) -> str | None:
    try:
        info = path.stat()
    except FileNotFoundError:
        return None
    if not stat.S_ISDIR(info.st_mode) or not info.st_ino:
        raise _unavailable()
    birth = _birth_ns(path, info)
    if require_birth and birth is None:
        raise _unavailable()
    return f"{info.st_dev}:{info.st_ino}:{birth}"


def _safe_directory_identity(path: Path) -> str | None:
    with suppress(OSError, WorkspaceAuthorityError):
        return _directory_identity(path)
    return None


def _wait_time(deadline: float) -> float:
    return max(0.0, deadline - time.monotonic())


def _gate(root: Path, location: Path, deadline: float) -> FileLock:
    return persistent_file_lock(root / f"{_scope(location)}.gate", timeout=_wait_time(deadline))


def _connect(root: Path, location: Path, deadline: float) -> sqlite3.Connection:
    db = root / f"{_scope(location)}.lease"
    conn = open_lock_sqlite(db, timeout=_wait_time(deadline))
    try:
        if conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'identity'").fetchone() is None:
            conn.execute(
                "CREATE TABLE identity (singleton INTEGER PRIMARY KEY, directory TEXT, "
                "generation TEXT NOT NULL)"
            )
    except BaseException:
        conn.close()
        raise
    return conn


def _read_identity(conn: sqlite3.Connection) -> tuple[str, str] | None:
    row = conn.execute("SELECT directory, generation FROM identity WHERE singleton = 1").fetchone()
    return cast("tuple[str, str] | None", row)


def _set_identity(conn: sqlite3.Connection, directory: str, generation: str) -> None:
    conn.execute(
        "INSERT INTO identity VALUES (1, ?, ?) ON CONFLICT(singleton) DO UPDATE SET "
        "directory = excluded.directory, generation = excluded.generation",
        (directory, generation),
    )


def _clear_identity(conn: sqlite3.Connection) -> None:
    conn.execute("DELETE FROM identity WHERE singleton = 1")
    conn.commit()


def _busy_or_unavailable(exc: sqlite3.Error) -> WorkspaceAuthorityError | WorkspaceBusyError:
    if getattr(exc, "sqlite_errorcode", None) in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
        return WorkspaceBusyError()
    return _unavailable()


@dataclass
class _Lease:
    ref: WorkspaceRef
    connection: sqlite3.Connection
    exclusive: bool = False
    creating: bool = False
    _count: int = 1
    _guard: threading.Lock = field(default_factory=threading.Lock)

    def retain(self) -> None:
        with self._guard:
            if not self._count:
                raise RuntimeError("workspace operation already ended")
            self._count += 1

    def release(self) -> None:
        with self._guard:
            self._count -= 1
            if not self._count:
                self.connection.close()


def _active() -> dict[Path, _Lease]:
    try:
        task = asyncio.current_task()
    except RuntimeError:
        task = None  # No event loop is running in this thread.
    if task is not None:
        # Requests on the same event-loop thread must enter independently.
        if not hasattr(_CURRENT, "leases_by_task"):
            _CURRENT.leases_by_task = weakref.WeakKeyDictionary()
        return cast("dict[Path, _Lease]", _CURRENT.leases_by_task.setdefault(task, {}))
    if not hasattr(_CURRENT, "leases"):
        _CURRENT.leases = {}
    return cast("dict[Path, _Lease]", _CURRENT.leases)


@contextmanager
def _install(lease: _Lease) -> Iterator[WorkspaceRef]:
    leases = _active()
    current = leases.get(lease.ref.path)
    if current is not None and current is not lease:
        raise RuntimeError("workspace operation belongs to a different admitted lifetime")
    leases[lease.ref.path] = lease
    try:
        yield lease.ref
    finally:
        if current is None:
            leases.pop(lease.ref.path)


def _enter_reader(
    conn: sqlite3.Connection, location: Path, expected: WorkspaceRef | None
) -> WorkspaceRef:
    directory = _directory_identity(location)
    if directory is None:
        raise _not_found()
    conn.execute("BEGIN")
    current = _read_identity(conn)
    if expected is not None:
        if current != (directory, expected.generation) or not _entry_exists(expected):
            raise _not_found()
        return expected
    if current is not None and current[0] == directory:
        return WorkspaceRef(location, current[1])
    conn.rollback()
    conn.execute("BEGIN EXCLUSIVE")
    if _directory_identity(location) != directory:
        raise _not_found()
    generation = uuid.uuid4().hex
    _set_identity(conn, directory, generation)
    conn.commit()
    conn.execute("BEGIN")
    if _read_identity(conn) != (directory, generation):
        raise _not_found()
    return WorkspaceRef(location, generation)


def _entry_exists(ref: WorkspaceRef) -> bool:
    return ref.entry is None or (ref.path / ref.entry).is_file()


def _acquire(workspace: WorkspaceRef | Path, deadline: float) -> _Lease:
    expected = workspace if isinstance(workspace, WorkspaceRef) else None
    location = _location(workspace.path if isinstance(workspace, WorkspaceRef) else workspace)
    if expected is not None and location != expected.path:
        raise _not_found()
    active = _active().get(location)
    if active is not None:
        if expected is not None and (
            active.ref != expected or not (active.exclusive or _entry_exists(expected))
        ):
            raise _not_found()
        active.retain()
        return active
    try:
        root = _authority_root()
        with _gate(root, location, deadline):
            conn = _connect(root, location, deadline)
            try:
                return _Lease(_enter_reader(conn, location, expected), conn)
            except BaseException:
                conn.close()
                raise
    except Timeout as exc:
        raise WorkspaceBusyError() from exc
    except sqlite3.Error as exc:
        raise _busy_or_unavailable(exc) from exc
    except CodedFileNotFoundError:
        raise
    except (OSError, KeyError) as exc:
        raise _unavailable() from exc


def _acquire_cancellable(
    workspace: WorkspaceRef | Path, deadline: float, cancel_check: Callable[[], bool]
) -> _Lease:
    while True:
        try:
            return _acquire(workspace, min(deadline, time.monotonic() + 0.1))
        except WorkspaceBusyError:
            if cancel_check():
                raise CancelledProgress("cancelled while waiting for workspace admission") from None
            if _wait_time(deadline) == 0:
                raise


@contextmanager
def operation(
    workspace: WorkspaceRef | Path,
    *,
    timeout: float = _DEFAULT_TIMEOUT,
    cancel_check: Callable[[], bool] | None = None,
) -> Iterator[WorkspaceRef]:
    deadline = time.monotonic() + timeout
    lease = (
        _acquire(workspace, deadline)
        if cancel_check is None
        else _acquire_cancellable(workspace, deadline, cancel_check)
    )
    try:
        if _active().get(lease.ref.path) is lease:
            yield lease.ref
        else:
            with _install(lease) as held:
                yield held
    finally:
        lease.release()


def capture_workspace(workspace: Path) -> WorkspaceRef:
    with operation(workspace) as ref:
        return ref


def project_ref(project: WorkspaceProject) -> WorkspaceRef | Path:
    expected = project.workspace_ref
    location = project.workspace_path()
    if expected is not None and _location(location) != expected.path:
        raise _not_found()
    return expected or location


def retain_operation(workspace: WorkspaceRef | Path) -> Callable[[], None]:
    lease = _acquire(workspace, time.monotonic() + _DEFAULT_TIMEOUT)
    if lease.exclusive:
        lease.release()
        raise RuntimeError("cannot retain exclusive workspace ownership")
    guard = threading.Lock()
    released = False

    def release() -> None:
        nonlocal released
        with guard:
            if released:
                return
            released = True
        lease.release()

    return release


class WorkerLease(Generic[P, T]):
    def __init__(self, lease: _Lease, target: Callable[P, T]) -> None:
        self._lease = lease
        self._target = target
        self._guard = threading.Lock()
        self._pending = True

    def cancel(self) -> None:
        with self._guard:
            if not self._pending:
                return
            self._pending = False
        self._lease.release()

    def run(self, *args: P.args, **kwargs: P.kwargs) -> T:
        with self._guard:
            if not self._pending:
                raise RuntimeError("workspace worker already started or cancelled")
            self._pending = False
        try:
            if _active().get(self._lease.ref.path) is self._lease:
                return self._target(*args, **kwargs)
            with _install(self._lease):
                return self._target(*args, **kwargs)
        finally:
            self._lease.release()


def reserve_worker(workspace: WorkspaceRef | Path, target: Callable[P, T], /) -> WorkerLease[P, T]:
    lease = _acquire(workspace, time.monotonic() + _DEFAULT_TIMEOUT)
    if lease.exclusive:
        lease.release()
        raise RuntimeError("cannot delegate exclusive workspace ownership")
    return WorkerLease(lease, target)


@contextmanager
def lease_worker(
    workspace: WorkspaceRef | Path, target: Callable[P, T], /
) -> Iterator[Callable[P, T]]:
    ticket = reserve_worker(workspace, target)
    try:
        yield ticket.run
    except BaseException:
        ticket.cancel()
        raise


def borrow_workspace_operations(target: Callable[P, T]) -> Callable[P, T]:
    leases = tuple(_active().values())
    if not leases:
        return target

    def run(*args: P.args, **kwargs: P.kwargs) -> T:
        with ExitStack() as stack:
            for lease in leases:
                if _active().get(lease.ref.path) is lease:
                    continue
                lease.retain()
                stack.callback(lease.release)
                stack.enter_context(_install(lease))
            return target(*args, **kwargs)

    return run


def _exclusive_wait(
    step: Callable[[float], T], deadline: float, cancel_check: Callable[[], bool] | None
) -> T:
    while True:
        if cancel_check is not None and cancel_check():
            raise CancelledProgress("cancelled while waiting for exclusive workspace ownership")
        wait = _wait_time(deadline)
        try:
            return step(wait if cancel_check is None else min(wait, 0.1))
        except Timeout:
            if cancel_check is None or _wait_time(deadline) == 0:
                raise
        except sqlite3.OperationalError as exc:
            if (
                cancel_check is None
                or _wait_time(deadline) == 0
                or not isinstance(_busy_or_unavailable(exc), WorkspaceBusyError)
            ):
                raise


def _begin_exclusive(conn: sqlite3.Connection, timeout: float) -> None:
    conn.execute(f"PRAGMA busy_timeout = {int(timeout * 1000)}")
    conn.execute("BEGIN EXCLUSIVE")


@contextmanager
def _exclusive_paths(
    locations: tuple[Path, ...],
    *,
    timeout: float,
    cancel_check: Callable[[], bool] | None = None,
) -> Iterator[dict[Path, sqlite3.Connection]]:
    if _active():
        raise RuntimeError("cannot acquire exclusive workspace ownership from an operation")
    deadline = time.monotonic() + timeout
    with ExitStack() as stack:
        connections = {}
        try:
            root = _authority_root()
            for location in locations:
                lock = _gate(root, location, deadline)
                stack.enter_context(_exclusive_wait(lock.acquire, deadline, cancel_check))
            for location in locations:
                conn = _connect(root, location, deadline)
                stack.callback(conn.close)
                _exclusive_wait(functools.partial(_begin_exclusive, conn), deadline, cancel_check)
                connections[location] = conn
        except Timeout as exc:
            raise WorkspaceBusyError() from exc
        except sqlite3.Error as exc:
            raise _busy_or_unavailable(exc) from exc
        except (OSError, KeyError) as exc:
            raise _unavailable() from exc
        yield connections


def _creation_cleanup_identity(
    path: Path,
    location: Path,
    conn: sqlite3.Connection,
    reservation: WorkspaceRef | None,
    cleanup_on_failure: bool,
) -> str | None:
    if reservation is not None:
        identity = _directory_identity(location)
        if (
            reservation.path != location
            or identity is None
            or _read_identity(conn) != (identity, reservation.generation)
            or any(location.iterdir())
        ):
            raise FileExistsError(f"{path} no longer holds the empty reservation")
        return identity if cleanup_on_failure else None
    if cleanup_on_failure and not location.exists():
        path.mkdir(parents=True)
        return _directory_identity(location)
    return None


@contextmanager
def _created_at(
    path: Path,
    location: Path,
    conn: sqlite3.Connection,
    *,
    reservation: WorkspaceRef | None = None,
    cleanup_on_failure: bool = False,
) -> Iterator[WorkspaceRef]:
    cleanup_identity = _creation_cleanup_identity(
        path, location, conn, reservation, cleanup_on_failure
    )
    ref = WorkspaceRef(location, uuid.uuid4().hex)
    with _install(_Lease(ref, conn, exclusive=True, creating=True)):
        try:
            yield ref
        except BaseException:
            if cleanup_identity is not None:
                with suppress(OSError, WorkspaceAuthorityError):
                    if _directory_identity(location) == cleanup_identity:
                        shutil.rmtree(path, ignore_errors=True)
            raise
        finally:
            identity = _directory_identity(location)
            if identity is not None:
                _set_identity(conn, identity, ref.generation)
                conn.commit()


@contextmanager
def creation(
    path: Path,
    *,
    timeout: float = _DEFAULT_TIMEOUT,
    require_absent: bool = False,
    unoccupied_entries: tuple[str, ...] = (),
    reservation: WorkspaceRef | None = None,
    cleanup_on_failure: bool = False,
) -> Iterator[WorkspaceRef]:
    location = _location(path)
    active = _active().get(location)
    if (
        active is not None
        and active.creating
        and not (
            require_absent or unoccupied_entries or reservation is not None or cleanup_on_failure
        )
    ):
        yield active.ref
        return
    with _exclusive_paths((location,), timeout=timeout) as connections:
        if (require_absent and location.exists()) or any(
            os.path.lexists(location / entry) for entry in unoccupied_entries
        ):
            raise FileExistsError(location)
        with _created_at(
            path,
            location,
            connections[location],
            reservation=reservation,
            cleanup_on_failure=cleanup_on_failure,
        ) as ref:
            yield ref


def reserve_workspace_directory(path: Path, *, timeout: float = _DEFAULT_TIMEOUT) -> WorkspaceRef:
    location = _location(path)
    with _exclusive_paths((location,), timeout=timeout) as connections:
        path.mkdir()
        connection = connections[location]
        identity = _directory_identity(location)
        if identity is None:
            raise _not_found()
        ref = WorkspaceRef(location, uuid.uuid4().hex)
        _set_identity(connection, identity, ref.generation)
        connection.commit()
        return ref


@contextmanager
def copying(
    source: Path,
    destination: Path,
    *,
    timeout: float = _DEFAULT_TIMEOUT,
    reservation: WorkspaceRef | None = None,
) -> Iterator[None]:
    origin, target = _location(source), _location(destination)
    if origin == target:
        raise _unavailable()
    with _exclusive_paths(tuple(sorted((origin, target))), timeout=timeout) as connections:
        source_conn = connections[origin]
        identity = _directory_identity(origin)
        if identity is None:
            raise _not_found()
        if target.exists() and not (target.is_dir() and not any(target.iterdir())):
            raise FileExistsError(f"workspace already exists: {target}")
        current = _read_identity(source_conn)
        generation = (
            current[1] if current is not None and current[0] == identity else uuid.uuid4().hex
        )
        _set_identity(source_conn, identity, generation)
        ref = WorkspaceRef(origin, generation)
        with (
            _install(_Lease(ref, source_conn, exclusive=True)),
            _created_at(
                destination,
                target,
                connections[target],
                reservation=reservation,
                cleanup_on_failure=reservation is not None,
            ),
        ):
            yield
        source_conn.commit()


@dataclass
class RelocationOwnership:
    """Use the original directory under closed gates while completing or rolling back relocation."""

    source_ref: WorkspaceRef
    target_ref: WorkspaceRef
    source_identity: str
    _connections: dict[Path, sqlite3.Connection]
    _owner_operations: dict[Path, _Lease] = field(default_factory=_active)
    _closed: bool = False

    @property
    def is_active(self) -> bool:
        return not self._closed and _active() is self._owner_operations

    def _target_connection(self) -> sqlite3.Connection:
        return self._connections[self.target_ref.path]

    @contextmanager
    def episode_at(self, path: Path) -> Iterator[WorkspaceRef]:
        """Let the owner finish private work without admitting a new operation."""
        if not self.is_active:
            raise RuntimeError("relocation ownership is no longer available to this caller")
        location = _location(path)
        if (
            location not in self._connections
            or _directory_identity(location, require_birth=True) != self.source_identity
        ):
            raise _not_found()
        ref = self.source_ref if location == self.source_ref.path else self.target_ref
        if not _entry_exists(ref):
            raise _not_found()
        with _install(_Lease(ref, self._connections[location], exclusive=True)):
            yield ref

    def _finish(self) -> None:
        self._closed = True
        if _safe_directory_identity(self.source_ref.path) != self.source_identity:
            _clear_identity(self._connections[self.source_ref.path])
        target = self._connections[self.target_ref.path]
        target_id = _safe_directory_identity(self.target_ref.path)
        if target_id == self.source_identity:
            _set_identity(target, self.source_identity, self.target_ref.generation)
            target.commit()
        elif (stored := _read_identity(target)) is not None and (
            target_id is None or stored[0] != target_id
        ):
            _clear_identity(target)


@contextmanager
def exclusive_relocation(
    source: WorkspaceRef,
    destination: Path,
    *,
    timeout: float = _DEFAULT_TIMEOUT,
    cancel_check: Callable[[], bool] | None = None,
) -> Iterator[RelocationOwnership]:
    windows = _filesystem_kernel() == "nt"
    if windows and destination.drive.startswith("\\\\"):
        raise _unavailable()
    target = _location(destination)
    if source.path == target:
        raise _unavailable()
    if windows and (_windows_local_ntfs(source.path) != _windows_local_ntfs(target)):
        raise WorkspaceCrossVolumeError()
    with _exclusive_paths(
        tuple(sorted((source.path, target))), timeout=timeout, cancel_check=cancel_check
    ) as connections:
        directory = _directory_identity(source.path, require_birth=True)
        if (
            _location(source.path) != source.path
            or directory is None
            or _read_identity(connections[source.path]) != (directory, source.generation)
            or not _entry_exists(source)
        ):
            raise _not_found()
        target_ref = WorkspaceRef(target, uuid.uuid4().hex, source.entry)
        ownership = RelocationOwnership(source, target_ref, directory, connections)
        try:
            yield ownership
        finally:
            ownership._finish()

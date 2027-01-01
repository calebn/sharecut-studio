"""Audited subprocess helpers for FFmpeg/CLI wrappers.

Call sites must pass argv as a sequence (never a shell string). `shell=True`
is rejected. This concentrates Bandit B603/B404/B607 review on one module.

``detached_children()`` starts every child spawned through ``run`` / ``popen`` (on any
thread) in its own session, so a terminal Ctrl+C reaches only this process and the work
stops through its ``cancel_check`` instead of each child dying on its own (#1164).
``kill_detached_children()`` kills those children's process groups, so leaving early
never orphans one.

In the default dispatch, an exact in-process sentinel as argv[0] never reaches ``Popen``. On a
``media_tools == "in_process"`` row with a backend installed by ``using_in_process_backend`` it
runs on an ``InProcessChild``, anywhere else it raises ``SpawnUnavailableError``. ``in-process:whisper-cli``
is served the same way from its own slot, ``using_in_process_whisper_backend``.

The default spawn dispatch checks sentinels before applying desktop process policy.
In-process children ignore ``cwd``, ``env`` and ``start_new_session``, and never enter the
detached registry. A runner installed with ``using_runner`` replaces this dispatch,
including the sentinel check. The runner owns host admission, niceness, and child
cleanup.

This module also owns the ``subprocess`` error types; see docs/contributing.md.
"""

from __future__ import annotations

import ctypes
import errno
import io
import os
import shutil
import signal
import subprocess  # nosec B404
import threading
import weakref
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Protocol, cast, runtime_checkable

from podcast_mcp import settings
from podcast_mcp.util import host_platform
from podcast_mcp.util.process_in_process import (
    TEXT_ENCODING,
    TEXT_ERRORS,
    _InProcessChild,
)
from podcast_mcp.util.process_in_process import (
    InProcessBackend as InProcessBackend,
)
from podcast_mcp.util.process_in_process import (
    Streams as Streams,
)
from podcast_mcp.util.process_in_process import (
    _CallerStdin as _CallerStdin,
)

DEVNULL = subprocess.DEVNULL
PIPE = subprocess.PIPE
STDOUT = subprocess.STDOUT
CalledProcessError = subprocess.CalledProcessError
CompletedProcess = subprocess.CompletedProcess
SubprocessError = subprocess.SubprocessError
TimeoutExpired = subprocess.TimeoutExpired
Popen = subprocess.Popen

IN_PROCESS_FFMPEG = "in-process:ffmpeg"
IN_PROCESS_FFPROBE = "in-process:ffprobe"
IN_PROCESS_WHISPER = "in-process:whisper-cli"
_IN_PROCESS_MEDIA_TOOLS = frozenset({IN_PROCESS_FFMPEG, IN_PROCESS_FFPROBE})
_IN_PROCESS_TOOLS = _IN_PROCESS_MEDIA_TOOLS | {IN_PROCESS_WHISPER}
_KILL_GRACE_SEC = 5.0

# Niceness for children started in this context (and in pool threads that copy it).
_niceness: ContextVar[int] = ContextVar("process_niceness", default=0)

_runner_lock = threading.Lock()
_detach_lock = threading.RLock()
_detach_depth = 0
_detached: weakref.WeakSet[subprocess.Popen[Any]] = weakref.WeakSet()
_owner: ContextVar[ChildProcesses | None] = ContextVar("child_process_owner", default=None)


_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_ERROR_INVALID_PARAMETER = 87
_STILL_ACTIVE = 259
_MAX_WINDOWS_PID = 0xFFFFFFFF


def _kernel32() -> tuple[Any, Callable[[], int]] | None:
    win_dll = getattr(ctypes, "WinDLL", None)
    get_last_error = getattr(ctypes, "get_last_error", None)
    if win_dll is None or not callable(get_last_error):
        return None
    try:
        kernel32 = win_dll("kernel32", use_last_error=True)
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel32.GetExitCodeProcess.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        return kernel32, cast(Callable[[], int], get_last_error)
    except (AttributeError, ImportError, OSError):
        return None


def _windows_pid_alive(pid: int, kernel32: Any, last_error: Callable[[], int]) -> bool:
    """False only when Windows says ``pid`` is no process or has exited; never signals it."""
    try:
        handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return last_error() != _ERROR_INVALID_PARAMETER
        try:
            code = ctypes.c_uint32()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == _STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    except (ctypes.ArgumentError, OSError):
        return True


def pid_is_alive(pid: int) -> bool:
    """Return False only when a positive PID is certainly gone."""
    if pid <= 0:
        return True
    if host_platform.current().is_nt:
        if pid > _MAX_WINDOWS_PID:
            return True
        probe = _kernel32()
        if probe is None:
            return True
        return _windows_pid_alive(pid, *probe)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except (OSError, OverflowError):
        return True
    return True


@contextmanager
def low_priority(niceness: int = 10) -> Iterator[None]:
    """Start children at a lower CPU priority while inside this block (background work).

    Per context, not process-wide: a user's own render started meanwhile keeps its priority.
    No effect where there is no ``nice`` (Windows).
    """
    token = _niceness.set(niceness)
    try:
        yield
    finally:
        _niceness.reset(token)


def current_niceness() -> int:
    """The niceness :func:`low_priority` set in this context (0 outside it)."""
    return _niceness.get()


@contextmanager
def detached_children() -> Iterator[None]:
    """Start children in their own session (process group) while inside this block.

    Process-wide, so pool worker threads spawn detached children too. A detached child
    gets stdin from ``/dev/null``: it must not read or reconfigure the terminal it left.
    """
    global _detach_depth
    with _detach_lock:
        _detach_depth += 1
    try:
        yield
    finally:
        with _detach_lock:
            _detach_depth -= 1


def kill_detached_children() -> None:
    """SIGKILL the process group of every detached child that is still running.

    Safe from a signal handler on the main thread (the lock is re-entrant).
    """
    with _detach_lock:
        procs = list(_detached)
    for proc in procs:
        _kill_unless_reaped(proc)


class ChildProcesses:
    """Programs started by one owner, including workers that copy its context."""

    def __init__(self) -> None:
        self._children: weakref.WeakKeyDictionary[subprocess.Popen[Any], bool] = (
            weakref.WeakKeyDictionary()
        )
        self._closed = False

    @staticmethod
    def current() -> ChildProcesses | None:
        return _owner.get()

    @contextmanager
    def track(self) -> Iterator[None]:
        token = _owner.set(self)
        try:
            yield
        finally:
            _owner.reset(token)

    def close(self) -> None:
        with _detach_lock:
            self._closed = True
            procs = list(self._children.items())
        for proc, own_group in procs:
            _kill_unless_reaped(proc, own_group=own_group)


def kill_child(proc: Child | subprocess.Popen[Any]) -> None:
    """Kill ``proc`` and everything it started: its process group, or its tree on Windows.

    For a child the caller owns (a download child it polls). A child already reaped is left
    alone; one without a pid (a ``using_runner`` child) is killed through itself.
    """
    if proc.pid is None:
        proc.kill()
        return
    _kill_unless_reaped(cast("subprocess.Popen[Any]", proc))


def _taskkill_tree(pid: int) -> bool:
    """End ``pid`` and its descendants (Windows has no process groups to signal).

    False when ``taskkill`` could not run or failed, so the caller kills the root alone.
    """
    root = settings.environ().get("SYSTEMROOT", r"C:\Windows")
    taskkill = str(Path(root) / "System32" / "taskkill.exe")
    try:
        done = subprocess.run(  # nosec B603
            [taskkill, "/PID", str(pid), "/T", "/F"],
            stdin=DEVNULL,
            stdout=DEVNULL,
            stderr=DEVNULL,
            check=False,
            timeout=_KILL_GRACE_SEC,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0


def _kill_unless_reaped(proc: subprocess.Popen[Any], *, own_group: bool = True) -> None:
    """Kill ``proc``'s group only while its pid still names it.

    Popen reaps a child and sets ``returncode`` under its own reap lock, so holding that lock
    makes the check and the kill one step: a reaped pid the OS hands to another process is
    never signalled. When a waiter holds it (a blocking ``wait`` on another thread, or the
    main thread this handler interrupted), the child is not reaped yet, so the kill is safe
    apart from the waiter's few instructions between ``waitpid`` and setting ``returncode``.
    """
    reap_lock = getattr(proc, "_waitpid_lock", None) or threading.Lock()  # POSIX CPython only
    held = reap_lock.acquire(blocking=False)
    try:
        if proc.returncode is not None:
            return
        if own_group and hasattr(os, "killpg"):
            os.killpg(proc.pid, signal.SIGKILL)
        elif host_platform.current().is_nt:
            if not _taskkill_tree(proc.pid):
                proc.kill()
        else:
            proc.kill()
    except (OSError, subprocess.TimeoutExpired):
        return
    finally:
        if held:
            reap_lock.release()


def is_in_process_media_tool(command: str) -> bool:
    """Identify a bundled FFmpeg or FFprobe command without resolving a filesystem path."""
    return command in _IN_PROCESS_MEDIA_TOOLS


def _check_argv(argv: Sequence[str | bytes | Path]) -> list[str]:
    """Normalize argv before dispatch, including subclasses returned by ``str()``."""
    if not isinstance(argv, (list, tuple)):
        raise TypeError("argv must be a list or tuple (no shell strings)")
    if not argv:
        raise ValueError("argv must not be empty")
    return [str.__str__(str(a)) for a in argv]


def _with_niceness(cmd: list[str]) -> list[str]:
    """``cmd`` under ``nice`` when this context asked for a lower priority.

    ``nice`` lowers the priority before the program starts, so every thread it creates
    inherits it (``setpriority`` on the pid afterwards only reaches the main thread).
    Relative, so a child never runs above the server's own niceness.
    """
    niceness = _niceness.get()
    nice = shutil.which("nice") if niceness and host_platform.current().is_posix else None
    return [nice, "-n", str(niceness), *cmd] if nice else cmd


@runtime_checkable
class Child(Protocol):
    """What ``run`` and ``popen`` need of a started program; ``subprocess.Popen`` is one."""

    stdin: Any
    stdout: Any
    stderr: Any
    returncode: int | None
    pid: int | None

    def poll(self) -> int | None: ...

    def wait(self, timeout: float | None = None) -> int: ...

    def communicate(self, input: Any = None, timeout: float | None = None) -> tuple[Any, Any]: ...

    def kill(self) -> None: ...

    def __enter__(self) -> Any: ...

    def __exit__(self, *exc: Any) -> Any: ...


class Runner(Protocol):
    """A replacement for the module's ``_spawn``: starts ``cmd`` and returns its :class:`Child`."""

    def __call__(
        self,
        cmd: list[str],
        *,
        stdin: Any = None,
        stdout: Any = None,
        stderr: Any = None,
        text: bool | None = None,
        cwd: str | Path | None = None,
        env: Mapping[str, str] | None = None,
        start_new_session: bool = False,
    ) -> Child: ...


class SpawnUnavailableError(OSError):
    """This host cannot start other programs (``ENOSYS``).

    Callers that already catch ``OSError`` report it.
    """


SPAWN_ERRORS = (CalledProcessError, SpawnUnavailableError)


_in_process_backend: InProcessBackend | None = None
_in_process_whisper_backend: InProcessBackend | None = None


@contextmanager
def using_in_process_backend(backend: InProcessBackend) -> Iterator[None]:
    """Serve in-process tool argv from ``backend`` while inside this block.

    Process-wide. Raises ``RuntimeError`` when one is already installed.
    """
    global _in_process_backend
    with _runner_lock:
        if _in_process_backend is not None:
            raise RuntimeError("an in-process backend is already installed")
        _in_process_backend = backend
    try:
        yield
    finally:
        with _runner_lock:
            _in_process_backend = None


def in_process_backend_installed() -> bool:
    """Whether an in-process backend is installed right now."""
    with _runner_lock:
        return _in_process_backend is not None


@contextmanager
def using_in_process_whisper_backend(backend: InProcessBackend) -> Iterator[None]:
    """Serve ``IN_PROCESS_WHISPER`` argv from ``backend`` while inside this block.

    Process-wide, separate from ``using_in_process_backend``. Raises ``RuntimeError`` when one
    is already installed.
    """
    global _in_process_whisper_backend
    with _runner_lock:
        if _in_process_whisper_backend is not None:
            raise RuntimeError("an in-process whisper backend is already installed")
        _in_process_whisper_backend = backend
    try:
        yield
    finally:
        with _runner_lock:
            _in_process_whisper_backend = None


def in_process_whisper_backend_installed() -> bool:
    """Whether an in-process whisper backend is installed right now."""
    with _runner_lock:
        return _in_process_whisper_backend is not None


def _current_kill_grace_sec() -> float:
    """Read the module's current kill grace period (supports test monkeypatching)."""
    return _KILL_GRACE_SEC


def _open_file_io(fd: int, mode: str) -> io.RawIOBase:
    """Open ``fd`` through ``process.io.FileIO`` so test patches on ``process.io`` apply."""
    return io.FileIO(fd, mode)


class InProcessChild(_InProcessChild):
    """A :class:`Child` whose program is ``backend.run`` on a daemon thread."""

    _DEVNULL = DEVNULL
    _PIPE = PIPE
    _STDOUT = STDOUT
    _TIMEOUT_EXPIRED = TimeoutExpired
    _get_kill_grace_sec = staticmethod(_current_kill_grace_sec)
    _open_file_io = staticmethod(_open_file_io)


def _group_flags(new_group: bool) -> dict[str, Any]:
    """Windows has no sessions: a detached child gets its own console process group instead,
    so a console Ctrl+C reaches only this process."""
    if new_group and host_platform.current().is_nt:
        return {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200)}
    return {}


def _text_options(text: bool | None) -> dict[str, Any]:
    return {"encoding": TEXT_ENCODING, "errors": TEXT_ERRORS} if text else {}


def _fd_flags(pass_fds: Sequence[int]) -> dict[str, Any]:
    return {"pass_fds": tuple(pass_fds)} if pass_fds else {}


def _desktop_spawn_impl(
    cmd: list[str],
    *,
    stdin: Any = None,
    stdout: Any = None,
    stderr: Any = None,
    text: bool | None = None,
    cwd: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    start_new_session: bool = False,
    pass_fds: Sequence[int] = (),
) -> Child:
    if cmd[0] in _IN_PROCESS_TOOLS:
        backend = (
            _in_process_whisper_backend if cmd[0] == IN_PROCESS_WHISPER else _in_process_backend
        )
        if host_platform.current().media_tools != "in_process" or backend is None:
            raise SpawnUnavailableError(errno.ENOSYS, "In-process media tools are not available.")
        return InProcessChild(cmd, backend, stdin=stdin, stdout=stdout, stderr=stderr, text=text)
    if not host_platform.current().can_spawn_processes:
        raise SpawnUnavailableError(errno.ENOSYS, "This device can't start other programs.")
    cmd = _with_niceness(cmd)

    def popen_(*, detach: bool) -> subprocess.Popen[Any]:
        owner = _owner.get()
        if owner is None:
            return launch(detach=detach)
        with _detach_lock:
            if owner._closed:
                raise SpawnUnavailableError(errno.ECANCELED, "The job is shutting down.")
            proc = launch(detach=detach)
            owner._children[proc] = detach or start_new_session
            return proc

    def launch(*, detach: bool) -> subprocess.Popen[Any]:
        return subprocess.Popen(  # nosec B603
            cmd,
            stdin=DEVNULL if detach and stdin is None else stdin,
            stdout=stdout,
            stderr=stderr,
            text=text,
            cwd=cwd,
            env=env,
            start_new_session=start_new_session or detach,
            shell=False,
            **_group_flags(start_new_session or detach),
            **_text_options(text),
            **_fd_flags(pass_fds),
        )

    if not _detach_depth:
        return cast(Child, popen_(detach=False))
    # Spawn and register under the lock so a concurrent kill never misses this child.
    with _detach_lock:
        detach = _detach_depth > 0
        proc = popen_(detach=detach)
        if detach:
            _detached.add(proc)
    return cast(Child, proc)


def _spawn(
    cmd: list[str],
    *,
    stdin: Any = None,
    stdout: Any = None,
    stderr: Any = None,
    text: bool | None = None,
    cwd: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    start_new_session: bool = False,
) -> Child:
    return _desktop_spawn_impl(
        cmd,
        stdin=stdin,
        stdout=stdout,
        stderr=stderr,
        text=text,
        cwd=cwd,
        env=env,
        start_new_session=start_new_session,
    )


_DESKTOP_SPAWN: Runner = _spawn


def supports_pass_fds() -> bool:
    """Return True when desktop child spawn supports passing extra POSIX file descriptors."""
    return (
        host_platform.current().is_posix
        and host_platform.current().can_spawn_processes
        and host_platform.current().media_tools != "in_process"
        and _spawn is _DESKTOP_SPAWN
    )


@contextmanager
def using_runner(runner: Runner) -> Iterator[None]:
    """Make ``run`` and ``popen`` start children through ``runner`` while inside this block.

    Process-wide, so worker threads see it too; for host startup and serial tests, not for
    swapping while other threads are spawning. Raises ``RuntimeError`` when a runner is
    already installed, and restores the desktop spawn on exit.

    The installer owns what ``_spawn`` does on desktop: the ``can_spawn_processes`` gate,
    niceness and the ``detached_children`` registry do not apply to a runner's children, and
    ``kill_detached_children`` does not see them.
    """
    global _spawn
    with _runner_lock:
        if _spawn is not _DESKTOP_SPAWN:
            raise RuntimeError("a runner is already installed")
        _spawn = runner
    try:
        yield
    finally:
        with _runner_lock:
            _spawn = _DESKTOP_SPAWN


def run(
    argv: Sequence[str | bytes | Path],
    *,
    check: bool = False,
    capture_output: bool = False,
    text: bool | None = None,
    input: str | bytes | None = None,
    cwd: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    timeout: float | None = None,
    stdout: Any = None,
    stderr: Any = None,
    start_new_session: bool = False,
) -> subprocess.CompletedProcess[Any]:
    """Run argv with subprocess-compatible options.

    ``check`` controls nonzero-exit exceptions, ``capture_output`` pipes both
    streams, and ``text`` chooses decoded text rather than bytes. These booleans
    deliberately match :func:`subprocess.run` at existing call sites. Like it, a
    timeout or any exception while waiting kills the child.
    """
    cmd = _check_argv(argv)
    if capture_output:
        if stdout is not None or stderr is not None:
            raise ValueError("stdout and stderr arguments may not be used with capture_output.")
        stdout = stderr = PIPE
    with _spawn(
        cmd,
        stdin=PIPE if input is not None else None,
        stdout=stdout,
        stderr=stderr,
        text=text,
        cwd=cwd,
        env=env,
        start_new_session=start_new_session,
    ) as proc:
        try:
            out, err = proc.communicate(input, timeout=timeout)
        except TimeoutExpired:
            proc.kill()
            proc.wait()
            raise
        except BaseException:
            proc.kill()
            raise
        rc = proc.wait()
        if check and rc:
            raise CalledProcessError(rc, cmd, output=out, stderr=err)
    return CompletedProcess(cmd, rc, out, err)


def popen(
    argv: Sequence[str | bytes | Path],
    *,
    stdin: Any = None,
    stdout: Any = None,
    stderr: Any = None,
    cwd: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    start_new_session: bool = False,
) -> Child | subprocess.Popen[Any]:
    return _spawn(
        _check_argv(argv),
        stdin=stdin,
        stdout=stdout,
        stderr=stderr,
        cwd=cwd,
        env=env,
        start_new_session=start_new_session,
    )


def popen_with_pass_fds(
    argv: Sequence[str | bytes | Path],
    *,
    pass_fds: Sequence[int],
    stdin: Any = None,
    stdout: Any = None,
    stderr: Any = None,
    cwd: str | Path | None = None,
    env: Mapping[str, str] | None = None,
    start_new_session: bool = False,
) -> Child:
    """Spawn desktop child forwarding extra POSIX file descriptors."""
    if not supports_pass_fds():
        raise SpawnUnavailableError(errno.ENOSYS, "Cannot pass file descriptors to child process.")
    return _desktop_spawn_impl(
        _check_argv(argv),
        stdin=stdin,
        stdout=stdout,
        stderr=stderr,
        cwd=cwd,
        env=env,
        start_new_session=start_new_session,
        pass_fds=pass_fds,
    )

"""In-process child and stream adapters for :mod:`podcast_mcp.util.process`.

Kept separate from ``process.py`` so the in-process backend seam stays modular without
importing ``subprocess`` or creating an import cycle back to ``podcast_mcp.util.process``.
"""

from __future__ import annotations

import contextlib
import errno
import io
import logging
import os
import threading
import time
from typing import Any, BinaryIO, ClassVar, NamedTuple, Protocol, Self, cast

_log = logging.getLogger("podcast_mcp.util.process")

_PIPES_OUT = ("stdout", "stderr")


#: FFmpeg, ffprobe and whisper-cli write UTF-8 on every system; Windows would read cp1252.
TEXT_ENCODING = "utf-8"
#: A file's own tags can hold bytes in any encoding.
TEXT_ERRORS = "replace"


class Streams(NamedTuple):
    """The backend's ends of the three streams; ``None`` is /dev/null."""

    stdin: BinaryIO | None
    stdout: BinaryIO | None
    stderr: BinaryIO | None


class InProcessBackend(Protocol):
    """Runs one ffmpeg, ffprobe or whisper-cli argv inside this process (a Kit adapter, or a test fake)."""

    def run(self, argv: list[str], streams: Streams, cancel: threading.Event) -> int:
        """Read stdin to EOF, write stdout and stderr, return the exit code.

        Must return soon after ``cancel`` is set; ``cancel`` may be set more than once.
        """
        ...


class _CallerStdin(io.BufferedWriter):
    """The caller's write end of an in-process stdin pipe; ``broken`` makes a write raise EPIPE.

    The descriptor number is freed exactly once, and never while a ``write`` or ``flush`` on it is
    in flight. ``_gate`` is a short lock held only for counter updates, a ``dup2`` and an
    ``open``, never across a write, a flush or the buffer lock. A call registers in ``_in_flight``
    under the gate before it touches the descriptor and deregisters after. ``close`` sets
    ``_closing`` under the gate; a call that starts after that raises ``ValueError`` (or
    ``BrokenPipeError`` when ``broken`` was set first, as the abandon path does). If calls are
    still in flight, ``close`` points the descriptor at /dev/null (the number stays valid and owned)
    and returns without waiting; whoever drops ``_in_flight`` to zero after ``_closing`` is set
    (the last call, or ``close`` itself when none is in flight) frees the descriptor, outside the
    gate. A write blocked on a full pipe is not interrupted: it stays blocked until the reader
    reads or the other ends close, and it then finishes on the original pipe or on /dev/null.
    """

    broken = False
    _closing = False
    _freed = False
    _in_flight = 0

    def __init__(self, raw: io.RawIOBase) -> None:
        super().__init__(raw)
        self._gate = threading.Lock()

    @property
    def closed(self) -> bool:
        return self._closing or super().closed

    def _enter(self) -> None:
        with self._gate:
            if self._closing:
                raise ValueError("I/O operation on closed file")
            self._in_flight += 1

    def _leave(self) -> None:
        with self._gate:
            self._in_flight -= 1
            last = self._closing and self._in_flight == 0 and not self._freed
            self._freed = self._freed or last
        if last:
            with contextlib.suppress(OSError):
                self.raw.close()

    def release(self, null_fd: int) -> None:
        """Point this descriptor at ``null_fd`` unless the writer is closing or closed.

        The check and the ``dup2`` run under ``_gate``, and the descriptor is freed only after
        ``_closing`` is set under it, so the number cannot be freed or reused in between. The gate
        is never held across a write or flush, so a blocked writer cannot make this wait.
        """
        with self._gate:
            if self._closing:
                return
            with contextlib.suppress(OSError, ValueError):
                os.dup2(null_fd, self.fileno())

    def close(self) -> None:
        """Flush if possible, then close; the descriptor is freed once no call is in flight.

        The flush runs with no lock of ours held (it may block on a full pipe, as a close of any
        buffered pipe writer does). Closing again is a no-op.
        """
        with contextlib.suppress(OSError, ValueError):
            self.flush()
        try:
            null_fd = os.open(os.devnull, os.O_RDWR)
        except OSError:
            null_fd = -1
        try:
            with self._gate:
                if self._closing:
                    return
                self._closing = True
                busy = self._in_flight > 0
                if busy:
                    if null_fd >= 0:
                        with contextlib.suppress(OSError, ValueError):
                            os.dup2(null_fd, self.fileno())
                else:
                    self._freed = True
        finally:
            if null_fd >= 0:
                os.close(null_fd)
        if not busy:
            with contextlib.suppress(OSError):
                self.raw.close()
            with contextlib.suppress(OSError, ValueError):
                super().close()

    def write(self, buffer: Any, /) -> int:
        if self.broken:
            raise BrokenPipeError(errno.EPIPE, os.strerror(errno.EPIPE))
        self._enter()
        try:
            return super().write(buffer)
        finally:
            self._leave()

    def flush(self) -> None:
        self._enter()
        try:
            super().flush()
        finally:
            self._leave()


class _KillGraceGetter(Protocol):
    """Return the active kill grace window in seconds."""

    def __call__(self) -> float: ...


class _FileIOOpener(Protocol):
    """Open a raw binary file wrapper around an OS file descriptor."""

    def __call__(self, fd: int, mode: str) -> io.RawIOBase: ...


class _InProcessChild:
    """A :class:`Child` whose program is ``backend.run`` on a daemon thread.

    A PIPE stream is an ``os.pipe`` pair, a file object is handed to the backend as is, and
    DEVNULL or ``None`` give the backend ``None`` and ``stderr=STDOUT`` passes the same object
    for both outputs. A caller file object need not provide a native descriptor. ``pid`` is
    ``None``. A ``kill`` that the backend ignores for five seconds ends the child with ``-9``
    and abandons its thread so the caller can finish waiting. At the abandon it releases the caller's write end of a stdin
    pipe (a backend blocked reading it sees EOF; a later write raises ``BrokenPipeError``) and
    detaches the backend's own pipe ends. The caller's stdout and stderr read ends stay open: a
    reader sees EOF after the abandon only if the backend has closed its own stream ends on
    cancel (the native ABI requires that); a backend that keeps them delays EOF until it
    returns. A backend that returns a non-int has failed with code ``1``.
    A ``kill`` before the backend finishes always reports ``-9``, whatever the backend returns,
    as a SIGKILLed ``Popen`` does; one after completion changes nothing. A ``None`` stream is
    ``/dev/null`` here, never inherited from the parent as ``Popen`` would.
    """

    pid: int | None = None
    _DEVNULL: ClassVar[int]
    _PIPE: ClassVar[int]
    _STDOUT: ClassVar[int]
    _TIMEOUT_EXPIRED: ClassVar[type[Exception]]
    _get_kill_grace_sec: ClassVar[_KillGraceGetter]
    _open_file_io: ClassVar[_FileIOOpener]

    def __init__(
        self,
        argv: list[str],
        backend: InProcessBackend,
        *,
        stdin: Any = None,
        stdout: Any = None,
        stderr: Any = None,
        text: bool | None = None,
    ) -> None:
        self.args = argv
        self.returncode: int | None = None
        self.stdin: Any = None
        self.stdout: Any = None
        self.stderr: Any = None
        self._text = bool(text)
        self._cancel = threading.Event()
        self._done = threading.Event()
        self._lock = threading.Lock()
        self._grace: threading.Timer | None = None
        self._owned: list[BinaryIO] = []
        self._owned_fds: list[int] = []
        self._fd_lock = threading.Lock()
        self._fds_closed = False
        self._null_fd: int | None = None
        try:
            if self._PIPE in (stdin, stdout, stderr):
                self._null_fd = os.open(os.devnull, os.O_RDWR)
            stdin_end = self._end("stdin", stdin)
            stdout_end = self._end("stdout", stdout)
            stderr_end = stdout_end if stderr == self._STDOUT else self._end("stderr", stderr)
            ends = Streams(stdin_end, stdout_end, stderr_end)
            self._thread = threading.Thread(
                target=self._main, args=(backend, ends), daemon=True, name="in-process-child"
            )
            self._thread.start()
        except BaseException:
            self._close_owned()
            raise

    def _end(self, name: str, spec: Any) -> Any:
        if spec is None or spec == self._DEVNULL:
            return None
        if spec != self._PIPE:
            return spec
        read_fd, write_fd = os.pipe()
        reading = name == "stdin"
        if reading:
            ours: Any = _CallerStdin(self._open_file_io(write_fd, "wb"))
        else:
            ours = os.fdopen(read_fd, "rb")
        their_fd = read_fd if reading else write_fd
        theirs = os.fdopen(their_fd, "rb" if reading else "wb", closefd=False)
        setattr(self, name, ours)
        self._owned.append(theirs)
        self._owned_fds.append(their_fd)
        return theirs

    def _close_owned(self) -> None:
        for end in self._owned:
            with contextlib.suppress(OSError):
                end.close()
        with self._fd_lock:
            fds, self._owned_fds = ([] if self._fds_closed else self._owned_fds), []
            if not self._fds_closed and self._null_fd is not None:
                fds.append(self._null_fd)
            self._fds_closed = True
        for fd in fds:
            with contextlib.suppress(OSError):
                os.close(fd)

    def _detach_owned(self) -> None:
        """Point the backend's pipe ends at /dev/null without closing their file objects.

        Closing a buffered end that a stuck backend is blocked in waits on its lock. The pipe
        ends are released at once (the caller's reads see EOF once the backend has closed its own
        ends too); the descriptor numbers stay valid until the backend returns, so a late write
        cannot land on a reused descriptor.
        """
        with self._fd_lock:
            if self._fds_closed or self._null_fd is None:
                return
            for fd in self._owned_fds:
                os.dup2(self._null_fd, fd)

    def _release_caller_stdin(self) -> None:
        """Release the caller's write end of stdin so a read blocked on it in the backend sees EOF.

        /dev/null replaces the pipe on the same descriptor number, which the writer still owns
        and frees once. The writer never frees the number while a write or flush on it is in
        flight (see ``_CallerStdin``), so neither a concurrent write nor a concurrent close can
        reach a reused descriptor, and this never waits on a blocked writer. Later writes raise
        ``BrokenPipeError``.
        """
        stdin = self.stdin
        if not isinstance(stdin, _CallerStdin):
            return
        stdin.broken = True
        with self._fd_lock:
            if self._fds_closed or self._null_fd is None:
                return
            stdin.release(self._null_fd)

    def _finish(self, code: int) -> None:
        with self._lock:
            if self.returncode is None:
                self.returncode = code
        self._close_owned()
        self._done.set()
        if self._grace is not None:
            self._grace.cancel()

    def _main(self, backend: InProcessBackend, ends: Streams) -> None:
        try:
            code = backend.run(self.args, ends, self._cancel)
        except BaseException:
            _log.exception("in-process backend failed: %s", self.args[0])
            code = 1
        if not isinstance(code, int) or isinstance(code, bool):
            _log.error(
                "in-process backend returned a value that is not an int: %.80s", self.args[0]
            )
            code = 1
        if self._cancel.is_set():
            code = -9
        self._finish(code)

    def poll(self) -> int | None:
        return self.returncode

    def wait(self, timeout: float | None = None) -> int:
        if not self._done.wait(timeout):
            raise self._TIMEOUT_EXPIRED(self.args, timeout or 0.0)
        return cast(int, self.returncode)

    def kill(self) -> None:
        if self._done.is_set() or self._cancel.is_set():
            return
        self._cancel.set()
        self._grace = threading.Timer(self._get_kill_grace_sec(), self._abandon)
        self._grace.daemon = True
        try:
            self._grace.start()
        except RuntimeError:
            self._grace = None
            self._abandon()

    def _abandon(self) -> None:
        if not self._done.is_set():
            _log.error("in-process backend ignored kill: %s", self.args[0])
            with self._lock:
                if self.returncode is None:
                    self.returncode = -9
            self._detach_owned()
            self._release_caller_stdin()
            self._done.set()

    def communicate(self, input: Any = None, timeout: float | None = None) -> tuple[Any, Any]:
        deadline = None if timeout is None else time.monotonic() + timeout
        results: dict[str, Any] = {}

        def feed() -> None:
            data = input.encode(TEXT_ENCODING) if isinstance(input, str) else input
            with contextlib.suppress(OSError, ValueError):
                if data:
                    self.stdin.write(data)
            with contextlib.suppress(OSError, ValueError):
                self.stdin.close()

        def drain(name: str) -> None:
            results[name] = getattr(self, name).read()

        jobs = [
            threading.Thread(target=drain, args=(n,), daemon=True)
            for n in _PIPES_OUT
            if getattr(self, n)
        ]
        if self.stdin is not None:
            jobs.append(threading.Thread(target=feed, daemon=True))
        for job in jobs:
            job.start()
        for job in jobs:
            job.join(None if deadline is None else max(0.0, deadline - time.monotonic()))
            if job.is_alive():
                raise self._TIMEOUT_EXPIRED(self.args, timeout or 0.0)
        self.wait(None if deadline is None else max(0.0, deadline - time.monotonic()))
        out, err = results.get("stdout"), results.get("stderr")
        for name in _PIPES_OUT:
            if getattr(self, name) is not None:
                getattr(self, name).close()
        if self._text:
            out = out.decode(TEXT_ENCODING, TEXT_ERRORS) if out is not None else None
            err = err.decode(TEXT_ENCODING, TEXT_ERRORS) if err is not None else None
        return out, err

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: Any) -> None:
        for end in (self.stdin, self.stdout, self.stderr):
            if end is not None:
                with contextlib.suppress(OSError):
                    end.close()
        if self.returncode is None:
            self.kill()
        self.wait()

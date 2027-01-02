"""Serve ShareCut Studio from inside a host process (the iOS app's embedded interpreter).

The in-process twin of ``gui/serve.py``: the same ``create_app`` and uvicorn wiring
(``bind.build_gui_server``), without argv or a listen file. The host calls ``start()``
and navigates its web view to the returned port.

The engine starts once per process. The app is built once, because ``create_app`` resets the
shared job manager, and it is served once, because serving the same app a second time reruns its
lifespan, which stops the job leases and file watchers. So ``stop()`` is final: a later
``start()`` is refused and the host reopens the app. The port is bound once and held until
then, so a retry after a failed start (the app never served) gets the same port.

A host whose loopback is not trusted gets a single-use exchange code with the port: its web
view's first navigation is ``/api/session/exchange?code=...``, which opens the owner session
(``gui/host_session.py``). Every ``start()`` mints a fresh code; a trusted host has none.

The state is ``Idle``, ``Serving(port)``, ``Failed(reason)`` (never served, retry allowed) or
``Stopped(reason)`` (served and ended, terminal), under one lock. A failed start keeps its
one-line reason in ``status()`` and the traceback in ``engine.log`` under the host's first log
directory.
"""

from __future__ import annotations

import contextlib
import logging
import socket
import threading
import time
import traceback
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, NamedTuple

from podcast_mcp.gui.bind import build_gui_server
from podcast_mcp.gui.request_audit import install as install_request_audit
from podcast_mcp.services.app import exclusive_listen_socket
from podcast_mcp.util import host_platform
from podcast_mcp.util.atomic_json import write_bytes_atomic

log = logging.getLogger(__name__)

LOOPBACK = "127.0.0.1"
ENGINE_LOG_NAME = "engine.log"
START_TIMEOUT_SEC = 60.0
STOP_TIMEOUT_SEC = 5.0
STOPPED_BY_HOST = "the engine was stopped; reopen the app"
STOPPED_UNEXPECTEDLY = "the server stopped unexpectedly; reopen the app"
GRACEFUL_SHUTDOWN_SEC = 2
_POLL_SEC = 0.02


@dataclass(frozen=True)
class Idle:
    """Nothing has served yet."""


@dataclass(frozen=True)
class Stopped:
    """The engine served and ended; it cannot serve again in this process."""

    reason: str


@dataclass(frozen=True)
class Serving:
    port: int


@dataclass(frozen=True)
class Failed:
    reason: str


EmbeddedState = Idle | Serving | Failed | Stopped


class Started(NamedTuple):
    """Where the engine listens, and the code the web view trades for its owner session."""

    port: int
    exchange_code: str | None


class EmbeddedStartError(RuntimeError):
    """The listener did not come up, or the engine already ended; the message is the one-line reason."""


class _Listener:
    """A uvicorn server thread serving the app on a duplicate of the held socket.

    uvicorn closes the socket it is given when it stops, so it gets a duplicate; the held
    socket keeps the port bound across a failed start.
    """

    def __init__(self, app: Any, held: socket.socket) -> None:
        self.sock = held.dup()
        self.server = build_gui_server(
            app,
            self.sock,
            log_level="warning",
            access_log=False,
            graceful_shutdown_sec=GRACEFUL_SHUTDOWN_SEC,
        )
        self.thread = threading.Thread(target=self._serve, name="sharecut-embedded", daemon=True)

    def _serve(self) -> None:
        with contextlib.suppress(SystemExit):
            self.server.run(sockets=[self.sock])

    def open(self, timeout_sec: float) -> None:
        self.thread.start()
        deadline = time.monotonic() + timeout_sec
        while not self.server.started:
            if not self.thread.is_alive():
                raise EmbeddedStartError("the server stopped while starting")
            if time.monotonic() > deadline:
                raise EmbeddedStartError("the server did not start in time")
            time.sleep(_POLL_SEC)

    def close(self) -> None:
        self.server.should_exit = True
        if self.thread.is_alive():
            self.thread.join(STOP_TIMEOUT_SEC)
        if self.thread.is_alive():
            self.server.force_exit = True
            self.thread.join(STOP_TIMEOUT_SEC)
        self.sock.close()


def _install_media_tools() -> None:
    """Install the in-process FFmpeg backend; a failure is logged and never fails the boot."""
    if host_platform.current().media_tools != "in_process":
        return
    try:
        from podcast_mcp.util import native_ffmpeg

        if native_ffmpeg.is_available():
            if native_ffmpeg.install_native_backend():
                log.info("in-process FFmpeg installed")
            else:
                log.warning("in-process FFmpeg is linked but its backend was not installed")
        else:
            log.warning("in-process FFmpeg is not linked; audio tools stay unavailable")
    except Exception:
        log.exception("in-process FFmpeg install failed; audio tools stay unavailable")


def _install_whisper_backend() -> None:
    """Install the in-process whisper backend; a failure is logged and never fails the boot."""
    if host_platform.current().transcription != "whisper_cpp":
        return
    try:
        from podcast_mcp.util import native_whisper

        if native_whisper.is_available():
            if native_whisper.install_native_backend():
                log.info("in-process whisper installed")
            else:
                log.warning("in-process whisper is linked but its backend was not installed")
        else:
            log.warning("in-process whisper is not linked; transcription stays unavailable")
    except Exception:
        log.exception("in-process whisper install failed; transcription stays unavailable")


class _Engine:
    def __init__(self, start_timeout_sec: float = START_TIMEOUT_SEC) -> None:
        self._lock = threading.Lock()
        self._start_timeout_sec = start_timeout_sec
        self._app: Any = None
        self._socket: socket.socket | None = None
        self._listener: _Listener | None = None
        self._state: EmbeddedState = Idle()

    def status(self) -> EmbeddedState:
        with self._lock:
            self._notice_dead_listener()
            return self._state

    def start(self) -> Started:
        with self._lock:
            self._notice_dead_listener()
            if isinstance(self._state, Stopped):
                raise EmbeddedStartError(self._state.reason)
            if isinstance(self._state, Serving):
                return Started(self._state.port, self._exchange_code())
            return Started(self._bind(), self._exchange_code())

    def _exchange_code(self) -> str | None:
        sessions = getattr(self._app.state, "host_sessions", None)
        return sessions.issue_code() if sessions is not None else None

    def stop(self) -> None:
        with self._lock:
            self._notice_dead_listener()
            if isinstance(self._state, Serving):
                self._end(STOPPED_BY_HOST)
            elif isinstance(self._state, Failed):
                self._release_socket()
                self._state = Idle()

    def _bind(self) -> int:
        listener: _Listener | None = None
        try:
            _install_media_tools()
            _install_whisper_backend()
            if self._app is None:
                from podcast_mcp.gui.server import create_app

                app = create_app(host_mcp=False)
                install_request_audit(app)
                self._app = app
            if self._socket is None:
                self._socket = exclusive_listen_socket(LOOPBACK, 0)
            listener = _Listener(self._app, self._socket)
            listener.open(self._start_timeout_sec)
        except Exception as exc:
            _write_engine_log("embedded start failed")
            if listener is not None:
                listener.close()
            reason = _one_line(exc)
            self._state = Failed(reason)
            raise EmbeddedStartError(reason) from exc
        self._listener = listener
        port = int(self._socket.getsockname()[1])
        self._state = Serving(port)
        return port

    def _notice_dead_listener(self) -> None:
        if self._listener is not None and not self._listener.thread.is_alive():
            self._end(STOPPED_UNEXPECTEDLY)

    def _end(self, reason: str) -> None:
        listener, self._listener = self._listener, None
        if listener is not None:
            listener.close()
        self._release_socket()
        self._state = Stopped(reason)

    def _release_socket(self) -> None:
        sock, self._socket = self._socket, None
        if sock is not None:
            sock.close()


def _one_line(exc: BaseException) -> str:
    if isinstance(exc, EmbeddedStartError):
        return str(exc)
    text = str(exc).strip().splitlines()
    detail = text[0] if text else ""
    return f"{type(exc).__name__}: {detail}" if detail else type(exc).__name__


def _write_engine_log(headline: str) -> None:
    stamp = datetime.now(UTC).isoformat(timespec="seconds")
    entry = f"{stamp} {headline}\n{traceback.format_exc()}\n"
    try:
        path = host_platform.data_roots().log_dirs[0] / ENGINE_LOG_NAME
        earlier = path.read_bytes() if path.exists() else b""
        write_bytes_atomic(path, earlier + entry.encode("utf-8"))
    except OSError:
        log.exception(headline)


_ENGINE = _Engine()


def start() -> Started:
    """Bind ``127.0.0.1:0``, serve the Studio on a daemon thread, return the port and an exchange code.

    The code is None on a host whose loopback is trusted. Already serving: the same port and
    a new code. Raises ``EmbeddedStartError`` when the app or the listener cannot come up
    (``status()`` then says why; a retry is allowed) and after ``stop()`` (the engine starts
    once per process).
    """
    return _ENGINE.start()


def stop() -> None:
    """Stop serving for good and release the port. Safe to repeat; a later ``start()`` is refused."""
    _ENGINE.stop()


def status() -> EmbeddedState:
    return _ENGINE.status()

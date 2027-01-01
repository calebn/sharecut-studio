"""Exclusive loopback listen socket for the GUI sidecar.

Packaged ShareCut Studio binds ``127.0.0.1:0`` (ephemeral) so :8765 is not a
stable squat target. CLI ``podcast gui`` still defaults to 8765.
"""

from __future__ import annotations

import asyncio
import gc
import importlib.util
import os
import secrets
import socket
import stat
from pathlib import Path
from typing import Any

from podcast_mcp import settings
from podcast_mcp.gui import log_redaction
from podcast_mcp.util import host_platform
from podcast_mcp.util.atomic_json import write_json_atomic

BOOT_TOKEN_ENV = "PODCAST_SIDECAR_BOOT_TOKEN"
BOOT_TOKEN_HEADER = "x-sharecut-boot-token"
EPHEMERAL_ENV = "PODCAST_SIDECAR_EPHEMERAL"
LISTEN_FILE_ENV = "PODCAST_SIDECAR_LISTEN_FILE"

_TRUE = frozenset({"1", "true", "yes"})

# New container objects between garbage collections. Python's default (700 on 3.12) starts one
# dozens of times while an edit to a long episode builds its rows, and the full passes among
# them walk the whole project: about a quarter of the edit's time (#6503).
GC_NEW_OBJECTS = 50_000


def gui_server_deps_available() -> bool:
    """True when the GUI extra (uvicorn) is importable."""
    return importlib.util.find_spec("uvicorn") is not None


def ephemeral_requested() -> bool:
    return settings.text(EPHEMERAL_ENV).lower() in _TRUE


def resolved_bind_port(port: int) -> int:
    """Return ``0`` when the packaged sidecar asks for an ephemeral port."""
    if ephemeral_requested():
        return 0
    return port


def boot_token_accepted(provided: str | None) -> bool:
    """When ``PODCAST_SIDECAR_BOOT_TOKEN`` is set, require a matching header."""
    expected = settings.text(BOOT_TOKEN_ENV)
    if not expected:
        return True
    got = (provided or "").strip()
    try:
        return secrets.compare_digest(got, expected)
    except (TypeError, ValueError):
        return False


def exclusive_listen_socket(host: str, port: int) -> socket.socket:
    """Bind ``(host, port)`` without ``SO_REUSEADDR`` (Windows exclusive)."""
    family = socket.AF_INET6 if ":" in host.strip("[]") else socket.AF_INET
    sock = socket.socket(family, socket.SOCK_STREAM)
    if host_platform.current().is_nt:
        exclusive = getattr(socket, "SO_EXCLUSIVEADDRUSE", None)
        if exclusive is None:
            sock.close()
            raise OSError("SO_EXCLUSIVEADDRUSE is required for exclusive GUI bind")
        sock.setsockopt(socket.SOL_SOCKET, exclusive, 1)
    else:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 0)
    sock.bind((host, port))
    sock.listen(2048)
    return sock


def write_listen_file(path: Path, *, port: int, pid: int) -> None:
    """Atomically write ``{port, pid}`` with mode ``0600``."""
    write_json_atomic(
        path,
        {"port": int(port), "pid": int(pid)},
        mode=stat.S_IRUSR | stat.S_IWUSR,
        compact=True,
    )


def collect_garbage_less_often() -> None:
    """Raise the process's collection threshold; a host that turned collection off keeps it off."""
    new_objects, *older = gc.get_threshold()
    if 0 < new_objects < GC_NEW_OBJECTS:
        gc.set_threshold(GC_NEW_OBJECTS, *older)


def build_gui_server(
    app: Any,
    sock: socket.socket,
    *,
    log_level: str = "info",
    access_log: bool = True,
    graceful_shutdown_sec: int | None = None,
    wait_for_pipeline_exit: bool = False,
    ssl_certfile: str | Path | None = None,
    ssl_keyfile: str | Path | None = None,
) -> Any:
    """The uvicorn server both entries run: the CLI sidecar and a host process that embeds Studio.

    Records the bound address on ``app.state`` and returns a ``uvicorn.Server`` for the caller
    to run on ``sockets=[sock]``. The caller keeps the socket and the thread it runs on.
    A filter on the uvicorn loggers masks share-link tokens in every request and WebSocket
    line, so the log may stay on. ``graceful_shutdown_sec`` bounds how
    long a stop waits for open connections such as an event stream; ``None`` waits for them.
    """
    import uvicorn

    state = getattr(app, "state", None)
    if state is not None:
        state.listen_port = int(sock.getsockname()[1])
        state.listen_host = str(sock.getsockname()[0])
        has_tls = bool(ssl_certfile and ssl_keyfile)
        state.listen_tls = has_tls
        # Absolute: the CLI and the MCP server open this file from their own folders.
        state.listen_tls_certfile = (
            str(Path(ssl_certfile).absolute()) if ssl_certfile and has_tls else None
        )
    config = uvicorn.Config(
        app,
        log_level=log_level,
        access_log=access_log,
        ws_per_message_deflate=True,
        # Pinned: the looking-in count of a dead tab drops after this keepalive (about 40 s).
        ws_ping_interval=20.0,
        ws_ping_timeout=20.0,
        timeout_graceful_shutdown=graceful_shutdown_sec,
        ssl_certfile=None if ssl_certfile is None else str(ssl_certfile),
        ssl_keyfile=None if ssl_keyfile is None else str(ssl_keyfile),
    )
    log_redaction.install()
    collect_garbage_less_often()
    server = uvicorn.Server(config)
    if state is not None:  # for a request that waits for a slow drive
        state.is_closing = lambda: server.should_exit
    _stop_background_work_before_drain(server, app, wait_for_pipeline_exit=wait_for_pipeline_exit)
    return server


def run_gui_server(
    app: Any,
    *,
    host: str,
    port: int,
    log_level: str = "info",
    ssl_certfile: str | Path | None = None,
    ssl_keyfile: str | Path | None = None,
) -> None:
    """Bind exclusively, optionally write the listen file, then run uvicorn."""
    sock = exclusive_listen_socket(host, resolved_bind_port(port))
    listen_written: Path | None = None
    try:
        listen = settings.text(LISTEN_FILE_ENV)
        if listen:
            dest = Path(listen)
            write_listen_file(dest, port=int(sock.getsockname()[1]), pid=os.getpid())
            listen_written = dest
        build_gui_server(
            app,
            sock,
            log_level=log_level,
            wait_for_pipeline_exit=True,
            ssl_certfile=ssl_certfile,
            ssl_keyfile=ssl_keyfile,
        ).run(sockets=[sock])
    except KeyboardInterrupt as exc:
        # Uvicorn replays captured interrupts after shutdown.
        raise SystemExit(130) from exc
    finally:
        if listen_written is not None:
            listen_written.unlink(missing_ok=True)
        sock.close()


def _stop_background_work_before_drain(
    server: Any, app: Any, *, wait_for_pipeline_exit: bool = False
) -> None:
    """Stop work that holds a connection to this server when it starts shutting down.

    uvicorn runs the app's shutdown only after every open connection has closed. A handed-off
    CLI command or guest stream proxied by the host tunnel can hold one open. Pipeline and
    bootstrap event streams check ``is_closing`` so they can end even if a job is still stopping.
    """
    state = getattr(app, "state", None)
    studio_host = getattr(state, "studio_host", None)
    tunnel = getattr(state, "tunnel", None)
    jobs = getattr(state, "jobs", None)
    if studio_host is None and tunnel is None and jobs is None:
        return
    original = server.shutdown

    async def shutdown(sockets: list[socket.socket] | None = None) -> None:
        # Not in the signal handler: this takes locks the interrupted main thread may hold.
        if tunnel is not None:
            tunnel.request_stop()
        if studio_host is not None:
            from podcast_mcp.gui.routes import handoff

            await asyncio.to_thread(handoff.stopped, app)
        if jobs is not None:
            await asyncio.to_thread(jobs.close)
        await original(sockets=sockets)
        # A second Ctrl+C skips uvicorn's lifespan shutdown unless it was already underway.
        if getattr(server, "force_exit", False) and not server.lifespan.shutdown_event.is_set():
            await server.lifespan.shutdown()
        if wait_for_pipeline_exit and jobs is not None:
            # Keep Uvicorn's signal handlers installed until native decoding has returned.
            await asyncio.to_thread(jobs.wait_for_pipeline_exit)

    server.shutdown = shutdown

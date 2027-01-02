"""Exclusive loopback listen socket, boot token, and sidecar bind primitives."""

from __future__ import annotations

import gc
import importlib.util
import secrets
import socket
import stat
from pathlib import Path

from podcast_mcp import settings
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
    """Whether the packaged sidecar asked for an ephemeral listen port."""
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

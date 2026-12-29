from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Protocol

from podcast_mcp import settings
from podcast_mcp.project.io import adopt_retired_entry_file, ensure_utf8_path, resolve_project_path
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.process import DEVNULL, popen

PACKAGED_CLI_ENV = "PODCAST_PACKAGED_CLI"
"""Set to ``1`` by the packaged ``sharecut-sidecar --cli`` launcher."""

PACKAGED_CLI_GUI_REFUSAL = (
    "ShareCut Studio packaged CLI: 'gui' is not supported; "
    "launch or focus the installed ShareCut Studio app instead."
)


def packaged_cli_gui_refusal() -> str | None:
    """Refusal message when a packaged CLI call would start a second GUI host.

    The installed app owns the only packaged host (ephemeral port, boot token);
    a CLI-started ``:8765`` host would race it on the same project files.
    """
    if settings.text(PACKAGED_CLI_ENV) == "1":
        return PACKAGED_CLI_GUI_REFUSAL
    return None


def resolve_gui_static_root() -> Path:
    """Defer gui import so ``services.__init__`` can finish loading."""
    from podcast_mcp.gui.static_assets import resolve_gui_static_root as impl

    return impl()


@dataclass(frozen=True)
class GuiLaunchResult:
    ok: bool
    url: str
    host: str
    port: int
    project_path: str
    already_running: bool
    opened_browser: bool
    pid: int | None = None
    static_built: bool = True
    error: str | None = None
    hint: str | None = None

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)


def viewer_url(
    host: str,
    port: int,
    project_path: Path,
    *,
    session_token: str | None = None,
) -> str:
    from urllib.parse import urlencode

    q = {"project": str(project_path.resolve())}
    if session_token:
        q["session_token"] = session_token
    return f"http://{host}:{port}/?{urlencode(q)}"


def is_viewer_up(host: str, port: int, *, timeout_sec: float = 0.4) -> bool:
    try:
        from podcast_mcp.gui.bind import BOOT_TOKEN_ENV, BOOT_TOKEN_HEADER

        # Constructed from host/port only; never file: or attacker-controlled schemes.
        health_url = f"http://{host}:{port}/api/health"
        req = urllib.request.Request(health_url, method="GET")
        token = settings.text(BOOT_TOKEN_ENV)
        if token:
            req.add_header(BOOT_TOKEN_HEADER, token)
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:  # nosec B310
            if resp.status != 200:
                return False
            body = json.loads(resp.read().decode("utf-8"))
            return bool(body.get("ok"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return False


def _port_in_use(host: str, port: int) -> bool:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(0.3)
        return sock.connect_ex((host, port)) == 0


@dataclass(frozen=True)
class _ViewerLaunchContext:
    host: str
    port: int
    project_path: str
    url: str
    open_browser: bool
    static_built: bool
    hint: str | None


def _launch_failure(
    host: str,
    port: int,
    project_path: str,
    error: str,
    *,
    url: str = "",
    pid: int | None = None,
    static_built: bool = True,
    hint: str | None = None,
) -> GuiLaunchResult:
    return GuiLaunchResult(
        ok=False,
        url=url,
        host=host,
        port=port,
        project_path=project_path,
        already_running=False,
        opened_browser=False,
        pid=pid,
        static_built=static_built,
        error=error,
        hint=hint,
    )


def _validate_viewer_project(
    project_path: str | Path,
    host: str,
    port: int,
) -> Path | GuiLaunchResult:
    path = resolve_project_path(project_path)
    refusal = packaged_cli_gui_refusal()
    if refusal is not None:
        return _launch_failure(host, port, str(path), refusal)
    try:
        path = adopt_retired_entry_file(path)
    except CodedValueError as exc:
        return _launch_failure(host, port, str(path), str(exc))
    if not path.is_file():
        return _launch_failure(host, port, str(path), f"Project not found: {path}")
    try:
        ensure_utf8_path(path)
    except ValueError as exc:
        return _launch_failure(host, port, ascii(str(path)), str(exc))
    return path


def _prepare_launch_context(
    path: Path,
    *,
    host: str,
    port: int,
    open_browser: bool,
) -> _ViewerLaunchContext:
    from podcast_mcp.gui.static_assets import missing_bundle_message, static_bundle_ready
    from podcast_mcp.services.session_sync import ensure_non_loopback_session_auth

    session_token = ensure_non_loopback_session_auth(host)
    if session_token is not None:
        import logging

        logging.getLogger(__name__).warning(
            "GUI bound to %s - PODCAST_SESSION_AUTHZ=strict is enabled; "
            "open the printed URL (includes session_token).",
            host,
        )

    url = viewer_url(host, port, path, session_token=session_token)
    dist = resolve_gui_static_root()
    static_built = static_bundle_ready(dist)
    missing_hint = None if static_built else missing_bundle_message(dist)
    return _ViewerLaunchContext(
        host=host,
        port=port,
        project_path=str(path),
        url=url,
        open_browser=open_browser,
        static_built=static_built,
        hint=missing_hint,
    )


class _ViewerProcess(Protocol):
    @property
    def pid(self) -> int | None: ...

    def poll(self) -> int | None: ...


def _await_viewer_ready(
    proc: _ViewerProcess,
    ctx: _ViewerLaunchContext,
    wait_sec: float,
) -> GuiLaunchResult:
    deadline = time.monotonic() + wait_sec
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            return _launch_failure(
                ctx.host,
                ctx.port,
                ctx.project_path,
                "Viewer process exited before becoming healthy",
                url=ctx.url,
                pid=proc.pid,
                static_built=ctx.static_built,
                hint=ctx.hint,
            )
        if is_viewer_up(ctx.host, ctx.port):
            opened = bool(webbrowser.open(ctx.url)) if ctx.open_browser else False
            return GuiLaunchResult(
                ok=True,
                url=ctx.url,
                host=ctx.host,
                port=ctx.port,
                project_path=ctx.project_path,
                already_running=False,
                opened_browser=opened,
                pid=proc.pid,
                static_built=ctx.static_built,
                hint=ctx.hint,
            )
        time.sleep(0.15)

    return _launch_failure(
        ctx.host,
        ctx.port,
        ctx.project_path,
        f"Timed out waiting for viewer on {ctx.host}:{ctx.port}",
        url=ctx.url,
        pid=proc.pid,
        static_built=ctx.static_built,
        hint="Check that the gui extra is installed and the port is free",
    )


def ensure_viewer(
    project_path: str | Path,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
    wait_sec: float = 8.0,
) -> GuiLaunchResult:
    """Start the read-only DAW viewer in the background if it is not already up."""
    validated = _validate_viewer_project(project_path, host, port)
    if isinstance(validated, GuiLaunchResult):
        return validated

    ctx = _prepare_launch_context(
        validated,
        host=host,
        port=port,
        open_browser=open_browser,
    )

    if is_viewer_up(host, port):
        opened = bool(webbrowser.open(ctx.url)) if open_browser else False
        return GuiLaunchResult(
            ok=True,
            url=ctx.url,
            host=host,
            port=port,
            project_path=ctx.project_path,
            already_running=True,
            opened_browser=opened,
            static_built=ctx.static_built,
            hint=ctx.hint,
        )

    if _port_in_use(host, port):
        return _launch_failure(
            host,
            port,
            ctx.project_path,
            f"Port {port} is in use but /api/health did not respond",
            url=ctx.url,
            static_built=ctx.static_built,
            hint="Pass a different port, or stop the other process",
        )

    from podcast_mcp.gui.bind import gui_server_deps_available

    if not gui_server_deps_available():
        return _launch_failure(
            host,
            port,
            ctx.project_path,
            "GUI dependencies missing",
            url=ctx.url,
            static_built=ctx.static_built,
            hint="Install with: uv sync --extra gui",
        )

    proc = popen(
        [
            sys.executable,
            "-m",
            "podcast_mcp.gui.serve",
            "--host",
            host,
            "--port",
            str(port),
            "--project",
            str(validated),
        ],
        stdout=DEVNULL,
        stderr=DEVNULL,
        start_new_session=True,
    )
    return _await_viewer_ready(proc, ctx, wait_sec)

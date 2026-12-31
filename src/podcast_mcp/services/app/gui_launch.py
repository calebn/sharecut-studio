from __future__ import annotations

import errno
import http.client
import json
import ssl
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Protocol
from urllib.parse import quote

from podcast_mcp import settings
from podcast_mcp.config.runtime import is_loopback_host
from podcast_mcp.models.actor import HostAgent, peek_actor
from podcast_mcp.project.io import adopt_retired_entry_file, ensure_utf8_path, resolve_project_path
from podcast_mcp.services.app.local_tls import LocalTlsCert, ensure_local_tls_cert
from podcast_mcp.services.app.studio_handoff import own_page_session, serves_here
from podcast_mcp.services.app.studio_host import RunningPageSession, running_page_session
from podcast_mcp.util.bind_address import (
    bind_covers,
    is_wildcard_bind,
    local_address,
    network_address,
)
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
    tls: bool = False
    tls_certfile: str | None = None
    tls_fingerprint_sha256: str | None = None
    network_url: str | None = None
    """The URL other devices open, for a viewer bound to every interface."""

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)


def _format_url_host(host: str) -> str:
    return f"[{host}]" if ":" in host and not host.startswith("[") else host


def viewer_url(
    host: str,
    port: int,
    project_path: Path,
    *,
    session_token: str | None = None,
    tls: bool = False,
) -> str:
    """The URL for a viewer bound to ``host``; a wildcard bind gets the loopback address."""
    from urllib.parse import urlencode

    q = {"project": str(project_path.resolve())}
    if session_token:
        q["session_token"] = session_token
    scheme = "https" if tls else "http"
    return f"{scheme}://{_format_url_host(local_address(host))}:{port}/?{urlencode(q)}"


def _is_https_viewer_up(
    host: str,
    port: int,
    *,
    timeout_sec: float,
    cafile: str | Path | None,
    boot_token: str | None,
    boot_header: str,
    path: str,
    field: str,
) -> bool:
    context = ssl.create_default_context()
    if cafile is not None:
        context.load_verify_locations(cafile=str(cafile))
    conn = http.client.HTTPSConnection(host, port, timeout=timeout_sec, context=context)
    try:
        headers = {boot_header: boot_token} if boot_token else {}
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        if resp.status != 200:
            return False
        body = json.loads(resp.read().decode("utf-8"))
        return bool(body.get(field))
    except (http.client.HTTPException, TimeoutError, json.JSONDecodeError, OSError):
        return False
    finally:
        conn.close()


def is_viewer_up(
    host: str,
    port: int,
    *,
    timeout_sec: float = 0.4,
    tls: bool = False,
    cafile: str | Path | None = None,
    path: str = "/api/health",
    field: str = "ok",
) -> bool:
    """Whether a viewer answers ``path`` with 200 and a truthy ``field``."""
    try:
        from podcast_mcp.gui.bind import BOOT_TOKEN_ENV, BOOT_TOKEN_HEADER

        token = settings.text(BOOT_TOKEN_ENV)
        if tls:
            return _is_https_viewer_up(
                host,
                port,
                timeout_sec=timeout_sec,
                cafile=cafile,
                boot_token=token,
                boot_header=BOOT_TOKEN_HEADER,
                path=path,
                field=field,
            )
        # Constructed from host/port only; never file: or attacker-controlled schemes.
        url = f"http://{_format_url_host(host)}:{port}{path}"
        req = urllib.request.Request(url, method="GET")
        if token:
            req.add_header(BOOT_TOKEN_HEADER, token)
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp:  # nosec B310
            if resp.status != 200:
                return False
            body = json.loads(resp.read().decode("utf-8"))
            return bool(body.get(field))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return False


def _port_in_use(host: str, port: int) -> bool:
    import socket

    try:
        with socket.create_connection((host, port), timeout=0.3):
            return True
    except OSError:
        return False


_ADDRESS_TAKEN = {
    code
    for name in ("EADDRINUSE", "WSAEADDRINUSE", "WSAEACCES")
    if (code := getattr(errno, name, None)) is not None
}


def port_is_taken(host: str, port: int) -> bool:
    """Whether a server's own bind of ``host`` and ``port`` would find the port already held."""
    from podcast_mcp.gui.bind import exclusive_listen_socket, resolved_bind_port

    try:
        exclusive_listen_socket(host, resolved_bind_port(port)).close()
    except OSError as exc:
        # Any other failure (no such address, no IPv6) is the server's own bind's to report.
        return exc.errno in _ADDRESS_TAKEN
    return False


@dataclass(frozen=True)
class _ViewerLaunchContext:
    host: str
    port: int
    project_path: str
    url: str
    open_browser: bool
    static_built: bool
    hint: str | None
    tls: bool = False
    tls_cert: LocalTlsCert | None = None
    network_host: str | None = None
    network_url: str | None = None
    session_token: str | None = None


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
    tls: bool = False,
    tls_cert: LocalTlsCert | None = None,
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
        tls=tls,
        tls_certfile=None if tls_cert is None else str(tls_cert.certfile),
        tls_fingerprint_sha256=None if tls_cert is None else tls_cert.fingerprint_sha256,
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
    tls: bool = False,
) -> _ViewerLaunchContext:
    from podcast_mcp.gui.static_assets import missing_bundle_message, static_bundle_ready
    from podcast_mcp.services.session_sync import ensure_non_loopback_session_auth

    session_token = ensure_non_loopback_session_auth(host)
    tls_cert = ensure_local_tls_cert(host) if tls else None
    if session_token is not None:
        import logging

        logging.getLogger(__name__).warning(
            "GUI bound to %s - PODCAST_SESSION_AUTHZ=strict is enabled; "
            "a link opened from another device needs its session_token.",
            host,
        )

    url = viewer_url(host, port, path, session_token=session_token, tls=tls)
    lan = network_address(host)
    network_url = (
        None if lan is None else viewer_url(lan, port, path, session_token=session_token, tls=tls)
    )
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
        tls=tls,
        tls_cert=tls_cert,
        network_host=lan,
        network_url=network_url,
        session_token=session_token,
    )


def _without_session_token(ctx: _ViewerLaunchContext) -> str:
    """The launch URL with no token, when what holds the port may not accept this launch's."""
    return viewer_url(ctx.host, ctx.port, Path(ctx.project_path), tls=ctx.tls)


class _ViewerProcess(Protocol):
    @property
    def pid(self) -> int | None: ...

    def poll(self) -> int | None: ...


_started: dict[tuple[str, int], tuple[_ViewerProcess, RunningPageSession]] = {}
"""The network Studios this process started, by project and port, with the token each got."""


def _session_on_port(project: Path, port: int, *, tls: bool) -> RunningPageSession | None:
    own = own_page_session(port)
    if own is not None:
        if own.session_token is None:
            return None
        return RunningPageSession(token=own.session_token, tls=tls, bind_host=own.bind_host)
    session = running_page_session(project, port=port)
    if session is not None:
        return session
    # A Studio on one network address cannot be asked over loopback, but its starter knows.
    child, given = _started.get((str(project), port), (None, None))
    return given if child is not None and child.poll() is None else None


@dataclass(frozen=True)
class RunningStudioLinks:
    """The links to a Studio already running, as the caller may have them."""

    url: str
    network_url: str | None = None
    browser_url: str | None = None
    """What to open in a browser here; None when the page would be refused."""
    hint: str | None = None


ASSISTANT_LINK_HINT = (
    "The running Studio's session token is not given to an assistant, so Studio refuses the "
    "returned viewer link on a network address. Ask the person using Studio to open it, or for "
    "a share link."
)


def studio_on_port_links(
    project_path: Path, host: str, port: int, *, tls: bool
) -> RunningStudioLinks | None:
    """The links that open the Studio already on ``port``.

    A loopback link needs no token and gets none, so a loopback ``host`` asks no Studio for one.
    None when ``host`` is a network address and no Studio there is shown to cover it with a token.

    An assistant's links never carry the running Studio's token. Neither does one opened in a
    browser from an assistant's own process, which chooses the browser program. A launch
    replayed inside Studio opens the host's browser, so that link is complete.
    """
    if is_loopback_host(host):
        url = viewer_url(host, port, project_path, tls=tls)
        return RunningStudioLinks(url, browser_url=url)
    session = _session_on_port(project_path, port, tls=tls)
    if session is None or not bind_covers(session.bind_host, host):
        return None

    def link(address: str, *, allowed: bool) -> str:
        token = session.token if allowed and not is_loopback_host(address) else None
        return viewer_url(address, port, project_path, session_token=token, tls=session.tls)

    here, lan = local_address(host), network_address(host)
    assistant = isinstance(peek_actor(), HostAgent)
    withheld = assistant and (lan is not None or not is_loopback_host(here))
    browser_opens = not assistant or is_loopback_host(here) or serves_here()
    return RunningStudioLinks(
        link(here, allowed=not assistant),
        network_url=None if lan is None else link(lan, allowed=not assistant),
        browser_url=link(here, allowed=True) if browser_opens else None,
        hint=ASSISTANT_LINK_HINT if withheld else None,
    )


NO_NETWORK_LINK_HINT = (
    "This launch cannot get a network viewer link from the Studio already running. For another "
    "device, use the network link the first launch printed, or stop that Studio and launch again."
)


def no_link_message(port: int) -> str:
    return (
        f"Port {port} is in use, and this launch cannot get a link from what is using it. If it "
        "is a Studio, use the link the first launch printed, or stop it and launch again."
    )


def _health_up(ctx: _ViewerLaunchContext) -> bool:
    host = local_address(ctx.host)
    if not ctx.tls:
        return is_viewer_up(host, ctx.port)
    cafile = None if ctx.tls_cert is None else ctx.tls_cert.certfile
    return is_viewer_up(host, ctx.port, tls=True, cafile=cafile)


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
                tls=ctx.tls,
                tls_cert=ctx.tls_cert,
            )
        if _health_up(ctx):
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
                tls=ctx.tls,
                tls_certfile=None if ctx.tls_cert is None else str(ctx.tls_cert.certfile),
                tls_fingerprint_sha256=(
                    None if ctx.tls_cert is None else ctx.tls_cert.fingerprint_sha256
                ),
                network_url=ctx.network_url,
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
        tls=ctx.tls,
        tls_cert=ctx.tls_cert,
    )


def _opens_on_this_computer(ctx: _ViewerLaunchContext) -> bool:
    """Whether the Studio on a wildcard launch's port serves this project over loopback."""
    return is_wildcard_bind(ctx.host) and is_viewer_up(
        local_address(ctx.host),
        ctx.port,
        timeout_sec=5.0,
        tls=ctx.tls,
        cafile=None if ctx.tls_cert is None else ctx.tls_cert.certfile,
        path=f"/api/project/meta?path={quote(ctx.project_path)}",
        field="mtime_ns",
    )


def _no_link_failure(ctx: _ViewerLaunchContext) -> GuiLaunchResult:
    return _launch_failure(
        ctx.host,
        ctx.port,
        ctx.project_path,
        no_link_message(ctx.port),
        static_built=ctx.static_built,
        hint=ctx.hint,
        tls=ctx.tls,
        tls_cert=ctx.tls_cert,
    )


def _reuse_running_viewer(ctx: _ViewerLaunchContext, project: Path) -> GuiLaunchResult:
    """The result for a port that a healthy Studio already answers on."""
    # A viewer on loopback alone also passes the health check, so ask at the network address.
    if ctx.network_host is not None and not _port_in_use(ctx.network_host, ctx.port):
        return _launch_failure(
            ctx.host,
            ctx.port,
            ctx.project_path,
            f"The Studio already on port {ctx.port} answers only this computer, so other "
            "devices cannot reach it. Stop it, or use a different port.",
            url=_without_session_token(ctx),
            static_built=ctx.static_built,
            hint=ctx.hint,
            tls=ctx.tls,
            tls_cert=ctx.tls_cert,
        )
    links = studio_on_port_links(project, ctx.host, ctx.port, tls=ctx.tls)
    if links is None:
        if not _opens_on_this_computer(ctx):
            return replace(_no_link_failure(ctx), already_running=True)
        url = _without_session_token(ctx)
        links = RunningStudioLinks(url, browser_url=url, hint=NO_NETWORK_LINK_HINT)
    opened = False
    hints = [ctx.hint, links.hint]
    if ctx.open_browser:
        if links.browser_url is None:
            hints.append("No browser was opened.")
        else:
            opened = bool(webbrowser.open(links.browser_url))
    return GuiLaunchResult(
        ok=True,
        url=links.url,
        host=ctx.host,
        port=ctx.port,
        project_path=ctx.project_path,
        already_running=True,
        opened_browser=opened,
        static_built=ctx.static_built,
        hint=" ".join(filter(None, hints)) or None,
        tls=ctx.tls,
        tls_certfile=None if ctx.tls_cert is None else str(ctx.tls_cert.certfile),
        tls_fingerprint_sha256=(None if ctx.tls_cert is None else ctx.tls_cert.fingerprint_sha256),
        network_url=links.network_url,
    )


def ensure_viewer(
    project_path: str | Path,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    open_browser: bool = True,
    wait_sec: float = 8.0,
    tls: bool = False,
) -> GuiLaunchResult:
    """Start the read-only DAW viewer in the background if it is not already up."""
    validated = _validate_viewer_project(project_path, host, port)
    if isinstance(validated, GuiLaunchResult):
        return validated

    try:
        ctx = _prepare_launch_context(
            validated,
            host=host,
            port=port,
            open_browser=open_browser,
            tls=tls,
        )
    except CodedValueError as exc:
        return _launch_failure(host, port, str(validated), str(exc), tls=tls)

    if _health_up(ctx):
        return _reuse_running_viewer(ctx, validated)

    if _port_in_use(local_address(host), port):
        return _launch_failure(
            host,
            port,
            ctx.project_path,
            f"Port {port} is in use but /api/health did not respond",
            url=_without_session_token(ctx),
            static_built=ctx.static_built,
            hint="Pass a different port, or stop the other process. If it is a Studio, the "
            "link it printed still works.",
            tls=ctx.tls,
            tls_cert=ctx.tls_cert,
        )

    # A Studio on one network address answers no wildcard check, yet holds the port.
    if ctx.session_token is not None and port and port_is_taken(host, port):
        return _no_link_failure(ctx)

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
            tls=ctx.tls,
            tls_cert=ctx.tls_cert,
        )

    argv = [
        sys.executable,
        "-m",
        "podcast_mcp.gui.serve",
        "--host",
        host,
        "--port",
        str(port),
        "--project",
        str(validated),
    ]
    if ctx.tls and ctx.tls_cert is not None:
        argv.extend(
            [
                "--tls",
                "--ssl-certfile",
                str(ctx.tls_cert.certfile),
                "--ssl-keyfile",
                str(ctx.tls_cert.keyfile),
            ]
        )
    proc = popen(
        argv,
        stdout=DEVNULL,
        stderr=DEVNULL,
        start_new_session=True,
    )
    if ctx.session_token is not None:
        session = RunningPageSession(ctx.session_token, tls=tls, bind_host=host)
        _started[ctx.project_path, port] = (proc, session)
    return _await_viewer_ready(proc, ctx, wait_sec)

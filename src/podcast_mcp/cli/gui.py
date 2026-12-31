from __future__ import annotations

import errno
import webbrowser
from pathlib import Path
from urllib.parse import urlencode

import typer

from podcast_mcp.config.runtime import is_loopback_host
from podcast_mcp.models.actor import without_actor
from podcast_mcp.project.io import adopt_retired_entry_file, ensure_utf8_path
from podcast_mcp.services.app import (
    ProjectWorkspace,
    no_link_message,
    packaged_cli_gui_refusal,
    studio_on_port_links,
    viewer_url,
)
from podcast_mcp.services.collaboration import (
    authorize_delegated_sharing,
    launch_scope_key,
    launch_viewer_for_sharing,
    normalize_bind_host,
    record_delegated_sharing_activity,
)
from podcast_mcp.services.document_sync import submit_host_command_result
from podcast_mcp.util.bind_address import local_address, network_address
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError

gui_app = typer.Typer(help="DAW-style episode viewer.")

_ADDRESS_TAKEN = {
    code
    for name in ("EADDRINUSE", "WSAEADDRINUSE", "WSAEACCES")
    if (code := getattr(errno, name, None)) is not None
}


def _validate_cli_project(project: Path | None) -> Path | None:
    if project is None:
        return None
    try:
        project = adopt_retired_entry_file(project)
    except CodedValueError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc
    if not project.is_file():
        typer.echo(f"Project not found: {project}", err=True)
        raise typer.Exit(1)
    try:
        ensure_utf8_path(project.resolve())
    except ValueError as exc:
        typer.echo(f"Error: {exc}", err=True)
        raise typer.Exit(1) from exc
    return project


def _authorize_foreground_network_launch(
    project: Path | None, *, host: str, port: int, open_browser: bool, tls: bool
) -> None:
    if is_loopback_host(host):
        return
    decision = authorize_delegated_sharing(
        project,
        "launch_network_viewer",
        host=host,
        port=port,
    )
    if decision.verdict == "refuse":
        raise CodedPermissionError(decision.reason, code=decision.code)
    if decision.verdict == "hold":
        assert project is not None
        submit_host_command_result(
            project,
            "OpenNetworkViewer",
            {"host": host, "port": port, "open_browser": open_browser, "tls": tls},
            client_id="cli",
        )
        raise typer.Exit(0)
    if project is not None:
        record_delegated_sharing_activity(
            ProjectWorkspace.open(project),
            action="launch_network_viewer",
            surface="cli",
            outcome="applied",
            scope_key=launch_scope_key(host, port),
            grant_id=decision.grant_id,
            details={"host": normalize_bind_host(host), "port": port, "tls": tls, "ok": True},
        )


@gui_app.callback(invoke_without_command=True)
def gui_cmd(
    ctx: typer.Context,
    project: Path | None = typer.Option(
        None,
        "--project",
        help="episode.sharecut path (omit on loopback for New/Open home)",
    ),
    port: int = typer.Option(8765, "--port"),
    host: str = typer.Option("127.0.0.1", "--host"),
    no_open: bool = typer.Option(False, "--no-open"),
    background: bool = typer.Option(
        False,
        "--background",
        help="Start in the background (same as MCP open_gui_tool) and exit",
    ),
    dev: bool = typer.Option(
        False,
        "--dev",
        help="API only; run `npm run dev` in gui/web for hot reload on :5173",
    ),
    tls: bool = typer.Option(
        False,
        "--tls/--no-tls",
        help="Serve HTTPS using a local self-signed TLS certificate for LAN playback",
    ),
) -> None:
    """Launch the DAW episode viewer.

    Non-loopback binds obey the shared delegated-sharing authorization policy:
    allowed for the host or under an active scoped host approval; otherwise, at
    either agent_review setting, held for host approval in Studio's Review Queue
    (resuming automatically once approved).
    """
    if ctx.invoked_subcommand is not None:
        return

    refusal = packaged_cli_gui_refusal()
    if refusal is not None:
        typer.echo(refusal, err=True)
        raise typer.Exit(2)

    project = _validate_cli_project(project)

    if background:
        if project is None:
            typer.echo("--background requires --project", err=True)
            raise typer.Exit(1)
        result = launch_viewer_for_sharing(
            project,
            host=host,
            port=port,
            open_browser=not no_open,
            tls=tls,
            surface="cli",
        )
        typer.echo(result.to_json())
        raise typer.Exit(0 if result.ok else 1)

    _authorize_foreground_network_launch(
        project, host=host, port=port, open_browser=not no_open, tls=tls
    )

    from podcast_mcp.gui.bind import gui_server_deps_available

    if not gui_server_deps_available():
        typer.echo(
            "GUI dependencies missing. Install with: uv sync --extra gui",
            err=True,
        )
        raise typer.Exit(1)

    _run_foreground_viewer(project, host=host, port=port, no_open=no_open, dev=dev, tls=tls)


def _port_is_taken(host: str, port: int) -> bool:
    """Whether the server's own bind would fail, so a link printed now would open nothing new."""
    from podcast_mcp.gui.bind import exclusive_listen_socket, resolved_bind_port

    try:
        exclusive_listen_socket(host, resolved_bind_port(port)).close()
    except OSError as exc:
        # Any other failure (no such address, no IPv6) is the server's own bind's to report.
        return exc.errno in _ADDRESS_TAKEN
    return False


def _exit_for_running_studio(project: Path | None, *, host: str, port: int) -> None:
    links = None if project is None else studio_on_port_links(project, host, port)
    if links is None:
        typer.echo(f"Error: {no_link_message(port)}", err=True)
        raise typer.Exit(1)
    typer.echo(f"Error: A Studio is already running on port {port}. Open it instead:", err=True)
    url, network_url = links
    typer.echo(f"Viewer: {url}")
    if network_url is not None:
        typer.echo(f"On your network: {network_url}")
    raise typer.Exit(1)


def _run_foreground_viewer(
    project: Path | None, *, host: str, port: int, no_open: bool, dev: bool, tls: bool
) -> None:
    from podcast_mcp.gui.bind import run_gui_server
    from podcast_mcp.gui.server import create_app
    from podcast_mcp.gui.static_assets import (
        missing_bundle_message,
        resolve_gui_static_root,
        static_bundle_ready,
    )
    from podcast_mcp.services.app import ensure_local_tls_cert
    from podcast_mcp.services.session_sync import ensure_non_loopback_session_auth, is_bind_loopback

    if project is None and not is_bind_loopback(host):
        typer.echo(
            "Omitting --project is only allowed when binding to loopback (127.0.0.1 / localhost).",
            err=True,
        )
        raise typer.Exit(1)

    try:
        session_token = ensure_non_loopback_session_auth(host)
    except CodedValueError as exc:
        typer.echo(f"Error: {exc} (code {exc.code})", err=True)
        raise typer.Exit(1) from exc
    if session_token is not None and port and _port_is_taken(host, port):
        _exit_for_running_studio(project, host=host, port=port)
    tls_cert = ensure_local_tls_cert(host) if tls else None
    if session_token is not None:
        typer.echo(
            f"Warning: binding to {host.strip() or 'all interfaces'} enables PODCAST_SESSION_AUTHZ=strict. "
            "Use the printed URL (includes session_token).",
            err=True,
        )

    app = create_app(served_project=project, bind_host=host)
    scheme = "https" if tls else "http"
    opens_at = local_address(host)
    url_host = f"[{opens_at}]" if ":" in opens_at and not opens_at.startswith("[") else opens_at
    if project is not None:
        url = viewer_url(host, port, project, session_token=session_token, tls=tls)
    else:
        qs = f"?{urlencode({'session_token': session_token})}" if session_token else ""
        url = f"{scheme}://{url_host}:{port}/{qs}"
    if dev:
        typer.echo(
            "Dev mode: API on "
            f"{scheme}://{url_host}:{port} - run `cd gui/web && npm run dev` "
            "and open http://127.0.0.1:5173"
        )
    else:
        static_root = resolve_gui_static_root()
        if not static_bundle_ready(static_root):
            typer.echo(f"Warning: {missing_bundle_message(static_root)}", err=True)
        typer.echo(f"Viewer: {url}")
        lan = network_address(host)
        if lan is not None and project is not None:
            shared = viewer_url(lan, port, project, session_token=session_token, tls=tls)
            typer.echo(f"On your network: {shared}")
        if not no_open:
            webbrowser.open(url)

    with without_actor():
        run_gui_server(
            app,
            host=host,
            port=port,
            log_level="info",
            ssl_certfile=None if tls_cert is None else tls_cert.certfile,
            ssl_keyfile=None if tls_cert is None else tls_cert.keyfile,
        )

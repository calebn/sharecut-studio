"""Entrypoint for background / subprocess GUI server launches."""

from __future__ import annotations

import argparse
from pathlib import Path


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Podcast MCP read-only DAW viewer")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--log-level", default="warning")
    parser.add_argument(
        "--project",
        type=Path,
        default=None,
        help="Pin served project path (reject other ?path= values)",
    )
    parser.add_argument(
        "--tls",
        action="store_true",
        help="Serve HTTPS using a local self-signed TLS certificate for this host",
    )
    parser.add_argument("--ssl-certfile", type=Path, default=None)
    parser.add_argument("--ssl-keyfile", type=Path, default=None)
    args = parser.parse_args(argv)

    from podcast_mcp.gui.bind import run_gui_server
    from podcast_mcp.services.app import gui_server_deps_available

    if not gui_server_deps_available():
        raise SystemExit("GUI dependencies missing. Install with: uv sync --extra gui")

    from podcast_mcp.gui.server import create_app
    from podcast_mcp.project.io import adopt_retired_entry_file, ensure_utf8_path
    from podcast_mcp.services.app import ensure_local_tls_cert
    from podcast_mcp.services.session_sync import ensure_non_loopback_session_auth

    try:
        ensure_non_loopback_session_auth(args.host)
    except ValueError as exc:
        raise SystemExit(f"Error: {exc}") from exc
    certfile: Path | None = args.ssl_certfile
    keyfile: Path | None = args.ssl_keyfile
    if args.tls and (certfile is None or keyfile is None):
        tls_cert = ensure_local_tls_cert(args.host)
        certfile = tls_cert.certfile
        keyfile = tls_cert.keyfile
    served = args.project.resolve() if args.project is not None else None
    if served is not None:
        try:
            served = adopt_retired_entry_file(served)
            ensure_utf8_path(served)
        except ValueError as exc:
            raise SystemExit(f"Error: {exc}") from exc
    run_gui_server(
        create_app(served_project=served, bind_host=args.host),
        host=args.host,
        port=args.port,
        log_level=args.log_level,
        ssl_certfile=certfile,
        ssl_keyfile=keyfile,
    )


if __name__ == "__main__":
    main()

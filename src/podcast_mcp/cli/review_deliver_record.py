"""CLI adapter for delivering a verified HTTPS keyed recording-room invite + QR (#7096)."""

from __future__ import annotations

import json
from pathlib import Path

import typer

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.util.coded_error import CodedError, describe_error


def review_deliver_record_cmd(
    project: Path = typer.Option(..., "--project"),
    role: str = typer.Option(
        "guest",
        "--role",
        help="Recording-room invite role: guest (default) or producer (host-only)",
    ),
    base_url: str | None = typer.Option(
        None,
        "--base-url",
        help="Explicit HTTPS public origin (defaults to configured relay origin)",
    ),
    lan_host: str | None = typer.Option(
        None,
        "--lan-host",
        help="Explicit LAN IP/host to launch Studio on for direct HTTPS delivery",
    ),
    lan_port: int = typer.Option(8765, "--lan-port", help="Port for explicit HTTPS LAN launch"),
    tls: bool = typer.Option(
        True,
        "--tls/--no-tls",
        help="Use local HTTPS certificate for --lan-host (required for iPhone Safari live audio)",
    ),
    reuse_existing: bool = typer.Option(
        True,
        "--reuse-existing/--new-room",
        help="Reuse an existing active working recording room without replacing it (default: reuse)",
    ),
    create_if_missing: bool = typer.Option(
        True,
        "--create-if-missing/--no-create-if-missing",
        help="Create a recording room when none is active (default: create)",
    ),
    with_video: bool = typer.Option(
        False,
        "--with-video/--no-with-video",
        help="Enable video capture if creating a new recording room",
    ),
) -> None:
    """Deliver a verified HTTPS keyed recording-room invite (`#e2ee=...`) + QR code."""
    from podcast_mcp.services.collaboration import (
        RecordInviteDeliveryRequest,
        deliver_record_invite,
    )

    try:
        ws = ProjectWorkspace.open(project)
        result = deliver_record_invite(
            ws,
            RecordInviteDeliveryRequest(
                role=role,
                public_base_url=base_url,
                lan_host=lan_host,
                lan_port=lan_port,
                tls=tls,
                reuse_existing=reuse_existing,
                create_if_missing=create_if_missing,
                with_video=with_video,
                surface="cli",
            ),
        )
    except (KeyError, ValueError, CodedError) as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(result, indent=2))
    if result.get("qr_text"):
        typer.echo(f"\nKeyed record invite URL ({result['role']}): {result['url']}", err=True)
        typer.echo(f"\n{result['qr_text']}", err=True)
    else:
        typer.echo(
            f"\nDelivery not ready ({result['code']}): {result.get('error') or ''}", err=True
        )
        typer.echo(f"Relay capacity: {result['relay_capacity']['summary']}", err=True)
        if result.get("hint"):
            typer.echo(f"Hint: {result['hint']}", err=True)
    raise typer.Exit(0 if result["ok"] else 1)

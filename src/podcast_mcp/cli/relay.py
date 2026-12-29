"""podcast relay - check and set up the object-store bucket that online sharing uses."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import typer

from podcast_mcp.services.collaboration import RelayCliService, RelayCliView

relay_app = typer.Typer(help="Check and set up the object-store bucket used for online sharing.")

_CONFIG = typer.Option(
    None,
    "--config",
    help="Relay config YAML path (default: ~/.config/podcast_mcp/relay.yaml).",
)
_ORIGIN = typer.Option(
    None,
    "--origin",
    help="Public share origin guests load the page from (default: public_base_url).",
)
_ADMIN_CONFIG = typer.Option(
    None,
    "--admin-config",
    help="Admin key YAML, used instead of the environment "
    "(default: the environment, then relay-admin.yaml next to relay.yaml, mode 0600).",
)


def _interactive() -> bool:
    return sys.stdin.isatty()


def _prompt_admin_credentials() -> tuple[str, str] | None:
    if not _interactive():
        return None
    typer.echo(
        "No admin key found. The upload key in relay.yaml cannot set bucket CORS; paste an "
        "admin key (it is used for this call only and not saved).",
        err=True,
    )
    key_id = typer.prompt("Admin access key id").strip()
    secret = typer.prompt("Admin secret access key", hide_input=True).strip()
    return (key_id, secret) if key_id and secret else None


def _emit(view: RelayCliView, *, as_json: bool = False) -> None:
    if as_json and view.json_payload is not None:
        typer.echo(json.dumps(view.json_payload))
    else:
        for text, err in view.lines:
            typer.echo(text, err=err)
    if view.exit_code:
        raise typer.Exit(view.exit_code)


@relay_app.command("bucket-check")
def bucket_check_cmd(
    config: Path | None = _CONFIG,
    origin: str | None = _ORIGIN,
    admin_config: Path | None = _ADMIN_CONFIG,
) -> None:
    """Report whether the bucket lets guests on the public origin read media.

    With an admin key (environment or relay-admin.yaml) this reads the bucket's CORS rules and
    lifecycle rules. Without one it asks the bucket the way a guest's browser does, using the
    upload key, and reports lifecycle as unknown. It also reports the per-part checksum the
    store supports for video uploads (sha256 or md5). Only CORS decides the exit code.
    """
    _emit(RelayCliService.check_bucket(config, origin, admin_config))


@relay_app.command("bucket-setup")
def bucket_setup_cmd(
    config: Path | None = _CONFIG,
    origin: str | None = _ORIGIN,
    admin_config: Path | None = _ADMIN_CONFIG,
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Show what would change; do not write to the bucket."
    ),
) -> None:
    """Add the CORS rule and the upload cleanup rules to the bucket. Safe to run again.

    A bucket that already allows the public origin is left as it is, and any other rule on the
    bucket is kept. The lifecycle rules abort incomplete multipart uploads after 3 days and
    expire rec-uploads/ after 14 days; a rule that already does the same job is not duplicated.
    --dry-run covers both. Uses an admin key: PODCAST_OBJECT_STORE_ADMIN_ACCESS_KEY_ID and
    PODCAST_OBJECT_STORE_ADMIN_SECRET_ACCESS_KEY, or relay-admin.yaml next to relay.yaml
    (mode 0600), or a prompt when run in a terminal.
    """
    _emit(
        RelayCliService.setup_bucket(
            config,
            origin,
            admin_config,
            dry_run=dry_run,
            prompt_credentials=_prompt_admin_credentials,
        )
    )


@relay_app.command("report-lookup")
def report_lookup_cmd(
    reference: str = typer.Argument(..., help="Support reference receipt (R-XXXX-XXXX)."),
    store: Path | None = typer.Option(
        None,
        "--store",
        help="Relay report store directory (default: PODCAST_REPORT_STORE).",
    ),
    json_output: bool = typer.Option(
        False,
        "--json",
        help="Emit the lookup result as JSON.",
    ),
) -> None:
    """Resolve an operator support reference in a relay diagnostics store."""
    _emit(RelayCliService.lookup_report(reference, store=store), as_json=json_output)

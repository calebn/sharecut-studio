"""``podcast storage``: where a project's media lives, and the buckets it can use."""

from __future__ import annotations

import json
import os
from typing import Any

import typer

from podcast_mcp.services.media.storage_modes import (
    check_profile,
    list_profiles,
    parse_mode,
    parse_target,
    read_status,
    set_mode,
)
from podcast_mcp.services.media.storage_profiles import (
    ByoCredentials,
    ByoProfile,
    ByoProfileStore,
)

storage_app = typer.Typer(help="Where a project's media lives: this computer, or a bucket.")
byo_app = typer.Typer(help="Your own buckets. Keys are typed here or in Studio, never in a tool.")
storage_app.add_typer(byo_app, name="byo")

_PROJECT = typer.Argument(..., metavar="PROJECT", help="Path to the episode project")


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False)


@storage_app.command("status")
def status_cmd(project: str = _PROJECT, as_json: bool = typer.Option(False, "--json")) -> None:
    """Show what the project asks for and what it gets on this computer."""
    status = read_status(project)
    if as_json:
        typer.echo(_json(status.wire()))
        return
    target = (
        f" ({status.target}: {status.byo_profile or status.workspace_id})" if status.target else ""
    )
    typer.echo(f"Stored mode: {status.stored_mode}{target}")
    typer.echo(f"Effective mode: {status.effective_mode}")
    for warning in status.warnings:
        typer.echo(f"Warning: {warning}")


@storage_app.command("set-mode")
def set_mode_cmd(
    project: str = _PROJECT,
    mode: str = typer.Argument(..., help="local or hybrid"),
    target: str = typer.Option("hosted", "--target", help="hosted or byo"),
    profile: str | None = typer.Option(None, "--profile", help="BYO profile name"),
    apply: bool = typer.Option(False, "--apply", help="Write the change; without it, only show it"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Show, or with --apply make, a change to where the project's media lives."""
    result = set_mode(
        project,
        parse_mode(mode),
        target=parse_target(target),
        byo_profile=profile,
        apply=apply,
    )
    if as_json:
        typer.echo(_json(result))
        return
    if not result["changed"]:
        typer.echo(f"Already {result['to_mode']}. Nothing to change.")
    elif result["applied"]:
        typer.echo(f"Storage is now {result['to_mode']}.")
    else:
        typer.echo(f"Would change storage from {result['from_mode']} to {result['to_mode']}.")
        typer.echo("Run again with --apply to make the change.")


@byo_app.command("list")
def byo_list_cmd(as_json: bool = typer.Option(False, "--json")) -> None:
    """List your bucket profiles."""
    rows = list_profiles()
    if as_json:
        typer.echo(_json(rows))
        return
    if not rows:
        typer.echo("No profiles yet. Add one with `podcast storage byo add`.")
    for row in rows:
        key = "" if row["has_key"] else "  NO KEY"
        typer.echo(f"{row['name']}  {row['bucket']}  {row['endpoint_url']}{key}")
        if row.get("warning"):
            typer.echo(f"Warning: {row['warning']}")


@byo_app.command("add")
def byo_add_cmd(
    name: str = typer.Argument(..., metavar="NAME"),
    endpoint_url: str = typer.Option(..., "--endpoint", help="S3-compatible endpoint URL"),
    region: str = typer.Option("auto", "--region"),
    bucket: str = typer.Option(..., "--bucket"),
    access_key_id: str = typer.Option(
        ...,
        "--access-key-id",
        envvar="PODCAST_STORAGE_ACCESS_KEY_ID",
        prompt=True,
        help="Access key id. The secret key is not an option: set "
        "PODCAST_STORAGE_SECRET_ACCESS_KEY or type it at the prompt.",
    ),
    replace: bool = typer.Option(False, "--replace", help="Overwrite a profile of this name"),
) -> None:
    """Save a bucket profile. The key goes to a private file on this computer, not the project.

    The secret access key is never a command-line option, so it stays out of shell history and
    process lists: set PODCAST_STORAGE_SECRET_ACCESS_KEY, or type it at the prompt.
    """
    secret_access_key = os.environ.get("PODCAST_STORAGE_SECRET_ACCESS_KEY") or typer.prompt(
        "Secret access key", hide_input=True
    )
    ByoProfileStore().add(
        ByoProfile(name, endpoint_url, region, bucket),
        ByoCredentials(access_key_id, secret_access_key),
        replace=replace,
    )
    typer.echo(f"Saved profile {name}. Check it with: podcast storage byo check {name}")


@byo_app.command("check")
def byo_check_cmd(
    name: str = typer.Argument(..., metavar="NAME"), as_json: bool = typer.Option(False, "--json")
) -> None:
    """Reach the bucket with the profile's key."""
    result = check_profile(name)
    if as_json:
        typer.echo(_json(result))
    elif result["reachable"]:
        typer.echo(f"Bucket {result['bucket']} is reachable. {result['detail']}")
    else:
        typer.echo(f"Could not use bucket {result['bucket']}: {result['detail']}", err=True)
    if not result["reachable"]:
        raise typer.Exit(1)


@byo_app.command("remove")
def byo_remove_cmd(name: str = typer.Argument(..., metavar="NAME")) -> None:
    """Forget a bucket profile and its key. Projects that name it open as Local."""
    if not ByoProfileStore().remove(name):
        typer.echo(f"There is no profile named {name}.", err=True)
        raise typer.Exit(1)
    typer.echo(f"Removed profile {name}.")

"""``podcast storage``: where a project's media lives, and the buckets it can use."""

from __future__ import annotations

import json
from typing import Any

import typer

from podcast_mcp import settings
from podcast_mcp.services.media import (
    ByoCredentials,
    ByoProfile,
    ByoProfileStore,
    ReleaseStep,
    StorageFiles,
    add_profile,
    check_profile,
    collect_media,
    list_profiles,
    parse_mode,
    parse_target,
    read_status,
    release_local,
    remove_profile,
    restore_local,
    set_mode,
    sync_project,
)

storage_app = typer.Typer(help="Where a project's media lives: this computer, or a bucket.")
byo_app = typer.Typer(help="Your own buckets. Keys are typed here, never in a tool.")
storage_app.add_typer(byo_app, name="byo")

_PROJECT = typer.Argument(..., metavar="PROJECT", help="Path to the episode project")


_FORGET_MISSING = typer.Option(
    False,
    "--forget-missing",
    help="Stop guarding projects whose folder is gone. A disk that is only unplugged looks "
    "the same, so connect it first. Their originals stay in the bucket.",
)


def _say_forgotten(path: str) -> None:
    typer.echo(f"Forgot the missing project {path}. Its freed originals stay in the bucket.")


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False)


@storage_app.command("status")
def status_cmd(project: str = _PROJECT, as_json: bool = typer.Option(False, "--json")) -> None:
    """Show what the project asks for, what it gets on this computer, and where its originals are."""
    status = read_status(project)
    if as_json:
        typer.echo(_json(status.wire()))
        return
    target = (
        f" ({status.target}: {status.byo_profile or status.workspace_id})" if status.target else ""
    )
    typer.echo(f"Stored mode: {status.stored_mode}{target}")
    typer.echo(f"Effective mode: {status.effective_mode}")
    typer.echo(_originals_line(status.files))
    for warning in status.warnings:
        typer.echo(f"Warning: {warning}")


def _originals_line(files: StorageFiles) -> str:
    counts = (
        (files["here"], "not copied"),
        (files["copied"], "copied"),
        (files["changed"], "changed since copied"),
        (files["failed"], "failed to copy"),
        (files["cloud_only"], "only in the bucket"),
        (files["missing"], "missing"),
        (files["outside"], "outside the project"),
    )
    listed = ", ".join(f"{tally['count']} {label}" for tally, label in counts if tally["count"])
    line = f"Originals: {listed or 'none'}."
    if files["freeable_bytes"]:
        line += f" {files['freeable_bytes']} bytes can be freed."
    return line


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


@storage_app.command("sync")
def sync_cmd(
    project: str = _PROJECT,
    verify_only: bool = typer.Option(
        False, "--verify-only", help="Re-check files already copied; upload nothing"
    ),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Copy the project's originals to its bucket, then check each copy. Exits 1 if any fail."""
    wire = sync_project(project, verify_only=verify_only).wire()
    if as_json:
        typer.echo(_json(wire))
    else:
        typer.echo(
            f"Uploaded {wire['uploaded']}, already stored {wire['already_stored']}, "
            f"verified {wire['verified']}, failed {wire['failed']}, pending {wire['pending']}, "
            f"not on this computer {wire['missing_local']}."
        )
        for item in wire["items"]:
            if item["error"]:
                typer.echo(f"{item['path']}: {item['error']}", err=True)
        for warning in wire["warnings"]:
            typer.echo(f"Warning: {warning}")
        if wire["kept_outside"]:
            typer.echo(
                f"Kept outside the project and not copied: {len(wire['kept_outside'])} camera "
                "file(s). podcast storage collect brings them in."
            )
    if wire["failed"]:
        raise typer.Exit(1)


@storage_app.command("restore-local")
def restore_local_cmd(
    project: str = _PROJECT,
    verify_only: bool = typer.Option(
        False, "--verify-only", help="Report what would be restored; write nothing"
    ),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Download originals missing from this computer back from your bucket, checked by sha256.

    A local file with other bytes is never overwritten. Exits 1 if any file fails.
    """
    wire = restore_local(project, verify_only=verify_only).wire()
    if as_json:
        typer.echo(_json(wire))
    else:
        for item in wire["items"]:
            line = f"{item['path']}: {item['status']}"
            typer.echo(f"{line} ({item['error']})" if item["error"] else line)
        typer.echo(
            f"Restored {wire['restored']}, would restore {wire['would_restore']}, "
            f"present {wire['present']}, failed {wire['failures']}."
        )
        for warning in wire["warnings"]:
            typer.echo(f"Warning: {warning}")
    if wire["failures"]:
        raise typer.Exit(1)


@storage_app.command("release-local")
def release_local_cmd(
    project: str = _PROJECT,
    apply: bool = typer.Option(False, "--apply", help="Free the space; without it, only show it"),
    source: list[str] = typer.Option(
        [], "--source", help="Only this source path (repeatable); default is every source"
    ),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Free up space: delete originals whose verified copy is in your bucket.

    A dry run unless --apply. A source is freed only after its bucket copy is checked again now
    and the local file matches it byte for byte. Playing, exporting, rendering, transcribing,
    speaker tools, bleed removal, room tone extraction, ingest consolidate and undo or redo
    with --rerender fetch freed originals back from the bucket first. Exits 1 if a file with
    --apply is skipped.
    """
    waited = False

    def say_waiting(step: ReleaseStep) -> None:
        nonlocal waited
        if step.waiting and not waited:
            waited = True
            typer.echo(
                "Waiting for other work on this episode to finish (a render or a transcript "
                "update). Press Ctrl+C to stop.",
                err=True,
            )

    result = release_local(project, sources=source or None, apply=apply, on_step=say_waiting)
    wire = result.wire()
    if as_json:
        typer.echo(_json(wire))
    else:
        for item in wire["items"]:
            line = f"{item['path']}: {item['status']}"
            if item["bytes"]:
                line += f" ({item['bytes']} bytes)"
            typer.echo(f"{line} [{item['error']}]" if item["error"] else line)
        if apply:
            typer.echo(f"Freed {wire['bytes_freed']} bytes from {wire['released']} file(s).")
        else:
            typer.echo(
                f"Would free {wire['bytes_to_free']} bytes from {wire['would_release']} file(s). "
                "Run again with --apply to free them."
            )
        for warning in wire["warnings"]:
            typer.echo(f"Warning: {warning}")
    if result.failed_run:
        raise typer.Exit(1)


@storage_app.command("collect")
def collect_cmd(
    project: str = _PROJECT,
    apply: bool = typer.Option(False, "--apply", help="Copy the files; without it, only show it"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Collect media: copy files kept in place into the project, so it moves as one folder.

    A dry run unless --apply. Each original must still match what was recorded at import, and the
    whole run must fit on the project's disk, or nothing is copied. Each copy is checked by sha256
    before the project points at it, in one undo step. Originals are never changed or deleted. An
    offline original needs relinking first. Exits 1 if a file with --apply is not collected.
    """
    result = collect_media(project, apply=apply)
    wire = result.wire()
    if as_json:
        typer.echo(_json(wire))
    else:
        for item in wire["items"]:
            line = f"{item['path']}: {item['status']}"
            if item["dest"]:
                line += f" -> {item['dest']}"
            typer.echo(f"{line} [{item['error']}]" if item["error"] else line)
        if all(item["status"] == "inside" for item in wire["items"]):
            typer.echo("Every file is already inside the project.")
        elif apply:
            typer.echo(f"Copied {wire['bytes_copied']} bytes from {wire['collected']} file(s).")
        else:
            typer.echo(
                f"Would copy {wire['bytes_to_copy']} bytes from {wire['would_collect']} file(s). "
                "Run again with --apply to copy them."
            )
        for warning in result.warnings:
            typer.echo(f"Warning: {warning}")
    if result.failed_run:
        raise typer.Exit(1)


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
    forget_missing: bool = _FORGET_MISSING,
) -> None:
    """Save a bucket profile. The key goes to a private file on this computer, not the project.

    The secret access key is never a command-line option, so it stays out of shell history and
    process lists: set PODCAST_STORAGE_SECRET_ACCESS_KEY, or type it at the prompt.

    While originals are freed to this name, a new endpoint, region or bucket is accepted only
    when every one of them is found there with the same size and sha256.
    """
    secret_access_key = settings.raw("PODCAST_STORAGE_SECRET_ACCESS_KEY") or typer.prompt(
        "Secret access key", hide_input=True
    )
    add_profile(
        ByoProfile(name, endpoint_url, region, bucket),
        ByoCredentials(access_key_id, secret_access_key),
        replace=replace,
        forget_missing=forget_missing,
        on_forgotten=_say_forgotten,
        profiles=ByoProfileStore(),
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
def byo_remove_cmd(
    name: str = typer.Argument(..., metavar="NAME"), forget_missing: bool = _FORGET_MISSING
) -> None:
    """Forget a bucket profile and its key. Projects that name it open as Local.

    Refused while a project has originals freed to its bucket, or one that cannot be reached or
    read (restore them first).
    """
    if not remove_profile(name, forget_missing=forget_missing, on_forgotten=_say_forgotten):
        typer.echo(f"There is no profile named {name}.", err=True)
        raise typer.Exit(1)
    typer.echo(f"Removed profile {name}.")

"""``podcast storage``: where a project's media lives, and the buckets it can use."""

from __future__ import annotations

import json
from typing import Any

import typer

from podcast_mcp import settings
from podcast_mcp.services.media import StorageCliService, StorageCliView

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
    typer.echo(StorageCliService.forgotten_message(path))


def _say_waiting() -> None:
    typer.echo(
        "Waiting for other work on this episode to finish (a render or a transcript "
        "update). Press Ctrl+C to stop.",
        err=True,
    )


def _json(payload: Any) -> str:
    return json.dumps(payload, indent=2, ensure_ascii=False)


def _emit(view: StorageCliView, *, as_json: bool = False) -> None:
    if as_json:
        typer.echo(_json(view.json_payload))
    else:
        for line, err in view.lines:
            typer.echo(line, err=err)
    if view.exit_code:
        raise typer.Exit(view.exit_code)


@storage_app.command("status")
def status_cmd(project: str = _PROJECT, as_json: bool = typer.Option(False, "--json")) -> None:
    """Show what the project asks for, what it gets on this computer, and where its originals are."""
    _emit(StorageCliService.status(project), as_json=as_json)


@storage_app.command("previews")
def previews_cmd(project: str = _PROJECT, as_json: bool = typer.Option(False, "--json")) -> None:
    """Show what the camera previews of this episode and of all other episodes take here."""
    _emit(StorageCliService.previews(project), as_json=as_json)


@storage_app.command("clear-other-previews")
def clear_other_previews_cmd(
    project: str = _PROJECT,
    apply: bool = typer.Option(False, "--apply", help="Clear them; without it, only show it"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Clear the camera previews of every episode but this one.

    They are made again when an episode is opened. Previews that a review link shows, that an
    open episode uses, or whose camera file isn't here stay. A dry run unless --apply.
    """
    _emit(StorageCliService.clear_other_previews(project, apply=apply), as_json=as_json)


@storage_app.command("set-mode")
def set_mode_cmd(
    project: str = _PROJECT,
    mode: str = typer.Argument(..., help="local or hybrid"),
    target: str = typer.Option("hosted", "--target", help="hosted or byo"),
    profile: str | None = typer.Option(None, "--profile", help="BYO bucket name"),
    apply: bool = typer.Option(False, "--apply", help="Write the change; without it, only show it"),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Show, or with --apply make, a change to where the project's media lives."""
    _emit(
        StorageCliService.set_mode(
            project,
            mode=mode,
            target=target,
            profile=profile,
            apply=apply,
        ),
        as_json=as_json,
    )


@storage_app.command("sync")
def sync_cmd(
    project: str = _PROJECT,
    verify_only: bool = typer.Option(
        False, "--verify-only", help="Re-check files already copied; upload nothing"
    ),
    as_json: bool = typer.Option(False, "--json"),
) -> None:
    """Copy the project's originals to its bucket, then check each copy. Exits 1 if any fail."""
    _emit(StorageCliService.sync(project, verify_only=verify_only), as_json=as_json)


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
    _emit(StorageCliService.restore(project, verify_only=verify_only), as_json=as_json)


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
    _emit(
        StorageCliService.release(
            project,
            sources=source or None,
            apply=apply,
            on_waiting=_say_waiting,
        ),
        as_json=as_json,
    )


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
    _emit(StorageCliService.collect(project, apply=apply), as_json=as_json)


@byo_app.command("list")
def byo_list_cmd(as_json: bool = typer.Option(False, "--json")) -> None:
    """List your saved buckets."""
    _emit(StorageCliService.byo_list(), as_json=as_json)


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
    replace: bool = typer.Option(False, "--replace", help="Overwrite a bucket of this name"),
    forget_missing: bool = _FORGET_MISSING,
) -> None:
    """Save a bucket. The key goes to a private file on this computer, not the project.

    The secret access key is never a command-line option, so it stays out of shell history and
    process lists: set PODCAST_STORAGE_SECRET_ACCESS_KEY, or type it at the prompt.

    While originals are freed to this name, a new endpoint, region or bucket is accepted only
    when every one of them is found there with the same size and sha256.
    """
    secret_access_key = settings.raw("PODCAST_STORAGE_SECRET_ACCESS_KEY") or typer.prompt(
        "Secret access key", hide_input=True
    )
    StorageCliService.byo_add(
        name=name,
        endpoint_url=endpoint_url,
        region=region,
        bucket=bucket,
        access_key_id=access_key_id,
        secret_access_key=secret_access_key,
        replace=replace,
        forget_missing=forget_missing,
        on_forgotten=_say_forgotten,
    )
    typer.echo(f"Saved bucket {name}. Check it with: podcast storage byo check {name}")


@byo_app.command("check")
def byo_check_cmd(
    name: str = typer.Argument(..., metavar="NAME"), as_json: bool = typer.Option(False, "--json")
) -> None:
    """Reach the bucket with its key."""
    _emit(StorageCliService.byo_check(name), as_json=as_json)


@byo_app.command("remove")
def byo_remove_cmd(
    name: str = typer.Argument(..., metavar="NAME"), forget_missing: bool = _FORGET_MISSING
) -> None:
    """Forget a bucket and its key. Projects that name it open as Local.

    Refused while a project has originals freed to its bucket, or one that cannot be reached or
    read (restore them first).
    """
    _emit(
        StorageCliService.byo_remove(
            name,
            forget_missing=forget_missing,
            on_forgotten=_say_forgotten,
        )
    )

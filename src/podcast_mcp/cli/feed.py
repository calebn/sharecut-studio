"""``podcast feed``: read and edit an episode's podcast listing. Thin over ``services.document``."""

from __future__ import annotations

import json
from pathlib import Path

import typer

from podcast_mcp.services.document import (
    FeedShowMode,
    build_feed_show_response,
    check_grounded_copy_for_project,
    decide_grounded_copy_for_project,
    format_feed_fields,
    list_grounded_copy_for_project,
    parse_proposal_status,
    propose_grounded_copy_from_file,
    set_feed_field_for_person,
    unset_feed_field_for_person,
    write_feed_for_project,
)

feed_app = typer.Typer(help="The podcast listing: show notes, chapters, people and the feed.")

_PROJECT = typer.Option(..., "--project", "-p", help="Path to episode.sharecut")


@feed_app.command("show")
def feed_show_cmd(
    project: Path = _PROJECT,
    as_json: bool = typer.Option(False, "--json", help="The full view as JSON"),
    xml: bool = typer.Option(
        False, "--xml", help="The feed file's XML. Exits 1 with a warning while a blocker stands"
    ),
    item: bool = typer.Option(False, "--item", help="The bare <item> for your own feed"),
    notes: bool = typer.Option(False, "--notes", help="The show notes as HTML"),
    shows: bool = typer.Option(False, "--shows", help="The show state: none, choose or ready"),
    check: bool = typer.Option(False, "--check", help="Exit 1 when a blocker stands"),
    strict: bool = typer.Option(
        False, "--strict", help="With --check, also fail on warnings and changed pins"
    ),
) -> None:
    """Show how the episode will look in a podcast app and what the feed still needs."""
    modes: tuple[tuple[FeedShowMode, bool], ...] = (
        ("json", as_json),
        ("xml", xml),
        ("item", item),
        ("notes", notes),
        ("shows", shows),
    )
    chosen: list[FeedShowMode] = [name for name, on in modes if on]
    if len(chosen) > 1:
        typer.echo("Choose one of --json, --xml, --item, --notes and --shows.", err=True)
        raise typer.Exit(2)
    response = build_feed_show_response(
        project,
        mode=chosen[0] if chosen else None,
        check=check,
        strict=strict,
    )
    typer.echo(response["output"], nl=response["trailing_newline"])
    if response["warning"] is not None:
        typer.echo(response["warning"], err=True)
    if response["exit_code"]:
        raise typer.Exit(response["exit_code"])


@feed_app.command("fields")
def feed_fields_cmd(as_json: bool = typer.Option(False, "--json")) -> None:
    """List every listing field, how it is edited and which feed tags it feeds."""
    typer.echo(format_feed_fields(as_json=as_json))


@feed_app.command("set")
def feed_set_cmd(
    key: str = typer.Argument(..., help="A key from `podcast feed fields`"),
    value: str = typer.Argument(
        ..., metavar="TEXT|@FILE", help="The value, or @file to read it from a file"
    ),
    project: Path = _PROJECT,
) -> None:
    """Pin a listing value: an episode value (item.*) for this episode, a show value (channel.*) for the show.

    The empty string goes back to automatic. `show` links this episode to a show by name,
    creating it when new. Episode values undo with history; show values do not.
    """
    edited = set_feed_field_for_person(project, key, value)
    typer.echo(json.dumps(edited, indent=2, ensure_ascii=False))


@feed_app.command("unset")
def feed_unset_cmd(
    key: str = typer.Argument(..., help="A key from `podcast feed fields`"),
    project: Path = _PROJECT,
) -> None:
    """Drop a pin so the value goes back to automatic. A show value is dropped from the show, not undoable."""
    edited = unset_feed_field_for_person(project, key)
    typer.echo(json.dumps(edited, indent=2, ensure_ascii=False))


@feed_app.command("write")
def feed_write_cmd(project: Path = _PROJECT) -> None:
    """Write the feed file next to the exported audio. Refused while the feed has a blocker."""
    result = write_feed_for_project(project)
    if not result.written:
        typer.echo(f"The feed file is already current: {result.path}")
        return
    for path in result.written:
        typer.echo(f"Wrote {path}")


copy_app = typer.Typer(
    name="copy",
    help="Transcript-grounded show-note bullets and approved-clip copy proposals.",
)
feed_app.add_typer(copy_app, name="copy")


@copy_app.command("list")
def feed_copy_list_cmd(
    project: Path = _PROJECT,
    status: str | None = typer.Option(
        None, "--status", help="Filter by pending, accepted, or rejected"
    ),
    no_callouts: bool = typer.Option(
        False, "--no-callouts", help="Skip scanning the transcript for link callouts"
    ),
) -> None:
    """List pending and decided show-note bullets, clip copy, and detected link callouts."""
    try:
        status_filter = parse_proposal_status(status)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    data = list_grounded_copy_for_project(
        project,
        status=status_filter,
        detect_callouts=not no_callouts,
    )
    typer.echo(json.dumps(data, indent=2, ensure_ascii=False))


@copy_app.command("propose")
def feed_copy_propose_cmd(
    project: Path = _PROJECT,
    from_file: Path | None = typer.Option(
        None,
        "--from-file",
        help="JSON file with optional 'show_notes' and/or 'clip_copy' arrays",
    ),
    include_callouts: bool = typer.Option(
        True,
        "--include-callouts/--no-callouts",
        help="Auto-include explicit 'link in the notes' callouts from the transcript",
    ),
    replace_pending: bool = typer.Option(
        False, "--replace-pending", help="Replace existing pending proposals"
    ),
) -> None:
    """Validate and save pending show-note bullets and/or approved-clip copy proposals."""
    data = propose_grounded_copy_from_file(
        project,
        from_file=from_file,
        include_callouts=include_callouts,
        replace_pending=replace_pending,
    )
    typer.echo(json.dumps(data, indent=2, ensure_ascii=False))


@copy_app.command("check")
def feed_copy_check_cmd(
    project: Path = _PROJECT,
    ids: list[str] | None = typer.Option(None, "--id", help="Proposal id(s) to re-check"),
) -> None:
    """Re-run transcript grounding checks on stored show-note and clip-copy proposals."""
    data = check_grounded_copy_for_project(project, ids=ids)
    typer.echo(json.dumps(data, indent=2, ensure_ascii=False))


@copy_app.command("accept")
def feed_copy_accept_cmd(
    ids: list[str] = typer.Argument(..., help="Proposal id(s) to accept"),
    project: Path = _PROJECT,
    allow_ungrounded: bool = typer.Option(
        False,
        "--allow-ungrounded",
        help="Accept even when grounding checks flagged issues",
    ),
) -> None:
    """Accept pending show-note or clip-copy proposal(s) without overwriting pinned feed text."""
    data = decide_grounded_copy_for_project(
        project,
        accept_ids=ids,
        allow_ungrounded=allow_ungrounded,
    )
    typer.echo(json.dumps(data, indent=2, ensure_ascii=False))


@copy_app.command("reject")
def feed_copy_reject_cmd(
    ids: list[str] = typer.Argument(..., help="Proposal id(s) to reject"),
    project: Path = _PROJECT,
) -> None:
    """Reject pending show-note or clip-copy proposal(s)."""
    data = decide_grounded_copy_for_project(project, reject_ids=ids)
    typer.echo(json.dumps(data, indent=2, ensure_ascii=False))

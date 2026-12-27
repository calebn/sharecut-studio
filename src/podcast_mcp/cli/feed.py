"""``podcast feed``: read and edit an episode's podcast listing. Thin over ``FeedService``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import typer

from podcast_mcp.models.actor import agent_is_held
from podcast_mcp.models.feed import PinAuthor
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import (
    FeedService,
    GroundedCopyService,
    ProposalStatus,
    describe_fields,
)
from podcast_mcp.util.coded_error import CodedValueError

_STATUS_MAP: dict[str, ProposalStatus] = {
    "pending": "pending",
    "accepted": "accepted",
    "rejected": "rejected",
}

feed_app = typer.Typer(help="The podcast listing: show notes, chapters, people and the feed.")


def _pin_author(ws: ProjectWorkspace) -> PinAuthor:
    return "agent" if agent_is_held(ws.project) else "person"


_PROJECT = typer.Option(..., "--project", "-p", help="Path to episode.sharecut")


def _value(text: str) -> str:
    """``@file`` reads a file's text, so notes and intros can be longer than a shell argument."""
    if not text.startswith("@"):
        return text
    path = Path(text[1:]).expanduser()
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise CodedValueError(
            f"Cannot read {path} as UTF-8 text", code="feed_file_unreadable"
        ) from exc


# What to type for the fixes the GUI offers as buttons; an empty text prints no hint.
_COMMAND_FIXES = {
    "create_show": 'podcast feed set show "<title>"',
    "link_show": "podcast feed set show <title or id>",
    "choose_art": "podcast feed set channel.image <https address or .jpg or .png file>",
    "export_episode": "podcast pipeline export-audio",
    "write_feed": "podcast feed write",
}


_SOURCE_FIXES = {
    "item.chapters": (
        "To fix chapters, run podcast edit list-chapters --project <dir>.\n"
        "Use the exact stored title and start time in seconds from that list:\n"
        "  podcast edit update-chapter --project <dir> --title '<stored title>' "
        "--at-time <seconds> --new-title '<new title>'\n"
        "For an empty stored title, use --title ''. "
        "To move a chapter, use --new-time <seconds> instead of --new-title."
    ),
}


def _fix_text(fix: dict[str, Any] | None) -> str:
    if fix is None:
        return ""
    if fix["kind"] == "edit":
        edit = fix["edit"]
        return f"podcast feed {edit['op']} {edit['key']}" + (
            f" {edit['value']}" if edit["op"] == "set" else ""
        )
    if fix["kind"] == "input":
        return f"podcast feed set {fix['key']} <value>"
    return _COMMAND_FIXES.get(fix["command"], "")


def _show_text(view: dict[str, Any]) -> str:
    lines = [f"File: {view['file']}"]
    for scope in ("channel", "item"):
        for key, fact in view[scope].items():
            source = fact["source"]
            if source["kind"] == "pending":
                lines.append(f"{key}: (missing) {source['why']}")
                continue
            note = source.get("rule") or source.get("file") or source.get("from") or source["kind"]
            if source["kind"] == "pinned":
                note = f"{source['by']} pin" + (", changed since" if source["drifted"] else "")
            lines.append(f"{key}: {fact['value']}  [{note}]")
    for name, fact in view["sections"].items():
        lines.append(
            f"{name}: {'(missing) ' + fact['source']['why'] if fact['value'] is None else fact['source'].get('rule') or fact['source']['kind']}"
        )
    source_fixes: dict[str, str] = {}
    for finding in view["findings"]:
        where = f" {finding['platform']}" if finding["platform"] else ""
        fix = _fix_text(finding["fix"])
        if not fix and (source_fix := _SOURCE_FIXES.get(finding["key"])):
            source_fixes[finding["key"]] = source_fix
        lines.append(
            f"{finding['severity']}{where}: {finding['message']}" + (f"  ({fix})" if fix else "")
        )
    lines.extend(source_fixes.values())
    return "\n".join(lines)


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
    service = FeedService(ProjectWorkspace.open(project))
    view = service.read()
    chosen = [
        name
        for name, on in (
            ("json", as_json),
            ("xml", xml),
            ("item", item),
            ("notes", notes),
            ("shows", shows),
        )
        if on
    ]
    if len(chosen) > 1:
        typer.echo("Choose one of --json, --xml, --item, --notes and --shows.", err=True)
        raise typer.Exit(2)
    match chosen:
        case ["json"]:
            typer.echo(json.dumps(view.wire(), indent=2, ensure_ascii=False))
        case ["xml"]:
            typer.echo(service.present("feed_xml"), nl=False)
            blockers = sum(f.severity == "blocker" for f in view.findings)
            if blockers:
                typer.echo(
                    f"Warning: this feed is not valid yet ({blockers} blocker"
                    f"{'' if blockers == 1 else 's'}). Run `podcast feed show` to see them.",
                    err=True,
                )
                raise typer.Exit(1)
        case ["item"]:
            typer.echo(service.present("item_xml"), nl=False)
        case ["notes"]:
            typer.echo(view.notes_html)
        case ["shows"]:
            typer.echo(json.dumps(service.present("show"), indent=2))
        case _:
            typer.echo(_show_text(view.wire()))
    failing = {"blocker", "warn"} if strict else {"blocker"}
    drifted = set(view.drift_detail or ()) if strict else set()
    if check and any(f.severity in failing or f.key in drifted for f in view.findings):
        raise typer.Exit(1)


@feed_app.command("fields")
def feed_fields_cmd(as_json: bool = typer.Option(False, "--json")) -> None:
    """List every listing field, how it is edited and which feed tags it feeds."""
    rows = describe_fields()
    if as_json:
        typer.echo(json.dumps(rows, indent=2))
        return
    for row in rows:
        typer.echo(f"{row['key']}  [{row['scope']}] {row['edit']}\n    {row['help']}")


def _edited(view: Any, key: str) -> str:
    wire = view.wire()
    if key == "show":
        return json.dumps({"key": key, "show": wire["show"]}, indent=2, ensure_ascii=False)
    fact = wire["item"].get(key) or wire["channel"].get(key)
    if fact is None and key.startswith("channel.person["):
        fact = wire["channel"].get("channel.roster")
    elif fact is None and ".person[" in key:
        fact = wire["sections"].get("credits")
    return json.dumps({"key": key, "fact": fact}, indent=2, ensure_ascii=False)


@feed_app.command("set")
def feed_set_cmd(
    key: str = typer.Argument(..., help="A key from `podcast feed fields`"),
    value: str = typer.Argument(..., help="The value, or @file to read it from a file"),
    project: Path = _PROJECT,
) -> None:
    """Pin a listing value: an episode value (item.*) for this episode, a show value (channel.*) for the show.

    The empty string goes back to automatic. `show` links this episode to a show by name,
    creating it when new. Episode values undo with history; show values do not.
    """
    ws = ProjectWorkspace.open(project)
    view = FeedService(ws).set(key, _value(value), _pin_author(ws))
    typer.echo(_edited(view, key))


@feed_app.command("unset")
def feed_unset_cmd(
    key: str = typer.Argument(..., help="A key from `podcast feed fields`"),
    project: Path = _PROJECT,
) -> None:
    """Drop a pin so the value goes back to automatic. A show value is dropped from the show, not undoable."""
    ws = ProjectWorkspace.open(project)
    view = FeedService(ws).unset(key, _pin_author(ws))
    typer.echo(_edited(view, key))


@feed_app.command("write")
def feed_write_cmd(project: Path = _PROJECT) -> None:
    """Write the feed file next to the exported audio. Refused while the feed has a blocker."""
    result = FeedService(ProjectWorkspace.open(project)).write()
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
    status_filter: ProposalStatus | None = None
    if status is not None:
        status_filter = _STATUS_MAP.get(status)
        if status_filter is None:
            raise typer.BadParameter("status must be pending, accepted, or rejected")
    data = GroundedCopyService(ProjectWorkspace.open(project)).list_proposals(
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
    payload: dict[str, Any] = {}
    if from_file is not None:
        try:
            raw_payload = json.loads(from_file.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise CodedValueError(
                f"Cannot read JSON proposal file {from_file}: {exc}",
                code="invalid_input_file",
            ) from exc
        if not isinstance(raw_payload, dict):
            raise CodedValueError(
                "input file must contain a JSON object",
                code="invalid_input_file",
            )
        payload = raw_payload
    show_notes = payload.get("show_notes")
    clip_copy = payload.get("clip_copy")
    if show_notes is not None and not isinstance(show_notes, list):
        raise CodedValueError("'show_notes' must be a JSON list", code="invalid_input_file")
    if clip_copy is not None and not isinstance(clip_copy, list):
        raise CodedValueError("'clip_copy' must be a JSON list", code="invalid_input_file")
    ws = ProjectWorkspace.open(project)
    data = GroundedCopyService(ws).propose(
        show_notes=show_notes,
        clip_copy=clip_copy,
        include_detected_callouts=include_callouts,
        replace_pending=replace_pending,
        author=_pin_author(ws),
    )
    typer.echo(json.dumps(data, indent=2, ensure_ascii=False))


@copy_app.command("check")
def feed_copy_check_cmd(
    project: Path = _PROJECT,
    ids: list[str] | None = typer.Option(None, "--id", help="Proposal id(s) to re-check"),
) -> None:
    """Re-run transcript grounding checks on stored show-note and clip-copy proposals."""
    data = GroundedCopyService(ProjectWorkspace.open(project)).check(ids=ids)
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
    data = GroundedCopyService(ProjectWorkspace.open(project)).decide(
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
    data = GroundedCopyService(ProjectWorkspace.open(project)).decide(reject_ids=ids)
    typer.echo(json.dumps(data, indent=2, ensure_ascii=False))

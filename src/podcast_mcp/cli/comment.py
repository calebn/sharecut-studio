from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import typer

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import CommentService
from podcast_mcp.services.document_sync import DocumentCommandType, submit_host_command_result
from podcast_mcp.util.coded_error import describe_error

comment_app = typer.Typer(help="Timeline review comments and action items.")


def _run_comment_command(
    project: Path, command_type: DocumentCommandType, payload: dict[str, Any]
) -> None:
    try:
        result = submit_host_command_result(project, command_type, payload, client_id="cli")
    except (ValueError, KeyError) as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(result, indent=2))


@comment_app.command("add")
def comment_add_cmd(
    project: Path = typer.Option(..., "--project"),
    body: str = typer.Option(..., "--body"),
    author: str = typer.Option(..., "--author"),
    start: float = typer.Option(..., "--start", help="Timeline start seconds"),
    end: float | None = typer.Option(None, "--end", help="Timeline end (span)"),
    tracks: str | None = typer.Option(
        None, "--tracks", help="Comma-separated track ids (empty = session-wide)"
    ),
    action: list[str] | None = typer.Option(None, "--action", help="Action item text (repeatable)"),
    edit_decision_id: str | None = typer.Option(
        None, "--edit-decision-id", help="Link as the Ask thread for a pending edit"
    ),
) -> None:
    track_ids = [x.strip() for x in tracks.split(",") if x.strip()] if tracks else None
    _run_comment_command(
        project,
        "AddComment",
        {
            "body": body,
            "author": author,
            "timeline_start": start,
            "timeline_end": end,
            "track_ids": track_ids,
            "action_texts": list(action or []),
            "edit_decision_id": edit_decision_id,
        },
    )


@comment_app.command("list")
def comment_list_cmd(
    project: Path = typer.Option(..., "--project"),
    include_resolved: bool = typer.Option(True, "--include-resolved/--open-only"),
    open_actions: bool = typer.Option(
        False, "--open-actions", help="Only comments with incomplete action items"
    ),
    audio_removed_only: bool = typer.Option(
        False, "--audio-removed-only", help="Only comments whose anchored audio was removed"
    ),
) -> None:
    """List timeline comments with live-projected timeline_start/end, audio_removed, and time_mentions."""
    ws = ProjectWorkspace.open(project)
    rows = CommentService(ws).list(
        include_resolved=include_resolved,
        open_actions_only=open_actions,
        audio_removed_only=audio_removed_only,
    )
    typer.echo(json.dumps([r.model_dump() for r in rows], indent=2))


@comment_app.command("get")
def comment_get_cmd(
    project: Path = typer.Option(..., "--project"),
    comment_id: str = typer.Option(..., "--id"),
) -> None:
    """Fetch one comment with live-projected timeline_start/end, audio_removed, and time_mentions."""
    ws = ProjectWorkspace.open(project)
    try:
        comment = CommentService(ws).get(comment_id)
    except KeyError as exc:
        typer.echo(describe_error(exc), err=True)
        raise typer.Exit(1) from exc
    typer.echo(json.dumps(comment.model_dump(), indent=2))


@comment_app.command("update")
def comment_update_cmd(
    project: Path = typer.Option(..., "--project"),
    comment_id: str = typer.Option(..., "--id"),
    body: str | None = typer.Option(None, "--body"),
    start: float | None = typer.Option(None, "--start", help="Live timeline start seconds"),
    end: float | None = typer.Option(None, "--end", help="Live timeline end seconds"),
    tracks: str | None = typer.Option(None, "--tracks", help="Comma-separated track ids"),
) -> None:
    """Update comment body, tracks, and/or live timeline anchor (refreshes root time_mentions)."""
    track_ids = [x.strip() for x in tracks.split(",") if x.strip()] if tracks is not None else None
    _run_comment_command(
        project,
        "UpdateComment",
        {
            "comment_id": comment_id,
            "body": body,
            "track_ids": track_ids,
            "timeline_start": start,
            "timeline_end": end,
        },
    )


@comment_app.command("add-action")
def comment_add_action_cmd(
    project: Path = typer.Option(..., "--project"),
    comment_id: str = typer.Option(..., "--id"),
    text: str = typer.Option(..., "--text"),
) -> None:
    _run_comment_command(
        project,
        "AddAction",
        {"comment_id": comment_id, "text": text},
    )


@comment_app.command("reply")
def comment_reply_cmd(
    project: Path = typer.Option(..., "--project"),
    comment_id: str = typer.Option(..., "--id"),
    body: str = typer.Option(..., "--body"),
    author: str = typer.Option(..., "--author"),
) -> None:
    """Append a flat reply (extracts source-anchored time_mentions from reply timestamps)."""
    _run_comment_command(
        project,
        "AddReply",
        {"comment_id": comment_id, "body": body, "author": author},
    )


@comment_app.command("resolve")
def comment_resolve_cmd(
    project: Path = typer.Option(..., "--project"),
    comment_id: str = typer.Option(..., "--id"),
    by: str = typer.Option(..., "--by"),
    unresolved: bool = typer.Option(False, "--unresolved"),
) -> None:
    _run_comment_command(
        project,
        "ResolveComment",
        {"comment_id": comment_id, "by": by, "resolved": not unresolved},
    )


@comment_app.command("done")
def comment_done_cmd(
    project: Path = typer.Option(..., "--project"),
    comment_id: str = typer.Option(..., "--id"),
    action_id: str = typer.Option(..., "--action-id"),
    by: str = typer.Option(..., "--by"),
    undone: bool = typer.Option(False, "--undone"),
) -> None:
    _run_comment_command(
        project,
        "SetActionDone",
        {
            "comment_id": comment_id,
            "action_id": action_id,
            "by": by,
            "done": not undone,
        },
    )


@comment_app.command("delete")
def comment_delete_cmd(
    project: Path = typer.Option(..., "--project"),
    comment_id: str = typer.Option(..., "--id"),
) -> None:
    _run_comment_command(
        project,
        "DeleteComment",
        {"comment_id": comment_id},
    )

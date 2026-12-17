from __future__ import annotations

from mcp.server import MCPServer

from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import CommentService
from podcast_mcp.services.document_sync import submit_host_command_result


def add_comment_tool(
    project_path: str,
    body: str,
    author: str,
    timeline_start: float,
    timeline_end: float | None = None,
    track_ids: list[str] | None = None,
    action_texts: list[str] | None = None,
    edit_decision_id: str | None = None,
) -> str:
    """Add a timeline review comment (instant or span).

    Times are **timeline seconds** (session/deliverable clock), like chapters -
    not source-media time. Use search_transcript_tool's timeline_start/end when
    anchoring to dialogue. Anchors ``source_anchors`` against underlying audio so
    live ``timeline_start``/``timeline_end`` track edits (and mark ``audio_removed``
    if cut), and extracts source-anchored ``time_mentions`` from standalone
    ``m:ss`` / ``h:mm:ss`` timestamps in ``body``. track_ids / action_texts are
    optional string lists. Empty track_ids = session-wide. Undoable via history.
    Pass edit_decision_id to open the single Ask thread for a pending cut
    (unique per decision; later notes must use add_comment_reply_tool).
    """
    return to_json(
        submit_host_command_result(
            project_path,
            "AddComment",
            {
                "body": body,
                "author": author,
                "timeline_start": timeline_start,
                "timeline_end": timeline_end,
                "track_ids": track_ids,
                "action_texts": action_texts,
                "edit_decision_id": edit_decision_id,
            },
        )
    )


def list_comments_tool(
    project_path: str,
    include_resolved: bool = True,
    open_actions_only: bool = False,
    audio_removed_only: bool = False,
) -> str:
    """List timeline review comments projected onto the live timeline, sorted by timeline_start.

    Pass include_resolved=false for an agent work queue, open_actions_only=true
    for incomplete action items, or audio_removed_only=true for comments whose
    anchored audio was removed by cuts. Each row returns live-projected
    timeline_start/timeline_end, audio_removed, and live time_mentions across both
    comment bodies and replies, alongside id, body, author, track_ids,
    action_items, replies, and resolved_*.
    """
    ws = ProjectWorkspace.open(project_path)
    return to_json(
        CommentService(ws).list(
            include_resolved=include_resolved,
            open_actions_only=open_actions_only,
            audio_removed_only=audio_removed_only,
        )
    )


def get_comment_tool(project_path: str, comment_id: str) -> str:
    """Fetch one timeline comment by id, projected onto the live timeline.

    Returns live-projected timeline_start/timeline_end, audio_removed, and live
    time_mentions (across both comment body and replies), plus full action_items,
    replies, and resolve metadata.
    """
    ws = ProjectWorkspace.open(project_path)
    return to_json(CommentService(ws).get(comment_id))


def update_comment_tool(
    project_path: str,
    comment_id: str,
    body: str | None = None,
    track_ids: list[str] | None = None,
    timeline_start: float | None = None,
    timeline_end: float | None = None,
) -> str:
    """Update comment body, tracks, and/or timeline anchor. Times are timeline seconds.

    Updating ``body`` refreshes root ``time_mentions`` while keeping reply
    mentions; changing ``timeline_start``/``timeline_end`` or ``track_ids``
    re-anchors ``source_anchors``. ``track_ids=[]`` makes the comment
    session-wide; omit it to keep the tracks. Returns live-projected fields.
    """
    return to_json(
        submit_host_command_result(
            project_path,
            "UpdateComment",
            {
                "comment_id": comment_id,
                "body": body,
                "track_ids": track_ids,
                "timeline_start": timeline_start,
                "timeline_end": timeline_end,
            },
        )
    )


def resolve_comment_tool(
    project_path: str,
    comment_id: str,
    by: str,
    resolved: bool = True,
) -> str:
    """Mark a comment resolved (or reopen with resolved=false).

    Always pass by= identity (e.g. \"agent\" or the human name). Records
    resolved_by / resolved_at and returns live-projected timeline_start,
    timeline_end, audio_removed, and time_mentions. Prefer resolving after
    action items are done.
    """
    return to_json(
        submit_host_command_result(
            project_path,
            "ResolveComment",
            {"comment_id": comment_id, "by": by, "resolved": resolved},
        )
    )


def add_comment_action_tool(
    project_path: str,
    comment_id: str,
    text: str,
) -> str:
    """Append an action item TODO to an existing comment."""
    return to_json(
        submit_host_command_result(
            project_path,
            "AddAction",
            {"comment_id": comment_id, "text": text},
        )
    )


def add_comment_reply_tool(
    project_path: str,
    comment_id: str,
    body: str,
    author: str,
) -> str:
    """Append a flat reply under an existing timeline comment (threaded discussion).

    Extracts source-anchored ``time_mentions`` from standalone ``m:ss`` /
    ``h:mm:ss`` timestamps in ``body`` and includes them on ``time_mentions``
    when present alongside ``comment_id`` and ``reply``.
    """
    return to_json(
        submit_host_command_result(
            project_path,
            "AddReply",
            {"comment_id": comment_id, "body": body, "author": author},
        )
    )


def set_comment_action_done_tool(
    project_path: str,
    comment_id: str,
    action_id: str,
    by: str,
    done: bool = True,
) -> str:
    """Check or uncheck a comment action item; records completed_by / completed_at.

    Agents should pass by=\"agent\" (or a stable agent label) when finishing work.
    """
    return to_json(
        submit_host_command_result(
            project_path,
            "SetActionDone",
            {
                "comment_id": comment_id,
                "action_id": action_id,
                "by": by,
                "done": done,
            },
        )
    )


def delete_comment_tool(project_path: str, comment_id: str) -> str:
    """Delete a timeline review comment (undoable via history)."""
    return to_json(
        submit_host_command_result(
            project_path,
            "DeleteComment",
            {"comment_id": comment_id},
        )
    )


def register(mcp: MCPServer) -> None:
    """Register comment tools on the MCP server."""
    for fn in (
        add_comment_tool,
        list_comments_tool,
        get_comment_tool,
        update_comment_tool,
        resolve_comment_tool,
        add_comment_action_tool,
        add_comment_reply_tool,
        set_comment_action_done_tool,
        delete_comment_tool,
    ):
        mcp.tool()(fn)

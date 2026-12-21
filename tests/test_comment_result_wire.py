"""The comment CLI and document-sync handlers keep their JSON shape (#1811)."""

from __future__ import annotations

import json
from typing import Any

from typer.testing import CliRunner

from actors import CLI_PERSON
from podcast_mcp.cli.comment import comment_app
from podcast_mcp.models.actor import acting_as
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync.registry import COMMANDS


def _cli(project, *args: str) -> Any:
    with acting_as(CLI_PERSON):
        result = CliRunner().invoke(comment_app, [*args, "--project", str(project)])
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


def test_comment_cli_prints_plain_json_for_every_command(minimal_project):
    added = _cli(
        minimal_project,
        "add",
        "--body",
        "Café levels",
        "--author",
        "agent",
        "--start",
        "1.0",
        "--action",
        "Normalize",
    )
    cid = added["id"]
    aid = added["action_items"][0]["id"]
    assert added["body"] == "Café levels"

    assert [c["id"] for c in _cli(minimal_project, "list")] == [cid]
    assert _cli(minimal_project, "get", "--id", cid)["id"] == cid
    assert _cli(minimal_project, "update", "--id", cid, "--body", "Edited")["body"] == "Edited"

    new_action = _cli(minimal_project, "add-action", "--id", cid, "--text", "Trim")
    assert set(new_action) == {"comment_id", "action_item"}
    assert new_action["comment_id"] == cid
    assert new_action["action_item"]["text"] == "Trim"

    reply = _cli(minimal_project, "reply", "--id", cid, "--body", "On it", "--author", "bot")
    assert set(reply) == {"comment_id", "reply"}
    assert reply["comment_id"] == cid
    assert reply["reply"]["author"] == "bot"

    resolved = _cli(minimal_project, "resolve", "--id", cid, "--by", "agent")
    assert resolved["resolved"] is True

    done = _cli(minimal_project, "done", "--id", cid, "--action-id", aid, "--by", "agent")
    assert set(done) == {"comment_id", "action_item"}
    assert done["comment_id"] == cid
    assert done["action_item"]["done"] is True

    assert _cli(minimal_project, "delete", "--id", cid) == {"deleted": True, "id": cid}


def test_comment_sync_handlers_return_plain_dicts(minimal_project):
    ws = ProjectWorkspace.open(minimal_project)

    added = COMMANDS["AddComment"].handler(
        ws,
        {"body": "Hello", "author": "a", "timeline_start": 1.0, "action_texts": ["Fix"]},
    )
    assert isinstance(added, dict)
    cid = added["id"]
    aid = added["action_items"][0]["id"]

    updated = COMMANDS["UpdateComment"].handler(ws, {"comment_id": cid, "body": "Upd"})
    assert isinstance(updated, dict)
    assert updated["body"] == "Upd"

    resolved = COMMANDS["ResolveComment"].handler(ws, {"comment_id": cid, "by": "a"})
    assert isinstance(resolved, dict)
    assert resolved["resolved"] is True

    reply = COMMANDS["AddReply"].handler(ws, {"comment_id": cid, "body": "r", "author": "a"})
    assert isinstance(reply, dict)
    assert reply["comment_id"] == cid
    assert reply["reply"]["body"] == "r"

    new_action = COMMANDS["AddAction"].handler(ws, {"comment_id": cid, "text": "More"})
    assert isinstance(new_action, dict)
    assert new_action["comment_id"] == cid
    assert new_action["action_item"]["text"] == "More"

    done = COMMANDS["SetActionDone"].handler(ws, {"comment_id": cid, "action_id": aid, "by": "a"})
    assert isinstance(done, dict)
    assert done["comment_id"] == cid
    assert done["action_item"]["done"] is True

    deleted = COMMANDS["DeleteComment"].handler(ws, {"comment_id": cid})
    assert deleted == {"deleted": True, "id": cid}


def test_comment_reply_result_omits_empty_and_emits_populated_time_mentions() -> None:
    from podcast_mcp.models.comment_anchors import CommentSourceAnchor, CommentTimeMention
    from podcast_mcp.models.comment_parts import CommentReply
    from podcast_mcp.services.document.comment_results import CommentReplyResult

    reply = CommentReply(
        id="r1", body="Check 0:02", author="bot", created_at="2026-12-17T00:00:00Z"
    )
    empty = CommentReplyResult(comment_id="c1", reply=reply)
    assert set(empty.model_dump()) == {"comment_id", "reply"}

    mention = CommentTimeMention(
        char_start=6,
        char_end=10,
        original_text="0:02",
        reply_id="r1",
        timeline_sec=2.0,
        source_anchors=[CommentSourceAnchor(track_id="host", source_start=2.0)],
    )
    populated = CommentReplyResult(comment_id="c1", reply=reply, time_mentions=[mention])
    dumped = populated.model_dump()
    assert set(dumped) == {"comment_id", "reply", "time_mentions"}
    assert dumped["time_mentions"][0]["original_text"] == "0:02"
    schema = CommentReplyResult.model_json_schema(mode="serialization")
    assert set(schema["properties"]) == {"comment_id", "reply", "time_mentions"}


def test_comment_cli_list_audio_removed_only_default_wire(minimal_project):
    added = _cli(
        minimal_project,
        "add",
        "--body",
        "Plain note without timestamps",
        "--author",
        "agent",
        "--start",
        "1.0",
    )
    assert "time_mentions" not in added
    assert "audio_removed" not in added
    assert "source_anchors" not in added
    assert _cli(minimal_project, "list", "--audio-removed-only") == []

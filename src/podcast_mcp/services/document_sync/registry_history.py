from __future__ import annotations

from podcast_mcp.models.agent_policy import Allow
from podcast_mcp.services.collaboration import ReviewRole
from podcast_mcp.services.document_sync import payloads_history as p
from podcast_mcp.services.document_sync.command_spec import (
    GENERIC_CLI,
    GENERIC_MCP,
    GUI_SENT,
    HOLD,
    MOVES_HEAD,
    OWN_HEAD_STEP,
    OWN_SNAPSHOT,
    CommandSpec,
    named,
)
from podcast_mcp.services.document_sync.handlers import history

GO_BACK_HOST_ONLY = "going back to an earlier point rewinds other people's steps; share guests undo and redo only their own edits"
SNAPSHOT_HOST_ONLY = (
    "manual history checkpoints belong to the host's history log, which share guests never read"
)

HISTORY_COMMAND_SPECS: dict[str, CommandSpec] = {
    "UndoHistory": CommandSpec(
        payload=p.UndoHistoryPayload,
        handler=history.undo_history,
        reads_originals=True,
        guest=ReviewRole.EDITOR,
        gui=GUI_SENT,
        mcp=named("history_undo"),
        cli=named("podcast undo"),
        agent=MOVES_HEAD,
        agent_off=OWN_HEAD_STEP,
    ),
    "RedoHistory": CommandSpec(
        payload=p.RedoHistoryPayload,
        handler=history.redo_history,
        reads_originals=True,
        guest=ReviewRole.EDITOR,
        gui=GUI_SENT,
        mcp=named("history_redo"),
        cli=named("podcast redo"),
        agent=MOVES_HEAD,
        agent_off=OWN_HEAD_STEP,
    ),
    "RestoreHistory": CommandSpec(
        payload=p.RestoreHistoryPayload,
        handler=history.restore_history,
        host_only_reason=GO_BACK_HOST_ONLY,
        gui=GUI_SENT,
        mcp=named("history_restore_tool", GENERIC_MCP),
        cli=named("podcast history restore", GENERIC_CLI),
        agent=MOVES_HEAD,
    ),
    "SaveSnapshot": CommandSpec(
        payload=p.SaveSnapshotPayload,
        handler=history.save_snapshot,
        host_only_reason=SNAPSHOT_HOST_ONLY,
        gui=GUI_SENT,
        mcp=named("history_snapshot_save_tool", GENERIC_MCP),
        cli=named("podcast history snapshot save", GENERIC_CLI),
        agent=Allow("protective; a checkpoint changes nothing"),
    ),
    "RenameSnapshot": CommandSpec(
        payload=p.RenameSnapshotPayload,
        handler=history.rename_snapshot,
        host_only_reason=SNAPSHOT_HOST_ONLY,
        gui=GUI_SENT,
        mcp=named("history_snapshot_rename_tool", GENERIC_MCP),
        cli=named("podcast history snapshot rename", GENERIC_CLI),
        agent=HOLD,
        agent_off=OWN_SNAPSHOT,
    ),
    "DeleteSnapshot": CommandSpec(
        payload=p.DeleteSnapshotPayload,
        handler=history.delete_snapshot,
        host_only_reason=SNAPSHOT_HOST_ONLY,
        gui=GUI_SENT,
        mcp=named("history_snapshot_delete_tool", GENERIC_MCP),
        cli=named("podcast history snapshot delete", GENERIC_CLI),
        agent=HOLD,
        agent_off=OWN_SNAPSHOT,
    ),
    "UndeleteSnapshot": CommandSpec(
        payload=p.UndeleteSnapshotPayload,
        handler=history.undelete_snapshot,
        host_only_reason=SNAPSHOT_HOST_ONLY,
        gui=GUI_SENT,
        mcp=named("history_snapshot_undelete_tool", GENERIC_MCP),
        cli=named("podcast history snapshot undelete", GENERIC_CLI),
        agent=HOLD,
    ),
}

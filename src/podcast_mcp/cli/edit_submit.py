"""Shared CLI document-command submission helper for ``podcast edit`` subcommands."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import podcast_mcp.services.document_sync as document_sync
from podcast_mcp.cli.cut_speech import cli_actor
from podcast_mcp.models.actor import Intent


def cli_submit(
    project: Path,
    command_type: document_sync.DocumentCommandType,
    payload: dict[str, Any],
    *,
    intent: Intent | None = None,
) -> dict[str, Any]:
    """Submit a host document command on behalf of the CLI actor and unwrap its result dict."""
    return dict(
        document_sync.submit_host_command_result(
            project,
            command_type,
            payload,
            client_id=cli_actor(),
            intent=intent,
        )
    )

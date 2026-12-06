"""Token-scoped context for capability-filtered remote MCP."""

from __future__ import annotations

from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import open_share_workspace, share_allows_mcp, share_author
from podcast_mcp.util.coded_error import CodedPermissionError

_current: ContextVar[RemoteMcpContext | None] = ContextVar("remote_mcp_context", default=None)


@dataclass(frozen=True)
class RemoteMcpContext:
    """Bound share identity for a remote MCP session (project path is internal-only)."""

    token: str
    capabilities: list[str]
    workspace: ProjectWorkspace
    # ``EditDecision.author`` stamped on this share's edits (``share_author``).
    author: str
    row: Mapping[str, Any] | None = None

    @property
    def project_path(self) -> str:
        """Host filesystem path - never expose to MCP clients."""
        return str(self.workspace.path)


def resolve_remote_mcp_context(token: str) -> RemoteMcpContext:
    """Resolve share → workspace; require ``mcp`` capability."""
    if not share_allows_mcp(token):
        raise CodedPermissionError("share does not allow mcp", code="share_capability_required")
    row, ws = open_share_workspace(token)
    caps = list(row.get("capabilities") or [])
    return RemoteMcpContext(
        token=token, capabilities=caps, workspace=ws, author=share_author(row), row=row
    )


def set_remote_mcp_context(ctx: RemoteMcpContext | None) -> None:
    _current.set(ctx)


def get_remote_mcp_context() -> RemoteMcpContext:
    ctx = _current.get()
    if ctx is None:
        raise RuntimeError("remote MCP context not set")
    return ctx


def clear_remote_mcp_context() -> None:
    _current.set(None)

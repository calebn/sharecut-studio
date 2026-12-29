"""Capability and share-scope guards shared across guest MCP tool modules."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.services.collaboration import (
    SHARE_KIND_REVIEW,
    lookup_share,
    require_share_edit,
)
from podcast_mcp.services.remote_mcp.allowlist import context_tool_allowed
from podcast_mcp.services.remote_mcp.context import RemoteMcpContext, get_remote_mcp_context
from podcast_mcp.util.coded_error import CodedPermissionError


def require_tool(name: str, *, context: RemoteMcpContext | None = None) -> None:
    """Raise ``CodedPermissionError`` when the active share denies *name*."""
    ctx = get_remote_mcp_context() if context is None else context
    if not context_tool_allowed(ctx, name):
        msg = f"share capabilities do not allow tool: {name}"
        raise CodedPermissionError(msg, code="share_capability_required")


def fresh_share_row(ctx: RemoteMcpContext) -> Mapping[str, Any] | None:
    """Look up the latest registry row for *ctx* (or fall back to the cached row)."""
    token = getattr(ctx, "token", None)
    return lookup_share(token, kind=SHARE_KIND_REVIEW) if token else getattr(ctx, "row", None)


def require_live_edit_share(ctx: RemoteMcpContext) -> tuple[Mapping[str, Any] | None, Any]:
    """Validate that *ctx* refers to an active, unpaused, non-frozen edit share."""
    token = getattr(ctx, "token", None)
    if not token:
        return getattr(ctx, "row", None), ctx.workspace
    return require_share_edit(token)

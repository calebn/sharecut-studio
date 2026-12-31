"""Document-plane podcast listing handlers: pins are undoable like any episode edit."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import FeedService


def _seen(p: Mapping[str, Any]) -> str | None:
    """The digest that ``digest_feed_baseline`` left in the payload."""
    expected = p.get("expected")
    return None if expected is None else str(expected["digest"])


def set_feed_field(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return (
        FeedService(ws)
        .set_field(str(p["key"]), p["value"], p.get("by", "person"), seen=_seen(p))
        .model_dump()
    )


def clear_feed_field(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return FeedService(ws).clear_field(str(p["key"]), seen=_seen(p)).model_dump()


def set_feed_show(ws: ProjectWorkspace, p: dict[str, Any]) -> Mapping[str, Any]:
    return FeedService(ws).set_show_link(p["show_id"]).model_dump()

"""A link whose expiry has passed. The app refuses to make one, so time is moved for it."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.collaboration.review_shares import shares_path
from podcast_mcp.services.collaboration.share_registry import get_share_registry
from podcast_mcp.services.collaboration.share_rows import read_rows, save_rows


def let_expire(project: EpisodeProject, share: Mapping[str, Any]) -> str:
    """End *share* an hour ago in the registry and in the episode's list; return its token."""
    past = (datetime.now(UTC) - timedelta(hours=1)).isoformat()
    get_share_registry()._conn.execute(
        "UPDATE active_shares SET expires_at = ? WHERE token = ?", (past, share["token"])
    )
    path = shares_path(project)
    rows = read_rows(path)
    for row in rows:
        if row["id"] == share["id"]:
            row["expires_at"] = past
    save_rows(path, rows)
    return str(share["token"])

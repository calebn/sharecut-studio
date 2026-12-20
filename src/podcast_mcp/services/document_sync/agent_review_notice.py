"""Host-only notice of the last change to ``meta.agent_review`` and who made it.

The journal row of the last ``SetAgentReview`` that changed something names the actor kind,
the surface and the time. The project file can also be rewritten outside ShareCut, and the
gate adopts that value with no row. So the notice trusts a row only while the current value
equals the value that row set (no row means the default); any other value was adopted from
the file and reads ``{at: None, actor_kind: "unknown", surface: "file"}``. A file write that
restores the value the last row set cannot be told apart from that row.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.document_sync.service import document_db_path
from podcast_mcp.services.session_sync import cached_sync_store_if_exists
from podcast_mcp.util.workspace_admission import project_ref

DEFAULT_AGENT_REVIEW = "required"
_SURFACE_OF_ROLE = {"viewer": "studio", "cli": "cli"}
_FROM_THE_FILE = {"at": None, "actor_kind": "unknown", "surface": "file"}


def agent_review_changed(project: EpisodeProject) -> dict[str, Any] | None:
    """Who last changed ``agent_review`` and when, or ``None`` while it is still the default."""
    store = cached_sync_store_if_exists(
        document_db_path(project), workspace_ref=project_ref(project)
    )
    row = store.last_command_of_type("SetAgentReview") if store is not None else None
    current = project.meta.agent_review
    if row is None:
        return None if current == DEFAULT_AGENT_REVIEW else dict(_FROM_THE_FILE)
    result = row["payload"].get("result") or {}
    if result.get("agent_review") != current:
        return dict(_FROM_THE_FILE)
    audit: Mapping[str, Any] = row.get("audit") or {}
    return {
        "at": datetime.fromtimestamp(row["ts_ns"] / 1e9, tz=UTC).isoformat(),
        "actor_kind": audit.get("actor_kind") or "unknown",
        "surface": _SURFACE_OF_ROLE.get(row["role"], "unknown"),
    }

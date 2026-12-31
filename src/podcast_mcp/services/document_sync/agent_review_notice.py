"""Host-only notice of the last change to ``meta.agent_review`` and who made it.

The journal row of the last ``SetAgentReview`` that changed something names the actor kind,
the surface and the time. The project file can also be rewritten outside ShareCut, and the
gate adopts that value with no row. So the notice trusts a row only while the current value
equals the value that row set; any other value was adopted from
the file and reads ``{at: None, actor_kind: "unknown", surface: "file"}``. With no row there is
nothing to compare, so there is no notice: an older episode, or a copy of one, can hold
``required`` with no journal. It compares only the current value with that row, so a file write
that is reverted before the next view leaves no notice, even if agents applied edits in between,
and a file write that restores the row's value reads as that row. An unreadable journal reads
``surface: "unknown"`` unless the value is the default.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from typing_extensions import TypedDict

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.document_sync.journal_file import open_existing_journal
from podcast_mcp.services.document_sync.service import document_db_path
from podcast_mcp.services.session_sync import (
    JournalCommandRow,
    best_effort_meta,
)
from podcast_mcp.util.workspace_admission import project_ref

DEFAULT_AGENT_REVIEW = "off"
_SURFACE_OF_ROLE = {"viewer": "studio", "cli": "cli"}


class AgentReviewNotice(TypedDict):
    at: str | None
    actor_kind: str
    surface: str


_FROM_THE_FILE = AgentReviewNotice(at=None, actor_kind="unknown", surface="file")
_UNREADABLE = AgentReviewNotice(at=None, actor_kind="unknown", surface="unknown")


def agent_review_changed(project: EpisodeProject) -> AgentReviewNotice | None:
    """Who last changed ``agent_review`` and when, or ``None`` while it is still the default."""
    db_path = document_db_path(project)

    def read() -> tuple[bool, JournalCommandRow | None]:
        store = open_existing_journal(db_path, project_ref(project))
        return True, store.last_command_of_type("SetAgentReview") if store else None

    unread: tuple[bool, JournalCommandRow | None] = (False, None)
    read_ok, row = best_effort_meta(read, unread, what="agent review notice", path=db_path)
    current = project.meta.agent_review
    if not read_ok:
        return None if current == DEFAULT_AGENT_REVIEW else _UNREADABLE.copy()
    if row is None:
        return None
    result = row["payload"].get("result") or {}
    if result.get("agent_review") != current:
        return _FROM_THE_FILE.copy()
    audit: Mapping[str, Any] = row.get("audit") or {}
    return AgentReviewNotice(
        at=datetime.fromtimestamp(row["ts_ns"] / 1e9, tz=UTC).isoformat(),
        actor_kind=audit.get("actor_kind") or "unknown",
        surface=_SURFACE_OF_ROLE.get(row["role"], "unknown"),
    )

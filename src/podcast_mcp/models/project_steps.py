"""Migration steps that rewrite stored values, one function per format step."""

from __future__ import annotations

from typing import Any

from podcast_mcp.edits.edit_reasons import AGENT_SUGGEST_REASON, GUEST_SUGGEST_REASON
from podcast_mcp.models.actor import agent_slug_of


def agent_suggestions_to_agent_reason(data: dict[str, Any]) -> None:
    """2.23 to 2.24: an agent's ``guest:suggest`` edit reason becomes ``agent:suggest`` (#3125)."""
    editorial = data.get("editorial")
    decisions = editorial.get("edit_decisions") if isinstance(editorial, dict) else None
    for decision in decisions if isinstance(decisions, list) else ():
        if not isinstance(decision, dict) or decision.get("reason") != GUEST_SUGGEST_REASON:
            continue
        author = decision.get("author")
        if isinstance(author, str) and agent_slug_of(author) is not None:
            decision["reason"] = AGENT_SUGGEST_REASON

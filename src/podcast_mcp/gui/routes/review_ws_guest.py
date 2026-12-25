"""Types for one guest's ``daw_ws``; ``review_share`` serves the route."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from podcast_mcp.gui.routes.guest_ws_common import GuestWsConnection
from podcast_mcp.services.app import ProjectWorkspace


@dataclass(frozen=True)
class GuestAdmission:
    """An admitted guest link: its row, project, identity and concurrency slot."""

    row: Mapping[str, Any]
    ws_proj: ProjectWorkspace
    share_id: str
    viewer: str
    conn: GuestWsConnection

"""Host-facing fields of a share row."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any, cast

from podcast_mcp.config.runtime import ready_relay_config
from podcast_mcp.services.collaboration import share_results as _sr
from podcast_mcp.services.collaboration.share_capabilities import (
    CAP_MCP,
    guest_mode,
    has_capability,
    review_role_for_capabilities,
)
from podcast_mcp.services.collaboration.share_registry import (
    SHARE_KIND_RECORD,
    SHARE_KIND_REVIEW,
    share_is_usable,
)
from podcast_mcp.util.mcp_profiles import mcp_url_query_suffix

log = logging.getLogger("podcast_mcp.services.collaboration.share")


_NOT_SET_UP_MESSAGE = (
    "Online sharing isn't set up on this computer, so guests outside this network can't "
    "open this link yet. How to set it up is in docs/host-online-relay.md."
)


def online_sharing_warnings() -> list[_sr.ShareWarning]:
    """Never raises, so a failed check cannot block the mint."""
    try:
        ready = ready_relay_config() is not None
    except Exception:
        log.debug("online sharing check failed; skipping warning", exc_info=True)
        return []
    if not ready:
        return [{"code": "online_sharing_not_set_up", "message": _NOT_SET_UP_MESSAGE}]
    try:
        from podcast_mcp.services.collaboration.share_delivery import relay_capacity_report

        capacity = relay_capacity_report()
        if capacity["at_capacity"]:
            return [{"code": "relay_at_capacity", "message": capacity["summary"]}]
    except Exception:
        log.debug("relay capacity check failed; skipping warning", exc_info=True)
    return []


_DEFAULT_SHARE_ORIGIN = "http://127.0.0.1:8765"


def present_share(
    row: Mapping[str, Any],
    *,
    public_base_url: str | None = None,
    version_label: str | None = None,
    invite_closed: bool | None = None,
    older: bool | None = None,
) -> _sr.PresentedShare:
    """Add host-facing url / role fields to a sidecar or create row."""
    base = (public_base_url or _DEFAULT_SHARE_ORIGIN).rstrip("/")
    token = str(row.get("token") or "")
    caps = row.get("capabilities")
    cap_list = caps if isinstance(caps, list) else None
    kind = str(row.get("kind") or SHARE_KIND_REVIEW)
    prefix = "rec" if kind == SHARE_KIND_RECORD else "r"
    tracked = kind == SHARE_KIND_REVIEW and bool(row.get("deliver_listen"))
    presented = {
        **row,
        "url": f"{base}/{prefix}/{token}" if token else None,
        "kind": kind,
        "record_role": row.get("role") if kind == SHARE_KIND_RECORD else None,
        "session_id": row.get("session_id") if kind == SHARE_KIND_RECORD else None,
        "guest_mode": guest_mode(cap_list) if kind == SHARE_KIND_REVIEW else None,
        "docs_role": review_role_for_capabilities(cap_list) if kind == SHARE_KIND_REVIEW else None,
        "mcp_url": (
            f"{base}/mcp/{token}/mcp{mcp_url_query_suffix(row.get('mcp_profile'))}"
            if (kind == SHARE_KIND_REVIEW and token and has_capability(cap_list, CAP_MCP))
            else None
        ),
        "usable": share_is_usable(row),
        "invite_closed": invite_closed,
        "tracked": tracked,
        "older": bool(older) if tracked and older is not None else False,
    }
    presented.pop("project_workspace", None)
    presented.pop("room_not_restorable", None)
    if version_label is not None:
        presented["review_version_label"] = version_label
    return cast(_sr.PresentedShare, presented)

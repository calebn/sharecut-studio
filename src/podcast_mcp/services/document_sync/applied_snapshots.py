"""Host and optional guest applied delta snapshot assembly for DocumentSyncService."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from podcast_mcp.services.document_sync.projection_types import ViewProjection
from podcast_mcp.services.document_sync.service_results import (
    DocumentCommandSnapshot,
    DocumentDeltaSnapshot,
    DocumentResyncSnapshot,
)

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class AppliedSnapshots:
    """Host and optional guest/frozen snapshots produced for one applied command."""

    api_snap: DocumentCommandSnapshot
    guest_snapshot: DocumentDeltaSnapshot | DocumentResyncSnapshot | None = None
    frozen_snapshot: dict[str, Any] | None = None


def has_guest_listeners(hub: Any, key: str) -> bool:
    """Return whether *hub* has non-host subscribers on *key* (fail-closed if unsupported)."""
    check = getattr(hub, "has_guest_listeners", None)
    return True if not callable(check) else bool(check(key))


def build_applied_snapshots(
    before: Mapping[str, Any],
    api_snap: Mapping[str, Any],
    *,
    snap_proj: str,
    server_seq: int,
    need_guest_snapshot: bool,
    delta_fn: Callable[..., DocumentDeltaSnapshot | DocumentResyncSnapshot],
) -> AppliedSnapshots:
    """Build host delta and, when needed, sanitized guest delta and frozen comment snapshot."""
    guest_before: dict[str, Any] | None = None
    guest_after: dict[str, Any] | None = None
    if need_guest_snapshot:
        from podcast_mcp.services.collaboration import sanitize_guest_document_event

        guest_before = sanitize_guest_document_event({"snapshot": before})["snapshot"]
        guest_after = sanitize_guest_document_event({"snapshot": api_snap})["snapshot"]
    guest_snapshot: DocumentDeltaSnapshot | DocumentResyncSnapshot | None = None
    frozen_snapshot: dict[str, Any] | None = None
    try:
        if guest_before is not None and guest_after is not None:
            guest_snapshot = delta_fn(guest_before, guest_after, snap_proj, audience="guest")
        host_delta = delta_fn(before, api_snap, snap_proj)
    except (KeyError, TypeError, ValueError):
        log.warning("Document delta construction failed; requesting recovery", exc_info=True)
        resync: DocumentResyncSnapshot = {"server_seq": server_seq, "resync": True}
        return AppliedSnapshots(
            api_snap=resync,
            guest_snapshot=resync if need_guest_snapshot else None,
        )
    if (
        guest_before is not None
        and guest_after is not None
        and (
            snap_proj == ViewProjection.COMMENTS.value
            or guest_before.get("comments") != guest_after.get("comments")
        )
    ):
        frozen_snapshot = {
            k: v for k, v in guest_after.items() if k not in ("project", "patch", "delta")
        }
    return AppliedSnapshots(
        api_snap=host_delta,
        guest_snapshot=guest_snapshot,
        frozen_snapshot=frozen_snapshot,
    )

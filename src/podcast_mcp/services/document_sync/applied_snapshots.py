"""Host and optional guest applied delta snapshot assembly for DocumentSyncService."""

from __future__ import annotations

import json
import logging
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, cast

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.document_sync.projection_delta import diff_projection
from podcast_mcp.services.document_sync.projection_types import ViewProjection
from podcast_mcp.services.document_sync.service_results import (
    DocumentCommandSnapshot,
    DocumentDeltaPayload,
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
    project: EpisodeProject,
) -> AppliedSnapshots:
    """Build host delta and, when needed, sanitized guest delta and frozen comment snapshot."""
    guest_before: dict[str, Any] | None = None
    guest_after: dict[str, Any] | None = None
    if need_guest_snapshot:
        from podcast_mcp.services.collaboration import sanitize_guest_document_event, unlink_edits

        guest_before = sanitize_guest_document_event({"snapshot": unlink_edits(project, before)})[
            "snapshot"
        ]
        guest_after = sanitize_guest_document_event({"snapshot": unlink_edits(project, api_snap)})[
            "snapshot"
        ]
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


def _projected_state(snapshot: Mapping[str, Any]) -> Mapping[str, Any]:
    view = dict(snapshot.get("project") or snapshot.get("patch") or {})
    for key in ("comments", "history"):
        if key in snapshot:
            view[key] = snapshot[key]
    return view


def _delta_snapshot(
    before: Mapping[str, Any],
    after: Mapping[str, Any],
    projection: str,
    *,
    audience: str = "host",
) -> DocumentDeltaSnapshot | DocumentResyncSnapshot:
    operations = diff_projection(dict(_projected_state(before)), dict(_projected_state(after)))
    envelope: dict[str, Any] = {
        key: after[key]
        for key in ("server_seq", "file", "file_before", "active_version_id", "state_token")
        if key in after
    }
    if len(json.dumps(operations, separators=(",", ":")).encode()) > 256 * 1024:
        return {"server_seq": after["server_seq"], "resync": True}
    delta: DocumentDeltaPayload = {
        "base_seq": before["server_seq"],
        "base_token": before["state_token"],
        "audience": audience,
        "projection": projection,
        "operations": operations,
    }
    return cast(DocumentDeltaSnapshot, {**envelope, "delta": delta})


_GUEST_ONLY_KEYS = frozenset(
    {"_guest_snapshot", "_frozen_snapshot", "_history_owners", "_hidden_edit_ids"}
)


def published_applied(
    event: Mapping[str, Any],
    *,
    project: EpisodeProject,
    history_owners: Any,
    guest_snapshot: Mapping[str, Any] | None,
    frozen_snapshot: Mapping[str, Any] | None,
) -> Mapping[str, Any]:
    from podcast_mcp.services.collaboration import hidden_edit_ids

    published: dict[str, Any] = {
        **event,
        "_history_owners": history_owners,
        "_hidden_edit_ids": hidden_edit_ids(project),
    }
    if guest_snapshot is not None:
        published["_guest_snapshot"] = guest_snapshot
    if frozen_snapshot is not None:
        published["_frozen_snapshot"] = frozen_snapshot
    return published


def host_document_event(event: Mapping[str, Any]) -> Mapping[str, Any]:
    return {key: value for key, value in event.items() if key not in _GUEST_ONLY_KEYS}

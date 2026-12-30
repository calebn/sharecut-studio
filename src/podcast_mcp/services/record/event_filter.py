"""Guest-role filtering for record-plane events and snapshots."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

_MARKER_BODY = "Marker"


def is_marker_comment(row: Mapping[str, Any]) -> bool:
    return row.get("body") == _MARKER_BODY


def _strip_host_snapshot_keys(event: Mapping[str, Any]) -> Mapping[str, Any]:
    """Drop what only the host needs from a snapshot: where the session lands."""
    if not isinstance(snapshot := event.get("snapshot"), dict):
        return event
    return {**event, "snapshot": {k: v for k, v in snapshot.items() if k != "target"}}


def _strip_lease_keys(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {
            key: _strip_lease_keys(value)
            for key, value in obj.items()
            if not str(key).lower().startswith("lease")
        }
    if isinstance(obj, list):
        return [_strip_lease_keys(item) for item in obj]
    return obj


def _filter_live_comments_for_guest(obj: Any, participant_id: str) -> Any:
    if isinstance(obj, dict):
        out = {
            key: _filter_live_comments_for_guest(value, participant_id)
            for key, value in obj.items()
        }
        comments = out.get("comments")
        if isinstance(comments, list):
            sees_notes = obj.get("guests_see_notes") is True
            out["comments"] = [
                row
                for row in comments
                if isinstance(row, dict)
                and (
                    is_marker_comment(row)
                    or str(row.get("author") or "") == participant_id
                    or row.get("visibility") == "everyone"
                    or (row.get("visibility") is None and sees_notes)
                )
            ]
        return out
    if isinstance(obj, list):
        return [_filter_live_comments_for_guest(item, participant_id) for item in obj]
    return obj


def filter_record_event_for_guest(
    event: Mapping[str, Any],
    *,
    participant_id: str,
    role: str,
) -> Mapping[str, Any] | None:
    """Filter a record-plane event for the receiving socket's role and participant id."""
    # Signals and encryption key messages reach their one recipient only.
    if event.get("type") in ("Signal", "E2ee") and event.get("to") != participant_id:
        return None
    stripped = _strip_lease_keys(event)
    if role != "guest":
        return stripped
    return _filter_live_comments_for_guest(_strip_host_snapshot_keys(stripped), participant_id)

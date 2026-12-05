"""Guest-safe record-share bootstrap (no review mix, no host paths)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.services.collaboration.share import (
    drop_absolute_path_strings,
    lookup_share,
    share_episode_name,
    workspace_from_share_row,
)
from podcast_mcp.services.collaboration.share_capabilities import (
    CAP_JOIN,
    CAP_RECOVER,
    RECORD_ROLE_RECOVERY,
    has_capability,
)
from podcast_mcp.services.collaboration.share_registry import SHARE_KIND_RECORD
from podcast_mcp.services.collaboration.share_results import (
    RecordBootstrapLivePayload,
    RecordBootstrapPayload,
    RecordBootstrapRecoveryPayload,
    RecordRecoveryBootstrapTake,
)
from podcast_mcp.util.coded_error import CodedPermissionError

RECORDED_CAP = 4
PRODUCER_CAP = 2


def lookup_record_share(token: str) -> Mapping[str, Any]:
    return lookup_share(token, kind=SHARE_KIND_RECORD)


def _recovery_bootstrap(row: Mapping[str, Any]) -> RecordBootstrapRecoveryPayload:
    from podcast_mcp.services.record import (
        RecordUploadService,
        owed_segments,
        recording_ms_at,
        validate_recovery_eligibility,
    )

    session_id = str(row.get("session_id") or "")
    participant_id = str(row.get("participant_id") or "")
    if not session_id or not participant_id:
        raise CodedPermissionError(
            "recovery link is missing session or participant binding",
            code="record_recovery_forbidden",
        )
    ws = workspace_from_share_row(row)
    _snap, person, consented_takes = validate_recovery_eligibility(
        ws.project, session_id, participant_id
    )
    uploads = RecordUploadService(ws.project).status(
        session_id=session_id, participant_id=participant_id
    )
    have_max_by_take: dict[int, int] = {}
    for seg in uploads.get("segments") or []:
        take_idx = int(seg["take_index"])
        seg_idx = int(seg["segment_index"])
        have_max_by_take[take_idx] = max(have_max_by_take.get(take_idx, -1), seg_idx)
    takes: list[RecordRecoveryBootstrapTake] = [
        {
            "take_index": take.take_index,
            "recording_ms": recording_ms_at(
                take,
                wall_ms=(
                    take.stopped_wall_ms
                    if take.stopped_wall_ms is not None
                    else take.session_start_wall_ms
                ),
            ),
            "stopped_wall_ms": take.stopped_wall_ms,
            "owed_segments": owed_segments(take, person, have_max_by_take.get(take.take_index, -1)),
        }
        for take in consented_takes
    ]
    payload: RecordBootstrapRecoveryPayload = {
        "mode": "record_recovery",
        "kind": SHARE_KIND_RECORD,
        "token": row.get("token"),
        "role": RECORD_ROLE_RECOVERY,
        "session_id": session_id,
        "participant_id": participant_id,
        "participant_name": person.display_name,
        "capabilities": list(row.get("capabilities") or []),
        "episode": {"name": str(ws.project.meta.name or "")},
        "build": {
            "capture": False,
            "monitor": False,
            "upload": True,
        },
        "takes": takes,
        "uploads": uploads,
        "expires_at": row.get("expires_at"),
    }
    return drop_absolute_path_strings(payload)


def record_bootstrap(row: Mapping[str, Any]) -> RecordBootstrapPayload:
    """Guest-safe JSON for the record shell. No host paths; no review data."""
    caps = list(row.get("capabilities") or [])
    if str(row.get("role") or "") == RECORD_ROLE_RECOVERY or (
        has_capability(caps, CAP_RECOVER) and not has_capability(caps, CAP_JOIN)
    ):
        return _recovery_bootstrap(row)
    payload: RecordBootstrapLivePayload = {
        "mode": "record",
        "kind": SHARE_KIND_RECORD,
        "token": row.get("token"),
        "role": row.get("role"),
        "session_id": row.get("session_id"),
        "capabilities": caps,
        "episode": {"name": share_episode_name(row)},
        "room": {"recorded_cap": RECORDED_CAP, "producer_cap": PRODUCER_CAP},
        "build": {
            "capture": True,
            "monitor": True,
            "upload": has_capability(caps, CAP_JOIN),
        },
        "expires_at": row.get("expires_at"),
    }
    return drop_absolute_path_strings(payload)

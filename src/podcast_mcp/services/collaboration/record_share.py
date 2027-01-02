"""Guest-safe record-share bootstrap (no review mix, no host paths)."""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any, Final, Literal

from typing_extensions import TypedDict

from podcast_mcp.config.runtime import live_media_settings
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.ice_config import (
    IceServerDict,
    IceServersBundle,
    resolve_ice_servers,
)
from podcast_mcp.services.collaboration.share_access import (
    lookup_share,
    share_episode_name,
    workspace_from_share_row,
)
from podcast_mcp.services.collaboration.share_capabilities import (
    CAP_JOIN,
    CAP_MONITOR,
    CAP_RECOVER,
    RECORD_ROLE_RECOVERY,
    has_capability,
    share_id_of,
)
from podcast_mcp.services.collaboration.share_registry import SHARE_KIND_RECORD
from podcast_mcp.services.collaboration.share_results import (
    RecordBootstrapLivePayload,
    RecordBootstrapPayload,
    RecordBootstrapRecoveryPayload,
    RecordRecoveryBootstrapTake,
)
from podcast_mcp.services.collaboration.share_sanitize import drop_absolute_path_strings
from podcast_mcp.util.coded_error import CodedKeyError, CodedPermissionError
from podcast_mcp.util.video_gate import video_enabled

PRODUCER_CAP = 2


def lookup_record_share(token: str) -> Mapping[str, Any]:
    return lookup_share(token, kind=SHARE_KIND_RECORD)


def _recovery_bootstrap(row: Mapping[str, Any]) -> RecordBootstrapRecoveryPayload:
    from podcast_mcp.services.record import (
        RecordUploadService,
        display_labels,
        guest_inbox_origin,
        owed_segments,
        recording_ms_at,
        take_consent_bounds,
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
    snap, person, consented_takes = validate_recovery_eligibility(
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
    takes: list[RecordRecoveryBootstrapTake] = []
    for take in consented_takes:
        lead_ms, declined = take_consent_bounds(take, participant_id, person.consented_wall_ms)
        takes.append(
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
                "session_start_wall_ms": take.session_start_wall_ms,
                "pauses": [pause.model_dump() for pause in take.pauses],
                "excluded_segments": take.excluded_segments.get(participant_id, []),
                "owed_segments": owed_segments(
                    take, person, have_max_by_take.get(take.take_index, -1)
                ),
                "consent_lead_ms": lead_ms,
                "declined_spans": [
                    {"start_ms": start, "duration_ms": duration} for start, duration in declined
                ],
            }
        )
    payload: RecordBootstrapRecoveryPayload = {
        "mode": "record_recovery",
        "kind": SHARE_KIND_RECORD,
        "token": row.get("token"),
        "role": RECORD_ROLE_RECOVERY,
        "session_id": session_id,
        "participant_id": participant_id,
        "participant_name": display_labels(snap.participants)[participant_id],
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
    origin = guest_inbox_origin()
    if origin is not None:
        payload["inbox"] = {"broker_origin": origin}
    return drop_absolute_path_strings(payload)


class RecordIceServersBundle(TypedDict):
    """A room's ICE servers and how its live media travels (#6557)."""

    ice_servers: list[IceServerDict]
    expires_in_ms: int | None
    has_turn: bool
    live_media: Literal["mesh", "sfu"]


def _expires_in_ms(bundle: IceServersBundle) -> int | None:
    """What a page is told: time left, since its device's clock can be wrong."""
    at = bundle["expires_at_ms"]
    return None if at is None else max(0, at - time.time_ns() // 1_000_000)


def _with_live_media(bundle: IceServersBundle) -> RecordIceServersBundle:
    return {
        "ice_servers": bundle["ice_servers"],
        "expires_in_ms": _expires_in_ms(bundle),
        "has_turn": bundle["has_turn"],
        "live_media": live_media_mode(),
    }


def _ice_scope_for_row(row: Mapping[str, Any]) -> str:
    session_id = str(row.get("session_id") or "").strip()
    if session_id:
        return session_id
    return f"rec:{share_id_of(row)}"


def record_ice_servers_for_share(row: Mapping[str, Any]) -> RecordIceServersBundle:
    """Resolve short-lived ICE servers for an active guest/producer record share."""
    caps = list(row.get("capabilities") or [])
    if not has_capability(caps, CAP_MONITOR) or str(row.get("role") or "") == RECORD_ROLE_RECOVERY:
        raise CodedPermissionError("monitor capability required", code="record_monitor_required")
    session_id = str(row.get("session_id") or "").strip()
    if not session_id:
        raise CodedKeyError("no active record room", code="record_room_not_found")
    return _with_live_media(resolve_ice_servers(_ice_scope_for_row(row)))


def record_ice_servers_for_host(ws: ProjectWorkspace) -> RecordIceServersBundle:
    """Resolve short-lived ICE servers for the host's active record room."""
    from podcast_mcp.services.record import RecordSessionService

    session_id = RecordSessionService.active_session_id(ws.project)
    if not session_id:
        raise CodedKeyError("no active record room", code="record_room_not_found")
    return _with_live_media(resolve_ice_servers(session_id))


def live_media_mode() -> Literal["mesh", "sfu"]:
    """How the room's live audio and video travel: browser to browser, or through the host's
    media server when one is configured (#6557)."""
    return "sfu" if live_media_settings().uses_media_server else "mesh"


#: Whether browser-to-browser rooms (up to 4) are end-to-end encrypted too, as the web
#: app's ``MESH_E2EE_ON`` (``record/e2ee/liveSetup.ts``) says; the two change together.
MESH_E2EE_ON: Final = True

LIVE_KEYS_NOTE = (
    "Live audio and video in this room are encrypted end to end, "
    "and only links copied from ShareCut Studio's Invite sheet carry the room's keys. "
    "Send guests those links: with the links in this result, they can record but won't hear the room."
)


def live_keys_note() -> str | None:
    """For a room minted outside Studio's browser (an agent, the CLI) whose live media is
    end-to-end encrypted: its links carry no keys, which live in the host's browser (#6557,
    docs/record-sfu.md). Every media server room is; browser-to-browser rooms while
    ``MESH_E2EE_ON``."""
    return LIVE_KEYS_NOTE if MESH_E2EE_ON or live_media_mode() == "sfu" else None


def record_bootstrap(row: Mapping[str, Any]) -> RecordBootstrapPayload:
    """Guest-safe JSON for the record shell. No host paths; no review data."""
    from podcast_mcp.services.record import recorded_cap

    caps = list(row.get("capabilities") or [])
    if str(row.get("role") or "") == RECORD_ROLE_RECOVERY or (
        has_capability(caps, CAP_RECOVER) and not has_capability(caps, CAP_JOIN)
    ):
        return _recovery_bootstrap(row)
    ice_bundle = resolve_ice_servers(_ice_scope_for_row(row))
    base_payload: dict[str, Any] = drop_absolute_path_strings(
        {
            "mode": "record",
            "kind": SHARE_KIND_RECORD,
            "token": row.get("token"),
            "role": row.get("role"),
            "session_id": row.get("session_id"),
            "capabilities": caps,
            "episode": {"name": share_episode_name(row)},
            "room": {
                "recorded_cap": recorded_cap(),
                "producer_cap": PRODUCER_CAP,
                "live_media": live_media_mode(),
            },
            "build": {
                "capture": True,
                "monitor": True,
                "upload": has_capability(caps, CAP_JOIN),
            },
            "expires_at": row.get("expires_at"),
        }
    )
    payload: RecordBootstrapLivePayload = {
        "mode": "record",
        "kind": base_payload["kind"],
        "token": base_payload["token"],
        "role": base_payload["role"],
        "session_id": base_payload["session_id"],
        "capabilities": base_payload["capabilities"],
        "episode": base_payload["episode"],
        "room": base_payload["room"],
        "build": base_payload["build"],
        "expires_at": base_payload["expires_at"],
        "video_enabled": video_enabled(),
        # Attached after path-stripping: base64 HMAC-SHA1 TURN credentials can start with "/".
        "ice_servers": ice_bundle["ice_servers"],
        "ice_expires_in_ms": _expires_in_ms(ice_bundle),
    }
    return payload

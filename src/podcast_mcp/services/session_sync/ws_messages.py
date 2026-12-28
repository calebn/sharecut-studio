"""Inbound WebSocket message dispatch and client-command submission."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any, cast

from podcast_mcp.services.session_sync.commands import SyncCommand, retry_command_id
from podcast_mcp.services.session_sync.log import ClientSequenceConflictError
from podcast_mcp.services.session_sync.presence_delta import ROSTER_REQUEST
from podcast_mcp.services.session_sync.results import (
    CommandType,
    SessionAccess,
    SubmitResult,
    TransportRole,
)
from podcast_mcp.services.session_sync.service import SessionSyncService, wire_session_event
from podcast_mcp.services.session_sync.snapshot import wire_full_snapshot


def submit_client_command(
    svc: SessionSyncService,
    *,
    command_type: CommandType,
    payload: dict[str, Any],
    client_id: str,
    role: str,
    client_seq: int,
    command_id: str | None = None,
    causation_id: str | None = None,
    access: SessionAccess | None = None,
) -> SubmitResult:
    """Build a :class:`SyncCommand` (deriving a retry ID when omitted) and submit it."""
    resolved_id = command_id or retry_command_id(
        client_id=client_id,
        client_seq=client_seq,
        role=role,
        type=command_type,
        payload=payload,
        causation_id=causation_id,
    )
    cmd = SyncCommand(
        type=command_type,
        payload=payload,
        client_id=client_id,
        role=cast(TransportRole, role),
        client_seq=client_seq,
        command_id=resolved_id,
        causation_id=causation_id,
        access=access,
    )
    return svc.submit(cmd)


def _echo_for_submit(result: SubmitResult) -> Mapping[str, Any]:
    echo: dict[str, Any] = {**result, "type": "Echo"}
    if result["type"] == "Applied" and not result.get("idempotent"):
        echo.update(
            wire_session_event(
                result["command"],
                result["snapshot"],
                roster_version=result["roster_version"],
            )
        )
        echo["type"] = "Echo"
    else:
        echo["snapshot"] = wire_full_snapshot(result["snapshot"])
        echo["server_seq"] = result["snapshot"]["server_seq"]
    return echo


def _apply_ws_command(
    svc: SessionSyncService,
    msg: Mapping[str, Any],
    *,
    client_id: str,
    role: str,
    seq: int,
    access: SessionAccess | None,
) -> tuple[Mapping[str, Any], int]:
    client_seq = int(msg["client_seq"])
    payload = msg.get("payload") or {}
    command_type = cast(CommandType, msg["command_type"])
    command_id = msg.get("command_id") or retry_command_id(
        client_id=client_id,
        client_seq=client_seq,
        role=role,
        type=command_type,
        payload=payload,
    )
    try:
        result = submit_client_command(
            svc,
            command_type=command_type,
            payload=payload,
            client_id=client_id,
            role=role,
            client_seq=client_seq,
            command_id=command_id,
            access=access,
        )
    except ClientSequenceConflictError as exc:
        return {
            "type": "Error",
            "code": "client_seq_conflict",
            "client_seq": client_seq,
            "command_id": command_id,
            "detail": str(exc),
        }, seq
    return _echo_for_submit(result), seq


def _apply_ws_ack(
    svc: SessionSyncService,
    msg: Mapping[str, Any],
    *,
    client_id: str,
    role: str,
    label: str | None,
    seq: int,
    access: SessionAccess | None,
) -> tuple[None, int]:
    svc.submit(
        SyncCommand(
            type="Ack",
            payload={
                "acked_server_seq": int(msg.get("acked_server_seq") or 0),
                "playhead_sec": msg.get("playhead_sec"),
                "label": label,
            },
            client_id=client_id,
            role=cast(TransportRole, role),
            client_seq=int(msg.get("client_seq") or seq),
            access=access,
        )
    )
    return None, seq + 1


def _apply_ws_presence(
    svc: SessionSyncService,
    msg: Mapping[str, Any],
    *,
    client_id: str,
    role: str,
    label: str | None,
    seq: int,
    access: SessionAccess | None,
) -> tuple[None, int]:
    svc.submit(
        SyncCommand(
            type="PresenceHeartbeat",
            payload={
                "label": label or msg.get("label"),
                "playhead_sec": msg.get("playhead_sec"),
                "meta": msg.get("meta"),
            },
            client_id=client_id,
            role=cast(TransportRole, role),
            client_seq=int(msg.get("client_seq") or seq),
            access=access,
        )
    )
    return None, seq + 1


def dispatch_ws_client_message(
    svc: SessionSyncService,
    msg: Mapping[str, Any],
    *,
    client_id: str,
    role: str,
    label: str | None,
    seq: int,
    access: SessionAccess | None = None,
    allow_roster_request: Callable[[], bool] | None = None,
) -> tuple[Mapping[str, Any] | None, int]:
    """Dispatch one decoded inbound WS frame through ``svc``."""
    mtype = msg.get("type")
    if mtype == ROSTER_REQUEST:
        if allow_roster_request is not None and not allow_roster_request():
            return None, seq
        return svc.roster_event(), seq
    if mtype == "Command":
        return _apply_ws_command(svc, msg, client_id=client_id, role=role, seq=seq, access=access)
    if mtype == "Ack":
        return _apply_ws_ack(
            svc, msg, client_id=client_id, role=role, label=label, seq=seq, access=access
        )
    if mtype == "Presence":
        return _apply_ws_presence(
            svc, msg, client_id=client_id, role=role, label=label, seq=seq, access=access
        )
    return None, seq

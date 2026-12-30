"""Record room WebSocket dispatch, snapshot wire assembly, and live comment helpers."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any, Protocol

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.collaboration import drop_absolute_path_strings
from podcast_mcp.services.record import live_media, room_clock
from podcast_mcp.services.record.commands import (
    COMMAND_TYPES,
    RecordAuthzError,
    RecordCommand,
    authorize_record_command,
)
from podcast_mcp.services.record.e2ee_relay import RELAYED_FANOUTS as _RELAYED
from podcast_mcp.services.record.event_filter import _MARKER_BODY
from podcast_mcp.services.record.live_comments import (
    RecordLiveCommentError,
    RecordLiveCommentStore,
    upsert_live_comment,
)
from podcast_mcp.services.record.live_comments_results import LiveCommentRow
from podcast_mcp.services.record.live_media_results import LiveEcho
from podcast_mcp.services.record.live_place import live_take_start_s
from podcast_mcp.services.record.names import with_labels
from podcast_mcp.services.record.reducer import (
    RecordStateError,
    apply_record_command,
    prepare_host_rejoin,
)
from podcast_mcp.services.record.runtime import (
    RecordRoomChangedError,
    guest_conn_active,
    host_conn_active,
    infer_host_offline_since,
    watcher_count,
)
from podcast_mcp.services.record.service_results import RecordSnapshotWire
from podcast_mcp.services.record.signal_results import RecordSignalEcho
from podcast_mcp.services.record.state import (
    HOST_PARTICIPANT_ID,
    RecordRole,
    RecordSnapshot,
    pre_roll_left_ms,
    recording_ms,
    recording_ms_at,
    room_tone_countdown_left_ms,
    start_blockers,
    take_containing_wall,
)
from podcast_mcp.services.record.upload import cached_record_upload_store, parse_session_id
from podcast_mcp.services.session_sync import get_hub
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.workspace_admission import WorkspaceRef

RECORD_WS_COMMAND_TYPES: frozenset[str] = COMMAND_TYPES | {*_RELAYED, live_media.LIVE_COMMAND}


class RecordWsService(Protocol):
    """Room operations used by WebSocket dispatch without importing service.py."""

    def holds_connection(self, participant_id: str, connection_id: str) -> bool: ...

    def touch_connection_beat(self, participant_id: str, connection_id: str) -> None: ...

    def signal(
        self,
        *,
        participant_id: str,
        connection_id: str | None,
        payload: dict[str, Any],
        role: RecordRole,
        capabilities: list[str] | None,
        fanout: Callable[..., RecordSignalEcho],
    ) -> RecordSignalEcho: ...

    def live(
        self,
        *,
        participant_id: str,
        connection_id: str | None,
        payload: dict[str, Any],
        role: RecordRole,
        capabilities: list[str] | None,
    ) -> LiveEcho: ...

    def submit(
        self,
        cmd: RecordCommand,
        *,
        now_wall_ms: int | None = None,
        capabilities: list[str] | None = None,
        connection_id: str | None = None,
        host_offline_since: int | None = None,
    ) -> RecordSnapshotWire: ...


def build_record_snapshot_wire(
    *,
    project: EpisodeProject,
    session_id: str,
    hub_key: str,
    snap: RecordSnapshot,
    held_reconnecting: Mapping[str, int],
    db_path: Path,
    workspace: WorkspaceRef,
    comments: RecordLiveCommentStore,
) -> RecordSnapshotWire:
    """Assemble the wire snapshot dictionary with derived timers, tombstones, and comments."""
    now_ns = room_clock.now_ns(hub_key)
    now_ms = now_ns // 1_000_000
    out = snap.model_dump(exclude={"clock"})
    out["recording_ms"] = recording_ms(snap, now_wall_ms=now_ms)
    out["countdown_left_ms"] = room_tone_countdown_left_ms(snap, now_wall_ms=now_ms)
    out["pre_roll_left_ms"] = pre_roll_left_ms(snap, now_wall_ms=now_ms)
    out["start_blockers"] = start_blockers(snap)
    out["server_time_ns"] = now_ns
    out["watchers"] = watcher_count(hub_key, snap.session_id)
    # Read-time only, like watchers: a recorded guest whose socket closed is held for
    # 30 s and reads Reconnecting… until they rejoin or leave (#5683).
    out["participants"] = with_labels(out["participants"], snap)
    for person in out["participants"]:
        since = held_reconnecting.get(person["participant_id"])
        if since is not None and person["connected"] and not person["removed"]:
            person["reconnecting_since_wall_ms"] = since
    out["timeline_start_sec"] = None
    # One tombstone read serves the take flag and the recording clock. The flag is
    # derived here and never stored: the tombstone row is the only authority.
    if snap.takes:
        upload_store = cached_record_upload_store(db_path, workspace_ref=workspace)
        tombstoned = upload_store.tombstoned_takes(parse_session_id(session_id))
        for take in out["takes"]:
            take["discarded"] = take["take_index"] in tombstoned
        if snap.state in ("recording", "paused"):
            out["timeline_start_sec"] = live_take_start_s(
                project, session_id, snap, upload_store, tombstoned
            )
    out["comments"] = [
        {
            "id": row["comment_id"],
            "take_index": row["take_index"],
            "recording_ms": row["recording_ms"],
            "pressed_wall_ms": row["pressed_wall_ms"],
            "created_ns": int(row["created_ns"]),
            "author": row["author"],
            "body": row["body"],
            "landed": row["landed_ns"] is not None,
            "visibility": row.get("visibility"),
        }
        for row in comments.list_for_session(session_id)
    ]
    return drop_absolute_path_strings(out)


def rewrite_comment_command(
    snap: RecordSnapshot, cmd: RecordCommand, *, now_wall_ms: int, placed: LiveCommentRow | None
) -> None:
    """Resolve take index, recording offset, author, and visibility on a Comment command.

    ``placed`` is the note as the room already has it. A note that arrives again stays where it
    was: its age is as of when it was sent, so it would move by however long the resend took.
    """
    age_ms = int(cmd.payload.pop("pressed_ago_ms", None) or 0)
    if placed is not None:
        cmd.payload["pressed_wall_ms"] = placed["pressed_wall_ms"]
        cmd.payload["take_index"] = placed["take_index"]
        cmd.payload["recording_ms"] = placed["recording_ms"]
    else:
        pressed = max(0, now_wall_ms - max(0, age_ms))
        take = take_containing_wall(snap, pressed)
        if take is None:
            raise RecordStateError("cannot comment unless recording or paused")
        cmd.payload["pressed_wall_ms"] = pressed
        cmd.payload["take_index"] = take.take_index
        cmd.payload["recording_ms"] = recording_ms_at(take, wall_ms=pressed)
    cmd.payload["author"] = cmd.participant_id or ""
    if cmd.payload.get("body") == _MARKER_BODY or cmd.role == "guest":
        cmd.payload["visibility"] = None


def upsert_comment_record(
    comments: Any,
    session_id: str,
    cmd: RecordCommand,
    *,
    conn: sqlite3.Connection | None = None,
    upsert_fn: Callable[..., object] = upsert_live_comment,
) -> None:
    """Persist a live comment either through the comment store or inside an open SQLite tx."""
    kwargs: dict[str, Any] = {
        "session_id": session_id,
        "comment_id": str(cmd.payload.get("id") or cmd.command_id),
        "take_index": int(cmd.payload["take_index"]),
        "recording_ms": int(cmd.payload["recording_ms"]),
        "pressed_wall_ms": int(cmd.payload["pressed_wall_ms"]),
        "author": str(cmd.payload.get("author") or cmd.participant_id or ""),
        "body": str(cmd.payload.get("body") or ""),
        "visibility": cmd.payload.get("visibility"),
    }
    try:
        if conn is None:
            comments.upsert(**kwargs)
        else:
            # Inside the command's write transaction: commits or rolls back with it.
            upsert_fn(conn, **kwargs)
    except RecordLiveCommentError as exc:
        raise RecordStateError(str(exc)) from exc


def build_join_command(
    *,
    display_name: str | None,
    participant_id: str,
    lease: str,
    client_id: str,
    connection_id: str,
    role: RecordRole,
    client_seq: int | None,
) -> RecordCommand:
    """Build the Join command with the lease stripped before storage."""
    # Per-connection id so a tab reload (stable guest client_id, seq 1)
    # is not collapsed as the original Join.
    cmd = RecordCommand.parse(
        command_type="Join",
        payload={
            "display_name": display_name,
            "participant_id": participant_id,
            "lease": lease or None,
        },
        client_id=f"record-join:{connection_id}:{client_id}",
        role=role,
        participant_id=participant_id,
        client_seq=client_seq if client_seq is not None else 1,
    )
    # Lease stays on the Echo only — never persist it on the snapshot.
    cmd.payload.pop("lease", None)
    return cmd


def prepare_stored_payload(cmd: RecordCommand) -> Mapping[str, Any]:
    """Normalize command payload for persistent storage without mutating the command."""
    stored_payload = dict(cmd.payload)
    if cmd.type != "RemoveParticipant":
        # RemoveParticipant's own payload.participant_id is the removal
        # target, not the (host) actor; do not clobber it.
        stored_payload["participant_id"] = cmd.participant_id
    stored_payload.pop("lease", None)
    return stored_payload


def validate_record_submit(
    cmd: RecordCommand,
    *,
    capabilities: list[str] | None,
    is_participant_active: Callable[[str], bool],
) -> None:
    """Validate command sequence, authorization, and live guest membership."""
    caps = list(capabilities or [])
    if cmd.role == "host" and not caps:
        caps = ["join", "monitor"]
    if cmd.client_seq is not None and cmd.client_seq <= 0:
        raise CodedValueError("explicit client_seq must be positive", code="invalid_record_request")
    authorize_record_command(role=cmd.role, capabilities=caps, command_type=cmd.type)
    if (
        cmd.role != "host"
        and cmd.type != "Join"
        and (not cmd.participant_id or not is_participant_active(cmd.participant_id))
    ):
        raise RecordStateError("participant removed")


def _stamp_removals(snap: RecordSnapshot, removed_before: set[str], *, ahead_ms: int) -> None:
    """Note a removal in the computer's own time too, for files and the relay."""
    for person in snap.participants:
        if person.removed_wall_ms is not None and person.participant_id not in removed_before:
            person.removed_clock_ms = person.removed_wall_ms - ahead_ms


def build_record_apply_fn(
    cmd: RecordCommand,
    *,
    hub_key: str,
    session_id: str,
    wall: int,
    connection_id: str | None,
    host_offline_since: int | None,
    empty_snap_fn: Callable[[], Mapping[str, Any]],
    apply_cmd_fn: Callable[..., RecordSnapshot] = apply_record_command,
) -> Callable[[dict[str, Any], dict[str, Any]], Mapping[str, Any]]:
    """Build the pure snapshot reducer callback passed into SyncStore.append_and_apply."""

    def apply_fn(snap_dict: dict[str, Any], row: dict[str, Any]) -> Mapping[str, Any]:
        if cmd.type == "Leave" and connection_id is not None:
            if cmd.participant_id == HOST_PARTICIPANT_ID:
                if host_conn_active(hub_key):
                    return snap_dict
            elif guest_conn_active(hub_key, cmd.participant_id or ""):
                return snap_dict
        current = RecordSnapshot.model_validate(snap_dict or empty_snap_fn())
        if cmd.type == "Join" and cmd.role != "host" and current.session_id != session_id:
            raise RecordAuthzError("invite_closed")
        if cmd.type == "Join" and cmd.role == "host":
            if current.session_id != session_id:
                raise RecordRoomChangedError
            since = host_offline_since
            if since is None:
                since = infer_host_offline_since(hub_key, current, now_wall_ms=wall)
            if since is not None:
                current = prepare_host_rejoin(current, since_wall_ms=since)
        applied = RecordCommand.parse(
            command_type=str(row["type"]),
            payload=row.get("payload") or {},
            client_id=str(row["client_id"]),
            role=row["role"],
            participant_id=(row.get("payload") or {}).get("participant_id"),
            client_seq=int(row["client_seq"]),
            command_id=str(row["command_id"]),
        )
        removed_before = {p.participant_id for p in current.participants if p.removed}
        out = apply_cmd_fn(current, applied, now_wall_ms=wall)
        out.clock = room_clock.to_store(hub_key, current)
        _stamp_removals(out, removed_before, ahead_ms=room_clock.ahead_ms(hub_key))
        return out.model_dump()

    return apply_fn


def publish_applied_event(
    hub_key: str,
    cmd: RecordCommand,
    api: RecordSnapshotWire,
) -> None:
    """Broadcast a redacted Applied event to the room hub."""
    event = drop_absolute_path_strings(
        {
            "plane": "record",
            "type": "Applied",
            "command": {"type": cmd.type, "participant_id": cmd.participant_id},
            "snapshot": api,
        }
    )
    get_hub().publish(hub_key, event)


def route_record_ws_message(
    svc: RecordWsService,
    msg: dict[str, Any],
    *,
    client_id: str,
    role: RecordRole,
    participant_id: str | None,
    seq: int,
    capabilities: list[str] | None = None,
    connection_id: str | None = None,
) -> tuple[Mapping[str, Any], int]:
    """Dispatch one inbound ``{type: Record}`` frame (commands persist; Signal does not)."""
    if msg.get("type") != "Record":
        raise CodedValueError("join_first", code="invalid_record_request")
    command_type = str(msg.get("command_type") or "")
    try:
        client_seq = int(msg.get("client_seq") or seq)
    except (ValueError, TypeError, OverflowError) as exc:
        raise CodedValueError("invalid client sequence", code="invalid_record_request") from exc
    if command_type not in RECORD_WS_COMMAND_TYPES:
        raise CodedValueError("unknown record command type", code="invalid_record_request")
    if command_type in _RELAYED:
        if not participant_id:
            raise CodedValueError("join_first", code="invalid_record_request")
        raw_payload = msg.get("payload")
        payload: dict[str, Any] = raw_payload if isinstance(raw_payload, dict) else {}
        echo = svc.signal(
            participant_id=participant_id,
            connection_id=connection_id,
            payload=payload,
            role=role,
            capabilities=capabilities,
            fanout=_RELAYED[command_type],
        )
        return echo, client_seq + 1
    if command_type == live_media.LIVE_COMMAND:
        if not participant_id:
            raise CodedValueError("join_first", code="invalid_record_request")
        raw_live = msg.get("payload")
        live = svc.live(
            participant_id=participant_id,
            connection_id=connection_id,
            payload=raw_live if isinstance(raw_live, dict) else {},
            role=role,
            capabilities=capabilities,
        )
        return live, client_seq + 1
    return apply_record_ws_message(
        svc,
        msg,
        client_id=client_id,
        role=role,
        participant_id=participant_id,
        seq=seq,
        capabilities=capabilities,
        connection_id=connection_id,
    )


def apply_record_ws_message(
    svc: RecordWsService,
    msg: dict[str, Any],
    *,
    client_id: str,
    role: RecordRole,
    participant_id: str | None,
    seq: int,
    capabilities: list[str] | None = None,
    connection_id: str | None = None,
) -> tuple[Mapping[str, Any], int]:
    """Handle one inbound ``{type: Record}`` frame. Returns (echo, next_seq)."""
    if msg.get("type") != "Record":
        raise CodedValueError("join_first", code="invalid_record_request")
    command_type = str(msg.get("command_type") or "")
    raw_payload = msg.get("payload")
    payload: dict[str, Any] = raw_payload if isinstance(raw_payload, dict) else {}
    try:
        client_seq = int(msg.get("client_seq") or seq)
    except (ValueError, TypeError, OverflowError) as exc:
        raise CodedValueError("invalid client sequence", code="invalid_record_request") from exc
    cmd = RecordCommand.parse(
        command_type=command_type,
        payload=payload,
        client_id=client_id,
        role=role,
        participant_id=participant_id or payload.get("participant_id"),
        client_seq=client_seq,
        command_id=msg.get("command_id"),
    )
    if participant_id and connection_id:
        if not svc.holds_connection(participant_id, connection_id):
            raise RecordStateError("stale_connection")
        if cmd.type == "Heartbeat":
            svc.touch_connection_beat(participant_id, connection_id)
    snap = svc.submit(cmd, capabilities=capabilities, connection_id=connection_id)
    echo = {
        "plane": "record",
        "type": "Echo",
        "command_type": cmd.type,
        "participant_id": cmd.participant_id,
        "snapshot": snap,
    }
    return echo, client_seq + 1

"""Record session authority: prefixed SyncStore + participant leases + hub fanout."""

from __future__ import annotations

import itertools
import sqlite3
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from podcast_mcp.models import EpisodeProject
from podcast_mcp.project.io import open_project
from podcast_mcp.services.app import (
    QuiesceOutcome,
    QuiesceRefused,
    assert_workspace_admitted,
    normalize_workspace_path,
)
from podcast_mcp.services.collaboration import CAP_MONITOR, list_usable_shares
from podcast_mcp.services.record import live_media, room_clock
from podcast_mcp.services.record.commands import RecordAuthzError, RecordCommand
from podcast_mcp.services.record.event_filter import (
    filter_record_event_for_guest as filter_record_event_for_guest,
)
from podcast_mcp.services.record.landing_math import check_target_for_project
from podcast_mcp.services.record.leave_grace import LeaveGrace
from podcast_mcp.services.record.live_comments import (
    live_comment_store_for,
    upsert_live_comment,
)
from podcast_mcp.services.record.live_media_results import LiveEcho
from podcast_mcp.services.record.reducer import RecordStateError, apply_record_command
from podcast_mcp.services.record.runtime import _AUTHORITIES as _AUTHORITIES
from podcast_mcp.services.record.runtime import _CONN_LOCK as _CONN_LOCK
from podcast_mcp.services.record.runtime import _CONNECTIONS as _CONNECTIONS
from podcast_mcp.services.record.runtime import _HOST_CONNS as _HOST_CONNS
from podcast_mcp.services.record.runtime import _LEAVES as _LEAVES
from podcast_mcp.services.record.runtime import _LIVE_SERVICES as _LIVE_SERVICES
from podcast_mcp.services.record.runtime import _STORE_LOCK as _STORE_LOCK
from podcast_mcp.services.record.runtime import _WATCHERS as _WATCHERS
from podcast_mcp.services.record.runtime import LEASE_IN_USE_GRACE_S as LEASE_IN_USE_GRACE_S
from podcast_mcp.services.record.runtime import WATCHERS_PER_ROOM as WATCHERS_PER_ROOM
from podcast_mcp.services.record.runtime import InviteClosure as InviteClosure
from podcast_mcp.services.record.runtime import LeaseInUseError as LeaseInUseError
from podcast_mcp.services.record.runtime import ObserverFrame as ObserverFrame
from podcast_mcp.services.record.runtime import RecordRoomChangedError as RecordRoomChangedError
from podcast_mcp.services.record.runtime import _authority_for as _authority_for
from podcast_mcp.services.record.runtime import _Conn as _Conn
from podcast_mcp.services.record.runtime import _discard_watcher as _discard_watcher
from podcast_mcp.services.record.runtime import _now_pair as _now_pair
from podcast_mcp.services.record.runtime import _participants_for as _participants_for
from podcast_mcp.services.record.runtime import (
    _persist_host_offline_since as _persist_host_offline_since,
)
from podcast_mcp.services.record.runtime import _release_connection as _release_connection
from podcast_mcp.services.record.runtime import _store_for as _store_for
from podcast_mcp.services.record.runtime import _workspace_cache_key as _workspace_cache_key
from podcast_mcp.services.record.runtime import (
    assert_snapshot_not_open,
    clear_runtime_for_workspace,
    drain_idle_runtime_stores,
    has_active_record_share,
    latest_record_share_session_id,
    matching_live_services,
    record_host_disconnect_since,
    register_live_service,
    reset_room_stores,
    reset_runtime_state_for_tests,
    watcher_has,
    watcher_readd,
    watcher_try_add,
)
from podcast_mcp.services.record.runtime import claim_connection as claim_connection
from podcast_mcp.services.record.runtime import (
    clear_connections_for_hub as clear_connections_for_hub,
)
from podcast_mcp.services.record.runtime import connection_holds as connection_holds
from podcast_mcp.services.record.runtime import flush_pending_leaves as flush_pending_leaves
from podcast_mcp.services.record.runtime import guest_conn_active as guest_conn_active
from podcast_mcp.services.record.runtime import host_conn_active as host_conn_active
from podcast_mcp.services.record.runtime import hub_has_live_connections as hub_has_live_connections
from podcast_mcp.services.record.runtime import infer_host_offline_since as infer_host_offline_since
from podcast_mcp.services.record.runtime import observer_view as observer_view
from podcast_mcp.services.record.runtime import record_hub_key as record_hub_key
from podcast_mcp.services.record.runtime import release_connection as release_connection
from podcast_mcp.services.record.runtime import touch_connection as touch_connection
from podcast_mcp.services.record.runtime import watcher_count as watcher_count
from podcast_mcp.services.record.service_results import RecordSnapshotWire
from podcast_mcp.services.record.signal import check_video_signal
from podcast_mcp.services.record.signal_results import RecordSignalEcho
from podcast_mcp.services.record.state import (
    HOST_PARTICIPANT_ID,
    RecordRole,
    RecordSnapshot,
    SessionTarget,
    empty_record_snapshot,
    find_participant,
    guest_upload_consented,
    host_runs_live,
    parse_session_target,
)
from podcast_mcp.services.record.ws_dispatch import (
    RECORD_WS_COMMAND_TYPES as RECORD_WS_COMMAND_TYPES,
)
from podcast_mcp.services.record.ws_dispatch import (
    apply_record_ws_message as apply_record_ws_message,
)
from podcast_mcp.services.record.ws_dispatch import (
    build_join_command,
    build_record_apply_fn,
    prepare_stored_payload,
    publish_applied_event,
    validate_record_submit,
)
from podcast_mcp.services.record.ws_dispatch import (
    build_record_snapshot_wire as build_record_snapshot_wire,
)
from podcast_mcp.services.record.ws_dispatch import (
    rewrite_comment_command as rewrite_comment_command,
)
from podcast_mcp.services.record.ws_dispatch import (
    route_record_ws_message as route_record_ws_message,
)
from podcast_mcp.services.record.ws_dispatch import upsert_comment_record as upsert_comment_record
from podcast_mcp.services.session_sync import get_hub
from podcast_mcp.util.bounded_cache import BoundedCache
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.workspace_admission import operation, project_ref

_SEQ = itertools.count(1)
_SID_TTL_S = 0.5
_SID_CACHE: BoundedCache[str, tuple[float, str | None]] = BoundedCache(256)


def next_record_client_seq() -> int:
    return next(_SEQ)


def reset_record_runtime_for_tests() -> None:
    reset_runtime_state_for_tests()
    _SID_CACHE.clear()
    live_media.reset_live_media_for_tests()


def invalidate_record_session_cache(project: EpisodeProject) -> None:
    _SID_CACHE.pop(_workspace_cache_key(project))


def forget_workspace_runtime(workspace: str) -> None:
    """Drop the in-process record state keyed by one workspace path (its folder moved)."""
    _SID_CACHE.pop(workspace)
    clear_runtime_for_workspace(workspace)


def _has_active_record_room(
    workspace_path: Path, raw_key: str, services: list[RecordSessionService]
) -> bool:
    keys = {raw_key, str(workspace_path)}
    for key in keys:
        if hub_has_live_connections(f"record:{key}"):
            return True
        _SID_CACHE.pop(key)
    for svc in services:
        if RecordSessionService.active_session_id(svc.project):
            return True
    return has_active_record_share(keys)


def drain_workspace_runtime(
    workspace_key: str,
    *,
    deadline: float,
    cancel_check: Callable[[], bool] | None = None,
) -> bool:
    """Refuse if a recording room is active; otherwise close idle record handles and clear caches."""
    if cancel_check is not None and cancel_check():
        raise CancelledProgress("cancelled while draining record runtime")
    workspace_path = normalize_workspace_path(workspace_key)
    matched_keys, services = matching_live_services(workspace_key, workspace_path)

    if _has_active_record_room(workspace_path, workspace_key, services):
        raise QuiesceRefused(
            "A recording room is open for this episode.",
            code="move_room_open",
            outcome=QuiesceOutcome.REFUSED,
            retryable=False,
        )

    keys_to_drop = drain_idle_runtime_stores(
        workspace_key,
        workspace_path,
        matched_keys,
        services,
        deadline=deadline,
        cancel_check=cancel_check,
    )
    if keys_to_drop is None:
        return False
    for key in keys_to_drop:
        _SID_CACHE.pop(key)
    return True


def begin_record_session(
    project: EpisodeProject,
    session_id: str,
    target: SessionTarget | str | dict[str, Any] | None = None,
    with_video: bool = False,
) -> None:
    """Start a new room: wipe the previous record command log and snapshot.

    ``target`` is where the session lands (default: the end of the episode).
    """
    assert_workspace_admitted(project.workspace_path())
    with operation(project_ref(project)):
        room_target = parse_session_target(target)
        check_target_for_project(room_target, project)
        active = RecordSessionService.active_session_id(project)
        reset_room_stores(
            project,
            session_id=session_id,
            room_target=room_target,
            with_video=with_video,
            active_session_id=active,
        )
        invalidate_record_session_cache(project)


def assert_no_open_take(project: EpisodeProject) -> None:
    """Refuse remint while the active room is recording or paused."""
    if RecordSessionService.active_session_id(project):
        assert_snapshot_not_open(project)


class RecordSessionService(LeaveGrace, leaves=_LEAVES):
    def __init__(self, project: EpisodeProject, *, session_id: str) -> None:
        assert_workspace_admitted(project.workspace_path())
        self.project = project
        self.session_id = session_id
        with operation(project_ref(project)) as admitted:
            self._workspace = project.workspace_ref or admitted
            self._store = _store_for(project)
            self._participants = _participants_for(project)
            self._comments = live_comment_store_for(project)
            self._hub_key = record_hub_key(project)
            self._authority_lock, self._removed_ids = _authority_for(project)
        register_live_service(_workspace_cache_key(project), self)

    @staticmethod
    def active_session_id(project: EpisodeProject, *, bypass_cache: bool = False) -> str | None:
        cache_key = _workspace_cache_key(project)
        now = time.monotonic()
        hit = None if bypass_cache else _SID_CACHE.get(cache_key)
        if hit is not None and now - hit[0] < _SID_TTL_S:
            return hit[1]
        last = latest_record_share_session_id(list_usable_shares(project))
        _SID_CACHE.put(cache_key, (now, last))
        return last

    @staticmethod
    def started_session_id(project: EpisodeProject, attached_sid: str | None) -> str | None:
        """Keep the host in its started room until a new room has a snapshot."""
        session_id = RecordSessionService.active_session_id(project)
        if not session_id:
            return None
        started_sid = (_store_for(project).get_snapshot() or {}).get("session_id")
        if started_sid == session_id:
            return session_id
        if started_sid == attached_sid:
            return attached_sid
        return None

    def _saved_project(self) -> EpisodeProject:
        """Read current saved edits from the workspace this room originally opened."""
        workspace = self._workspace
        location = workspace.path / workspace.entry if workspace.entry else workspace.path
        with operation(workspace):
            return open_project(location)[1]

    def _empty(self) -> Mapping[str, Any]:
        return empty_record_snapshot(self.session_id).model_dump()

    def _model(self) -> RecordSnapshot:
        snap = RecordSnapshot.model_validate(self._store.get_snapshot() or self._empty())
        room_clock.keep(self._hub_key, snap)
        return snap

    def track_choices(self) -> Mapping[str, str]:
        """The host's track choice per participant for this session (host-only)."""
        return dict(self._participants.track_choices(self.session_id))

    def set_track_choice(self, participant_id: str, track_id: str) -> None:
        self._participants.set_track_choice(self.session_id, participant_id, track_id)
        from podcast_mcp.services.record.sessions import persist_session_summary

        persist_session_summary(self.project, self.session_id)

    def verify_lease(self, participant_id: str, lease: str, *, share_id: str) -> bool:
        if participant_id == HOST_PARTICIPANT_ID:
            return False
        person = find_participant(self._model(), participant_id)
        if person is None or person.removed:
            return False
        return self._participants.verify(
            participant_id, lease, share_id=share_id, session_id=self.session_id
        )

    def participant_active(self, participant_id: str) -> bool:
        """Whether a joined participant still belongs to this room."""
        with operation(self._workspace), self._authority_lock:
            if (self.session_id, participant_id) in self._removed_ids:
                return False
            person = find_participant(self._model(), participant_id)
            return person is not None and not person.removed

    def participant_not_removed_in_runtime(self, participant_id: str) -> bool:
        """Cheap same-process removal check for hot WebSocket frames."""
        with self._authority_lock:
            return (self.session_id, participant_id) not in self._removed_ids

    def participant_removed(self, participant_id: str) -> bool:
        """Whether the host removed this participant of this room."""
        with operation(self._workspace), self._authority_lock:
            if (self.session_id, participant_id) in self._removed_ids:
                return True
            person = find_participant(self._model(), participant_id)
            return person is not None and person.removed

    def invite_closed(self, share_id: str) -> InviteClosure | None:
        """Why the invite of ``share_id`` is closed, or ``None`` while it is open.

        A removed guest closes the link they joined through. A removal with no lease
        row (the link is unknown) closes every invite of the room, since no link can
        be trusted to be clear of that guest; only a new room reopens them. The host
        is never part of the rule. Takes the room authority lock (an ``RLock``, so
        ``_join_locked`` can call it while holding the lock). SQLite is read only
        once a removal exists.
        """
        with operation(self._workspace), self._authority_lock:
            removed = {
                p.participant_id
                for p in self._model().participants
                if p.removed and p.participant_id != HOST_PARTICIPANT_ID
            }
            if not removed:
                return None
            bound = self._participants.invites_of(removed, session_id=self.session_id)
            if not removed <= bound.keys():
                return InviteClosure.UNKNOWN_REMOVAL
            if share_id in bound.values():
                return InviteClosure.REMOVED
            return None

    def host_takes_direct_video(self) -> bool:
        """A host page is in this room, in this process, and has room keys (#6041)."""
        snap = self._model()
        return (
            host_conn_active(self._hub_key)
            and snap.session_id == self.session_id
            and host_runs_live(snap)
        )

    def holds_connection(self, participant_id: str, connection_id: str) -> bool:
        return connection_holds(self._hub_key, participant_id, connection_id)

    def touch_connection_beat(self, participant_id: str, connection_id: str) -> None:
        touch_connection(participant_id, connection_id, hub_key=self._hub_key)

    def _check_live_member(
        self, snap: RecordSnapshot, participant_id: str, connection_id: str | None
    ) -> str | None:
        person = find_participant(snap, participant_id)
        if person is None or person.removed:
            return "participant_removed"
        if connection_id is not None:
            if not connection_holds(self._hub_key, participant_id, connection_id):
                return "stale_connection"
            touch_connection(participant_id, connection_id, hub_key=self._hub_key)
        return None

    def signal(
        self,
        *,
        participant_id: str,
        connection_id: str | None,
        payload: dict[str, Any],
        role: RecordRole,
        capabilities: list[str] | None,
        fanout: Callable[..., RecordSignalEcho],
    ) -> RecordSignalEcho:
        """Authorize and fan out a Signal or E2ee key message for one room member (#6557)."""
        with operation(self._workspace), self._authority_lock:
            snap = self._model()
            refused = self._check_live_member(snap, participant_id, connection_id)
            if refused is not None:
                raise RecordStateError(
                    refused.replace("_", " ") if refused == "participant_removed" else refused
                )
            check_video_signal(self.project, self._participants, snap, participant_id, payload)
            roster = {p.participant_id for p in snap.participants if not p.removed}
            return fanout(
                self._hub_key,
                from_id=participant_id,
                payload=payload,
                role=role,
                capabilities=capabilities,
                roster_ids=roster,
            )

    def live(
        self,
        *,
        participant_id: str,
        connection_id: str | None,
        payload: dict[str, Any],
        role: RecordRole,
        capabilities: list[str] | None,
    ) -> LiveEcho:
        """One media server call for this person (#6557), checked like a Signal. The room's
        locks cover only the check: the call can take seconds."""
        with operation(self._workspace), self._authority_lock:
            snap = self._model()
            if role != "host" and CAP_MONITOR not in list(capabilities or []):
                raise RecordAuthzError("monitor capability required")
            refused = self._check_live_member(snap, participant_id, connection_id)
            if refused:  # answered as the request's own reply, like the room's refusals
                gone = CodedValueError(refused.replace("_", " "), code=refused)
                return live_media.refusal(participant_id, payload, gone)
            roster = {p.participant_id for p in snap.participants if not p.removed}
            room = live_media.live_room(self._hub_key, self.session_id)
            epoch = room.epoch(participant_id) if room else 0  # a later removal refuses it
        return live_media.answer(room, participant_id, role, payload, connection_id, roster, epoch)

    def _leave_now(
        self, participant_id: str, connection_id: str | None, current: RecordSnapshot
    ) -> None:
        live_media.drop_live_person(self._hub_key, self.session_id, participant_id)
        super()._leave_now(participant_id, connection_id, current)

    def upload_consented(self, participant_id: str, *, take_index: int | None) -> bool:
        return guest_upload_consented(self._model(), participant_id, take_index=take_index)

    def upload_clock_ns(self, arrival: int) -> int | None:
        """Date one authenticated status read on the same clock as the socket."""
        with operation(self._workspace), self._authority_lock:
            snap = self._model()
            if snap.session_id != self.session_id:
                return None
            return room_clock.arrival_on_room_clock(self._hub_key, snap, arrival)

    def snapshot(self) -> RecordSnapshotWire:
        return build_record_snapshot_wire(
            project=self.project,
            session_id=self.session_id,
            hub_key=self._hub_key,
            snap=self._model(),
            held_reconnecting=self.reconnecting_since(),
            db_path=self._store.db_path,
            workspace=self._workspace,
            comments=self._comments,
        )

    def _publish_snapshot(self) -> int:
        """Publish the room's snapshot; return its ``server_time_ns`` stamp."""
        snap = self.snapshot()
        get_hub().publish(self._hub_key, {"plane": "record", "type": "Snapshot", "snapshot": snap})
        return int(snap["server_time_ns"])

    def publish_snapshot(self) -> int:
        """Push the room's current snapshot to every watcher (the host's discard uses it)."""
        with operation(self._workspace), self._authority_lock:
            return self._publish_snapshot()

    def is_current_room(self) -> bool:
        return self._model().session_id == self.session_id

    def is_watching(self, connection_id: str) -> bool:
        return watcher_has(self._hub_key, self.session_id, connection_id)

    def watch(self, connection_id: str, share_id: str) -> int | None:
        """Count this socket as looking in and tell the room.

        Returns the ``server_time_ns`` of the snapshot that counts it (frames stamped
        earlier do not), or None when the room is over, the link's invite is closed
        (the same rule Join applies) or the looks are full. A failed publish leaves
        no count behind.
        """
        with operation(self._workspace), self._authority_lock:
            if (
                self._model().session_id != self.session_id
                or self.invite_closed(share_id) is not None
            ):
                return None
            if not watcher_try_add(self._hub_key, self.session_id, connection_id):
                return None
            try:
                return self._publish_snapshot()
            except BaseException:
                _discard_watcher(self._hub_key, self.session_id, connection_id)
                raise

    def unwatch(self, connection_id: str) -> None:
        with operation(self._workspace), self._authority_lock:
            if _discard_watcher(self._hub_key, self.session_id, connection_id):
                self._publish_snapshot()

    def join(
        self,
        *,
        share_id: str | None = None,
        role: RecordRole,
        display_name: str | None,
        participant_id: str | None = None,
        lease: str | None = None,
        client_id: str,
        connection_id: str,
        capabilities: list[str] | None = None,
        client_seq: int | None = None,
        watching_connection_id: str | None = None,
    ) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
        with operation(self._workspace), self._authority_lock:
            return self._join_locked(
                watching_connection_id=watching_connection_id,
                share_id=share_id,
                role=role,
                display_name=display_name,
                participant_id=participant_id,
                lease=lease,
                client_id=client_id,
                connection_id=connection_id,
                capabilities=capabilities,
                client_seq=client_seq,
            )

    def _join_locked(
        self,
        *,
        share_id: str | None,
        role: RecordRole,
        display_name: str | None,
        participant_id: str | None,
        lease: str | None,
        client_id: str,
        connection_id: str,
        capabilities: list[str] | None,
        client_seq: int | None,
        watching_connection_id: str | None = None,
    ) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
        """Keep lease validation and Join atomic with host removal.

        ``watching_connection_id`` is the looking-in socket that is joining: it leaves the
        count before the Join is applied, so the ``Applied`` that lists the person carries
        the lower count.
        """
        if role == "host":
            pid, lease_out = HOST_PARTICIPANT_ID, ""
        elif not share_id:
            raise RecordAuthzError("forbidden")
        elif self._model().session_id != self.session_id:
            raise RecordAuthzError("invite_closed")
        elif participant_id and lease:
            person = find_participant(self._model(), participant_id)
            if person is not None and person.removed:
                raise RecordAuthzError("participant_removed")
            if not self.verify_lease(participant_id, lease, share_id=share_id):
                raise RecordAuthzError("invalid_lease")
            pid, lease_out = participant_id, lease
        else:
            if self.invite_closed(share_id) is not None:
                raise RecordAuthzError("invite_closed")
            pid, lease_out = self._participants.mint(session_id=self.session_id, share_id=share_id)
        inferred_since = None
        if role == "host":
            inferred_since = infer_host_offline_since(
                self._hub_key, self._model(), now_wall_ms=room_clock.now_ms(self._hub_key)
            )
        claim_connection(pid, connection_id, hub_key=self._hub_key)
        stopped_watching = False
        cmd = build_join_command(
            display_name=display_name,
            participant_id=pid,
            lease=lease_out,
            client_id=client_id,
            connection_id=connection_id,
            role=role,
            client_seq=client_seq,
        )
        try:
            if watching_connection_id is not None:
                stopped_watching = _discard_watcher(
                    self._hub_key, self.session_id, watching_connection_id
                )
            snap = self.submit(cmd, capabilities=capabilities, host_offline_since=inferred_since)
        except Exception as exc:
            last, beat = _release_connection(pid, connection_id, hub_key=self._hub_key)
            if last and beat is not None and not isinstance(exc, RecordRoomChangedError):
                _persist_host_offline_since(self._store, beat)
            if stopped_watching and watching_connection_id is not None:
                self._resume_watching(watching_connection_id)
            raise
        self._cancel_leave(pid)
        echo: dict[str, Any] = {"participant_id": pid}
        if role != "host":
            echo["lease"] = lease_out
        return echo, snap

    def _resume_watching(self, connection_id: str) -> None:
        """A refused Join leaves the person looking in: put the count back and say so."""
        if self._model().session_id != self.session_id:
            return
        watcher_readd(self._hub_key, self.session_id, connection_id)
        self._publish_snapshot()

    def submit(
        self,
        cmd: RecordCommand,
        *,
        now_wall_ms: int | None = None,
        capabilities: list[str] | None = None,
        connection_id: str | None = None,
        host_offline_since: int | None = None,
    ) -> RecordSnapshotWire:
        with operation(self._workspace), self._authority_lock:
            return self._submit_locked(
                cmd,
                now_wall_ms=now_wall_ms,
                capabilities=capabilities,
                connection_id=connection_id,
                host_offline_since=host_offline_since,
            )

    def _submit_locked(
        self,
        cmd: RecordCommand,
        *,
        now_wall_ms: int | None,
        capabilities: list[str] | None,
        connection_id: str | None,
        host_offline_since: int | None,
    ) -> RecordSnapshotWire:
        """Keep authorization, append, side effects, and removal in one room decision."""
        validate_record_submit(
            cmd, capabilities=capabilities, is_participant_active=self.participant_active
        )
        room = self._model()
        wall = room_clock.now_ms(self._hub_key) if now_wall_ms is None else now_wall_ms
        if cmd.type == "SetTarget" and not room.takes:
            target = parse_session_target(cmd.payload.get("target"))
            if target.kind == "replace":
                check_target_for_project(target, self._saved_project())
        if cmd.type == "Comment":
            placed = self._comments.get(self.session_id, str(cmd.payload.get("id") or ""))
            rewrite_comment_command(room, cmd, now_wall_ms=wall, placed=placed)
        stored_payload = dict(prepare_stored_payload(cmd))
        apply_fn = build_record_apply_fn(
            cmd,
            hub_key=self._hub_key,
            session_id=self.session_id,
            wall=wall,
            connection_id=connection_id,
            host_offline_since=host_offline_since,
            empty_snap_fn=self._empty,
            apply_cmd_fn=apply_record_command,
        )
        side_effect: Callable[[sqlite3.Connection, dict[str, Any]], None] | None = None
        if cmd.type == "Comment":

            def side_effect(conn: sqlite3.Connection, _row: dict[str, Any]) -> None:
                upsert_comment_record(
                    self._comments, self.session_id, cmd, conn=conn, upsert_fn=upsert_live_comment
                )

        _row, _snap, idempotent = self._store.append_and_apply(
            command_id=cmd.command_id,
            client_id=cmd.client_id,
            client_seq=cmd.client_seq,
            role=cmd.role,
            type=cmd.type,
            payload=stored_payload,
            causation_id=None,
            apply_fn=apply_fn,
            empty_snap_fn=self._empty,
            side_effect_fn=side_effect,
        )
        if _row["type"] == "RemoveParticipant":
            gone = str(_row["payload"]["participant_id"])
            self._removed_ids.add((self.session_id, gone))
            self._cancel_leave(gone)
            self._participants.revoke(gone, session_id=self.session_id)
            live_media.drop_live_person(self._hub_key, self.session_id, gone)
        if cmd.type == "Comment" and idempotent:
            upsert_comment_record(
                self._comments, self.session_id, cmd, upsert_fn=upsert_live_comment
            )
        api = self.snapshot()
        if cmd.type == "Join" and cmd.role == "host" and api["session_id"] != self.session_id:
            raise RecordRoomChangedError
        if idempotent:
            return api
        if cmd.type in ("Stop", "RemoveParticipant", "Consent") and api.get("state") not in (
            "recording",
            "paused",
        ):
            from podcast_mcp.services.record.sessions import persist_session_summary

            persist_session_summary(self.project, self.session_id)
        publish_applied_event(self._hub_key, cmd, api)
        return api

    def disconnect(
        self, participant_id: str, *, connection_id: str | None = None, grace: bool = False
    ) -> None:
        beat = None
        if connection_id is not None:
            last, beat = _release_connection(participant_id, connection_id, hub_key=self._hub_key)
            if not last or (grace and self._deferred(participant_id, connection_id)):
                return
        current = self._model()
        if participant_id == HOST_PARTICIPANT_ID and beat is not None:
            record_host_disconnect_since(
                self._store, beat, current, close_wall_ms=room_clock.now_ms(self._hub_key)
            )
        self._leave_now(participant_id, connection_id, current)

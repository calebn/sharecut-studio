"""Record session authority: prefixed SyncStore + participant leases + hub fanout."""

from __future__ import annotations

import itertools
import sqlite3
import threading
import time
import weakref
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from typing_extensions import TypedDict

from podcast_mcp.models import EpisodeProject
from podcast_mcp.project.io import open_project
from podcast_mcp.services.app import (
    QuiesceOutcome,
    QuiesceRefused,
    assert_workspace_admitted,
    normalize_workspace_path,
)
from podcast_mcp.services.collaboration import (
    CAP_MONITOR,
    SHARE_KIND_RECORD,
    drop_absolute_path_strings,
    get_share_registry,
    is_live_record_role,
    list_usable_shares,
    share_is_usable,
)
from podcast_mcp.services.record import live_media
from podcast_mcp.services.record.commands import (
    COMMAND_TYPES,
    RecordAuthzError,
    RecordCommand,
    authorize_record_command,
)
from podcast_mcp.services.record.e2ee_relay import RELAYED_FANOUTS as _RELAYED
from podcast_mcp.services.record.event_filter import _MARKER_BODY
from podcast_mcp.services.record.event_filter import (
    filter_record_event_for_guest as filter_record_event_for_guest,
)
from podcast_mcp.services.record.landing_math import (
    check_target_for_project,
    session_end_origin_s,
    session_take_offsets_s,
)
from podcast_mcp.services.record.leave_grace import LeaveGrace, PendingLeaves, guest_key
from podcast_mcp.services.record.live_comments import (
    RecordLiveCommentError,
    live_comment_store_for,
    upsert_live_comment,
)
from podcast_mcp.services.record.live_media_results import LiveEcho
from podcast_mcp.services.record.names import with_labels
from podcast_mcp.services.record.participants import (
    RecordParticipantStore,
    close_participant_stores_under,
)
from podcast_mcp.services.record.reducer import (
    RecordStateError,
    apply_record_command,
    prepare_host_rejoin,
)
from podcast_mcp.services.record.service_results import RecordSnapshotWire
from podcast_mcp.services.record.signal_results import RecordSignalEcho
from podcast_mcp.services.record.state import (
    HOST_HEARTBEAT_STALE_MS,
    HOST_OFFLINE_PAUSE_MS,
    HOST_PARTICIPANT_ID,
    REMOVED_SEND_MS,
    TAKE_OPEN_REMINT_MSG,
    RecordRole,
    RecordSnapshot,
    RemovedSend,
    SessionTarget,
    empty_record_snapshot,
    find_participant,
    guest_upload_consented,
    parse_session_target,
    pre_roll_left_ms,
    recording_ms,
    recording_ms_at,
    removed_send_limits,
    room_tone_countdown_left_ms,
    start_blockers,
    take_containing_wall,
)
from podcast_mcp.services.record.upload import cached_record_upload_store, parse_session_id
from podcast_mcp.services.session_sync import (
    SyncStore,
    cached_store,
    cached_sync_store,
    drop_cached_stores_for_tests,
    get_hub,
    sync_db_path,
    wait_store_operations_idle,
)
from podcast_mcp.util.bounded_cache import BoundedCache
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import CancelledProgress
from podcast_mcp.util.workspace_admission import operation, project_ref


class InviteClosure(StrEnum):
    """Why an invite is closed to new guests."""

    REMOVED = "removed"
    UNKNOWN_REMOVAL = "unknown_removal"


LEASE_IN_USE_GRACE_S = 15.0
_SID_TTL_S = 0.5
_SEQ = itertools.count(1)
RECORD_WS_COMMAND_TYPES: frozenset[str] = COMMAND_TYPES | {*_RELAYED, live_media.LIVE_COMMAND}
_STORE_LOCK = threading.Lock()
_AUTHORITIES: dict[str, tuple[threading.RLock, set[tuple[str, str]]]] = {}
_LIVE_SERVICES: dict[str, weakref.WeakSet[RecordSessionService]] = {}
_SID_CACHE: BoundedCache[str, tuple[float, str | None]] = BoundedCache(256)


class RecordRoomChangedError(RecordStateError):
    """The host attachment raced a room change."""

    def __init__(self) -> None:
        super().__init__("record room changed during host attachment")


class LeaseInUseError(PermissionError):
    """A live tab already holds this participant lease."""


@dataclass
class _Conn:
    connection_id: str
    last_beat: float


WATCHERS_PER_ROOM = 4
"""Producer-link looks per room. A joined producer's reconnect needs socket slots too."""

_CONNECTIONS: dict[str, _Conn] = {}
_HOST_CONNS: dict[str, dict[str, tuple[float, int]]] = {}
_WATCHERS: dict[tuple[str, str], set[str]] = {}
_CONN_LOCK = threading.Lock()
_LEAVES = PendingLeaves(_CONN_LOCK, _CONNECTIONS)
flush_pending_leaves = _LEAVES.flush


def watcher_count(hub_key: str, session_id: str) -> int:
    """Sockets looking in on this room now. Process-local presence, never saved."""
    with _CONN_LOCK:
        return len(_WATCHERS.get((hub_key, session_id), ()))


def _discard_watcher(hub_key: str, session_id: str, connection_id: str) -> bool:
    with _CONN_LOCK:
        ids = _WATCHERS.get((hub_key, session_id))
        if ids is None or connection_id not in ids:
            return False
        ids.discard(connection_id)
        if not ids:
            _WATCHERS.pop((hub_key, session_id), None)
        return True


def _now_pair() -> tuple[float, int]:
    return time.monotonic(), time.time_ns() // 1_000_000


def reset_record_runtime_for_tests() -> None:
    from podcast_mcp.services.document import cross_process_bridge

    cross_process_bridge().stop_all()
    get_hub().clear_for_tests()
    with _CONN_LOCK:
        _CONNECTIONS.clear()
        _HOST_CONNS.clear()
        _WATCHERS.clear()
        _LEAVES.drop_locked()
    _SID_CACHE.clear()
    live_media.reset_live_media_for_tests()
    for kind, variant in (
        ("sync", "record_"),
        ("record_upload", None),
        ("record_live_comment", None),
        ("record_participant", None),
    ):
        drop_cached_stores_for_tests(kind=kind, variant=variant)
    with _STORE_LOCK:
        _AUTHORITIES.clear()
        _LIVE_SERVICES.clear()


def next_record_client_seq() -> int:
    return next(_SEQ)


def record_hub_key(project: EpisodeProject) -> str:
    return f"record:{project.workspace_path()}"


def _workspace_cache_key(project: EpisodeProject) -> str:
    return str(project.workspace_path())


def _authority_for(project: EpisodeProject) -> tuple[threading.RLock, set[tuple[str, str]]]:
    key = _workspace_cache_key(project)
    with _STORE_LOCK:
        return _AUTHORITIES.setdefault(key, (threading.RLock(), set()))


def invalidate_record_session_cache(project: EpisodeProject) -> None:
    _SID_CACHE.pop(_workspace_cache_key(project))


def forget_workspace_runtime(workspace: str) -> None:
    """Drop the in-process record state keyed by one workspace path (its folder moved)."""
    _SID_CACHE.pop(workspace)
    with _STORE_LOCK:
        _AUTHORITIES.pop(workspace, None)
        _LIVE_SERVICES.pop(workspace, None)
    clear_connections_for_hub(f"record:{workspace}")


def hub_has_live_connections(hub_key: str, *, host: bool = True) -> bool:
    prefix = f"{hub_key}:"
    with _CONN_LOCK:
        if host and _HOST_CONNS.get(hub_key):
            return True
        if any(key.startswith(prefix) for key in _CONNECTIONS):
            return True
        return any(room[0] == hub_key and ids for room, ids in _WATCHERS.items())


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
    registry = get_share_registry()
    for key in keys:
        for row in registry.list_active_for_workspace(key):
            if (
                str(row.get("kind") or "") == SHARE_KIND_RECORD
                and is_live_record_role(row.get("role"))
                and share_is_usable(row)
                and str(row.get("session_id") or "")
            ):
                return True
    return False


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
    normalized_key = str(workspace_path)

    with _STORE_LOCK:
        matched_keys = [
            key
            for key in list(_LIVE_SERVICES)
            if key == workspace_key or normalize_workspace_path(key) == workspace_path
        ]
        services: list[RecordSessionService] = []
        for key in matched_keys:
            services.extend(list(_LIVE_SERVICES.get(key, ())))

    if _has_active_record_room(workspace_path, workspace_key, services):
        raise QuiesceRefused(
            "A recording room is open for this episode.",
            code="move_room_open",
            outcome=QuiesceOutcome.REFUSED,
            retryable=False,
        )

    if not wait_store_operations_idle(workspace_path, deadline=deadline, cancel_check=cancel_check):
        return False

    close_participant_stores_under(workspace_path)
    for svc in services:
        svc._participants.close()

    keys_to_drop = {workspace_key, normalized_key, *matched_keys}
    with _STORE_LOCK:
        for key in list(_AUTHORITIES):
            if key in keys_to_drop or normalize_workspace_path(key) == workspace_path:
                _AUTHORITIES.pop(key, None)
        for key in list(_LIVE_SERVICES):
            if key in keys_to_drop or normalize_workspace_path(key) == workspace_path:
                _LIVE_SERVICES.pop(key, None)
    for key in keys_to_drop:
        _SID_CACHE.pop(key)
        clear_connections_for_hub(f"record:{key}")
    return True


def claim_connection(participant_id: str, connection_id: str, *, hub_key: str) -> None:
    if participant_id == HOST_PARTICIPANT_ID:
        now_mono, now_wall = _now_pair()
        with _CONN_LOCK:
            _HOST_CONNS.setdefault(hub_key, {})[connection_id] = (now_mono, now_wall)
        return
    now = time.monotonic()
    key = guest_key(hub_key, participant_id)
    with _CONN_LOCK:
        existing = _CONNECTIONS.get(key)
        if (
            existing is not None
            and existing.connection_id != connection_id
            and now - existing.last_beat < LEASE_IN_USE_GRACE_S
        ):
            raise LeaseInUseError("lease_in_use")
        _CONNECTIONS[key] = _Conn(connection_id, now)


def touch_connection(participant_id: str, connection_id: str, *, hub_key: str) -> None:
    now_mono, now_wall = _now_pair()
    with _CONN_LOCK:
        if participant_id == HOST_PARTICIPANT_ID:
            bucket = _HOST_CONNS.get(hub_key)
            if bucket is not None and connection_id in bucket:
                bucket[connection_id] = (now_mono, now_wall)
            return
        existing = _CONNECTIONS.get(guest_key(hub_key, participant_id))
        if existing is not None and existing.connection_id == connection_id:
            existing.last_beat = now_mono


def connection_holds(hub_key: str, participant_id: str, connection_id: str) -> bool:
    with _CONN_LOCK:
        if participant_id == HOST_PARTICIPANT_ID:
            bucket = _HOST_CONNS.get(hub_key)
            return bucket is not None and connection_id in bucket
        existing = _CONNECTIONS.get(guest_key(hub_key, participant_id))
        return existing is not None and existing.connection_id == connection_id


def release_connection(participant_id: str, connection_id: str, *, hub_key: str) -> bool:
    """Drop this socket. Return True when the participant has no remaining connections."""
    last, _beat = _release_connection(participant_id, connection_id, hub_key=hub_key)
    return last


def _release_connection(
    participant_id: str, connection_id: str, *, hub_key: str
) -> tuple[bool, int | None]:
    with _CONN_LOCK:
        if participant_id == HOST_PARTICIPANT_ID:
            bucket = _HOST_CONNS.get(hub_key)
            if bucket is None:
                return True, None
            popped = bucket.pop(connection_id, None)
            if not bucket:
                _HOST_CONNS.pop(hub_key, None)
                beat = popped[1] if popped is not None else None
                return True, beat
            return False, None
        key = guest_key(hub_key, participant_id)
        existing = _CONNECTIONS.get(key)
        if existing is not None and existing.connection_id == connection_id:
            _CONNECTIONS.pop(key, None)
            return True, None
        return existing is None, None


def clear_connections_for_hub(hub_key: str) -> None:
    prefix = f"{hub_key}:"
    with _CONN_LOCK:
        for key in [item for item in _CONNECTIONS if item.startswith(prefix)]:
            _CONNECTIONS.pop(key, None)
        _HOST_CONNS.pop(hub_key, None)
        for room in [item for item in _WATCHERS if item[0] == hub_key]:
            _WATCHERS.pop(room, None)
        _LEAVES.drop_locked(prefix)


class ObserverFrame(TypedDict):
    """The one frame shape a looking-in socket receives."""

    plane: str
    type: str
    snapshot: dict[str, Any]


def observer_view(event: dict[str, Any]) -> ObserverFrame | None:
    """What a producer link sees while only looking in: the room's state, nothing else.

    Only ``Applied`` and ``Snapshot`` pass, each as a bare ``Snapshot`` frame through the
    guest filter with no notes, so no target, lease key, comment or Signal gets out.
    """
    if event.get("type") not in ("Applied", "Snapshot"):
        return None
    snapshot = event.get("snapshot")
    if not isinstance(snapshot, dict):
        return None
    guest = filter_record_event_for_guest(
        {"plane": "record", "type": "Snapshot", "snapshot": snapshot},
        participant_id="",
        role="guest",
    )
    if guest is None:
        return None
    return {
        "plane": "record",
        "type": "Snapshot",
        "snapshot": {**guest["snapshot"], "comments": []},
    }


def _store_for(project: EpisodeProject) -> SyncStore:
    return cached_sync_store(
        sync_db_path(project), table_prefix="record_", workspace_ref=project_ref(project)
    )


def infer_host_offline_since(
    hub_key: str,
    snap: RecordSnapshot,
    *,
    now_wall_ms: int,
) -> int | None:
    """Guess last-host-leave time when Leave never landed or the sidecar slept."""
    if snap.state not in ("recording", "paused"):
        return None
    if snap.host_offline_since_wall_ms is not None:
        return snap.host_offline_since_wall_ms
    with _CONN_LOCK:
        bucket = dict(_HOST_CONNS.get(hub_key) or {})
    if bucket:
        newest = max(max(wall for _mono, wall in bucket.values()), snap.host_last_beat_wall_ms or 0)
        if now_wall_ms - newest >= HOST_OFFLINE_PAUSE_MS:
            return newest
        return None
    if snap.host_last_beat_wall_ms is not None:
        return snap.host_last_beat_wall_ms
    return max(0, now_wall_ms - HOST_OFFLINE_PAUSE_MS)


def _persist_host_offline_since(store: Any, since_wall_ms: int) -> None:
    def mutator(raw: dict[str, Any]) -> Mapping[str, Any] | None:
        snap = RecordSnapshot.model_validate(raw)
        if snap.state not in ("recording", "paused") or snap.host_offline_since_wall_ms is not None:
            return None
        snap.host_offline_since_wall_ms = max(0, since_wall_ms)
        return snap.model_dump()

    store.mutate_snapshot(mutator)


def _participants_for(project: EpisodeProject) -> RecordParticipantStore:
    path = sync_db_path(project)
    store = cached_store(
        path,
        kind="record_participant",
        factory=lambda: RecordParticipantStore(path, workspace_ref=project_ref(project)),
        workspace_ref=project_ref(project),
    )
    assert store is not None
    return store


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
        hub = record_hub_key(project)
        store = _store_for(project)
        active = RecordSessionService.active_session_id(project)

        def guard(raw: dict[str, Any] | None) -> None:
            if not active or not raw:
                return
            snap = RecordSnapshot.model_validate(raw)
            if snap.state in ("recording", "paused"):
                raise RecordStateError(TAKE_OPEN_REMINT_MSG)

        previous = store.get_snapshot() or {}
        outgoing = previous.get("session_id")
        if outgoing and outgoing != session_id:
            from podcast_mcp.services.record.sessions import persist_session_summary

            persist_session_summary(project, str(outgoing))
        authority, _removed_ids = _authority_for(project)
        with authority:
            fresh = empty_record_snapshot(session_id, room_target)
            fresh.video_enabled = with_video
            # The Quiet please setting is sticky per project: the next room inherits it.
            fresh.pre_roll_enabled = previous.get("pre_roll_enabled") is not False
            store.reset(fresh.model_dump(), guard=guard)
            _participants_for(project).clear_except(session_id)
            live_comment_store_for(project).clear_all()
            clear_connections_for_hub(hub)
            invalidate_record_session_cache(project)


def assert_no_open_take(project: EpisodeProject) -> None:
    """Refuse remint while the active room is recording or paused."""
    session_id = RecordSessionService.active_session_id(project)
    if not session_id:
        return
    raw = _store_for(project).get_snapshot()
    if not raw:
        return
    snap = RecordSnapshot.model_validate(raw)
    if snap.state in ("recording", "paused"):
        raise RecordStateError(TAKE_OPEN_REMINT_MSG)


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
        key = _workspace_cache_key(project)
        with _STORE_LOCK:
            _LIVE_SERVICES.setdefault(key, weakref.WeakSet()).add(self)

    @staticmethod
    def active_session_id(project: EpisodeProject, *, bypass_cache: bool = False) -> str | None:
        cache_key = _workspace_cache_key(project)
        now = time.monotonic()
        hit = None if bypass_cache else _SID_CACHE.get(cache_key)
        if hit is not None and now - hit[0] < _SID_TTL_S:
            return hit[1]
        last: str | None = None
        for row in list_usable_shares(project):
            if str(row.get("kind") or "") != SHARE_KIND_RECORD:
                continue
            if not is_live_record_role(row.get("role")):
                continue
            sid = str(row.get("session_id") or "")
            if sid:
                last = sid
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
        raw = self._store.get_snapshot() or self._empty()
        return RecordSnapshot.model_validate(raw)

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
            participant_id,
            lease,
            share_id=share_id,
            session_id=self.session_id,
        )

    def removed_send(self, participant_id: str, lease: str, *, share_id: str) -> RemovedSend | None:
        """What a removed guest may still upload, or None. For the upload helpers only."""
        if participant_id == HOST_PARTICIPANT_ID:
            return None
        with operation(self._workspace), self._authority_lock:
            snap = self._model()
            limits = removed_send_limits(
                snap, participant_id, now_wall_ms=time.time_ns() // 1_000_000
            )
            if not limits or not self._participants.matches(
                participant_id, lease, share_id=share_id, session_id=self.session_id
            ):
                return None
        discarded = cached_record_upload_store(
            sync_db_path(self.project), workspace_ref=project_ref(self.project)
        ).tombstoned_takes(parse_session_id(self.session_id))
        takes = {index: limit for index, limit in limits.items() if index not in discarded}
        person = find_participant(snap, participant_id)
        if not takes or person is None or person.removed_wall_ms is None:
            return None
        return RemovedSend(person.removed_wall_ms + REMOVED_SEND_MS, takes)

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
            person = find_participant(snap, participant_id)
            if person is None or person.removed:
                raise RecordStateError("participant removed")
            if connection_id is not None:
                if not connection_holds(self._hub_key, participant_id, connection_id):
                    raise RecordStateError("stale_connection")
                touch_connection(participant_id, connection_id, hub_key=self._hub_key)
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
            person = find_participant(snap, participant_id)
            if role != "host" and CAP_MONITOR not in list(capabilities or []):
                raise RecordAuthzError("monitor capability required")
            refused = None if person is not None and not person.removed else "participant_removed"
            if not refused and connection_id is not None:
                if connection_holds(self._hub_key, participant_id, connection_id):
                    touch_connection(participant_id, connection_id, hub_key=self._hub_key)
                else:
                    refused = "stale_connection"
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

    def snapshot(self) -> RecordSnapshotWire:
        snap = self._model()
        now_ns = time.time_ns()
        now_ms = now_ns // 1_000_000
        out = snap.model_dump()
        out["recording_ms"] = recording_ms(snap, now_wall_ms=now_ms)
        out["countdown_left_ms"] = room_tone_countdown_left_ms(snap, now_wall_ms=now_ms)
        out["pre_roll_left_ms"] = pre_roll_left_ms(snap, now_wall_ms=now_ms)
        out["start_blockers"] = start_blockers(snap)
        out["server_time_ns"] = now_ns
        out["watchers"] = watcher_count(self._hub_key, snap.session_id)
        # Read-time only, like watchers: a recorded guest whose socket closed is held for
        # 30 s and reads Reconnecting… until they rejoin or leave (#5683).
        held = self.reconnecting_since()
        out["participants"] = with_labels(out["participants"], snap)
        for person in out["participants"]:
            since = held.get(person["participant_id"])
            if since is not None and person["connected"] and not person["removed"]:
                person["reconnecting_since_wall_ms"] = since
        out["timeline_start_sec"] = None
        # One tombstone read serves the take flag and the recording clock. The flag is
        # derived here and never stored: the tombstone row is the only authority.
        tombstoned: set[int] = set()
        if snap.takes:
            upload_store = cached_record_upload_store(
                self._store.db_path, workspace_ref=self._workspace
            )
            tombstoned = upload_store.tombstoned_takes(parse_session_id(self.session_id))
            for take in out["takes"]:
                take["discarded"] = take["take_index"] in tombstoned
        if snap.state in ("recording", "paused"):
            from podcast_mcp.services.record.sessions import load_session_landed_origin_s

            end_origin_s = (
                session_end_origin_s(
                    self.project,
                    self.session_id,
                    stored_origin_s=load_session_landed_origin_s(self.project, self.session_id),
                )
                if snap.target.kind == "end"
                else None
            )
            out["timeline_start_sec"] = session_take_offsets_s(
                snap.takes,
                self.project.clips,
                self.session_id,
                snap.target,
                tombstoned=tombstoned,
                origin_override_s=end_origin_s,
            ).get(snap.take_index)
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
            for row in self._comments.list_for_session(self.session_id)
        ]
        return drop_absolute_path_strings(out)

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
        with _CONN_LOCK:
            return connection_id in _WATCHERS.get((self._hub_key, self.session_id), ())

    def watch(self, connection_id: str, share_id: str) -> int | None:
        """Count this socket as looking in and tell the room.

        Returns the ``server_time_ns`` of the snapshot that counts it (frames stamped
        earlier do not), or None when the room is over, the link's invite is closed
        (the same rule Join applies) or the looks are full. A failed publish leaves
        no count behind.
        """
        with operation(self._workspace), self._authority_lock:
            if self._model().session_id != self.session_id:
                return None
            if self.invite_closed(share_id) is not None:
                return None
            key = (self._hub_key, self.session_id)
            with _CONN_LOCK:
                ids = _WATCHERS.get(key, set())
                if len(ids) >= WATCHERS_PER_ROOM and connection_id not in ids:
                    return None
                _WATCHERS[key] = ids | {connection_id}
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
            pid = HOST_PARTICIPANT_ID
            lease_out = ""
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
            pid = participant_id
            lease_out = lease
        else:
            if self.invite_closed(share_id) is not None:
                raise RecordAuthzError("invite_closed")
            pid, lease_out = self._participants.mint(session_id=self.session_id, share_id=share_id)
        inferred_since = None
        now_wall_ms = time.time_ns() // 1_000_000
        if role == "host":
            inferred_since = infer_host_offline_since(
                self._hub_key, self._model(), now_wall_ms=now_wall_ms
            )
        claim_connection(pid, connection_id, hub_key=self._hub_key)
        stopped_watching = False
        # Per-connection id so a tab reload (stable guest client_id, seq 1)
        # is not collapsed as the original Join.
        cmd = RecordCommand.parse(
            command_type="Join",
            payload={
                "display_name": display_name,
                "participant_id": pid,
                "lease": lease_out or None,
            },
            client_id=f"record-join:{connection_id}:{client_id}",
            role=role,
            participant_id=pid,
            client_seq=client_seq if client_seq is not None else 1,
        )
        # Lease stays on the Echo only — never persist it on the snapshot.
        cmd.payload.pop("lease", None)
        try:
            if watching_connection_id is not None:
                stopped_watching = _discard_watcher(
                    self._hub_key, self.session_id, watching_connection_id
                )
            snap = self.submit(
                cmd,
                capabilities=capabilities,
                host_offline_since=inferred_since,
            )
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
        with _CONN_LOCK:
            _WATCHERS.setdefault((self._hub_key, self.session_id), set()).add(connection_id)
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
        caps = list(capabilities or [])
        if cmd.role == "host" and not caps:
            caps = ["join", "monitor"]
        if cmd.client_seq is not None and cmd.client_seq <= 0:
            raise CodedValueError(
                "explicit client_seq must be positive", code="invalid_record_request"
            )
        authorize_record_command(role=cmd.role, capabilities=caps, command_type=cmd.type)
        if (
            cmd.role != "host"
            and cmd.type != "Join"
            and (not cmd.participant_id or not self.participant_active(cmd.participant_id))
        ):
            raise RecordStateError("participant removed")
        wall = time.time_ns() // 1_000_000 if now_wall_ms is None else now_wall_ms
        if cmd.type == "SetTarget" and not self._model().takes:
            target = parse_session_target(cmd.payload.get("target"))
            if target.kind == "replace":
                check_target_for_project(target, self._saved_project())
        if cmd.type == "Comment":
            self._rewrite_comment(cmd, now_wall_ms=wall)
        stored_payload = dict(cmd.payload)
        if cmd.type != "RemoveParticipant":
            # RemoveParticipant's own payload.participant_id is the removal
            # target, not the (host) actor; do not clobber it.
            stored_payload["participant_id"] = cmd.participant_id
        stored_payload.pop("lease", None)
        hub = self._hub_key

        def apply_fn(snap_dict: dict[str, Any], row: dict[str, Any]) -> Mapping[str, Any]:
            if cmd.type == "Leave" and connection_id is not None:
                with _CONN_LOCK:
                    if cmd.participant_id == HOST_PARTICIPANT_ID:
                        if _HOST_CONNS.get(hub):
                            return snap_dict
                    else:
                        existing = _CONNECTIONS.get(guest_key(hub, cmd.participant_id or ""))
                        if existing is not None:
                            return snap_dict
            current = RecordSnapshot.model_validate(snap_dict or self._empty())
            if cmd.type == "Join" and cmd.role != "host" and current.session_id != self.session_id:
                raise RecordAuthzError("invite_closed")
            if cmd.type == "Join" and cmd.role == "host":
                if current.session_id != self.session_id:
                    raise RecordRoomChangedError
                since = host_offline_since
                if since is None:
                    since = infer_host_offline_since(hub, current, now_wall_ms=wall)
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
            return apply_record_command(current, applied, now_wall_ms=wall).model_dump()

        side_effect: Callable[[sqlite3.Connection, dict[str, Any]], None] | None = None
        if cmd.type == "Comment":

            def side_effect(conn: sqlite3.Connection, _row: dict[str, Any]) -> None:
                self._upsert_comment(cmd, conn=conn)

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
            self._upsert_comment(cmd)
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
        event = drop_absolute_path_strings(
            {
                "plane": "record",
                "type": "Applied",
                "command": {"type": cmd.type, "participant_id": cmd.participant_id},
                "snapshot": api,
            }
        )
        get_hub().publish(self._hub_key, event)
        return api

    def _rewrite_comment(self, cmd: RecordCommand, *, now_wall_ms: int) -> None:
        current = self._model()
        raw_pressed = cmd.payload.get("pressed_wall_ms")
        pressed = now_wall_ms if raw_pressed is None else int(raw_pressed)
        pressed = min(max(0, pressed), now_wall_ms)
        take = take_containing_wall(current, pressed)
        if take is None:
            raise RecordStateError("cannot comment unless recording or paused")
        cmd.payload["pressed_wall_ms"] = pressed
        cmd.payload["take_index"] = take.take_index
        cmd.payload["recording_ms"] = recording_ms_at(take, wall_ms=pressed)
        cmd.payload["author"] = cmd.participant_id or ""
        if cmd.payload.get("body") == _MARKER_BODY or cmd.role == "guest":
            cmd.payload["visibility"] = None

    def _upsert_comment(
        self, cmd: RecordCommand, *, conn: sqlite3.Connection | None = None
    ) -> None:
        kwargs: dict[str, Any] = {
            "session_id": self.session_id,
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
                self._comments.upsert(**kwargs)
            else:
                # Inside the command's write transaction: commits or rolls back with it.
                upsert_live_comment(conn, **kwargs)
        except RecordLiveCommentError as exc:
            raise RecordStateError(str(exc)) from exc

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
            close_wall_ms = _now_pair()[1]
            beat = max(beat, current.host_last_beat_wall_ms or 0)
            # A fresh beat means the observed close starts the outage.
            # A stale beat can mean the socket closed long after network loss.
            since = beat if close_wall_ms - beat >= HOST_HEARTBEAT_STALE_MS else close_wall_ms
            _persist_host_offline_since(self._store, since)
        self._leave_now(participant_id, connection_id, current)


def route_record_ws_message(
    svc: RecordSessionService,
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
    svc: RecordSessionService,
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
        if not connection_holds(svc._hub_key, participant_id, connection_id):
            raise RecordStateError("stale_connection")
        if cmd.type == "Heartbeat":
            touch_connection(participant_id, connection_id, hub_key=svc._hub_key)
    snap = svc.submit(cmd, capabilities=capabilities, connection_id=connection_id)
    echo = {
        "plane": "record",
        "type": "Echo",
        "command_type": cmd.type,
        "participant_id": cmd.participant_id,
        "snapshot": snap,
    }
    return echo, client_seq + 1

"""Process-local record room runtime: connections, watchers, authorities, and stores."""

from __future__ import annotations

import threading
import time
import weakref
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from typing_extensions import TypedDict

from podcast_mcp.edits.session_suggestions import staged_comment_ids
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import normalize_workspace_path
from podcast_mcp.services.collaboration import (
    SHARE_KIND_RECORD,
    get_share_registry,
    is_live_record_role,
    share_is_usable,
)
from podcast_mcp.services.record import room_clock
from podcast_mcp.services.record.event_filter import filter_record_event_for_guest
from podcast_mcp.services.record.leave_grace import PendingLeaves, guest_key
from podcast_mcp.services.record.live_comments import live_comment_store_for
from podcast_mcp.services.record.participants import (
    RecordParticipantStore,
    close_participant_stores_under,
)
from podcast_mcp.services.record.reducer import RecordStateError
from podcast_mcp.services.record.state import (
    HOST_HEARTBEAT_STALE_MS,
    HOST_OFFLINE_PAUSE_MS,
    HOST_PARTICIPANT_ID,
    TAKE_OPEN_REMINT_MSG,
    RecordSnapshot,
    SessionTarget,
    empty_record_snapshot,
)
from podcast_mcp.services.session_sync import (
    SyncStore,
    cached_store,
    cached_sync_store,
    drop_cached_stores_for_tests,
    get_hub,
    sync_db_path,
    wait_store_operations_idle,
)
from podcast_mcp.util.workspace_admission import project_ref


class InviteClosure(StrEnum):
    """Why an invite is closed to new guests."""

    REMOVED = "removed"
    UNKNOWN_REMOVAL = "unknown_removal"


LEASE_IN_USE_GRACE_S = 15.0
_STORE_LOCK = threading.Lock()
_AUTHORITIES: dict[str, tuple[threading.RLock, set[tuple[str, str]]]] = {}
_LIVE_SERVICES: dict[str, weakref.WeakSet[Any]] = {}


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


def watcher_has(hub_key: str, session_id: str, connection_id: str) -> bool:
    with _CONN_LOCK:
        return connection_id in _WATCHERS.get((hub_key, session_id), ())


def watcher_try_add(hub_key: str, session_id: str, connection_id: str) -> bool:
    key = (hub_key, session_id)
    with _CONN_LOCK:
        ids = _WATCHERS.get(key, set())
        if len(ids) >= WATCHERS_PER_ROOM and connection_id not in ids:
            return False
        _WATCHERS[key] = ids | {connection_id}
        return True


def watcher_readd(hub_key: str, session_id: str, connection_id: str) -> None:
    with _CONN_LOCK:
        _WATCHERS.setdefault((hub_key, session_id), set()).add(connection_id)


def _discard_watcher(hub_key: str, session_id: str, connection_id: str) -> bool:
    with _CONN_LOCK:
        ids = _WATCHERS.get((hub_key, session_id))
        if ids is None or connection_id not in ids:
            return False
        ids.discard(connection_id)
        if not ids:
            _WATCHERS.pop((hub_key, session_id), None)
        return True


def _now_pair(hub_key: str) -> tuple[float, int]:
    return time.monotonic(), room_clock.now_ms(hub_key)


def record_hub_key(project: EpisodeProject) -> str:
    return f"record:{project.workspace_path()}"


def _workspace_cache_key(project: EpisodeProject) -> str:
    return str(project.workspace_path())


def _authority_for(project: EpisodeProject) -> tuple[threading.RLock, set[tuple[str, str]]]:
    key = _workspace_cache_key(project)
    with _STORE_LOCK:
        return _AUTHORITIES.setdefault(key, (threading.RLock(), set()))


def register_live_service(workspace_key: str, service: Any) -> None:
    with _STORE_LOCK:
        _LIVE_SERVICES.setdefault(workspace_key, weakref.WeakSet()).add(service)


def matching_live_services(workspace_key: str, workspace_path: Path) -> tuple[list[str], list[Any]]:
    with _STORE_LOCK:
        matched_keys = [
            key
            for key in list(_LIVE_SERVICES)
            if key == workspace_key or normalize_workspace_path(key) == workspace_path
        ]
        services: list[Any] = []
        for key in matched_keys:
            services.extend(list(_LIVE_SERVICES.get(key, ())))
        return matched_keys, services


def drop_workspace_authorities_and_services(keys_to_drop: set[str], workspace_path: Path) -> None:
    with _STORE_LOCK:
        for key in list(_AUTHORITIES):
            if key in keys_to_drop or normalize_workspace_path(key) == workspace_path:
                _AUTHORITIES.pop(key, None)
        for key in list(_LIVE_SERVICES):
            if key in keys_to_drop or normalize_workspace_path(key) == workspace_path:
                _LIVE_SERVICES.pop(key, None)


def clear_runtime_for_workspace(workspace: str) -> None:
    with _STORE_LOCK:
        _AUTHORITIES.pop(workspace, None)
        _LIVE_SERVICES.pop(workspace, None)
    clear_connections_for_hub(f"record:{workspace}")


def reset_runtime_state_for_tests() -> None:
    from podcast_mcp.services.document import cross_process_bridge

    cross_process_bridge().stop_all()
    get_hub().clear_for_tests()
    room_clock.reset_for_tests()
    with _CONN_LOCK:
        _CONNECTIONS.clear()
        _HOST_CONNS.clear()
        _WATCHERS.clear()
        _LEAVES.drop_locked()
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


def hub_has_live_connections(hub_key: str, *, host: bool = True) -> bool:
    prefix = f"{hub_key}:"
    with _CONN_LOCK:
        if host and _HOST_CONNS.get(hub_key):
            return True
        if any(key.startswith(prefix) for key in _CONNECTIONS):
            return True
        return any(room[0] == hub_key and ids for room, ids in _WATCHERS.items())


def host_conn_active(hub_key: str) -> bool:
    with _CONN_LOCK:
        return bool(_HOST_CONNS.get(hub_key))


def guest_conn_active(hub_key: str, participant_id: str) -> bool:
    with _CONN_LOCK:
        return _CONNECTIONS.get(guest_key(hub_key, participant_id)) is not None


def claim_connection(participant_id: str, connection_id: str, *, hub_key: str) -> None:
    if participant_id == HOST_PARTICIPANT_ID:
        now_mono, now_wall = _now_pair(hub_key)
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
    now_mono, now_wall = _now_pair(hub_key)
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
    room_clock.forget(hub_key)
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


def has_active_record_share(keys: set[str]) -> bool:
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


def _unshared_notes_session(raw: Mapping[str, Any]) -> str | None:
    if raw.get("guests_see_notes") is not False:
        return None
    return str(raw.get("session_id") or "") or None


def host_only_live_comment_ids(project: EpisodeProject) -> set[str]:
    raw = _store_for(project).get_snapshot() or {}
    return live_comment_store_for(project).hosts_only_ids(_unshared_notes_session(raw))


def reset_room_stores(
    project: EpisodeProject,
    *,
    session_id: str,
    room_target: SessionTarget,
    with_video: bool,
    active_session_id: str | None,
) -> None:
    hub = record_hub_key(project)
    store = _store_for(project)

    def guard(raw: dict[str, Any] | None) -> None:
        if not active_session_id or not raw:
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
        comments = live_comment_store_for(project)
        if unshared := _unshared_notes_session(previous):
            comments.pin_unpinned_to_hosts(unshared)
        comments.clear_all(
            {c.id for c in project.comments}.union(
                *map(staged_comment_ids, project.editorial.session_suggestions)
            )
        )
        clear_connections_for_hub(hub)


def record_host_disconnect_since(
    store: Any, beat: int, current: RecordSnapshot, *, close_wall_ms: int
) -> None:
    effective_beat = max(beat, current.host_last_beat_wall_ms or 0)
    # A fresh beat means the observed close starts the outage.
    # A stale beat can mean the socket closed long after network loss.
    since = (
        effective_beat
        if close_wall_ms - effective_beat >= HOST_HEARTBEAT_STALE_MS
        else close_wall_ms
    )
    _persist_host_offline_since(store, since)


def drain_idle_runtime_stores(
    workspace_key: str,
    workspace_path: Path,
    matched_keys: list[str],
    services: list[Any],
    *,
    deadline: float,
    cancel_check: Callable[[], bool] | None = None,
) -> set[str] | None:
    if not wait_store_operations_idle(workspace_path, deadline=deadline, cancel_check=cancel_check):
        return None
    close_participant_stores_under(workspace_path)
    for svc in services:
        svc._participants.close()
    keys_to_drop = {workspace_key, str(workspace_path), *matched_keys}
    drop_workspace_authorities_and_services(keys_to_drop, workspace_path)
    for key in keys_to_drop:
        clear_connections_for_hub(f"record:{key}")
    return keys_to_drop


def assert_snapshot_not_open(project: EpisodeProject) -> None:
    raw = _store_for(project).get_snapshot()
    if not raw:
        return
    snap = RecordSnapshot.model_validate(raw)
    if snap.state in ("recording", "paused"):
        raise RecordStateError(TAKE_OPEN_REMINT_MSG)


def latest_record_share_session_id(rows: Sequence[Mapping[str, Any]]) -> str | None:
    last: str | None = None
    for row in rows:
        if str(row.get("kind") or "") != SHARE_KIND_RECORD:
            continue
        if not is_live_record_role(row.get("role")):
            continue
        sid = str(row.get("session_id") or "")
        if sid:
            last = sid
    return last

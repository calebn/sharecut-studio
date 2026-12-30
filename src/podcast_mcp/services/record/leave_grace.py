"""Hold a guest's Leave for a grace after their last socket closes.

A producer is held 5 s, and so is a guest who has not accepted and took part in no take.
A recorded guest who has accepted, or took part in a take, is held 30 s, and meanwhile the
room snapshot marks them reconnecting so their tile reads Reconnecting… (#5683).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Container, Mapping
from typing import TYPE_CHECKING, Protocol

from podcast_mcp.services.app import WorkspaceQuiescingError
from podcast_mcp.services.record import room_clock
from podcast_mcp.services.record.commands import RecordAuthzError, RecordCommand
from podcast_mcp.services.record.reducer import RecordStateError, RoomFullError
from podcast_mcp.services.record.state import (
    HOST_PARTICIPANT_ID,
    PARTICIPANT_RECONNECT_GRACE_MS,
    RECORDED_RECONNECT_HOLD_MS,
    RECORDED_ROLES,
    find_participant,
    recording_at_stake,
)
from podcast_mcp.util.workspace_admission import operation

if TYPE_CHECKING:
    from podcast_mcp.services.record.state import ParticipantState, RecordSnapshot
    from podcast_mcp.util.workspace_admission import WorkspaceRef

log = logging.getLogger(__name__)


class _LeaveHandle(Protocol):
    def cancel(self) -> None: ...


class PendingLeave:
    __slots__ = ("cancelled", "fire", "handle", "reconnecting_since_wall_ms")

    def __init__(self, *, reconnecting_since_wall_ms: int | None = None) -> None:
        self.cancelled = False
        self.handle: _LeaveHandle | None = None
        self.fire: Callable[[], None] | None = None
        #: Set for a recorded guest: the room shows them Reconnecting… from then.
        self.reconnecting_since_wall_ms = reconnecting_since_wall_ms

    def cancel(self) -> None:
        self.cancelled = True
        if self.handle is not None:
            self.handle.cancel()


def _schedule_leave(delay_s: float, fn: Callable[[], None]) -> _LeaveHandle:
    timer = threading.Timer(delay_s, fn)
    timer.daemon = True
    timer.start()
    return timer


def guest_key(hub_key: str, participant_id: str) -> str:
    return f"{hub_key}:{participant_id}"


class PendingLeaves:
    def __init__(self, lock: threading.Lock, connections: Container[str]) -> None:
        self.lock = lock
        self.connections = connections
        self.held: dict[str, PendingLeave] = {}

    def flush(self) -> None:
        with self.lock:
            held = list(self.held.items())
        for key, pending in held:
            if pending.handle is not None:
                pending.handle.cancel()
            try:
                if pending.fire is not None:
                    pending.fire()
            except Exception:
                log.exception("could not apply the held leave for %s", key)
            with self.lock:
                if self.held.get(key) is pending:
                    del self.held[key]
            pending.cancel()

    def cancel(self, key: str) -> None:
        with self.lock:
            pending = self.held.pop(key, None)
        if pending is not None:
            pending.cancel()

    def reconnecting(self, prefix: str) -> Mapping[str, int]:
        """Held recorded guests under ``prefix`` with no socket back yet, by participant id."""
        with self.lock:
            return {
                key[len(prefix) :]: pending.reconnecting_since_wall_ms
                for key, pending in self.held.items()
                if key.startswith(prefix)
                and pending.reconnecting_since_wall_ms is not None
                and not pending.cancelled
                and key not in self.connections
            }

    def drop_locked(self, prefix: str = "") -> None:
        for key in [key for key in self.held if key.startswith(prefix)]:
            self.held.pop(key).cancel()


class LeaveGrace:
    _leaves: PendingLeaves
    _hub_key: str
    _workspace: WorkspaceRef
    _authority_lock: threading.RLock

    def __init_subclass__(cls, *, leaves: PendingLeaves | None = None, **kwargs: object) -> None:
        super().__init_subclass__(**kwargs)
        if leaves is not None:
            cls._leaves = leaves

    if TYPE_CHECKING:

        def is_current_room(self) -> bool: ...

        def _model(self) -> RecordSnapshot: ...

        def _publish_snapshot(self) -> int: ...

        def submit(
            self,
            cmd: RecordCommand,
            *,
            capabilities: list[str] | None = None,
            connection_id: str | None = None,
        ) -> object: ...

    def _cancel_leave(self, participant_id: str) -> None:
        if participant_id != HOST_PARTICIPANT_ID:
            self._leaves.cancel(guest_key(self._hub_key, participant_id))

    def _deferred(self, participant_id: str, connection_id: str) -> bool:
        if participant_id == HOST_PARTICIPANT_ID:
            return False
        self._defer_leave(participant_id, connection_id)
        return True

    def _defer_leave(self, participant_id: str, connection_id: str) -> None:
        leaves = self._leaves
        key = guest_key(self._hub_key, participant_id)
        snap: RecordSnapshot | None = None
        person: ParticipantState | None = None
        try:
            snap = self._model()
            person = find_participant(snap, participant_id)
        except Exception:  # a failed read must never leave the person live for good
            log.exception("could not read the room before holding a closed socket")
        recorded = (
            snap is not None
            and person is not None
            and person.role in RECORDED_ROLES
            and person.connected
            and not person.removed
            and recording_at_stake(snap, person)
        )
        pending = PendingLeave(
            reconnecting_since_wall_ms=room_clock.now_ms(self._hub_key) if recorded else None
        )
        with leaves.lock:
            previous = leaves.held.pop(key, None)
            leaves.held[key] = pending
        if previous is not None:
            previous.cancel()
        pending.fire = lambda: self._finalize_grace_leave(participant_id, connection_id, pending)
        hold_ms = RECORDED_RECONNECT_HOLD_MS if recorded else PARTICIPANT_RECONNECT_GRACE_MS
        handle = _schedule_leave(hold_ms / 1000, pending.fire)
        pending.handle = handle
        if pending.cancelled:
            handle.cancel()
        elif recorded:
            self._announce_reconnecting()

    def _announce_reconnecting(self) -> None:
        """Tell the room a recorded guest's tile now reads Reconnecting…."""
        try:
            with operation(self._workspace), self._authority_lock:
                if self.is_current_room():
                    self._publish_snapshot()
        except WorkspaceQuiescingError:
            return
        except Exception:
            log.exception("could not announce a reconnecting guest")

    def reconnecting_since(self) -> Mapping[str, int]:
        """Recorded guests held after their socket closed, by participant id (read-time only)."""
        return self._leaves.reconnecting(guest_key(self._hub_key, ""))

    def _finalize_grace_leave(
        self, participant_id: str, connection_id: str, pending: PendingLeave
    ) -> None:
        leaves = self._leaves
        key = guest_key(self._hub_key, participant_id)
        try:
            with operation(self._workspace), self._authority_lock:
                with leaves.lock:
                    if pending.cancelled or leaves.held.get(key) is not pending:
                        return
                    leaves.held.pop(key, None)
                if not self.is_current_room():
                    return
                with leaves.lock:
                    if key in leaves.connections:
                        return
                self._leave_now(participant_id, connection_id, self._model())
        except WorkspaceQuiescingError:
            # a quiesce can be undone: try again later rather than leave the hold stranded
            with leaves.lock:
                retry = leaves.held.get(key) is pending and not pending.cancelled
            if retry and pending.fire is not None:
                pending.handle = _schedule_leave(
                    PARTICIPANT_RECONNECT_GRACE_MS / 1000, pending.fire
                )
                if pending.cancelled:
                    pending.handle.cancel()
        except (RecordStateError, RecordAuthzError, RoomFullError):
            return

    def _leave_now(
        self, participant_id: str, connection_id: str | None, current: RecordSnapshot
    ) -> None:
        person = next(
            (p for p in current.participants if p.participant_id == participant_id and p.connected),
            None,
        )
        if person is None:
            return
        cmd = RecordCommand.parse(
            command_type="Leave",
            payload={},
            client_id=f"disconnect:{participant_id}",
            role=person.role,
            participant_id=participant_id,
            client_seq=None,  # DB-generated seq survives restarts past persisted rows.
        )
        try:
            self.submit(cmd, capabilities=["join", "monitor"], connection_id=connection_id)
        except (RecordStateError, RecordAuthzError, RoomFullError):
            return

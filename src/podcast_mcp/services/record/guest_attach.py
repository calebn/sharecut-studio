from __future__ import annotations

import contextlib
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Literal

from starlette.concurrency import run_in_threadpool

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import QuiesceOutcome, QuiesceRefused, WorkspaceQuiescingError
from podcast_mcp.services.record import (
    RecordAuthzError,
    RecordRole,
    RecordSessionService,
    filter_record_event_for_guest,
    invalidate_record_session_cache,
    observer_view,
    route_record_ws_message,
)
from podcast_mcp.services.session_sync import guest_display_name

ThreadRunner = Callable[..., Awaitable[Any]]
LookRefusal = Literal["room_ended", "invite_closed", "too_many"]


def _shows_guests_the_notes(message: Mapping[str, Any]) -> bool:
    payload = message.get("payload")
    return (
        message.get("command_type") == "SetGuestsSeeNotes"
        and isinstance(payload, dict)
        and payload.get("enabled") is True
    )


class GuestRecordAttachment:
    def __init__(
        self,
        project: EpisodeProject,
        *,
        session_id: str,
        share_id: str,
        role: RecordRole,
        client_id: str,
        connection_id: str,
        name: str | None,
        capabilities: list[str],
        assistant_made: bool,
        watching: bool,
    ) -> None:
        self._project = project
        self._session_id = session_id
        self._share_id = share_id
        self._role: RecordRole = role
        self._client_id = client_id
        self._connection_id = connection_id
        self._name = name
        self._capabilities = capabilities
        self._assistant_made = assistant_made
        self._participant_id: str | None = None
        self._counted = False
        self._counted_at = 0
        self.watching = watching
        self.record: RecordSessionService | None = None

    @property
    def joined(self) -> bool:
        return self._participant_id is not None

    @property
    def participant_id(self) -> str | None:
        return self._participant_id

    def refuse_move_while_open(self) -> None:
        record = self.record
        if record is not None:
            try:
                active = record.is_current_room()
            except WorkspaceQuiescingError:
                invalidate_record_session_cache(self._project)
                active = RecordSessionService.active_session_id(self._project) == self._session_id
        else:
            invalidate_record_session_cache(self._project)
            active = RecordSessionService.active_session_id(self._project) == self._session_id
        if active:
            raise QuiesceRefused(
                "A recording room is open for this episode.",
                code="move_room_open",
                outcome=QuiesceOutcome.REFUSED,
                retryable=False,
            )

    def connection_valid(self, share_valid: Callable[[], bool]) -> bool:
        record = self.record
        return (
            record is not None
            and share_valid()
            and (self._participant_id is None or record.participant_active(self._participant_id))
            and (not self.watching or self.joined or record.invite_closed(self._share_id) is None)
        )

    def refused_by_closed_invite(self, share_valid: Callable[[], bool]) -> bool:
        record = self.record
        if record is None or self.joined:
            return False
        return share_valid() and record.invite_closed(self._share_id) is not None

    def was_removed(self) -> bool:
        """Whether this socket's own participant was removed by the host."""
        record, pid = self.record, self._participant_id
        return record is not None and pid is not None and record.participant_removed(pid)

    def participant_runtime_valid(self) -> bool:
        record = self.record
        return record is not None and (
            self._participant_id is None
            or record.participant_not_removed_in_runtime(self._participant_id)
        )

    async def watch(self, run: ThreadRunner) -> LookRefusal | None:
        record = self.record
        assert record is not None
        stamp = await run(record.watch, self._connection_id, self._share_id)
        self._counted = stamp is not None
        self._counted_at = stamp or 0
        if self._counted:
            return None
        if not await run(record.is_current_room):
            return "room_ended"
        if await run(record.invite_closed, self._share_id) is not None:
            return "invite_closed"
        return "too_many"

    async def look_invite_closed(self, run: ThreadRunner) -> bool:
        record = self.record
        assert record is not None
        return (
            self.watching
            and not self.joined
            and await run(record.invite_closed, self._share_id) is not None
        )

    def from_other_room(self, event: Mapping[str, Any]) -> bool:
        snapshot = event.get("snapshot")
        return isinstance(snapshot, dict) and snapshot.get("session_id") != self._session_id

    def view_of(self, event: dict[str, Any]) -> Mapping[str, Any] | None:
        if self.joined:
            return filter_record_event_for_guest(
                event,
                participant_id=self._participant_id or "",
                role=self._role,
            )
        if self.watching:
            snapshot = event.get("snapshot")
            stamp = snapshot.get("server_time_ns") if isinstance(snapshot, dict) else None
            stamp = stamp if isinstance(stamp, int) else 0
            frame = None if stamp < self._counted_at else observer_view(event)
            return None if frame is None else dict(frame)
        return None

    async def join(
        self, run: ThreadRunner, payload: Mapping[str, Any], client_seq: int
    ) -> tuple[Mapping[str, Any], Mapping[str, Any]]:
        record = self.record
        assert record is not None
        if payload.get("placeholder") is True:
            display_name = None
        else:
            display_name = guest_display_name(payload.get("display_name") or self._name)
        return await run(
            record.join,
            share_id=self._share_id,
            role=self._role,
            display_name=display_name,
            participant_id=payload.get("participant_id"),
            lease=payload.get("lease"),
            client_id=self._client_id,
            connection_id=self._connection_id,
            capabilities=self._capabilities,
            client_seq=client_seq,
            watching_connection_id=self._connection_id if self._counted else None,
        )

    async def look_dropped(self) -> bool:
        record = self.record
        assert record is not None
        return self._counted and not await run_in_threadpool(
            record.is_watching, self._connection_id
        )

    def seat(self, echo: Mapping[str, Any], snapshot: Mapping[str, Any]) -> Mapping[str, Any]:
        participant_id = str(echo["participant_id"])
        self._participant_id = participant_id
        filtered = filter_record_event_for_guest(
            {"plane": "record", "type": "Snapshot", "snapshot": snapshot},
            participant_id=participant_id,
            role=self._role,
        )
        return (filtered or {}).get("snapshot", snapshot)

    async def command(
        self, run: ThreadRunner, message: dict[str, Any], seq: int
    ) -> Mapping[str, Any]:
        if self._assistant_made and _shows_guests_the_notes(message):
            raise RecordAuthzError("the host turns this on in a room an assistant made")
        echo, _seq = await run(
            route_record_ws_message,
            self.record,
            message,
            client_id=self._client_id,
            role=self._role,
            participant_id=self._participant_id,
            seq=seq,
            capabilities=self._capabilities,
            connection_id=self._connection_id,
        )
        filtered = filter_record_event_for_guest(
            echo,
            participant_id=self._participant_id or "",
            role=self._role,
        )
        return filtered or echo

    async def release(self, *, left: bool) -> None:
        record = self.record
        try:
            if record is not None and self._counted:
                with contextlib.suppress(WorkspaceQuiescingError):
                    await run_in_threadpool(record.unwatch, self._connection_id)
        finally:
            try:
                if record is not None and self._participant_id is not None:
                    with contextlib.suppress(WorkspaceQuiescingError):
                        await run_in_threadpool(
                            record.disconnect,
                            self._participant_id,
                            connection_id=self._connection_id,
                            grace=not left,
                        )
            finally:
                self.record = None

"""What an admitted guest record socket does with each inbound frame and room event."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from typing import Any, Protocol

from podcast_mcp.services.app import WorkspaceQuiescingError
from podcast_mcp.services.record import (
    CLIENT_VISIBLE_AUTHZ_CODES,
    GuestRecordAttachment,
    LeaseInUseError,
    RecordAuthzError,
    RoomFullError,
)
from podcast_mcp.services.record.guest_attach import ThreadRunner
from podcast_mcp.services.record.guest_frames import error_frame, parse_guest_frame, rate_spends
from podcast_mcp.services.remote_mcp import host_rate_limit_enabled
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.rate_limit import allow_all

_INVITE_CLOSED_FRAME = {"plane": "record", "type": "Error", "code": "invite_closed"}
_REMOVED_FRAME = {"plane": "record", "type": "Error", "code": "participant_removed"}


class GuestLine(Protocol):
    """The accepted socket, as far as the turns use it."""

    @property
    def closed(self) -> bool: ...

    async def send_json(self, payload: Mapping[str, Any]) -> None: ...

    async def close(self, code: int, reason: str) -> None: ...

    async def close_invalid(self, reason: str) -> None: ...

    async def share_ok_on_frame(self) -> bool: ...

    def note_malformed(self) -> bool: ...


class CommandFailure(Protocol):
    """An unexpected command error, already logged and made safe to show a guest."""

    @property
    def detail(self) -> str: ...

    @property
    def code(self) -> str: ...

    @property
    def close_code(self) -> int: ...

    @property
    def close_reason(self) -> str: ...


def closing_frame(
    attachment: GuestRecordAttachment, share_valid: Callable[[], bool]
) -> Mapping[str, Any] | None:
    """What a socket that may no longer be served hears before it closes."""
    if attachment.was_removed():
        return dict(_REMOVED_FRAME)
    refused = attachment.refused_by_closed_invite(share_valid)
    return dict(_INVITE_CLOSED_FRAME) if refused else None


class GuestRecordTurns:
    """``send_lock`` is shared with the keepalive, so a Join's answer goes out unbroken."""

    def __init__(
        self,
        attachment: GuestRecordAttachment,
        line: GuestLine,
        *,
        run: ThreadRunner,
        send_lock: asyncio.Lock,
        token: str,
        connection_id: str,
        classify: Callable[[Exception], CommandFailure],
    ) -> None:
        self._attachment = attachment
        self._line = line
        self._run = run
        self._send_lock = send_lock
        self._token = token
        self._connection_id = connection_id
        self._classify = classify

    async def watch(self) -> bool:
        """Count a look-in; when it is refused, close the socket and return ``False``."""
        refused = await self._attachment.watch(self._run)
        if refused is None:
            return True
        if refused == "room_ended":
            await self._line.close(4403, "record room ended")
        elif refused == "invite_closed":
            await self._line.send_json(dict(_INVITE_CLOSED_FRAME))
            await self._line.close(4403, "invite closed")
        else:
            await self._line.close(4429, "too many looking in")
        return False

    async def relay(self, event: dict[str, Any]) -> bool:
        """Send one room event to this socket; return ``False`` once the socket is done."""
        attachment, line = self._attachment, self._line
        # One hold of the send lock covers every check and the send. A Join holds it from start
        # to answer, so once it is ours `attachment.joined` is settled.
        async with self._send_lock:
            if await attachment.look_invite_closed(self._run):
                # The invite closed: a look gets what a Join gets, and never a frame that shows
                # the room after the closure.
                await line.send_json(dict(_INVITE_CLOSED_FRAME))
                await line.close(4403, "invite closed")
                return False
            if not await line.share_ok_on_frame() or not attachment.participant_runtime_valid():
                await line.close_invalid("participant removed or share revoked")
                return False
            if attachment.from_other_room(event):
                # A remint swaps the room under an open socket: never relay the new one.
                await line.close(4403, "record room ended")
                return False
            view = attachment.view_of(event)
            if view is None:
                return True
            await line.send_json(view)
        return not line.closed

    async def receive(self, text: str) -> bool:
        """Apply one inbound frame; return ``False`` when the socket should stop reading."""
        attachment, line = self._attachment, self._line
        if not await line.share_ok_on_frame() or not attachment.participant_runtime_valid():
            await line.close_invalid("participant removed or share revoked")
            return False
        try:
            msg, frame_bytes = parse_guest_frame(text, joined=attachment.joined)
        except ValueError:
            if line.note_malformed():
                await line.close(4400, "too many malformed frames")
                return False
            return True
        if not isinstance(msg, dict) or msg.get("type") != "Record":
            await line.send_json({"plane": "record", "type": "Error", "code": "join_first"})
            return True
        command_type = str(msg.get("command_type") or "")
        if self._rate_limited(command_type, frame_bytes):
            await line.send_json(error_frame("rate_limited", msg))
            return True
        return await self._apply(msg, command_type)

    def _rate_limited(self, command_type: str, frame_bytes: int) -> bool:
        return (
            host_rate_limit_enabled()
            and command_type not in ("Heartbeat", "HeadphonesAck")
            and not allow_all(
                rate_spends(
                    command_type,
                    self._token,
                    f"{self._token}:{self._connection_id}",
                    self._attachment.participant_id,
                    frame_bytes,
                )
            ).allowed
        )

    async def _apply(self, msg: dict[str, Any], command_type: str) -> bool:
        line = self._line
        try:
            try:
                client_seq = int(msg.get("client_seq") or 1)
            except (ValueError, TypeError, OverflowError) as exc:
                raise CodedValueError(
                    "invalid client sequence", code="invalid_record_request"
                ) from exc
            if self._attachment.joined:
                await line.send_json(await self._attachment.command(self._run, msg, client_seq))
            elif command_type == "Join":
                await self._join(msg, client_seq)
            else:
                await line.send_json(error_frame("join_first", msg))
        except WorkspaceQuiescingError:
            return False
        except LeaseInUseError:
            await line.send_json(error_frame("lease_in_use", msg))
        except RecordAuthzError as exc:
            code = str(exc)
            if code not in CLIENT_VISIBLE_AUTHZ_CODES:
                code = "forbidden"
            await line.send_json(error_frame(code, msg))
            if code == "invite_closed":
                # 4403 is the only close code every shipped client treats as terminal; any
                # other code makes an older bundle reconnect in a loop.
                await line.close(4403, "invite closed")
                return False
        except RoomFullError:
            await line.send_json(error_frame("room_full", msg))
        except Exception as exc:
            failure = self._classify(exc)
            if failure.close_code == 1011:
                await line.close(1011, failure.close_reason)
                return False
            await line.send_json(
                error_frame("invalid_state", msg, detail=failure.detail, error_code=failure.code)
            )
        return True

    async def _join(self, msg: Mapping[str, Any], client_seq: int) -> None:
        raw_payload = msg.get("payload")
        payload: dict[str, Any] = raw_payload if isinstance(raw_payload, dict) else {}
        attachment, line = self._attachment, self._line
        # The pump filters by who this socket is, so it waits out the Join: nothing else goes
        # out between the Join and the Snapshot that follows.
        async with self._send_lock:
            try:
                echo, snap = await attachment.join(self._run, payload, client_seq)
            except WorkspaceQuiescingError:
                raise
            except Exception:
                if await attachment.look_dropped():
                    # A refused Join could not put the count back: never leave an uncounted
                    # looker.
                    await line.close(4403, "record room ended")
                raise
            snap_out = attachment.seat(echo, snap)
            await line.send_json({"plane": "record", "type": "Echo", **echo})
            await line.send_json({"plane": "record", "type": "Snapshot", "snapshot": snap_out})

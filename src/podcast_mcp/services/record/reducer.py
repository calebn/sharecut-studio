"""Pure record-session reducer. All state-machine tests target this module."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Protocol

from podcast_mcp.services.record.commands import RecordCommand
from podcast_mcp.services.record.names import normalize_name
from podcast_mcp.services.record.state import (
    HOST_OFFLINE_PAUSE_MS,
    HOST_PARTICIPANT_ID,
    RECORDED_ROLES,
    ConsentWindow,
    ParticipantState,
    PauseEntry,
    PauseReason,
    PreRollRound,
    RecordSnapshot,
    RoomToneRound,
    StartBlocker,
    TakeState,
    describe_start_blockers,
    find_participant,
    parse_session_target,
    pre_roll_left_ms,
    producer_count,
    recorded_cap,
    recorded_count,
    room_tone_countdown_left_ms,
    start_blockers,
    take_consented_participant_ids,
    unmet_start_blockers,
)
from podcast_mcp.util.coded_error import CodedError, CodedValueError

PRE_ROLL_FIRST_TAKE_MSG = "Quiet please only runs before the first take"
START_SUPERSEDED_MSG = "start superseded: the take already changed"


class RecordStateError(CodedError, ValueError):
    """Illegal record-session transition."""

    code = "record_state_refused"


class RoomFullError(RecordStateError):
    """Recorded or producer cap would be exceeded."""

    code = "room_full"


class RecordStartWaitingError(RecordStateError):
    code = "record_start_waiting"

    def __init__(
        self,
        blockers: list[StartBlocker],
        *,
        skip_with: Callable[[list[str]], str] | None = None,
    ) -> None:
        super().__init__(describe_start_blockers(blockers, skip_with=skip_with))
        self.blockers = blockers


def _iso(now_wall_ms: int) -> str:
    return datetime.fromtimestamp(now_wall_ms / 1000, tz=UTC).isoformat()


def _require_self(snap: RecordSnapshot, cmd: RecordCommand) -> ParticipantState:
    person = find_participant(snap, cmd.participant_id)
    if person is None or person.removed:
        raise RecordStateError("unknown participant")
    return person


def _current_take(snap: RecordSnapshot) -> TakeState:
    for take in snap.takes:
        if take.take_index == snap.take_index:
            return take
    raise RecordStateError("no active take")


def _note_take_consent(
    take: TakeState, participant_id: str, *, accepted: bool, now_wall_ms: int
) -> None:
    """Update the current take's consent roster and windows for a mid-take Accept/Decline."""
    ids = take.consented_participant_ids
    if accepted and participant_id not in ids:
        ids.append(participant_id)
    elif not accepted and participant_id in ids:
        ids.remove(participant_id)
    if not take.consent_windows:
        # A take stored before consent windows existed keeps none, so readers
        # fall back to the participant's single consent time for all of it.
        return
    windows = take.consent_windows.setdefault(participant_id, [])
    is_open = bool(windows) and windows[-1].end_wall_ms is None
    if accepted and not is_open:
        windows.append(ConsentWindow(start_wall_ms=now_wall_ms))
    elif not accepted and is_open:
        windows[-1].end_wall_ms = now_wall_ms


def _note_take_consent_if_live(
    snap: RecordSnapshot, person: ParticipantState, *, accepted: bool, now_wall_ms: int
) -> None:
    """Update the current take when a recorded participant's consent changes mid-take."""
    if snap.state in ("recording", "paused") and person.role in RECORDED_ROLES:
        _note_take_consent(
            _current_take(snap),
            person.participant_id,
            accepted=accepted,
            now_wall_ms=now_wall_ms,
        )


def _new_take(snap: RecordSnapshot, take_index: int, now_wall_ms: int) -> TakeState:
    """A take started now, with a consent window open for everyone on its roster."""
    roster = take_consented_participant_ids(snap)
    return TakeState(
        take_index=take_index,
        session_start_wall_ms=now_wall_ms,
        session_start_iso=_iso(now_wall_ms),
        consented_participant_ids=roster,
        consent_windows={pid: [ConsentWindow(start_wall_ms=now_wall_ms)] for pid in roster},
    )


def _refuse_unmet(
    snap: RecordSnapshot,
    without: list[str],
    *,
    now_wall_ms: int,
    relax_for_count: bool = True,
) -> None:
    unmet = unmet_start_blockers(
        snap, without=without, now_wall_ms=now_wall_ms, relax_for_count=relax_for_count
    )
    if any(row["code"] == "no_recorder" for row in unmet):
        raise RecordStateError(describe_start_blockers(unmet))
    if unmet:
        raise RecordStartWaitingError(unmet)
    if not take_consented_participant_ids(snap):
        raise RecordStateError("cannot start: nobody has accepted recording")


def _host_live(snap: RecordSnapshot) -> bool:
    person = find_participant(snap, HOST_PARTICIPANT_ID)
    return person is not None and person.connected and not person.removed


def _recorded_join_full(snap: RecordSnapshot, role: str) -> bool:
    # The room's own cap, but never more than this process carries: a room opened with 10
    # that comes back without its media server is browser to browser again (#6557).
    cap = min(int(snap.caps.get("recorded") or 0), recorded_cap())
    live = recorded_count(snap)
    if role == "host":
        return live >= cap
    if role == "guest":
        reserved = 0 if _host_live(snap) else 1
        return live + reserved >= cap
    return False


def _rename(person: ParticipantState, name: str, *, now_wall_ms: int) -> None:
    if normalize_name(name) != normalize_name(person.display_name):
        person.named_wall_ms = now_wall_ms
    person.display_name = name


def _join(snap: RecordSnapshot, cmd: RecordCommand, *, now_wall_ms: int) -> RecordSnapshot:
    pid = cmd.participant_id
    if not pid:
        raise RecordStateError("participant_id required")
    existing = find_participant(snap, pid)
    if existing is not None and existing.removed:
        raise RecordStateError("participant removed")
    display_name = str(cmd.payload.get("display_name") or "")
    if existing is None:
        if cmd.role in ("host", "guest") and _recorded_join_full(snap, cmd.role):
            raise RoomFullError("room_full")
        if cmd.role == "producer" and producer_count(snap) >= int(snap.caps.get("producers") or 0):
            raise RoomFullError("room_full")
        consented = True if cmd.role == "host" else None
        person = ParticipantState(
            participant_id=pid,
            role=cmd.role,
            display_name=display_name,
            connected=True,
            consented=consented,
            consented_wall_ms=now_wall_ms if cmd.role == "host" else None,
            joined_wall_ms=now_wall_ms,
            connected_wall_ms=now_wall_ms,
            named_wall_ms=now_wall_ms,
        )
        snap.participants.append(person)
        if cmd.role == "host":
            snap.host_last_beat_wall_ms = now_wall_ms
            return _apply_host_return(snap, now_wall_ms=now_wall_ms)
        return snap
    if not existing.connected:
        if existing.role in ("host", "guest") and _recorded_join_full(snap, existing.role):
            raise RoomFullError("room_full")
        if existing.role == "producer" and producer_count(snap) >= int(
            snap.caps.get("producers") or 0
        ):
            raise RoomFullError("room_full")
    was_connected = existing.connected
    existing.connected = True
    if not was_connected:
        existing.connected_wall_ms = now_wall_ms
    existing.role = cmd.role
    if display_name and not cmd.payload.get("placeholder"):
        _rename(existing, display_name, now_wall_ms=now_wall_ms)
    if cmd.role == "host":
        existing.participant_id = existing.participant_id or HOST_PARTICIPANT_ID
        # The host may have turned their own mic off; a reconnect keeps that choice.
        if existing.consented is None:
            existing.consented = True
        if existing.consented_wall_ms is None:
            existing.consented_wall_ms = now_wall_ms
        snap.host_last_beat_wall_ms = now_wall_ms
        return _apply_host_return(snap, now_wall_ms=now_wall_ms)
    if cmd.role == "guest" and snap.state in ("lobby", "stopped"):
        # A returning device must preflight its own local keeper before it can
        # consent to the next take, even when its prior consent was persisted.
        existing.consented = None
        existing.consented_wall_ms = None
        existing.storage_blocked = False
        existing.recovery_pending = False
    return snap


def _clear_live_pause_reason(snap: RecordSnapshot) -> None:
    snap.pause_reason = None
    snap.host_offline_gap_ms = None


def _enter_pause(
    snap: RecordSnapshot,
    now_wall_ms: int,
    *,
    reason: PauseReason | None = None,
) -> RecordSnapshot:
    take = _current_take(snap)
    take.pauses.append(
        PauseEntry(seq=len(take.pauses), pause_wall_ms=now_wall_ms, pause_reason=reason)
    )
    snap.state = "paused"
    if reason is not None:
        snap.pause_reason = reason
    return snap


def prepare_host_rejoin(snap: RecordSnapshot, *, since_wall_ms: int) -> RecordSnapshot:
    """Apply last-host Leave semantics without appending a Leave command."""
    person = find_participant(snap, HOST_PARTICIPANT_ID)
    if person is not None:
        person.connected = False
    if snap.state in ("recording", "paused") and snap.host_offline_since_wall_ms is None:
        snap.host_offline_since_wall_ms = max(0, since_wall_ms)
    return snap


def _apply_host_return(snap: RecordSnapshot, *, now_wall_ms: int) -> RecordSnapshot:
    since = snap.host_offline_since_wall_ms
    snap.host_offline_since_wall_ms = None
    if since is None:
        return snap
    if snap.state == "paused":
        return snap
    if snap.state != "recording":
        return snap
    gap = max(0, now_wall_ms - since)
    if gap < HOST_OFFLINE_PAUSE_MS:
        return snap
    _enter_pause(snap, now_wall_ms, reason="host_reconnect")
    snap.host_offline_gap_ms = gap
    return snap


def _note_report(snap: RecordSnapshot, cmd: RecordCommand) -> RecordSnapshot:
    """What a page says of its own part of a take: its segments, or the video it has left to send."""
    pid = _require_self(snap, cmd).participant_id
    index = int(cmd.payload["take_index"])
    take = next((t for t in snap.takes if t.take_index == index), None)
    if take is None:
        raise RecordStateError("unknown take")
    if cmd.type == "VideoReport":
        take.video_left[pid] = cmd.payload["left_bytes"]
    else:
        reported = take.segment_reports.get(pid, 0)
        take.segment_reports[pid] = max(reported, int(cmd.payload["segments"]))
    return snap


_SELF_FLAGS: dict[str, tuple[str, str]] = {
    "SetMuted": ("muted", "muted"),
    "HeadphonesAck": ("headphones_ack", "ok"),
    "StorageBlocked": ("storage_blocked", "blocked"),
    "RecoveryPending": ("recovery_pending", "pending"),
}
_BOOL_ROOM_FLAGS: dict[str, str] = {
    "SetPreRoll": "pre_roll_enabled",
}


class _CommandHandler(Protocol):
    def __call__(
        self, snap: RecordSnapshot, cmd: RecordCommand, /, *, now_wall_ms: int
    ) -> RecordSnapshot: ...


def _leave(out: RecordSnapshot, cmd: RecordCommand, *, now_wall_ms: int) -> RecordSnapshot:
    person = _require_self(out, cmd)
    person.connected = False
    if (
        person.participant_id == HOST_PARTICIPANT_ID
        and out.state in ("recording", "paused")
        and out.host_offline_since_wall_ms is None
    ):
        out.host_offline_since_wall_ms = max(0, now_wall_ms)
    return out


def _consent(out: RecordSnapshot, cmd: RecordCommand, *, now_wall_ms: int) -> RecordSnapshot:
    person = _require_self(out, cmd)
    accepted = bool(cmd.payload.get("accepted"))
    person.consented = accepted
    person.consented_wall_ms = now_wall_ms
    _note_take_consent_if_live(out, person, accepted=accepted, now_wall_ms=now_wall_ms)
    return out


def _update_name(out: RecordSnapshot, cmd: RecordCommand, *, now_wall_ms: int) -> RecordSnapshot:
    person = _require_self(out, cmd)
    _rename(
        person,
        str(cmd.payload.get("display_name") or person.display_name),
        now_wall_ms=now_wall_ms,
    )
    return out


def _heartbeat(out: RecordSnapshot, cmd: RecordCommand, *, now_wall_ms: int) -> RecordSnapshot:
    if cmd.role != "host":
        _require_self(out, cmd)
    if cmd.participant_id == HOST_PARTICIPANT_ID:
        out.host_last_beat_wall_ms = now_wall_ms
    return out


def _comment(out: RecordSnapshot, cmd: RecordCommand, *, now_wall_ms: int) -> RecordSnapshot:
    del now_wall_ms
    if cmd.role != "host":
        _require_self(out, cmd)
    return out


def _start_take(out: RecordSnapshot, cmd: RecordCommand, *, now_wall_ms: int) -> RecordSnapshot:
    without = cmd.payload.get("without") or []
    expected = cmd.payload.get("expected_take_index")
    if expected is not None and expected != out.take_index:
        raise RecordStateError(START_SUPERSEDED_MSG)
    if out.state not in ("lobby", "stopped"):
        raise RecordStateError(f"cannot start from {out.state}")
    _refuse_unmet(out, without, now_wall_ms=now_wall_ms)
    take_index = out.take_index + 1
    out.take_index = take_index
    out.takes.append(_new_take(out, take_index, now_wall_ms))
    out.state = "recording"
    out.pre_roll = None
    out.host_offline_since_wall_ms = None
    out.host_last_beat_wall_ms = now_wall_ms
    _clear_live_pause_reason(out)
    return out


def _start_pre_roll(out: RecordSnapshot, cmd: RecordCommand, *, now_wall_ms: int) -> RecordSnapshot:
    without = cmd.payload.get("without") or []
    if out.state != "lobby" or out.takes:
        raise RecordStateError(PRE_ROLL_FIRST_TAKE_MSG)
    if not out.pre_roll_enabled:
        raise RecordStateError("Quiet please is off for this room")
    _refuse_unmet(out, without, now_wall_ms=now_wall_ms, relax_for_count=False)
    if room_tone_countdown_left_ms(out, now_wall_ms=now_wall_ms) > 0:
        raise RecordStateError("Room tone is still recording")
    if pre_roll_left_ms(out, now_wall_ms=now_wall_ms) > 0:
        raise RecordStateError("Quiet please is already counting down")
    out.pre_roll = PreRollRound(
        round=(out.pre_roll.round if out.pre_roll else 0) + 1,
        requested_wall_ms=now_wall_ms,
        participant_ids=take_consented_participant_ids(out),
    )
    return out


def _start_room_tone(
    out: RecordSnapshot, cmd: RecordCommand, *, now_wall_ms: int
) -> RecordSnapshot:
    del cmd
    if out.state not in ("lobby", "stopped"):
        raise RecordStateError("Stop the take first")
    if pre_roll_left_ms(out, now_wall_ms=now_wall_ms) > 0:
        raise RecordStateError("Quiet please is counting down")
    if any(row["code"] == "no_recorder" for row in start_blockers(out)):
        raise RecordStateError("cannot capture room tone: nobody has joined the room")
    out.room_tone = RoomToneRound(
        round=(out.room_tone.round if out.room_tone else 0) + 1,
        requested_wall_ms=now_wall_ms,
        participant_ids=take_consented_participant_ids(out),
    )
    return out


def _set_target(out: RecordSnapshot, cmd: RecordCommand, *, now_wall_ms: int) -> RecordSnapshot:
    del now_wall_ms
    if out.takes:
        raise RecordStateError("the target is locked once a take has been recorded")
    out.target = parse_session_target(cmd.payload.get("target"))
    return out


def _pause_take(out: RecordSnapshot, cmd: RecordCommand, *, now_wall_ms: int) -> RecordSnapshot:
    del cmd
    if out.state != "recording":
        raise RecordStateError("cannot pause unless recording")
    return _enter_pause(out, now_wall_ms)


def _resume_take(out: RecordSnapshot, cmd: RecordCommand, *, now_wall_ms: int) -> RecordSnapshot:
    del cmd
    if out.state != "paused":
        raise RecordStateError("cannot resume unless paused")
    take = _current_take(out)
    if not take.pauses or take.pauses[-1].resume_wall_ms is not None:
        raise RecordStateError("no open pause")
    take.pauses[-1].resume_wall_ms = now_wall_ms
    out.state = "recording"
    out.host_last_beat_wall_ms = now_wall_ms
    _clear_live_pause_reason(out)
    return out


def _stop_take(out: RecordSnapshot, cmd: RecordCommand, *, now_wall_ms: int) -> RecordSnapshot:
    del cmd
    if out.state not in ("recording", "paused"):
        raise RecordStateError("cannot stop unless recording or paused")
    take = _current_take(out)
    if out.state == "paused" and take.pauses and take.pauses[-1].resume_wall_ms is None:
        take.pauses[-1].resume_wall_ms = now_wall_ms
    take.stopped_wall_ms = now_wall_ms
    out.state = "stopped"
    out.host_offline_since_wall_ms = None
    _clear_live_pause_reason(out)
    return out


def _remove_participant(
    out: RecordSnapshot, cmd: RecordCommand, *, now_wall_ms: int
) -> RecordSnapshot:
    target_id = str(cmd.payload.get("participant_id") or "")
    target = find_participant(out, target_id)
    if target is None:
        raise RecordStateError("unknown participant")
    target.connected = False
    target.consented = None
    target.removed_wall_ms = target.removed_wall_ms if target.removed else now_wall_ms
    target.removed = True
    _note_take_consent_if_live(out, target, accepted=False, now_wall_ms=now_wall_ms)
    return out


_COMMAND_HANDLERS: dict[str, _CommandHandler] = {
    "Join": _join,
    "Leave": _leave,
    "Consent": _consent,
    "UpdateName": _update_name,
    "Heartbeat": _heartbeat,
    "Comment": _comment,
    "Start": _start_take,
    "PreRoll": _start_pre_roll,
    "RoomToneCountdown": _start_room_tone,
    "SetTarget": _set_target,
    "Pause": _pause_take,
    "Resume": _resume_take,
    "Stop": _stop_take,
    "RemoveParticipant": _remove_participant,
}


def apply_record_command(
    snap: RecordSnapshot,
    cmd: RecordCommand,
    *,
    now_wall_ms: int,
) -> RecordSnapshot:
    out = snap.model_copy(deep=True)
    ctype = cmd.type
    if ctype in _SELF_FLAGS:
        field, key = _SELF_FLAGS[ctype]
        setattr(_require_self(out, cmd), field, bool(cmd.payload.get(key)))
        return out
    if ctype in _BOOL_ROOM_FLAGS:
        setattr(out, _BOOL_ROOM_FLAGS[ctype], cmd.payload["enabled"])
        return out
    if ctype in ("SegmentReport", "VideoReport"):
        return _note_report(out, cmd)
    handler = _COMMAND_HANDLERS.get(ctype)
    if handler is not None:
        return handler(out, cmd, now_wall_ms=now_wall_ms)
    raise CodedValueError(f"unknown record command type: {ctype}", code="record_command_unknown")

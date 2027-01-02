"""Record-session snapshot models and derived clocks."""

from __future__ import annotations

import json
from collections.abc import Callable, Container, Mapping
from typing import Annotated, Any, Literal, NamedTuple, NotRequired

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, model_validator
from typing_extensions import TypedDict

from podcast_mcp.config.runtime import RuntimeConfigError, live_media_settings
from podcast_mcp.services.record.names import display_labels
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.contracts import contract_constant

RecordState = Literal["lobby", "recording", "paused", "stopped"]
RecordRole = Literal["host", "guest", "producer"]
PauseReason = Literal["host_reconnect"]

RECORDED_ROLES: frozenset[str] = frozenset({"host", "guest"})
DEFAULT_RECORDED_CAP = 4
#: Through the host's media server (#6557) a room holds 10 recorded people.
MEDIA_SERVER_RECORDED_CAP = 10
DEFAULT_PRODUCER_CAP = 2
HOST_PARTICIPANT_ID = "p_host"
MAX_REPORTED_SEGMENTS = 5000
#: 1 PiB: far past any recording, and exact as a number in the browser.
MAX_REPORTED_VIDEO_BYTES = 2**50
MAX_KEEPER_SEGMENTS = int(contract_constant("keeper-limits.json", "max_keeper_segments"))
"""Segments one participant can have in one take: indices 0 to 999.

The browser keeper's own bound (``keeper/store.ts``): its scan, recovery and reclaim read no
index past it. A keeper opens one segment per 20 minutes recorded plus one per resume or
reload, so a take has nowhere near this many. Anything higher did not come from a keeper.
"""
HOST_OFFLINE_PAUSE_MS = 10_000
PARTICIPANT_RECONNECT_GRACE_MS = 5_000
#: How long a removed guest may still send what was recorded before the removal (#6521).
REMOVED_SEND_MS = 24 * 60 * 60 * 1000
#: Recorder overrun allowed where nothing was being recorded at the removal.
REMOVED_SEND_SLACK_MS = 500
#: A recorded guest's tile reads Reconnecting… this long before Left (spec-record CMP-REC-ROSTER).
RECORDED_RECONNECT_HOLD_MS = 30_000
HOST_HEARTBEAT_STALE_MS = 7_500
TAKE_OPEN_REMINT_MSG = "A take is open (REC/PAUSED). Stop it before minting a new room."
#: One minute of quiet; the web client's ROOM_TONE_DURATION_SEC must match.
ROOM_TONE_DURATION_SEC = 60
ROOM_TONE_COUNTDOWN_MS = ROOM_TONE_DURATION_SEC * 1000
#: The first take's "Quiet please" countdown; the web client's PRE_ROLL_MS must match.
PRE_ROLL_MS = 3_000
PRE_ROLL_START_GRACE_MS = 5_000
#: Host land is refused while a take is open; ShareCut Studio words the same reason in `landGate`.
LAND_TAKE_OPEN_MSG = "Stop the take to land it on the timeline."


class PauseEntry(BaseModel):
    model_config = ConfigDict(extra="ignore")
    seq: int
    pause_wall_ms: int
    resume_wall_ms: int | None = None
    pause_reason: PauseReason | None = None


class ConsentWindow(BaseModel):
    """A stretch of one take during which a recorded participant had consented."""

    model_config = ConfigDict(extra="ignore")
    start_wall_ms: int
    end_wall_ms: int | None = None


class TakeState(BaseModel):
    model_config = ConfigDict(extra="ignore")
    take_index: int
    session_start_wall_ms: int
    session_start_iso: str
    stopped_wall_ms: int | None = None
    pauses: list[PauseEntry] = Field(default_factory=list)
    consented_participant_ids: list[str]
    segment_reports: dict[str, int] = Field(default_factory=dict)
    # Read-time overlay. The upload store is authoritative even after the room closes.
    excluded_segments: dict[str, list[int]] = Field(default_factory=dict, exclude=True)
    # Per participant, how much camera video of this take their page still has to send
    # (#6041): 0 once all of it is sent, None while the amount isn't known.
    video_left: dict[str, int | None] = Field(default_factory=dict)
    # Per participant, when they were in this take: one window from Start (or a
    # mid-take Accept) that a Decline closes and a later Accept follows with a
    # new one. Takes stored before this field have none; readers then fall back
    # to the participant's single ``consented_wall_ms``.
    consent_windows: dict[str, list[ConsentWindow]] = Field(default_factory=dict)
    # Read-time only: ``RecordSessionService.snapshot()`` overlays it from the upload
    # tombstones (the single authority). ``exclude`` keeps every ``model_dump()``
    # write-back from storing it, so the stored snapshot never gains the key.
    discarded: bool = Field(default=False, exclude=True)


class EndTarget(BaseModel):
    kind: Literal["end"] = "end"


class StartTarget(BaseModel):
    kind: Literal["start"] = "start"


MAX_TARGET_SEC = 1_000_000.0


class InsertTarget(BaseModel):
    kind: Literal["insert"] = "insert"
    at_sec: float = Field(ge=0, le=MAX_TARGET_SEC, allow_inf_nan=False)


class ReplaceTarget(BaseModel):
    kind: Literal["replace"] = "replace"
    from_sec: float = Field(ge=0, le=MAX_TARGET_SEC, allow_inf_nan=False)
    to_sec: float = Field(ge=0, le=MAX_TARGET_SEC, allow_inf_nan=False)
    track_ids: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _range_and_tracks(self) -> ReplaceTarget:
        if self.to_sec <= self.from_sec:
            raise ValueError("replace needs to_sec after from_sec")
        if not self.track_ids:
            raise ValueError("replace needs at least one track id")
        return self


SessionTarget = Annotated[
    EndTarget | StartTarget | InsertTarget | ReplaceTarget, Field(discriminator="kind")
]
_TARGET_ADAPTER: TypeAdapter[SessionTarget] = TypeAdapter(SessionTarget)
_BARE_TARGET_HINTS = {
    "insert": 'the insert target needs a time: pass {"kind": "insert", "at_sec": <seconds>}',
    "replace": (
        "the replace target needs a time range and tracks: "
        'pass {"kind": "replace", "from_sec": <seconds>, "to_sec": <seconds>, "track_ids": [...]}'
    ),
}


def parse_session_target(raw: str | dict[str, Any] | BaseModel | None) -> SessionTarget:
    """Parse a target from a bare kind (``end``), a JSON object string or a dict; ``None`` is end."""
    if raw is None:
        return EndTarget()
    if isinstance(raw, str) and raw.strip() in _BARE_TARGET_HINTS:
        raise CodedValueError(_BARE_TARGET_HINTS[raw.strip()], code="invalid_record_request")
    try:
        if isinstance(raw, BaseModel):
            return _TARGET_ADAPTER.validate_python(raw.model_dump())
        if isinstance(raw, str):
            text = raw.strip()
            return _TARGET_ADAPTER.validate_python(
                json.loads(text) if text.startswith("{") else {"kind": text}
            )
        return _TARGET_ADAPTER.validate_python(raw)
    except (ValidationError, ValueError) as exc:
        detail = "use end, start, insert or replace"
        if isinstance(exc, ValidationError):
            reasons = []
            for err in exc.errors():
                msg = str(err["msg"])
                loc = err["loc"]
                if msg.startswith("Value error, "):
                    reasons.append(msg.removeprefix("Value error, "))
                elif len(loc) >= 2 and isinstance(loc[1], str):
                    reasons.append(f"{loc[1]}: {msg[:1].lower()}{msg[1:]}")
            if reasons:
                detail = "; ".join(reasons)
        raise CodedValueError(
            f"invalid session target: {detail}", code="invalid_record_request"
        ) from exc


class RoomToneRound(BaseModel):
    model_config = ConfigDict(extra="ignore")
    round: int
    requested_wall_ms: int
    duration_ms: int = ROOM_TONE_COUNTDOWN_MS
    participant_ids: list[str] = Field(default_factory=list)


class PreRollRound(BaseModel):
    """The announced "Quiet please" countdown; the issuing client sends the Start at its end."""

    model_config = ConfigDict(extra="ignore")
    round: int
    requested_wall_ms: int
    duration_ms: int = PRE_ROLL_MS
    participant_ids: list[str] = Field(default_factory=list)


class ParticipantState(BaseModel):
    model_config = ConfigDict(extra="ignore")
    participant_id: str
    role: RecordRole
    display_name: str
    connected: bool = False
    consented: bool | None = None
    consented_wall_ms: int | None = None
    muted: bool = False
    headphones_ack: bool = False
    storage_blocked: bool = False
    recovery_pending: bool = False
    joined_wall_ms: int
    connected_wall_ms: int | None = None
    removed: bool = False
    removed_wall_ms: int | None = None
    #: The computer's own time then, where the room's clock is apart from it (``room_clock.py``).
    removed_clock_ms: int | None = None
    named_wall_ms: int | None = None


class RoomClock(BaseModel):
    """What a room counts on from: a wall time, and the time since that start of the computer."""

    model_config = ConfigDict(extra="ignore")
    wall_ns: int
    elapsed_ns: int
    boot: str | None = None


class RecordSnapshot(BaseModel):
    model_config = ConfigDict(extra="ignore")
    version: int = 1
    session_id: str
    state: RecordState = "lobby"
    take_index: int = -1
    takes: list[TakeState] = Field(default_factory=list)
    participants: list[ParticipantState] = Field(default_factory=list)
    caps: dict[str, int] = Field(
        default_factory=lambda: {
            "recorded": recorded_cap(),
            "producers": DEFAULT_PRODUCER_CAP,
        }
    )
    host_offline_since_wall_ms: int | None = None
    host_last_beat_wall_ms: int | None = None
    pause_reason: PauseReason | None = None
    host_offline_gap_ms: int | None = None
    room_tone: RoomToneRound | None = None
    target: SessionTarget = Field(default_factory=EndTarget)
    #: Optional on read: an older build ignores both fields and drops them on its next write.
    pre_roll: PreRollRound | None = None
    pre_roll_enabled: bool = True
    video_enabled: bool = False
    clock: RoomClock | None = None


def recorded_cap() -> int:
    """How many recorded people a new room holds, the host included: 10 through the host's
    media server, 4 browser to browser. A room keeps the cap it opened with; joins also check
    this, so a room never seats more than the process serving it can carry. A media server
    setting that can't be read carries nothing, so it counts as browser to browser."""
    try:
        uses_media_server = live_media_settings().uses_media_server
    except RuntimeConfigError:
        return DEFAULT_RECORDED_CAP
    return MEDIA_SERVER_RECORDED_CAP if uses_media_server else DEFAULT_RECORDED_CAP


def empty_record_snapshot(session_id: str, target: SessionTarget | None = None) -> RecordSnapshot:
    return RecordSnapshot(session_id=session_id, target=target or EndTarget())


def _current_take(snap: RecordSnapshot) -> TakeState | None:
    if snap.take_index < 0:
        return None
    for take in snap.takes:
        if take.take_index == snap.take_index:
            return take
    return snap.takes[-1] if snap.takes else None


def host_runs_live(snap: RecordSnapshot) -> bool:
    """Whether the host's page joins the live room: not once they declined their own recording."""
    host = find_participant(snap, HOST_PARTICIPANT_ID)
    return host is None or host.consented is not False


def find_participant(snap: RecordSnapshot, participant_id: str | None) -> ParticipantState | None:
    """Roster row for ``participant_id`` (None for a falsy or unknown id)."""
    if not participant_id:
        return None
    for person in snap.participants:
        if person.participant_id == participant_id:
            return person
    return None


def take_containing_wall(snap: RecordSnapshot, wall_ms: int) -> TakeState | None:
    """Take whose wall span includes ``wall_ms`` (open take has no end)."""
    for take in snap.takes:
        if wall_ms < take.session_start_wall_ms:
            continue
        end = take.stopped_wall_ms
        if end is None or wall_ms <= end:
            return take
    return None


def consent_lead_ms(take: TakeState, consented_wall_ms: int | None) -> int | None:
    """Active take time before ``consented_wall_ms``, or None when it can't be told.

    Mirrors the web's ``consentLeadMs``: a consent before the take began owes the
    whole take (0); one after the take stopped, or none, belongs to no known
    point in it (None).
    """
    if consented_wall_ms is None:
        return None
    if consented_wall_ms < take.session_start_wall_ms:
        return 0
    if take.stopped_wall_ms is not None and consented_wall_ms > take.stopped_wall_ms:
        return None
    return recording_ms_at(take, wall_ms=consented_wall_ms)


def take_consent_bounds(
    take: TakeState, participant_id: str, consented_wall_ms: int | None
) -> tuple[int | None, list[tuple[int, int]]]:
    """Recording-clock lead before ``participant_id`` was in ``take``, and the spans they had declined.

    Each declined span is ``(start_ms, duration_ms)``: from a Decline to the next
    Accept, or to the stop when none followed. Mirrors the web's ``consentBounds``.
    Without the take's ``consent_windows`` the lead comes from ``consented_wall_ms``
    as before and nothing is declined.
    """
    windows = take.consent_windows.get(participant_id)
    if not windows:
        return consent_lead_ms(take, consented_wall_ms), []
    lead = recording_ms_at(take, wall_ms=windows[0].start_wall_ms)
    declined: list[tuple[int, int]] = []
    for index, window in enumerate(windows):
        if window.end_wall_ms is None:
            continue
        start = recording_ms_at(take, wall_ms=window.end_wall_ms)
        if index + 1 < len(windows):
            end = recording_ms_at(take, wall_ms=windows[index + 1].start_wall_ms)
        elif take.stopped_wall_ms is not None:
            end = recording_ms_at(take, wall_ms=take.stopped_wall_ms)
        else:
            continue
        if end > start:
            declined.append((start, end - start))
    return lead, declined


def paused_ms_at(take: TakeState, *, wall_ms: int) -> int:
    end = take.stopped_wall_ms if take.stopped_wall_ms is not None else wall_ms
    clamped = min(max(wall_ms, take.session_start_wall_ms), end)
    paused = 0
    for entry in take.pauses:
        pause_end = entry.resume_wall_ms if entry.resume_wall_ms is not None else clamped
        paused += max(0, min(pause_end, clamped) - entry.pause_wall_ms)
    return paused


def removed_clock_ms(person: ParticipantState) -> int | None:
    """When they were removed, to compare with the time of a file, an upload or the relay."""
    if person.removed_wall_ms is None or person.removed_clock_ms is None:
        return person.removed_wall_ms
    return person.removed_clock_ms


def newest_wall_ms(snap: RecordSnapshot) -> int:
    """The latest time that the host's beats, the people and the takes were stamped with."""
    stamps = [snap.host_last_beat_wall_ms, snap.host_offline_since_wall_ms]
    for who in snap.participants:
        stamps += [who.joined_wall_ms, who.connected_wall_ms, who.consented_wall_ms]
        stamps += [who.removed_wall_ms, who.named_wall_ms]
    for take in snap.takes:
        stamps += [take.session_start_wall_ms, take.stopped_wall_ms]
        stamps += [at for p in take.pauses for at in (p.pause_wall_ms, p.resume_wall_ms)]
    return max((at for at in stamps if at is not None), default=0)


def recording_ms_at(take: TakeState, *, wall_ms: int) -> int:
    """Recording clock at ``wall_ms`` for this take, collapsing pause spans."""
    end = take.stopped_wall_ms if take.stopped_wall_ms is not None else wall_ms
    clamped = min(max(wall_ms, take.session_start_wall_ms), end)
    elapsed = clamped - take.session_start_wall_ms
    paused = 0
    for entry in take.pauses:
        pause_end = entry.resume_wall_ms if entry.resume_wall_ms is not None else clamped
        paused += max(0, min(pause_end, clamped) - entry.pause_wall_ms)
    return max(0, elapsed - paused)


def take_recording_duration_ms(take: TakeState) -> int:
    """Recording-clock length of a stopped take; 0 if still open."""
    if take.stopped_wall_ms is None:
        return 0
    return recording_ms_at(take, wall_ms=take.stopped_wall_ms)


def recording_ms(snap: RecordSnapshot, *, now_wall_ms: int) -> int:
    """Wall minus summed pause spans; 0 outside an open take."""
    if snap.state not in ("recording", "paused"):
        return 0
    take = _current_take(snap)
    if take is None:
        return 0
    return recording_ms_at(take, wall_ms=now_wall_ms)


def room_tone_countdown_left_ms(snap: RecordSnapshot, *, now_wall_ms: int) -> int:
    """Milliseconds until the current room-tone round ends; 0 with no round."""
    if snap.room_tone is None:
        return 0
    end = snap.room_tone.requested_wall_ms + snap.room_tone.duration_ms
    return min(snap.room_tone.duration_ms, max(0, end - now_wall_ms))


def pre_roll_left_ms(snap: RecordSnapshot, *, now_wall_ms: int) -> int:
    """Milliseconds until the announced pre-roll ends; 0 outside the lobby or with no round."""
    if snap.state != "lobby" or snap.pre_roll is None:
        return 0
    end = snap.pre_roll.requested_wall_ms + snap.pre_roll.duration_ms
    return min(snap.pre_roll.duration_ms, max(0, end - now_wall_ms))


def _live(p: ParticipantState) -> bool:
    return p.connected and not p.removed


def recorded_count(snap: RecordSnapshot) -> int:
    return sum(1 for p in snap.participants if p.role in RECORDED_ROLES and _live(p))


def producer_count(snap: RecordSnapshot) -> int:
    return sum(1 for p in snap.participants if p.role == "producer" and _live(p))


class StartBlocker(TypedDict):
    """One reason host Start is refused; clients word it and offer its fix."""

    code: Literal["no_recorder", "consent_pending"]
    participant_id: NotRequired[str]
    display_name: NotRequired[str]


def start_blockers(snap: RecordSnapshot) -> list[StartBlocker]:
    """Why host Start is refused: nobody to record, or recorded people yet to accept."""
    recorded = [p for p in snap.participants if p.role in RECORDED_ROLES and _live(p)]
    if not recorded:
        return [{"code": "no_recorder"}]
    labels = display_labels(snap.participants)
    return [
        {
            "code": "consent_pending",
            "participant_id": p.participant_id,
            "display_name": labels[p.participant_id],
        }
        for p in recorded
        if p.consented is None and not p.storage_blocked
    ]


def took_part(snap: RecordSnapshot, participant_id: str) -> bool:
    return any(
        participant_id in take.consented_participant_ids
        or bool(take.consent_windows.get(participant_id))
        for take in snap.takes
    )


def recording_at_stake(snap: RecordSnapshot, person: ParticipantState) -> bool:
    return person.consented is True or took_part(snap, person.participant_id)


def pre_roll_open(snap: RecordSnapshot, *, now_wall_ms: int) -> bool:
    round_ = snap.pre_roll
    return (
        snap.state == "lobby"
        and round_ is not None
        and now_wall_ms < round_.requested_wall_ms + round_.duration_ms + PRE_ROLL_START_GRACE_MS
    )


def unmet_start_blockers(
    snap: RecordSnapshot,
    *,
    without: Container[str] = (),
    now_wall_ms: int,
    relax_for_count: bool = True,
) -> list[StartBlocker]:
    roster = snap.pre_roll.participant_ids if snap.pre_roll is not None else []
    counting = relax_for_count and bool(roster) and pre_roll_open(snap, now_wall_ms=now_wall_ms)
    return [
        row
        for row in start_blockers(snap)
        if row["code"] == "no_recorder"
        or not (
            row["participant_id"] in without or (counting and row["participant_id"] not in roster)
        )
    ]


def describe_start_blockers(
    blockers: list[StartBlocker], *, skip_with: Callable[[list[str]], str] | None = None
) -> str:
    """One sentence for a refused Start (CLI, MCP and HTTP errors)."""
    parts = []
    for row in blockers:
        if row["code"] == "no_recorder":
            parts.append("nobody has joined the room")
            continue
        name = row.get("display_name", "")
        who = name if skip_with is None else f"{name} ({row.get('participant_id', '')})"
        parts.append(f"{who} has not accepted recording")
    text = "cannot start: " + "; ".join(parts)
    pending = [row["participant_id"] for row in blockers if "participant_id" in row]
    if skip_with is not None and pending:
        text += ". To start without them, pass " + skip_with(pending)
    return text


def take_consented_participant_ids(snap: RecordSnapshot) -> list[str]:
    """Recorded participants who have currently consented (for a new take's roster).

    Liveness is deliberately not required: a consented guest whose socket dropped
    just before Start keeps the take (they still need a valid lease to upload).
    """
    return [
        p.participant_id
        for p in snap.participants
        if p.role in RECORDED_ROLES and not p.removed and p.consented is True
    ]


def guest_upload_consented(
    snap: RecordSnapshot, participant_id: str, *, take_index: int | None
) -> bool:
    """Whether ``participant_id`` may upload a chunk for ``take_index`` (None = room tone).

    Room tone uses the participant's current consent. A keeper chunk is checked
    against the take's consent roster captured at Start and updated by mid-take
    Accept/Decline. Every take supplies an explicit roster.

    A participant the host removed is refused for every take and for room tone.
    """
    person = find_participant(snap, participant_id)
    if person is None or person.removed:
        return False
    if take_index is None:
        return person.consented is True
    take = next((t for t in snap.takes if t.take_index == take_index), None)
    if take is None:
        return False
    return participant_id in take.consented_participant_ids


class RemovedCut(NamedTuple):
    """One take's bound: the last recording-clock ms, and the total audio, in ms."""

    end_ms: int
    total_ms: int
    #: The removal cut running recording, so ``end_ms`` carries no overrun slack.
    cut_running: bool


class FinishedPause(NamedTuple):
    """Where a pause falls on the recording clock, and how long it lasted."""

    at_ms: int
    length_ms: int


class RemovedWallPause(TypedDict):
    seq: int
    pause_wall_ms: int
    resume_wall_ms: int


class RemovedConsentWindow(TypedDict):
    start_wall_ms: int
    end_wall_ms: int


class RemovedTakeTiming(TypedDict):
    """Only this sender's recording history, cut off at Stop or removal."""

    session_start_wall_ms: int
    stopped_wall_ms: int
    pauses: list[RemovedWallPause]
    consent_windows: dict[str, list[RemovedConsentWindow]]


class RemovedSend(NamedTuple):
    """A removed guest's open send: when it ends, and the cut for each take."""

    expires_wall_ms: int
    limits: Mapping[int, RemovedCut]
    #: Finished pauses by take index. A page that missed one recorded through it.
    pauses: Mapping[int, list[FinishedPause]]
    discarded: frozenset[int]
    timing: Mapping[int, RemovedTakeTiming]


def finished_pauses(take: TakeState, *, before_wall_ms: int) -> list[FinishedPause]:
    """Pauses that recording resumed from before ``before_wall_ms`` and before the stop."""
    end = (
        before_wall_ms
        if take.stopped_wall_ms is None
        else min(before_wall_ms, take.stopped_wall_ms)
    )
    return [
        FinishedPause(
            recording_ms_at(take, wall_ms=entry.pause_wall_ms),
            entry.resume_wall_ms - entry.pause_wall_ms,
        )
        for entry in sorted(take.pauses, key=lambda row: row.pause_wall_ms)
        if entry.resume_wall_ms is not None and entry.resume_wall_ms < end
    ]


def removed_send_limits(
    snap: RecordSnapshot, participant_id: str, *, now_wall_ms: int
) -> Mapping[int, RemovedCut]:
    """Take index -> what this removed person may send. Empty means none."""
    person = find_participant(snap, participant_id)
    if person is None or not person.removed or person.role not in RECORDED_ROLES:
        return {}
    removed_at = person.removed_wall_ms
    if removed_at is None or now_wall_ms >= removed_at + REMOVED_SEND_MS:
        return {}
    limits: dict[int, RemovedCut] = {}
    for take in snap.takes:
        windows = take.consent_windows.get(participant_id)
        if not windows or take.session_start_wall_ms > removed_at:
            continue
        if windows[-1].end_wall_ms == removed_at:
            paused = any(
                entry.pause_wall_ms <= removed_at
                and (entry.resume_wall_ms is None or removed_at < entry.resume_wall_ms)
                for entry in take.pauses
            )
            cut_running = not paused
            end_ms = recording_ms_at(take, wall_ms=removed_at)
        elif participant_id in take.consented_participant_ids and take.stopped_wall_ms is not None:
            cut_running = False
            end_ms = take_recording_duration_ms(take)
        else:
            continue
        agreed_ms = sum(
            recording_ms_at(
                take,
                wall_ms=removed_at if window.end_wall_ms is None else window.end_wall_ms,
            )
            - recording_ms_at(take, wall_ms=window.start_wall_ms)
            for window in windows
        )
        if not cut_running:
            end_ms += REMOVED_SEND_SLACK_MS
        limits[take.take_index] = RemovedCut(end_ms, agreed_ms + REMOVED_SEND_SLACK_MS, cut_running)
    return limits


def owed_segments(take: TakeState, person: ParticipantState, have_max: int) -> int:
    """How many segments ``person`` uploads for ``take``, as far as the server can tell.

    A participant's own ``SegmentReport`` is the count; the segments already seen never shrink
    it. With no report, a guest is expected to upload one segment plus one per real Resume since
    they consented (Stop while paused closes the open pause at the stop time: that is not a
    Resume), and at least every segment up to ``have_max``. The host with no report is not
    expected: a CLI or MCP host may run no keeper. Never more than ``MAX_KEEPER_SEGMENTS``.
    """
    report = take.segment_reports.get(person.participant_id)
    excluded = take.excluded_segments.get(person.participant_id)
    if excluded:
        have_max = max(have_max, max(excluded))
    if report is not None or (person.role != "guest" and excluded):
        return min(max(report or 0, have_max + 1), MAX_KEEPER_SEGMENTS)
    if person.role != "guest":
        return 0
    since = person.consented_wall_ms or 0
    resumes = sum(
        1
        for entry in take.pauses
        if entry.resume_wall_ms is not None
        and entry.resume_wall_ms != take.stopped_wall_ms
        and entry.resume_wall_ms >= since
    )
    return min(max(1 + resumes, have_max + 1), MAX_KEEPER_SEGMENTS)

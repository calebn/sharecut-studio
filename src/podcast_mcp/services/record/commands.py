"""Record-plane commands, payload validation, and role allowlists."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Annotated, Any, Literal, TypeGuard
from uuid import uuid4

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    ValidationError,
    field_validator,
    model_validator,
)

from podcast_mcp.edits.comments import COMMENT_BODY_MAX
from podcast_mcp.services.collaboration import (
    CAP_COMMENT,
    CAP_JOIN,
    CAP_MONITOR,
    CAP_RECOVER,
    CAP_VIDEO,
)
from podcast_mcp.services.record.live_comments import (
    RecordLiveCommentError,
    parse_comment_id,
)
from podcast_mcp.services.record.state import (
    HOST_PARTICIPANT_ID,
    MAX_REPORTED_SEGMENTS,
    MAX_REPORTED_VIDEO_BYTES,
    RecordRole,
    SessionTarget,
    parse_session_target,
)
from podcast_mcp.services.session_sync import sanitize_display_name
from podcast_mcp.util.coded_error import CodedValueError

RecordCommandType = Literal[
    "Join",
    "Leave",
    "Consent",
    "SetMuted",
    "HeadphonesAck",
    "StorageBlocked",
    "Heartbeat",
    "Start",
    "Pause",
    "Resume",
    "Stop",
    "RoomToneCountdown",
    "PreRoll",
    "SetPreRoll",
    "SetTarget",
    "SetGuestsSeeNotes",
    "RemoveParticipant",
    "UpdateName",
    "Comment",
    "SegmentReport",
    "VideoReport",
]

COMMAND_TYPES: frozenset[str] = frozenset(
    {
        "Join",
        "Leave",
        "Consent",
        "SetMuted",
        "HeadphonesAck",
        "StorageBlocked",
        "Heartbeat",
        "Start",
        "Pause",
        "Resume",
        "Stop",
        "RoomToneCountdown",
        "PreRoll",
        "SetPreRoll",
        "SetTarget",
        "SetGuestsSeeNotes",
        "RemoveParticipant",
        "UpdateName",
        "Comment",
        "SegmentReport",
        "VideoReport",
    }
)

HOST_ONLY: frozenset[str] = frozenset(
    {
        "Start",
        "Pause",
        "Resume",
        "Stop",
        "RoomToneCountdown",
        "PreRoll",
        "SetPreRoll",
        "SetTarget",
        "RemoveParticipant",
    }
)
HOST_OR_PRODUCER_COMMENT: frozenset[str] = frozenset({"SetGuestsSeeNotes"})
REQUIRES_JOIN_CAP: frozenset[str] = frozenset(
    {"Consent", "SetMuted", "SegmentReport", "StorageBlocked", "VideoReport"}
)
REQUIRES_VIDEO_CAP: frozenset[str] = frozenset({"VideoReport"})
REQUIRES_COMMENT_CAP: frozenset[str] = frozenset({"Comment"})


def _is_record_command_type(command_type: str) -> TypeGuard[RecordCommandType]:
    return command_type in COMMAND_TYPES


class RecordAuthzError(PermissionError):
    """Role or capability does not allow this command."""


CLIENT_VISIBLE_AUTHZ_CODES: frozenset[str] = frozenset(
    {"participant_removed", "invalid_lease", "invite_closed"}
)
"""``RecordAuthzError`` messages the guest record WebSocket forwards verbatim; others become ``forbidden``."""


_STAND_IN: dict[str, str] = {"producer": "Producer"}


class JoinPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")
    display_name: str
    participant_id: str | None = None
    lease: str | None = None
    placeholder: bool = False
    """``display_name`` is a stand-in ("Guest"): a returning participant keeps the name the room has."""

    @field_validator("display_name", mode="before")
    @classmethod
    def _name(cls, value: Any) -> str:
        cleaned = sanitize_display_name(value, guest=False)
        if not cleaned:
            raise ValueError("display_name is required")
        return cleaned


class ConsentPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")
    accepted: bool


class SetMutedPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")
    muted: bool


class HeadphonesAckPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")
    ok: bool


class StorageBlockedPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")
    blocked: bool


class SegmentReportPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")
    take_index: StrictInt = Field(ge=0)
    segments: StrictInt = Field(ge=0)

    @field_validator("segments")
    @classmethod
    def _clamp(cls, value: int) -> int:
        return min(value, MAX_REPORTED_SEGMENTS)


class VideoReportPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")
    take_index: StrictInt = Field(ge=0)
    #: None while their camera is being recorded, or when the page can't tell how much it is.
    left_bytes: StrictInt | None = Field(ge=0, le=MAX_REPORTED_VIDEO_BYTES)


class SetTargetPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")
    target: SessionTarget


class SetGuestsSeeNotesPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")
    enabled: StrictBool


MAX_WITHOUT_IDS = 16


class PreRollPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")
    without: list[Annotated[str, Field(min_length=1)]] = Field(
        default_factory=list, max_length=MAX_WITHOUT_IDS
    )


class StartPayload(PreRollPayload):
    #: Compare-and-set: the take index the sender saw (-1 before the first take).
    expected_take_index: StrictInt | None = Field(default=None, ge=-1)

    @model_validator(mode="after")
    def _skip_names_its_take(self) -> StartPayload:
        if self.without and self.expected_take_index is None:
            raise ValueError("a skip names the take it expects")
        return self


class SetPreRollPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")
    enabled: StrictBool


class RemoveParticipantPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")
    participant_id: str = Field(min_length=1)

    @field_validator("participant_id")
    @classmethod
    def _not_the_host(cls, value: str) -> str:
        if value == HOST_PARTICIPANT_ID:
            raise ValueError("the host cannot be removed")
        return value


class UpdateNamePayload(BaseModel):
    model_config = ConfigDict(extra="ignore")
    display_name: str

    @field_validator("display_name", mode="before")
    @classmethod
    def _name(cls, value: Any) -> str:
        cleaned = sanitize_display_name(value, guest=False)
        if not cleaned:
            raise ValueError("display_name is required")
        return cleaned


class CommentPayload(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str = Field(min_length=1, max_length=64)
    take_index: int = 0
    recording_ms: int = 0
    pressed_wall_ms: int | None = None
    body: str = Field(min_length=1, max_length=COMMENT_BODY_MAX)
    visibility: Literal["everyone", "hosts"] | None = None

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        try:
            return parse_comment_id(value)
        except RecordLiveCommentError as exc:
            raise ValueError(str(exc)) from exc

    @field_validator("body", mode="before")
    @classmethod
    def _body(cls, value: Any) -> str:
        cleaned = str(value or "").strip()
        if not cleaned:
            raise ValueError("body is required")
        if len(cleaned) > COMMENT_BODY_MAX:
            raise ValueError(f"body exceeds {COMMENT_BODY_MAX} characters")
        return cleaned

    @field_validator("pressed_wall_ms", "take_index", "recording_ms", mode="before")
    @classmethod
    def _nonneg(cls, value: Any) -> Any:
        if value is None:
            return value
        parsed = int(value)
        if parsed < 0:
            raise ValueError("must be >= 0")
        return parsed


_PAYLOAD_MODELS: dict[str, type[BaseModel]] = {
    "Join": JoinPayload,
    "Consent": ConsentPayload,
    "SetMuted": SetMutedPayload,
    "HeadphonesAck": HeadphonesAckPayload,
    "StorageBlocked": StorageBlockedPayload,
    "SetTarget": SetTargetPayload,
    "Start": StartPayload,
    "PreRoll": PreRollPayload,
    "SetPreRoll": SetPreRollPayload,
    "SetGuestsSeeNotes": SetGuestsSeeNotesPayload,
    "RemoveParticipant": RemoveParticipantPayload,
    "UpdateName": UpdateNamePayload,
    "Comment": CommentPayload,
    "SegmentReport": SegmentReportPayload,
    "VideoReport": VideoReportPayload,
}


def validate_record_payload(command_type: str, payload: dict[str, Any]) -> Mapping[str, Any]:
    if command_type not in COMMAND_TYPES:
        raise CodedValueError("unknown record command type", code="invalid_record_request")
    model = _PAYLOAD_MODELS.get(command_type)
    if model is None:
        return {}
    if command_type == "SetTarget":
        raw_target = (payload or {}).get("target")
        if isinstance(raw_target, str) and raw_target.strip() in ("end", "start"):
            raw_target = raw_target.strip()
        elif not isinstance(raw_target, dict):
            raise CodedValueError(
                'target: pass "end", "start", or an object such as {"kind": "insert", ...} '
                'or {"kind": "replace", ...}',
                code="invalid_record_request",
            )
        return {"target": parse_session_target(raw_target).model_dump()}
    try:
        return model.model_validate(payload or {}).model_dump()
    except ValidationError as exc:
        raise CodedValueError("invalid record payload", code="invalid_record_request") from exc


@dataclass
class RecordCommand:
    type: RecordCommandType
    payload: dict[str, Any]
    client_id: str
    role: RecordRole
    participant_id: str | None
    client_seq: int | None
    command_id: str = field(default_factory=lambda: uuid4().hex)

    @classmethod
    def parse(
        cls,
        *,
        command_type: str,
        payload: dict[str, Any] | None,
        client_id: str,
        role: RecordRole,
        participant_id: str | None,
        client_seq: int | None,
        command_id: str | None = None,
    ) -> RecordCommand:
        if not _is_record_command_type(command_type):
            raise CodedValueError("unknown record command type", code="invalid_record_request")
        payload = dict(payload or {})
        if command_type == "Join" and role != "host" and payload.get("display_name") is None:
            # No name chosen yet: join under a stand-in that a returning person's name outranks.
            payload |= {"display_name": _STAND_IN.get(role, "Guest"), "placeholder": True}
        cleaned = dict(validate_record_payload(command_type, payload))
        if command_type in {"Join", "UpdateName"} and role != "host":
            renamed = sanitize_display_name(cleaned.get("display_name"), guest=True)
            if not renamed:
                raise CodedValueError("display_name is required", code="invalid_record_request")
            cleaned["display_name"] = renamed
        pid = participant_id
        if command_type == "Join":
            pid = pid or cleaned.get("participant_id")
        return cls(
            type=command_type,
            payload=cleaned,
            client_id=client_id,
            role=role,
            participant_id=pid,
            client_seq=client_seq,
            command_id=command_id or uuid4().hex,
        )


def authorize_record_command(
    *,
    role: RecordRole,
    capabilities: list[str],
    command_type: str,
) -> None:
    if command_type not in COMMAND_TYPES:
        raise CodedValueError("unknown record command type", code="invalid_record_request")
    if command_type in HOST_ONLY and role != "host":
        raise RecordAuthzError("host only")
    if command_type in HOST_OR_PRODUCER_COMMENT and not (
        role == "host" or (role == "producer" and CAP_COMMENT in capabilities)
    ):
        raise RecordAuthzError("host or producer comment capability required")
    if (
        role != "host"
        and CAP_RECOVER in capabilities
        and CAP_JOIN not in capabilities
        and CAP_MONITOR not in capabilities
    ):
        raise RecordAuthzError("live room capability required")
    if command_type in REQUIRES_JOIN_CAP and role != "host" and CAP_JOIN not in capabilities:
        raise RecordAuthzError("join capability required")
    if command_type in REQUIRES_VIDEO_CAP and role != "host" and CAP_VIDEO not in capabilities:
        raise RecordAuthzError("video capability required")
    if command_type in REQUIRES_COMMENT_CAP and role != "host" and CAP_COMMENT not in capabilities:
        raise RecordAuthzError("comment capability required")

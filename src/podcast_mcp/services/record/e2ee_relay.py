"""Key messages for the live room's end-to-end encryption on the record hub (#6557).

A person's ``hello`` (their exchange key and its proof with the link secret) goes to
the host alone; the host's ``key`` (the room key sealed for one person) goes to that
person alone. A person whose page can't hear the room says ``cant`` to the host alone,
with why (its browser can't encrypt, its link has no keys, or its browser refused to
encrypt a track once in the room), so the host can tell them what to do. Like
``Signal``, these are never persisted. The server only checks their shape and who
may send which: it can't read a sealed key, and the host checks every proof and the
person checks every signature (``docs/record-sfu.md``, "Privacy").
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Annotated, Any, Final, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError

from podcast_mcp.services.collaboration import CAP_MONITOR
from podcast_mcp.services.record.commands import RecordAuthzError
from podcast_mcp.services.record.signal import fanout_record_signal
from podcast_mcp.services.record.signal_results import RecordSignalEcho
from podcast_mcp.services.record.state import HOST_PARTICIPANT_ID, RecordRole
from podcast_mcp.services.session_sync import get_hub
from podcast_mcp.util.coded_error import CodedValueError

E2EE_COMMAND: Final = "E2ee"
E2EE_EVENT = "E2ee"
#: The longest of a seal's other base64url fields (a P-256 point is 87).
E2EE_FIELD_MAX_CHARS = 400
_MAX_EPOCH = 2**32 - 1
#: A person's exchange key: a P-256 point (65 bytes), a dot, an ML-KEM-768 public key (1184 bytes).
_EXCHANGE_KEY = r"^[A-Za-z0-9_-]{87}\.[A-Za-z0-9_-]{1579}$"
#: The ML-KEM-768 ciphertext (1088 bytes) a seal carries.
_KEM_CIPHERTEXT = r"^[A-Za-z0-9_-]{1451}$"

B64u = Annotated[
    str,
    StringConstraints(min_length=1, max_length=E2EE_FIELD_MAX_CHARS, pattern=r"^[A-Za-z0-9_-]+$"),
]
ExchangeKey = Annotated[str, StringConstraints(pattern=_EXCHANGE_KEY)]
KemCiphertext = Annotated[str, StringConstraints(pattern=_KEM_CIPHERTEXT)]


class E2eeHello(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["hello"]
    public_key: ExchangeKey
    proof: B64u


#: Why a page can't hear an encrypted room: its browser can't encrypt, its link has no
#: keys, or its browser refused to encrypt a track once in the room.
CantReason = Literal["unsupported", "no-link-keys", "encrypt-failed"]


class E2eeCant(BaseModel):
    """A person's page can't hear the room, and why (#6557).

    Nothing checks it but its shape: the relay (or anyone who can send as that person)
    could forge one, and all it does is make the host show a warning naming them. It
    unlocks nothing and hides no hello.
    """

    model_config = ConfigDict(extra="forbid")
    kind: Literal["cant"]
    reason: CantReason


class E2eeWrapped(BaseModel):
    model_config = ConfigDict(extra="forbid")
    epoch: int = Field(ge=0, le=_MAX_EPOCH, strict=True)
    keyId: int = Field(ge=0, le=255, strict=True)
    ephemeral: B64u
    kem: KemCiphertext
    iv: B64u
    sealed: B64u
    host: B64u
    signature: B64u


class E2eeKey(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["key"]
    to: str = Field(min_length=1, max_length=64)
    wrapped: E2eeWrapped


def _parse(payload: dict[str, Any]) -> E2eeHello | E2eeCant | E2eeKey:
    try:
        if payload.get("kind") == "hello":
            return E2eeHello.model_validate(payload)
        if payload.get("kind") == "cant":
            return E2eeCant.model_validate(payload)
        return E2eeKey.model_validate(payload)
    except ValidationError as exc:
        raise CodedValueError("invalid e2ee payload", code="invalid_record_request") from exc


def fanout_record_e2ee(
    hub_key: str,
    *,
    from_id: str,
    payload: dict[str, Any],
    role: RecordRole,
    capabilities: list[str] | None = None,
    roster_ids: set[str] | None = None,
) -> RecordSignalEcho:
    """Check one key message and send it to its one recipient; returns the sender's echo."""
    if not from_id:
        raise CodedValueError("join_first", code="invalid_record_request")
    message = _parse(payload or {})
    if isinstance(message, E2eeHello | E2eeCant):
        # Anyone who hears the room says hello to the host, or that they can't hear it;
        # the host makes the keys.
        if role == "host":
            raise RecordAuthzError("the host makes the keys")
        if CAP_MONITOR not in list(capabilities or []):
            raise RecordAuthzError("monitor capability required")
        to_id = HOST_PARTICIPANT_ID
        body: dict[str, Any] = (
            {"kind": "hello", "public_key": message.public_key, "proof": message.proof}
            if isinstance(message, E2eeHello)
            else {"kind": "cant", "reason": message.reason}
        )
    else:
        if role != "host":
            raise RecordAuthzError("only the host seals room keys")
        to_id = message.to
        if to_id == from_id:
            raise CodedValueError("e2ee to self", code="invalid_record_request")
        body = {"kind": "key", "wrapped": message.wrapped.model_dump()}
    if roster_ids is not None and to_id not in roster_ids:
        raise CodedValueError("unknown_peer", code="invalid_record_request")
    get_hub().publish(
        hub_key,
        {"plane": "record", "type": E2EE_EVENT, "from": from_id, "to": to_id, **body},
    )
    return {
        "plane": "record",
        "type": "Echo",
        "command_type": E2EE_COMMAND,
        "participant_id": from_id,
    }


#: The relayed record commands, each to its one recipient and never persisted.
RELAYED_FANOUTS: Final[dict[str, Callable[..., RecordSignalEcho]]] = {
    "Signal": fanout_record_signal,
    E2EE_COMMAND: fanout_record_e2ee,
}

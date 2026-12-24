"""Wire shapes of a record room's media server replies (#6557)."""

from collections.abc import Mapping
from typing import Literal, NotRequired

from typing_extensions import TypedDict

LiveOp = Literal["publish", "pull", "answer", "layer", "close", "list"]


class LiveTrackWire(TypedDict):
    """One of this person's tracks on the media server, by its transceiver ``mid``."""

    mid: str
    name: str
    participant_id: NotRequired[str]


class LiveErrorWire(TypedDict):
    code: str
    detail: str


class LiveEcho(TypedDict):
    """The host's answer to one ``Live`` command, sent back to the person who sent it."""

    plane: Literal["record"]
    type: Literal["Echo"]
    command_type: Literal["Live"]
    participant_id: str
    op: NotRequired[LiveOp]
    request_id: NotRequired[str]
    error: NotRequired[LiveErrorWire]
    sdp_type: NotRequired[Literal["offer", "answer"]]
    sdp: NotRequired[str]
    renegotiate: NotRequired[bool]
    tracks: NotRequired[list[LiveTrackWire]]
    published: NotRequired[Mapping[str, Mapping[str, int]]]


class LiveTracksEvent(TypedDict):
    """Fanned out to the room when someone's published tracks change, so others pull them."""

    plane: Literal["record"]
    type: Literal["LiveTracks"]
    participant_id: str
    tracks: Mapping[str, int]

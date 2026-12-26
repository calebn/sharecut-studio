from typing import Literal, NotRequired

from typing_extensions import TypedDict


class RecordSignalDescriptionWire(TypedDict):
    type: Literal["offer", "answer", "pranswer", "rollback"]
    sdp: str


class RecordSignalCandidateWire(TypedDict):
    candidate: str
    sdpMid: NotRequired[str]
    sdpMLineIndex: NotRequired[int]
    usernameFragment: NotRequired[str]


class RecordSignalWire(TypedDict):
    to: str
    purpose: NotRequired[Literal["video"]]
    connection_id: NotRequired[str]
    connected_wall_ms: NotRequired[int]
    description: NotRequired[RecordSignalDescriptionWire]
    candidate: NotRequired[RecordSignalCandidateWire]


class RecordSignalEcho(TypedDict):
    plane: Literal["record"]
    type: Literal["Echo"]
    command_type: Literal["Signal", "E2ee"]
    participant_id: str

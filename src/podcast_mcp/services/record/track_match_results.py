from typing import Literal

from typing_extensions import TypedDict

MatchStatus = Literal["matched", "new", "ambiguous"]


class TrackCandidateWire(TypedDict):
    track_id: str
    label: str


class TrackMatchWire(TypedDict):
    participant_id: str
    display_name: str
    role: str
    status: MatchStatus
    track_id: str
    track_label: str
    reason: str
    message: str
    candidates: list[TrackCandidateWire]

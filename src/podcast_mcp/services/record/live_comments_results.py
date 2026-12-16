from typing import Literal

from typing_extensions import TypedDict


class LiveCommentRow(TypedDict):
    session_id: str
    comment_id: str
    take_index: int
    recording_ms: int
    pressed_wall_ms: int
    author: str
    body: str
    created_ns: int
    landed_ns: int | None
    visibility: Literal["everyone", "hosts"] | None

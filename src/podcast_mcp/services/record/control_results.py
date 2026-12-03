from typing import Any

from typing_extensions import TypedDict


class RecordTracks(TypedDict):
    participants: list[dict[str, Any]]

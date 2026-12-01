from typing_extensions import TypedDict


class RecentChip(TypedDict):
    text: str
    state: str


class RecentCardBase(TypedDict):
    path: str
    name: str
    opened_at: str
    duration_sec: float | None
    edited_at: str | None
    peaks: list[float]


class RecentCard(RecentCardBase):
    stage: str
    chip: RecentChip
    folder_missing: bool

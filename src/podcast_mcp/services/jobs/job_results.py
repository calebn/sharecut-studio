from typing_extensions import TypedDict


class GuestJob(TypedDict):
    id: str
    status: str
    current: int | None
    total: int | None
    message: str | None
    error: str | None


class GuestJobsStatus(TypedDict):
    running: bool
    job: GuestJob | None
    jobs: list[GuestJob]

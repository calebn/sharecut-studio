from typing import Any

from typing_extensions import TypedDict


class JobsStatus(TypedDict):
    running: bool
    job: dict[str, Any] | None
    jobs: list[dict[str, Any]]
    running_count: int

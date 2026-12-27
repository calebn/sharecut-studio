"""The step of History that the times in a command were read at."""

from __future__ import annotations

from typing import Annotated

from pydantic import BaseModel, Field

TimesHead = Annotated[
    Annotated[str, Field(min_length=1)] | None,
    Field(
        description="The history head (history.head_id) of the show that the times were read from. "
        "Each edit made since moves them as it would move what is there: times_cut when all of "
        "that part was cut, times_unknown when History no longer knows that step. Without it the "
        "times are those of the show as it is now."
    ),
]


class TimesReadAt(BaseModel):
    """A command that names times of the show and may arrive after somebody else's edit."""

    times_head_id: TimesHead = None

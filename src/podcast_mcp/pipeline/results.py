"""Transient results reported by completed pipeline steps."""

from collections.abc import Callable
from dataclasses import dataclass

from typing_extensions import TypedDict


class StepReuse(TypedDict):
    reused: int
    recomputed: int


@dataclass(frozen=True)
class StepOutcome:
    summary: str
    reuse: StepReuse | None


StepReuseReporter = Callable[[str, StepReuse], None]

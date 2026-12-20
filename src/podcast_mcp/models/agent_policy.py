from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Literal

from podcast_mcp.util.coded_error import CodedValueError

ProposeForm = Literal["range", "structural", "review_required"]
HoldCondition = Literal["replaces_tighten", "replaces_social_clips"]
ActorClass = Literal["host_person", "host_agent", "guest_viewer", "guest_commenter", "guest_editor"]
AgentReview = Literal["required", "off"]


class Verdict(StrEnum):
    ALLOW = "allow"
    ALLOW_OWN = "allow_own"
    PROPOSE = "propose"
    HOLD = "hold"
    REFUSE = "refuse"


def _needs_reason(kind: str, reason: str) -> None:
    if not reason.strip():
        raise CodedValueError(f"an agent {kind} rule needs a reason", code="command_spec_invalid")


@dataclass(frozen=True)
class Hold:
    pass


@dataclass(frozen=True)
class HoldIf:
    condition: HoldCondition
    reason: str

    def __post_init__(self) -> None:
        _needs_reason("hold-if", self.reason)


@dataclass(frozen=True)
class Propose:
    form: ProposeForm


@dataclass(frozen=True)
class Allow:
    reason: str

    def __post_init__(self) -> None:
        _needs_reason("allow", self.reason)


@dataclass(frozen=True)
class AllowOwn:
    reason: str

    def __post_init__(self) -> None:
        _needs_reason("allow-own", self.reason)


@dataclass(frozen=True)
class Refuse:
    reason: str

    def __post_init__(self) -> None:
        _needs_reason("refuse", self.reason)


AgentRule = Hold | HoldIf | Propose | Allow | AllowOwn | Refuse

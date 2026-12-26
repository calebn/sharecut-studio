"""What one pickup pass did with each envelope."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

from podcast_mcp.engines.guest_inbox import NeedsReviewReason, RefusalKind
from podcast_mcp.engines.guest_inbox_host_port import AttemptRef

WaitingFor = Literal["room_tone_host", "room_tone_first_take"]
DeferredFor = Literal[
    "take_open",
    "unchecked",
    "land_busy",
    "disk_full",
    "listing_damaged",
    "not_staged",
    "object_gone",
    "upload_refused",
    "capability_unreadable",
    "key_unreadable",
    "proof_rejected",
    "past_removal",
]


@dataclass(frozen=True)
class About:
    """Whose recording an envelope is. Set only when proven."""

    session_id: str
    participant_id: str
    take_index: int | None = None
    """None when not known; ``ROOM_TONE_TAKE_INDEX`` for room tone."""


@dataclass(frozen=True)
class SavedToProject:
    pass


@dataclass(frozen=True)
class Waiting:
    why: WaitingFor


@dataclass(frozen=True)
class InReview:
    reason: NeedsReviewReason
    about: About | None = field(default=None, compare=False)
    already_landed: bool = field(default=False, compare=False)
    """The episode already holds this exact audio."""


@dataclass(frozen=True)
class Refused:
    kind: RefusalKind


@dataclass(frozen=True)
class Elsewhere:
    """An envelope for a session this project does not have."""


@dataclass(frozen=True)
class Unmatched:
    """No capability row, and nothing ties it to this project."""


@dataclass(frozen=True)
class Deferred:
    why: DeferredFor


PickupOutcome = SavedToProject | Waiting | InReview | Refused | Elsewhere | Unmatched | Deferred


@dataclass(frozen=True)
class NotSetUp:
    """This computer has no inbox key."""


@dataclass(frozen=True)
class PickupBusy:
    """Another pass is running."""


@dataclass(frozen=True)
class PassDone:
    results: tuple[tuple[AttemptRef, PickupOutcome], ...]


PassResult = NotSetUp | PickupBusy | PassDone

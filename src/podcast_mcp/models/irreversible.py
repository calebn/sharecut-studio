"""What an assistant can lose that Undo does not bring back.

It asks the host before any of these at either ``agent_review`` setting.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum


class Effect(StrEnum):
    REPLACE_FILE = "replace_file"
    ANY_FILE = "any_file"
    FEED = "feed"
    LINKS_PLAY = "links_play"
    REVIEWER_APPROVAL = "reviewer_approval"
    TAKE = "take"
    HELD_AUDIO = "held_audio"
    GUESTS_READ = "guests_read"
    HOST_JOB = "host_job"
    STAGED_SETTINGS = "staged_settings"
    ORIGINALS = "originals"
    SHOW = "show"
    HOST_DECISION = "host_decision"
    LIBRARY = "library"
    NETWORK = "network"
    #: The write records no History step.
    NO_STEP = "no_step"


@dataclass(frozen=True)
class Loss:
    """``loses`` and ``instead`` are the plain words a card or a refusal shows."""

    loses: str
    instead: str


IRREVERSIBLE: Mapping[Effect, Loss] = {
    Effect.REPLACE_FILE: Loss(
        "it replaces a file, and Undo does not bring the old one back",
        "approve it in Studio's Review Queue, or write under a new name",
    ),
    Effect.ANY_FILE: Loss(
        "raw FFmpeg arguments can name, and replace, any file",
        "export with formats that have no extra_args",
    ),
    Effect.FEED: Loss(
        "the feed file gives the episode a permanent ID and number, and Undo does not take "
        "them back",
        "approve it in Studio's Review Queue",
    ),
    Effect.LINKS_PLAY: Loss(
        "it changes what a link already sent plays, and Undo does not reverse it",
        "approve it in Studio's Review Queue, or use Update link in Studio",
    ),
    Effect.REVIEWER_APPROVAL: Loss(
        "it drops a reviewer's approval, which only that reviewer can give again",
        "approve it in Studio's Review Queue",
    ),
    Effect.TAKE: Loss(
        "it deletes a recorded take for good",
        "run `podcast record discard-take` yourself",
    ),
    Effect.HELD_AUDIO: Loss(
        "audio refused from a removed guest can never be added",
        "run `podcast record refuse-removed-audio` yourself",
    ),
    Effect.GUESTS_READ: Loss(
        "guests read the comments at once, and they cannot unread them",
        "turn on Guests see comments under More on Studio's Record stage",
    ),
    Effect.HOST_JOB: Loss(
        "it stops an export you may be waiting for",
        "use Cancel export in Studio",
    ),
    Effect.STAGED_SETTINGS: Loss(
        "it discards the settings staged for the next run",
        "reset them in Studio",
    ),
    Effect.ORIGINALS: Loss(
        "it can delete recordings or move where they are kept",
        "run the storage command yourself",
    ),
    Effect.SHOW: Loss(
        "show settings are shared by every episode and are outside History",
        "change them yourself",
    ),
    Effect.HOST_DECISION: Loss(
        "deciding it is yours, and Undo does not reverse it",
        "decide it yourself",
    ),
    Effect.LIBRARY: Loss(
        "it changes saved items or credentials that have no History",
        "run it yourself",
    ),
    Effect.NETWORK: Loss(
        "it opens this computer to other machines",
        "start it yourself",
    ),
    Effect.NO_STEP: Loss(
        "it writes no History step, so Undo does not reverse it",
        "approve it in Studio's Review Queue, or run it yourself",
    ),
}

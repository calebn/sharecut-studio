"""What an assistant can lose that Undo does not bring back.

It asks the host before any of these at either ``agent_review`` setting.
"""

from __future__ import annotations

from collections.abc import Mapping
from enum import StrEnum


class Effect(StrEnum):
    REPLACE_FILE = "replace_file"
    ANY_FILE = "any_file"
    FEED = "feed"
    LINKS_PLAY = "links_play"
    REVIEWER_APPROVAL = "reviewer_approval"
    TAKE = "take"
    HELD_AUDIO = "held_audio"
    HELD_VIDEO = "held_video"
    GUESTS_READ = "guests_read"
    HOST_JOB = "host_job"
    STAGED_SETTINGS = "staged_settings"
    ORIGINALS = "originals"
    SHOW = "show"
    HOST_DECISION = "host_decision"
    LIBRARY = "library"
    LINK_TOKENS = "link_tokens"
    #: The write records no History step.
    NO_STEP = "no_step"


IRREVERSIBLE: Mapping[Effect, str] = {
    Effect.REPLACE_FILE: "it replaces a file, and Undo does not bring the old one back",
    Effect.ANY_FILE: "raw FFmpeg arguments can name, and replace, any file",
    Effect.FEED: (
        "the feed file gives the episode a permanent ID and number, and Undo does not take "
        "them back"
    ),
    Effect.LINKS_PLAY: "it changes what a link already sent plays, and Undo does not reverse it",
    Effect.REVIEWER_APPROVAL: (
        "it drops a reviewer's approval, which only that reviewer can give again"
    ),
    Effect.TAKE: "it deletes a recorded take for good",
    Effect.HELD_AUDIO: "audio refused from a removed guest can never be added",
    Effect.HELD_VIDEO: "it deletes camera video that may be the only copy",
    Effect.GUESTS_READ: "guests read the comments at once, and they cannot unread them",
    Effect.HOST_JOB: "it stops an export you may be waiting for",
    Effect.STAGED_SETTINGS: "it discards the settings staged for the next run",
    Effect.ORIGINALS: "it can delete recordings or move where they are kept",
    Effect.SHOW: "show settings are shared by every episode and are outside History",
    Effect.HOST_DECISION: "deciding it is yours, and Undo does not reverse it",
    Effect.LIBRARY: "it changes saved items or credentials that have no History",
    Effect.LINK_TOKENS: "it copies the private links you gave people",
    Effect.NO_STEP: "it writes no History step, so Undo does not reverse it",
}

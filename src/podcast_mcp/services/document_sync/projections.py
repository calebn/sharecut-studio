"""Map document command types onto closed ProjectView projections."""

from __future__ import annotations

from podcast_mcp.services.document_sync.projection_types import ViewProjection
from podcast_mcp.services.document_sync.registry import commands_in_family
from podcast_mcp.services.document_sync.registry_video import VIDEO_COMMAND_SPECS

PROGRAM_COMMANDS: frozenset[str] = frozenset(VIDEO_COMMAND_SPECS)

COMMENT_COMMANDS: frozenset[str] = commands_in_family("comments")

TRACK_SLICE_COMMANDS: frozenset[str] = frozenset({"ReorderTrack"})

TRANSCRIPT_AUDIO_COMMANDS: frozenset[str] = frozenset(
    {
        "ApplyTranscriptCleanup",
        "PrecorrectTranscript",
        "ApplyWordList",
        "CorrectTranscriptPhrase",
        "ReplaceTranscriptMatches",
        "SetTranscriptWordAutomatic",
        "SetTranscriptWordSuppressed",
        "SetTranscriptWordsIgnored",
        "SetTranscriptWordTiming",
        "LabelSpeakerWindow",
        "ApplySpeakerPlan",
        "MoveLaneSpan",
    }
)
TRANSCRIPT_WORD_COMMANDS: frozenset[str] = (
    commands_in_family("transcript") - TRANSCRIPT_AUDIO_COMMANDS
)

CLIP_SLICE_COMMANDS: frozenset[str] = frozenset(
    {
        "RestoreClipBleed",
        "SetClipFade",
        "SetClipsFade",
        "SetClipGain",
        "SetClipsGain",
        "SetClipAutoReduction",
        "SetJoinFadeLimit",
        "SetJoinMode",
        "SetClipJoin",
        "ApplyFadeRecommendations",
        "ApplyFadeRecommendationList",
        "FadeJoins",
        "CrossfadeJoins",
    }
)

FX_SLICE_COMMANDS: frozenset[str] = frozenset(
    {"SetEffectBypass", "AddEffect", "ChangeEffect", "RemoveEffect"}
)

ENVELOPE_SLICE_COMMANDS: frozenset[str] = frozenset({"SetEnvelope", "ApplyDucking"})

MIX_SLICE_COMMANDS: frozenset[str] = frozenset(
    {
        "SetTrackFader",
        "SetTrackMute",
        "ExtractRoomToneBed",
        "ClearExtractedRoomToneBed",
        "ReplaceRoomToneBed",
    }
)


def host_projection(projection: ViewProjection) -> ViewProjection:
    """The projection a host's delta covers for a command of *projection*.

    A word change can move sections that the transcript projections leave out, and rebuilding
    the transcript already costs about what the whole view does. A ``FULL`` request whose
    words did not change diffs the same ``SHELL`` view (with held words) instead of rebuilding
    every word from scratch.
    """
    if projection in (ViewProjection.FULL, ViewProjection.DETAIL, ViewProjection.TRANSCRIPT_AUDIO):
        return ViewProjection.SHELL
    return projection


def projection_for_command(command_type: str) -> ViewProjection:
    """Return the Applied snapshot projection for a document command type.

    ``FULL`` is for an explicit hydrate (``GET ?phase=full``) and for an undo, redo or restore
    that changed words, which the submit decides.
    """
    if command_type in PROGRAM_COMMANDS:
        return ViewProjection.PROGRAM
    if command_type in COMMENT_COMMANDS:
        return ViewProjection.COMMENTS
    if command_type in TRACK_SLICE_COMMANDS:
        return ViewProjection.TRACKS
    if command_type in TRANSCRIPT_AUDIO_COMMANDS:
        return ViewProjection.TRANSCRIPT_AUDIO
    if command_type in TRANSCRIPT_WORD_COMMANDS:
        return ViewProjection.DETAIL
    if command_type in CLIP_SLICE_COMMANDS:
        return ViewProjection.CLIPS
    if command_type in FX_SLICE_COMMANDS:
        return ViewProjection.FX
    if command_type in ENVELOPE_SLICE_COMMANDS:
        return ViewProjection.ENVELOPES
    if command_type in MIX_SLICE_COMMANDS:
        return ViewProjection.MIX
    return ViewProjection.SHELL

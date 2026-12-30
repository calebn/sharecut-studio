"""Whether a command that waits for the host can be done at all.

An assistant that names a phrase nobody says, or a track that isn't there, hears so at once and
can ask for the right one. The host would only find it at the click on Approve.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from podcast_mcp.edits.comments import get_comment
from podcast_mcp.edits.part_times import (
    check_gap_time,
    check_starts_in_the_show,
    part_of_the_show,
)
from podcast_mcp.edits.timeline_ops import phrase_on_timeline
from podcast_mcp.edits.transcript_correct import require_word_text, require_words
from podcast_mcp.engines.track_ids import slug_track_id
from podcast_mcp.models import CommandProposal, EpisodeProject
from podcast_mcp.project.history.held_words import PHRASES
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.tracks import unknown_track

#: Approving one of these first can put other words, or other clips, in the show.
_NEW_MEDIA = frozenset(
    {
        "AddTrack",
        "ApplySpeakerPlan",
        "ImportMediaBatch",
        "RestoreAppliedEdit",
        "RunPipeline",
        "SelectSessionTake",
        "SetTrackMedia",
        "SplitSpeakers",
    }
)
_NEW_TEXT = _NEW_MEDIA | {
    "ApplyTranscriptCleanup",
    "ApplyWordList",
    "CorrectTranscriptPhrase",
    "CorrectTranscriptWord",
    "LabelSpeakerWindow",
    "PrecorrectTranscript",
    "ReplaceTranscriptMatches",
    "VerifyTranscript",
}
_NEW_CLIPS = _NEW_MEDIA | {"DuplicateSegment", "InsertSegment", "PasteSegment", "UpdateSegment"}
#: The one word, the run of words and the lists of either that a command names.
_WORD_COMMANDS = {
    "ApplyTranscriptCleanup": ("words", "phrases"),
    "CorrectTranscriptPhrase": (),
    "CorrectTranscriptWord": (),
    "SetTranscriptWordAutomatic": (),
    "SetTranscriptWordSuppressed": (),
    "SetTranscriptWordsIgnored": (),
    "VerifyTranscript": ("corrections",),
}
_CLIP_COMMANDS = {
    "DeleteClip": None,
    "MoveClips": "clips",
    "RollClipJoin": None,
    "SetClipAutoReduction": None,
    "SetClipFade": None,
    "SetClipGain": None,
    "SetClipJoin": None,
    "SetClipsFade": "fades",
    "SetClipsGain": "gains",
    "SetJoinMode": None,
    "TrimClipEdge": None,
    "UpdateSegment": None,
}
_CLIP_NAMES = ("clip_id", "left_clip_id", "right_clip_id")


def _waiting(project: EpisodeProject) -> list[CommandProposal]:
    asked = (e.command_proposal for e in project.edit_decisions if not e.applied)
    return [held for held in asked if held is not None]


def _coming_tracks(project: EpisodeProject) -> set[str]:
    """Ids of the tracks that a waiting suggestion adds."""
    return {
        slug_track_id(str(held.payload["track_id"]))
        for held in _waiting(project)
        if held.command_type == "AddTrack" and held.payload.get("track_id")
    }


def _word_span(row: Mapping[str, Any]) -> tuple[int, int]:
    if "word_index" in row:
        return row["word_index"], row["word_index"]
    return row["start_word_index"], row["end_word_index"]


def _names_words_that_are_there(
    project: EpisodeProject, kind: str, payload: Mapping[str, Any], waiting: set[str]
) -> None:
    """An index means the transcript of now, but its text may be what a waiting fix writes."""
    lists = _WORD_COMMANDS[kind]
    rows = [row for name in lists for row in payload.get(name) or ()] if lists else [payload]
    spans = [_word_span(row) for row in rows]
    track_id, source_id = str(payload["track_id"]), payload.get("source_id")
    if not waiting & _NEW_TEXT and not lists:
        require_word_text(project, track_id, *spans[0], payload.get("expected_text"), source_id)
    if not waiting & _NEW_MEDIA:
        require_words(project, track_id, spans, source_id)


def _names_clips_that_are_there(
    project: EpisodeProject, kind: str, payload: Mapping[str, Any]
) -> None:
    rows = payload[name] if (name := _CLIP_COMMANDS[kind]) else [payload]
    there = {clip.id for clip in project.clips}
    for row in rows:
        for key in _CLIP_NAMES:
            if row.get(key) is not None and row[key] not in there:
                raise CodedValueError(f"unknown {key}: {row[key]!r}", code="clip_not_found")
        if missing := [clip_id for clip_id in row.get("clip_ids") or () if clip_id not in there]:
            raise CodedValueError(
                f"unknown clip_ids: {', '.join(map(repr, missing))}", code="clip_not_found"
            )


def _overlay_starts_in_the_show(project: EpisodeProject, payload: Mapping[str, Any]) -> None:
    start, end = payload["start"], payload.get("end")
    overlays = project.timeline.program.overlays
    row = next((o for o in overlays if o.id == payload.get("overlay_id")), None)
    if row is not None:
        if start == row.start:
            return
        end = start + row.end - row.start if end is None else end
    if project.clips and end is not None:
        check_starts_in_the_show(project, start, end)


def require_possible(project: EpisodeProject, kind: str, payload: Mapping[str, Any]) -> None:
    for query, at in PHRASES.get(kind, ()):
        label = query.removesuffix("_query").replace("query", "transcript")
        phrase_on_timeline(project, payload[query], label=label, at=payload.get(at))
    if kind != "AddTrack":
        asked = [payload.get("track_id"), *(payload.get("track_ids") or ())]
        named = {str(track_id) for track_id in asked if track_id is not None}
        for track_id in sorted(named - {t.id for t in project.tracks} - _coming_tracks(project)):
            raise unknown_track(track_id, project)
    waiting = {held.command_type for held in _waiting(project)}
    if kind in _WORD_COMMANDS:
        _names_words_that_are_there(project, kind, payload, waiting)
    elif kind in _CLIP_COMMANDS and not waiting & _NEW_CLIPS:
        _names_clips_that_are_there(project, kind, payload)
    elif kind in ("ResolveComment", "SetActionDone"):
        get_comment(project, payload["comment_id"])
    if kind == "CutRange":
        check_starts_in_the_show(project, payload["start"], payload["end"])
    elif kind in ("DuplicateSegment", "MoveSegment"):
        part_of_the_show(
            project, payload["source_start"], payload["source_end"], payload["insert_at"]
        )
    elif kind.endswith("Overlay") and payload.get("start") is not None:
        _overlay_starts_in_the_show(project, payload)
    elif kind == "InsertGap":
        check_gap_time(project, payload["at_time"])

"""What a held command would write over or take away, compared with what was there when it was
suggested.

The person may have written their own text since, or put audio on a track that was empty. An
approval must not undo that without a word, so such a command stays pending.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from functools import cache
from itertools import pairwise
from types import MappingProxyType
from typing import Any

from podcast_mcp.engines.main_play import is_room_tone
from podcast_mcp.models import CommandProposal, EpisodeProject
from podcast_mcp.models.actor import agent_slug_of
from podcast_mcp.project.history.episode_at import Past
from podcast_mcp.project.history.held_words import HELD_CHANGED
from podcast_mcp.util.coded_error import CodedValueError

Payload = Mapping[str, Any]
#: What a person can lose, each piece on its own, so that a change of one hides no other.
Pieces = dict[Any, Any]


def _row(rows: Iterable[Any], row_id: str) -> Any:
    return next((row for row in rows if row.id == row_id), None)


def _named(row: object, payload: Payload, fields: Mapping[str, str]) -> Pieces:
    """The *fields* of *row* that *payload* sets. One that is left out, or None, stays."""
    set_in = [field for name, field in fields.items() if payload.get(name) is not None]
    return {field: getattr(row, field, None) for field in set_in}


def _listing(project: EpisodeProject, payload: Payload) -> Pieces:
    """The person's own answer, which can be a No."""
    pin = project.feed.pins.get(payload["key"])
    return {} if pin is None else {"value": (pin.value,)}


def _track_names(project: EpisodeProject, payload: Payload) -> Pieces:
    row = _row(project.tracks, payload["track_id"])
    return _named(row, payload, {"label": "label", "speaker": "speaker"})


def _audio(project: EpisodeProject, payload: Payload) -> Pieces:
    """The recordings of a track: its own file, and those that its clips play."""
    track = _row(project.tracks, payload["track_id"])
    if track is None:
        return {}
    clips = [c for c in project.clips if c.track_id == track.id and not is_room_tone(project, c)]
    own = [track.media.path] if track.media is not None else []
    return {played: played for played in [*own, *(clip.source_id for clip in clips)]}


def _clip_title(project: EpisodeProject, payload: Payload) -> Pieces:
    row = _row(project.social_clip_candidates, payload["id"])
    return _named(row, payload, {"title": "title_suggestion"})


def _social_clips(project: EpisodeProject, payload: Payload) -> Pieces:
    ids = payload.get("ids") or [payload.get("id")]
    clips = [clip for clip in project.social_clip_candidates if clip.id in ids]
    return {(c.id, name): getattr(c, name) for c in clips for name in _CLIP_FIELDS}


_CLIP_FIELDS = ("title_suggestion", "approved")


def _overlay_text(project: EpisodeProject, payload: Payload) -> Pieces:
    row = _row(project.timeline.program.overlays, payload["overlay_id"])
    return _named(row, payload, {"name": "name", "subtitle": "subtitle"})


def _overlay(project: EpisodeProject, payload: Payload) -> Pieces:
    row = _row(project.timeline.program.overlays, payload["overlay_id"])
    return {name: getattr(row, name, None) for name in ("ref", "name", "subtitle")}


def _session_name(project: EpisodeProject, payload: Payload) -> Pieces:
    row = _row(project.editorial.record_sessions, payload["session_id"])
    return {"name": getattr(row, "name", None)}


#: What each command writes over or takes away.
_REPLACES: Mapping[str, Callable[[EpisodeProject, Payload], Pieces]] = MappingProxyType(
    {
        "ClearFeedField": _listing,
        "DeleteSocialClip": _social_clips,
        "RejectSocialClips": _social_clips,
        "RemoveOverlay": _overlay,
        "RemoveTrack": _audio,
        "RenameProject": lambda project, _payload: {"name": project.meta.name},
        "SetFeedField": _listing,
        "SetRecordSessionName": _session_name,
        "SetTrackMedia": _audio,
        "SetTrackMeta": _track_names,
        "UpdateOverlay": _overlay_text,
        "UpdateSocialClipDetails": _clip_title,
    }
)


def require_nothing_newer(past: Past, held: CommandProposal, payload: Payload) -> None:
    """Raise when approving *held* would lose what was written or added after it was suggested.

    What an assistant wrote since may give way: approving two of its suggestions for one text
    means the later one.
    """
    replaces = _REPLACES.get(held.command_type)
    if replaces is None:
        return
    now = {piece: value for piece, value in replaces(past.project, payload).items() if value}
    if not now:
        return

    @cache
    def at(step_id: str) -> Pieces | None:
        project = past.saved(step_id)
        return None if project is None else replaces(project, payload)

    then = at(held.base_head_id)
    newer = _changed(now, then or {})
    if newer and (then is None or not _by_an_assistant(past, held, at, newer)):
        raise CodedValueError(
            "This was changed after the suggestion was made, and approving it would lose the "
            "newer version. Reject it, or ask again.",
            code=HELD_CHANGED,
        )


def _changed(now: Pieces, then: Pieces) -> Pieces:
    return {piece: value for piece, value in now.items() if then.get(piece) != value}


def _by_an_assistant(
    past: Past, held: CommandProposal, at: Callable[[str], Pieces | None], newer: Pieces
) -> bool:
    """Whether an assistant's step gave each of the *newer* pieces what it holds now."""
    history = past.project.history
    steps = history.entries[: history.cursor + 1]
    for before, step in reversed(list(pairwise(steps))):
        if step.id == held.base_head_id or not newer:
            break
        if agent_slug_of(step.author) is None:
            continue
        after, earlier = at(step.id), at(before.id)
        if after is None or earlier is None or _changed(newer, after):
            return False
        newer = {piece: value for piece, value in newer.items() if earlier.get(piece) == value}
    return not newer

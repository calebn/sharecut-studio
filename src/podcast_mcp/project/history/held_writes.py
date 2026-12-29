"""What a held command would write over or take away, compared with what was there when it was
suggested.

The person may have written their own text since, picked another camera, or put audio on a track
that was empty. An approval must not undo that without a word, so such a command stays pending.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from functools import cache
from itertools import pairwise
from types import MappingProxyType
from typing import Any

from podcast_mcp.edits.timeline_moves import span_after
from podcast_mcp.engines.lane_words import lane_transcript
from podcast_mcp.engines.main_play import is_room_tone
from podcast_mcp.models import CommandProposal, EpisodeProject
from podcast_mcp.models.actor import agent_slug_of
from podcast_mcp.project.history.episode_at import Past
from podcast_mcp.project.history.held_words import newer_here
from podcast_mcp.project.history.moves import moves_between
from podcast_mcp.project.history.program_times import SHORTEST, pin_spans
from podcast_mcp.util.coded_error import CodedValueError

Payload = Mapping[str, Any]
#: Where the times of a payload are in the show now, put in here for `_pins`.
_STRETCHES = "stretches"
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


def _split_names(project: EpisodeProject, payload: Payload) -> Pieces:
    """The split gives the track the name of its first voice."""
    row = _row(project.tracks, payload["track_id"])
    return {name: getattr(row, name, None) for name in ("label", "speaker")}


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


def _overlay_look(project: EpisodeProject, payload: Payload) -> Pieces:
    row = _row(project.timeline.program.overlays, payload["overlay_id"])
    framed = payload.get("framing") is not None or payload.get("whole") is not None
    crops = _crops(row) if framed else {}
    return crops | _named(row, payload, {"name": "name", "subtitle": "subtitle"})


def _overlay(project: EpisodeProject, payload: Payload) -> Pieces:
    row = _row(project.timeline.program.overlays, payload["overlay_id"])
    return _crops(row) | {name: getattr(row, name, None) for name in ("ref", "name", "subtitle")}


def _crops(row: object) -> Pieces:
    """Every crop of *row*, by the aspect it is for."""
    return {("crop", aspect): box for aspect, box in (getattr(row, "framing", None) or {}).items()}


def _crop(row: object, payload: Payload) -> Pieces:
    """The crop of *row* that *payload* sets or clears."""
    box = payload.get("framing")
    piece = ("crop", box["aspect"] if box else payload.get("clear"))
    return {piece: _crops(row).get(piece)}


def _camera_crop(project: EpisodeProject, payload: Payload) -> Pieces:
    return _crop(_row(project.timeline.cameras, payload["camera_id"]), payload)


def _shot_crop(project: EpisodeProject, payload: Payload) -> Pieces:
    return _crop(_row(project.timeline.program.shots, payload["shot_id"]), payload)


def _pins(project: EpisodeProject, payload: Payload) -> Pieces:
    """The pinned shots that *payload* names, or that its stretches touch; all of them with neither."""
    ids = payload.get("shot_ids") or [payload.get("shot_id")]
    stretches = payload.get(_STRETCHES)
    return {
        shot.id: (shot.cam, tuple(shot.also), dict(shot.framing or {}))
        for shot in project.timeline.program.shots
        if shot.source == "pinned"
        and (ids == [None] or shot.id in ids)
        and (stretches is None or any(a < shot.end and shot.start < b for a, b in stretches))
    }


def _settings(row: object, payload: Payload, *fields: str) -> Pieces:
    """Those of *fields* that *payload* sets, or all when it clears them. Off is a choice too."""
    names = [name for name in fields if payload.get("clear") or payload.get(name) is not None]
    return {name: (getattr(row, name),) for name in names}


def _rates(project: EpisodeProject, payload: Payload) -> Pieces:
    named = {output["aspect"] for output in payload.get("outputs") or ()}
    return {
        output.aspect: (output.fps_num, output.fps_den)
        for output in project.timeline.program.outputs
        if payload.get("clear") or output.aspect in named
    }


_DIRECTOR = ("min_shot_sec", "max_shot_sec", "interjection_sec", "lead_in_sec", "recut_window_sec")


def _session_name(project: EpisodeProject, payload: Payload) -> Pieces:
    row = _row(project.editorial.record_sessions, payload["session_id"])
    return {"name": getattr(row, "name", None)}


#: What each command writes over or takes away.
_REPLACES: Mapping[str, Callable[[EpisodeProject, Payload], Pieces]] = MappingProxyType(
    {
        "ClearFeedField": _listing,
        "DeleteSocialClip": _social_clips,
        "PinShot": _pins,
        "RejectSocialClips": _social_clips,
        "RemoveOverlay": _overlay,
        "RemoveTrack": _audio,
        "RenameProject": lambda project, _payload: {"name": project.meta.name},
        "SetCameraFraming": _camera_crop,
        "SetCaptions": lambda project, payload: _settings(
            project.timeline.program.captions, payload, "enabled", "style_id", "max_lines"
        ),
        "SetDirectorParams": lambda project, payload: _settings(
            project.timeline.program.director, payload, *_DIRECTOR
        ),
        "SetFeedField": _listing,
        "SetOutputs": _rates,
        "SetRecordSessionName": _session_name,
        "SetShotAngle": _pins,
        "SetShotFraming": _shot_crop,
        "SetTrackMedia": _audio,
        "SetTrackMeta": _track_names,
        "SetVideoColors": lambda project, payload: _settings(
            project.timeline.program.colors, payload, "text", "box", "highlight"
        ),
        "SetVideoFont": lambda project, payload: _settings(
            project.timeline.program, payload, "font"
        ),
        "SplitSpeakers": _split_names,
        "UnpinShots": _pins,
        "UpdateOverlay": _overlay_look,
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
    # A cut since moved the pins, so what was there then is told by the shots, not the times.
    here = {**payload, _STRETCHES: _stretches_now(past.project, held)}
    now = {piece: value for piece, value in replaces(past.project, here).items() if value}
    if not now:
        return

    @cache
    def at(step_id: str) -> Pieces | None:
        project = past.saved(step_id)
        return None if project is None else replaces(project, payload)

    then = at(held.base_head_id)
    newer = _changed(now, then or {})
    if newer and (then is None or not _by_an_assistant(past, held, at, newer)):
        raise newer_here()


#: These set whether a word is heard, each with the list of the words they set, if they have one.
_HIDES: Mapping[str, str | None] = MappingProxyType(
    {
        "SetTranscriptWordSuppressed": None,
        "SuppressBleed": "words",
        "SuppressLowAudibility": "words",
    }
)


def require_no_newer_word(past: Past, held: CommandProposal, payload: Payload) -> None:
    """Raise when someone chose since to hear a word that *held* hides, or the other way round.

    *payload* has the places that the words have now.
    """
    kind = held.command_type
    if kind not in _HIDES:
        return
    named = _HIDES[kind]
    words = [payload] if named is None else payload.get(named) or ()
    hide = payload.get("suppressed", True)

    def chosen(project: EpisodeProject, item: Payload) -> dict[float, bool]:
        lane = lane_transcript(project, item["track_id"], item.get("source_id"))
        return {w.start: w.suppressed for w in lane.words if w.audibility_locked} if lane else {}

    @cache
    def at(step_id: str) -> Pieces | None:
        episode = past.episode(step_id, words=True)
        if episode is None:
            return None
        return {n: chosen(episode, item).get(start) for n, (item, start) in enumerate(named_at)}

    named_at = []
    for item in words:
        lane = lane_transcript(past.project, item["track_id"], item.get("source_id"))
        # The command itself refuses a word that was never there.
        if lane is not None and item["word_index"] < len(lane.words):
            named_at.append((item, lane.words[item["word_index"]].start))
    now = at(past.project.history.head_id()) or {}
    then = at(held.base_head_id) or {}
    newer = _changed({n: value for n, value in now.items() if value is (not hide)}, then)
    if newer and not _by_an_assistant(past, held, at, newer):
        raise newer_here()


def _stretches_now(
    project: EpisodeProject, held: CommandProposal
) -> list[tuple[float, float]] | None:
    """Where the show now has what *held* names by its times; None when it names none."""
    payload, kind = held.payload, held.command_type
    if kind not in {"PinShot", "UnpinShots"} or payload.get("start") is None:
        return None
    read_at = payload.get("times_head_id") or held.base_head_id
    if kind == "PinShot":
        try:
            spans = pin_spans(project, {**payload, "times_head_id": read_at})
        except CodedValueError:
            return []  # The command says itself that this part was cut.
        # Without an end, a pin goes to the end of the shot that it starts in.
        return [(start, start + SHORTEST if end is None else end) for start, end in spans]
    moves = moves_between(project.history, read_at, project.history.head_id())
    span = None if moves is None else span_after(payload["start"], payload["end"], moves)
    return [] if span is None else [span]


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
        after, earlier = at(step.id), at(before.id)
        if after is None or earlier is None or _changed(newer, after):
            return False
        if agent_slug_of(step.author) is None:
            if _changed(newer, earlier):
                return False
            continue
        newer = {piece: value for piece, value in newer.items() if earlier.get(piece) == value}
    return not newer

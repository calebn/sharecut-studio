"""The times of a held command, moved to where the show has them when it is approved.

An assistant names seconds of the show as it was when it suggested a command. Edits made since,
and the commands approved before it in the same click, move what plays there. A command goes to
the audio that it was suggested for, or stays pending when that isn't there as it was.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from types import MappingProxyType
from typing import Any

from podcast_mcp.edits.comment_anchor_points import anchor_interval_to_sources, anchor_names
from podcast_mcp.edits.ripple import ripple_track_ids
from podcast_mcp.edits.timeline_moves import TimelineMove, span_after, time_after
from podcast_mcp.engines.main_play import is_room_tone
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import CommandProposal, EpisodeProject
from podcast_mcp.project.history.episode_at import Past
from podcast_mcp.project.history.held_words import (
    PHRASES,
    WORD_KINDS,
    held_changed,
    names_words,
    phrase_now,
    without_word_places,
    words_now,
)
from podcast_mcp.project.history.moves import moves_between

Span = tuple[float, float]

#: The fields that name a stretch of the show, by command type.
_SPANS: Mapping[str, tuple[str, str]] = MappingProxyType(
    {
        "CutRange": ("start", "end"),
        "DuplicateSegment": ("source_start", "source_end"),
        "FillRoomTone": ("start_sec", "end_sec"),
        "MoveSegment": ("source_start", "source_end"),
        "UnpinShots": ("start", "end"),
        "UpdateSocialClip": ("start", "end"),
    }
)
#: The fields that name one moment of the show.
_TIMES: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {
        "AddChapter": ("time",),
        "DeleteChapter": ("time",),
        "DuplicateSegment": ("insert_at",),
        "InsertGap": ("at_time",),
        "InsertSegment": ("at",),
        "MoveByText": ("source_at", "destination_at"),
        "MoveSegment": ("insert_at",),
        "PasteSegment": ("insert_at",),
        "RippleDeleteText": ("at",),
        "UpdateChapter": ("old_time", "time"),
    }
)
#: These change no sound, so it doesn't matter what else plays in their stretch now.
_KEEP_SOUND = frozenset({"UnpinShots", "UpdateSocialClip"})
#: Lining up a speaker again may bring this much of what is beside a stretch into it.
_SLACK = 0.1


def _named(payload: Mapping[str, Any], names: Sequence[str]) -> dict[str, float]:
    """Those of *names* that *payload* gives as seconds. ``at`` can be ``start`` or ``end``."""
    return {
        name: float(at)
        for name in names
        if isinstance(at := payload.get(name), int | float) and not isinstance(at, bool)
    }


def _stretch(kind: str, payload: Mapping[str, Any]) -> Span | None:
    """The part of the show that a command changes or copies, if it names one."""
    if kind == "PasteSegment" and payload["mode"] == "gap":
        start = float(payload["insert_at"])
        return start, start + float(payload["duration"])
    ends = tuple(_named(payload, _SPANS.get(kind, ())).values())
    return (ends[0], ends[1]) if len(ends) == 2 and ends[0] < ends[1] else None


def _tracks(project: EpisodeProject, kind: str, payload: Mapping[str, Any]) -> list[str]:
    """The tracks that a command changes or copies in its stretch."""
    if payload.get("mode") == "gap":
        named = payload.get("track_ids") or [row["track_id"] for row in payload.get("extracts", ())]
        return list(named) or ripple_track_ids(project)
    if payload.get("track_id") is not None:
        return [str(payload["track_id"])]
    return ripple_track_ids(project, payload.get("track_ids") or ())


def _placed(
    kind: str, payload: Mapping[str, Any], moves: Sequence[TimelineMove]
) -> dict[str, Any] | None:
    """*payload* after *moves*; None when its stretch was taken out or torn apart."""
    times = _named(payload, _TIMES.get(kind, ()))
    placed = {name: round(time_after(at, moves), 6) for name, at in times.items()}
    if (stretch := _stretch(kind, payload)) is not None:
        if (span := span_after(*stretch, moves)) is None:
            return None
        ends = (round(span[0], 6), round(span[1], 6))
        if kind != "PasteSegment":
            placed |= dict(zip(_SPANS[kind], ends, strict=True))
        elif abs(ends[1] - ends[0] - float(payload["duration"])) > _SLACK:
            return None
        else:
            placed["insert_at"] = ends[0]
    return {**payload, **placed}


def _sound(project: EpisodeProject, span: Span, track_ids: Collection[str]) -> EpisodeProject:
    """*project* with only what those tracks play in *span*, without room tone."""
    clips = [
        clip
        for clip in project.clips
        if clip.track_id in track_ids
        and clip.timeline_start < span[1]
        and clip.timeline_end > span[0]
        and not is_room_tone(project, clip)
    ]
    timeline = project.timeline.model_copy(update={"clips": clips})
    return project.model_copy(update={"timeline": timeline})


def _plays_the_same(
    now: EpisodeProject, span: Span, then: EpisodeProject, was: Span, track_ids: Sequence[str]
) -> bool:
    """Whether *span* of *now* plays some of what *was* played *then*, and nothing else."""
    now, then = _sound(now, span, track_ids), _sound(then, was, track_ids)
    here, there = SessionTimeline(now, frozen=True), SessionTimeline(then, frozen=True)
    left = anchor_interval_to_sources(now, *span, track_ids=track_ids, timeline=here)
    played = anchor_interval_to_sources(then, *was, track_ids=track_ids, timeline=there)
    if played and not left:
        return False
    for part in left:
        names = anchor_names(here, part.track_id, part.source_id)
        until = part.source_start + _SLACK
        for old in sorted(played, key=lambda old: old.source_start):
            same = old.track_id == part.track_id and old.source_id in names
            if same and old.source_start <= until:
                until = max(until, (old.source_end or old.source_start) + _SLACK)
        if until < (part.source_end or part.source_start):
            return False
    return True


def shown_payload(project: EpisodeProject, held: CommandProposal) -> dict[str, Any] | None:
    """The payload of *held* with its times where they went; None when nothing moved or it's gone."""
    if held.command_type not in _SPANS and held.command_type not in _TIMES:
        return None
    moves = moves_between(project.history, held.base_head_id, project.history.head_id())
    return _placed(held.command_type, held.payload, moves) if moves else None


def _with_words_now(
    past: Past, held: CommandProposal, payload: Mapping[str, Any]
) -> dict[str, Any]:
    project, kind = past.project, held.command_type
    if kind in WORD_KINDS and not names_words(kind, payload):
        return dict(payload)
    then = past.episode(held.base_head_id, words=True)
    if then is project:
        return dict(payload)
    if then is None:
        raise held_changed()
    if kind in WORD_KINDS:
        return words_now(then, project, kind, payload)
    placed: dict[str, float] = {}
    moves = moves_between(project.history, held.base_head_id, project.history.head_id())
    for query, at in PHRASES[kind]:
        was, here = phrase_now(then, project, payload[query], payload.get(at), moves)
        spans = [(m.timeline_start or 0.0, m.timeline_end or 0.0) for m in (here, was)]
        tracks = ripple_track_ids(project, [here.track_id])
        # What plays with the words goes with them; the place to put them only names a moment.
        if query != "destination_query" and not _plays_the_same(
            project, spans[0], then, spans[1], tracks
        ):
            raise held_changed()
        placed[at] = round(spans[0][0], 3)
    return {**payload, **placed}


def without_place(kind: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    """*payload* without what tells where in the show or in a transcript it is."""
    places = {*_SPANS.get(kind, ()), *_TIMES.get(kind, ())}
    if kind in WORD_KINDS:
        return without_word_places(payload)
    return {name: value for name, value in payload.items() if name not in places}


def with_times_now(past: Past, held: CommandProposal, payload: Mapping[str, Any]) -> dict[str, Any]:
    """*payload* of *held* with its times where the show has them now, for its approval."""
    project, kind = past.project, held.command_type
    if kind in PHRASES or kind in WORD_KINDS:
        return _with_words_now(past, held, payload)
    stretch = _stretch(kind, payload)
    if stretch is None and not _named(payload, _TIMES.get(kind, ())):
        return dict(payload)
    then = past.episode(held.base_head_id)
    if then is project:
        return dict(payload)
    moves = moves_between(project.history, held.base_head_id, project.history.head_id())
    placed = None if moves is None else _placed(kind, payload, moves)
    if placed is None:
        raise held_changed()
    if stretch is not None and kind not in _KEEP_SOUND:
        span = _stretch(kind, placed)
        tracks = _tracks(project, kind, payload)
        if (
            then is None
            or span is None
            or not _plays_the_same(project, span, then, stretch, tracks)
        ):
            raise held_changed()
    return placed

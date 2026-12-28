"""The times of a command that comes late, moved to where the show has them now.

An assistant names seconds of the show as it was when it suggested a command, and a window that
somebody else's edit hasn't reached yet names those that it still shows. Edits made since move
what plays there, and so do the commands approved before it in the same click. A command goes to
the audio that it was meant for. When that isn't there as it was, a held one stays pending and
any other is refused.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from types import MappingProxyType
from typing import Any

from podcast_mcp.edits.comment_anchor_points import anchor_interval_to_sources, anchor_names
from podcast_mcp.edits.envelope_moves import curve_after, without_restored
from podcast_mcp.edits.envelopes import volume_envelope_baseline
from podcast_mcp.edits.ripple import ripple_track_ids
from podcast_mcp.edits.timeline_moves import TimelineMove, span_after, time_after
from podcast_mcp.engines.main_play import is_room_tone
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.models import CommandProposal, EpisodeProject
from podcast_mcp.project.history.episode_at import Past
from podcast_mcp.project.history.held_words import (
    HELD_CHANGED,
    PHRASES,
    WORD_KINDS,
    held_changed,
    names_words,
    phrase_now,
    without_word_places,
    words_now,
)
from podcast_mcp.project.history.held_writes import require_no_newer_word, require_nothing_newer
from podcast_mcp.project.history.moves import moves_between
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.tracks import dialogue_track_ids

Span = tuple[float, float]
_Point = Mapping[str, Any]

#: The fields that name a stretch of the show, by command type.
_SPANS: Mapping[str, tuple[str, str]] = MappingProxyType(
    {
        "AddSocialClip": ("start", "end"),
        "CutRange": ("start", "end"),
        "DuplicateSegment": ("source_start", "source_end"),
        "ExportPart": ("start_s", "end_s"),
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
        "SplitAtTime": ("at_time",),
        "UpdateChapter": ("old_time", "time"),
    }
)
#: The step of History that a payload's times were read at, if it isn't the last one.
_READ_AT = "times_head_id"
#: These change no sound, so it doesn't matter what else plays in their stretch now.
_KEEP_SOUND = frozenset({"AddSocialClip", "UnpinShots", "UpdateSocialClip"})
#: Times this close are one moment.
_SAME_MOMENT = 0.001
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
    placed: dict[str, Any] = {name: round(time_after(at, moves), 6) for name, at in times.items()}
    if more := payload.get("extra_at_times"):
        placed["extra_at_times"] = [round(time_after(at, moves), 6) for at in more]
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
    moves = moves_between(project.history, _read_at(held), project.history.head_id())
    return _placed(held.command_type, held.payload, moves) if moves else None


def _read_at(held: CommandProposal) -> str:
    return held.payload.get(_READ_AT) or held.base_head_id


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
        placed_words = words_now(then, project, kind, payload)
        require_no_newer_word(past, held, placed_words)
        return placed_words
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
    places = {*_SPANS.get(kind, ()), *_TIMES.get(kind, ()), "extra_at_times", _READ_AT}
    if kind in WORD_KINDS:
        return without_word_places(payload)
    return {name: value for name, value in payload.items() if name not in places}


def with_times_now(past: Past, held: CommandProposal, payload: Mapping[str, Any]) -> dict[str, Any]:
    """*payload* of *held* with its times where the show has them now, for its approval.

    It raises when the show, or what the command would replace, isn't what it was made for.
    """
    require_nothing_newer(past, held, payload)
    kind = held.command_type
    if kind in PHRASES or kind in WORD_KINDS:
        return _with_words_now(past, held, payload)
    if not follows_edits(kind):
        return dict(payload)
    return _times_now(past, kind, payload, _read_at(held))


def follows_edits(kind: str) -> bool:
    """Whether the times of a late command of this *kind* are moved here."""
    return kind in _SPANS or kind in _TIMES or kind == "SetEnvelope"


def with_read_times_now(past: Past, kind: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    """*payload* with the times it read at ``times_head_id`` where the show has them now.

    The person sees what comes of it and can undo it, so what else plays there doesn't matter.
    """
    if payload.get(_READ_AT) is None or not follows_edits(kind):
        return dict(payload)
    try:
        return _times_now(past, kind, payload, payload[_READ_AT], sent_late=True)
    except CodedValueError as exc:
        if exc.code != HELD_CHANGED:
            raise
        raise CodedValueError(
            "That part of the show was cut or changed in the meantime. Pick it again.",
            code="times_cut",
        ) from None


def _names_only_music(project: EpisodeProject, kind: str, payload: Mapping[str, Any]) -> bool:
    """Whether *payload* changes music and effects alone, which stay put when the speech moves."""
    if payload.get("mode") == "ripple" or kind in _KEEP_SOUND:
        return False
    one = payload.get("track_id")
    rows = payload.get("extracts") or ()
    named = payload.get("track_ids") or ([one] if one else [row["track_id"] for row in rows])
    return bool(named) and not set(named) & set(dialogue_track_ids(project))


def _times_now(
    past: Past, kind: str, payload: Mapping[str, Any], read_at: str, *, sent_late: bool = False
) -> dict[str, Any]:
    project = past.project
    payload = {name: None if name == _READ_AT else value for name, value in payload.items()}
    levels = kind == "SetEnvelope"
    stretch = _around(*_changed_points(payload)) if levels else _stretch(kind, payload)
    if stretch is None and not _named(payload, _TIMES.get(kind, ())):
        return payload
    moves = moves_between(project.history, read_at, project.history.head_id())
    then = past.episode(read_at)
    if not moves and (then is project or (sent_late and moves is not None)):
        return payload
    if moves is None:
        raise _unknown() if sent_late else held_changed()
    if _names_only_music(project, kind, payload):
        moves = ()
    if levels:
        moves = without_restored(moves, _point_times(payload))
        if moves is None:
            raise held_changed()
    placed = _levels_now(project, payload, moves) if levels else _placed(kind, payload, moves)
    if placed is None:
        raise held_changed()
    if stretch is not None and not sent_late and kind not in _KEEP_SOUND:
        span = span_after(*stretch, moves) if levels else _stretch(kind, placed)
        tracks = _tracks(project, kind, payload)
        if (
            then is None
            or span is None
            or not _plays_the_same(project, span, then, stretch, tracks)
        ):
            raise held_changed()
    return placed


def _unknown() -> CodedValueError:
    return CodedValueError(
        "The show has changed too much since that time was picked. Pick it again.",
        code="times_unknown",
    )


def _only_in(points: Sequence[_Point], others: Sequence[_Point]) -> list[_Point]:
    have = {(p["time"], p["value"]) for p in others}
    return [p for p in points if (p["time"], p["value"]) not in have]


def _changed_points(payload: Mapping[str, Any]) -> list[float]:
    """Where *payload* sets, moves or removes a volume point of its track."""
    new, old = payload["points"], payload["expected_points"]
    return [p["time"] for p in (*_only_in(new, old), *_only_in(old, new))]


def _point_times(payload: Mapping[str, Any]) -> list[float]:
    return [p["time"] for p in (*payload["expected_points"], *payload["points"])]


def _around(*times: float) -> Span | None:
    return (max(0.0, min(times) - _SAME_MOMENT), max(times) + _SAME_MOMENT) if times else None


def _levels_now(
    project: EpisodeProject, payload: Mapping[str, Any], moves: Sequence[TimelineMove]
) -> dict[str, Any] | None:
    """The curve of *payload* as it would be now, had it been saved before *moves*.

    None when somebody changed the track's volume since, or when all that it changes was cut.
    """
    if all(
        span_after(max(0.0, at - _SAME_MOMENT), at + _SAME_MOMENT, moves) is None
        for at in _changed_points(payload)
    ):
        return None
    track_id = payload["track_id"]
    saved = volume_envelope_baseline(project, track_id)
    was = curve_after(project, track_id, payload["expected_points"], moves)
    if was is None or not _same_curve(was, saved):
        return None
    now = curve_after(project, track_id, payload["points"], moves)
    if now is None:
        return None
    # Studio gives a first point one at the end of the show, and the music there may not move.
    end, there = timeline_duration_sec(project), {p["time"] for p in saved}
    points = [p if p["time"] in there else {**p, "time": min(p["time"], end)} for p in now]
    return {**payload, "points": points, "expected_points": saved}


def _same_curve(one: Sequence[_Point], other: Sequence[_Point]) -> bool:
    return len(one) == len(other) and all(
        abs(p["time"] - q["time"]) <= _SAME_MOMENT and abs(p["value"] - q["value"]) <= _SAME_MOMENT
        for p, q in zip(one, other, strict=True)
    )

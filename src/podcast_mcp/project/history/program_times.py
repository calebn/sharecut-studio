"""Overlay and pin times that were read at an earlier step of History, as times of now.

The file of an overlay can take minutes to copy, and a live switch runs for as long as someone
watches. When someone edits the show meanwhile, the times go where the edits would have taken an
overlay or a pinned shot that was there all along.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from podcast_mcp.edits.program_direct import duration_of
from podcast_mcp.edits.program_remap import moved_program
from podcast_mcp.edits.timeline_moves import Opened, Swapped, TimelineMove, undone
from podcast_mcp.engines.video_overlays import DEFAULT_MIN_OVERLAY_DURATION_SEC as SHORTEST
from podcast_mcp.models import EpisodeProject, Overlay, Program, Shot
from podcast_mcp.project.history.moves import moves_between
from podcast_mcp.util.coded_error import CodedValueError

Span = tuple[float, float]
_Moves = Sequence[TimelineMove]
_EPS = 1e-6
#: Later than any show ends.
_FAR = 1e7


def _moves(project: EpisodeProject, head: str, until: str | None = None) -> _Moves:
    moves = moves_between(project.history, head, until or project.history.head_id())
    if moves is None:
        raise CodedValueError(
            "The show has changed too much since that time was picked. Pick it again.",
            code="times_unknown",
        )
    return moves


def _cut_away() -> CodedValueError:
    return CodedValueError(
        "That part of the show was cut in the meantime. Pick another time.", code="times_cut"
    )


def _overlay_span(span: Span, moves: _Moves) -> Span | None:
    row = Overlay(id="it", kind="lower_third", ref="it", start=span[0], end=span[1])
    program = Program(overlays=[row])
    for move in moves:
        program = moved_program(program, move)
    left = program.overlays
    return (left[0].start, left[0].end) if left else None


def overlay_times(
    project: EpisodeProject,
    payload: Mapping[str, Any],
    target: Overlay | None = None,
    *,
    keeps_length: bool = False,
) -> Mapping[str, Any]:
    """*payload* with its times where they are now, both of them.

    A change of *target* can name one time only. The other one is where *target* had it then, or
    as far off as then with *keeps_length*, because an edit moves an overlay as a whole.
    """
    head, start, end = payload.get("times_head_id"), payload.get("start"), payload.get("end")
    if head is None or (start is None and end is None):
        return payload
    moves = _moves(project, head)
    if not moves:
        return payload
    now = (start or 0.0, end or 0.0) if target is None else (target.start, target.end)
    then = now if target is None else _overlay_span(now, undone(moves)) or now
    first = then[0] if start is None else start
    kept = first + then[1] - then[0] if keeps_length else then[1]
    last = kept if end is None else end
    if last <= first:  # no span to follow: the check of an overlay's times says what is wrong
        return {**payload, "start": first, "end": last, "times_head_id": None}
    placed = _overlay_span((first, last), moves)
    if placed is None or placed[1] - placed[0] < min(SHORTEST, last - first - _EPS):
        raise _cut_away()
    new = {"start": placed[0], "end": placed[1]}
    if start is None and abs(now[0] - placed[0]) <= _EPS:
        new["start"] = now[0]
    if end is None and abs(now[1] - placed[1]) <= _EPS:
        new["end"] = now[1]
    return {**payload, **new, "times_head_id": None}


def _shot_spans(project: EpisodeProject, span: Span, moves: _Moves) -> list[Span]:
    """Where a pin over *span* went. It stood among other shots, which say how far it grows."""
    start, end = span
    shots = [Shot(id="it", start=start, end=end, cam="it", source="pinned")]
    if project.timeline.program.shots:
        shots.append(Shot(id="after", start=end, end=max(_FAR, end + 1.0), cam="other"))
        if start > 0:
            shots.insert(0, Shot(id="before", start=0.0, end=start, cam="other"))
    program = Program(shots=shots)
    for move in moves:
        program = moved_program(program, move)
    return joined([(s.start, s.end) for s in program.shots if s.cam == "it"])


def joined(spans: Sequence[Span]) -> list[Span]:
    """*spans* in order, those that touch or overlap as one."""
    out: list[Span] = []
    for start, end in sorted(spans):
        if out and start <= out[-1][1] + _EPS:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


def _within(inner: Span | None, outer: Span) -> bool:
    return inner is not None and outer[0] - _EPS <= inner[0] and inner[1] <= outer[1] + _EPS


def _watched_spans(project: EpisodeProject, payload: Mapping[str, Any]) -> list[Span]:
    """Where all that was watched of a live switch is now, the part that it ended in last.

    Each watched stretch moves straight from the step it was read at to now so an intermediate
    cut that Undo or Go back restored cannot clip it on the way, while keeping short gaps
    the playhead stepped across when an edit landed.
    """
    stretches = [*(payload.get("watched") or ()), payload]
    shortest_shot = project.timeline.program.director.min_shot_sec
    #: In the order they were watched in.
    spans: list[Span] = []
    seen_at_next: list[Span] = []
    for index, stretch in enumerate(stretches):
        first, last = stretch["start"], stretch["end"]
        head = stretch["times_head_id"]
        to_now = _moves(project, head, None)
        ending = _overlay_span((max(first, last - SHORTEST), last), to_now)
        if seen_at_next and seen_at_next[-1][0] <= first <= seen_at_next[-1][1] + shortest_shot:
            begun, until = seen_at_next.pop()
            if until < first:
                spans.extend(_shot_spans(project, (until, first), to_now))
            seen_lo, seen_hi = begun, max(last, until)
        else:
            seen_lo, seen_hi = first, last
        parts = _shot_spans(project, (first, last), to_now)
        spans += sorted(parts, key=lambda part: _within(ending, part))
        if index + 1 < len(stretches):
            to_next = _moves(project, head, stretches[index + 1]["times_head_id"])
            next_ending = _overlay_span((max(seen_lo, seen_hi - SHORTEST), seen_hi), to_next)
            stepped = [
                moved for span in seen_at_next for moved in _shot_spans(project, span, to_next)
            ]
            stepped_parts = _shot_spans(project, (seen_lo, seen_hi), to_next)
            seen_at_next = stepped + sorted(
                stepped_parts, key=lambda part: _within(next_ending, part)
            )
    # The playhead can be past the end of a show that was cut meanwhile.
    show_end = duration_of(project)
    spans = [(start, min(end, show_end)) for start, end in spans if start < show_end]
    return sorted(
        joined(spans),
        key=lambda span: max(i for i, part in enumerate(spans) if _within(part, span)),
    )


def pin_spans(
    project: EpisodeProject, payload: Mapping[str, Any]
) -> list[tuple[float, float | None]]:
    """What the pin of *payload* covers now. A part of it that was moved away is a pin there.

    ``watched`` are the stretches of a live switch from before each edit made during it. The
    part that the pin ends in is the last one.
    """
    start, end, head = payload["start"], payload.get("end"), payload.get("times_head_id")
    if head is None or not (payload.get("watched") or (moves := _moves(project, head))):
        return [(start, end)]
    if end is None:
        place = _overlay_span((start, start + SHORTEST), moves)
        if place is None:
            raise _cut_away()
        return [(place[0], None)]
    spans = [s for s in _watched_spans(project, payload) if s[1] - s[0] >= SHORTEST]
    if not spans:
        raise _cut_away()
    return list(spans)


def time_put_in(project: EpisodeProject, payload: Mapping[str, Any]) -> list[Span]:
    """Where time was put into the show since any part of *payload* was watched or picked."""
    if payload.get("times_head_id") is None:
        return []
    heads = {part["times_head_id"] for part in (*(payload.get("watched") or ()), payload)}
    walked: list[_Moves] = []
    for moves in sorted((_moves(project, head) for head in heads), key=len, reverse=True):
        # The moves since a later step are mostly the last ones since an earlier step, and what
        # they put in is found with those.
        if not any(moves == longer[len(longer) - len(moves) :] for longer in walked):
            walked.append(moves)
    return joined([span for moves in walked for span in _put_in_by(project, moves)])


def _put_in_by(project: EpisodeProject, moves: _Moves) -> list[Span]:
    spans: list[Span] = []
    for move in moves:
        spans = [moved for span in spans for moved in _shot_spans(project, span, [move])]
        if isinstance(move, Opened) and move.duration > 0:
            spans.append((move.at, move.at + move.duration))
        elif isinstance(move, Swapped):
            spans.append((move.start, move.start + move.new_length))
    return spans

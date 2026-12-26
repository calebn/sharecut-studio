"""Overlay and pin times that were read at an earlier step of History, as times of now.

The file of an overlay can take minutes to copy, and a live switch runs for as long as someone
watches. When someone edits the show meanwhile, the times go where the edits would have taken an
overlay or a pinned shot that was there all along.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from podcast_mcp.edits.program_remap import moved_program
from podcast_mcp.edits.timeline_moves import TimelineMove, undone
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
    placed = _overlay_span((first, last), moves) if last > first else None
    if placed is None or placed[1] - placed[0] < SHORTEST:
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
    return _joined([(s.start, s.end) for s in program.shots if s.cam == "it"])


def _joined(spans: Sequence[Span]) -> list[Span]:
    out: list[Span] = []
    for start, end in sorted(spans):
        if out and start <= out[-1][1] + _EPS:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


def _last_part(parts: Sequence[Span], end: Span | None) -> Span | None:
    """The one of *parts* that the show went on from: the one with the last moment watched."""
    if end is not None:
        for part in parts:
            if part[0] - _EPS <= end[0] and end[1] <= part[1] + _EPS:
                return part
    return parts[-1] if parts else None


def pin_spans(
    project: EpisodeProject, payload: Mapping[str, Any]
) -> list[tuple[float, float | None]]:
    """What the pin of *payload* covers now. A part of it that was moved away is a pin there.

    ``watched`` are the stretches of a live switch from before each edit made during it. The
    playhead stays at its time when someone edits, so the switch goes on from there. What that
    skipped belongs to the switch when it is too short for a shot of its own.
    """
    start, end, head = payload["start"], payload.get("end"), payload.get("times_head_id")
    watched = payload.get("watched") or ()
    if head is None or not (watched or (moves := _moves(project, head))):
        return [(start, end)]
    if end is None:
        place = _overlay_span((start, start + SHORTEST), moves)
        if place is None:
            raise _cut_away()
        return [(place[0], None)]
    stretches = [*watched, {"start": start, "end": end, "times_head_id": head}]
    shortest_shot = project.timeline.program.director.min_shot_sec
    done: list[Span] = []
    current: Span | None = None
    for index, stretch in enumerate(stretches):
        first, last = stretch["start"], stretch["end"]
        if current is not None:
            if current[0] <= first <= current[1] + shortest_shot:
                first, last = current[0], max(last, current[1])
            else:
                done.append(current)
        until = stretches[index + 1]["times_head_id"] if index + 1 < len(stretches) else None
        moves = _moves(project, stretch["times_head_id"], until)
        parts = _shot_spans(project, (first, last), moves)
        done = [moved for span in done for moved in _shot_spans(project, span, moves)]
        current = _last_part(parts, _overlay_span((max(first, last - SHORTEST), last), moves))
        done += [part for part in parts if part != current]
    spans = [
        s for s in _joined([*done, *([current] if current else [])]) if s[1] - s[0] >= SHORTEST
    ]
    if not spans:
        raise _cut_away()
    return list(spans)

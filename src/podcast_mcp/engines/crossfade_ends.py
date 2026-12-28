"""The fade lengths that belong to a crossfade, and what they become once it is gone.

A crossfade stores its length as the left clip's fade-out and the right clip's fade-in. They
say how long the two blend, so they must not play as fades to silence when one side goes.
"""

from __future__ import annotations

from collections.abc import Sequence
from itertools import pairwise
from typing import Any

from podcast_mcp.engines.ranges import SPAN_EPS_S
from podcast_mcp.models import Clip, ClipJoinMode, FadeCurve


def _blend(left: Clip, right: Clip) -> bool:
    return (
        right.join_in_mode is ClipJoinMode.CROSSFADE
        and left.fade_out_ms > 0
        and right.timeline_start <= left.timeline_end + SPAN_EPS_S
    )


def _in_order(clips: Sequence[Clip]) -> list[Clip]:
    return sorted(clips, key=lambda clip: clip.timeline_start)


def within(clips: Sequence[Clip], start: float, end: float, fade_ms: int) -> list[Clip]:
    """``clips`` in order, without the crossfades that ``[start, end)`` holds one side of.

    Such an edge gets a linear fade of ``fade_ms`` at most, as a range end inside a clip does.
    """
    lane = _in_order(clips)
    updates: dict[int, dict[str, Any]] = {}
    for index, (left, right) in enumerate(pairwise(lane)):
        if not _blend(left, right):
            continue
        if end < right.timeline_start + SPAN_EPS_S:
            updates.setdefault(index, {}).update(
                fade_out_ms=min(left.fade_out_ms, fade_ms), fade_out_curve=FadeCurve.LINEAR
            )
        if start > right.timeline_start - SPAN_EPS_S:
            updates.setdefault(index + 1, {}).update(
                fade_in_ms=min(right.fade_in_ms, fade_ms),
                fade_in_curve=FadeCurve.LINEAR,
                join_in_mode=ClipJoinMode.FADE,
            )
    return [
        clip.model_copy(deep=True, update=updates[index]) if index in updates else clip
        for index, clip in enumerate(lane)
    ]


def _end(clip: Clip) -> tuple[object, ...]:
    return clip.track_id, clip.source_id, clip.source_end, clip.fade_out_ms


def _start(clip: Clip) -> tuple[object, ...]:
    return clip.track_id, clip.source_id, clip.source_start, clip.fade_in_ms


def without_partner(before: Sequence[Clip], after: Sequence[Clip], fade_ms: int) -> list[Clip]:
    """``after`` in order, with a ``fade_ms`` fade where a clip lost the one it blended with.

    A clip that is still there is told by its id. A split gives both pieces a new id, so a
    piece is told by the end of the source it kept. The curves stay, since Restore puts back
    the length alone.
    """
    joins = [pair for pair in pairwise(_in_order(before)) if _blend(*pair)]
    out = _in_order(after)
    if not joins:
        return out
    known = {clip.id for clip in before}
    left_ids, right_ids = {left.id for left, _ in joins}, {right.id for _, right in joins}
    ends, starts = {_end(left) for left, _ in joins}, {_start(right) for _, right in joins}
    kept = [False, *(_blend(*pair) for pair in pairwise(out)), False]
    for index, clip in enumerate(out):
        update: dict[str, Any] = {}
        blended_out = clip.id in left_ids if clip.id in known else _end(clip) in ends
        if blended_out and not kept[index + 1]:
            update["fade_out_ms"] = min(clip.fade_out_ms, fade_ms)
        blended_in = clip.id in right_ids if clip.id in known else _start(clip) in starts
        if blended_in and not kept[index] and clip.join_in_mode is ClipJoinMode.CROSSFADE:
            update["fade_in_ms"] = min(clip.fade_in_ms, fade_ms)
            update["join_in_mode"] = ClipJoinMode.FADE
        if update:
            out[index] = clip.model_copy(deep=True, update=update)
    return out

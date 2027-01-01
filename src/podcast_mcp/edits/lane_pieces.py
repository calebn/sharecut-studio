"""Swap what two lanes of a speaker split play, where a line that changes lanes sounds its own way.

As a rule both lanes have the same clips, and a move only mutes one lane and opens the other. A
gap, a volume, a drawn fade or a nudge that one lane has alone is in its clips, so there the clips
change lanes. The lane that gives the line gets the other one's in return: moving the line back
swaps them back.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass
from operator import attrgetter
from typing import Any

from podcast_mcp.edits.range_target import SEAM_FADE_MS, plays_alike
from podcast_mcp.engines.clips_ops import new_clip_id
from podcast_mcp.engines.mute_regions import merge_mute_regions, mute_regions_overlapping
from podcast_mcp.engines.session_timeline import clip_timeline_overlap_to_source
from podcast_mcp.engines.split_lanes import SPLIT_FADE_MS, silent_spans
from podcast_mcp.models import Clip, ClipJoinMode, ClipMuteRegion
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.intervals import intersect_intervals, merge_intervals, subtract_intervals

_EPS = 1e-6
_TOUCH_SEC = 1e-4
_RIM_SEC = SPLIT_FADE_MS / 2000.0
"""Half a hand-over fade: a lane is still heard this far past the moment it gives the audio away."""

Span = tuple[float, float]


@dataclass
class Lane:
    """What one lane plays of the split recording, what else is on it, and where it is silent
    because another lane has the audio."""

    clips: list[Clip]
    others: Sequence[Clip] = ()
    quiet: Sequence[Span] = ()
    #: The halves of earlier splits, which Restore looks for by their ids.
    halves: Collection[str] = ()


@dataclass
class _Cuts:
    """Where the lanes were cut to swap a line, and the pieces that came from the other lane."""

    at: Sequence[float]
    #: Those with sound on both sides on the lane that gets the line.
    heard: Collection[float]
    arrived: Collection[str]
    halves: Collection[str]


def in_step(a: Clip, b: Clip) -> bool:
    """Whether two clips play the same seconds of the recording at the same time."""
    at = max(a.source_start, b.source_start)
    if min(a.source_end, b.source_end) <= at + _EPS:
        return False
    here, there = a.source_to_timeline(at), b.source_to_timeline(at)
    return here is not None and there is not None and abs(here - there) <= _TOUCH_SEC


def aloud(clip: Clip) -> list[Span]:
    """The source seconds that ``clip`` isn't silent in."""
    return subtract_intervals([(clip.source_start, clip.source_end)], silent_spans(clip))


def times_heard(clips: Iterable[Clip], spans: Iterable[Span]) -> list[Span]:
    """When ``clips`` play the source ``spans``."""
    within = _Merged(spans)
    return [
        (at + (a - start) * clip.time_scale, at + (b - start) * clip.time_scale)
        for clip in clips
        for start, end, at in clip.virtual_pieces()
        for a, b in within.overlap(start, end)
    ]


class _Merged:
    def __init__(self, spans: Iterable[Span]) -> None:
        self.spans = merge_intervals(spans)
        self.starts = [start for start, _ in self.spans]
        self.ends = [end for _, end in self.spans]

    def extent(self) -> Span:
        """From the first start to the last end; for no spans, one that nothing reaches."""
        return (self.starts[0], self.ends[-1]) if self.spans else (math.inf, -math.inf)

    def overlap(self, start: float, end: float) -> list[Span]:
        """``intersect_intervals([(start, end)], spans)``."""
        first, past = bisect_right(self.ends, start), bisect_left(self.starts, end)
        if first >= past:
            return []
        return intersect_intervals([(start, end)], self.spans[first:past])


def swap_line(source: Lane, target: Lane, span: Span) -> bool:
    """Give ``target`` the clips that ``source`` plays ``span`` with, unless it has their like."""
    here, there = (_played(lane.clips, span) for lane in (source, target))
    if plays_alike(here, there):
        return False
    reach, inner = _windows([*source.clips, *target.clips], span)
    window = _within_quiet(reach, span, target.quiet)
    edges = [ClipMuteRegion(start_s=a, end_s=b) for a, b in subtract_intervals([window], [span])]
    brought = _pieces(source.clips, window, [*_mutes_near(target.clips, window), *edges])
    returned = _pieces(target.clips, inner, _mutes_near(source.clips, window))
    cuts = _Cuts(
        [*window, *reach, *inner],
        set(window) & set(span),
        {piece.id for piece in [*brought, *returned]},
        {*source.halves, *target.halves},
    )

    left = _without(target.clips, window)
    busy = [(piece.timeline_start, piece.timeline_end) for piece in brought]
    if _on(busy, target.others) or not _silent(left, busy, target.quiet):
        raise CodedValueError(
            "The other track plays something else at that time. Move that clip out of the way first, "
            "then move these words again.",
            code="speaker_move_lane_span_overlap",
        )
    stays = _without(source.clips, inner)
    taken = [(c.timeline_start, c.timeline_end) for c in [*stays, *source.others]]
    target.clips = _joined([*_clear(left, busy), *brought], cuts)
    source.clips = _joined([*stays, *_clear(returned, taken)], cuts)
    silent = merge_intervals([*source.quiet, span], gap=_EPS)
    for rim in ((reach[0], inner[0]), (inner[1], reach[1])):
        if not subtract_intervals([rim], silent, epsilon=_EPS):
            source.clips = _joined(_without_rim(source.clips, rim), cuts)
    # A clip that went over whole keeps its id, and what is left of it here gets another.
    gone = {clip.id for clip in target.clips}
    source.clips = [
        clip.model_copy(update={"id": new_clip_id()}) if clip.id in gone else clip
        for clip in source.clips
    ]
    return True


def _played(clips: Iterable[Clip], span: Span) -> list[Clip]:
    near = (c for c in clips if c.source_end > span[0] and c.source_start < span[1])
    return [piece for clip in near if (piece := _slice(clip, *span))]


def make_room(clips: list[Clip], busy: Sequence[Span], quiet: Sequence[Span]) -> list[Clip] | None:
    """``clips`` without what they play during ``busy`` times; None unless that is all ``quiet``."""
    if not busy:
        return clips
    return _clear(clips, busy) if _silent(clips, busy, quiet) else None


def _windows(clips: Sequence[Clip], span: Span) -> tuple[Span, Span]:
    """How much of ``clips`` a line needs, and what the lane it leaves can do without.

    Both lanes are heard a little past the moment of a hand-over, and a drawn fade can't be cut in
    two. So the line takes that much more along, and the lane it leaves keeps that much of it.
    """
    start, end = span
    fades = [
        fade
        for clip in clips
        if clip.fade_in_ms > SEAM_FADE_MS or clip.fade_out_ms > SEAM_FADE_MS
        for fade in _drawn_fades(clip)
    ]
    at_start = [fade for fade in fades if fade[0] < start < fade[1]]
    at_end = [fade for fade in fades if fade[0] < end < fade[1]]
    return (
        (
            max(0.0, min([start - _RIM_SEC, *(a for a, _ in at_start)])),
            max([end + _RIM_SEC, *(b for _, b in at_end)]),
        ),
        (
            max([start + _RIM_SEC, *(b for _, b in at_start)]),
            min([end - _RIM_SEC, *(a for a, _ in at_end)]),
        ),
    )


def _within_quiet(reach: Span, span: Span, quiet: Sequence[Span]) -> Span:
    """``reach`` as far as the lane that gets the line is silent around it."""
    first, last = next(
        (s for s in merge_intervals([*quiet, span], gap=_EPS) if s[0] <= span[0] < s[1]), span
    )
    return max(first, reach[0]), min(last, reach[1])


def _mutes_near(clips: Iterable[Clip], span: Span) -> list[ClipMuteRegion]:
    near = [c for c in clips if c.source_start < span[1] + 1.0 and c.source_end > span[0] - 1.0]
    return merge_mute_regions([region for clip in near for region in clip.mute_regions])


def _pieces(clips: Iterable[Clip], span: Span, mutes: list[ClipMuteRegion]) -> list[Clip]:
    """What ``clips`` play of ``span``, muted as the lane they go to is."""
    found = _played(clips, span)
    for piece in found:
        near = mute_regions_overlapping(mutes, piece.source_start, piece.source_end)
        piece.mute_regions = [region.model_copy(deep=True) for region in near]
    return found


def _drawn_fades(clip: Clip) -> list[Span]:
    """The source seconds under fades that somebody drew, not the ones that a cut leaves."""
    ins, outs = clip.fade_in_ms, clip.fade_out_ms
    start, end = clip.source_start, clip.source_end
    return [
        *([(start, min(end, start + ins / 1000))] if ins > SEAM_FADE_MS else []),
        *([(max(start, end - outs / 1000), end)] if outs > SEAM_FADE_MS else []),
    ]


def _slice(clip: Clip, start: float, end: float) -> Clip | None:
    """What ``clip`` plays of source ``[start, end)``, where it plays it; None for nothing."""
    first, last = max(start, clip.source_start), min(end, clip.source_end)
    for a, b, _at in clip.virtual_pieces():
        if b > first:
            first = max(first, a)
            break
    at = clip.source_to_timeline(first)
    if last <= first + _EPS or at is None:
        return None
    if first <= clip.source_start + _EPS and last >= clip.source_end - _EPS:
        return clip.model_copy(deep=True)
    update: dict[str, Any] = {"source_start": first, "source_end": last, "timeline_start": at}
    update["mute_regions"] = mute_regions_overlapping(clip.mute_regions, first, last)
    if first > clip.source_start:
        left = clip.fade_in_ms - round((first - clip.source_start) * 1000)
        update |= {"fade_in_ms": max(0, left), "join_in_mode": ClipJoinMode.FADE}
    if last < clip.source_end:
        update["fade_out_ms"] = max(0, clip.fade_out_ms - round((clip.source_end - last) * 1000))
    if clip.timing is not None:
        update["timing"] = clip.timing.sliced(first, last)
    return clip.model_copy(deep=True, update={"id": new_clip_id(), **update})


def _kept(clip: Clip, spans: Iterable[Span]) -> list[Clip]:
    """``clip`` in the ``spans`` of its source that are left of it; the longest keeps its id."""
    pieces = [piece for span in spans if (piece := _slice(clip, *span))]
    if pieces:
        longest = max(pieces, key=lambda c: c.source_end - c.source_start)
        longest.id = clip.id
    return pieces


def _without(clips: Iterable[Clip], span: Span) -> list[Clip]:
    if span[1] <= span[0]:
        return list(clips)
    out: list[Clip] = []
    for clip in clips:
        if clip.source_end <= span[0] or clip.source_start >= span[1]:
            out.append(clip)
            continue
        whole = (clip.source_start, clip.source_end)
        if min(whole[1], span[1]) <= max(whole[0], span[0]) + _EPS:
            out.append(clip)
        else:
            out += _kept(clip, subtract_intervals([whole], [span]))
    return out


def _under(clip: Clip, busy: _Merged) -> list[Span]:
    """The source seconds that ``clip`` plays during ``busy`` times."""
    times = busy.overlap(clip.timeline_start, clip.timeline_end)
    if not times:
        return []
    found = [clip_timeline_overlap_to_source(clip, a, b) for a, b in times if b - a > _TOUCH_SEC]
    return [span for span in found if span is not None]


def _clear(clips: Iterable[Clip], busy: Sequence[Span]) -> list[Clip]:
    out: list[Clip] = []
    within = _Merged(busy)
    first, past = within.extent()
    for clip in clips:
        if clip.timeline_start >= past or clip.timeline_end <= first:
            out.append(clip)
            continue
        under = _under(clip, within)
        whole = [(clip.source_start, clip.source_end)]
        out += _kept(clip, subtract_intervals(whole, under)) if under else [clip]
    return out


def _silent(clips: Iterable[Clip], busy: Sequence[Span], quiet: Sequence[Span]) -> bool:
    within = _Merged(busy)
    first, past = within.extent()
    under = [
        span
        for clip in clips
        if clip.timeline_start < past and clip.timeline_end > first
        for span in _under(clip, within)
    ]
    heard = subtract_intervals(under, [(a - _RIM_SEC, b + _RIM_SEC) for a, b in quiet])
    return all(b - a <= _TOUCH_SEC for a, b in heard)


def _on(busy: Sequence[Span], clips: Iterable[Clip]) -> bool:
    times = [(clip.timeline_start, clip.timeline_end) for clip in clips]
    return any(b - a > _TOUCH_SEC for a, b in intersect_intervals(busy, times))


def _sounds_like(a: Clip, b: Clip) -> bool:
    scale = (a.time_scale, b.time_scale)
    return (
        a.source_id == b.source_id
        and a.gain_db == b.gain_db
        and a.auto_reduction == b.auto_reduction
        and a.bleed_restore == b.bleed_restore
        and a.segment_ref == b.segment_ref
        and scale[0] == scale[1]
    )


def _meet(a: Clip, b: Clip, gap: float = 0.0) -> bool:
    """Whether ``b`` plays on where ``a`` ends, with at most ``gap`` seconds between them."""
    later = b.source_start - a.source_end
    skipped = b.timeline_start - a.timeline_end
    return -_EPS <= later <= gap + _EPS and abs(skipped - later * a.time_scale) <= _EPS


def _fades_past(a: Clip, b: Clip) -> bool:
    """Whether a fade at the other end of either clip would reach into the other one."""
    lengths = [(clip.source_end - clip.source_start) * 1000 + 1 for clip in (a, b)]
    return a.fade_in_ms > lengths[0] or b.fade_out_ms > lengths[1]


def _one(a: Clip, b: Clip, cuts: _Cuts) -> Clip:
    half = [clip for clip in (a, b) if clip.id in cuts.halves]
    own = half or [clip for clip in (a, b) if clip.id not in cuts.arrived] or [a, b]
    update: dict[str, Any] = {
        "id": max(own, key=lambda c: c.source_end - c.source_start).id,
        "source_end": b.source_end,
        "fade_out_ms": b.fade_out_ms,
        "fade_out_curve": b.fade_out_curve,
        "mute_regions": merge_mute_regions([*a.mute_regions, *b.mute_regions]),
    }
    if a.timing is not None and b.timing is not None:
        steps = [*a.timing.steps, *b.timing.steps]
        update["timing"] = a.timing.model_copy(update={"steps": steps})
    elif a.timing is not None or b.timing is not None:
        update["timing"] = a.timing or b.timing
    return a.model_copy(update=update)


def _joined(clips: Iterable[Clip], cuts: _Cuts) -> list[Clip]:
    """``clips`` in order, whole again where the swap cut one that plays on as before.

    Where it doesn't, and both sides are heard, the level changes over a hand-over fade.
    """
    out: list[Clip] = []
    low, high = min(cuts.at) - 2 * _EPS, max(cuts.at) + 2 * _EPS
    for clip in sorted(clips, key=attrgetter("timeline_start", "timeline_end")):
        last = out[-1] if out else None
        cut_here = (
            last is not None
            and low <= last.source_end <= high
            and any(abs(at - last.source_end) <= _EPS for at in cuts.at)
        )
        if last is None or not cut_here or not _meet(last, clip):
            out.append(clip)
        elif last.fade_out_ms or clip.fade_in_ms or _fades_past(last, clip):
            out.append(clip)  # A clip began here before.
        elif _sounds_like(last, clip) and not {last.id, clip.id} <= set(cuts.halves):
            out[-1] = _one(last, clip, cuts)
        else:
            if any(abs(at - last.source_end) <= _EPS for at in cuts.heard):
                out[-1] = last.model_copy(update={"fade_out_ms": SPLIT_FADE_MS})
                blend = {"join_in_mode": ClipJoinMode.CROSSFADE, "fade_in_ms": SPLIT_FADE_MS}
                clip = clip.model_copy(update=blend)
            out.append(clip)
    return out


def _without_rim(clips: list[Clip], rim: Span) -> list[Clip]:
    """``clips`` without the sliver that a line, now back on the other lane, left at its end."""
    left = sorted(_without(clips, rim), key=lambda c: c.timeline_start)
    before = next((c for c in left if abs(c.source_end - rim[0]) <= _EPS), None)
    after = next((c for c in left if abs(c.source_start - rim[1]) <= _EPS), None)
    if before is None and after is None:
        return left
    if before is None or after is None or not _sounds_like(before, after):
        return clips
    if not _meet(before, after, rim[1] - rim[0]):
        return clips
    filled = before.model_copy(update={"source_end": after.source_start})
    return [filled if clip is before else clip for clip in left]

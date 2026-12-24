"""One pause trim per stretch of shared air (#1055).

A session ripple removes the same window of session time from every dialogue track, and
the trim is judged on all of them by one rule (``pause_air_span`` in ``breath_detect``),
so two tracks that are quiet over the same stretch propose the same trim: each from its
own track's pause, at its own source seconds. The reviewer decides that cut once.

A twin is dropped only when the trim that stays covers it: the stays-trim lies over the
whole of the dropped one's span, but for ``SAME_EDGE_SEC`` at either edge. Anything else is
a different cut and both stay. A trim never removes a sound its twin kept, because both are
judged against the same sounds: a recording's room and sounds are read once, so whichever
track asks, a stretch of air is the same air (``edits/session_air.py``). Losing air is the
safe direction.

A cut of words, such as a filler, can take the air beside them too. A pause trim gives way
to it (:func:`trims_beside_word_cuts`): of two cuts that share audio, approving both applies
neither.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from podcast_mcp.edits.filler_pacing import MIN_PACED_CUT_SEC
from podcast_mcp.engines.level_profile import LEVEL_FRAME_SEC
from podcast_mcp.engines.main_play import source_span_timeline_bounds
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject

# Two tracks' 10 ms frame grids sit at arbitrary offsets in the session, and each track's own
# voice can move an edge a little further, so the same stretch of air found on each differs by
# up to about 40 ms at either edge. With both kept, approving all fails: once the first trim is
# in, the second no longer has one continuous placement.
SAME_EDGE_SEC = 5 * LEVEL_FRAME_SEC


@dataclass(frozen=True)
class PauseClaim:
    """A session pause trim: its span in ``track_id``'s source seconds.

    One that ``yields`` shortens a pause between other people's words. It goes when a trim
    from one of them takes any of the same air.
    """

    track_id: str
    start: float
    end: float
    yields: bool = False


@dataclass(frozen=True)
class _Placed:
    """A claim with its span on the session clock."""

    index: int
    claim: PauseClaim
    lo: float
    hi: float

    def stands_for(self, twin: _Placed) -> bool:
        """Whether this trim makes ``twin``, on another track, one too many."""
        if self.claim.track_id == twin.claim.track_id:
            return False
        shared = min(self.hi, twin.hi) - max(self.lo, twin.lo)
        if twin.claim.yields and not self.claim.yields and shared > LEVEL_FRAME_SEC:
            return True
        return twin.lo >= self.lo - SAME_EDGE_SEC and twin.hi <= self.hi + SAME_EDGE_SEC


def _bounds(st: SessionTimeline, claim: PauseClaim) -> tuple[float, float] | None:
    lo, hi = source_span_timeline_bounds(st, claim.track_id, claim.start, claim.end)
    return None if lo is None or hi is None else (lo, hi)


def trims_beside_word_cuts(
    project: EpisodeProject,
    trims: Mapping[int, PauseClaim],
    cuts: Sequence[PauseClaim],
    *,
    timeline: SessionTimeline | None = None,
) -> dict[int, tuple[float, float] | None]:
    """What is left of each pause trim that shares air with one of ``cuts``, in its own source
    seconds: its longer side of the cut. ``None`` where that is half of the trim
    or less."""
    st = timeline or SessionTimeline(project)
    taken = sorted(span for cut in cuts if (span := _bounds(st, cut)) is not None)
    left: dict[int, tuple[float, float] | None] = {}
    for index, trim in trims.items():
        if (span := _bounds(st, trim)) is None:
            continue
        lo, hi = span
        for cut_lo, cut_hi in taken:
            if min(hi, cut_hi) <= max(lo, cut_lo):
                continue
            if cut_lo - lo > hi - cut_hi:
                hi = max(lo, cut_lo)
            else:
                lo = min(hi, cut_hi)
        if (lo, hi) == span:
            continue
        kept = hi - lo > max(MIN_PACED_CUT_SEC, (span[1] - span[0]) / 2)
        left[index] = (trim.start + lo - span[0], trim.end + hi - span[1]) if kept else None
    return left


def shared_pause_twins(
    project: EpisodeProject,
    claims: Sequence[PauseClaim | None],
    *,
    timeline: SessionTimeline | None = None,
) -> set[int]:
    """The indices of ``claims`` that duplicate a longer trim on another track.

    ``None`` entries are not session pause trims and are left alone. The longest trims
    are considered first (the earliest of equals, and those that yield last), so a trim is
    dropped only for one that stays.
    """
    st = timeline or SessionTimeline(project)
    placed: list[_Placed] = []
    for index, claim in enumerate(claims):
        if claim is not None and (span := _bounds(st, claim)) is not None:
            placed.append(_Placed(index, claim, *span))
    staying: list[_Placed] = []
    dropped: set[int] = set()
    for twin in sorted(placed, key=lambda p: (p.claim.yields, p.lo - p.hi)):
        if any(kept.stands_for(twin) for kept in staying):
            dropped.add(twin.index)
        else:
            staying.append(twin)
    return dropped

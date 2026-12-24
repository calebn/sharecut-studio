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
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from podcast_mcp.engines.level_profile import LEVEL_FRAME_SEC
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.source_spans import source_span_timeline_bounds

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
        if claim is None:
            continue
        lo, hi = source_span_timeline_bounds(st, claim.track_id, claim.start, claim.end)
        if lo is not None and hi is not None:
            placed.append(_Placed(index, claim, lo, hi))
    staying: list[_Placed] = []
    dropped: set[int] = set()
    for twin in sorted(placed, key=lambda p: (p.claim.yields, p.lo - p.hi)):
        if any(kept.stands_for(twin) for kept in staying):
            dropped.add(twin.index)
        else:
            staying.append(twin)
    return dropped

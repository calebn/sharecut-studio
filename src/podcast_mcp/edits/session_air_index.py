"""Indexes :class:`~podcast_mcp.edits.session_air.SessionAir` builds once and shares (#7551).

A lane can play one recording as thousands of placements, and several recordings
can resolve to one transcript. Both must cost what the words and the distinct
recordings cost, not clips times words or clips times clips.
"""

from __future__ import annotations

import threading
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterator, Sequence
from itertools import accumulate, pairwise
from pathlib import Path
from typing import Generic, Protocol, TypeVar

from podcast_mcp.engines.lane_window import Placement
from podcast_mcp.util.intervals import subtract_intervals
from podcast_mcp.util.media_identity import same_recording


class IndexedSpans:
    """Word spans with the bounds that find those a source window can touch."""

    __slots__ = ("max_ends", "ordered", "spans", "starts")

    def __init__(self, spans: list[tuple[float, float]], *, sort: bool) -> None:
        """Index ``spans`` (taken over, sorted in place by start when ``sort``)."""
        self.ordered = not any(b[0] < a[0] for a, b in pairwise(spans))
        if sort and not self.ordered:
            spans.sort(key=lambda span: span[0])
            self.ordered = True
        self.spans = spans
        self.starts = [s for s, _ in spans]
        self.max_ends = list(accumulate((e for _, e in spans), max))

    def window(self, src_start: float, src_end: float) -> Sequence[tuple[float, float]]:
        """The spans, in their order, that can overlap source ``[src_start, src_end)``.

        A superset (the caller still tests each); every span is returned when the
        spans are not in start order, so their order is never changed.
        """
        if not self.ordered:
            return self.spans
        return self.spans[
            bisect_right(self.max_ends, src_start) : bisect_left(self.starts, src_end)
        ]


class SpanIndexes:
    """:class:`IndexedSpans` by the objects they were read from, each built once.

    The anchors are kept, so their ``id`` stays theirs for as long as the index does.
    """

    def __init__(self, *, sort: bool) -> None:
        self._sort = sort
        self._lock = threading.Lock()
        self._held: dict[tuple[int, ...], tuple[tuple[object, ...], IndexedSpans]] = {}

    def get(
        self, anchor: tuple[object, ...], build: Callable[[], list[tuple[float, float]]]
    ) -> IndexedSpans:
        """The index of the spans ``build`` reads from ``anchor``, built on first ask."""
        key = tuple(id(part) for part in anchor)
        with self._lock:
            if key not in self._held:
                self._held[key] = (anchor, IndexedSpans(build(), sort=self._sort))
            return self._held[key][1]


def placed_spans(
    placement: Placement, index: IndexedSpans, *, audible: bool
) -> Iterator[tuple[float, float, str]]:
    """The words of ``index`` heard at ``placement``, on the session clock.

    ``audible`` leaves out the stretches the placement's mutes exclude.
    """
    excl = placement.excluded_word_spans if audible else ()
    for start, end in index.window(placement.src_start, placement.src_end):
        if end <= placement.src_start:
            continue
        clamped = (max(start, placement.src_start), min(end, placement.src_end))
        for sub_lo, sub_hi in subtract_intervals([clamped], excl) if excl else (clamped,):
            yield placement.to_session(sub_lo), placement.to_session(sub_hi), placement.track_id


class _Group(Protocol):
    source_id: str | None
    media: Path | None
    placements: list[Placement]


_G = TypeVar("_G", bound=_Group)


class LaneGroups(Generic[_G]):
    """A lane's recordings: its placements grouped by the file they play.

    The same grouping a linear scan of the groups would give, found by lookup: a
    placement with no media plays with nothing but an equal placement, and one with
    media with the first group of its source whose file is the same recording.
    """

    def __init__(self, make: Callable[[Placement], _G]) -> None:
        self.groups: list[_G] = []
        self._make = make
        self._by_key: dict[tuple[str | None, Path], _G] = {}
        self._by_nomedia: dict[Placement, _G] = {}
        self._by_source: dict[str | None, list[_G]] = {}

    def place(self, placement: Placement) -> None:
        """Add ``placement`` to the recording that plays it, or to a new one."""
        group = self.find(placement)
        if group is None:
            group = self._make(placement)
            self.groups.append(group)
            if placement.media is None:
                self._by_nomedia[placement] = group
            else:
                self._by_source.setdefault(placement.source_id, []).append(group)
        if placement.media is not None:
            self._by_key[(placement.source_id, placement.media)] = group
        group.placements.append(placement)

    def find(self, placement: Placement) -> _G | None:
        """The first recording that plays ``placement``, if any."""
        media = placement.media
        if media is None:
            return self._by_nomedia.get(placement)
        if (group := self._by_key.get((placement.source_id, media))) is not None:
            return group
        return next(
            (
                held
                for held in self._by_source.get(placement.source_id, ())
                if held.media is not None and same_recording(media, held.media)
            ),
            None,
        )

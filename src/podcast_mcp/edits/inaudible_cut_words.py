"""Word-index and boundary helpers extracted from ``edits/inaudible_cuts.py``."""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import cast

from podcast_mcp.models import EpisodeProject, Transcript, TranscriptWord
from podcast_mcp.util.intervals import HalfOpenIntervalIndex

_SMALL_TRANSCRIPT_FULL_INDEX_LIMIT = 256


@dataclass(slots=True)
class _LazyCutIndexes:
    bleed_index: HalfOpenIntervalIndex | None = None
    live_ends: tuple[float, ...] | None = None
    live_index: HalfOpenIntervalIndex | None = None


@dataclass(frozen=True)
class CutWordIndex:
    """Read-only transcript facts shared by candidate workers for one track."""

    boundaries: tuple[tuple[float, int], ...]
    retained: tuple[tuple[float, float, float], ...]
    starts: tuple[float, ...]
    first_live: tuple[int, ...]
    first_audible: tuple[int, ...]
    original_starts: tuple[float, ...]
    live_spans: tuple[tuple[float, float], ...]
    _bleed_spans: tuple[tuple[float, float], ...] = field(repr=False)
    _lazy: _LazyCutIndexes = field(default_factory=_LazyCutIndexes, repr=False, compare=False)

    @property
    def bleed_index(self) -> HalfOpenIntervalIndex:
        if self._lazy.bleed_index is None:
            self._lazy.bleed_index = HalfOpenIntervalIndex.build(self._bleed_spans)
        return self._lazy.bleed_index

    @property
    def live_ends(self) -> tuple[float, ...]:
        if self._lazy.live_ends is None:
            self._lazy.live_ends = tuple(sorted(end for _start, end in self.live_spans))
        return self._lazy.live_ends

    @property
    def live_index(self) -> HalfOpenIntervalIndex:
        if self._lazy.live_index is None:
            self._lazy.live_index = HalfOpenIntervalIndex.build(self.live_spans)
        return self._lazy.live_index

    @classmethod
    def build(cls, project: EpisodeProject, track_id: str) -> CutWordIndex:
        return cls.from_transcript(project.transcript_for_track(track_id), track_id)

    @classmethod
    def from_transcript(cls, tr: Transcript | None, track_id: str) -> CutWordIndex:
        """The index of one transcript's words (none when it is ``None``).

        A proof asks for the same transcript's index dozens of times per cut, so it is kept on
        the transcript's words until any word changes (``Transcript.memoize_words``, #729). The
        index is made of tuples and an immutable interval index, so sharing it is safe.
        """
        if tr is None:
            return cls._index_words([], track_id)
        return tr.memoize_words(
            f"cut_word_index:{track_id}", lambda: cls._index_words(tr.words, track_id)
        )

    @classmethod
    def for_window(cls, tr: Transcript | None, track_id: str, lo: float, hi: float) -> CutWordIndex:
        """Window-scoped index for ``[lo, hi]``, reusing a warm full memo when present."""
        if tr is None:
            return cls._index_words([], track_id)
        hit, cached = tr.peek_memoized_words(f"cut_word_index:{track_id}")
        if hit:
            return cast(CutWordIndex, cached)
        words = tr.words
        if len(words) <= _SMALL_TRANSCRIPT_FULL_INDEX_LIMIT:
            return cls.from_transcript(tr, track_id)
        windowed = cls._for_window_words(words, track_id, lo, hi)
        return windowed if windowed is not None else cls.from_transcript(tr, track_id)

    @classmethod
    def _for_window_words(
        cls, words: Sequence[TranscriptWord], track_id: str, lo: float, hi: float
    ) -> CutWordIndex | None:
        prev_start = float("-inf")
        best_prev_live: tuple[float, float] | None = None
        window_items: list[tuple[int, TranscriptWord, float, float]] = []
        after_live: TranscriptWord | None = None
        after_audible: TranscriptWord | None = None
        for i, w in enumerate(words):
            ws = w.start if type(w.start) is float else float(w.start)
            we = w.end if type(w.end) is float else float(w.end)
            if ws < prev_start or we < ws:
                return None
            prev_start = ws
            if we >= lo and ws <= hi:
                window_items.append((i, w, ws, we))
                continue
            if we < lo:
                if (
                    not w.suppressed
                    and we > ws
                    and (best_prev_live is None or we >= best_prev_live[1])
                ):
                    best_prev_live = (ws, we)
                continue
            if we > ws:
                if after_live is None:
                    after_live = w
                if not w.suppressed and after_audible is None:
                    after_audible = w
        return cls._build_window_index(
            track_id, best_prev_live, window_items, after_live, after_audible
        )

    @classmethod
    def _build_window_index(
        cls,
        track_id: str,
        best_prev_live: tuple[float, float] | None,
        window_items: list[tuple[int, TranscriptWord, float, float]],
        after_live: TranscriptWord | None,
        after_audible: TranscriptWord | None,
    ) -> CutWordIndex:
        live_spans: list[tuple[float, float]] = []
        if best_prev_live is not None:
            live_spans.append(best_prev_live)
        boundaries: list[tuple[float, int]] = []
        retained: list[tuple[float, float, float]] = []
        bleed: list[tuple[float, float]] = []
        boundaries_sorted = True
        prev_bound = float("-inf")
        starts_list: list[float] = []
        tail_words: list[TranscriptWord] = []
        for i, w, ws, we in window_items:
            starts_list.append(ws)
            tail_words.append(w)
            if not w.suppressed:
                if we > ws:
                    live_spans.append((ws, we))
                if ws < prev_bound or we < ws:
                    boundaries_sorted = False
                prev_bound = we
                boundaries.append((ws, 2 * i))
                boundaries.append((we, 2 * i + 1))
                retained.append((ws, ws, we))
                retained.append((we, ws, we))
            if w.audibility_status == "bleed" or (
                w.speaker_match_track and w.speaker_match_track != track_id
            ):
                bleed.append((ws, we))
        if not boundaries_sorted:
            boundaries.sort()
            retained.sort()
        if after_live is not None:
            tail_words.append(after_live)
            starts_list.append(
                after_live.start if type(after_live.start) is float else float(after_live.start)
            )
        if after_audible is not None and after_audible is not after_live:
            tail_words.append(after_audible)
            starts_list.append(
                after_audible.start
                if type(after_audible.start) is float
                else float(after_audible.start)
            )
        m = len(tail_words)
        starts = tuple(starts_list)
        first_live = [m] * m
        first_audible = [m] * m
        live = audible = m
        for idx in range(m - 1, -1, -1):
            w = tail_words[idx]
            if w.end > w.start:
                live = idx
                if not w.suppressed:
                    audible = idx
            first_live[idx] = live
            first_audible[idx] = audible
        return cls(
            tuple(boundaries),
            tuple(retained),
            starts,
            tuple(first_live),
            tuple(first_audible),
            starts,
            tuple(live_spans),
            tuple(bleed),
        )

    @classmethod
    def _index_words(cls, words: list[TranscriptWord], track_id: str) -> CutWordIndex:
        n = len(words)
        live_spans: list[tuple[float, float]] = []
        boundaries: list[tuple[float, int]] = []
        retained: list[tuple[float, float, float]] = []
        bleed: list[tuple[float, float]] = []
        original_starts_list: list[float] = []
        flags: list[int] = []
        add_live = live_spans.append
        add_bound = boundaries.append
        add_retained = retained.append
        add_bleed = bleed.append
        add_start = original_starts_list.append
        add_flag = flags.append
        starts_sorted = True
        boundaries_sorted = True
        prev_start = float("-inf")
        prev_bound = float("-inf")
        for i, w in enumerate(words):
            raw_s = w.start
            raw_e = w.end
            ws = raw_s if type(raw_s) is float else float(raw_s)
            we = raw_e if type(raw_e) is float else float(raw_e)
            add_start(ws)
            if ws < prev_start:
                starts_sorted = False
            prev_start = ws
            if not w.suppressed:
                if we > ws:
                    add_live((ws, we))
                    add_flag(3)
                else:
                    add_flag(0)
                if ws < prev_bound or we < ws:
                    boundaries_sorted = False
                prev_bound = we
                two_i = 2 * i
                add_bound((ws, two_i))
                add_bound((we, two_i + 1))
                add_retained((ws, ws, we))
                add_retained((we, ws, we))
            else:
                add_flag(1 if we > ws else 0)
            if w.audibility_status == "bleed" or (
                w.speaker_match_track and w.speaker_match_track != track_id
            ):
                add_bleed((ws, we))
        if not boundaries_sorted:
            boundaries.sort()
            retained.sort()
        original_starts = tuple(original_starts_list)
        first_live = [n] * n
        first_audible = [n] * n
        live = audible = n
        if starts_sorted:
            starts = original_starts
            for i in range(n - 1, -1, -1):
                flag = flags[i]
                if flag:
                    live = i
                    if flag == 3:
                        audible = i
                first_live[i] = live
                first_audible[i] = audible
        else:
            starts_with_indexes = sorted((ws, i) for i, ws in enumerate(original_starts))
            starts = tuple(start for start, _ in starts_with_indexes)
            for pos in range(n - 1, -1, -1):
                i = starts_with_indexes[pos][1]
                flag = flags[i]
                if flag:
                    live = min(live, i)
                    if flag == 3:
                        audible = min(audible, i)
                first_live[pos] = live
                first_audible[pos] = audible
        return cls(
            tuple(boundaries),
            tuple(retained),
            starts,
            tuple(first_live),
            tuple(first_audible),
            original_starts,
            tuple(live_spans),
            tuple(bleed),
        )

    def has_bleed_overlap(self, start: float, end: float) -> bool:
        return self.bleed_index.overlaps(start, end)

    def live_word_spans(self, start: float, end: float) -> list[tuple[float, float]]:
        """Unsuppressed word spans overlapping ``[start, end)``, in transcript order."""
        return [
            self.live_spans[i] for i in sorted(self.live_index.overlapping_ordinals(start, end))
        ]

    def nearest_boundary(self, t: float, max_shift: float) -> float:
        if not self.boundaries:
            return t
        at = bisect_left(self.boundaries, (t, -1))
        positions = [i for i in (at - 1, at) if 0 <= i < len(self.boundaries)]
        candidates = [
            self.boundaries[bisect_left(self.boundaries, (self.boundaries[i][0], -1))]
            for i in positions
        ]
        if not candidates:
            return t
        best = min(candidates, key=lambda item: (abs(item[0] - t), item[1]))
        return best[0] if abs(best[0] - t) <= max_shift else t

    def next_start(
        self, project: EpisodeProject, track_id: str, threshold: float, *, audible: bool = False
    ) -> float | None:
        pos = bisect_left(self.starts, threshold)
        if pos >= len(self.starts):
            return None
        i = (self.first_audible if audible else self.first_live)[pos]
        return self.original_starts[i] if i < len(self.original_starts) else None

    def prev_end(self, threshold: float) -> float | None:
        pos = bisect_right(self.live_ends, threshold) - 1
        return self.live_ends[pos] if pos >= 0 else None

    def kept_word_overlaps(
        self, lo: float, hi: float, *, exclude_start: float, exclude_end: float
    ) -> bool:
        """True when a retained word not inside the excluded span overlaps ``[lo, hi]``.

        Words are looked up by the boundaries they place inside ``[lo, hi]``; the record
        just before ``lo`` covers a word that started earlier and runs across it.
        """
        first = max(0, bisect_left(self.retained, (lo, -math.inf, -math.inf)) - 1)
        last = bisect_right(self.retained, (hi, math.inf, math.inf))
        for _boundary, start, end in self.retained[first:last]:
            if start >= exclude_start - 1e-6 and end <= exclude_end + 1e-6:
                continue
            if start < hi and end > lo:
                return True
        return False

    def retained_view(self, exclude_start: float, exclude_end: float) -> _RetainedBoundaryView:
        return _RetainedBoundaryView(self.retained, exclude_start, exclude_end)

    def retained_boundaries(self, exclude_start: float, exclude_end: float) -> list[float]:
        return [
            boundary
            for boundary, start, end in self.retained
            if end <= exclude_start + 1e-6 or start >= exclude_end - 1e-6
        ]


@dataclass(frozen=True)
class _RetainedBoundaryView:
    records: tuple[tuple[float, float, float], ...]
    exclude_start: float
    exclude_end: float

    def distance(self, t: float) -> float:
        pos = bisect_left(self.records, (t, float("-inf"), float("-inf")))
        left, right = pos - 1, pos
        while left >= 0 or right < len(self.records):
            left_gap = t - self.records[left][0] if left >= 0 else float("inf")
            right_gap = self.records[right][0] - t if right < len(self.records) else float("inf")
            use_left = left_gap <= right_gap
            i = left if use_left else right
            boundary, start, end = self.records[i]
            if end <= self.exclude_start + 1e-6 or start >= self.exclude_end - 1e-6:
                return abs(t - boundary)
            if use_left:
                left -= 1
            else:
                right += 1
        return float("inf")


def _nearest_word_boundary(
    project: EpisodeProject,
    track_id: str,
    t: float,
    max_shift: float,
    word_index: CutWordIndex | None = None,
) -> float:
    if word_index is not None:
        return word_index.nearest_boundary(t, max_shift)
    tr = project.transcript_for_track(track_id)
    if not tr or not tr.words:
        return t
    boundaries: list[float] = []
    for w in tr.words:
        if not w.suppressed:
            boundaries.append(w.start)
            boundaries.append(w.end)
    in_window = [b for b in boundaries if abs(b - t) <= max_shift]
    if not in_window:
        return t
    return min(in_window, key=lambda b: abs(b - t))


def _retained_word_boundaries(
    project: EpisodeProject,
    track_id: str,
    *,
    exclude_start: float | None = None,
    exclude_end: float | None = None,
    word_index: CutWordIndex | None = None,
) -> list[float]:
    if word_index is not None and exclude_start is not None and exclude_end is not None:
        return word_index.retained_boundaries(exclude_start, exclude_end)
    tr = project.transcript_for_track(track_id)
    if not tr:
        return []
    bounds: list[float] = []
    for w in tr.words:
        if w.suppressed:
            continue
        if exclude_start is not None and exclude_end is not None:
            if w.end <= exclude_start + 1e-6 or w.start >= exclude_end - 1e-6:
                bounds.extend([w.start, w.end])
        else:
            bounds.extend([w.start, w.end])
    return sorted(bounds)


def _distance_to_nearest_boundary(
    t: float, boundaries: list[float] | _RetainedBoundaryView
) -> float:
    if isinstance(boundaries, _RetainedBoundaryView):
        return boundaries.distance(t)
    if not boundaries:
        return float("inf")
    at = bisect_left(boundaries, t)
    return min(abs(t - boundaries[i]) for i in (at - 1, at) if 0 <= i < len(boundaries))


def _enforce_word_margin(
    t: float,
    orig_t: float,
    boundaries: list[float] | _RetainedBoundaryView,
    margin_sec: float,
    max_shift: float,
) -> float:
    if isinstance(boundaries, _RetainedBoundaryView):
        # Every retained boundary has zero distance to itself, so the legacy
        # candidate search has no safe result when margin_sec is positive.
        return t if margin_sec <= 0 or boundaries.distance(t) >= margin_sec else orig_t
    if margin_sec <= 0 or not boundaries:
        return t
    if _distance_to_nearest_boundary(t, boundaries) >= margin_sec:
        return t
    lo = bisect_left(boundaries, orig_t - max_shift - 1e-9)
    hi = bisect_right(boundaries, orig_t + max_shift + 1e-9)
    candidates = boundaries[lo:hi]
    safe = [b for b in candidates if _distance_to_nearest_boundary(b, boundaries) >= margin_sec]
    if safe:
        return min(safe, key=lambda b: abs(b - orig_t))
    return orig_t

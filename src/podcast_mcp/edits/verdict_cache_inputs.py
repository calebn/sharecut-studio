"""Pure clip, word, and disk input helpers for :mod:`podcast_mcp.edits.verdict_cache`."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from itertools import accumulate
from typing import TYPE_CHECKING, Any, NamedTuple, TypeVar

from podcast_mcp.edits.cut_speech import LaneSourceExtent
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import ClipJoinMode, FadeCurve
from podcast_mcp.util.intervals import merge_intervals

if TYPE_CHECKING:
    from podcast_mcp.edits.cut_speech import SourceExtent
    from podcast_mcp.engines.session_timeline import _TrackIndex
    from podcast_mcp.models import Clip, EpisodeProject, Transcript, TranscriptWord


_KeyT = TypeVar("_KeyT")
_ExtentGroupKey = tuple[str, bool, str | None]


class _WordIndex(NamedTuple):
    words: tuple[TranscriptWord, ...]
    starts: tuple[float, ...]
    end_reach: tuple[float, ...]

    @classmethod
    def build(cls, words: Sequence[TranscriptWord]) -> _WordIndex:
        ordered = tuple(sorted(words, key=lambda word: word.start))
        return cls(
            ordered,
            tuple(word.start for word in ordered),
            tuple(accumulate((word.end for word in ordered), max)),
        )

    def overlapping(self, first: float, last: float) -> Iterator[TranscriptWord]:
        start = bisect_left(self.end_reach, first)
        stop = bisect_right(self.starts, last)
        return (word for word in self.words[start:stop] if word.end >= first)


class _KeptWordIndex(NamedTuple):
    by_start: tuple[TranscriptWord, ...]
    by_end: tuple[TranscriptWord, ...]
    starts: tuple[float, ...]
    ends: tuple[float, ...]


def _word_index(transcript: Transcript) -> _WordIndex:
    return transcript.memoize_words(
        "_verdict_word_index", lambda: _WordIndex.build(transcript.words)
    )


def _kept_word_index(transcript: Transcript) -> _KeptWordIndex:
    def build() -> _KeptWordIndex:
        index = _word_index(transcript)
        by_start = tuple(word for word in index.words if not word.ignored and not word.suppressed)
        by_end = tuple(sorted(by_start, key=lambda word: word.end))
        return _KeptWordIndex(
            by_start,
            by_end,
            tuple(word.start for word in by_start),
            tuple(word.end for word in by_end),
        )

    return transcript.memoize_words("_verdict_kept_words", build)


def _words_near(project: EpisodeProject) -> Callable[[str, str | None, float, float], Any]:
    """A lookup of a source's words overlapping [first, last], bisected on the sorted words."""
    index: dict[tuple[str, str | None], _WordIndex | None] = {}

    def near(track_id: str, source_id: str | None, first: float, last: float) -> list[Any] | None:
        if (track_id, source_id) not in index:
            transcript = project.transcript_for_source(track_id, source_id)
            index[track_id, source_id] = _word_index(transcript) if transcript else None
        found = index[track_id, source_id]
        if found is None:
            return None
        return [word.model_dump(mode="json") for word in found.overlapping(first, last)]

    return near


def _span_source_windows(
    indexes: Sequence[_TrackIndex | None], lo: float, hi: float
) -> list[tuple[float, float]]:
    """Source intervals covered by ``indexes`` inside timeline ``[lo, hi]`` (padded for _EPS)."""
    if hi <= lo:
        return []
    q_lo, q_hi = lo - 2e-6, hi + 2e-6
    windows: list[tuple[float, float]] = []
    for idx in indexes:
        if idx is None:
            continue
        for span in idx.candidates_timeline(q_lo, q_hi):
            tl_a = max(q_lo, span.timeline_start)
            tl_b = min(q_hi, span.timeline_end)
            if tl_b > tl_a:
                a = span.source_at(tl_a)
                b = span.source_at(tl_b)
                windows.append((min(a, b) - 1e-4, max(a, b) + 1e-4))
    return merge_intervals(windows) if len(windows) > 1 else windows


def _group_windows(
    project: EpisodeProject,
    timeline: SessionTimeline,
    key: _ExtentGroupKey,
    lo: float,
    hi: float,
    selected_sids: dict[str, set[str | None]],
    equiv_sids: dict[tuple[str, str | None], frozenset[str | None]],
) -> list[tuple[float, float]]:
    tid, is_lane, sid = key
    if is_lane:
        if tid not in selected_sids:
            selected_sids[tid] = {c.source_id for c in clips_for_track(project, tid)}
        sids = selected_sids[tid]
        if not sids:
            return []
        return _span_source_windows([timeline._selected_index(tid, s) for s in sids], lo, hi)
    if (tid, sid) not in equiv_sids:
        equiv_sids[tid, sid] = timeline.equivalent_source_ids(tid, sid)
    idx = timeline._placements_index(tid, equiv_sids[tid, sid])
    if idx is None:
        return [(lo - 2e-6, hi + 2e-6)] if hi > lo else []
    return _span_source_windows([idx], lo, hi)


def _window_extent_candidates(
    project: EpisodeProject,
    timeline: SessionTimeline,
    items: Iterable[tuple[_KeyT, SourceExtent]],
    lo: float,
    hi: float,
) -> Iterator[tuple[_KeyT, str, SourceExtent]]:
    grouped: dict[_ExtentGroupKey, list[tuple[_KeyT, SourceExtent]]] = {}
    for item_key, ext in items:
        gkey: _ExtentGroupKey = (
            (ext.track_id, True, None)
            if isinstance(ext, LaneSourceExtent)
            else (ext.track_id, False, ext.source_id)
        )
        grouped.setdefault(gkey, []).append((item_key, ext))
    selected_sids: dict[str, set[str | None]] = {}
    equiv_sids: dict[tuple[str, str | None], frozenset[str | None]] = {}
    for gkey, group_items in grouped.items():
        windows = _group_windows(project, timeline, gkey, lo, hi, selected_sids, equiv_sids)
        if not windows:
            continue
        tid = gkey[0]
        if len(windows) == 1:
            r_lo, r_hi = windows[0]
            for item_key, ext in group_items:
                if ext.end > r_lo and ext.start < r_hi:
                    yield item_key, tid, ext
        else:
            for item_key, ext in group_items:
                if any(ext.end > r_lo and ext.start < r_hi for r_lo, r_hi in windows):
                    yield item_key, tid, ext


def cuts_overlapping_window(
    project: EpisodeProject,
    batch: Mapping[str, SourceExtent],
    edit_id: str,
    lo: float,
    hi: float,
    chosen_fn: Callable[..., list[tuple[float, float]]],
) -> frozenset[str]:
    """Ids of ``batch`` extents (other than ``edit_id``) mapped into ``[lo, hi)``."""
    timeline = SessionTimeline(project, frozen=True)
    items = ((cid, ext) for cid, ext in batch.items() if cid != edit_id)
    return frozenset(
        cid
        for cid, tid, ext in _window_extent_candidates(project, timeline, items, lo, hi)
        if chosen_fn(project, tid, (ext,), lo, hi, timeline)
    )


def chosen_by_track_in_window(
    project: EpisodeProject,
    track_ids: Sequence[str],
    batch: Sequence[SourceExtent],
    lo: float,
    hi: float,
    chosen_fn: Callable[..., list[tuple[float, float]]],
    timeline: SessionTimeline | None = None,
) -> dict[str, list[tuple[float, float]]]:
    """Per-track timeline intervals of ``batch`` extents overlapping ``[lo, hi)``."""
    tl = SessionTimeline(project, frozen=True) if timeline is None else timeline
    present_tracks = {ext.track_id for ext in batch}
    by_track: dict[str, list[SourceExtent]] = {
        tid: [] for tid in track_ids if tid in present_tracks
    }
    if not by_track:
        return {}
    items = ((idx, ext) for idx, ext in enumerate(batch) if ext.track_id in by_track)
    for _, tid, ext in _window_extent_candidates(project, tl, items, lo, hi):
        by_track[tid].append(ext)
    return {
        tid: chosen_fn(project, tid, exts, lo, hi, tl) if exts else []
        for tid, exts in by_track.items()
    }


def _outside_ramps(
    clip: Any, near: Callable[..., Any], opens: bool, closes: bool
) -> list[Any] | None:
    """The fade ends of a clip lying outside the window, on the source clock, with their words."""

    def edge(at: float, fade_ms: int) -> list[Any]:
        return [at, fade_ms, near(clip.track_id, clip.source_id, *_ramp_word_range(at, fade_ms))]

    ramp_in, ramp_out = _outside_ramp_edges(clip, opens, closes)
    if not (ramp_in or ramp_out):
        return None
    in_curve = [] if clip.fade_in_curve is FadeCurve.LINEAR else [clip.fade_in_curve.value]
    out_curve = [] if clip.fade_out_curve is FadeCurve.LINEAR else [clip.fade_out_curve.value]
    return [
        clip.track_id,
        clip.source_id,
        [*edge(clip.source_start, clip.fade_in_ms), clip.join_in_mode.value, *in_curve]
        if ramp_in
        else None,
        [*edge(clip.source_end, clip.fade_out_ms), *out_curve] if ramp_out else None,
        *([clip.gain_db] if clip.gain_db else []),
    ]


def _outside_ramp_edges(clip: Clip, opens: bool, closes: bool) -> tuple[bool, bool]:
    # A non-fade join is hashed with the in-edge: it is a ramp the check assesses too.
    return (
        opens and (bool(clip.fade_in_ms) or clip.join_in_mode != ClipJoinMode.FADE),
        closes and bool(clip.fade_out_ms),
    )


def _ramp_word_range(at: float, fade_ms: int) -> tuple[float, float]:
    return at - fade_ms / 1000 - 1, at + fade_ms / 1000 + 1

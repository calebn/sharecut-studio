"""Read-only overlap report: time-overlapping word pairs across tracks with text-match hints."""

from __future__ import annotations

from bisect import bisect_left
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.analysis_policy import AnalysisPolicy
from podcast_mcp.engines.audio_audit import compute_word_audibility_map
from podcast_mcp.engines.lane_words import (
    WordKey,
    project_lane_transcripts,
    transcript_word_key,
    word_key,
)
from podcast_mcp.models import EpisodeProject, TranscriptWord
from podcast_mcp.util.progress import ProgressReporter
from podcast_mcp.util.wer import normalize_token


@dataclass(frozen=True)
class _ClockWord:
    """A word with its start and end on the session clock (``LaneTranscript``)."""

    key: WordKey
    word: TranscriptWord
    start: float
    end: float


def _word_excluded(
    w: TranscriptWord,
    key: WordKey,
    is_suppressed: Callable[[WordKey], bool] | None,
    include_suppressed_bleed: bool,
) -> bool:
    """Whether ``w`` should be left out of overlap pairs.

    An explicit ``is_suppressed`` callback (e.g. reconcile's acoustic verdict) decides on
    its own. Otherwise ``ignored`` words are always excluded, and stored ``suppressed``
    words are excluded unless ``include_suppressed_bleed`` asks to keep unlocked
    reconciled ``bleed`` words visible (e.g. for cross-track precorrect).
    """
    if is_suppressed is not None:
        return is_suppressed(key)
    if w.ignored:
        return True
    if not w.suppressed:
        return False
    return not (
        include_suppressed_bleed and w.audibility_status == "bleed" and not w.audibility_locked
    )


@dataclass(frozen=True, slots=True)
class _OverlapIndex:
    """Segment tree over sorted track-B word starts for fast interval overlap queries."""

    words: list[_ClockWord]
    starts: list[tuple[float, int]]
    start_times: list[float]
    capacity: int
    max_ends: list[float]

    @classmethod
    def build(cls, words: list[_ClockWord]) -> _OverlapIndex:
        starts = sorted((cw.start, pos) for pos, cw in enumerate(words))
        start_times = [start for start, _pos in starts]
        capacity = 1 << (max(1, len(starts)) - 1).bit_length()
        max_ends = [float("-inf")] * (2 * capacity)
        for order, (_start, pos) in enumerate(starts):
            max_ends[capacity + order] = words[pos].end
        for node in range(capacity - 1, 0, -1):
            max_ends[node] = max(max_ends[2 * node], max_ends[2 * node + 1])
        return cls(
            words=words,
            starts=starts,
            start_times=start_times,
            capacity=capacity,
            max_ends=max_ends,
        )

    def overlapping(self, word: _ClockWord) -> list[_ClockWord]:
        stop = bisect_left(self.start_times, word.end)
        candidates: list[int] = []
        pending = [(1, 0, self.capacity)]
        while pending:
            node, lo, hi = pending.pop()
            if lo >= stop or self.max_ends[node] <= word.start:
                continue
            if hi - lo == 1:
                candidates.append(self.starts[lo][1])
                continue
            mid = (lo + hi) // 2
            pending.append((node * 2 + 1, mid, hi))
            pending.append((node * 2, lo, mid))
        return [self.words[pos] for pos in sorted(candidates)]


def _collect_clock_words(
    project: EpisodeProject,
    *,
    start_sec: float | None,
    end_sec: float | None,
    is_suppressed: Callable[[WordKey], bool] | None,
    include_suppressed_bleed: bool,
) -> dict[str, list[_ClockWord]]:
    by_track: dict[str, list[_ClockWord]] = {}
    for lane in project_lane_transcripts(project):
        tr = lane.transcript
        words = by_track.setdefault(tr.track_id, [])
        for i, w in enumerate(tr.words):
            key = transcript_word_key(tr, i)
            if _word_excluded(w, key, is_suppressed, include_suppressed_bleed):
                continue
            span = lane.session_span(w.start, w.end)
            if span is None:
                continue
            start, end = span
            if start_sec is not None and start < start_sec:
                continue
            if end_sec is not None and start >= end_sec:
                continue
            words.append(_ClockWord(key, w, start, end))
    return by_track


def _overlap_pair_row(
    tid_a: str,
    a: _ClockWord,
    tid_b: str,
    b: _ClockWord,
    audibility_by_key: Mapping[WordKey, dict[str, Any]],
) -> dict[str, Any] | None:
    if a.start >= b.end or b.start >= a.end:
        return None
    overlap = min(a.end, b.end) - max(a.start, b.start)
    if overlap <= 0:
        return None
    w_a, w_b = a.word, b.word
    tok_a = normalize_token(w_a.text)
    tok_b = normalize_token(w_b.text)
    row_a = audibility_by_key.get(a.key, {})
    row_b = audibility_by_key.get(b.key, {})
    return {
        "track_a": tid_a,
        "source_a": a.key[1],
        "word_index_a": a.key[2],
        "text_a": w_a.text,
        "start_a": w_a.start,
        "end_a": w_a.end,
        "status_a": row_a.get("audibility_status"),
        "track_b": tid_b,
        "source_b": b.key[1],
        "word_index_b": b.key[2],
        "text_b": w_b.text,
        "start_b": w_b.start,
        "end_b": w_b.end,
        "session_start_a": a.start,
        "session_start_b": b.start,
        "status_b": row_b.get("audibility_status"),
        "overlap_sec": round(overlap, 3),
        "text_match": tok_a == tok_b and bool(tok_a),
        "rms_a_db": row_a.get("own_rms_db"),
        "rms_b_db": row_b.get("own_rms_db"),
    }


def overlap_duplicate_report(
    project: EpisodeProject,
    *,
    start_sec: float | None = None,
    end_sec: float | None = None,
    policy: AnalysisPolicy | None = None,
    progress: ProgressReporter | None = None,
    audibility: list[dict[str, Any]] | None = None,
    is_suppressed: Callable[[WordKey], bool] | None = None,
    include_suppressed_bleed: bool = False,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """Read-only: time-overlapping word pairs across tracks with text match hints.

    ``audibility`` is this project's ``compute_word_audibility_map`` when the caller already
    has it. ``is_suppressed(word_key)`` says which words to leave out of the pairs; the
    default reads each word's stored ``suppressed`` flag (keeping unlocked reconciled
    ``bleed`` words when ``include_suppressed_bleed=True``), and reconcile passes its own
    acoustic verdict so the pairs reflect the state it is about to write.

    Every recording placed on a lane takes part, each word named by its ``WordKey``
    (``source_a``/``source_b`` with ``word_index_a``/``word_index_b``) and compared on
    the session clock (``session_start_a``/``session_start_b``).
    """
    pol = policy or AnalysisPolicy.from_defaults(defaults=defaults)
    rows = (
        compute_word_audibility_map(project, policy=pol, progress=progress, defaults=defaults)
        if audibility is None
        else audibility
    )
    audibility_by_key = {word_key(row): row for row in rows}
    by_track = _collect_clock_words(
        project,
        start_sec=start_sec,
        end_sec=end_sec,
        is_suppressed=is_suppressed,
        include_suppressed_bleed=include_suppressed_bleed,
    )
    pairs: list[dict[str, Any]] = []
    track_ids = sorted(by_track)
    for ai, tid_a in enumerate(track_ids):
        for tid_b in track_ids[ai + 1 :]:
            # Preserve transcript order for equal-start output while excluding
            # words whose start or end cannot intersect the current A word.
            index_b = _OverlapIndex.build(by_track[tid_b])
            for a in by_track[tid_a]:
                for b in index_b.overlapping(a):
                    pair = _overlap_pair_row(tid_a, a, tid_b, b, audibility_by_key)
                    if pair is not None:
                        pairs.append(pair)

    pairs.sort(key=lambda p: (p["session_start_a"], p["track_a"]))
    return {
        "pair_count": len(pairs),
        "text_match_count": sum(1 for p in pairs if p["text_match"]),
        "pairs": pairs,
    }

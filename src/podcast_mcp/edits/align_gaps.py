"""Turn-taking offset search: gap scoring, late joiners and the silence-midpoint refine."""

from __future__ import annotations

import itertools
import logging
from bisect import bisect_left
from collections.abc import Callable
from dataclasses import dataclass

from podcast_mcp.engines.transcript_align import (
    TurnTakingScorer,
    WordToken,
    offset_turn_taking_score,
    raise_if_cancelled,
    speech_intervals,
)

log = logging.getLogger(__name__)


MIN_OWN_SPEECH_ISLANDS = 3
CLEARLY_BETTER_SCORE_MARGIN = 2.0
WEAK_OFFSET_CAP_SEC = 2.0
UTTERANCE_MERGE_GAP_SEC = 2.5  # merge close islands into one first utterance
LATE_JOIN_SILENCE_PAD_SEC = 0.3
LATE_JOIN_MIN_LEAD_SEC = 2.0  # first island must start after leading file silence
SILENCE_REFINE_WINDOW_SEC = 2.0
SILENCE_REFINE_STEP_SEC = 0.05
SILENCE_REFINE_MAX_DRIFT_SEC = 0.3  # keep candidate when silence-mid wanders farther


@dataclass
class GapScore:
    offset_sec: float
    overlap_sec: float
    overlap_at_zero_sec: float
    method: str
    score: float = 0.0


def gap_offset_coarse_fine(
    reference: list[tuple[float, float]],
    source: list[tuple[float, float]],
    *,
    max_offset_sec: float = 120.0,
    coarse_step: float = 0.5,
    fine_step: float = 0.02,
    fine_window: float = 1.0,
    prior_offset: float = 0.0,
    require_clear_over_prior: bool = False,
    cancel_check: Callable[[], bool] | None = None,
) -> GapScore:
    if not reference or not source:
        return GapScore(0.0, 0.0, 0.0, method="gaps_empty")

    coarse = offset_turn_taking_score(
        reference,
        source,
        max_offset_sec=max_offset_sec,
        step_sec=coarse_step,
        cancel_check=cancel_check,
    )
    center = coarse.offset_sec
    lo = max(-max_offset_sec, center - fine_window)
    hi = min(max_offset_sec, center + fine_window)
    best_offset = center
    best_score = float("-inf")
    best_overlap = coarse.overlap_sec
    at_zero = coarse.overlap_at_zero_sec
    scorer = TurnTakingScorer(reference, source)
    n_steps = max(0, round((hi - lo) / fine_step))
    for i in range(n_steps + 1):
        raise_if_cancelled(cancel_check)
        offset = lo + i * fine_step
        score, both = scorer.score(offset)
        if score > best_score:
            best_score = score
            best_offset = offset
            best_overlap = both

    score_at_prior, overlap_at_prior = scorer.score(prior_offset)
    if require_clear_over_prior and best_score < score_at_prior + CLEARLY_BETTER_SCORE_MARGIN:
        log.debug(
            "gap_offset prior win offset=%.3f score=%.2f (coarse=%.3f refined=%.3f)",
            prior_offset,
            score_at_prior,
            center,
            best_offset,
        )
        return GapScore(
            offset_sec=prior_offset,
            overlap_sec=overlap_at_prior,
            overlap_at_zero_sec=at_zero,
            method="gaps_prior",
            score=score_at_prior,
        )

    log.debug(
        "gap_offset coarse=%.3f refined=%.3f score=%.2f max_offset=%.3f",
        center,
        best_offset,
        best_score,
        max_offset_sec,
    )
    return GapScore(
        offset_sec=best_offset,
        overlap_sec=best_overlap,
        overlap_at_zero_sec=at_zero,
        method="gaps",
        score=best_score,
    )


def _first_utterance_from_intervals(
    intervals: list[tuple[float, float]],
    *,
    max_gap_sec: float = UTTERANCE_MERGE_GAP_SEC,
) -> tuple[float, float] | None:
    """Start/end of the first speech cluster (islands merged while gap <= max_gap_sec)."""
    if not intervals:
        return None
    start = float(intervals[0][0])
    end = float(intervals[0][1])
    for s, e in intervals[1:]:
        if float(s) - end > max_gap_sec:
            break
        end = float(e)
    return start, end


def first_utterance_span(
    tokens: list[WordToken],
    *,
    max_gap_sec: float = UTTERANCE_MERGE_GAP_SEC,
) -> tuple[float, float] | None:
    """Start/end of the first speech cluster (islands merged while gap <= max_gap_sec)."""
    return _first_utterance_from_intervals(
        speech_intervals(tokens),
        max_gap_sec=max_gap_sec,
    )


def first_utterance_end(
    tokens: list[WordToken],
    *,
    max_gap_sec: float = UTTERANCE_MERGE_GAP_SEC,
) -> float | None:
    """End of the first speech cluster (islands merged while gap <= max_gap_sec)."""
    span = first_utterance_span(tokens, max_gap_sec=max_gap_sec)
    return None if span is None else span[1]


def late_join_offset(
    reference: list[tuple[float, float]],
    source: list[tuple[float, float]],
    *,
    max_offset_sec: float,
    utterance_gap_sec: float = UTTERANCE_MERGE_GAP_SEC,
    pad_sec: float = LATE_JOIN_SILENCE_PAD_SEC,
    min_lead_sec: float = LATE_JOIN_MIN_LEAD_SEC,
    fine_step: float = 0.02,
    cancel_check: Callable[[], bool] | None = None,
) -> tuple[float | None, str | None]:
    """Park first real speech in a host silence long enough to hold it.

    Candidate delay = silence midpoint - utterance center (or silence start if
    mid would overhang). Accept only when turn-taking clearly beats identity and
    the offset is inside the bound (not a search wall).
    """
    if not reference or not source:
        return None, None
    utterance = _first_utterance_from_intervals(source, max_gap_sec=utterance_gap_sec)
    if utterance is None:
        return None, None
    u_start, u_end = utterance
    if u_start < min_lead_sec:
        return None, None
    u_dur = u_end - u_start
    u_center = (u_start + u_end) / 2.0
    session_end = max(reference[-1][1], u_end + max_offset_sec) + 30.0
    silences = [
        (s, e)
        for s, e in host_silences(reference, session_end=session_end)
        if (e - s) >= u_dur + pad_sec
    ]
    if not silences:
        return None, None

    scorer = TurnTakingScorer(reference, source)
    score_0 = scorer.score(0.0)[0]
    best_off: float | None = None
    best_score = score_0
    best_detail: str | None = None

    for sil_s, sil_e in silences:
        raise_if_cancelled(cancel_check)
        mid = (sil_s + sil_e) / 2.0
        cand = mid - u_center
        placed_s = u_start + cand
        placed_e = u_end + cand
        if placed_s < sil_s - 1e-6 or placed_e > sil_e + 1e-6:
            cand = sil_s + pad_sec - u_start
            placed_s = u_start + cand
            placed_e = u_end + cand
            if placed_e > sil_e + pad_sec + 1e-6:
                continue
        if abs(cand) <= WEAK_OFFSET_CAP_SEC:
            continue
        if abs(cand) > max_offset_sec + 1e-9:
            continue
        if abs(cand) >= max_offset_sec - fine_step:
            continue
        score = scorer.score(cand)[0]
        sm = silence_midpoint_score(reference, source, cand)
        ranked = score if sm == float("-inf") else score + 0.05 * sm
        if ranked > best_score:
            best_score = ranked
            best_off = cand
            best_detail = (
                f"first utterance [{u_start:.2f},{u_end:.2f}] into "
                f"host silence [{sil_s:.2f},{sil_e:.2f}]"
            )

    if best_off is None:
        return None, None
    pure = scorer.score(best_off)[0]
    if pure < score_0 + CLEARLY_BETTER_SCORE_MARGIN:
        return None, (
            f"late-join {best_off:+.2f}s not clearly better than identity "
            f"({pure:.1f} vs {score_0:.1f})"
        )
    return best_off, best_detail


def host_silences(
    host_iv: list[tuple[float, float]],
    *,
    session_end: float | None = None,
) -> list[tuple[float, float]]:
    if not host_iv:
        return []
    sil: list[tuple[float, float]] = []
    if host_iv[0][0] > 0.05:
        sil.append((0.0, host_iv[0][0]))
    for (_s0, e0), (s1, _e1) in itertools.pairwise(host_iv):
        if s1 > e0:
            sil.append((e0, s1))
    end = session_end if session_end is not None else host_iv[-1][1] + 30.0
    if end > host_iv[-1][1]:
        sil.append((host_iv[-1][1], end))
    return sil


def silence_midpoint_score(
    reference: list[tuple[float, float]],
    source: list[tuple[float, float]],
    offset_sec: float,
    *,
    max_silence_sec: float = 12.0,
) -> float:
    """Higher when source island centers sit near host-silence midpoints.

    Crosstalk is allowed: centers may land near silence mids even when gaps are
    slightly negative after a coarse place (scored via nearest silence).
    """
    sil = [(s, e) for s, e in host_silences(reference) if 0.15 <= (e - s) <= max_silence_sec]
    if not sil or not source:
        return float("-inf")
    mids = [(s + e) / 2.0 for s, e in sil]
    half = [max((e - s) / 2.0, 0.1) for s, e in sil]
    in_sil = 0
    errs: list[float] = []
    for s, e in source:
        center = (s + e) / 2.0 + offset_sec
        right = bisect_left(mids, center)
        best_i = min(right, len(mids) - 1)
        if best_i and abs(mids[best_i - 1] - center) <= abs(mids[best_i] - center):
            best_i -= 1
        best_d = abs(mids[best_i] - center)
        sil_s, sil_e = sil[best_i]
        if sil_s <= center <= sil_e:
            in_sil += 1
            errs.append(best_d / half[best_i])
        else:
            outside = min(abs(center - sil_s), abs(center - sil_e))
            errs.append(1.0 + outside)
    errs.sort()
    med = errs[len(errs) // 2]
    return float(in_sil) * 3.0 - med * 8.0 - 0.01 * abs(offset_sec)


def refine_offset_silence_midpoint(
    reference: list[tuple[float, float]],
    source: list[tuple[float, float]],
    center_sec: float,
    *,
    window_sec: float = SILENCE_REFINE_WINDOW_SEC,
    step_sec: float = SILENCE_REFINE_STEP_SEC,
    max_offset_sec: float | None = None,
    max_drift_sec: float | None = SILENCE_REFINE_MAX_DRIFT_SEC,
    cancel_check: Callable[[], bool] | None = None,
) -> tuple[float, str | None]:
    """Local ±window refine maximizing silence-midpoint fit (crosstalk-tolerant).

    When ``max_drift_sec`` is set, discard a refine that wanders farther from
    ``center_sec`` (keeps late-join candidates within a few hundred ms).
    """
    if not reference or not source:
        return center_sec, None
    lo = center_sec - window_sec
    hi = center_sec + window_sec
    if max_offset_sec is not None:
        lo = max(-max_offset_sec, lo)
        hi = min(max_offset_sec, hi)
    best = center_sec
    best_score = silence_midpoint_score(reference, source, center_sec)
    n = max(0, round((hi - lo) / step_sec))
    for i in range(n + 1):
        raise_if_cancelled(cancel_check)
        off = lo + i * step_sec
        score = silence_midpoint_score(reference, source, off)
        if score > best_score:
            best_score = score
            best = off
    if abs(best - center_sec) < step_sec / 2:
        return center_sec, None
    if max_drift_sec is not None and abs(best - center_sec) > max_drift_sec:
        return center_sec, None
    return best, f"silence-mid refine {center_sec:+.2f}→{best:+.2f}s"


def _with_silence_refine(
    union: list[tuple[float, float]],
    own_iv: list[tuple[float, float]],
    offset: float,
    detail: str,
    *,
    max_offset: float,
    cancel_check: Callable[[], bool] | None = None,
) -> tuple[float, str]:
    refined, refine_detail = refine_offset_silence_midpoint(
        union,
        own_iv,
        offset,
        max_offset_sec=max_offset,
        cancel_check=cancel_check,
    )
    if refine_detail:
        detail = f"{detail}; {refine_detail}"
    return refined, detail


def _gap_is_confident(
    gap: GapScore,
    *,
    max_offset: float,
    fine_step: float,
    n_islands: int,
) -> tuple[bool, str]:
    """Whether gap occupancy is trustworthy enough for the applied offset."""
    if gap.method in {"gaps_empty", "gaps_prior"}:
        return abs(gap.offset_sec) <= WEAK_OFFSET_CAP_SEC, gap.method
    if abs(gap.offset_sec) >= max_offset - fine_step:
        return False, "wall"
    if n_islands < MIN_OWN_SPEECH_ISLANDS and abs(gap.offset_sec) > WEAK_OFFSET_CAP_SEC:
        return False, "weak_islands"
    return True, "ok"

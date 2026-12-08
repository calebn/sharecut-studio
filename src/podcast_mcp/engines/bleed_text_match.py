from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from statistics import median
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.analysis_policy import AnalysisPolicy
from podcast_mcp.engines.asr_timing import word_duration_is_anomalous
from podcast_mcp.engines.audio_audit import compute_word_audibility_map
from podcast_mcp.engines.bleed_echo import EchoPairProfile
from podcast_mcp.engines.lane_words import WordKey, lane_transcripts, transcript_word_key, word_key
from podcast_mcp.engines.overlap_report import overlap_duplicate_report
from podcast_mcp.models import EpisodeProject, TranscriptWord
from podcast_mcp.util.progress import ProgressReporter
from podcast_mcp.util.wer import normalize_token

# Where the bleed mic's ASR copy of a source word can land relative to the source word.
# The lag is estimated from identical-text twins when there are enough of them; the
# tolerance covers ASR onset error plus the jitter of a network-delayed track
# (measured on the lab tape: twins at -150 ms with 30-40 ms spread, #774).
ECHO_TWIN_MAX_LAG_SEC = 0.5
ECHO_TWIN_TOLERANCE_SEC = 0.15
ECHO_TWIN_MIN_TWINS = 6
_TWIN_BIN_SEC = 0.05


@dataclass(frozen=True)
class EchoTwinPath:
    """One directed bleed path in the transcript's time: the bleed mic's copy of a
    source word starts ``lag_sec`` after the source word (negative when the source's
    own track is delayed, as a Zoom participant's stream is against the host's mic)."""

    source_track_id: str
    bleed_track_id: str
    lag_sec: float
    tolerance_sec: float = ECHO_TWIN_TOLERANCE_SEC
    twins: int = 0
    two_way: bool = False
    # Two recorders' clocks run apart (50 to 100 ppm is 0.18 to 0.36 s over an hour), so a
    # measured path's lag walks: ``lag_sec`` holds at ``anchor_sec`` and moves by
    # ``drift_ppm`` microseconds per second from there (#5589). Both stay 0 for a steady lag.
    drift_ppm: float = 0.0
    anchor_sec: float = 0.0

    def lag_at(self, source_start: float) -> float:
        """The path's lag for a source word starting at ``source_start`` (session clock)."""
        return self.lag_sec + self.drift_ppm * 1e-6 * (source_start - self.anchor_sec)

    def is_twin(self, source_start: float, bleed_start: float) -> bool:
        return abs((bleed_start - source_start) - self.lag_at(source_start)) <= self.tolerance_sec


@dataclass(frozen=True)
class _LaneWord:
    """A lane's word with its start on the session clock."""

    key: WordKey
    word: TranscriptWord
    start: float


def _lane_words(project: EpisodeProject, track_id: str) -> list[_LaneWord]:
    """Every placed recording's words on a lane, each start on the session clock."""
    out: list[_LaneWord] = []
    for lane in lane_transcripts(project, track_id):
        for i, w in enumerate(lane.transcript.words):
            if (span := lane.session_span(w.start, w.end)) is not None:
                out.append(_LaneWord(transcript_word_key(lane.transcript, i), w, span[0]))
    return out


def _twin_deltas(
    source_words: list[_LaneWord],
    bleed_words: list[_LaneWord],
    *,
    drift_ppm: float = 0.0,
    anchor_sec: float = 0.0,
) -> list[float]:
    """``bleed.start - source.start`` for every identical-text pair within the search lag.

    With ``drift_ppm`` each delta is taken back along the drift line to ``anchor_sec``, so
    twins an hour apart fall in one bin and the search lag bounds the lag at the anchor.
    """
    slope = drift_ppm * 1e-6
    by_token: dict[str, list[float]] = defaultdict(list)
    for lw in source_words:
        if tok := normalize_token(lw.word.text):
            by_token[tok].append(lw.start)
    deltas: list[float] = []
    for lw in bleed_words:
        for start in by_token.get(normalize_token(lw.word.text), ()):
            d = lw.start - start - slope * (start - anchor_sec)
            if abs(d) <= ECHO_TWIN_MAX_LAG_SEC:
                deltas.append(d)
    return deltas


def echo_twin_path(project: EpisodeProject, profile: EchoPairProfile) -> EchoTwinPath:
    """The transcript-side lag of a measured bleed path.

    With at least ``ECHO_TWIN_MIN_TWINS`` identical-text twins the lag is the median
    delta around their densest 50 ms bin; with fewer, the acoustic lag stands in. A
    measured clock drift (``profile.drift_ppm``, with the second ``lag_at_sec`` where
    ``lag_ms`` holds) carries into the path either way, so the lag follows the line and
    stays within tolerance over a long episode (#5589).
    """
    anchor = profile.lag_at_sec
    ppm = profile.drift_ppm if anchor is not None and round(profile.drift_ppm) != 0 else 0.0
    anchor_sec = anchor if anchor is not None and ppm else 0.0
    deltas = _twin_deltas(
        _lane_words(project, profile.source_track_id),
        _lane_words(project, profile.bleed_track_id),
        drift_ppm=ppm,
        anchor_sec=anchor_sec,
    )
    if len(deltas) < ECHO_TWIN_MIN_TWINS:
        lag = (profile.lag_ms or 0.0) / 1000.0
        return EchoTwinPath(
            profile.source_track_id,
            profile.bleed_track_id,
            lag,
            twins=0,
            drift_ppm=ppm,
            anchor_sec=anchor_sec,
        )
    bins = Counter(round(d / _TWIN_BIN_SEC) for d in deltas)
    center = bins.most_common(1)[0][0] * _TWIN_BIN_SEC
    near = [d for d in deltas if abs(d - center) <= ECHO_TWIN_TOLERANCE_SEC]
    return EchoTwinPath(
        profile.source_track_id,
        profile.bleed_track_id,
        median(near),
        twins=len(near),
        drift_ppm=ppm,
        anchor_sec=anchor_sec,
    )


def echo_twin_paths(
    project: EpisodeProject, profiles: Iterable[EchoPairProfile]
) -> list[EchoTwinPath]:
    """One transcript-lag path per directed bleed pair, one-way or two-way (#5629).

    Two-way room pairs carry ``two_way=True`` so :func:`_echo_twin_losers` enforces
    acoustic dominance before suppressing a delayed copy, preserving simultaneous crosstalk.
    """
    directed = {(p.source_track_id, p.bleed_track_id): p for p in profiles}
    return [
        replace(echo_twin_path(project, p), two_way=(bld, src) in directed)
        for (src, bld), p in directed.items()
    ]


def _audibility_score(status: str | None) -> int:
    if status == "audible":
        return 3
    if status == "deferred":
        return 2
    if status == "bleed":
        return 1
    if status == "inaudible":
        return 0
    return 1


def _pair_has_anomalous_duration(
    project: EpisodeProject,
    pair: dict[str, Any],
    policy: AnalysisPolicy,
) -> bool:
    for side in ("a", "b"):
        w = pair_word(project, pair_word_key(pair, side))
        if w is not None and word_duration_is_anomalous(
            w.end - w.start, policy.max_word_audibility_sec
        ):
            return True
    return False


def pair_word_key(pair: dict[str, Any], side: str) -> WordKey:
    """The word on side ``"a"`` or ``"b"`` of an ``overlap_duplicate_report`` pair."""
    return (pair[f"track_{side}"], pair[f"source_{side}"], pair[f"word_index_{side}"])


def pair_word(project: EpisodeProject, key: WordKey) -> TranscriptWord | None:
    tid, source_id, i = key
    tr = project.transcript_by_key((tid, source_id))
    return tr.words[i] if tr is not None and i < len(tr.words) else None


def _word_confidence(project: EpisodeProject, key: WordKey) -> float:
    w = pair_word(project, key)
    return w.confidence if w is not None and w.confidence is not None else 1.0


def _pick_text_match_winner(
    pair: dict[str, Any],
    *,
    margin: float = 0.15,
) -> str:
    score_a = _audibility_score(pair.get("status_a"))
    score_b = _audibility_score(pair.get("status_b"))
    conf_a = pair.get("confidence_a", 1.0)
    conf_b = pair.get("confidence_b", 1.0)
    total_a = score_a + conf_a
    total_b = score_b + conf_b
    if abs(total_a - total_b) >= margin:
        return pair["track_a"] if total_a > total_b else pair["track_b"]

    rms_a = pair.get("rms_a_db")
    rms_b = pair.get("rms_b_db")
    if rms_a is not None and rms_b is not None and abs(rms_a - rms_b) >= 0.5:
        return pair["track_a"] if rms_a > rms_b else pair["track_b"]

    if conf_a != conf_b:
        return pair["track_a"] if conf_a > conf_b else pair["track_b"]

    return pair["track_a"]


def _overlap_pair_loser(
    project: EpisodeProject,
    pair: dict[str, Any],
    *,
    policy: AnalysisPolicy,
    is_suppressed: Callable[[WordKey], bool] | None,
    seen: set[WordKey],
) -> dict[str, Any] | None:
    if float(pair.get("overlap_sec", 0)) < policy.bleed_text_match_min_overlap_sec:
        return None
    if _pair_has_anomalous_duration(project, pair, policy):
        return None
    min_dom = policy.bleed_text_match_min_dominance_db
    rms_a, rms_b = pair.get("rms_a_db"), pair.get("rms_b_db")
    if (
        min_dom is not None
        and rms_a is not None
        and rms_b is not None
        and abs(rms_a - rms_b) < min_dom
    ):
        return None
    enriched = {
        **pair,
        "confidence_a": _word_confidence(project, pair_word_key(pair, "a")),
        "confidence_b": _word_confidence(project, pair_word_key(pair, "b")),
    }
    winner = _pick_text_match_winner(enriched)
    loser = pair_word_key(pair, "b" if winner == pair["track_a"] else "a")
    dominant = pair["track_a"] if winner == pair["track_a"] else pair["track_b"]
    w = pair_word(project, loser)
    if w is None:
        return None
    suppressed = w.suppressed if is_suppressed is None else is_suppressed(loser)
    if suppressed or w.audibility_locked or loser in seen:
        return None
    seen.add(loser)
    return {
        "track_id": loser[0],
        "source_id": loser[1],
        "word_index": loser[2],
        "text": w.text,
        "start": w.start,
        "end": w.end,
        "audibility_status": "bleed",
        "dominant_track": dominant,
        "reason": "text_match_overlap",
    }


def overlap_text_match_losers(
    project: EpisodeProject,
    *,
    policy: AnalysisPolicy,
    progress: ProgressReporter | None = None,
    audibility: list[dict[str, Any]] | None = None,
    is_suppressed: Callable[[WordKey], bool] | None = None,
    echo_pairs: Iterable[EchoPairProfile] = (),
    defaults: EffectiveConfig,
) -> list[dict[str, Any]]:
    """The loser of each identical-text overlap across tracks, as a ``bleed`` verdict.

    Pure: nothing is written; reconcile folds each entry into that word's target. Always
    project-wide (#805). Only pairs with a measured bleed path (``echo_pairs``) can hold
    a duplicate (#774). One-way paths use :class:`EchoTwinPath`; two-way rooms run both
    the loudness-gated overlap rule and dominance-gated :class:`EchoTwinPath` (#5629).
    """
    if not policy.bleed_text_match_enabled:
        return []
    echo_pairs = list(echo_pairs)
    if not echo_pairs:
        return []
    rows = (
        compute_word_audibility_map(project, policy=policy, progress=progress, defaults=defaults)
        if audibility is None
        else audibility
    )
    audibility_by_key = {word_key(row): row for row in rows}
    report = overlap_duplicate_report(
        project,
        policy=policy,
        progress=progress,
        audibility=rows,
        is_suppressed=is_suppressed,
        defaults=defaults,
    )
    losers: list[dict[str, Any]] = []
    seen: set[WordKey] = set()
    paths = echo_twin_paths(project, echo_pairs)
    one_way = {frozenset((p.source_track_id, p.bleed_track_id)) for p in paths if not p.two_way}
    flagged = {frozenset((p.source_track_id, p.bleed_track_id)) for p in echo_pairs}

    for pair in report.get("pairs", []):
        if not pair.get("text_match"):
            continue
        tracks = frozenset((pair["track_a"], pair["track_b"]))
        if tracks not in flagged or tracks in one_way:
            continue
        entry = _overlap_pair_loser(
            project, pair, policy=policy, is_suppressed=is_suppressed, seen=seen
        )
        if entry is not None:
            losers.append(entry)

    for path in paths:
        losers.extend(
            _echo_twin_losers(
                project,
                path,
                policy=policy,
                is_suppressed=is_suppressed,
                seen=seen,
                audibility_by_key=audibility_by_key,
            )
        )
    return losers


def _echo_twin_dominates(
    path: EchoTwinPath,
    src_key: WordKey,
    bld_key: WordKey,
    *,
    policy: AnalysisPolicy,
    audibility_by_key: Mapping[WordKey, dict[str, Any]] | None,
) -> bool:
    """Acoustic dominance check for echo-twin suppression (#5629).

    Two-way rooms require the source word to beat the bleed word by at least
    ``bleed_text_match_min_dominance_db`` on the voice-normalized scale (or strictly
    louder when the dominance floor is disabled), so simultaneous crosstalk is never
    suppressed. One-way paths already have an asymmetric acoustic proof and may carry
    AGC-boosted copies, so they only abstain when the bleed mic clearly dominates.
    """
    min_dom = policy.bleed_text_match_min_dominance_db
    src_rms = (
        None if audibility_by_key is None else audibility_by_key.get(src_key, {}).get("own_rms_db")
    )
    bld_rms = (
        None if audibility_by_key is None else audibility_by_key.get(bld_key, {}).get("own_rms_db")
    )
    if path.two_way:
        if src_rms is None or bld_rms is None:
            return False
        if min_dom is not None:
            return float(src_rms) - float(bld_rms) >= min_dom
        return float(src_rms) > float(bld_rms)
    if src_rms is not None and bld_rms is not None and min_dom is not None:
        return float(bld_rms) - float(src_rms) < min_dom
    return True


def _echo_twin_losers(
    project: EpisodeProject,
    path: EchoTwinPath,
    *,
    policy: AnalysisPolicy,
    is_suppressed: Callable[[WordKey], bool] | None,
    seen: set[WordKey],
    audibility_by_key: Mapping[WordKey, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Bleed-mic words that are the path's copy of a source-mic word with the same text.

    The pair need not overlap in time: on a network-delayed source track the copy
    starts before the source word. Stretched ASR tokens on either side are not
    reliable duplicates and are left alone, as in the overlap rule. A source word
    the caller's verdict already suppresses anchors nothing: its copy is then the
    only place the utterance survives in the transcript. On two-way rooms, acoustic
    dominance decides which side is the copy so simultaneous crosstalk stays intact.
    """
    src = _lane_words(project, path.source_track_id)
    bld = _lane_words(project, path.bleed_track_id)
    if not src or not bld:
        return []
    max_dur = policy.max_word_audibility_sec

    def suppressed(lw: _LaneWord) -> bool:
        return lw.word.suppressed if is_suppressed is None else is_suppressed(lw.key)

    by_token: dict[str, list[tuple[float, WordKey]]] = defaultdict(list)
    for lw in src:
        w = lw.word
        if (
            (tok := normalize_token(w.text))
            and not word_duration_is_anomalous(w.end - w.start, max_dur)
            and not suppressed(lw)
        ):
            by_token[tok].append((lw.start, lw.key))
    losers: list[dict[str, Any]] = []
    for lw in bld:
        w = lw.word
        if suppressed(lw) or w.audibility_locked or lw.key in seen:
            continue
        if word_duration_is_anomalous(w.end - w.start, max_dur):
            continue
        if not any(
            path.is_twin(s, lw.start)
            and _echo_twin_dominates(
                path, src_key, lw.key, policy=policy, audibility_by_key=audibility_by_key
            )
            for s, src_key in by_token.get(normalize_token(w.text), ())
        ):
            continue
        seen.add(lw.key)
        losers.append(
            {
                "track_id": path.bleed_track_id,
                "source_id": lw.key[1],
                "word_index": lw.key[2],
                "text": w.text,
                "start": w.start,
                "end": w.end,
                "audibility_status": "bleed",
                "dominant_track": path.source_track_id,
                "reason": "echo_twin",
            }
        )
    return losers

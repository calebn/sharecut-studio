"""Places dialogue clips on one session timeline.

A whole-file clip is re-placed from the file offset; a split, trimmed or rippled
track keeps every timeline edit point and slips its source by the offset delta.
Never blades or splits media.
"""

from __future__ import annotations

import collections
import itertools
import logging
import math
import statistics
import wave
from bisect import bisect_left, bisect_right
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any, NamedTuple

import numpy as np

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines import bleed_lag_segments, bleed_latency
from podcast_mcp.engines.alignment_key import (
    ingest_alignment_entry,
    ingest_alignment_key,
    speaker_key_unique,
)
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.engines.envelope_lag import (
    LEVEL_FLOOR_DB,
    level_envelope_db,
    stream_level_and_peak_db,
)
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.level_profile import track_profile
from podcast_mcp.engines.play_audit import probe_wav_duration_sec
from podcast_mcp.engines.ranges import merge_timeline_ranges
from podcast_mcp.engines.session_timeline import (
    MIN_SLIP_SEC,
    SessionTimeline,
    clip_media_key,
    same_source_timeline_overlaps,
    shift_at,
    slip_clip_to_shift,
)
from podcast_mcp.engines.timeline_render import resolve_clip_audio_path
from podcast_mcp.engines.track_media import clip_media_duration, refresh_timeline_duration
from podcast_mcp.engines.transcript_align import (
    TurnTakingScorer,
    WordToken,
    offset_turn_taking_score,
    raise_if_cancelled,
    speech_intervals,
)
from podcast_mcp.engines.ungated_audio import raw_timeline_samples
from podcast_mcp.models import (
    Clip,
    EpisodeProject,
    SpeakerIngestAlignment,
    Track,
    TrackRole,
    TranscriptWord,
)
from podcast_mcp.models.clip_timing import (
    MAX_TIMING_STEPS,
    MIN_STEP_GAP_SEC,
    ClipTiming,
    QuietSpan,
    TimingStep,
)
from podcast_mcp.util.atomic_json import write_json_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.dsp import db_to_amplitude
from podcast_mcp.util.hashing import short_digest
from podcast_mcp.util.process import CalledProcessError
from podcast_mcp.util.progress import resolve_progress_task
from podcast_mcp.util.wer import normalize_token

log = logging.getLogger(__name__)

DURATION_EPS_SEC = 0.05  # same_length only when durations match within probe noise
MIN_BLEED_MATCHES = 5
BLEED_MIN_SHARE = 0.3  # weighted share of matched n-grams that must agree
COMMON_NGRAM_WEIGHT = 0.2  # n-grams made only of filler/stopwords count less
COMMON_BLEED_WORDS = frozenset(
    {
        "i", "i'm", "you", "know", "yeah", "yes", "no", "don't", "dont", "the", "a", "an",
        "and", "it", "it's", "that", "like", "so", "um", "uh", "right", "okay", "ok", "oh",
        "well", "mean", "just", "is", "was", "to", "of", "in", "we", "think", "really",
        "what", "do", "not", "but", "this", "be", "have", "sure", "mm", "hmm", "mhm",
    }
)  # fmt: skip
BLEED_AGREE_SEC = 0.75
REFERENCE_METHOD = "reference"
BLEED_LAG_METHOD = "bleed_lag"
# The bleed solve put the lane within its deadband of where it already sits.
BLEED_LAG_KEPT_METHOD = "bleed_lag_kept"
# Keep their placement: hold/manual unless align.realign; kept on every run.
LOCKED_METHODS = frozenset({"hold", "manual", BLEED_LAG_KEPT_METHOD})
LATENCY_RATE = 8000
SILENCE_RATE = 48000  # full band, so a sibilant counts as sound where a step may go
UNCONFIRMED_HOLD = "unconfirmed_hold"
LARGE_MOVE_SEC = 1.0  # moves above this need waveform xcorr confirmation
LARGE_MOVE_MIN_PEAK = 0.1
ACOUSTIC_CONFIRM_MIN_WINDOWS = 3
_ACOUSTIC_METHODS = frozenset({"bleed_acoustic", "bleed_near_identity"})
BLEED_IDENTITY_SEC = 1.0  # |bleed| below this → acoustic confirm (not blind identity)
ACOUSTIC_MIN_PEAK = 0.05
# A window's peak must also stand this many standard deviations above its other lags.
# Measured on real speech (lab_bleed, asr_gold, #5589): at 8 s windows unrelated speech
# stays under z 6 and -20 dB bleed scores 14 to 22. Raw peaks of unrelated speech reach
# 0.14. The lab clips only fit 2 to 4 s windows, where the ranges overlap: bleed scored
# 11.2 to 18.3 and one unrelated pair of 96 reached 11.9.
ACOUSTIC_MIN_PEAK_Z = 10.0
ACOUSTIC_FLOOR_SEC = 0.05  # |lag| below this → treat as synced
ACOUSTIC_AGREE_SEC = 0.25  # |acoustic - bleed| must agree when both present
ACOUSTIC_WINDOW_SEC = 8.0
ACOUSTIC_MIN_WINDOW_SEC = 2.0
ACOUSTIC_MAX_LAG_SEC = 1.0
NGRAM_N = 3
MIN_OWN_SPEECH_ISLANDS = 3
CLEARLY_BETTER_SCORE_MARGIN = 2.0
WEAK_OFFSET_CAP_SEC = 2.0
BLEED_MIN_CONFIDENCE = 0.5
MAX_WORD_AUDIBILITY_SEC = 2.0  # drop Whisper silence hallucinations from occupancy
UTTERANCE_MERGE_GAP_SEC = 2.5  # merge close islands into one first utterance
LATE_JOIN_SILENCE_PAD_SEC = 0.3
LATE_JOIN_MIN_LEAD_SEC = 2.0  # first island must start after leading file silence
SILENCE_REFINE_WINDOW_SEC = 2.0
SILENCE_REFINE_STEP_SEC = 0.05
SILENCE_REFINE_MAX_DRIFT_SEC = 0.3  # keep candidate when silence-mid wanders farther


def large_move_sec_from_defaults(defaults: EffectiveConfig) -> float:
    """``align.large_move_sec`` (moves above it are confirmed, gated and QC-checked).

    Only knobs read outside the scorer get an accessor; scorer-only knobs are read
    inline at the top of :func:`plan_conversation_alignment`.
    """
    cfg = defaults.get("align") or {}
    return float(cfg.get("large_move_sec", LARGE_MOVE_SEC))


def resolve_align_bound_sec(
    configured: float | None,
    *,
    durations: list[float],
    fallback: float = 120.0,
) -> float:
    """Search bound: ``<=0`` or None → longest dialogue duration."""
    if configured is not None and float(configured) > 0:
        return float(configured)
    positive = [float(d) for d in durations if d is not None and float(d) > 0]
    return max(positive) if positive else fallback


@dataclass
class GapScore:
    offset_sec: float
    overlap_sec: float
    overlap_at_zero_sec: float
    method: str
    score: float = 0.0


@dataclass
class ClipAlignPlan:
    track_id: str
    clip_id: str
    offset_sec: float
    method: str
    detail: str | None = None
    gap_offset_sec: float | None = None
    bleed_offset_sec: float | None = None
    same_length_prior: bool = False
    candidate_offset_sec: float | None = None
    acoustic_confirmed: bool | None = None
    skipped_reason: str | None = None
    proposal: str | None = None  # why candidate_offset_sec is proposed, not applied
    timing: ClipTiming | None = None


_LIST_PREVIEW_LIMIT = 6


def _list_preview(items: Sequence[str], limit: int = _LIST_PREVIEW_LIMIT) -> str:
    """Comma-join the first ``limit`` items, then ``, +N more`` for the rest."""
    listed = ", ".join(items[:limit])
    if len(items) > limit:
        listed += f", +{len(items) - limit} more"
    return listed


@dataclass
class AlignResult:
    plans: list[ClipAlignPlan] = field(default_factory=list)
    reference_track_id: str | None = None
    skipped_reason: str | None = None
    large_move_sec: float = LARGE_MOVE_SEC
    latency: bleed_latency.LatencySolution | None = None
    lag_segments: dict[str, bleed_lag_segments.LagSteps] = field(default_factory=dict)
    _retained_timed_clips: frozenset[tuple[str, str]] = field(
        default_factory=frozenset, init=False, repr=False, compare=False
    )

    def summary(self) -> str:
        if self.skipped_reason:
            return self.skipped_reason
        reportable = [
            p
            for p in self.plans
            if p.method not in LOCKED_METHODS and abs(p.offset_sec) > 1e-3 and not p.skipped_reason
        ]
        moved: list[ClipAlignPlan] = []
        retained: list[str] = []
        for plan in reportable:
            if (plan.track_id, plan.clip_id) in self._retained_timed_clips:
                retained.append(f"{plan.track_id}/{plan.clip_id}")
            else:
                moved.append(plan)
        if not moved:
            placement = "no moves applied" if retained else "all near identity"
            base = f"{len(self.plans)} clips; {placement} (ref={self.reference_track_id})"
        else:
            parts = [f"{p.track_id}:{p.offset_sec:+.2f}s/{p.method}" for p in moved]
            listed = _list_preview(parts)
            base = f"{len(moved)} moved ({listed}); ref={self.reference_track_id}"
        notes: list[str] = []
        if retained:
            notes.append(f"kept existing timing for {_list_preview(retained)}")
        locked = sorted({p.track_id for p in self.plans if p.method in ("hold", "manual")})
        if locked:
            notes.append(
                f"locked {', '.join(locked)} (same length / manifest; align.realign to re-align)"
            )
        kept = sorted({p.track_id for p in self.plans if p.method == BLEED_LAG_KEPT_METHOD})
        if kept:
            notes.append(f"kept {', '.join(kept)} (bleed lag inside the deadband; not moved)")
        held = [p for p in self.plans if p.method == UNCONFIRMED_HOLD]
        if held:
            notes.append(
                "held unconfirmed "
                + _list_preview(
                    [f"{p.track_id}:{(p.candidate_offset_sec or 0.0):+.2f}s" for p in held]
                )
            )
        notes.extend(
            f"{track_id}: {_steps_note(steps)}" for track_id, steps in self.lag_segments.items()
        )
        notes.extend(
            f"{p.track_id}: bleed lag {p.candidate_offset_sec:+.2f}s proposed ({p.proposal})"
            for p in self.plans
            if p.proposal and p.candidate_offset_sec is not None
        )
        flagged: dict[str, list[str]] = collections.defaultdict(list)
        for t in self.latency.tracks if self.latency else ():
            if t.decision == "flag" and t.track_id != self.reference_track_id:
                flagged[t.note()].append(t.track_id)
        notes.extend(
            f"bleed lag {label}: {', '.join(ids)} (left in place)" for label, ids in flagged.items()
        )
        skipped_reason_by_track: dict[str, str] = {}
        for p in self.plans:
            if p.skipped_reason and p.track_id not in skipped_reason_by_track:
                skipped_reason_by_track[p.track_id] = p.skipped_reason
        for track_id in sorted(skipped_reason_by_track):
            notes.append(f"skipped {track_id} ({skipped_reason_by_track[track_id]})")
        return base if not notes else f"{base}; {'; '.join(notes)}"


def words_to_tokens(words: list[TranscriptWord]) -> list[WordToken]:
    out: list[WordToken] = []
    for w in words:
        if getattr(w, "suppressed", False):
            continue
        conf = w.confidence if w.confidence is not None else 1.0
        if w.end <= w.start:
            continue
        out.append(WordToken(text=w.text, start=w.start, end=w.end, confidence=float(conf)))
    return out


def transcript_for_clip(
    project: EpisodeProject,
    track_id: str,
    source_id: str | None,
) -> list[WordToken]:
    """Tokens from this recording; primary-media aliases may use track-level words."""
    chosen = project.transcript_for_source(track_id, source_id)
    if chosen is None:
        return []
    return words_to_tokens(list(chosen.words or []))


def peer_ngram_set(
    peers: list[list[WordToken]],
    *,
    n: int = NGRAM_N,
    min_confidence: float = 0.5,
) -> set[str]:
    """Normalized n-grams of every peer list (grams never cross a list boundary)."""
    peer_ngrams: set[str] = set()
    for peer in peers:
        parts = [normalize_token(w.text) for w in peer if w.confidence >= min_confidence]
        parts = [p for p in parts if p]
        for i in range(len(parts) - n + 1):
            peer_ngrams.add(" ".join(parts[i : i + n]))
    return peer_ngrams


def own_speech_tokens(
    tokens: list[WordToken],
    peers: list[list[WordToken]],
    *,
    n: int = NGRAM_N,
    min_confidence: float = 0.5,
    peer_ngrams: set[str] | None = None,
) -> list[WordToken]:
    """Drop tokens that belong to n-grams shared with a peer (bleed copies).

    ``peer_ngrams`` is the precomputed ``peer_ngram_set(peers, n=n, min_confidence=...)``;
    when given, ``peers`` is not read.
    """
    if peer_ngrams is None:
        peer_ngrams = peer_ngram_set(peers, n=n, min_confidence=min_confidence)

    if not peer_ngrams:
        return [w for w in tokens if w.confidence >= min_confidence]

    keep = [False] * len(tokens)
    parts = [normalize_token(w.text) for w in tokens]
    conf_ok = [w.confidence >= min_confidence for w in tokens]
    for i, _w in enumerate(tokens):
        if not conf_ok[i] or not parts[i]:
            continue
        is_bleed = False
        for start in range(max(0, i - n + 1), i + 1):
            end = start + n
            if end > len(parts):
                continue
            if not all(conf_ok[j] and parts[j] for j in range(start, end)):
                continue
            gram = " ".join(parts[start:end])
            if gram in peer_ngrams:
                is_bleed = True
                break
        if not is_bleed:
            keep[i] = True
    return [w for i, w in enumerate(tokens) if keep[i]]


def _is_common_ngram(gram: str) -> bool:
    return all(tok in COMMON_BLEED_WORDS for tok in gram.split())


def _weighted_median(values: list[float], weights: list[float]) -> float:
    """Lower weighted median: first value whose cumulative weight reaches half the total.

    Zero total weight returns the smallest value; NaN weights fall through to the largest.
    """
    pairs = sorted(zip(values, weights, strict=True))
    half = sum(w for _v, w in pairs) / 2.0
    acc = 0.0
    for v, w in pairs:
        acc += w
        if acc >= half:
            return float(v)
    return float(pairs[-1][0])


class BleedRef(NamedTuple):
    """Reference-side bleed data: it depends only on the reference words, n and min_confidence.

    Fields: ``parts`` is (normalized text, start, end) per kept word; ``grams`` is the n-gram
    starting at each part, in order; ``counts`` is the multiplicity of each n-gram;
    ``positions`` maps each n-gram to its ascending indexes in ``grams``.
    """

    parts: list[tuple[str, float, float]]
    grams: list[str]
    counts: collections.Counter[str]
    positions: dict[str, list[int]]


def build_bleed_ref(
    tokens: list[WordToken], *, n: int = NGRAM_N, min_confidence: float = 0.5
) -> BleedRef:
    """Index the reference words' bleed parts and n-grams for reuse across clips."""
    parts = bleed_parts(tokens, min_confidence=min_confidence)
    grams = [" ".join(p[0] for p in parts[i : i + n]) for i in range(len(parts) - n + 1)]
    positions: dict[str, list[int]] = {}
    for i, gram in enumerate(grams):
        positions.setdefault(gram, []).append(i)
    return BleedRef(parts, grams, collections.Counter(grams), positions)


def bleed_parts(
    tokens: list[WordToken], *, min_confidence: float = 0.5
) -> list[tuple[str, float, float]]:
    """(normalized text, start, end) of each confident, non-empty word."""
    out: list[tuple[str, float, float]] = []
    for w in tokens:
        if w.confidence >= min_confidence and (norm := normalize_token(w.text)):
            out.append((norm, w.start, w.end))
    return out


def bleed_phrase_offsets(
    reference: list[WordToken],
    source: list[WordToken],
    *,
    n: int = NGRAM_N,
    min_confidence: float = 0.5,
    ref_index: BleedRef | None = None,
    agree_sec: float = BLEED_AGREE_SEC,
    min_matches: int = MIN_BLEED_MATCHES,
    min_share: float = BLEED_MIN_SHARE,
) -> tuple[float | None, list[float], str | None]:
    """Return (median_offset, clustered_offsets, detail) when bleed n-grams agree.

    Offset is ``ref_start - src_start`` so positive means the source file's t=0
    plays later on the session clock.

    Pairing: unique (one hit) n-grams form a provisional median; each ref match
    then picks the source hit nearest that median (not always ``hits[0]``).

    Agreement rule: at least ``min_matches`` matches must cluster within
    ``agree_sec`` of the weighted median **and** carry at least ``min_share`` of
    the total weight. Weight is ``1/(ref_count*src_count)`` per n-gram, times
    ``COMMON_NGRAM_WEIGHT`` for filler-only n-grams ("i don't know").

    ``ref_index`` is the precomputed ``build_bleed_ref(reference, n=n, min_confidence=...)``;
    when given, ``reference`` is not read.
    """
    if ref_index is None:
        ref_index = build_bleed_ref(reference, n=n, min_confidence=min_confidence)
    ref_parts, ref_grams, ref_counts, ref_positions = ref_index
    src_parts = bleed_parts(source, min_confidence=min_confidence)
    if len(ref_parts) < n or len(src_parts) < n:
        return None, [], None

    src_index: dict[str, list[tuple[float, float]]] = {}
    for i in range(len(src_parts) - n + 1):
        gram = " ".join(p[0] for p in src_parts[i : i + n])
        src_index.setdefault(gram, []).append((src_parts[i][1], src_parts[i + n - 1][2]))

    order: list[int] = []
    for gram in src_index:
        at = ref_positions.get(gram)
        if at is not None:
            order.extend(at)
    order.sort()
    matches = [(ref_grams[i], ref_parts[i][1], src_index[ref_grams[i]]) for i in order]

    if len(matches) < min_matches:
        return None, [], None

    provisional: list[float] = []
    for _gram, ref_start, hits in matches:
        if len(hits) == 1:
            provisional.append(ref_start - hits[0][0])
    seed = float(statistics.median(provisional)) if provisional else 0.0

    deltas: list[float] = []
    weights: list[float] = []
    samples: list[str] = []
    for gram, ref_start, hits in matches:
        best_hit = min(hits, key=lambda h: abs((ref_start - h[0]) - seed))
        delta = ref_start - best_hit[0]
        deltas.append(delta)
        w = 1.0 / (ref_counts[gram] * len(hits))
        weights.append(w * COMMON_NGRAM_WEIGHT if _is_common_ngram(gram) else w)
        if len(samples) < 5:
            samples.append(f"'{gram}' Δ={delta:+.2f}s")

    if len(deltas) < min_matches:
        return None, deltas, None

    center = _weighted_median(deltas, weights)
    keep = [i for i, d in enumerate(deltas) if abs(d - center) <= agree_sec]
    clustered = [deltas[i] for i in keep]
    total_w = sum(weights) or 1.0
    share = sum(weights[i] for i in keep) / total_w
    if len(clustered) < min_matches or share < min_share:
        return (
            None,
            deltas,
            (
                f"bleed rejected: {len(clustered)}/{len(deltas)} n-grams agree "
                f"(weighted share {share:.0%}; need >= {min_matches} and >= {min_share:.0%})"
            ),
        )
    med = _weighted_median(clustered, [weights[i] for i in keep])
    detail = f"{len(clustered)}/{len(deltas)} bleed n-grams (share {share:.0%}); " + "; ".join(
        samples
    )
    return med, clustered, detail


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


def union_intervals(groups: list[list[tuple[float, float]]]) -> list[tuple[float, float]]:
    return merge_timeline_ranges([iv for g in groups for iv in g])


def durations_match(
    a: float | None,
    b: float | None,
    *,
    eps: float = DURATION_EPS_SEC,
) -> bool:
    """True when file lengths match within probe noise (near-exact)."""
    if a is None or b is None:
        return False
    return abs(float(a) - float(b)) <= eps


def pick_reference_track(tracks: list[Track]) -> Track:
    for t in tracks:
        label = (t.label or "").lower()
        speaker = (t.speaker or "").lower()
        if label == "host" or speaker == "host":
            return t
    with_dur = [(t, float(t.media.duration_sec or 0.0) if t.media else 0.0) for t in tracks]
    with_dur.sort(key=lambda x: x[1], reverse=True)
    return with_dur[0][0]


def _equal_duration_units(
    units: list[tuple[Track, Clip, list[WordToken], float]],
) -> tuple[list[str], float] | None:
    track_ids = sorted({t.id for t, _c, _tok, _d in units})
    if len(track_ids) < 2:
        return None
    durs = [d for _t, _c, _tok, d in units]
    if not all(durations_match(durs[0], d) for d in durs[1:]):
        return None
    return track_ids, durs[0]


def equal_duration_dialogue(project: EpisodeProject) -> tuple[list[str], float] | None:
    """Track ids + duration when every dialogue file shares one length (likely pre-aligned)."""
    return _equal_duration_units(dialogue_align_units(project))


def ingest_alignment_meta_key(
    project: EpisodeProject, track: Track, clip: Clip, *, multi_clip: bool
) -> str:
    """Key ingest and align write: per clip for a multi-clip track or a shared speaker label."""
    per_clip = multi_clip or not speaker_key_unique(project, track)
    return ingest_alignment_key(track, clip, per_clip=per_clip)


def _manifest_pinned(project: EpisodeProject, track: Track, clip: Clip) -> bool:
    """True when ingest pinned this clip's offset (its own key, else a unique speaker key)."""
    entry = ingest_alignment_entry(project, track, clip)
    return entry is not None and entry.align_method == "manual"


def _lock_plan(
    project: EpisodeProject,
    track: Track,
    clip: Clip,
    *,
    same_len: bool,
    pre_aligned: bool,
    ref_clips: list[Clip],
) -> ClipAlignPlan | None:
    """Lock for a manifest-pinned clip or an equal-duration set (None → score normally)."""
    if _manifest_pinned(project, track, clip):
        return ClipAlignPlan(
            track_id=track.id,
            clip_id=clip.id,
            offset_sec=_base_shift(clip) - _reference_shift_at(clip, ref_clips),
            method="manual",
            detail=(
                "ingest manifest offset pinned (session_offset_sec); "
                "locked - set align.realign to re-align"
            ),
            same_length_prior=same_len,
        )
    if same_len and pre_aligned:
        return ClipAlignPlan(
            track_id=track.id,
            clip_id=clip.id,
            offset_sec=0.0,
            method="hold",
            detail=(
                "every dialogue stem has the same file duration (likely pre-aligned); "
                "locked at identity - set align.realign to re-align"
            ),
            same_length_prior=True,
        )
    return None


def _base_shift(clip: Clip) -> float:
    """Timeline-minus-source shift at the clip's first source second (its only one when untimed)."""
    return shift_at(clip, clip.source_start)


def _lane_shift(clips: Iterable[Clip]) -> float:
    """Length-weighted mean timeline-minus-source shift over the clips' virtual pieces."""
    pieces = [piece for clip in clips for piece in clip.virtual_pieces()]
    return float(
        np.average(
            [timeline_a - source_a for source_a, _b, timeline_a in pieces],
            weights=[source_b - source_a for source_a, source_b, _t in pieces],
        )
    )


def _played_shift(clip: Clip) -> float:
    """The shift a bleed measurement sees: the clip's base shift, or its pieces' mean when timed."""
    return _base_shift(clip) if clip.timing is None else _lane_shift([clip])


def _reference_shift(ref_clips: list[Clip]) -> float:
    """Timeline-minus-source shift of the first reference clip (ingest lead-in)."""
    return _base_shift(ref_clips[0]) if ref_clips else 0.0


def _reference_shift_at(clip: Clip, ref_clips: list[Clip]) -> float:
    """Shift of the reference clip overlapping ``clip`` most on the timeline, else the first."""
    best: Clip | None = None
    best_overlap = 0.0
    for ref in ref_clips:
        overlap = min(ref.timeline_end, clip.timeline_end) - max(
            ref.timeline_start, clip.timeline_start
        )
        if overlap > best_overlap:
            best, best_overlap = ref, overlap
    return _base_shift(best) if best is not None else _reference_shift(ref_clips)


def _co_timed(clip: Clip, ref_clips: list[Clip]) -> bool:
    """True when the reference clip ``clip`` overlaps most shares its source-to-timeline shift."""
    if not ref_clips:
        return False
    return abs(_base_shift(clip) - _reference_shift_at(clip, ref_clips)) < 1e-6


def dialogue_align_units(
    project: EpisodeProject,
) -> list[tuple[Track, Clip, list[WordToken], float]]:
    """(track, clip, tokens, duration) for each dialogue clip that has media."""
    units: list[tuple[Track, Clip, list[WordToken], float]] = []
    for track in project.tracks:
        if track.role != TrackRole.DIALOGUE:
            continue
        clips = [c for c in project.clips if c.track_id == track.id]
        if not clips and track.media and not track.timeline_empty:
            dur = float(track.media.duration_sec or 0.0)
            clips = [
                Clip(
                    id=f"clip_{track.id}",
                    track_id=track.id,
                    source_start=0.0,
                    source_end=dur,
                    timeline_start=0.0,
                )
            ]
        for clip in clips:
            tokens = transcript_for_clip(project, track.id, clip.source_id)
            file_dur: float | None = None
            if clip.source_id:
                src = project.source_by_id(clip.source_id)
                if src and src.duration_sec is not None:
                    file_dur = float(src.duration_sec)
            if file_dur is None and track.media and track.media.duration_sec is not None:
                file_dur = float(track.media.duration_sec)
            if file_dur is None:
                file_dur = float(clip.source_end - clip.source_start)
            units.append((track, clip, tokens, file_dur))
    return units


@dataclass
class AcousticOffset:
    """Clip-geometry signed lag: negative advances source (trim), positive delays it."""

    offset_sec: float
    peak: float
    n_windows: int
    detail: str


def resolve_clip_wav(project: EpisodeProject, track: Track, clip: Clip) -> Path | None:
    """Resolve on-disk WAV for a dialogue clip (primary media or sources[] row)."""
    try:
        path = resolve_clip_audio_path(project, track, clip)
    except (ValueError, FileNotFoundError, OSError):
        return None
    return path if path.is_file() else None


def _acoustic_window_and_starts(
    duration_sec: float | None,
    *,
    window_sec: float,
    max_lag_sec: float,
    starts: list[float] | None,
) -> tuple[float, list[float]]:
    """Fit xcorr window and start times to file duration. ``window_sec`` is a cap."""
    if starts is not None:
        win = window_sec
        if duration_sec is not None and duration_sec > 0:
            win = min(window_sec, max(0.1, duration_sec))
        return win, list(starts)
    if duration_sec is None or duration_sec <= 0:
        return window_sec, [float(s) for s in range(15, 400, 10)]
    win = min(window_sec, max(ACOUSTIC_MIN_WINDOW_SEC, duration_sec - max_lag_sec))
    win = min(max(0.1, win), duration_sec)
    last = max(0.0, duration_sec - win)
    out = [0.0]
    mid = last / 2.0
    if mid > 0.05:
        out.append(mid)
    t = 15.0
    while t <= last + 1e-9:
        out.append(t)
        t += 10.0
    uniq = sorted({round(s, 3) for s in out if 0.0 <= s <= last + 1e-9})
    return win, uniq


def acoustic_clip_offset(
    reference: Path,
    source: Path,
    *,
    max_lag_sec: float = ACOUSTIC_MAX_LAG_SEC,
    window_sec: float = ACOUSTIC_WINDOW_SEC,
    starts: list[float] | None = None,
    source_starts: list[float] | None = None,
    min_peak: float = ACOUSTIC_MIN_PEAK,
    min_peak_z: float = ACOUSTIC_MIN_PEAK_Z,
    source_shift_sec: float = 0.0,
    sample_rate: int = 8000,
    min_rms: float = 0.01,
    cancel_check: Callable[[], bool] | None = None,
) -> AcousticOffset | None:
    """Median multi-window lag in clip-geometry sign (not estimate_offset_sec's mix delay).

    Uses ``-estimate_offset_sec(ref, source)`` so positive delays the source clip and
    negative advances it (``source_start`` trim) — matching ``offset_to_clip_geometry``.

    Source windows start at ``ref_start - source_shift_sec`` (confirm a candidate plan
    offset; the residual lag is returned).
    """
    import numpy as np

    from podcast_mcp.engines.align import (
        MonoWindowReader,
        estimate_offset_from_arrays,
        load_mono_window,
    )

    if starts is not None and source_starts is not None and len(source_starts) != len(starts):
        raise CodedValueError(
            "source_starts must match starts. Pass one source start per start.",
            code="align_starts_mismatch",
        )
    ref_dur = probe_wav_duration_sec(reference)
    src_dur = probe_wav_duration_sec(source)
    fit_dur = None
    if ref_dur is not None and src_dur is not None:
        fit_dur = min(ref_dur, src_dur)
    elif ref_dur is not None:
        fit_dur = ref_dur
    elif src_dur is not None:
        fit_dur = src_dur
    window_sec, ref_starts = _acoustic_window_and_starts(
        fit_dur,
        window_sec=window_sec,
        max_lag_sec=max_lag_sec,
        starts=starts,
    )
    if source_starts is None:
        source_starts = [s - source_shift_sec for s in ref_starts]
    pairs: list[tuple[float, float]] = []
    for ref_start, src_start in zip(ref_starts, source_starts, strict=True):
        if ref_start < 0 or src_start < 0:
            continue
        if ref_dur is not None and ref_start > max(0.0, ref_dur - window_sec):
            continue
        if src_dur is not None and src_start > max(0.0, src_dur - window_sec):
            continue
        pairs.append((ref_start, src_start))

    offsets: list[float] = []
    peaks: list[float] = []
    n_tried = 0
    n_decode_error = 0
    with MonoWindowReader(reference) as ref_reader, MonoWindowReader(source) as src_reader:
        for ref_start, src_start in pairs:
            raise_if_cancelled(cancel_check)
            n_tried += 1
            try:
                ref = load_mono_window(
                    reference,
                    start_sec=ref_start,
                    duration_sec=window_sec,
                    sample_rate=sample_rate,
                    reader=ref_reader,
                )
                src = load_mono_window(
                    source,
                    start_sec=src_start,
                    duration_sec=window_sec,
                    sample_rate=sample_rate,
                    reader=src_reader,
                )
            except (OSError, ValueError, CalledProcessError):
                n_decode_error += 1
                continue
            if (
                float(np.sqrt(np.mean(ref**2))) < min_rms
                or float(np.sqrt(np.mean(src**2))) < min_rms
            ):
                continue
            try:
                result = estimate_offset_from_arrays(
                    ref,
                    src,
                    max_lag_sec=max_lag_sec,
                    sample_rate=sample_rate,
                    reference=reference,
                    source=source,
                )
            except (OSError, ValueError, CalledProcessError):
                n_decode_error += 1
                continue
            if result.correlation_peak < min_peak:
                continue
            if result.peak_z is None or not result.peak_z >= min_peak_z:
                continue
            offsets.append(-float(result.offset_sec))
            peaks.append(float(result.correlation_peak))
            if len(offsets) >= 5:
                med = float(statistics.median(offsets))
                if all(abs(o - med) <= ACOUSTIC_AGREE_SEC for o in offsets[-5:]):
                    break

    if not offsets:
        if n_tried > 0 and n_decode_error == n_tried:
            raise RuntimeError(
                f"acoustic confirm failed: could not decode any window ({reference} / {source})"
            )
        return None
    med = float(statistics.median(offsets))
    peak = float(statistics.median(peaks))
    return AcousticOffset(
        offset_sec=med,
        peak=peak,
        n_windows=len(offsets),
        detail=f"acoustic median={med:+.3f}s peak={peak:.3f} n={len(offsets)}",
    )


def _confirm_small_bleed(
    bleed_off: float,
    *,
    bleed_detail: str | None,
    ref_audio: Path | None,
    src_audio: Path | None,
    acoustic_min_peak: float,
    acoustic_floor_sec: float,
    acoustic_agree_sec: float,
    acoustic_fn: Callable[[Path, Path], AcousticOffset | None] | None,
    cancel_check: Callable[[], bool] | None = None,
) -> tuple[str, float, str]:
    """Return (method, offset, detail) for |bleed| below identity threshold."""
    acoustic: AcousticOffset | None = None
    if acoustic_fn is not None:
        # Tests inject a stub; paths may be missing for fixture projects.
        acoustic = acoustic_fn(ref_audio or Path("ref"), src_audio or Path("src"))
    elif ref_audio is not None and src_audio is not None:
        acoustic = acoustic_clip_offset(
            ref_audio,
            src_audio,
            min_peak=acoustic_min_peak,
            cancel_check=cancel_check,
        )

    if acoustic is None:
        return (
            "bleed_near_identity",
            0.0,
            f"bleed |Δt|={abs(bleed_off):.2f}s; no acoustic confirm; held at 0"
            + (f"; {bleed_detail}" if bleed_detail else ""),
        )

    if abs(acoustic.offset_sec) < acoustic_floor_sec:
        return (
            "bleed_near_identity",
            0.0,
            f"bleed |Δt|={abs(bleed_off):.2f}s; {acoustic.detail}; synced; held at 0",
        )

    same_sign = bleed_off == 0.0 or (acoustic.offset_sec * bleed_off) > 0
    agrees = abs(acoustic.offset_sec - bleed_off) <= acoustic_agree_sec
    if same_sign and agrees:
        return (
            "bleed_acoustic",
            acoustic.offset_sec,
            f"{acoustic.detail}; bleed={bleed_off:+.3f}s"
            + (f"; {bleed_detail}" if bleed_detail else ""),
        )

    return (
        "bleed_near_identity",
        0.0,
        f"bleed={bleed_off:+.3f}s disagrees with {acoustic.detail}; held at 0",
    )


def _confirm_large_move(
    plan: ClipAlignPlan,
    *,
    ref_audio: Path | None,
    src_audio: Path | None,
    large_move_sec: float,
    min_peak: float,
    agree_sec: float,
    confirm_fn: Callable[[Path, Path, float], AcousticOffset | None] | None,
    prev_plan: ClipAlignPlan | None,
    cancel_check: Callable[[], bool] | None = None,
) -> ClipAlignPlan:
    """Keep a move above ``large_move_sec`` only when waveform xcorr confirms it.

    Unconfirmed candidates are held at identity (``unconfirmed_hold``) and kept in
    ``candidate_offset_sec`` so a person can listen and nudge.
    """
    if (
        plan.method in LOCKED_METHODS | _ACOUSTIC_METHODS | {REFERENCE_METHOD}
        or abs(plan.offset_sec) <= large_move_sec
    ):
        return plan
    candidate = plan.offset_sec
    if (
        prev_plan is not None
        and prev_plan.candidate_offset_sec is not None
        and abs(prev_plan.candidate_offset_sec - candidate) < 1e-9
        and prev_plan.acoustic_confirmed is not None
    ):
        return replace(prev_plan)

    acoustic: AcousticOffset | None = None
    if confirm_fn is not None:
        acoustic = confirm_fn(ref_audio or Path("ref"), src_audio or Path("src"), candidate)
        why = acoustic.detail if acoustic is not None else "no correlated window"
    elif ref_audio is not None and src_audio is not None:
        try:
            acoustic = acoustic_clip_offset(
                ref_audio,
                src_audio,
                source_shift_sec=candidate,
                min_peak=min_peak,
                cancel_check=cancel_check,
            )
        except RuntimeError as exc:
            if not str(exc).startswith("acoustic confirm failed: could not decode any window"):
                raise
            why = str(exc)
        else:
            why = acoustic.detail if acoustic is not None else "no correlated window"
    else:
        why = "no audio to cross-correlate"

    if (
        acoustic is not None
        and acoustic.n_windows >= ACOUSTIC_CONFIRM_MIN_WINDOWS
        and abs(acoustic.offset_sec) <= agree_sec
    ):
        return replace(
            plan,
            offset_sec=candidate + acoustic.offset_sec,
            candidate_offset_sec=candidate,
            acoustic_confirmed=True,
            detail=f"{plan.detail}; confirmed by {acoustic.detail}",
        )
    return replace(
        plan,
        offset_sec=0.0,
        method=UNCONFIRMED_HOLD,
        candidate_offset_sec=candidate,
        acoustic_confirmed=False,
        detail=(
            f"{plan.method} candidate {candidate:+.2f}s not confirmed by waveform xcorr "
            f"({why}); held at 0 - listen and nudge if real; {plan.detail}"
        ),
    )


def filter_long_tokens(
    tokens: list[WordToken],
    *,
    max_word_sec: float = MAX_WORD_AUDIBILITY_SEC,
) -> list[WordToken]:
    """Drop ASR spans longer than max_word_sec (silence hallucinations)."""
    return [t for t in tokens if (t.end - t.start) <= max_word_sec]


def _long_filtered_peer_ngrams(
    peers: list[list[WordToken]], *, ngram_n: int, max_word_sec: float
) -> set[str]:
    peers_occ = [filter_long_tokens(p, max_word_sec=max_word_sec) for p in peers]
    return peer_ngram_set(peers_occ, n=ngram_n)


def _own_speech_intervals(
    tokens: list[WordToken],
    peers: list[list[WordToken]],
    *,
    ngram_n: int = NGRAM_N,
    max_word_sec: float = MAX_WORD_AUDIBILITY_SEC,
    peer_ngrams: set[str] | None = None,
) -> list[tuple[float, float]]:
    """Own-speech islands after dropping long ASR tokens and peer bleed n-grams.

    ``peer_ngrams`` must be ``peer_ngram_set`` of the long-word-filtered peers
    (see ``_long_filtered_peer_ngrams``); when given, ``peers`` is not read.
    """
    tokens_occ = filter_long_tokens(tokens, max_word_sec=max_word_sec)
    if peer_ngrams is None:
        peer_ngrams = _long_filtered_peer_ngrams(peers, ngram_n=ngram_n, max_word_sec=max_word_sec)
    own = own_speech_tokens(tokens_occ, [], n=ngram_n, peer_ngrams=peer_ngrams)
    return speech_intervals(own)


def _track_peer_ngrams(
    units: Sequence[tuple[Track, Clip, list[WordToken], float]],
    track_id: str,
    *,
    ngram_n: int,
    max_word_sec: float,
) -> set[str]:
    """Bleed n-grams of every other track's units, as ``_own_speech_intervals`` builds them."""
    peers = [tok for t, _c, tok, _d in units if t.id != track_id]
    return _long_filtered_peer_ngrams(peers, ngram_n=ngram_n, max_word_sec=max_word_sec)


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


def offset_to_clip_geometry(
    offset_sec: float,
    *,
    media_duration: float,
) -> tuple[float, float, float]:
    """Return (source_start, source_end, timeline_start) for a whole-file clip."""
    if offset_sec >= 0:
        return 0.0, media_duration, offset_sec
    lead = -offset_sec
    if lead >= media_duration:
        lead = max(0.0, media_duration - 0.01)
    return lead, media_duration, 0.0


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


def _score_one_clip(
    *,
    tokens: list[WordToken],
    peers_tokens: list[list[WordToken]],
    union: list[tuple[float, float]],
    same_len: bool,
    ngram_n: int,
    min_bleed: int,
    max_offset: float,
    coarse_step: float,
    fine_step: float,
    bleed_identity_sec: float = BLEED_IDENTITY_SEC,
    ref_audio: Path | None = None,
    src_audio: Path | None = None,
    acoustic_min_peak: float = ACOUSTIC_MIN_PEAK,
    acoustic_floor_sec: float = ACOUSTIC_FLOOR_SEC,
    acoustic_agree_sec: float = ACOUSTIC_AGREE_SEC,
    acoustic_fn: Callable[[Path, Path], AcousticOffset | None] | None = None,
    max_word_sec: float = MAX_WORD_AUDIBILITY_SEC,
    prev_plan: ClipAlignPlan | None = None,
    cancel_check: Callable[[], bool] | None = None,
    bleed_ref_tokens: list[WordToken] | None = None,
    min_bleed_share: float = BLEED_MIN_SHARE,
    peer_ngrams: set[str] | None = None,
    bleed_ref_index: BleedRef | None = None,
    min_confidence: float = BLEED_MIN_CONFIDENCE,
) -> ClipAlignPlan:
    own_iv = _own_speech_intervals(
        tokens,
        peers_tokens,
        ngram_n=ngram_n,
        max_word_sec=max_word_sec,
        peer_ngrams=peer_ngrams,
    )

    bleed_ref: list[WordToken] = []
    if bleed_ref_index is None:
        bleed_ref = list(bleed_ref_tokens) if bleed_ref_tokens is not None else []
        if not bleed_ref:
            for pt in peers_tokens:
                bleed_ref.extend(pt)
    bleed_off, _bleed_all, bleed_detail = bleed_phrase_offsets(
        bleed_ref,
        tokens,
        n=ngram_n,
        min_confidence=min_confidence,
        ref_index=bleed_ref_index,
        min_matches=min_bleed,
        min_share=min_bleed_share,
    )

    def _plan(
        *,
        method: str,
        offset: float,
        detail: str,
        gap_offset: float | None = None,
    ) -> ClipAlignPlan:
        if bleed_off is None and bleed_detail:
            detail = f"{detail}; {bleed_detail}"
        return ClipAlignPlan(
            track_id="",
            clip_id="",
            offset_sec=offset,
            method=method,
            detail=detail,
            gap_offset_sec=gap_offset,
            bleed_offset_sec=bleed_off,
            same_length_prior=same_len,
        )

    if bleed_off is not None and abs(bleed_off) < bleed_identity_sec:
        if (
            prev_plan is not None
            and prev_plan.bleed_offset_sec is not None
            and abs(prev_plan.bleed_offset_sec - bleed_off) < 1e-9
            and prev_plan.method.startswith("bleed")
        ):
            return _plan(
                method=prev_plan.method,
                offset=prev_plan.offset_sec,
                detail=prev_plan.detail or "reused pass-1 bleed",
            )
        method, offset, detail = _confirm_small_bleed(
            bleed_off,
            bleed_detail=bleed_detail,
            ref_audio=ref_audio,
            src_audio=src_audio,
            acoustic_min_peak=acoustic_min_peak,
            acoustic_floor_sec=acoustic_floor_sec,
            acoustic_agree_sec=acoustic_agree_sec,
            acoustic_fn=acoustic_fn,
            cancel_check=cancel_check,
        )
        return _plan(method=method, offset=offset, detail=detail)
    if bleed_off is not None:
        return _plan(method="bleed", offset=bleed_off, detail=bleed_detail or "bleed")

    gap = gap_offset_coarse_fine(
        union,
        own_iv,
        max_offset_sec=max_offset,
        coarse_step=coarse_step,
        fine_step=fine_step,
        prior_offset=0.0,
        require_clear_over_prior=same_len,
        cancel_check=cancel_check,
    )
    confident, why = _gap_is_confident(
        gap,
        max_offset=max_offset,
        fine_step=fine_step,
        n_islands=len(own_iv),
    )
    gap_wants_move = confident and abs(gap.offset_sec) > WEAK_OFFSET_CAP_SEC

    if gap_wants_move:
        offset, detail = _with_silence_refine(
            union,
            own_iv,
            gap.offset_sec,
            f"gap score; islands={len(own_iv)}",
            max_offset=max_offset,
            cancel_check=cancel_check,
        )
        log.debug(
            "clip gaps move offset=%.3f (gap=%.3f why=%s); late-join skipped",
            offset,
            gap.offset_sec,
            why,
        )
        return _plan(method="gaps", offset=offset, detail=detail, gap_offset=gap.offset_sec)

    late_off, late_detail = late_join_offset(
        union,
        own_iv,
        max_offset_sec=max_offset,
        fine_step=fine_step,
        cancel_check=cancel_check,
    )
    if late_off is not None:
        offset, detail = _with_silence_refine(
            union,
            own_iv,
            late_off,
            late_detail or "late-join occupancy",
            max_offset=max_offset,
            cancel_check=cancel_check,
        )
        return _plan(
            method="gaps_late",
            offset=offset,
            detail=detail,
            gap_offset=gap.offset_sec,
        )

    if confident:
        return _plan(
            method="gaps",
            offset=gap.offset_sec,
            detail=f"gap score; islands={len(own_iv)}",
            gap_offset=gap.offset_sec,
        )
    if same_len and abs(gap.offset_sec) >= WEAK_OFFSET_CAP_SEC:
        return _plan(
            method="same_length",
            offset=0.0,
            detail="equal duration prior (gaps not confident)",
            gap_offset=gap.offset_sec,
        )
    detail = f"gap not confident ({why}; {gap.offset_sec:+.2f}s); held at 0"
    if late_detail:
        detail = f"{detail}; {late_detail}"
    return _plan(method="weak_hold", offset=0.0, detail=detail, gap_offset=gap.offset_sec)


def plan_conversation_alignment(
    project: EpisodeProject,
    *,
    defaults: EffectiveConfig,
) -> AlignResult:
    # Scorer-only knobs are read inline; shared ones use *_from_defaults accessors.
    cfg = defaults.get("align") or {}
    coarse_step = float(cfg.get("coarse_step_sec", 0.5))
    fine_step = float(cfg.get("fine_step_sec", 0.02))
    ngram_n = int(cfg.get("bleed_ngram", NGRAM_N))
    realign = bool(cfg.get("realign", False))
    min_bleed = int(cfg.get("min_bleed_matches", MIN_BLEED_MATCHES))
    min_bleed_share = float(cfg.get("bleed_min_share", BLEED_MIN_SHARE))
    large_move_sec = large_move_sec_from_defaults(defaults)
    large_min_peak = float(cfg.get("large_move_min_peak", LARGE_MOVE_MIN_PEAK))
    confirm_fn = defaults.get("_align_acoustic_confirm_fn")
    # Near-identity bleed skips the stricter large-move confirmation; never above it.
    bleed_identity_sec = min(
        float(cfg.get("bleed_identity_sec", BLEED_IDENTITY_SEC)), large_move_sec
    )
    acoustic_min_peak = float(cfg.get("acoustic_min_peak", ACOUSTIC_MIN_PEAK))
    acoustic_floor_sec = float(cfg.get("acoustic_floor_sec", ACOUSTIC_FLOOR_SEC))
    acoustic_agree_sec = float(cfg.get("acoustic_agree_sec", ACOUSTIC_AGREE_SEC))
    max_word_sec = float(cfg.get("max_word_audibility_sec", MAX_WORD_AUDIBILITY_SEC))
    acoustic_fn = defaults.get("_align_acoustic_fn")
    latency_settings = bleed_latency.LatencySettings(
        tolerance_sec=float(cfg.get("bleed_lag_tolerance_sec", bleed_latency.TOLERANCE_SEC)),
        deadband_sec=float(cfg.get("bleed_lag_deadband_sec", bleed_latency.DEADBAND_SEC)),
    )
    cancel_check = defaults.get("_pipeline_cancel_check")
    if cancel_check is not None and not callable(cancel_check):
        cancel_check = None

    units = dialogue_align_units(project)
    if len(units) < 2:
        return AlignResult(
            skipped_reason="skipped (<2 dialogue clips)", large_move_sec=large_move_sec
        )

    pre_aligned = _equal_duration_units(units) is not None
    clip_total = max(1, len(units) * 2)

    all_durs = [d for _t, _c, _tok, d in units]
    max_offset = resolve_align_bound_sec(
        cfg.get("max_offset_sec"),
        durations=all_durs,
    )
    tracks: list[Track] = []
    seen: set[str] = set()
    for track, _clip, _tok, _dur in units:
        if track.id not in seen:
            tracks.append(track)
            seen.add(track.id)
    ref_track = pick_reference_track(tracks)
    ref_clip = next((c for t, c, _tok, _d in units if t.id == ref_track.id), None)
    ref_audio = resolve_clip_wav(project, ref_track, ref_clip) if ref_clip is not None else None
    ref_clips = clips_for_track(project, ref_track.id)

    offsets: dict[tuple[str, str], ClipAlignPlan] = {}
    for track, clip, _tokens, _dur in units:
        if track.id == ref_track.id:
            offsets[(track.id, clip.id)] = ClipAlignPlan(
                track_id=track.id,
                clip_id=clip.id,
                offset_sec=0.0,
                method=REFERENCE_METHOD,
                detail="reference track",
            )

    ref_durs = [d for t, _c, _tok, d in units if t.id == ref_track.id]
    ref_tokens: list[WordToken] = []
    for t, _c, tok, _d in units:
        if t.id == ref_track.id:
            ref_tokens.extend(tok)

    peer_ngrams_by_track: dict[str, set[str]] = {}

    def peer_ngrams_for(track: Track) -> set[str]:
        grams = peer_ngrams_by_track.get(track.id)
        if grams is None:
            grams = _track_peer_ngrams(units, track.id, ngram_n=ngram_n, max_word_sec=max_word_sec)
            peer_ngrams_by_track[track.id] = grams
        return grams

    ref_bleed_index = (
        build_bleed_ref(ref_tokens, n=ngram_n, min_confidence=BLEED_MIN_CONFIDENCE)
        if ref_tokens
        else None
    )

    def placed_intervals(
        track: Track, tokens: list[WordToken], offset: float
    ) -> list[tuple[float, float]]:
        own_iv = _own_speech_intervals(
            tokens,
            [],
            ngram_n=ngram_n,
            max_word_sec=max_word_sec,
            peer_ngrams=peer_ngrams_for(track),
        )
        return [(s + offset, e + offset) for s, e in own_iv]

    def rebuild_placed() -> dict[tuple[str, str], list[tuple[float, float]]]:
        placed: dict[tuple[str, str], list[tuple[float, float]]] = {}
        for track, clip, tokens, _dur in units:
            plan = offsets.get((track.id, clip.id))
            if plan is None:
                continue
            placed[(track.id, clip.id)] = placed_intervals(track, tokens, plan.offset_sec)
        return placed

    with resolve_progress_task(
        "align_tracks",
        "Aligning conversation",
        total=clip_total,
        prefer_parent=True,
    ) as prog:
        prog.set_phase("search_bleed", "Scoring bleed windows…")
        for pass_i in range(2):
            placed_iv = rebuild_placed()
            for track, clip, tokens, dur in units:
                if track.id == ref_track.id:
                    prog.advance(1, message=f"Pass {pass_i + 1}: reference {clip.id}")
                    continue
                raise_if_cancelled(cancel_check)
                same_len = any(durations_match(dur, rd) for rd in ref_durs)
                locked = (
                    None
                    if realign
                    else _lock_plan(
                        project,
                        track,
                        clip,
                        same_len=same_len,
                        pre_aligned=pre_aligned,
                        ref_clips=ref_clips,
                    )
                )
                if locked is not None:
                    offsets[(track.id, clip.id)] = locked
                    placed_iv[(track.id, clip.id)] = placed_intervals(
                        track, tokens, locked.offset_sec
                    )
                    prog.advance(1, message=f"Pass {pass_i + 1}: locked {clip.id}")
                    continue
                peer_ivs = [iv for (tid, _cid), iv in placed_iv.items() if tid != track.id]
                union = union_intervals(peer_ivs)
                # Peers = other tracks only (never self — self n-grams force Δ=0).
                peers = [tok for t, _c, tok, _d in units if t.id != track.id]
                src_audio = resolve_clip_wav(project, track, clip)
                scored = _score_one_clip(
                    tokens=tokens,
                    peers_tokens=peers,
                    union=union,
                    same_len=same_len,
                    ngram_n=ngram_n,
                    min_bleed=min_bleed,
                    max_offset=max_offset,
                    coarse_step=coarse_step,
                    fine_step=fine_step,
                    bleed_identity_sec=bleed_identity_sec,
                    ref_audio=ref_audio,
                    src_audio=src_audio,
                    acoustic_min_peak=acoustic_min_peak,
                    acoustic_floor_sec=acoustic_floor_sec,
                    acoustic_agree_sec=acoustic_agree_sec,
                    acoustic_fn=acoustic_fn,
                    max_word_sec=max_word_sec,
                    prev_plan=offsets.get((track.id, clip.id)),
                    cancel_check=cancel_check,
                    bleed_ref_tokens=ref_tokens,
                    min_bleed_share=min_bleed_share,
                    peer_ngrams=peer_ngrams_for(track),
                    bleed_ref_index=ref_bleed_index,
                    min_confidence=BLEED_MIN_CONFIDENCE,
                )
                scored = _confirm_large_move(
                    scored,
                    ref_audio=ref_audio,
                    src_audio=src_audio,
                    large_move_sec=large_move_sec,
                    min_peak=large_min_peak,
                    agree_sec=acoustic_agree_sec,
                    confirm_fn=confirm_fn,
                    prev_plan=offsets.get((track.id, clip.id)),
                    cancel_check=cancel_check,
                )
                scored.track_id = track.id
                scored.clip_id = clip.id
                offsets[(track.id, clip.id)] = scored
                # Mid-pass: later tracks see this placement in the peer union.
                placed_iv[(track.id, clip.id)] = placed_intervals(track, tokens, scored.offset_sec)
                prog.advance(1, message=f"Pass {pass_i + 1}: clip {clip.id}")
        raise_if_cancelled(cancel_check)
        prog.set_phase("bleed_latency", "Measuring each lane's lag behind its bleed…")
        latency, lag_segments = _bleed_latency_stage(
            project, units, offsets, ref_track.id, ref_clips, latency_settings, realign=realign
        )
    plans = list(offsets.values())
    # Stable order: reference first, then by track/clip
    plans.sort(key=lambda p: (0 if p.method == REFERENCE_METHOD else 1, p.track_id, p.clip_id))
    return AlignResult(
        plans=plans,
        reference_track_id=ref_track.id,
        large_move_sec=large_move_sec,
        latency=latency,
        lag_segments=lag_segments,
    )


def _at_recorded_placement(
    project: EpisodeProject, track: Track, clip: Clip, *, allow_unconfirmed: bool = True
) -> bool:
    """Check the clip's recorded shift, with an option to exclude unconfirmed ingest entries."""
    entry = ingest_alignment_entry(project, track, clip)
    if entry is None or (
        not allow_unconfirmed and entry.align_method in ("unknown", "audio_rejected")
    ):
        return False
    return abs(_base_shift(clip) - entry.source_to_timeline_shift_sec) <= DURATION_EPS_SEC


def _is_whole_file_clip(
    project: EpisodeProject,
    track: Track,
    clip: Clip,
    media_readers: collections.Counter[str],
    media_dur: float,
) -> bool:
    """True when ``clip`` is the sole reader of its media on this lane and holds the whole file.

    A clip from the file head is whole. One at timeline 0 with a later source start is
    whole only at the lead-in placement ``meta.ingest_alignment`` records: a clip whose
    head was trimmed and rippled to timeline 0 has the same geometry.
    """
    if media_readers[clip_media_key(project, clip)] > 1:
        return False
    if clip.source_end < media_dur - DURATION_EPS_SEC:
        return False
    if clip.source_start <= DURATION_EPS_SEC:
        return True
    return clip.timeline_start <= DURATION_EPS_SEC and _at_recorded_placement(project, track, clip)


def _linear_view(clip: Clip) -> Clip:
    """The clip's timeline window as one linear range of source: no timing, same start and length."""
    if clip.timing is None:
        return clip
    window = clip.timeline_end - clip.timeline_start
    return clip.model_copy(update={"timing": None, "source_end": clip.source_start + window})


class _Placement(NamedTuple):
    geometry: tuple[float, float, float]
    timing: ClipTiming | None
    offset_sec: float
    timing_guard_kept: bool = False


def _timed_placement(
    clip: Clip, plan: ClipAlignPlan, ref_shift: float, media_dur: float, *, whole_source: bool
) -> _Placement | None:
    """Placement for a clip that carries or gets a timing map, with the steps that fit.

    A whole source placed at a positive shift keeps its physical end. Other placements
    keep the timeline window. A step outside the resulting range drops, and a step
    passed at the head folds into the shift.
    """
    view = _linear_view(clip)
    target = plan.offset_sec + ref_shift
    timing = plan.timing
    geometry: tuple[float, float, float] | None
    while True:
        keep_source_end = whole_source and target > 0
        # An earlier slip can pass a head step even when the physical tail stays.
        if keep_source_end and target >= _base_shift(view):
            geometry = offset_to_clip_geometry(target, media_duration=media_dur)
        else:
            geometry = slip_clip_to_shift(
                view, target, media_duration=0.0 if timing is not None else media_dur
            )
        if geometry is None:
            return None
        if timing is None:
            if keep_source_end:
                geometry = (geometry[0], media_dur, geometry[2])
            break
        placed = _timed_range(geometry, timing, media_dur, keep_source_end=keep_source_end)
        if placed is None:
            return None
        source_start, source_end, timeline_start, timing, head_delta = placed
        if not head_delta:
            geometry = (source_start, source_end, timeline_start)
            break
        target += head_delta
    stored = (clip.source_start, clip.source_end, clip.timeline_start)
    if clip.timing is not None and all(
        abs(a - b) <= 1e-9 for a, b in zip(geometry, stored, strict=True)
    ):
        geometry = stored
    return _Placement(geometry, timing, target - ref_shift)


def _planned_placement(
    project: EpisodeProject,
    track: Track,
    clip: Clip,
    plan: ClipAlignPlan,
    *,
    media_readers: collections.Counter[str],
    ref_clips: list[Clip],
    media_dur: float,
) -> _Placement | None:
    ref_shift = _reference_shift_at(clip, ref_clips)
    target = plan.offset_sec + ref_shift
    untimed = clip.timing is None and plan.timing is None
    timing_guard_kept = clip.timing is not None and plan.method != BLEED_LAG_METHOD
    if (
        plan.method in (REFERENCE_METHOD, "manual", BLEED_LAG_KEPT_METHOD)
        or timing_guard_kept
        or (
            plan.method == "hold"
            and (
                _co_timed(clip, ref_clips)
                or abs(clip.source_start) > 1e-9
                or abs(clip.timeline_start) > 1e-9
                or _at_recorded_placement(project, track, clip, allow_unconfirmed=False)
            )
        )
        or (
            untimed
            and abs(target) < 1e-9
            and (plan.method != BLEED_LAG_METHOD or abs(_base_shift(clip)) < 1e-9)
        )
    ):
        # An established hold keeps its placement. A first identity hold is
        # rebased onto the reference lead-in. Measured bleed can move back to zero.
        geometry = clip.source_start, clip.source_end, clip.timeline_start
        return _Placement(
            geometry, plan.timing, plan.offset_sec, timing_guard_kept=timing_guard_kept
        )
    whole_file = _is_whole_file_clip(project, track, clip, media_readers, media_dur)
    if not untimed:
        whole_source = (
            whole_file
            and media_dur > 0
            and clip.source_start <= 1e-9
            and abs(clip.source_end - media_dur) <= 1e-9
        )
        return _timed_placement(clip, plan, ref_shift, media_dur, whole_source=whole_source)
    planned: tuple[float, float, float] | None
    if whole_file:
        planned = offset_to_clip_geometry(target, media_duration=media_dur)
    else:
        planned = slip_clip_to_shift(clip, target, media_duration=media_dur)
    return None if planned is None else _Placement(planned, None, plan.offset_sec)


def _planned_geometry(
    project: EpisodeProject,
    track: Track,
    clip: Clip,
    plan: ClipAlignPlan,
    *,
    media_readers: collections.Counter[str],
    ref_clips: list[Clip],
    media_dur: float,
) -> tuple[float, float, float] | None:
    placement = _planned_placement(
        project,
        track,
        clip,
        plan,
        media_readers=media_readers,
        ref_clips=ref_clips,
        media_dur=media_dur,
    )
    return None if placement is None else placement.geometry


def _planned_moves(
    project: EpisodeProject,
    units: list[tuple[Track, Clip, list[WordToken], float]],
    offsets: dict[tuple[str, str], ClipAlignPlan],
    ref_clips: list[Clip],
) -> dict[str, float]:
    """Seconds each lane will move from its current placement; 0 when its clips disagree.

    A lane whose clips would move apart (pieces of a stepped lane re-scored one by one) is
    measured where it sits, so the bleed decision still covers every clip.
    """
    moves: dict[str, set[float | None]] = collections.defaultdict(set)
    for track, clip, _tokens, _dur in units:
        plan = offsets[(track.id, clip.id)]
        lane = [c for c in project.clips if c.track_id == track.id] or [clip]
        geom = (
            None
            if plan.method == UNCONFIRMED_HOLD
            else _planned_geometry(
                project,
                track,
                clip,
                plan,
                media_readers=collections.Counter(clip_media_key(project, c) for c in lane),
                ref_clips=ref_clips,
                media_dur=clip_media_duration(project, track, clip),
            )
        )
        moves[track.id].add(
            None if geom is None else round(geom[2] - geom[0] - _base_shift(clip), 6)
        )
    agreed: dict[str, float] = {}
    for track_id, shifts in moves.items():
        move = next(iter(shifts)) if len(shifts) == 1 else None
        agreed[track_id] = 0.0 if move is None else move
    return agreed


def _bleed_latency_stage(
    project: EpisodeProject,
    units: list[tuple[Track, Clip, list[WordToken], float]],
    offsets: dict[tuple[str, str], ClipAlignPlan],
    ref_track_id: str,
    ref_clips: list[Clip],
    settings: bleed_latency.LatencySettings,
    *,
    realign: bool,
) -> tuple[bleed_latency.LatencySolution | None, dict[str, bleed_lag_segments.LagSteps]]:
    """Solve each lane's latency near its planned placement and fold the decision into the plans.

    Latencies come back against where each lane sits now. ``apply`` places the lane
    there minus its latency (method ``bleed_lag``); on a manifest-pinned lane it is a
    proposal instead. ``propose`` keeps the plan and carries the target as
    ``candidate_offset_sec`` with the reason in ``proposal``. ``flag`` keeps the plan.
    An ``aligned`` lane does not move: a plan that would have moved it becomes
    ``bleed_lag_kept``. A lane whose latency steps (``bleed_lag_segments``) gets one plan
    per clip from its segments instead, and the segments come back per lane.
    """
    moves = _planned_moves(project, units, offsets, ref_clips)
    sources: dict[Path, np.ndarray] = {}
    levels: dict[str, np.ndarray] = {}
    references: dict[str, float] = {}
    measured: dict[str, float] = {}
    try:
        for track_id, move in moves.items():
            samples = raw_timeline_samples(
                project, track_id, sources=sources, sample_rate=LATENCY_RATE
            )
            profile = track_profile(samples, LATENCY_RATE)
            references[track_id] = profile.path_reference_db
            envelope = level_envelope_db(
                samples * np.float32(profile.voice_gain),
                sample_rate=LATENCY_RATE,
                frame_sec=bleed_latency.FRAME_SEC,
                hop_sec=bleed_latency.HOP_SEC,
            )
            hops = round(move / bleed_latency.HOP_SEC)
            measured[track_id] = hops * bleed_latency.HOP_SEC
            levels[track_id] = (
                np.concatenate([np.full(hops, LEVEL_FLOOR_DB), envelope])
                if hops >= 0
                else envelope[-hops:]
            )
    except (OSError, ValueError, wave.Error, CalledProcessError) as exc:
        log.debug("align_tracks: bleed latency skipped: %s", exc)
        return None, {}
    solution = bleed_latency.measure_bleed_latency(
        levels, ref_track_id, settings, measured, references=references
    )
    lanes = _stepped_lanes(project, solution, levels, references, measured, sources, settings)
    stepped: dict[str, bleed_lag_segments.LagSteps] = {}
    for track, clip, _tokens, _dur in units:
        found = solution.track(track.id)
        if (
            track.id == ref_track_id
            or found is None
            or found.latency_sec is None
            or found.decision == "flag"
        ):
            continue
        key = (track.id, clip.id)
        plan = offsets[key]
        current = _played_shift(clip) - _reference_shift_at(clip, ref_clips)
        steps = lanes.get(track.id)
        if steps and plan.method != "manual":
            offsets[key] = _piecewise_plan(
                plan,
                clip,
                steps,
                _reference_shift_at(clip, ref_clips),
                settings,
                media_dur=None if realign else clip_media_duration(project, track, clip),
            )
            stepped[track.id] = steps
            continue
        target = current - found.latency_sec
        if found.reason == "aligned":
            if plan.method not in LOCKED_METHODS:
                offsets[key] = replace(
                    plan,
                    offset_sec=current,
                    method=BLEED_LAG_KEPT_METHOD,
                    detail=(
                        f"bleed lag {found.latency_sec * 1000:+.1f} ms where the lane sits, "
                        f"inside the {settings.deadband_sec * 1000:.0f} ms deadband; "
                        f"kept instead of {plan.method}: {plan.detail}"
                    ),
                )
            continue
        note = f"bleed lag: {found.note()}"
        if found.decision == "apply" and plan.method != "manual":
            offsets[key] = replace(
                plan,
                offset_sec=target,
                method=BLEED_LAG_METHOD,
                detail=f"{note}; instead of {plan.method}: {plan.detail}",
            )
            continue
        plan.candidate_offset_sec = target
        plan.proposal = (
            "manifest pin kept; align.realign to apply"
            if found.decision == "apply"
            else found.note()
        )
        plan.detail = f"{plan.detail}; {note}; candidate {target:+.3f}s"
    return solution, stepped


@dataclass(frozen=True)
class _LaneMedia:
    """A lane's media envelopes in source time, and its clips' mean timeline-minus-source shift."""

    source: np.ndarray
    heard: np.ndarray
    heard_peak: np.ndarray
    shift_sec: float


def _lane_media(
    project: EpisodeProject, track: Track, sources: dict[Path, np.ndarray], reference_db: float
) -> _LaneMedia | None:
    """Envelopes of a lane whose clips all read one media file, at the lane's voice level
    (``reference_db``, as its timeline envelope is read)."""
    clips = clips_for_track(project, track.id)
    paths = {resolve_clip_audio_path(project, track, clip) for clip in clips}
    if len(paths) != 1 or (path := next(iter(paths))) not in sources:
        return None
    grid = {"frame_sec": bleed_latency.FRAME_SEC, "hop_sec": bleed_latency.HOP_SEC}
    gain = np.float32(db_to_amplitude(-reference_db))
    heard, heard_peak = stream_level_and_peak_db(
        (chunk * gain for chunk in FFmpegEngine().stream_mono_f32(path, sample_rate=SILENCE_RATE)),
        sample_rate=SILENCE_RATE,
        **grid,
    )
    return _LaneMedia(
        source=level_envelope_db(sources[path] * gain, sample_rate=LATENCY_RATE, **grid),
        heard=heard,
        heard_peak=heard_peak,
        shift_sec=_lane_shift(clips),
    )


def _placed(
    media: _LaneMedia, segments: tuple[bleed_lag_segments.LagSegment, ...], size: int
) -> np.ndarray:
    """``media``'s envelope on the timeline grid with each segment at its own shift."""
    out = np.full(size, LEVEL_FLOOR_DB)
    hop = bleed_latency.HOP_SEC
    starts = [round(segment.start_sec / hop) for segment in segments] + [media.source.size]
    for segment, first, end in zip(segments, starts, starts[1:], strict=False):
        frames = np.arange(first, end)
        at = frames + round(segment.shift_sec / hop)
        inside = (at >= 0) & (at < size)
        out[at[inside]] = media.source[frames[inside]]
    return out


def _clock_links(
    track_id: str,
    solution: bleed_latency.LatencySolution,
    clock: dict[str, np.ndarray],
    settings: bleed_latency.LatencySettings,
) -> list[tuple[str, bool, float]]:
    """``(other, lane_talks, path_sec)`` for each pair between the lane and a track on the clock.

    A pair counts when it is consistent and its talker's direct track trails its copy (or
    is co-timed within the deadband): a copy that arrives later can carry a loudspeaker
    path's own jitter. ``path_sec`` is the copy's path delay seen from the lane (the pair's
    residual in the solve). Pairs with the reference come first, so they anchor the lane.
    """
    links: list[tuple[bool, str, bool, float]] = []
    for p in solution.pairs:
        if p.reason != "consistent" or (p.lag_sec or 0.0) < -settings.deadband_sec:
            continue
        if track_id not in (p.source_track_id, p.mic_track_id):
            continue
        lane_talks = p.source_track_id == track_id
        other = p.mic_track_id if lane_talks else p.source_track_id
        if other != track_id and other in clock:
            path = (p.residual_sec or 0.0) * (1 if lane_talks else -1)
            links.append((other != solution.reference_track_id, other, lane_talks, path))
    return [
        (other, talks, path) for _later, other, talks, path in sorted(links, key=lambda x: x[0])
    ]


def _stepped_lanes(
    project: EpisodeProject,
    solution: bleed_latency.LatencySolution,
    levels: dict[str, np.ndarray],
    references: dict[str, float],
    measured: dict[str, float],
    sources: dict[Path, np.ndarray],
    settings: bleed_latency.LatencySettings,
) -> dict[str, bleed_lag_segments.LagSteps]:
    """Where each lane's latency steps, from every pair it shares with a track on the clock.

    Lanes join the reference clock outward from the reference: a lane is solved from its
    pairs with tracks already on the clock, then placed there itself (its pieces, or its
    one latency) for the lanes after it, so a lane reached only through another sees that
    lane's own steps removed. A last pass re-solves each lane from every pair it has with
    a placed track. Only lanes the latency solve moves or keeps on latency grounds take
    part. Each pair's steady lag is measured from the lane's media, so where its pieces
    already sit does not change the answer.
    """
    ref = solution.reference_track_id
    hop = bleed_latency.HOP_SEC
    size = levels[ref].size
    lanes: dict[str, _LaneMedia | None] = {}
    for track in project.tracks:
        found = solution.track(track.id)
        if track.id == ref or track.id not in levels or found is None:
            continue
        if found.reason not in ("latency", "aligned"):
            continue
        try:
            lanes[track.id] = _lane_media(project, track, sources, references[track.id])
        except (OSError, ValueError, RuntimeError, CalledProcessError) as exc:
            log.debug("align_tracks: bleed lag steps skipped for %s: %s", track.id, exc)
            lanes[track.id] = None

    def solve(track_id: str, clock: dict[str, np.ndarray]) -> bleed_lag_segments.LagSteps | None:
        media = lanes[track_id]
        found = solution.track(track_id)
        if media is None or found is None:
            return None
        pairs = []
        for other, lane_talks, path in _clock_links(track_id, solution, clock, settings):
            lag = bleed_lag_segments.steady_lag(
                media.source,
                clock[other],
                lane_talks=lane_talks,
                near_sec=(found.latency_sec or 0.0) + path - media.shift_sec,
                settings=settings,
                other_over_lane_db=references[other] - references[track_id],
            )
            if lag is not None:
                pairs.append(
                    bleed_lag_segments.BleedPair(
                        clock[other], lane_talks, lag, references[other] - references[track_id]
                    )
                )
        return bleed_lag_segments.lag_segments(
            media.source,
            pairs,
            heard=media.heard,
            heard_peak=media.heard_peak,
            deadband_sec=settings.deadband_sec,
        )

    def place(track_id: str, steps: bleed_lag_segments.LagSteps | None) -> np.ndarray:
        media = lanes[track_id]
        if steps and media is not None:
            return _placed(media, steps.segments, size)
        found = solution.track(track_id)
        latency = (found.latency_sec if found else None) or 0.0
        ahead = round((measured.get(track_id, 0.0) + latency) / hop)
        envelope = levels[track_id]
        if ahead >= 0:
            return envelope[ahead:]
        return np.concatenate([np.full(-ahead, LEVEL_FLOOR_DB), envelope])

    def linked(track_id: str, clock: dict[str, np.ndarray]) -> int:
        return len(_clock_links(track_id, solution, clock, settings))

    clock = {ref: levels[ref]}
    first: dict[str, bleed_lag_segments.LagSteps | None] = {}
    used: dict[str, int] = {}
    pending = set(lanes)
    while ready := sorted(t for t in pending if linked(t, clock)):
        reached = dict(clock)
        for track_id in ready:
            first[track_id] = solve(track_id, reached)
            used[track_id] = linked(track_id, reached)
            clock[track_id] = place(track_id, first[track_id])
        pending -= set(ready)
    stepped: dict[str, bleed_lag_segments.LagSteps] = {}
    for track_id, steps in first.items():
        others = {t: e for t, e in clock.items() if t != track_id}
        final = solve(track_id, others) if linked(track_id, others) > used[track_id] else steps
        if final:
            stepped[track_id] = final
    return stepped


def _steps_note(steps: bleed_lag_segments.LagSteps) -> str:
    latencies = [-segment.shift_sec * 1000 for segment in steps.segments]
    return (
        f"bleed lag steps at {len(steps.segments) - 1} silences "
        f"({min(latencies):.0f}-{max(latencies):.0f} ms; step cost {steps.step_cost:g} nats)"
    )


def _timing_for(
    clip: Clip,
    segments: Sequence[bleed_lag_segments.LagSegment],
    evidence: str,
    *,
    source_window: tuple[float, float] | None = None,
) -> tuple[ClipTiming | None, float, str | None]:
    """The clip's timing map, base shift (shift at its first piece) and why it cannot be timed.

    A step sits at ``mid + delta/2`` of the quiet span for both signs, and its delta is
    against the last kept segment's shift. A segment whose quiet span is not inside the
    selected linear window adds no step. A step that does not fit its span, more steps than a
    render takes, or a clip with Bleed Restore regions, return no timing and the reason.
    """
    if source_window is None:
        view = _linear_view(clip)
        source_window = view.source_start, view.source_end
    source_start, source_end = source_window
    starts = [segment.start_sec for segment in segments]
    middle = (source_start + source_end) / 2
    fallback = segments[max(bisect_right(starts, middle) - 1, 0)].shift_sec
    steps: list[TimingStep] = []
    base: float | None = None
    last = 0.0
    for before, segment in itertools.pairwise(segments):
        quiet = segment.gap_sec
        if quiet is None or not source_start < quiet[0] or not quiet[1] < source_end:
            continue
        delta = segment.shift_sec - (before.shift_sec if base is None else last)
        if abs(delta) < MIN_STEP_GAP_SEC:
            continue
        try:
            step = TimingStep(
                at=segment.start_sec + delta / 2,
                delta_sec=delta,
                quiet=QuietSpan(start_s=quiet[0], end_s=quiet[1]),
            )
        except ValueError as exc:
            return None, fallback, f"clip {clip.id!r} step at {segment.start_sec:.2f}s: {exc}"
        if base is None:
            base = before.shift_sec
        steps.append(step)
        last = segment.shift_sec
    if base is None:
        return None, fallback, None
    if len(steps) > MAX_TIMING_STEPS:
        return (
            None,
            fallback,
            f"clip {clip.id!r} would need {len(steps)} steps (at most {MAX_TIMING_STEPS})",
        )
    if clip.bleed_restore is not None and clip.bleed_restore.regions:
        return (
            None,
            fallback,
            f"clip {clip.id!r} has Bleed Restore regions, which a timing map does not support",
        )
    try:
        return ClipTiming(steps=steps, evidence=evidence), base, None
    except ValueError as exc:
        return None, fallback, f"clip {clip.id!r} steps: {exc}"


def _timed_range(
    slipped: tuple[float, float, float],
    timing: ClipTiming,
    media_dur: float,
    *,
    keep_source_end: bool = False,
) -> tuple[float, float, float, ClipTiming | None, float] | None:
    """Final ``(source_start, source_end, timeline_start, timing, head_delta)`` for a slipped window.

    ``slipped`` is the linear window slipped to the base shift without the media tail clamp.
    The source end gives back the steps' total delta (so the timeline end holds), then clamps
    to ``media_dur``. With ``keep_source_end`` the physical media end holds instead. A step
    the final range no longer holds is dropped: its ``at`` or skipped
    span outside, or its quiet span not inside the window ``(source_start, source_end + total
    delta)`` that a rerun sees. ``head_delta`` is the delta of the steps at or before the start
    (or whose quiet span starts there), which the caller folds into the base shift. None when
    less than ``MIN_SLIP_SEC`` of audio is left or the steps do not fit.
    """
    source_start, view_end, timeline_start = slipped

    def at_head(step: TimingStep) -> bool:
        return step.at <= source_start or (
            step.quiet is not None and step.quiet.start_s <= source_start
        )

    head = [step for step in timing.steps if at_head(step)]
    steps = [step for step in timing.steps if not at_head(step)]
    while True:
        total = math.fsum(step.delta_sec for step in steps)
        source_end = media_dur if keep_source_end else view_end - total
        if media_dur > 0:
            source_end = min(source_end, media_dur)
        quiet_end = source_end + total
        if keep_source_end:
            quiet_end = min(quiet_end, source_end)
        fits = [
            step
            for step in steps
            if step.at < source_end
            and step.at + max(0.0, -step.delta_sec) <= source_end + 1e-6
            and (step.quiet is None or step.quiet.end_s < quiet_end)
        ]
        if len(fits) == len(steps):
            break
        steps = fits
    if source_end - source_start < MIN_SLIP_SEC:
        return None
    kept = timing.model_copy(update={"steps": steps}) if steps else None
    try:
        if kept is not None:
            kept.validate_within(source_start, source_end)
    except ValueError:
        return None
    return (
        source_start,
        source_end,
        timeline_start,
        kept,
        math.fsum(step.delta_sec for step in head),
    )


def _same_steps(a: ClipTiming | None, b: ClipTiming | None) -> bool:
    if a is None or b is None:
        return a is b
    return len(a.steps) == len(b.steps) and all(
        abs(x.at - y.at) <= 1e-9 and abs(x.delta_sec - y.delta_sec) <= 1e-9
        for x, y in zip(a.steps, b.steps, strict=True)
    )


def _fits_slipped_window(
    slipped: tuple[float, float, float], timing: ClipTiming, media_dur: float
) -> bool:
    """Whether the whole map fits without folding the head or shortening the window."""
    fitted = _timed_range(slipped, timing, media_dur)
    return (
        fitted is not None
        and not fitted[4]
        and _same_steps(fitted[3], timing)
        and abs(fitted[1] + math.fsum(s.delta_sec for s in timing.steps) - slipped[1]) <= 1e-9
    )


def _timing_after_tail_slip(
    clip: Clip,
    timing: ClipTiming,
    shift: float,
    segments: Sequence[bleed_lag_segments.LagSegment],
    evidence: str,
    media_dur: float,
) -> ClipTiming:
    """Admit tail steps exposed by the planned slip while retaining the original shift and window."""
    view = _linear_view(clip)
    slipped = slip_clip_to_shift(view, shift, media_duration=0.0)
    if (
        slipped is None
        or slipped[1] <= view.source_end
        or not _fits_slipped_window(slipped, timing, media_dur)
    ):
        return timing
    expanded, expanded_shift, _ = _timing_for(
        clip, segments, evidence, source_window=(slipped[0], slipped[1])
    )
    if (
        expanded is not None
        and expanded_shift == shift
        and len(expanded.steps) > len(timing.steps)
        and expanded.steps[: len(timing.steps)] == timing.steps
        and _fits_slipped_window(slipped, expanded, media_dur)
    ):
        return expanded
    return timing


def _piecewise_plan(
    plan: ClipAlignPlan,
    clip: Clip,
    lane: bleed_lag_segments.LagSteps,
    ref_shift: float,
    settings: bleed_latency.LatencySettings,
    *,
    media_dur: float | None = None,
) -> ClipAlignPlan:
    """The clip's plan from its lane's segments: one timing step at each silence the clip holds.

    The clip plays at its first segment's shift and steps at each later one, so a step skips
    or inserts only silence. A clip whose steps and base shift are those it already has
    (within the deadband) is kept where it sits.
    """
    note = _steps_note(lane)
    timing, shift, problem = _timing_for(clip, lane.segments, note)
    current = _base_shift(clip)
    if problem:
        return replace(
            plan,
            offset_sec=current - ref_shift,
            method=BLEED_LAG_KEPT_METHOD,
            detail=f"{note}; kept instead of {plan.method}",
            skipped_reason=f"{problem}; track left unchanged",
        )
    if _same_steps(timing, clip.timing) and abs(shift - current) <= settings.deadband_sec:
        return replace(
            plan,
            offset_sec=current - ref_shift,
            method=BLEED_LAG_KEPT_METHOD,
            detail=f"{note}; within the deadband of its segment; kept instead of {plan.method}",
        )
    if (
        timing is not None
        and media_dur is not None
        and clip.source_end < media_dur - DURATION_EPS_SEC
    ):
        timing = _timing_after_tail_slip(clip, timing, shift, lane.segments, note, media_dur)
    return replace(
        plan,
        offset_sec=shift - ref_shift,
        method=BLEED_LAG_METHOD,
        detail=f"{note}; instead of {plan.method}: {plan.detail}",
        timing=timing,
    )


def apply_alignment_plans(
    project: EpisodeProject, result: AlignResult, *, defaults: EffectiveConfig
) -> int:
    """Mutate clips + meta.ingest_alignment. Returns number of clips updated."""
    result._retained_timed_clips = frozenset()
    if result.skipped_reason or not result.plans:
        return 0
    by_key = {(p.track_id, p.clip_id): p for p in result.plans}
    updated = 0
    retained_timed_clips: set[tuple[str, str]] = set()
    align_meta: dict[str, SpeakerIngestAlignment] = dict(project.meta.ingest_alignment or {})

    ref_clips = (
        clips_for_track(project, result.reference_track_id) if result.reference_track_id else []
    )
    # Plans are file-time offsets against the reference file; each clip is rebased onto
    # the reference clip it overlaps most (an ingest lead-in keeps reference file L at 0).
    ref_clips = [c.model_copy() for c in ref_clips]

    for track in project.tracks:
        if track.role != TrackRole.DIALOGUE:
            continue
        clips = [c for c in project.clips if c.track_id == track.id]
        if not clips and track.media and not track.timeline_empty:
            dur = float(track.media.duration_sec or 0.0)
            clip = Clip(
                id=f"clip_{track.id}",
                track_id=track.id,
                source_start=0.0,
                source_end=dur,
                timeline_start=0.0,
            )
            project.clips.append(clip)
            clips = [clip]

        media_readers = collections.Counter(clip_media_key(project, c) for c in clips)
        staged: list[tuple[Clip, ClipAlignPlan, _Placement | None]] = []
        skip: str | None = None
        for clip in clips:
            plan = by_key.get((track.id, clip.id))
            if plan is None:
                continue
            media_dur = clip_media_duration(project, track, clip)
            placed = _planned_placement(
                project,
                track,
                clip,
                plan,
                media_readers=media_readers,
                ref_clips=ref_clips,
                media_dur=media_dur,
            )
            if placed is None and skip is None:
                skip = (
                    f"clip {clip.id!r} would leave its source file after the "
                    f"{plan.offset_sec:+.1f}s shift"
                )
            staged.append((clip, plan, placed))

        if not staged:
            continue

        if skip is None:
            snap = snapshot_clip_geometry(project, clips)
            stacks_before = {
                tuple(sorted(zip(s.track_ids, s.clip_ids, strict=True)))
                for s in same_source_timeline_overlaps(project)
            }
            for clip, plan, placed in staged:
                assert placed is not None
                clip.source_start, clip.source_end, clip.timeline_start = placed.geometry
                if plan.method == BLEED_LAG_METHOD:
                    clip.timing = (
                        placed.timing.model_copy(deep=True) if placed.timing is not None else None
                    )
            new_stacks = [
                s
                for s in same_source_timeline_overlaps(project)
                if tuple(sorted(zip(s.track_ids, s.clip_ids, strict=True))) not in stacks_before
            ]
            if new_stacks:
                restore_clip_geometry(project, snap)
                pairs = [f"{s.clip_ids[0]!r}/{s.clip_ids[1]!r}" for s in new_stacks]
                skip = f"clip pairs would stack on the same source: {_list_preview(pairs)}"

        if skip:
            log.warning("align_tracks: skipping %s: %s", track.id, skip)
            for _clip, plan, _geom in staged:
                plan.skipped_reason = f"{skip}; track left unchanged"
            continue

        for clip, plan, placed in staged:
            assert placed is not None
            plan.timing, plan.offset_sec = placed.timing, placed.offset_sec
            updated += 1
            if plan.method == "manual":
                continue  # keep the manifest's pinned meta entry
            key = ingest_alignment_meta_key(project, track, clip, multi_clip=len(clips) > 1)
            shift = _base_shift(clip)
            recorded = align_meta.get(key)
            # A clip already at its recorded placement keeps the method that put it there,
            # so a re-run that moves nothing changes nothing.
            carries_bleed_lag = (
                recorded is not None
                and recorded.align_method == BLEED_LAG_METHOD
                and plan.method in (BLEED_LAG_KEPT_METHOD, "hold")
                and not plan.skipped_reason
                and plan.candidate_offset_sec is None
                and (plan.method == BLEED_LAG_KEPT_METHOD or clip.timing is None)
            )
            at_record = (
                recorded is not None
                and abs(recorded.source_to_timeline_shift_sec - shift) <= DURATION_EPS_SEC
            )
            if carries_bleed_lag:
                if plan.method == "hold":
                    plan.offset_sec = shift - _reference_shift_at(clip, ref_clips)
                    plan.timing = None
                else:
                    plan.timing = clip.timing.model_copy(deep=True) if clip.timing else None
                plan.method = BLEED_LAG_METHOD
            if not at_record:
                align_meta[key] = SpeakerIngestAlignment.from_source_to_timeline_shift(
                    shift, align_method=plan.method
                )
            if placed.timing_guard_kept and plan.method not in (REFERENCE_METHOD, BLEED_LAG_METHOD):
                retained_timed_clips.add((track.id, clip.id))

    project.meta.ingest_alignment = align_meta or None
    refresh_timeline_duration(project)
    result._retained_timed_clips = frozenset(retained_timed_clips)
    return updated


def align_artifact_path(project: EpisodeProject) -> Path:
    """``artifacts/alignment/conversation_align.json`` (writer, rollback and readers share it)."""
    return project.artifacts_dir() / "alignment" / "conversation_align.json"


_PLACEMENT_KEYS = ("source_id", "source_start", "source_end", "rel_drift_sec")


def clip_drift_rows(project: EpisodeProject, reference_track_id: str) -> list[dict[str, Any]]:
    """Source range and relative drift vs the reference of each non-reference dialogue clip.

    Recorded on locked artifact rows and on ``align done`` / a person's waive so export
    QC can tell whether a clip still sits where it was placed. Drift accounts for its virtual pieces.
    """
    st = SessionTimeline(project)
    dialogue = {
        t.id for t in project.tracks if t.role == TrackRole.DIALOGUE and t.id != reference_track_id
    }
    return [
        {
            "track_id": c.track_id,
            "clip_id": c.id,
            "source_id": c.source_id,
            "source_start": c.source_start,
            "source_end": c.source_end,
            "rel_drift_sec": round(st.clip_relative_drift(c, reference_track_id), 4),
        }
        for c in project.clips
        if c.track_id in dialogue
    ]


def _timing_steps(plan: ClipAlignPlan) -> dict[str, Any]:
    if plan.timing is None or plan.skipped_reason:
        return {}
    return {
        "timing_steps": [
            {
                "at": step.at,
                "delta_sec": step.delta_sec,
                "quiet": step.quiet.model_dump() if step.quiet else None,
            }
            for step in plan.timing.steps
        ]
    }


def write_alignment_artifact(project: EpisodeProject, result: AlignResult) -> Path:
    path = align_artifact_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    placed = (
        {
            (r["track_id"], r["clip_id"]): r
            for r in clip_drift_rows(project, result.reference_track_id)
        }
        if result.reference_track_id
        else {}
    )
    payload = {
        "reference_track_id": result.reference_track_id,
        "skipped_reason": result.skipped_reason,
        "large_move_sec": result.large_move_sec,
        "bleed_latency": result.latency.to_dict() if result.latency else None,
        "bleed_lag_segments": {
            track_id: {
                "step_cost": steps.step_cost,
                "segments": [asdict(segment) for segment in steps.segments],
            }
            for track_id, steps in result.lag_segments.items()
        },
        "plans": [
            {
                "track_id": p.track_id,
                "clip_id": p.clip_id,
                "offset_sec": p.offset_sec,
                "method": p.method,
                "detail": p.detail,
                "gap_offset_sec": p.gap_offset_sec,
                "bleed_offset_sec": p.bleed_offset_sec,
                "same_length_prior": p.same_length_prior,
                "candidate_offset_sec": p.candidate_offset_sec,
                "acoustic_confirmed": p.acoustic_confirmed,
                "skipped_reason": p.skipped_reason,
                "proposal": p.proposal,
                **_timing_steps(p),
                **{k: (placed.get((p.track_id, p.clip_id)) or {}).get(k) for k in _PLACEMENT_KEYS},
            }
            for p in result.plans
        ],
    }
    write_json_atomic(path, payload)
    return path


ClipGeometry = tuple[str, str, float, float, float, ClipTiming | None]


def snapshot_clip_geometry(
    project: EpisodeProject, clips: Iterable[Clip] | None = None
) -> list[ClipGeometry]:
    source = clips if clips is not None else project.clips
    return [
        (
            c.track_id,
            c.id,
            c.source_start,
            c.source_end,
            c.timeline_start,
            c.timing.model_copy(deep=True) if c.timing is not None else None,
        )
        for c in source
    ]


def restore_clip_geometry(project: EpisodeProject, snap: list[ClipGeometry]) -> None:
    by_id = {(c.track_id, c.id): c for c in project.clips}
    for track_id, cid, source_start, source_end, timeline_start, timing in snap:
        clip = by_id.get((track_id, cid))
        if clip is None:
            continue
        clip.source_start = source_start
        clip.source_end = source_end
        clip.timeline_start = timeline_start
        clip.timing = timing


def run_conversation_align(
    project: EpisodeProject,
    *,
    defaults: EffectiveConfig,
) -> AlignResult:
    result = plan_conversation_alignment(project, defaults=defaults)
    if result.skipped_reason:
        write_alignment_artifact(project, result)
        return result
    clips = [clip.model_copy(deep=True) for clip in project.clips]
    try:
        apply_alignment_plans(project, result, defaults=defaults)
        write_alignment_artifact(project, result)
    except Exception:
        project.clips = clips
        align_artifact_path(project).unlink(missing_ok=True)
        raise
    return result


def alignment_fingerprint(project: EpisodeProject) -> str:
    parts: list[str] = []
    for clip in sorted(project.clips, key=lambda c: (c.track_id, c.id)):
        part = (
            f"{clip.track_id}:{clip.id}:{clip.source_start:.4f}:"
            f"{clip.source_end:.4f}:{clip.timeline_start:.4f}"
        )
        if clip.timing is not None:
            steps = ",".join(f"{s.at:.4f}/{s.delta_sec:.4f}" for s in clip.timing.steps)
            part += f":t{clip.timeline_end:.4f}:{steps}"
        parts.append(part)
    meta = project.meta.ingest_alignment or {}
    for key in sorted(meta.keys()):
        a = meta[key]
        parts.append(
            f"{key}:{a.session_start_in_file_sec:.4f}:{a.content_align_sec:.4f}:{a.align_method}"
        )
    return short_digest("|".join(parts))

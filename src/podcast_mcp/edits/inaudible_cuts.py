from __future__ import annotations

import logging
import math
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import numpy as np

from podcast_mcp.config.defaults import (
    DEFAULT_MICRO_FADE_MS,
    EffectiveConfig,
    join_micro_fade_ms,
)
from podcast_mcp.edits.audio_cache import TrackAudioCache, track_level_profile
from podcast_mcp.engines.align import load_mono_window
from podcast_mcp.engines.level_profile import LevelProfile, file_level_profile
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject, Track, Transcript, TranscriptWord
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.dsp import clamp
from podcast_mcp.util.intervals import HalfOpenIntervalIndex
from podcast_mcp.util.timebase import SourceSec, TimelineSec
from podcast_mcp.util.tracks import recording_audio_path, track_audio_path

CutMode = Literal["vocal_transcript_guided", "waveform_only"]
log = logging.getLogger(__name__)


@dataclass(frozen=True)
class InaudibleCutConfig:
    enabled: bool = True
    search_window_ms: int = 40
    max_shift_ms: int = 80
    min_word_margin_ms: int = 5
    micro_fade_ms: int = DEFAULT_MICRO_FADE_MS
    weight_energy: float = 0.65
    weight_zero_cross: float = 0.2
    weight_continuity: float = 0.15
    # Short filler/NL cuts: extend end through a voiced blob that straddles the
    # word-timed boundary (ASR often ends "um" early while energy continues).
    short_cut_max_sec: float = 1.2
    trailing_energy_extend_ms: int = 350
    # Levels are dB over the track's voice floor (``LevelProfile.voice_floor_db``).
    trailing_energy_hot_over_floor_db: float = 6.0
    trailing_energy_quiet_over_floor_db: float = -3.0
    trailing_energy_hop_ms: int = 10
    # After a cut ends at a word boundary, absorb quiet dead air up to the next
    # word so restarts/ripples do not leave a double-breath. Only runs when the
    # entire gap to the next word is within max_sec (skips long silences).
    absorb_trailing_silence: bool = True
    absorb_trailing_silence_retain_sec: float = 0.4
    absorb_trailing_silence_max_sec: float = 2.0
    absorb_trailing_silence_quiet_over_floor_db: float = -3.0

    @classmethod
    def from_defaults(cls, defaults: EffectiveConfig) -> InaudibleCutConfig:
        cfg = defaults.get("inaudible_cuts", {})
        w = cfg.get("weights", {})
        return cls(
            enabled=bool(cfg.get("enabled", True)),
            search_window_ms=int(cfg.get("search_window_ms", 40)),
            max_shift_ms=int(cfg.get("max_shift_ms", 80)),
            min_word_margin_ms=int(cfg.get("min_word_margin_ms", 5)),
            micro_fade_ms=join_micro_fade_ms(defaults),
            weight_energy=float(w.get("energy", 0.65)),
            weight_zero_cross=float(w.get("zero_cross", 0.2)),
            weight_continuity=float(w.get("continuity", 0.15)),
            short_cut_max_sec=float(cfg.get("short_cut_max_sec", 1.2)),
            trailing_energy_extend_ms=int(cfg.get("trailing_energy_extend_ms", 350)),
            trailing_energy_hot_over_floor_db=float(
                cfg.get("trailing_energy_hot_over_floor_db", 6.0)
            ),
            trailing_energy_quiet_over_floor_db=float(
                cfg.get("trailing_energy_quiet_over_floor_db", -3.0)
            ),
            trailing_energy_hop_ms=int(cfg.get("trailing_energy_hop_ms", 10)),
            absorb_trailing_silence=bool(cfg.get("absorb_trailing_silence", True)),
            absorb_trailing_silence_retain_sec=float(
                cfg.get("absorb_trailing_silence_retain_sec", 0.4)
            ),
            absorb_trailing_silence_max_sec=float(cfg.get("absorb_trailing_silence_max_sec", 2.0)),
            absorb_trailing_silence_quiet_over_floor_db=float(
                cfg.get("absorb_trailing_silence_quiet_over_floor_db", -3.0)
            ),
        )


@dataclass(frozen=True)
class OptimizedCutRange:
    start: float
    end: float
    mode: CutMode
    shifted_start_ms: float
    shifted_end_ms: float
    confidence: float
    details: dict[str, float | str]


def detect_track_cut_mode(track: Track) -> CutMode:
    return "vocal_transcript_guided" if track.role.value == "dialogue" else "waveform_only"


@dataclass(frozen=True)
class CutWordIndex:
    """Read-only transcript facts shared by candidate workers for one track."""

    boundaries: tuple[tuple[float, int], ...]
    retained: tuple[tuple[float, float, float], ...]
    starts: tuple[float, ...]
    first_live: tuple[int, ...]
    first_audible: tuple[int, ...]
    original_starts: tuple[float, ...]
    bleed_index: HalfOpenIntervalIndex
    live_spans: tuple[tuple[float, float], ...]
    live_index: HalfOpenIntervalIndex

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
    def _index_words(cls, words: list[TranscriptWord], track_id: str) -> CutWordIndex:
        live_spans = tuple(
            (float(w.start), float(w.end)) for w in words if not w.suppressed and w.end > w.start
        )
        boundaries = sorted(
            (float(boundary), ordinal)
            for i, w in enumerate(words)
            if not w.suppressed
            for ordinal, boundary in ((2 * i, w.start), (2 * i + 1, w.end))
        )
        retained = sorted(
            (float(boundary), float(w.start), float(w.end))
            for w in words
            if not w.suppressed
            for boundary in (w.start, w.end)
        )
        starts_with_indexes = sorted((float(w.start), i) for i, w in enumerate(words))
        starts = tuple(start for start, _ in starts_with_indexes)
        first_live: list[int] = [len(words)] * len(starts)
        first_audible: list[int] = [len(words)] * len(starts)
        live = audible = len(words)
        for pos in range(len(starts) - 1, -1, -1):
            i = starts_with_indexes[pos][1]
            w = words[i]
            if w.end > w.start:
                live = min(live, i)
                if not w.suppressed:
                    audible = min(audible, i)
            first_live[pos] = live
            first_audible[pos] = audible
        bleed = (
            (float(w.start), float(w.end))
            for w in words
            if w.audibility_status == "bleed"
            or (w.speaker_match_track and w.speaker_match_track != track_id)
        )
        return cls(
            tuple(boundaries),
            tuple(retained),
            starts,
            tuple(first_live),
            tuple(first_audible),
            tuple(float(w.start) for w in words),
            HalfOpenIntervalIndex.build(bleed),
            live_spans,
            HalfOpenIntervalIndex.build(live_spans),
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


def _zero_crossing_score(samples: np.ndarray, idx: int) -> float:
    if idx <= 0 or idx >= samples.size - 1:
        return abs(float(samples[idx]))
    prev_v = float(samples[idx - 1])
    cur_v = float(samples[idx])
    nxt_v = float(samples[idx + 1])
    crossed = (prev_v <= 0 <= cur_v) or (cur_v <= 0 <= nxt_v) or (prev_v * cur_v < 0)
    if crossed:
        return 0.0
    return min(abs(prev_v), abs(cur_v), abs(nxt_v))


def _score_samples(samples: np.ndarray, idx: int, config: InaudibleCutConfig) -> float:
    left = max(0, idx - 16)
    right = min(samples.size, idx + 16)
    local = samples[left:right] if right > left else samples
    local_rms = float(np.sqrt(np.mean(local**2))) if local.size else 1.0
    amp = abs(float(samples[idx]))
    zero_cross = _zero_crossing_score(samples, idx)
    continuity = abs(float(samples[min(samples.size - 1, idx + 1)] - samples[max(0, idx - 1)]))
    return (
        config.weight_energy * (amp + local_rms)
        + config.weight_zero_cross * zero_cross
        + config.weight_continuity * continuity
    )


_SCORE_HALF_WINDOW = 16
_EDGE_COUNTS_F64 = np.concatenate((np.arange(16, 32), np.arange(32, 16, -1))).astype(np.float64)
_EDGE_COUNTS_F32 = _EDGE_COUNTS_F64.astype(np.float32)
_EDGE_COUNTS_F32.flags.writeable = _EDGE_COUNTS_F64.flags.writeable = False


def _score_all_samples(samples: np.ndarray, config: InaudibleCutConfig) -> np.ndarray:
    """:func:`_score_samples` of every index; vectorized for windows wider than 32 samples."""
    size = samples.size
    if size == 0:
        return np.empty(0, dtype=np.float64)
    lo, hi = _SCORE_HALF_WINDOW, size - _SCORE_HALF_WINDOW
    if hi <= lo:
        return np.array([_score_samples(samples, i, config) for i in range(size)], dtype=np.float64)
    sq = samples**2
    mean_dtype = sq.dtype if np.issubdtype(sq.dtype, np.floating) else np.dtype(np.float64)
    local_rms = np.empty(size, dtype=np.float64)
    win = np.lib.stride_tricks.sliding_window_view(sq, 2 * lo)[: hi - lo]
    local_rms[lo:hi] = np.sqrt(win.sum(axis=1) / mean_dtype.type(2 * lo))
    edge_sums = np.array(
        [
            *(sq[:e].sum() for e in range(lo, 2 * lo)),
            *(sq[s:].sum() for s in range(size - 2 * lo, hi)),
        ],
        dtype=mean_dtype,
    )
    counts = _EDGE_COUNTS_F32 if mean_dtype == np.float32 else _EDGE_COUNTS_F64
    edge_rms = np.sqrt(edge_sums / counts).astype(np.float64)
    local_rms[:lo], local_rms[hi:] = edge_rms[:lo], edge_rms[lo:]
    prev, nxt = (
        np.concatenate((samples[:1], samples[:-1])),
        np.concatenate((samples[1:], samples[-1:])),
    )
    crossed = (
        ((prev <= 0) & (samples >= 0))
        | ((samples <= 0) & (nxt >= 0))
        | (prev.astype(np.float64) * samples.astype(np.float64) < 0)
    )
    abs_cur = np.abs(samples).astype(np.float64)
    zero_cross = np.where(
        crossed, 0.0, np.minimum(np.minimum(np.abs(prev), np.abs(samples)), np.abs(nxt))
    ).astype(np.float64)
    zero_cross[0], zero_cross[-1] = abs_cur[0], abs_cur[-1]
    return (
        config.weight_energy * (abs_cur + local_rms)
        + config.weight_zero_cross * zero_cross
        + config.weight_continuity * np.abs(nxt - prev).astype(np.float64)
    )


def _read_audio_window(
    path: Path, start: float, duration: float, sample_rate: int, audio_cache: TrackAudioCache | None
) -> np.ndarray:
    if audio_cache is not None and audio_cache.waveform.sample_rate == sample_rate:
        return audio_cache.window(start, start + duration)
    return load_mono_window(path, start_sec=start, duration_sec=duration, sample_rate=sample_rate)


def _snap_boundary_to_waveform(
    path: Path,
    center_time: float,
    *,
    config: InaudibleCutConfig,
    sample_rate: int = 16000,
    side_window_sec: float | None = None,
    audio_cache: TrackAudioCache | None = None,
) -> float:
    window = side_window_sec if side_window_sec is not None else config.search_window_ms / 1000.0
    start = max(0.0, center_time - window)
    duration = max(0.01, window * 2)
    samples = _read_audio_window(path, start, duration, sample_rate, audio_cache)
    if samples.size < 8:
        return center_time
    scores = _score_all_samples(samples, config)
    best = int(np.argmin(np.where(np.isnan(scores), np.inf, scores)))
    return start + (best / sample_rate)


def _rms_db_hops(
    samples: np.ndarray, sample_rate: int, *, hop_ms: int
) -> list[tuple[float, float]]:
    """Return (offset_sec_from_window_start, rms_db) hops."""
    hop = max(1, int(sample_rate * hop_ms / 1000.0))
    count = samples.size // hop
    if count == 0:
        return []
    frames = samples[: count * hop].reshape(count, hop)
    rms = np.sqrt(np.square(frames, dtype=np.float64).sum(axis=1) / hop) + 1e-12
    return [(i * hop / sample_rate, 20.0 * math.log10(r)) for i, r in enumerate(rms.tolist())]


def _next_word_start_at_or_after(
    project: EpisodeProject, track_id: str, t: float, word_index: CutWordIndex | None = None
) -> float | None:
    """Start of the first transcript word with ``start >= t``."""
    if word_index is not None:
        return word_index.next_start(project, track_id, t - 1e-9)
    tr = project.transcript_for_track(track_id)
    if not tr:
        return None
    for w in tr.words:
        if w.end <= w.start:
            continue
        if w.start >= t - 1e-9:
            return float(w.start)
    return None


def _quietest_hop_end(
    path: Path,
    cut_end: float,
    search_limit: float,
    *,
    config: InaudibleCutConfig,
    sample_rate: int,
    audio_cache: TrackAudioCache | None,
) -> tuple[float, float, float] | None:
    """Return (new_end, end_db, quietest_db) for hops in ``[cut_end, search_limit]``.

    Picks the absolute quietest hop; earliest wins only on near-ties (≤0.5 dB).
    """
    if search_limit <= cut_end + 0.005:
        return None
    look_start = max(0.0, cut_end - 0.02)
    look_dur = search_limit - look_start
    if look_dur < 0.02:
        return None
    try:
        samples = _read_audio_window(path, look_start, look_dur, sample_rate, audio_cache)
    except Exception as exc:
        log.debug("Could not inspect trailing audio near %.3fs: %s", cut_end, exc)
        return None
    if samples.size < 8:
        return None

    hops = _rms_db_hops(samples, sample_rate, hop_ms=config.trailing_energy_hop_ms)
    if not hops:
        return None

    end_rel = cut_end - look_start
    near_end = [db for t, db in hops if abs(t - end_rel) <= 0.015]
    after = [(t, db) for t, db in hops if t >= end_rel - 1e-9]
    if not after:
        return None
    end_db = max(near_end) if near_end else after[0][1]
    quietest_db = min(db for _, db in after)
    # Absolute quietest; earliest only among near-ties so we don't stop on a
    # shallow trough that sits 1-2 dB above a deeper quiet later in the window.
    plateau = [(t, db) for t, db in after if db <= quietest_db + 0.5]
    best_t = min(plateau, key=lambda x: x[0])[0]
    return look_start + best_t, end_db, quietest_db


def _extend_end_past_trailing_energy(
    path: Path,
    cut_start: float,
    cut_end: float,
    *,
    config: InaudibleCutConfig,
    floor_db: float,
    sample_rate: int = 16000,
    audio_cache: TrackAudioCache | None = None,
    search_until: float | None = None,
) -> tuple[float, bool]:
    """Push cut_end to the quietest place before the next word (within max extend).

    Prefers the quietest RMS hop in ``[cut_end, min(next_word_start, cut_end+max)]``.
    If that window is still hot (overlapping next-word onset), may chew further
    within ``trailing_energy_extend_ms`` to clear the blob.

    Returns (new_end, extended).
    """
    max_extend = config.trailing_energy_extend_ms / 1000.0
    if max_extend <= 0 or (cut_end - cut_start) > config.short_cut_max_sec:
        return cut_end, False

    hard_cap = cut_end + max_extend
    search_limit = hard_cap
    if search_until is not None and search_until > cut_end:
        search_limit = min(hard_cap, search_until)

    picked = _quietest_hop_end(
        path,
        cut_end,
        search_limit,
        config=config,
        sample_rate=sample_rate,
        audio_cache=audio_cache,
    )
    if picked is None:
        return cut_end, False
    new_end, end_db, quietest_db = picked

    hot = floor_db + config.trailing_energy_hot_over_floor_db
    quiet = floor_db + config.trailing_energy_quiet_over_floor_db
    improve_db = 3.0
    # Still hot at the next-word boundary: allow chewing into the next token
    # within hard_cap so overlapping filler energy is cleared.
    if quietest_db >= hot and search_limit < hard_cap - 0.01:
        expanded = _quietest_hop_end(
            path,
            cut_end,
            hard_cap,
            config=config,
            sample_rate=sample_rate,
            audio_cache=audio_cache,
        )
        if expanded is not None:
            new_end, end_db, quietest_db = expanded

    needs = end_db >= hot or end_db > quiet or quietest_db < end_db - improve_db
    if not needs or quietest_db >= end_db - 0.5:
        return cut_end, False
    if new_end <= cut_end + 1e-4:
        return cut_end, False
    return min(new_end, hard_cap), True


def _region_is_quiet(
    path: Path,
    start: float,
    end: float,
    *,
    quiet_db: float,
    hop_ms: int,
    sample_rate: int,
    audio_cache: TrackAudioCache | None,
) -> bool:
    """True when every RMS hop in ``[start, end]`` is at or below ``quiet_db``."""
    if end <= start + 0.01:
        return True
    try:
        samples = _read_audio_window(path, start, end - start, sample_rate, audio_cache)
    except Exception as exc:
        log.debug("Could not inspect quiet audio from %.3fs to %.3fs: %s", start, end, exc)
        return False
    if samples.size < 8:
        return False
    hops = _rms_db_hops(samples, sample_rate, hop_ms=hop_ms)
    if not hops:
        return False
    return max(db for _, db in hops) <= quiet_db


def _absorb_trailing_silence(
    project: EpisodeProject,
    track_id: str,
    path: Path,
    cut_end: float,
    *,
    level_profile: LevelProfile,
    config: InaudibleCutConfig,
    sample_rate: int = 16000,
    audio_cache: TrackAudioCache | None = None,
    word_index: CutWordIndex | None = None,
) -> tuple[float, bool]:
    """Extend ``cut_end`` through quiet air before the next word, keeping a breath.

    Only absorbs when the next transcript word is within
    ``absorb_trailing_silence_max_sec`` so long silences / peer tracks with a
    distant next word are left alone (safe for multitrack ripple medians).
    """
    if not config.absorb_trailing_silence:
        return cut_end, False
    retain = max(0.05, float(config.absorb_trailing_silence_retain_sec))
    max_gap = max(retain + 0.05, float(config.absorb_trailing_silence_max_sec))
    next_start = _next_word_start_at_or_after(project, track_id, cut_end, word_index)
    if next_start is None:
        return cut_end, False
    gap = next_start - cut_end
    if gap <= retain + 0.02 or gap > max_gap:
        return cut_end, False
    target = next_start - retain
    quiet_db = level_profile.voice_floor_db + config.absorb_trailing_silence_quiet_over_floor_db
    if not _region_is_quiet(
        path,
        cut_end,
        next_start,
        quiet_db=quiet_db,
        hop_ms=config.trailing_energy_hop_ms,
        sample_rate=sample_rate,
        audio_cache=audio_cache,
    ):
        return cut_end, False
    return target, True


def _effective_cut_optimization_enabled(
    config: InaudibleCutConfig, force_enabled: bool | None
) -> bool:
    return config.enabled if force_enabled is None else force_enabled


def optimize_source_cut_range(
    project: EpisodeProject,
    track_id: str,
    start: float,
    end: float,
    *,
    config: InaudibleCutConfig | None = None,
    force_enabled: bool | None = None,
    audio_cache: TrackAudioCache | None = None,
    word_index: CutWordIndex | None = None,
    source_id: str | None = None,
    defaults: EffectiveConfig,
) -> OptimizedCutRange:
    cfg = config or InaudibleCutConfig.from_defaults(defaults=defaults)
    enabled = _effective_cut_optimization_enabled(cfg, force_enabled)
    track = project.track_by_id(track_id)
    if not track:
        return OptimizedCutRange(
            start=start,
            end=end,
            mode="waveform_only",
            shifted_start_ms=0.0,
            shifted_end_ms=0.0,
            confidence=0.0,
            details={"strategy": "passthrough:no-track"},
        )
    mode = detect_track_cut_mode(track)
    if end <= start:
        raise CodedValueError(
            "end must be after start. Pick an end later than the start.",
            code="range_end_before_start",
        )
    max_shift = cfg.max_shift_ms / 1000.0
    orig_start, orig_end = start, end
    trailing_extended = False
    silence_absorbed = False
    src: Path | None = None
    selected_audio_cache = audio_cache if source_id is None else None
    if enabled and mode == "vocal_transcript_guided":
        start = _nearest_word_boundary(project, track_id, start, max_shift, word_index)
        end = _nearest_word_boundary(project, track_id, end, max_shift, word_index)
    if enabled:
        try:
            src = (
                recording_audio_path(project, track_id, source_id)
                if source_id is not None
                else track_audio_path(project, track_id)
            )
            start = _snap_boundary_to_waveform(
                src, start, config=cfg, audio_cache=selected_audio_cache
            )
            end = _snap_boundary_to_waveform(src, end, config=cfg, audio_cache=selected_audio_cache)
        except Exception as exc:
            log.debug("Could not snap cut boundaries for %s: %s", track_id, exc)
            src = None
    start = clamp(start, max(0.0, orig_start - max_shift), orig_start + max_shift)
    end = clamp(end, max(start + 0.001, orig_end - max_shift), orig_end + max_shift)
    if end <= start + 1e-4:
        end = max(orig_end, start + 0.01)
    margin_sec = cfg.min_word_margin_ms / 1000.0
    if enabled and mode == "vocal_transcript_guided" and margin_sec > 0:
        kept_bounds = (
            word_index.retained_view(orig_start, orig_end)
            if word_index is not None
            else _retained_word_boundaries(
                project, track_id, exclude_start=orig_start, exclude_end=orig_end
            )
        )
        start = _enforce_word_margin(start, orig_start, kept_bounds, margin_sec, max_shift)
        end = _enforce_word_margin(end, orig_end, kept_bounds, margin_sec, max_shift)
        if end <= start + 1e-4:
            end = max(orig_end, start + 0.01)
    # After word-margin snap, short dialogue cuts may still end mid-filler energy
    # (ASR ends "um" early). Prefer the quietest point before the next word
    # (within trailing_energy_extend_ms); chew into the next token only when
    # that window is still hot.
    if enabled and mode == "vocal_transcript_guided" and src is not None:
        profile: LevelProfile | None = None
        try:
            search_until = _next_word_start_at_or_after(project, track_id, end, word_index)
            profile = (
                file_level_profile(src)
                if source_id is not None
                else track_level_profile(project, track_id, selected_audio_cache)
            )
            end, trailing_extended = _extend_end_past_trailing_energy(
                src,
                start,
                end,
                config=cfg,
                floor_db=profile.voice_floor_db,
                audio_cache=selected_audio_cache,
                search_until=search_until,
            )
        except Exception as exc:
            log.debug("Could not extend trailing energy for %s: %s", track_id, exc)
            trailing_extended = False
        if end <= start + 1e-4:
            end = max(orig_end, start + 0.01)
        if profile is not None:
            try:
                end, silence_absorbed = _absorb_trailing_silence(
                    project,
                    track_id,
                    src,
                    end,
                    level_profile=profile,
                    config=cfg,
                    audio_cache=selected_audio_cache,
                    word_index=word_index,
                )
            except Exception as exc:
                log.debug("Could not absorb trailing silence for %s: %s", track_id, exc)
                silence_absorbed = False
        if end <= start + 1e-4:
            end = max(orig_end, start + 0.01)
    shifted_start_ms = (start - orig_start) * 1000.0
    shifted_end_ms = (end - orig_end) * 1000.0
    # Confidence: intentional extends should not tank score alone.
    shift_budget = cfg.max_shift_ms * 2 + (
        cfg.trailing_energy_extend_ms if trailing_extended else 0
    )
    if silence_absorbed:
        shift_budget += int(cfg.absorb_trailing_silence_max_sec * 1000)
    conf = max(0.0, 1.0 - (abs(shifted_start_ms) + abs(shifted_end_ms)) / max(1.0, shift_budget))
    strategy = "word+waveform" if mode == "vocal_transcript_guided" else "waveform"
    if trailing_extended:
        strategy = f"{strategy}+trailing_energy"
    if silence_absorbed:
        strategy = f"{strategy}+absorb_silence"
    return OptimizedCutRange(
        start=start,
        end=end,
        mode=mode,
        shifted_start_ms=shifted_start_ms,
        shifted_end_ms=shifted_end_ms,
        confidence=round(conf, 3),
        details={
            "strategy": strategy,
            "search_window_ms": float(cfg.search_window_ms),
            "max_shift_ms": float(cfg.max_shift_ms),
            "trailing_energy_extended": trailing_extended,
            "absorb_trailing_silence": silence_absorbed,
        },
    )


def _source_to_timeline(project: EpisodeProject, track_id: str, source_sec: float) -> float:
    return float(
        SessionTimeline(project).source_to_timeline_clamped(track_id, SourceSec(source_sec))
    )


def optimize_timeline_cut_range(
    project: EpisodeProject,
    track_id: str,
    timeline_start: float,
    timeline_end: float,
    *,
    config: InaudibleCutConfig | None = None,
    force_enabled: bool | None = None,
    defaults: EffectiveConfig,
) -> OptimizedCutRange:
    if timeline_end <= timeline_start:
        raise CodedValueError(
            "timeline_end must be after timeline_start. Pick a timeline_end later than timeline_start.",
            code="range_end_before_start",
        )
    st = SessionTimeline(project)
    source_start = st.timeline_to_source(track_id, TimelineSec(timeline_start))
    source_end = st.timeline_to_source(track_id, TimelineSec(timeline_end))
    if source_start is None or source_end is None or source_end <= source_start:
        track = project.track_by_id(track_id)
        return OptimizedCutRange(
            start=timeline_start,
            end=timeline_end,
            mode=detect_track_cut_mode(track) if track else "waveform_only",
            shifted_start_ms=0.0,
            shifted_end_ms=0.0,
            confidence=0.0,
            details={"strategy": "passthrough"},
        )
    cfg = config or InaudibleCutConfig.from_defaults(defaults=defaults)
    enabled = _effective_cut_optimization_enabled(cfg, force_enabled)
    optimized = optimize_source_cut_range(
        project,
        track_id,
        source_start,
        source_end,
        config=cfg,
        force_enabled=enabled,
        defaults=defaults,
    )
    return OptimizedCutRange(
        start=(
            _source_to_timeline(project, track_id, optimized.start) if enabled else timeline_start
        ),
        end=(_source_to_timeline(project, track_id, optimized.end) if enabled else timeline_end),
        mode=optimized.mode,
        shifted_start_ms=(optimized.start - source_start) * 1000.0,
        shifted_end_ms=(optimized.end - source_end) * 1000.0,
        confidence=optimized.confidence,
        details=optimized.details,
    )


def recommend_micro_fades(
    config: InaudibleCutConfig | None = None, *, defaults: EffectiveConfig
) -> dict[str, int]:
    cfg = config or InaudibleCutConfig.from_defaults(defaults=defaults)
    fade = max(1, cfg.micro_fade_ms)
    return {"fade_in_ms": fade, "fade_out_ms": fade}

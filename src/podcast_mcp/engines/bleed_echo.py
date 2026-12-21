"""Same-room bleed between dialogue mics, heard as a doubled voice in the mix.

Two people in one room each reach the other's mic a few milliseconds late and
some decibels down. Per-word bleed classification (``audio_audit``) says which
*words* are on the wrong mic; this module measures the *acoustic path*: in frames
where speaker A is in voice and mic B is open on its own scale, is B's audio a delayed
copy of A, at one consistent lag, and far more often than chance? For the audition
context it runs on fresh timeline stems (the audio the listener hears, on one clock
for every track) over a bounded span around the audition window, cached in-process
by stem revision; reconcile runs the same statistic over whole tracks it has already
decoded (``echo_risk_pairs``) to know which mic pairs carry bleed (#774).

Design measured on the lab tape (#775): one correlation function summed over all
co-open frames did not separate the same-room pair from a remote one, because
Zoom's suppression makes bleed intermittent and each speaker's own speech
dominates the sum. Per-frame correlation peaks with lag clustering did, but chance
peaks between independent voices also cluster near 0 ms (full overlap gives the
normalised correlation its largest variance at small lags), which is where a
same-room path sits. So every pair is scored against its own null: the same
statistic on the same two mics with one of them shifted by several seconds, where
independence holds by construction. A pair is a risk only when its rate of
lag-consistent copy frames beats the largest null rate by a margin: a stationary
periodic voice correlates with itself at any shift, but at lags spread over its
period multiples, so the one-lag cluster is what a real acoustic path adds.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from functools import lru_cache
from itertools import permutations
from pathlib import Path
from typing import Any

import numpy as np

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.bleed_delay import (
    LongDelayConfig,
    LongDelayEvidence,
    measure_long_delay_regions,
)
from podcast_mcp.engines.bleed_echo_lag import consistent_copies, steady_or_drift
from podcast_mcp.engines.bleed_echo_ncc import frame_lag_copy_rows
from podcast_mcp.engines.debleed_samples import Samples, iter_spans
from podcast_mcp.engines.envelope_lag import OPEN_UNDER_VOICE_DB
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.level_profile import file_level_profile
from podcast_mcp.engines.play_audit import stem_is_fresh
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.dsp import DIGITAL_SILENCE_RMS, frame_rms_db
from podcast_mcp.util.project_state import FileRevision, file_revision
from podcast_mcp.util.tracks import dialogue_track_ids, existing_stem_path


@dataclass(frozen=True)
class EchoConfig:
    sample_rate: int = 8000
    frame_sec: float = 0.05
    max_lag_sec: float = 0.30
    source_under_voice_db: float = 25.0
    open_under_voice_db: float = OPEN_UNDER_VOICE_DB
    dominance_db: float = 6.0
    # Per-frame peak NCC at which the other mic holds a copy of the source.
    copy_ncc: float = 0.25
    lag_tolerance_ms: float = 1.5
    # Two recorders' clocks run apart by 50 to 100 ppm (30 to 60 ms over 600 s), so the
    # copies' lag may also follow a line up to this steep. The best line is scored against
    # a null searched the same way and replaces the steady lag only when it is the less
    # probable under its null (#5589).
    max_drift_ppm: float = 150.0
    min_copy_frames: int = 20
    min_consistent_frames: int = 12
    # The null: the same pair with the bleed mic shifted by these many seconds (wrapped
    # inside the span), sampled on at most ``null_max_frames`` dominated frames each and
    # pooled into one rate.
    null_shifts_sec: tuple[float, ...] = (-31.7, -23.3, -13.1, -7.3, 7.3, 13.1, 23.3, 31.7)
    null_max_frames: int = 400
    null_min_dominated: int = 10
    # The observed count of lag-consistent copies must be improbable under the pooled
    # null rate (one-sided binomial tail at most ``null_p_max``) and at least
    # ``null_margin`` times the null rate, so a long span cannot flag a small excess.
    null_p_max: float = 0.001
    null_margin: float = 1.5
    # Timeline seconds analysed, centred on the audition window.
    analysis_span_sec: float = 600.0
    max_examples: int = 3
    measure_long_delays: bool = False
    long_delay_max_windows: int = 24


@dataclass(frozen=True)
class EchoPairProfile:
    """How much of ``source_track_id``'s voice ``bleed_track_id`` carries, and at what lag."""

    source_track_id: str
    bleed_track_id: str
    span_start: float
    span_end: float
    dominated_frames: int
    copy_frames: int
    consistent_frames: int
    lag_ms: float | None
    level_db: float | None
    examples: tuple[float, ...]
    null_runs: int
    null_copy_rate: float | None
    null_consistent_rate: float | None
    long_delay_regions: tuple[LongDelayEvidence, ...] = ()
    # The copies' lag trend in parts per million (positive: the copy falls further behind).
    # 0 when the lag holds steady or nothing was measured.
    drift_ppm: float = 0.0
    # With drift, the timeline second where ``lag_ms`` holds: the median time of the
    # consistent copies. None for a steady lag.
    lag_at_sec: float | None = None

    def lag_phrase(self) -> str:
        """The lag in words; with drift, also where it holds and how fast it walks."""
        if self.lag_ms is None:
            return "an unresolved lag"
        if self.lag_at_sec is None or not round(self.drift_ppm):
            return f"{self.lag_ms:+.1f} ms lag"
        drift = f"at {self.lag_at_sec:.0f}s, drifting {self.drift_ppm:+.0f} ppm"
        return f"{self.lag_ms:+.1f} ms lag ({drift})"

    @property
    def copy_rate(self) -> float:
        return self.copy_frames / self.dominated_frames if self.dominated_frames else 0.0

    @property
    def consistent_rate(self) -> float:
        return self.consistent_frames / self.dominated_frames if self.dominated_frames else 0.0

    @property
    def null_ratio(self) -> float | None:
        if not self.null_consistent_rate:
            return None
        return self.consistent_rate / self.null_consistent_rate

    @property
    def p_value(self) -> float | None:
        """One-sided binomial tail: consistent frames this many or more under the null rate."""
        if self.null_consistent_rate is None or not self.dominated_frames:
            return None
        return binomial_tail(
            self.consistent_frames, self.dominated_frames, self.null_consistent_rate
        )

    def echo_risk(self, config: EchoConfig) -> bool:
        p, ratio = self.p_value, self.null_ratio
        if p is None or ratio is None:
            return False
        return (
            self.copy_frames >= config.min_copy_frames
            and self.consistent_frames >= config.min_consistent_frames
            and p <= config.null_p_max
            and ratio >= config.null_margin
        )

    def to_dict(self, config: EchoConfig) -> dict[str, Any]:
        d = asdict(self)
        d["examples"] = [round(t, 2) for t in self.examples]
        d["span_start"] = round(self.span_start, 2)
        d["span_end"] = round(self.span_end, 2)
        d["copy_rate"] = round(self.copy_rate, 3)
        d["consistent_rate"] = round(self.consistent_rate, 3)
        d["null_ratio"] = None if self.null_ratio is None else round(self.null_ratio, 2)
        d["p_value"] = None if self.p_value is None else float(f"{self.p_value:.3g}")
        d["drift_ppm"] = round(self.drift_ppm, 1)
        d["lag_at_sec"] = None if self.lag_at_sec is None else round(self.lag_at_sec, 2)
        for key in ("lag_ms", "level_db", "null_copy_rate", "null_consistent_rate"):
            if d[key] is not None:
                d[key] = round(d[key], 3 if key.startswith("null") else 2)
        d["thresholds"] = {
            "copy_ncc": config.copy_ncc,
            "min_copy_frames": config.min_copy_frames,
            "min_consistent_frames": config.min_consistent_frames,
            "lag_tolerance_ms": config.lag_tolerance_ms,
            "null_p_max": config.null_p_max,
            "null_margin": config.null_margin,
        }
        supported = [row for row in self.long_delay_regions if row.supported]
        d["long_delay_regions"] = [row.to_dict() for row in supported[: config.max_examples]]
        d["long_delay_summary"] = {
            "measured_windows": len(self.long_delay_regions),
            "supported_windows": len(supported),
            "lag_ms": float(np.median([row.lag_ms for row in supported])) if supported else None,
            "owner_absence_proven": False,
        }
        return d


def binomial_tail(k: int, n: int, p: float) -> float:
    """P(X >= k) for X ~ Binomial(n, p), summed exactly in log space."""
    if k <= 0:
        return 1.0
    if k > n or p <= 0.0:
        return 0.0
    if p >= 1.0:
        return 1.0
    log_p, log_q = math.log(p), math.log1p(-p)
    total = 0.0
    for j in range(k, n + 1):
        log_term = (
            math.lgamma(n + 1)
            - math.lgamma(j + 1)
            - math.lgamma(n - j + 1)
            + j * log_p
            + (n - j) * log_q
        )
        total += math.exp(log_term)
    return min(1.0, total)


def _open_and_dominated(
    src_db: np.ndarray,
    bld_db: np.ndarray,
    partner_index: np.ndarray,
    *,
    cfg: EchoConfig,
) -> tuple[np.ndarray, np.ndarray]:
    n = min(src_db.size, bld_db.size)
    open_frames = (src_db[:n] > -cfg.source_under_voice_db) & (
        bld_db[partner_index] > -cfg.open_under_voice_db
    )
    dominated = open_frames & (src_db[:n] - bld_db[partner_index] >= cfg.dominance_db)
    return open_frames, dominated


def echo_open_fallback(
    src_db: np.ndarray,
    bld_db: np.ndarray,
    partner_index: np.ndarray,
    *,
    cfg: EchoConfig,
) -> bool:
    _, dominated = _open_and_dominated(src_db, bld_db, partner_index, cfg=cfg)
    return int(dominated.sum()) < cfg.null_min_dominated


def echo_dominated_frames(
    src_db: np.ndarray,
    bld_db: np.ndarray,
    partner_index: np.ndarray,
    *,
    cfg: EchoConfig,
    use_open: bool,
) -> np.ndarray:
    n = min(src_db.size, bld_db.size)
    idx = np.arange(n)
    open_frames, dominated = _open_and_dominated(src_db, bld_db, partner_index, cfg=cfg)
    return idx[open_frames] if use_open else idx[dominated]


_COPY_CHUNK = 128


def _frame_samples(cfg: EchoConfig, sample_rate: int) -> int:
    return max(1, round(cfg.frame_sec * sample_rate))


def _track_levels(audio: Mapping[str, np.ndarray], frame: int) -> dict[str, np.ndarray]:
    return {tid: frame_rms_db(samples, frame, frame) for tid, samples in audio.items()}


def _pair_levels(
    levels: Mapping[str, np.ndarray], source_id: str, bleed_id: str
) -> tuple[np.ndarray, np.ndarray]:
    """Cut both level arrays to their common length.

    With ``hop == frame`` each frame is reduced alone, so slicing a full-track level array
    matches the levels of the sliced samples.
    """
    n = min(levels[source_id].size, levels[bleed_id].size)
    return levels[source_id][:n], levels[bleed_id][:n]


def _open_policy(src_db: np.ndarray, bld_db: np.ndarray, cfg: EchoConfig) -> bool:
    return echo_open_fallback(src_db, bld_db, np.arange(src_db.size), cfg=cfg)


def _copy_rows(
    source: np.ndarray,
    bleed: np.ndarray,
    src_db: np.ndarray,
    bld_db: np.ndarray,
    *,
    sample_rate: int,
    frame: int,
    shift_frames: int,
    cfg: EchoConfig,
    limit: int | None,
    use_open: bool,
) -> tuple[int, list[tuple[int, float, float]]]:
    """Dominated frame count and ``(frame, lag_ms, ncc)`` copy rows.

    ``shift_frames`` pairs source frame ``i`` with bleed frame ``i + shift`` (wrapped),
    so a non-zero shift measures two independent stretches of the same two mics.
    """
    n = min(src_db.size, bld_db.size)
    idx = np.arange(n)
    partner = (idx + shift_frames) % n if n else idx
    selected = echo_dominated_frames(src_db, bld_db, partner, cfg=cfg, use_open=use_open)
    dominated = int(selected.size)
    if limit is not None and selected.size > limit:
        selected = selected[np.linspace(0, selected.size - 1, limit).astype(int)]
    rows = frame_lag_copy_rows(
        source,
        bleed,
        n_frames=n,
        selected=selected,
        partner=partner,
        sample_rate=sample_rate,
        frame=frame,
        max_lag_sec=cfg.max_lag_sec,
        copy_ncc=cfg.copy_ncc,
        chunk_size=_COPY_CHUNK,
    )
    return dominated, rows


def _null_rates(
    source: np.ndarray,
    bleed: np.ndarray,
    src_db: np.ndarray,
    bld_db: np.ndarray,
    *,
    sample_rate: int,
    frame: int,
    cfg: EchoConfig,
    use_open: bool,
) -> tuple[int, float | None, float | None, float | None]:
    """``(runs, pooled copy rate, pooled consistent rate, pooled drift-line consistent rate)``
    over the time-shifted null pairs.

    Rates are per measured dominated frame, pooled over every null run so the estimate
    rests on a few thousand frames and compares with the observed pair's rate over all
    of its frames. A run that saw no cluster still counts one frame, so no observed
    cluster reads as infinitely rare.
    """
    n = min(src_db.size, bld_db.size)
    runs = 0
    measured_total = 0
    copies_total = 0
    consistent_total = 0
    drift_total = 0
    min_null_shift = math.ceil(2.0 * cfg.max_lag_sec / cfg.frame_sec)
    for shift_sec in cfg.null_shifts_sec:
        shift = round(shift_sec / cfg.frame_sec) % n if n else 0
        if min(shift, n - shift) <= min_null_shift:
            continue
        dominated, rows = _copy_rows(
            source,
            bleed,
            src_db,
            bld_db,
            sample_rate=sample_rate,
            frame=frame,
            shift_frames=shift,
            cfg=cfg,
            limit=cfg.null_max_frames,
            use_open=use_open,
        )
        if dominated < cfg.null_min_dominated:
            continue
        runs += 1
        measured_total += min(dominated, cfg.null_max_frames)
        copies_total += len(rows)
        consistent_total += max(
            len(consistent_copies(rows, cfg, frame_sec=frame / sample_rate).rows), 1
        )
        drift_total += max(
            len(consistent_copies(rows, cfg, frame_sec=frame / sample_rate, drift=True).rows), 1
        )
    if not runs:
        return 0, None, None, None
    return (
        runs,
        copies_total / measured_total,
        consistent_total / measured_total,
        drift_total / measured_total,
    )


def echo_pair_profile(
    source: np.ndarray,
    bleed: np.ndarray,
    *,
    sample_rate: int,
    t0: float,
    source_track_id: str,
    bleed_track_id: str,
    gap_db: float,
    config: EchoConfig | None = None,
) -> EchoPairProfile:
    """Profile one direction of one mic pair from timeline-aligned samples starting at ``t0``."""
    cfg = config or EchoConfig()
    frame = _frame_samples(cfg, sample_rate)
    n = min(source.size, bleed.size)
    return _profile_from_levels(
        source,
        bleed,
        frame_rms_db(source[:n], frame, frame),
        frame_rms_db(bleed[:n], frame, frame),
        sample_rate=sample_rate,
        t0=t0,
        source_track_id=source_track_id,
        bleed_track_id=bleed_track_id,
        gap_db=gap_db,
        cfg=cfg,
    )


def _profile_from_levels(
    source: np.ndarray,
    bleed: np.ndarray,
    src_db: np.ndarray,
    bld_db: np.ndarray,
    *,
    sample_rate: int,
    t0: float,
    source_track_id: str,
    bleed_track_id: str,
    gap_db: float,
    cfg: EchoConfig,
) -> EchoPairProfile:
    frame = _frame_samples(cfg, sample_rate)
    n = min(source.size, bleed.size)
    use_open = _open_policy(src_db, bld_db, cfg)
    dominated, copies = _copy_rows(
        source,
        bleed,
        src_db,
        bld_db,
        sample_rate=sample_rate,
        frame=frame,
        shift_frames=0,
        cfg=cfg,
        limit=None,
        use_open=use_open,
    )
    null_runs, null_copy, null_consistent, null_drift = _null_rates(
        source,
        bleed,
        src_db,
        bld_db,
        sample_rate=sample_rate,
        frame=frame,
        cfg=cfg,
        use_open=use_open,
    )
    span_end = t0 + n / sample_rate
    long_regions = (
        measure_long_delay_regions(
            source,
            bleed,
            sample_rate=sample_rate,
            t0=t0,
            source_track_id=source_track_id,
            bleed_track_id=bleed_track_id,
            config=LongDelayConfig(max_windows=cfg.long_delay_max_windows),
        )
        if cfg.measure_long_delays
        else ()
    )
    if not copies:
        return EchoPairProfile(
            source_track_id,
            bleed_track_id,
            t0,
            span_end,
            dominated,
            0,
            0,
            None,
            None,
            (),
            null_runs,
            null_copy,
            null_consistent,
            long_regions,
        )
    # The most common lag, on its drift line when the clocks run apart, is the candidate
    # acoustic path.
    frame_sec = frame / sample_rate
    fit, null_consistent = steady_or_drift(
        copies, cfg, frame_sec=frame_sec, dominated=dominated, nulls=(null_consistent, null_drift)
    )
    consistent = fit.rows
    lag_ms = float(np.median([lag - fit.trend_ms(idx * frame_sec) for idx, lag, _ in consistent]))
    ratios: list[float] = []
    for idx, _, _ in consistent:
        s0 = idx * frame
        b0 = s0 + round((lag_ms + fit.trend_ms(idx * frame_sec)) * sample_rate / 1000.0)
        if b0 >= 0 and b0 + frame <= bleed.size and s0 + frame <= source.size:
            sa = source[s0 : s0 + frame].astype(np.float64)
            sb = bleed[b0 : b0 + frame].astype(np.float64)
            ea = float(np.square(sa).sum())
            eb = float(np.square(sb).sum())
            if ea > 0.0 and eb > 0.0:
                ratios.append(10.0 * math.log10(eb / ea))
    level_db = (
        float(np.median(ratios))
        if ratios
        else float(np.median([bld_db[c[0]] - src_db[c[0]] for c in consistent]))
    ) + gap_db
    strongest = sorted(consistent, key=lambda c: -c[2])[: cfg.max_examples]
    examples = tuple(t0 + c[0] * frame / sample_rate for c in strongest)
    return EchoPairProfile(
        source_track_id,
        bleed_track_id,
        t0,
        span_end,
        dominated,
        len(copies),
        len(consistent),
        lag_ms,
        level_db,
        examples,
        null_runs,
        null_copy,
        null_consistent,
        long_regions,
        fit.slope_ms_per_sec * 1000.0,
        t0 + fit.mid_sec if fit.slope_ms_per_sec else None,
    )


def _analysis_span(
    project: EpisodeProject, start_sec: float, end_sec: float, cfg: EchoConfig
) -> tuple[float, float]:
    st = SessionTimeline(project)
    extents = [st.timeline_extent(tid) for tid in dialogue_track_ids(project)]
    total = max((float(e[0]) for e in extents if e is not None), default=0.0)
    half = cfg.analysis_span_sec / 2.0
    mid = (start_sec + end_sec) / 2.0
    span_start = max(0.0, min(mid - half, total - cfg.analysis_span_sec))
    span_end = min(total, span_start + cfg.analysis_span_sec)
    return span_start, span_end


@lru_cache(maxsize=16)
def _cached_profiles(
    stems: tuple[tuple[str, str, FileRevision], ...],
    span_start: float,
    span_end: float,
    cfg: EchoConfig,
) -> tuple[EchoPairProfile, ...]:
    """Decode each fresh stem once for the span, then profile every directed pair.

    ``stems`` is ``(track_id, path, file_revision)`` per fresh stem: the revision is a
    cache key only, so a re-rendered stem is measured again.
    """
    eng = FFmpegEngine()
    frames = max(0, round((span_end - span_start) * cfg.sample_rate))
    audio: dict[str, np.ndarray] = {}
    voices: dict[str, float] = {}
    for tid, path, _revision in stems:
        block = eng.decode_window_f32(
            Path(path),
            round(span_start * cfg.sample_rate),
            frames,
            cfg.sample_rate,
            1,
        )
        mono = block[:, 0] if block.ndim == 2 else block.reshape(-1)
        profile = file_level_profile(Path(path))
        audio[tid] = mono * np.float32(profile.live_gain)
        voices[tid] = profile.live_reference_db
    levels = _track_levels(audio, _frame_samples(cfg, cfg.sample_rate))
    return _profile_pairs(
        audio, voices, sample_rate=cfg.sample_rate, t0=span_start, cfg=cfg, levels=levels
    )


def _profile_pairs(
    audio: Mapping[str, np.ndarray],
    voices: Mapping[str, float],
    *,
    sample_rate: int,
    t0: float,
    cfg: EchoConfig,
    levels: Mapping[str, np.ndarray],
) -> tuple[EchoPairProfile, ...]:
    return tuple(
        _profile_from_levels(
            audio[a],
            audio[b],
            *_pair_levels(levels, a, b),
            sample_rate=sample_rate,
            t0=t0,
            source_track_id=a,
            bleed_track_id=b,
            gap_db=voices[b] - voices[a],
            cfg=cfg,
        )
        for a, b in permutations(audio, 2)
    )


def _drop_open_reverse(
    risks: list[EchoPairProfile],
    levels: Mapping[str, np.ndarray],
    *,
    cfg: EchoConfig,
) -> list[EchoPairProfile]:
    flagged = {(p.source_track_id, p.bleed_track_id) for p in risks}
    uses_open = {
        (p.source_track_id, p.bleed_track_id): _open_policy(
            *_pair_levels(levels, p.source_track_id, p.bleed_track_id), cfg
        )
        for p in risks
    }
    return [
        p
        for p in risks
        if not (
            uses_open[(p.source_track_id, p.bleed_track_id)]
            and (p.bleed_track_id, p.source_track_id) in flagged
            and not uses_open.get((p.bleed_track_id, p.source_track_id), False)
        )
    ]


def echo_risk_pairs(
    audio: Mapping[str, np.ndarray],
    voices: Mapping[str, float],
    *,
    sample_rate: int,
    config: EchoConfig | None = None,
) -> list[EchoPairProfile]:
    """Directed pairs with a measured bleed path, over whole timeline-clock tracks.

    ``audio`` is one decoded mono track per id on the timeline clock at its own voice level,
    such as the caches reconcile already holds, so nothing is decoded again; ``voices`` is
    each track's ``LevelProfile.path_reference_db``. The profile spans the whole track; the
    null shifts wrap inside it as in :func:`echo_profiles`.
    """
    cfg = config or EchoConfig()
    levels = _track_levels(audio, _frame_samples(cfg, sample_rate))
    risks = [
        p
        for p in _profile_pairs(
            audio, voices, sample_rate=sample_rate, t0=0.0, cfg=cfg, levels=levels
        )
        if p.echo_risk(cfg)
    ]
    return _drop_open_reverse(risks, levels, cfg=cfg)


def echo_profiles(
    project: EpisodeProject,
    *,
    start_sec: float,
    end_sec: float,
    config: EchoConfig | None = None,
    defaults: EffectiveConfig,
) -> tuple[list[EchoPairProfile], list[str]]:
    """Directed bleed profiles for every pair of dialogue tracks with a fresh stem.

    Returns ``(profiles, skipped_track_ids)``; a track whose stem is missing or stale
    is skipped (its pairs are not measured) because only fresh stems share the timeline
    clock the listener hears.
    """
    cfg = config or EchoConfig()
    fresh: list[tuple[str, str, FileRevision]] = []
    skipped: list[str] = []
    for tid in dialogue_track_ids(project):
        stem = existing_stem_path(project, tid)
        if stem is None or not stem_is_fresh(project, tid, defaults=defaults):
            skipped.append(tid)
            continue
        fresh.append((tid, str(stem), file_revision(stem)))
    if len(fresh) < 2:
        return [], skipped
    span_start, span_end = _analysis_span(project, start_sec, end_sec, cfg)
    if span_end <= span_start:
        return [], skipped
    return list(_cached_profiles(tuple(fresh), span_start, span_end, cfg)), skipped


LOCAL_BLEED_MAX_LAG_SEC = 0.50
_LOCAL_PEAK_EXCLUSION_SEC = 0.010
_LOCAL_MIN_OVERLAP_SEC = 0.10
LAG_SUM_CHUNK = 1 << 20


@dataclass(frozen=True)
class LocalBleedEchoResult:
    """Overlap-normalized local-window cross-correlation over ``[-max_lag_sec, +max_lag_sec]``."""

    lag_ms: float | None
    peak_ncc: float
    background_mean: float
    background_std: float
    z_score: float
    measured_samples: int


def _lag_sums_single(
    v: Samples, p: Samples, m: Samples | None, n: int, lags: np.ndarray
) -> tuple[np.ndarray, ...]:
    """Lag sums over the whole signal with one FFT per quantity."""
    vv = np.asarray(v[:n], dtype=np.float64)
    pp = np.asarray(p[:n], dtype=np.float64)
    mm = np.ones(n, dtype=np.float64) if m is None else np.asarray(m[:n], dtype=np.float64)
    vm = vv * mm
    fft_n = 1 << (2 * n - 1).bit_length()
    spec_p = np.fft.rfft(pp, fft_n)
    spec_m = np.fft.rfft(mm, fft_n)
    idx = np.where(lags >= 0, lags, fft_n + lags)
    raw_dot = np.fft.irfft(np.fft.rfft(vm, fft_n) * np.conj(spec_p), fft_n)[idx]
    sp = np.fft.irfft(spec_m * np.conj(spec_p), fft_n)[idx]
    sqp = np.fft.irfft(spec_m * np.conj(np.fft.rfft(pp * pp, fft_n)), fft_n)[idx]
    v_lo, v_hi = np.maximum(0, lags), np.minimum(n, n + lags)
    m_cs = np.cumsum(np.r_[0.0, mm])
    vm_cs = np.cumsum(np.r_[0.0, vm])
    vm2_cs = np.cumsum(np.r_[0.0, vm * vm])
    return (
        raw_dot,
        sp,
        sqp,
        m_cs[v_hi] - m_cs[v_lo],
        vm_cs[v_hi] - vm_cs[v_lo],
        vm2_cs[v_hi] - vm2_cs[v_lo],
    )


def _lag_sums_chunked(
    v: Samples, p: Samples, m: Samples | None, n: int, lags: np.ndarray
) -> tuple[np.ndarray, ...]:
    """Overlap-save lag sums, ``LAG_SUM_CHUNK`` victim samples at a time.

    A chunk ``[a, b)`` of the masked victim meets the peer over ``[a - L, b + L)`` (zero outside
    the signal), so each chunk's lag sums are one linear correlation inside an FFT that cannot
    wrap. Window sums need the cumulative sums only at the few indices the lags select; they
    carry from chunk to chunk, so they equal the one-pass cumulative sums exactly.
    """
    max_lag = int(lags[-1])
    span = 2 * max_lag
    chunk = LAG_SUM_CHUNK
    fft_n = 1 << (chunk + span - 1).bit_length()
    reverse = max_lag - lags
    raw_dot = np.zeros(lags.size, dtype=np.float64)
    sp = np.zeros_like(raw_dot)
    sqp = np.zeros_like(raw_dot)
    v_lo, v_hi = np.maximum(0, lags), np.minimum(n, n + lags)
    need = np.unique(np.r_[v_lo, v_hi])
    prefix = np.zeros((3, need.size), dtype=np.float64)
    carry = np.zeros(3, dtype=np.float64)
    for a, b in iter_spans(n, chunk):
        vc = np.asarray(v[a:b], dtype=np.float64)
        mc = np.ones(b - a, dtype=np.float64) if m is None else np.asarray(m[a:b], dtype=np.float64)
        vmc = vc * mc
        p_lo, p_hi = max(a - max_lag, 0), min(b + max_lag, n)
        pc = np.zeros(b - a + span, dtype=np.float64)
        pc[p_lo - (a - max_lag) : p_hi - (a - max_lag)] = p[p_lo:p_hi]
        spec_p = np.fft.rfft(pc, fft_n)
        spec_m = np.fft.rfft(mc, fft_n)
        raw_dot += np.fft.irfft(spec_p * np.conj(np.fft.rfft(vmc, fft_n)), fft_n)[reverse]
        sp += np.fft.irfft(spec_p * np.conj(spec_m), fft_n)[reverse]
        sqp += np.fft.irfft(np.fft.rfft(pc * pc, fft_n) * np.conj(spec_m), fft_n)[reverse]
        first, last = np.searchsorted(need, a, "left"), np.searchsorted(need, b, "right")
        for row, series in enumerate((mc, vmc, vmc * vmc)):
            running = np.cumsum(np.r_[carry[row], series])
            prefix[row, first:last] = running[need[first:last] - a]
            carry[row] = running[-1]
    lo, hi = np.searchsorted(need, v_lo), np.searchsorted(need, v_hi)
    return (
        raw_dot,
        sp,
        sqp,
        prefix[0, hi] - prefix[0, lo],
        prefix[1, hi] - prefix[1, lo],
        prefix[2, hi] - prefix[2, lo],
    )


def _lag_sums(
    v: Samples, p: Samples, m: Samples | None, n: int, lags: np.ndarray
) -> tuple[np.ndarray, ...]:
    """Per lag: ``sum m*v*p``, ``sum m*p``, ``sum m*p^2`` and the window's ``sum m``, ``sum m*v``, ``sum m*v^2``."""
    if n <= LAG_SUM_CHUNK:
        return _lag_sums_single(v, p, m, n, lags)
    return _lag_sums_chunked(v, p, m, n, lags)


def overlap_normalized_ncc(
    victim_samples: Samples,
    peer_samples: Samples,
    sample_rate: int,
    *,
    max_lag_sec: float = LOCAL_BLEED_MAX_LAG_SEC,
    mask: Samples | None = None,
    signed: bool = False,
) -> tuple[np.ndarray, np.ndarray]:
    """Compute zero-mean overlap-normalized ``|NCC|`` across ``[-max_lag_sec, +max_lag_sec]``.

    ``signed=True`` keeps the sign, for envelopes: a victim that gets quieter whenever the
    peer talks (a ducked noise floor) is anti-correlated, which is not bleed.

    Inputs up to ``LAG_SUM_CHUNK`` samples use one FFT. Longer ones are correlated a chunk at
    a time, so memory does not grow with the signal.
    """
    n = min(victim_samples.size, peer_samples.size)
    if sample_rate <= 0 or max_lag_sec <= 0.0 or n < 16:
        return np.empty(0, dtype=np.int64), np.empty(0, dtype=np.float64)
    max_lag = min(max(1, round(max_lag_sec * sample_rate)), n // 2)
    lags = np.arange(-max_lag, max_lag + 1, dtype=np.int64)
    raw_dot, sp, sqp, cnt, sv, sqv = _lag_sums(victim_samples, peer_samples, mask, n, lags)
    min_overlap = max(16.0, min(float(n) * 0.25, _LOCAL_MIN_OVERLAP_SEC * sample_rate))
    safe_cnt = np.maximum(cnt, 1.0)
    var_v = np.maximum(0.0, sqv - (sv * sv) / safe_cnt)
    var_p = np.maximum(0.0, sqp - (sp * sp) / safe_cnt)
    cov = raw_dot - (sv * sp) / safe_cnt
    min_energy = safe_cnt * (DIGITAL_SILENCE_RMS**2)
    usable = (cnt >= min_overlap) & (var_v >= min_energy) & (var_p >= min_energy)
    scores = np.zeros(lags.size, dtype=np.float64)
    if np.any(usable):
        corr = cov[usable] / np.sqrt(var_v[usable] * var_p[usable])
        scores[usable] = np.clip(corr, -1.0, 1.0) if signed else np.clip(np.abs(corr), 0.0, 1.0)
    return lags, scores


def _count_nonzero(samples: Samples, n: int) -> int:
    return sum(int(np.count_nonzero(samples[a:b])) for a, b in iter_spans(n, LAG_SUM_CHUNK))


def measure_local_bleed_echo(
    victim_samples: Samples,
    peer_samples: Samples,
    sample_rate: int,
    *,
    max_lag_sec: float = LOCAL_BLEED_MAX_LAG_SEC,
    mask: Samples | None = None,
) -> LocalBleedEchoResult:
    """Measure peak overlap-normalized local NCC and lag z-score over ``±max_lag_sec``."""
    n = min(victim_samples.size, peer_samples.size)
    measured = _count_nonzero(mask, n) if mask is not None else n
    lags, scores = overlap_normalized_ncc(
        victim_samples, peer_samples, sample_rate, max_lag_sec=max_lag_sec, mask=mask
    )
    if scores.size == 0 or not np.any(scores > 0.0):
        return LocalBleedEchoResult(None, 0.0, 0.0, 0.0, 0.0, measured)
    peak_idx = int(np.argmax(scores))
    peak_ncc = float(scores[peak_idx])
    lag_ms = float(lags[peak_idx]) / sample_rate * 1000.0
    excl = max(1, round(_LOCAL_PEAK_EXCLUSION_SEC * sample_rate))
    bg_mask = np.ones(scores.size, dtype=bool)
    bg_mask[max(0, peak_idx - excl) : min(scores.size, peak_idx + excl + 1)] = False
    bg = scores[bg_mask]
    bg_mean = float(np.mean(bg)) if bg.size else 0.0
    bg_std = float(np.std(bg)) if bg.size else 0.0
    z_score = (peak_ncc - bg_mean) / max(bg_std, 1e-6) if bg.size else 0.0
    return LocalBleedEchoResult(lag_ms, peak_ncc, bg_mean, bg_std, float(z_score), measured)


def ncc_at_lag(
    victim_samples: Samples,
    peer_samples: Samples,
    sample_rate: int,
    lag_ms: float,
    *,
    tolerance_ms: float = 2.0,
    mask: Samples | None = None,
) -> float:
    """Evaluate overlap-normalized ``|NCC|`` around a known ``lag_ms`` (±``tolerance_ms``)."""
    max_lag_sec = max(abs(lag_ms) + tolerance_ms, 5.0) / 1000.0
    lags, scores = overlap_normalized_ncc(
        victim_samples, peer_samples, sample_rate, max_lag_sec=max_lag_sec, mask=mask
    )
    if scores.size == 0:
        return 0.0
    center = round(lag_ms / 1000.0 * sample_rate)
    tol = max(1, round(tolerance_ms / 1000.0 * sample_rate))
    in_band = (lags >= center - tol) & (lags <= center + tol)
    return float(np.max(scores[in_band])) if np.any(in_band) else 0.0

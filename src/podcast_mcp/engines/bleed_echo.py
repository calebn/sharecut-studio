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
from podcast_mcp.engines.bleed_echo_ncc import frame_lag_copy_rows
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


def log_binomial_tail(k: int, n: int, p: float) -> float:
    """``log(binomial_tail(k, n, p))`` without underflow, to rank tails far below 1e-300."""
    if k <= 0:
        return 0.0
    if k > n or p <= 0.0:
        return -math.inf
    if p >= 1.0:
        return 0.0
    log_p, log_q = math.log(p), math.log1p(-p)
    j = np.arange(k, n + 1, dtype=np.float64)
    terms = (
        math.lgamma(n + 1)
        - np.array([math.lgamma(x + 1) + math.lgamma(n - x + 1) for x in j.tolist()])
        + j * log_p
        + (n - j) * log_q
    )
    top = float(terms.max())
    return min(0.0, top + math.log(float(np.exp(terms - top).sum())))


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


@dataclass(frozen=True)
class _LagFit:
    """The consistent copies, the lag at ``mid_sec`` and its slope in ms per second."""

    rows: list[tuple[int, float, float]]
    mid_sec: float
    slope_ms_per_sec: float

    def trend_ms(self, t_sec: float) -> float:
        """How far the lag at ``t_sec`` sits from the lag at ``mid_sec``."""
        return self.slope_ms_per_sec * (t_sec - self.mid_sec)


def _steady_count(
    times: np.ndarray, lags: np.ndarray, slope: float, mid: float, tolerance_ms: float
) -> tuple[int, float]:
    """Copies within ``tolerance_ms`` of the most common half-millisecond bin of the lags
    taken back by ``slope`` (the first one met on a tie), and that bin."""
    level = lags - slope * (times - mid)
    bins = np.rint(level * 2.0).astype(np.int64)
    low = int(bins.min())
    counts = np.bincount(bins - low)
    tied = np.flatnonzero(counts == counts.max()) + low
    mode_bin = int(bins[np.isin(bins, tied)][0]) if tied.size > 1 else int(tied[0])
    mode = mode_bin / 2.0
    return int(np.count_nonzero(np.abs(level - mode) <= tolerance_ms)), mode


def _consistent(
    copies: list[tuple[int, float, float]],
    cfg: EchoConfig,
    *,
    frame_sec: float,
    drift: bool = False,
) -> _LagFit:
    """Copies within ``lag_tolerance_ms`` of the most common half-millisecond lag bin.

    With ``drift``, the lags are first taken back by the slope, up to ``max_drift_ppm``,
    that keeps the most copies (the steady lag on a tie); slopes are tried in steps that
    move the line at most ``lag_tolerance_ms`` / 2 across the copies' span."""
    if not copies:
        return _LagFit([], 0.0, 0.0)
    times = np.array([c[0] for c in copies], dtype=np.float64) * frame_sec
    lags = np.array([c[1] for c in copies], dtype=np.float64)
    mid = float(times.min() + times.max()) / 2.0
    half = float(times.max()) - mid
    slope = 0.0
    best, mode = _steady_count(times, lags, 0.0, mid, cfg.lag_tolerance_ms)
    max_slope = cfg.max_drift_ppm * 1e-3  # 1 ppm is 1 µs per second, 1e-3 ms per second
    if drift and half > 0.0 and max_slope > 0.0:
        step = cfg.lag_tolerance_ms / (2.0 * half)
        for i in range(1, math.floor(max_slope / step) + 1):
            for candidate in (i * step, -i * step):
                count, candidate_mode = _steady_count(
                    times, lags, candidate, mid, cfg.lag_tolerance_ms
                )
                if count > best:
                    slope, best, mode = candidate, count, candidate_mode
    keep = np.abs(lags - slope * (times - mid) - mode) <= cfg.lag_tolerance_ms
    if not keep.any():
        return _LagFit([], mid, 0.0)
    # The lag is reported at the median time of the copies that hold it, not the middle of
    # every copy's span, so an echo over part of the span (and the few chance copies the
    # line passes elsewhere) isn't read off the line where it has no copies.
    kept_times = times[keep]
    mid = float(np.median(kept_times))
    if slope:
        # The grid places the line to half the tolerance; the median slope between each kept
        # copy and the one half the copies later reads the drift itself, and the few chance
        # copies the line passes far from the echo can't lever it as a least-squares fit.
        order = np.argsort(kept_times, kind="stable")
        t_sorted, l_sorted = kept_times[order], lags[keep][order]
        half_n = max(1, t_sorted.size // 2)
        dt = t_sorted[half_n:] - t_sorted[: t_sorted.size - half_n]
        dl = l_sorted[half_n:] - l_sorted[: t_sorted.size - half_n]
        ok = dt > 0.0
        if ok.any():
            fitted = float(np.median(dl[ok] / dt[ok]))
            slope = min(max(fitted, -max_slope), max_slope)
    return _LagFit([c for c, k in zip(copies, keep, strict=True) if k], mid, slope)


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
        consistent_total += max(len(_consistent(rows, cfg, frame_sec=frame / sample_rate).rows), 1)
        drift_total += max(
            len(_consistent(rows, cfg, frame_sec=frame / sample_rate, drift=True).rows), 1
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
    fit = _consistent(copies, cfg, frame_sec=frame_sec)
    drift_fit = _consistent(copies, cfg, frame_sec=frame_sec, drift=True)
    if (
        drift_fit.slope_ms_per_sec
        and null_consistent is not None
        and null_drift is not None
        and log_binomial_tail(len(drift_fit.rows), dominated, null_drift)
        < log_binomial_tail(len(fit.rows), dominated, null_consistent)
    ):
        # Clock drift spreads the steady lag; the drift line is judged against its own null.
        fit, null_consistent = drift_fit, null_drift
    consistent = fit.rows
    lag_ms = float(np.median([lag - fit.trend_ms(idx * frame_sec) for idx, lag, _ in consistent]))
    ratios: list[float] = []
    for idx, _, _ in consistent:
        s0 = idx * frame
        b0 = s0 + round((lag_ms + fit.trend_ms(idx * frame_sec)) * sample_rate / 1000.0)
        if b0 >= 0 and b0 + frame <= bleed.size and s0 + frame <= source.size:
            sa = source[s0 : s0 + frame].astype(np.float64)
            sb = bleed[b0 : b0 + frame].astype(np.float64)
            ea = float(np.dot(sa, sa))
            eb = float(np.dot(sb, sb))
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


@dataclass(frozen=True)
class LocalBleedEchoResult:
    """Overlap-normalized local-window cross-correlation over ``[-max_lag_sec, +max_lag_sec]``."""

    lag_ms: float | None
    peak_ncc: float
    background_mean: float
    background_std: float
    z_score: float
    measured_samples: int


def overlap_normalized_ncc(
    victim_samples: np.ndarray,
    peer_samples: np.ndarray,
    sample_rate: int,
    *,
    max_lag_sec: float = LOCAL_BLEED_MAX_LAG_SEC,
    mask: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    """Compute zero-mean overlap-normalized ``|NCC|`` across ``[-max_lag_sec, +max_lag_sec]``."""
    n = min(victim_samples.size, peer_samples.size)
    if sample_rate <= 0 or max_lag_sec <= 0.0 or n < 16:
        return np.empty(0, dtype=np.int64), np.empty(0, dtype=np.float64)
    max_lag = min(max(1, round(max_lag_sec * sample_rate)), n // 2)
    lags = np.arange(-max_lag, max_lag + 1, dtype=np.int64)
    v = np.asarray(victim_samples[:n], dtype=np.float64)
    p = np.asarray(peer_samples[:n], dtype=np.float64)
    m = np.ones(n, dtype=np.float64) if mask is None else np.asarray(mask[:n], dtype=np.float64)
    vm = v * m
    fft_n = 1 << (2 * n - 1).bit_length()
    spec_p = np.fft.rfft(p, fft_n)
    spec_m = np.fft.rfft(m, fft_n)
    idx = np.where(lags >= 0, lags, fft_n + lags)
    raw_dot = np.fft.irfft(np.fft.rfft(vm, fft_n) * np.conj(spec_p), fft_n)[idx]
    sp = np.fft.irfft(spec_m * np.conj(spec_p), fft_n)[idx]
    sqp = np.fft.irfft(spec_m * np.conj(np.fft.rfft(p * p, fft_n)), fft_n)[idx]
    v_lo, v_hi = np.maximum(0, lags), np.minimum(n, n + lags)
    m_cs = np.cumsum(np.r_[0.0, m])
    vm_cs = np.cumsum(np.r_[0.0, vm])
    vm2_cs = np.cumsum(np.r_[0.0, vm * vm])
    cnt = m_cs[v_hi] - m_cs[v_lo]
    sv = vm_cs[v_hi] - vm_cs[v_lo]
    sqv = vm2_cs[v_hi] - vm2_cs[v_lo]
    min_overlap = max(16.0, min(float(n) * 0.25, _LOCAL_MIN_OVERLAP_SEC * sample_rate))
    safe_cnt = np.maximum(cnt, 1.0)
    var_v = np.maximum(0.0, sqv - (sv * sv) / safe_cnt)
    var_p = np.maximum(0.0, sqp - (sp * sp) / safe_cnt)
    cov = raw_dot - (sv * sp) / safe_cnt
    min_energy = safe_cnt * (DIGITAL_SILENCE_RMS**2)
    usable = (cnt >= min_overlap) & (var_v >= min_energy) & (var_p >= min_energy)
    scores = np.zeros(lags.size, dtype=np.float64)
    if np.any(usable):
        scores[usable] = np.clip(
            np.abs(cov[usable]) / np.sqrt(var_v[usable] * var_p[usable]), 0.0, 1.0
        )
    return lags, scores


def measure_local_bleed_echo(
    victim_samples: np.ndarray,
    peer_samples: np.ndarray,
    sample_rate: int,
    *,
    max_lag_sec: float = LOCAL_BLEED_MAX_LAG_SEC,
    mask: np.ndarray | None = None,
) -> LocalBleedEchoResult:
    """Measure peak overlap-normalized local NCC and lag z-score over ``±max_lag_sec``."""
    n = min(victim_samples.size, peer_samples.size)
    measured = int(np.count_nonzero(mask[:n])) if mask is not None else n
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
    victim_samples: np.ndarray,
    peer_samples: np.ndarray,
    sample_rate: int,
    lag_ms: float,
    *,
    tolerance_ms: float = 2.0,
    mask: np.ndarray | None = None,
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

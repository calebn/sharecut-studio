from __future__ import annotations

import logging
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

import numpy as np

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.audio_cache import TrackAudioCache, track_window_reader
from podcast_mcp.edits.breath_detect_frames import (
    _BREATH_ABOVE_FLOOR_DB as _BREATH_ABOVE_FLOOR_DB,
)
from podcast_mcp.edits.breath_detect_frames import (
    _CLEAR_PITCH_PEAK,
    _LEVEL_CONTEXT_SEC,
    _PITCH_FMAX_HZ,
    _PITCH_FMIN_HZ,
    _PITCH_FRAME_SEC,
    _PITCH_HOP_SEC,
    DEFAULT_BREATH_BOUNDS,
    BreathSearchBounds,
    BreathSpan,
    LevelBand,
    _blocked_frames,
    _breath_cfg,
    _breath_run_predicate,
    _connected_activity,
    _first_breath_span,
    _frame_levels,
    _is_sibilant,
    _search_frames,
    breath_level_band,
)
from podcast_mcp.edits.breath_detect_frames import (
    _frame_rms as _frame_rms,
)
from podcast_mcp.edits.breath_detect_frames import (
    _joined_to_kept_word as _joined_to_kept_word,
)
from podcast_mcp.edits.breath_detect_frames import (
    breath_level_floor as breath_level_floor,
)
from podcast_mcp.edits.inaudible_cuts import CutWordIndex
from podcast_mcp.edits.pause_air import CLOCK_EPS_SEC, pause_air_runs
from podcast_mcp.edits.session_air import PauseAirSkip, SessionAir
from podcast_mcp.edits.sibilant import use_sibilant_profile
from podcast_mcp.engines.align import load_mono_window
from podcast_mcp.engines.level_profile import LEVEL_FRAME_SEC, LevelProfile, level_profile
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB, frame_rms_db
from podcast_mcp.util.process import CalledProcessError
from podcast_mcp.util.voicing import yin_voicing_probes_array as voicing_probes

if TYPE_CHECKING:
    from podcast_mcp.engines.vad_silero import SileroVAD
    from podcast_mcp.models import EpisodeProject

log = logging.getLogger(__name__)


def _is_unvoiced(samples: np.ndarray, sample_rate: int, *, min_rms: float = 0.0) -> bool:
    """No speech-pitch probe at or above the gate, over probes whose level reaches ``min_rms``."""
    probes = voicing_probes(
        samples,
        sample_rate,
        probe_sec=_PITCH_FRAME_SEC,
        hop_sec=_PITCH_HOP_SEC,
        fmin=_PITCH_FMIN_HZ,
        fmax=_PITCH_FMAX_HZ,
    )
    if probes.size and min_rms > 0.0:
        frame = min(samples.size, max(1, round(sample_rate * _PITCH_FRAME_SEC)))
        hop = max(1, round(sample_rate * _PITCH_HOP_SEC))
        levels = frame_rms_db(samples, frame, hop, floor_db=DIGITAL_SILENCE_DB)
        if levels.size != probes.size:
            fit = min(samples.size, max(1, samples.size - (probes.size - 1) * hop))
            levels = frame_rms_db(samples, fit, hop, floor_db=DIGITAL_SILENCE_DB)
        probes = probes[levels[: probes.size] >= 20.0 * math.log10(min_rms)]
    return probes.size == 0 or float(probes.max()) < _CLEAR_PITCH_PEAK


def _find_breath_in_window(
    samples: np.ndarray,
    window_start: float,
    *,
    sample_rate: int,
    band: LevelBand,
    bounds: BreathSearchBounds = DEFAULT_BREATH_BOUNDS,
    crossing_refiner: Callable[[BreathSpan], BreathSpan | None] | None = None,
) -> BreathSpan | None:
    """First complete in-band run overlapping ``bounds.search_sec`` that passes the predicate.

    The predicate sees every frame of ``samples``, so the window may carry audio
    beyond the search span for the kept-word adjacency walk.
    """
    frame_size = max(1, int(sample_rate * LEVEL_FRAME_SEC))
    if samples.size < frame_size * 3:
        return None

    levels = _frame_levels(samples, frame_size, samples.size // frame_size)
    if not levels.size:
        return None

    frame_duration = frame_size / sample_rate
    blocked = _blocked_frames(bounds.keep_out, window_start, frame_duration, levels.size)
    active = (band.lo <= levels) & (levels <= band.hi)
    return _first_breath_span(
        active,
        window_start,
        frame_duration,
        bounds,
        _breath_run_predicate(
            samples,
            sample_rate,
            frame_size,
            bounds.cut_edge,
            blocked=blocked,
            is_unvoiced=_is_unvoiced,
            levels=levels,
            band=band,
            cut_sample=(
                round((bounds.crossing_sec - window_start) * sample_rate)
                if bounds.crossing_sec is not None
                else None
            ),
        ),
        search_frames=_search_frames(bounds.search_sec, window_start, frame_duration, levels.size),
        crossing_refiner=crossing_refiner,
    )


def _find_breath_in_window_silero(
    samples: np.ndarray,
    window_start: float,
    *,
    vad: SileroVAD | None = None,
    band: LevelBand | None = None,
    bounds: BreathSearchBounds = DEFAULT_BREATH_BOUNDS,
    crossing_refiner: Callable[[BreathSpan], BreathSpan | None] | None = None,
) -> BreathSpan | None:
    from podcast_mcp.engines.vad_silero import SileroVAD, get_shared_vad

    if vad is None:
        vad = get_shared_vad()
    if vad is None:
        return None
    probs = vad.speech_probs(samples)
    if probs.size == 0:
        return None
    window = SileroVAD.WINDOW_SAMPLES
    lo, hi = 0.05, 0.5

    frame_duration = window / SileroVAD.SAMPLE_RATE
    blocked = _blocked_frames(bounds.keep_out, window_start, frame_duration, probs.size)
    active = (lo <= probs) & (probs <= hi)
    levels = _frame_levels(samples, window, probs.size)
    return _first_breath_span(
        active,
        window_start,
        frame_duration,
        bounds,
        _breath_run_predicate(
            samples,
            SileroVAD.SAMPLE_RATE,
            window,
            bounds.cut_edge,
            blocked=blocked,
            is_unvoiced=_is_unvoiced,
            levels=levels,
            band=band if bounds.cut_edge is not None else None,
            cut_sample=(
                round((bounds.crossing_sec - window_start) * SileroVAD.SAMPLE_RATE)
                if bounds.crossing_sec is not None
                else None
            ),
        ),
        search_frames=_search_frames(bounds.search_sec, window_start, frame_duration, probs.size),
        crossing_refiner=crossing_refiner,
    )


def _complete_crossing_span(
    samples: np.ndarray,
    window_start: float,
    hit: BreathSpan,
    *,
    sample_rate: int,
    noise_floor_rms: float | None,
    band: LevelBand | None,
    bounds: BreathSearchBounds,
) -> BreathSpan | None:
    if (
        band is None
        or noise_floor_rms is None
        or noise_floor_rms <= 0.0
        or bounds.crossing_sec is None
    ):
        return None
    crossing_sec = bounds.crossing_sec
    frame_size = max(1, round(sample_rate * LEVEL_FRAME_SEC))
    frame_duration = frame_size / sample_rate
    levels = _frame_levels(samples, frame_size, samples.size // frame_size)
    floor = min(noise_floor_rms, band.lo) * (1.0 + 1e-6)
    blocked = _blocked_frames(bounds.keep_out, window_start, frame_duration, levels.size)
    accept = _breath_run_predicate(
        samples,
        sample_rate,
        frame_size,
        "start",
        blocked=blocked,
        is_unvoiced=_is_unvoiced,
        levels=levels,
        band=LevelBand(lo=floor, hi=band.hi),
        cut_sample=round((crossing_sec - window_start) * sample_rate),
    )
    lower = max(window_start, bounds.search_sec[0] if bounds.search_sec else window_start)
    upper = min(
        window_start + levels.size * frame_duration,
        bounds.search_sec[1] if bounds.search_sec else math.inf,
    )
    for start, end in _connected_activity(levels, floor):
        lo = (round(window_start * sample_rate) + start * frame_size) / sample_rate
        hi = (round(window_start * sample_rate) + end * frame_size) / sample_rate
        if not (lo < crossing_sec < hi and lo < hit.end and hit.start < hi):
            continue
        if start == 0 or end == levels.size or lo <= lower or hi >= upper:
            return None
        if hi - lo > bounds.max_duration_sec + 1e-9 or (levels[start:end] > band.hi).any():
            return None
        body_start = round((hit.start - window_start) * sample_rate)
        body_end = round((hit.end - window_start) * sample_rate)
        extensions = (
            samples[start * frame_size : body_start],
            samples[body_end : end * frame_size],
        )
        if any(_is_sibilant(part, sample_rate) for part in extensions) or not accept(start, end):
            return None
        return BreathSpan(lo, hi, hit.side)
    return None


def classify_breath_samples(
    samples: np.ndarray,
    window_start: float,
    *,
    sample_rate: int,
    vad_backend: str = "heuristic",
    defaults: EffectiveConfig,
    candidate_run: bool = False,
    speech_reference_rms: float | None = None,
    noise_floor_rms: float | None = None,
    bounds: BreathSearchBounds = DEFAULT_BREATH_BOUNDS,
) -> BreathSpan | None:
    """Classify a bounded sample window using the shared breath detectors.

    Callers choose the window: a hit outside that window cannot classify it, and
    ``bounds.search_sec`` selects complete runs overlapping that interval while the rest
    of the window still informs the checks. ``bounds.crossing_sec`` locates the cut inside
    the window. Each accepted run is traced back to room tone to include a quiet
    onset and tail, with measured floor separators inside the search window and
    maximum duration, before testing the complete span against that boundary.
    ``bounds.cut_edge`` names the window edge that touches the cut
    being extended (``"end"`` before it, ``"start"`` after it); a hit then also
    needs unvoiced audio below the band ceiling all the way to that edge, neither
    the hit nor that stretch may touch a ``bounds.keep_out`` span (source seconds; the kept
    transcript words), and the hit may not continue a kept word on its far side
    without the level first falling to the band floor. The level band comes from
    the caller's ``speech_reference_rms`` and ``noise_floor_rms`` (see
    :func:`level_profile`); adjacent-cut classification abstains when no valid
    band can be formed. A caller with no floor measurement bounds the band by
    the speech level alone. Silero candidate-run classification can proceed
    without a level reference because it has no adjacent cut to protect.
    Both backends share this one band and predicate construction (below), so a
    Silero hit is rejected by the same gap-ceiling and kept-word-adjacency rules
    as a heuristic one. Silero is only used at its required 16 kHz rate with its
    model available.
    """
    band = None
    if speech_reference_rms is not None and np.isfinite(speech_reference_rms):
        band = breath_level_band(noise_floor_rms or 0.0, speech_reference_rms)

    if bounds.cut_edge is not None and band is None:
        return None

    def refine_crossing(hit: BreathSpan) -> BreathSpan | None:
        if bounds.crossing_sec is None:
            return hit
        return _complete_crossing_span(
            samples,
            window_start,
            hit,
            sample_rate=sample_rate,
            noise_floor_rms=noise_floor_rms,
            band=band,
            bounds=bounds,
        )

    refiner = refine_crossing if bounds.crossing_sec is not None else None
    if vad_backend == "silero" and sample_rate == 16000:
        from podcast_mcp.engines.vad_silero import get_shared_vad

        # Model construction or inference can fail after the package check.
        try:
            vad = get_shared_vad()
            if vad is not None:
                return _find_breath_in_window_silero(
                    samples,
                    window_start,
                    vad=vad,
                    band=band,
                    bounds=bounds,
                    crossing_refiner=refiner,
                )
        except Exception:
            log.debug("Silero breath inference failed; using RMS heuristic", exc_info=True)

    if band is None:
        return None
    if candidate_run:
        # A window wholly inside an acoustic run must itself sit below the speech
        # boundary before the shape scan is useful, or ordinary speech is mislabelled.
        if not samples.size or not np.all(np.isfinite(samples)):
            return None
        if float(np.sqrt(np.mean(samples**2))) > band.hi:
            return None
        # The run already passed a permissive voicing check; clear pitch anywhere
        # in it keeps the whole candidate reviewable rather than calling it breath.
        if not _is_unvoiced(samples, sample_rate, min_rms=band.lo):
            return None
    return _find_breath_in_window(
        samples,
        window_start,
        sample_rate=sample_rate,
        band=band,
        bounds=bounds,
        crossing_refiner=refiner,
    )


def detect_adjacent_breath(
    project: EpisodeProject,
    track_id: str,
    cut_start: float,
    cut_end: float,
    *,
    defaults: EffectiveConfig,
    sample_rate: int = 16000,
    audio_cache: TrackAudioCache | None = None,
    word_index: CutWordIndex | None = None,
) -> list[BreathSpan]:
    """Breath-shaped runs just before and after a cut on ``track_id``'s raw audio.

    Kept transcript words (from ``word_index``, built here when the caller has
    none) are never part of a breath or of the stretch between it and the cut, and
    a run that continues one without the level falling to the band floor is that
    word's tail or onset; words the cut itself removes at least half of are not kept.
    """
    cfg = _breath_cfg(defaults)
    if not cfg["enabled"]:
        return []

    min_dur = cfg["min_duration_ms"] / 1000.0
    max_dur = cfg["max_duration_ms"] / 1000.0

    def _find(
        samples: np.ndarray,
        window_start: float,
        cut_edge: str,
        profile: LevelProfile,
        keep_out: Sequence[tuple[float, float]],
        search_sec: tuple[float, float],
    ) -> BreathSpan | None:
        noise_floor_rms, speech_rms = profile.room_rms, profile.speech_rms
        return classify_breath_samples(
            samples,
            window_start,
            sample_rate=sample_rate,
            vad_backend=cfg["vad_backend"],
            defaults=defaults,
            speech_reference_rms=speech_rms,
            noise_floor_rms=noise_floor_rms,
            bounds=BreathSearchBounds(
                min_duration_sec=min_dur,
                max_duration_sec=max_dur,
                cut_edge=cut_edge,
                keep_out=keep_out,
                search_sec=search_sec,
            ),
        )

    read = _audio_reader(project, track_id, sample_rate, audio_cache)
    if read is None:
        return []

    # The kept audio on both sides of the cut sets the level band; the search
    # windows are the tail and head of those same two reads, which the detector
    # scans whole so a run can be traced back to a kept word beyond the window.
    context_start = max(0.0, cut_start - _LEVEL_CONTEXT_SEC)
    before_context = _read_evidence(read, context_start, cut_start - context_start)
    after_context = _read_evidence(read, cut_end, _LEVEL_CONTEXT_SEC)
    profile = level_profile(np.concatenate([before_context, after_context]), sample_rate)
    if profile is None:
        return []
    word_index = word_index or CutWordIndex.build(project, track_id)
    keep_out = _kept_spans(
        word_index, context_start, cut_end + _LEVEL_CONTEXT_SEC, cut_start, cut_end
    )

    spans: list[BreathSpan] = []
    before_sec = cfg["search_before_ms"] / 1000.0
    after_sec = cfg["search_after_ms"] / 1000.0
    sibilant_profile = audio_cache.sibilant_profile if audio_cache is not None else None

    with use_sibilant_profile(sibilant_profile):
        if before_sec > min_dur:
            search = (max(context_start, cut_start - before_sec), cut_start)
            hit = _find(before_context, context_start, "end", profile, keep_out, search)
            if hit:
                spans.append(BreathSpan(start=hit.start, end=hit.end, side="before"))

        if after_sec > min_dur:
            search = (cut_end, cut_end + after_sec)
            hit = _find(after_context, cut_end, "start", profile, keep_out, search)
            if hit:
                spans.append(BreathSpan(start=hit.start, end=hit.end, side="after"))

    return spans


def _audio_reader(
    project: EpisodeProject,
    track_id: str,
    sample_rate: int,
    audio_cache: TrackAudioCache | None,
) -> Callable[[float, float], np.ndarray] | None:
    return track_window_reader(project, track_id, sample_rate, audio_cache, read=load_mono_window)


def _read_evidence(
    read: Callable[[float, float], np.ndarray], start: float, duration: float
) -> np.ndarray:
    try:
        return read(start, duration)
    except (OSError, ValueError, CalledProcessError):
        return np.empty(0)


def _kept_spans(
    words: CutWordIndex,
    lo: float,
    hi: float,
    start: float,
    end: float,
) -> list[tuple[float, float]]:
    return [
        (a, b)
        for a, b in words.live_word_spans(lo, hi)
        if min(b, end) - max(a, start) < 0.5 * (b - a)
    ]


@dataclass(frozen=True)
class _ClearEdge:
    pass


@dataclass(frozen=True)
class _CompleteEdgeBreath:
    span: BreathSpan


@dataclass(frozen=True)
class _UncertainEdge:
    reason: Literal["protected_activity", "incomplete_activity", "missing_evidence"]


def _edge_evidence(
    samples: np.ndarray,
    origin: float,
    edge: float,
    *,
    sample_rate: int,
    profile: LevelProfile,
    cfg: dict[str, Any],
    keep_out: Sequence[tuple[float, float]],
    defaults: EffectiveConfig,
) -> _ClearEdge | _CompleteEdgeBreath | _UncertainEdge:
    band = breath_level_band(profile.room_rms, profile.speech_rms)
    if band is None or not samples.size or not np.all(np.isfinite(samples)):
        return _UncertainEdge("missing_evidence")
    frame_size = max(1, round(sample_rate * LEVEL_FRAME_SEC))
    dt = frame_size / sample_rate
    levels = _frame_levels(samples, frame_size, samples.size // frame_size)
    if not origin < edge < origin + levels.size * dt:
        return _UncertainEdge("missing_evidence")
    floor = min(profile.room_rms, band.lo) * (1.0 + 1e-6)
    max_duration = cfg["max_duration_ms"] / 1000.0
    for start, end in _connected_activity(levels, floor):
        lo = (round(origin * sample_rate) + start * frame_size) / sample_rate
        hi = (round(origin * sample_rate) + end * frame_size) / sample_rate
        if not lo < edge < hi:
            continue
        if start == 0 or end == levels.size or hi - lo > max_duration + 1e-9:
            return _UncertainEdge("incomplete_activity")
        hit = classify_breath_samples(
            samples,
            origin,
            sample_rate=sample_rate,
            vad_backend=cfg["vad_backend"],
            speech_reference_rms=profile.speech_rms,
            noise_floor_rms=profile.room_rms,
            bounds=BreathSearchBounds(
                min_duration_sec=cfg["min_duration_ms"] / 1000.0,
                max_duration_sec=max_duration,
                cut_edge="start",
                keep_out=keep_out,
                search_sec=(edge - max_duration, edge + max_duration),
                crossing_sec=edge,
            ),
            defaults=defaults,
        )
        if hit is None:
            return _UncertainEdge("protected_activity")
        return _CompleteEdgeBreath(hit)
    return _ClearEdge()


@dataclass(frozen=True)
class PauseAir:
    """The stretch of a pause a trim may take, in the trim track's source seconds.

    ``silence_sec`` is how long nobody speaks around it on the session clock, every
    dialogue track's words heard: the pause a listener hears the trim shorten. ``None``
    when the words do not bound it.
    """

    start: float
    end: float
    silence_sec: float | None = field(default=None, compare=False)

    @property
    def span(self) -> tuple[float, float]:
        return self.start, self.end


def pause_air_span(
    project: EpisodeProject,
    track_id: str,
    start: float,
    end: float,
    *,
    defaults: EffectiveConfig,
    sample_rate: int = 16000,
    audio_caches: Mapping[str, TrackAudioCache] | None = None,
    word_indexes: Mapping[str, CutWordIndex] | None = None,
    session_air: SessionAir | None = None,
) -> PauseAir | PauseAirSkip:
    """The longest stretch of air in ``[start, end)``, or why there is none.

    A session ripple removes the same window of session time from every dialogue track, so
    the trim is judged by one rule on all of them, the trim's own included, each read
    through its own lane at the session time the window is played (:class:`SessionAir`).
    A recording's room, the line between room and sound, and its speech level come from
    that recording's levels alone (:mod:`podcast_mcp.edits.room_model`), never from the
    pause asked about. Sounds are read every millisecond from a grid counted from the recording's
    first loud sample, so every query of one recording reads the same grid: a sound's edges do not
    depend on the query or the transcript; a cut moves them only by moving the room line a few
    hundredths of a dB (``SOUND_EDGE_TOL_SEC`` is the slack). No edge sits inside a sound. A sound
    that reaches 40 dB under its track's speech level stays whole and splits the air, and a quieter
    one is removed whole when the span holds all of it or kept whole when it crosses an edge.

    A lane that plays nothing under part of the window has no audio there. A recording
    that cannot be read, or whose room cannot be measured, gives
    :attr:`PauseAirSkip.NO_ROOM`, the trim's own or a peer's, because an edge on it could
    not be checked; so does the trim's own track when it has no speech level. A trim with
    nothing left gives :attr:`PauseAirSkip.NO_AIR`. ``session_air`` is the run's, built once
    for every candidate; without one the call reads what it needs from ``audio_caches``
    and ``word_indexes``. Disabled handling returns the input without reading audio.
    """
    if not (math.isfinite(start) and math.isfinite(end) and start < end):
        return PauseAirSkip.NO_AIR
    if not _breath_cfg(defaults)["enabled"]:
        return PauseAir(start, end)
    air = session_air or SessionAir(
        project, audio_caches=audio_caches, word_indexes=word_indexes, sample_rate=sample_rate
    )
    runs = pause_air_runs(air, air.timeline or SessionTimeline(project), track_id, start, end)
    if isinstance(runs, PauseAirSkip):
        return runs
    run, span = runs[0]
    return PauseAir(
        start if abs(span[0] - start) < CLOCK_EPS_SEC else span[0],
        end if abs(span[1] - end) < CLOCK_EPS_SEC else span[1],
        air.silence_around(run[0], run[1]),
    )


def _mostly_breath(
    start: float,
    end: float,
    *,
    read: Callable[[float, float], np.ndarray],
    words: CutWordIndex,
    profile: LevelProfile,
    cfg: dict[str, Any],
    sample_rate: int,
    defaults: EffectiveConfig,
) -> bool:
    """Whether a breath covers at least half of ``[start, end)``.

    The breath run inside the span counts, and so does a complete breath traced to
    room tone. Any span covering half of the cut contains its midpoint, so the edge
    evidence at the midpoint finds the complete breath.
    """
    mid = (start + end) / 2
    origin = max(0.0, mid - _LEVEL_CONTEXT_SEC)
    samples = _read_evidence(read, origin, mid + _LEVEL_CONTEXT_SEC - origin)
    if not samples.size or not np.all(np.isfinite(samples)):
        return False
    keep_out = _kept_spans(words, origin, origin + samples.size / sample_rate, start, end)
    evidence = _edge_evidence(
        samples,
        origin,
        mid,
        sample_rate=sample_rate,
        profile=profile,
        cfg=cfg,
        keep_out=keep_out,
        defaults=defaults,
    )
    if isinstance(evidence, _CompleteEdgeBreath):
        breath: BreathSpan | None = evidence.span
    else:
        breath = classify_breath_samples(
            samples,
            origin,
            sample_rate=sample_rate,
            vad_backend=cfg["vad_backend"],
            speech_reference_rms=profile.speech_rms,
            noise_floor_rms=profile.room_rms,
            bounds=BreathSearchBounds(
                min_duration_sec=cfg["min_duration_ms"] / 1000.0,
                max_duration_sec=cfg["max_duration_ms"] / 1000.0,
                keep_out=keep_out,
                search_sec=(start, end),
            ),
            defaults=defaults,
        )
    if breath is None:
        return False
    return min(breath.end, end) - max(breath.start, start) >= (end - start) / 2


def extend_cut_for_breaths(
    start: float,
    end: float,
    breaths: list[BreathSpan],
) -> tuple[float, float]:
    if not breaths:
        return start, end
    new_start = start
    new_end = end
    for span in breaths:
        if span.end <= start + 1e-3 or span.start >= end - 1e-3:
            if span.side == "before" or span.end <= start + 1e-3:
                new_start = min(new_start, span.start)
            if span.side == "after" or span.start >= end - 1e-3:
                new_end = max(new_end, span.end)
        else:
            new_start = min(new_start, span.start)
            new_end = max(new_end, span.end)
    if new_end <= new_start + 1e-4:
        return start, end
    return new_start, new_end


__all__ = [
    "DEFAULT_BREATH_BOUNDS",
    "BreathSearchBounds",
    "BreathSpan",
    "LevelBand",
    "PauseAir",
    "PauseAirSkip",
    "breath_level_band",
    "breath_level_floor",
    "classify_breath_samples",
    "detect_adjacent_breath",
    "extend_cut_for_breaths",
    "pause_air_span",
]

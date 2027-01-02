from __future__ import annotations

import logging
import math
from collections.abc import Mapping, Sequence
from typing import Any, Literal

import numpy as np

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits import (
    cut_speech,
    join_continuity,
    pending_ops,
    speech_energy_guard,
    verdict_cache,
    windowed_source_cache,
)
from podcast_mcp.edits.audio_cache import TrackAudioCache, recording_audio_cache, source_audio_cache
from podcast_mcp.edits.breath_detect import (
    _LEVEL_CONTEXT_SEC,
    PauseAirSkip,
    _audio_reader,
    _breath_cfg,
    _ClearEdge,
    _CompleteEdgeBreath,
    _edge_evidence,
    _kept_spans,
    _mostly_breath,
    _read_evidence,
    _UncertainEdge,
    breath_level_floor,
)
from podcast_mcp.edits.cut_effects import CutAudioEffect, PadEffect
from podcast_mcp.edits.cut_effects_cache import _clips_sig
from podcast_mcp.edits.cut_placement import (
    CutRejected,
    CutScopeHold,
    held_pause_observation_span,
    original_pause_support,
    pause_words,
)
from podcast_mcp.edits.cut_policy import CUT_EDGE_CHECKS, BreathEdgeAction, CutJoin
from podcast_mcp.edits.cut_safety_acoustics import (
    _HELD_EDGE_SEC,
    EDGE_NUDGE_MAX_SEC,
    INTERIOR_SPEECH_MIN_SEC,
    VOICE_EDGE_PAD_SEC,
    AcousticsHooks,
    HeldAcoustics,
    MeasuredSources,
    UnavailableAudioFinding,
    VoicedEdgeAssessment,
    _contributor_ends_in_valley,
    _heard_cache,
    _source_clock_cache,
    assess_voiced_edges,
    run_complete_effect_acoustics,
)
from podcast_mcp.edits.cut_safety_placement import (
    CutScopeResolution,
    CutScopeUnavailable,
    HeldPause,
    PeerObservations,
    ResolvedCutScope,
    SourceCutObservations,
    SpeakerScopeSnapshot,
    apply_safety_actions,
    hold_is_overridable,
    run_complete_effect_placement,
    safety_observation_label,
)
from podcast_mcp.edits.cut_speech import CutSpeechConfirmation, SourceExtent
from podcast_mcp.edits.filler_pacing import pause_trim_is_imperceptible
from podcast_mcp.edits.inaudible_cuts import CutWordIndex
from podcast_mcp.edits.join_continuity import JoinContinuityConfig, JoinContinuityReport
from podcast_mcp.edits.join_splice_dsp import (
    JoinBlendSpec,
    resolve_cached_baseline,
    resolve_proposed_cut_source_bounds,
)
from podcast_mcp.edits.pause_floor import retained_pause_floor_sec
from podcast_mcp.edits.ripple import RippleRemoval, TrackExtent
from podcast_mcp.edits.session_air import GeometricPause, SessionAir
from podcast_mcp.edits.speech_energy_guard import SpeechEnergyGuardResult
from podcast_mcp.edits.tighten_reasons import is_part_of_pause_reason, is_pause_reason
from podcast_mcp.edits.timeline_ops import LaneUnavailable, bind_pause_effects
from podcast_mcp.edits.voiced_runs import FRAME_SEC
from podcast_mcp.edits.windowed_source_cache import HeldSourceOptions
from podcast_mcp.engines import speaker_id
from podcast_mcp.engines.level_profile import frame_levels_db, level_profile
from podcast_mcp.engines.pcm_cache import TrackRmsCacheSet
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EditDecision, EpisodeProject
from podcast_mcp.models.editorial import ExactRangeTarget
from podcast_mcp.models.words_revision import words_revision
from podcast_mcp.project import transcript_context
from podcast_mcp.util.batch_scope import scoped
from podcast_mcp.util.intervals import merge_intervals, subtract_intervals
from podcast_mcp.util.process import SubprocessError
from podcast_mcp.util.timebase import SourceSec, TimelineSec
from podcast_mcp.util.tracks import dialogue_track_ids, recording_audio_path

log = logging.getLogger(__name__)

__all__ = [
    "EDGE_NUDGE_MAX_SEC",
    "INTERIOR_SPEECH_MIN_SEC",
    "VOICE_EDGE_PAD_SEC",
    "CutRejected",
    "CutScopeResolution",
    "CutScopeUnavailable",
    "HeldAcoustics",
    "HeldPause",
    "HeldSourceOptions",
    "MeasuredSources",
    "PeerObservations",
    "ResolvedCutScope",
    "SourceCutObservations",
    "SpeakerScopeSnapshot",
    "UnavailableAudioFinding",
    "VoicedEdgeAssessment",
    "_contributor_ends_in_valley",
    "_heard_cache",
    "_peer_policy",
    "_source_clock_cache",
    "apply_safety_actions",
    "assess_cross_track_speech",
    "assess_held_pause",
    "assess_held_source",
    "assess_proposed_cut",
    "assess_voiced_edges",
    "complete_effect_acoustics",
    "complete_effect_placement",
    "hold_is_overridable",
    "observe_source_cut",
    "protect_cut_breaths",
    "protect_cut_edges",
    "resolve_cut_scope",
    "safety_observation_label",
]


def protect_cut_breaths(
    project: EpisodeProject,
    track_id: str,
    start: float,
    end: float,
    *,
    defaults: EffectiveConfig,
    sample_rate: int = 16000,
    audio_cache: TrackAudioCache | None = None,
    word_index: CutWordIndex | None = None,
    strict: bool = True,
    held: bool = False,
) -> tuple[float, float] | None:
    if not (
        math.isfinite(start) and math.isfinite(end) and (start < end or (held and start == end))
    ):
        return None
    cfg = _breath_cfg(defaults)
    if not cfg["enabled"]:
        return start, end
    no_evidence = None if strict else (start, end)
    read = _audio_reader(project, track_id, sample_rate, audio_cache)
    if read is None:
        return no_evidence
    context_start = max(0.0, start - _LEVEL_CONTEXT_SEC)
    before = _read_evidence(read, context_start, start - context_start)
    after = _read_evidence(read, end, _LEVEL_CONTEXT_SEC)
    context = np.concatenate([before, after])
    if not np.all(np.isfinite(context)):
        return no_evidence
    profile = level_profile(context, sample_rate)
    if profile is None:
        return no_evidence
    words = word_index or CutWordIndex.build(project, track_id)
    windows = []
    for edge in (start, end):
        origin = max(0.0, edge - _LEVEL_CONTEXT_SEC)
        samples = _read_evidence(read, origin, edge + _LEVEL_CONTEXT_SEC - origin)
        windows.append((origin, samples))

    def inspect(
        edge: float, window: tuple[float, np.ndarray], bounds: tuple[float, float]
    ) -> _ClearEdge | _CompleteEdgeBreath | _UncertainEdge:
        origin, samples = window
        keep_out = _kept_spans(words, origin, origin + samples.size / sample_rate, *bounds)
        return _edge_evidence(
            samples,
            origin,
            edge,
            sample_rate=sample_rate,
            profile=profile,
            cfg=cfg,
            keep_out=keep_out,
            defaults=defaults,
        )

    evidence = [
        inspect(edge, window, (start, end))
        for edge, window in zip((start, end), windows, strict=True)
    ]
    if strict and any(isinstance(item, _UncertainEdge) for item in evidence):
        return None
    if held and any(isinstance(item, _CompleteEdgeBreath) for item in evidence):
        return None
    new_start = evidence[0].span.end if isinstance(evidence[0], _CompleteEdgeBreath) else start
    new_end = evidence[1].span.start if isinstance(evidence[1], _CompleteEdgeBreath) else end
    if new_start > new_end or (new_start == new_end and not held):
        return None
    if strict:
        for edge, window in zip((start, end), windows, strict=True):
            if isinstance(inspect(edge, window, (new_start, new_end)), _UncertainEdge):
                return None
    elif _mostly_breath(
        new_start,
        new_end,
        read=read,
        words=words,
        profile=profile,
        cfg=cfg,
        sample_rate=sample_rate,
        defaults=defaults,
    ):
        return None
    return new_start, new_end


def protect_cut_edges(
    project: EpisodeProject,
    track_id: str,
    start: float,
    end: float,
    *,
    join: CutJoin,
    defaults: EffectiveConfig,
    sample_rate: int = 16000,
    audio_cache: TrackAudioCache | None = None,
    word_index: CutWordIndex | None = None,
) -> tuple[float, float] | None:
    action = CUT_EDGE_CHECKS[join].breaths
    if action is BreathEdgeAction.IGNORE:
        return start, end
    return protect_cut_breaths(
        project,
        track_id,
        start,
        end,
        defaults=defaults,
        sample_rate=sample_rate,
        audio_cache=audio_cache,
        word_index=word_index,
        strict=action is BreathEdgeAction.PROTECT,
    )


def assess_cross_track_speech(
    project: EpisodeProject,
    cut_track_id: str,
    src_start: float,
    src_end: float,
    *,
    defaults: EffectiveConfig,
    caches: TrackRmsCacheSet | None = None,
    _admissible_spans: Sequence[tuple[float, float]] | None = None,
) -> SpeechEnergyGuardResult:
    """Return tracks that are speaking over the cut's mapped timeline window.

    A peer's own sound decides. Where it cannot be read (no stem or source audio),
    the peer's unsuppressed words whose own voice is in the window decide instead.
    """
    if src_end <= src_start or not speech_energy_guard.speech_energy_guard_enabled(defaults):
        return SpeechEnergyGuardResult(blocking_track_ids=(), action=None)

    spans = (
        list(_admissible_spans)
        if _admissible_spans is not None
        else SessionTimeline(project).map_source_span(
            cut_track_id, SourceSec(src_start), SourceSec(src_end)
        )
    )
    # A track-local hole inside the gap splits it into several mapped spans;
    # peer speech in any span at or above min_overlap can block, not just the
    # largest one (#793).
    levels = speech_energy_guard.measure_peer_speech(
        project,
        spans,
        owner_track_ids=(cut_track_id,),
        peer_track_ids=dialogue_track_ids(project),
        defaults=defaults,
        caches=caches,
        _admissible_spans=_admissible_spans,
    )
    if levels is None:
        return SpeechEnergyGuardResult(blocking_track_ids=(), action=None)
    min_overlap = speech_energy_guard.guard_min_overlap_sec(defaults)
    blocking = levels.speaking + tuple(
        tid
        for tid, unread in levels.unread.items()
        if tid not in levels.speaking
        and speech_energy_guard.speech_words_in(
            project, tid, unread, min_overlap, voiced=True, defaults=defaults
        )
    )
    if not blocking:
        return SpeechEnergyGuardResult(
            blocking_track_ids=(),
            action=None,
            cut_rms_db=levels.owner_rms_db,
            other_rms_db=levels.peer_rms_db,
        )
    return SpeechEnergyGuardResult(
        blocking_track_ids=blocking,
        action=speech_energy_guard.speech_energy_on_conflict(defaults),
        cut_rms_db=levels.owner_rms_db,
        other_rms_db=levels.peer_rms_db,
    )


def resolve_cut_scope(
    project: EpisodeProject,
    cut_track_id: str,
    src_start: float,
    src_end: float,
    *,
    requested_scope: str = "session",
    defaults: EffectiveConfig,
    caches: TrackRmsCacheSet | None = None,
    speaker: SpeakerScopeSnapshot | None = None,
    _admissible_spans: Sequence[tuple[float, float]] | None = None,
) -> CutScopeResolution:
    """Pick the cut's scope; ``speaker`` reuses profiles a run already loaded."""
    if requested_scope == "track":
        return ResolvedCutScope("intentional_track")

    try:
        profiles = (
            dict(speaker.profiles) if speaker is not None else speaker_id.load_all_profiles(project)
        )
        if profiles:
            config = (
                speaker.config
                if speaker is not None and speaker.config is not None
                else transcript_context.load_transcript_context(project).speaker_id
            )
            role = speaker_id.assess_speaker_cut_role(
                project,
                cut_track_id,
                src_start,
                src_end,
                config,
                profiles=profiles,
                role_memo=speaker.role_memo if speaker is not None else None,
            )
            if role and role.get("role") == "bleed":
                return ResolvedCutScope("speaker_bleed")
    except Exception as exc:
        verdict_cache.mark_unstable()
        log.debug("speaker cut scope guard skipped: %s", exc, exc_info=True)

    try:
        guard = assess_cross_track_speech(
            project,
            cut_track_id,
            src_start,
            src_end,
            defaults=defaults,
            caches=caches,
            _admissible_spans=_admissible_spans,
        )
    except (OSError, ValueError):
        return CutScopeUnavailable()
    if not guard.blocked:
        return ResolvedCutScope("session_clear", guard)
    # skip and review: never session-ripple over live peer speech.
    return ResolvedCutScope("peer_speech", guard)


def _peer_policy(
    evidence: PeerObservations,
    *,
    edit_id: str,
    manual: bool,
    owned: bool,
) -> CutScopeHold | CutSpeechConfirmation | None:
    if manual:
        return None
    mapped = evidence.mapped
    if isinstance(mapped, CutScopeUnavailable):
        return CutScopeHold(edit_id, (), "scope_unavailable")
    if mapped is not None and mapped.cause in {"peer_speech", "speaker_bleed"}:
        return CutScopeHold(
            edit_id,
            mapped.guard.blocking_track_ids if mapped.guard else (),
            "speaker_bleed" if mapped.cause == "speaker_bleed" else "peer_speech",
        )
    if evidence.removed is not None:
        return cut_speech.confirmation_for(evidence.removed, owned=owned)
    return None


def assess_proposed_cut(
    project: EpisodeProject,
    track_id: str,
    cut_start: float,
    cut_end: float,
    *,
    timebase: Literal["source", "timeline"] = "source",
    config: JoinContinuityConfig | None = None,
    defaults: EffectiveConfig,
    audio_caches: dict[str, TrackAudioCache] | None = None,
    fade_ms: float | None = None,
    join_in_mode: str = "cut",
) -> JoinContinuityReport:
    cfg = config or JoinContinuityConfig.from_defaults(defaults)
    src0, src1 = resolve_proposed_cut_source_bounds(
        project, track_id, cut_start, cut_end, timebase=timebase
    )
    track_cache = (audio_caches or {}).get(track_id)
    samples = join_continuity._resolve_source_samples(
        project, track_id, cfg.sample_rate, audio_caches=audio_caches
    )
    cfg = cfg.at_levels(join_continuity.track_level_profile(project, track_id, track_cache))
    i0, i1 = join_continuity._splice_indices((src0, src1), cfg.sample_rate)
    worst = join_continuity._worst_placement(
        samples, cfg.sample_rate, i0, i1, cfg, blend=JoinBlendSpec.from_fade(fade_ms, join_in_mode)
    )
    natural_p95, baseline_ready = resolve_cached_baseline(
        track_cache, samples, cfg, join_continuity._natural_baseline_p95
    )
    target = join_continuity.JoinTarget(track_id, "proposed_cut", float(cut_start), timebase)
    baseline = join_continuity.JoinBaseline(natural_p95=natural_p95, ready=baseline_ready)
    return join_continuity._finalize(
        target,
        risk=worst.risk,
        hits=worst.hits,
        samples=samples,
        cfg=cfg,
        extra_reasons=[
            f"cut {cut_start:.3f}->{cut_end:.3f} ({timebase})",
            *worst.reasons(cfg, cfg.sample_rate),
        ],
        artifacts_dir=project.artifacts_dir(),
        baseline=baseline,
    )


def complete_effect_acoustics(
    project: EpisodeProject,
    effects: Sequence[CutAudioEffect],
    *,
    defaults: dict[str, Any],
    manual_ids: frozenset[str] = frozenset(),
    pauses: Mapping[str, HeldPause | CutRejected | None] | None = None,
    join: CutJoin | None = None,
    unavailable: Mapping[str, UnavailableAudioFinding] | None = None,
    measured: MeasuredSources | None = None,
) -> list[CutScopeHold]:
    """Holds for the acoustics of ``effects`` on ``project``.

    ``measured`` is the caller's promise that ``project`` is not written while the dict
    lives: a source window already assessed on the same project, defaults and recording
    audio is then not assessed again. The caller clears it when the project changes.
    The dict is not locked: one thread reads and writes it. Outside a batch scope each
    recording lookup is a new object, so nothing is shared and the result is unchanged.
    """
    return run_complete_effect_acoustics(
        project,
        effects,
        defaults=defaults,
        hooks=AcousticsHooks(
            recording_cache=recording_audio_cache,
            assess_held_source=assess_held_source,
            assess_proposed_cut=assess_proposed_cut,
            ends_in_valley=_contributor_ends_in_valley,
            pause_imperceptible=pause_trim_is_imperceptible,
        ),
        manual_ids=manual_ids,
        pauses=pauses,
        join=join,
        unavailable=unavailable,
        measured=measured,
    )


def assess_held_source(
    project: EpisodeProject,
    track_id: str,
    start: float,
    end: float,
    *,
    defaults: dict[str, Any],
    audio_cache: TrackAudioCache | None = None,
    options: HeldSourceOptions | None = None,
) -> HeldAcoustics:
    opts = options or HeldSourceOptions()
    lo = max(0.0, start - opts.fade_out_ms / 1000)
    hi = end + opts.fade_in_ms / 1000

    def run(cache: TrackAudioCache) -> HeldAcoustics:
        flags: list[str] = []
        transcript = project.transcript_for_source(track_id, opts.source_id)
        words = CutWordIndex.from_transcript(transcript, track_id)
        samples = cache.window(max(0.0, lo - FRAME_SEC), hi + FRAME_SEC)
        if samples.size == 0 or not np.all(np.isfinite(samples)):
            verdict_cache.mark_unstable()
            return HeldAcoustics(("audio_unavailable",))
        voice = assess_voiced_edges(
            lo,
            hi,
            selected_start=start,
            selected_end=end,
            pause=opts.pause,
            audio_cache=cache,
            word_index=words,
            end_in_valley=opts.end_in_valley,
        )
        if voice.flag is not None:
            flags.append(voice.flag)
        if (
            voice.flag is not None
            and transcript is not None
            and any(
                not word.suppressed
                and not word.ignored
                and any(word.start < edge < word.end for edge in (lo, start, end, hi))
                for word in transcript.words
            )
        ):
            flags.append("word_edge")
        checks = CUT_EDGE_CHECKS[opts.join]
        breath_floor = breath_level_floor(cache.profile.room_rms, cache.profile.speech_rms)
        support = (
            cache.window(lo, hi)
            if opts.retained_envelope
            else np.concatenate(
                [cache.window(max(0.0, edge - FRAME_SEC), edge + FRAME_SEC) for edge in (lo, hi)]
            )
        )
        levels = frame_levels_db(support, cache.waveform.sample_rate)
        breath_support = (
            bool(np.any(levels >= 20 * math.log10(breath_floor)))
            if breath_floor > 0
            else bool(np.any(support))
        )
        if (
            checks.breaths is not BreathEdgeAction.IGNORE
            and breath_support
            and protect_cut_breaths(
                project,
                track_id,
                lo,
                hi,
                defaults=defaults,
                audio_cache=cache,
                word_index=words,
                strict=checks.breaths is BreathEdgeAction.PROTECT,
                held=True,
            )
            is None
        ):
            flags.append("breath_edge")
        return HeldAcoustics(tuple(flags))

    if audio_cache is not None:
        return run(audio_cache)
    try:
        return windowed_source_cache.run_with_windowed_source(
            project,
            recording_audio_path(project, track_id, opts.source_id),
            lo,
            hi,
            run=run,
            full=lambda: source_audio_cache(project, track_id, opts.source_id),
        )
    except (OSError, ValueError, SubprocessError):
        verdict_cache.mark_unstable()
        return HeldAcoustics(("audio_unavailable",))


def _session_air(project: EpisodeProject, audio_caches: dict[str, TrackAudioCache]) -> SessionAir:
    box: dict[str, tuple[tuple[Any, ...], SessionAir]] = scoped("cut_safety_session_air", dict)
    clips_sig = _clips_sig(project.clips)
    transcript_fp = tuple(
        (t.track_id, t.source_id, id(t), id(t.words), len(t.words), len(t.archived_words))
        for t in project.transcripts
    )
    ac_sig = tuple((k, id(v)) for k, v in audio_caches.items())
    sig = (
        id(project),
        project.meta.workspace_dir,
        words_revision(),
        transcript_fp,
        project.tracks,
        project.sources,
        project.editorial.speaker_splits,
        clips_sig,
        ac_sig,
    )
    cached = box.get("entry")
    if cached is not None and cached[0] == sig:
        return cached[1]
    snap_sig = (
        id(project),
        project.meta.workspace_dir,
        words_revision(),
        transcript_fp,
        [t.model_copy(deep=True) for t in project.tracks],
        [s.model_copy(deep=True) for s in project.sources],
        [sp.model_copy(deep=True) for sp in project.editorial.speaker_splits],
        clips_sig,
        ac_sig,
    )
    air = SessionAir(project, audio_caches=audio_caches)
    box["entry"] = (snap_sig, air)
    return air


def assess_held_pause(
    project: EpisodeProject,
    edit: EditDecision,
    span: tuple[TimelineSec, TimelineSec],
    *,
    defaults: dict[str, Any],
    audio_caches: dict[str, TrackAudioCache],
    manual: bool,
) -> HeldPause | CutRejected:
    tid = pending_ops.require_track_id(edit)
    words = pause_words(project, tid, edit.start, edit.end, span=span)
    if isinstance(words, CutRejected):
        return words
    before, after = words
    pause_span = held_pause_observation_span(project, edit, span, words, defaults)
    observation_span = (pause_span.lo, pause_span.hi)
    air = _session_air(project, audio_caches)
    acoustic = not manual and bool(
        defaults.get("tighten", {}).get("breath_handling", {}).get("enabled", True)
    )
    observation = (
        GeometricPause(())
        if manual
        else air.pause_observation(*observation_span, acoustic=acoustic)
    )
    if isinstance(observation, PauseAirSkip):
        return CutRejected(observation.value)
    original = original_pause_support(project, tid, words, observation, span=span)
    if isinstance(original, CutRejected):
        return original
    if not manual:
        if acoustic:
            sounds = air.sounds_in(float(span[0]), float(span[1]), needs_speech=tid)
            if isinstance(sounds, PauseAirSkip):
                return CutRejected(sounds.value)
            if any(
                (not s.removable and min(s.hi, span[1]) - max(s.lo, span[0]) > _HELD_EDGE_SEC)
                or any(s.lo + _HELD_EDGE_SEC < edge < s.hi - _HELD_EDGE_SEC for edge in span)
                for s in sounds
            ):
                return CutRejected("pause_air")
        quiet = merge_intervals(
            (float(piece.source_start), float(piece.source_end)) for piece in original.pieces
        )
        retained = sum(hi - lo for lo, hi in subtract_intervals(quiet, [(edit.start, edit.end)]))
        floor, _solo = retained_pause_floor_sec(
            project, tid, before.end, after.start, defaults, None
        )
        if retained < floor - _HELD_EDGE_SEC:
            return CutRejected("no_air")
    removal = RippleRemoval.of([TrackExtent(tid, float(span[0]), float(span[1]))])
    effects = bind_pause_effects(
        project,
        float(span[0]),
        removal,
        observation=observation,
        splice_fade_ms=edit.crossfade_ms,
        defaults=defaults,
    )
    if isinstance(effects, LaneUnavailable):
        return CutRejected("pause_effects", (effects,))
    return HeldPause(
        effects,
        0.0
        if manual or is_part_of_pause_reason(edit.reason)
        else air.silence_around(float(span[0]), float(span[1])) or pause_span.word_gap,
        observation_span,
    )


def observe_source_cut(
    project: EpisodeProject,
    edit: EditDecision,
    *,
    defaults: dict[str, Any],
    manual: bool,
    batch: Sequence[SourceExtent],
    audio_caches: dict[str, TrackAudioCache],
    timeline_caches: TrackRmsCacheSet,
    placed: tuple[CutScopeHold | None, tuple[TimelineSec, TimelineSec]],
) -> SourceCutObservations:
    placement, span = placed
    pause = (
        assess_held_pause(
            project, edit, span, defaults=defaults, audio_caches=audio_caches, manual=manual
        )
        if is_pause_reason(edit.reason)
        else None
    )
    tid = pending_ops.require_track_id(edit)
    removal = (
        None
        if edit.scope == "track"
        else RippleRemoval.of([TrackExtent(tid, float(span[0]), float(span[1]))])
    )
    mapped = (
        resolve_cut_scope(
            project,
            tid,
            edit.start,
            edit.end,
            requested_scope=edit.scope or "session",
            defaults=defaults,
            caches=timeline_caches,
            _admissible_spans=((float(span[0]), float(span[1])),),
        )
        if removal
        else None
    )
    speech = (
        cut_speech.assess_cut_speech(
            project, removal, also_chosen=batch, timeline_caches=timeline_caches, defaults=defaults
        )
        if removal
        else None
    )
    return SourceCutObservations(span, placement, pause, PeerObservations(mapped, speech), removal)


def complete_effect_placement(
    before: EpisodeProject,
    candidate: EpisodeProject,
    edit_id: str,
    observation: SourceCutObservations | None = None,
    pads: Sequence[PadEffect] = (),
    exact_range: ExactRangeTarget | None = None,
) -> CutScopeHold | None:
    return run_complete_effect_placement(
        before,
        candidate,
        edit_id,
        observation=observation,
        pads=pads,
        exact_range=exact_range,
        timeline_cls=SessionTimeline,
    )

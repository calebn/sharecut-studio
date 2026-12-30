"""Acoustic assessment helpers for cut_safety.complete_effect_acoustics."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, TypeAlias

from podcast_mcp.edits import pending_ops, verdict_cache, windowed_source_cache
from podcast_mcp.edits.audio_cache import TrackAudioCache
from podcast_mcp.edits.cut_effects import CutAudioEffect, heard_at_join
from podcast_mcp.edits.cut_placement import (
    SOURCE_GEOMETRY_TOLERANCE_SEC,
    CutRejected,
    CutScopeHold,
)
from podcast_mcp.edits.cut_policy import CutJoin
from podcast_mcp.edits.cut_safety_placement import HeldPause
from podcast_mcp.edits.inaudible_cuts import CutWordIndex
from podcast_mcp.edits.join_continuity import JoinContinuityConfig, JoinContinuityReport
from podcast_mcp.edits.tighten_reasons import is_acoustic_filler_reason
from podcast_mcp.edits.voiced_runs import (
    FRAME_SEC,
    audible_runs,
    run_straddling,
    voiced_runs,
    voiced_sec_inside,
)
from podcast_mcp.edits.word_onset import edge_decays_into_valley, next_kept_word
from podcast_mcp.engines import track_evidence
from podcast_mcp.engines.level_profile import LEVEL_FRAME_SEC, LevelProfile
from podcast_mcp.engines.split_lanes import split_siblings
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.intervals import merge_intervals
from podcast_mcp.util.media_identity import same_recording
from podcast_mcp.util.process import SubprocessError
from podcast_mcp.util.tracks import recording_audio_path

EDGE_NUDGE_MAX_SEC = 0.5
VOICE_EDGE_PAD_SEC = 0.051
INTERIOR_SPEECH_MIN_SEC = 0.1
# Each approved cut moves the room line a little, and with it the edges of the sounds: by up
# to 8 ms in 30 s scenes. A sound starts and ends in room: it is read from levels averaged
# over 50 ms, with 5 ms of guard at each side.
_HELD_EDGE_SEC = LEVEL_FRAME_SEC


@dataclass(frozen=True)
class VoicedEdgeAssessment:
    start: float
    end: float
    # ``interior_speech``: the span holds voice the ripple would delete (a pause's
    # own track, or any track a session cut removes the window from).
    # ``interior_audio``: a pause span is not dead air on every track it ripples.
    # ``voiced_edge``: an edge sits in kept voice and no in-bounds nudge frees it.
    flag: str | None = None


def assess_voiced_edges(
    cut_start: float,
    cut_end: float,
    *,
    selected_start: float,
    selected_end: float,
    pause: bool,
    audio_cache: TrackAudioCache,
    word_index: CutWordIndex,
    peer_caches: Sequence[TrackAudioCache] = (),
    accept_nudge: Callable[[tuple[float, float], float, float], tuple[float, float] | None]
    | None = None,
    end_in_valley: bool = False,
) -> VoicedEdgeAssessment:
    """Classify held edges; candidate preparation alone may supply an in-bounds nudge.

    ``end_in_valley`` ends this track's voiced runs at a valley a listener hears as a
    boundary (:data:`HEARD_APART_DEPTH_DB`), for a cut whose end was placed in one
    (:func:`~podcast_mcp.edits.word_onset.edge_decays_into_valley`) or the fade-in region
    that follows it. It applies to both edges because it cannot be limited to the end:
    the fade-in's start is that same valley. A cut's own start lies after the previous
    word's voice (:func:`~podcast_mcp.edits.word_onset.voice_end`), so a valley split
    cannot free a start edge that sat inside kept voice, unless it sits in a valley
    ``HEARD_APART_DEPTH_DB`` deep, which is a break a listener hears.
    """
    reach = EDGE_NUDGE_MAX_SEC + VOICE_EDGE_PAD_SEC + FRAME_SEC
    window_lo, window_hi = cut_start - reach, cut_end + reach
    own_runs = voiced_runs(
        audio_cache.waveform,
        window_lo,
        window_hi,
        floor_db=audio_cache.profile.voice_floor_db,
        split_at_valleys=end_in_valley,
    )
    peer_runs = [
        voiced_runs(c.waveform, window_lo, window_hi, floor_db=c.profile.voice_floor_db)
        for c in peer_caches
    ]
    span_lo = min(selected_start, cut_start)
    span_hi = max(selected_end, cut_end)

    def kept_word_in(lo: float, hi: float) -> bool:
        # A run cut off by the window may go on into a word the window never saw.
        if lo <= window_lo + FRAME_SEC:
            lo = -math.inf
        if hi >= window_hi - FRAME_SEC:
            hi = math.inf
        return word_index.kept_word_overlaps(lo, hi, exclude_start=span_lo, exclude_end=span_hi)

    needs_review = False
    for runs, own in ((own_runs, True), *((runs, False) for runs in peer_runs)):
        run = run_straddling(runs, cut_start)
        if run is not None:
            nudged = None
            if accept_nudge is not None and (not own or kept_word_in(run[0], cut_start)):
                nudged = accept_nudge((cut_start, cut_end), run[1] + VOICE_EDGE_PAD_SEC, cut_end)
            if nudged is None:
                needs_review = True
            else:
                cut_start = nudged[0]
        run = run_straddling(runs, cut_end)
        if run is not None:
            nudged = None
            if accept_nudge is not None and (not own or kept_word_in(cut_end, run[1])):
                nudged = accept_nudge((cut_start, cut_end), cut_start, run[0] - VOICE_EDGE_PAD_SEC)
            if nudged is None:
                needs_review = True
            else:
                cut_end = nudged[1]
    deleted = [*peer_runs, *([own_runs] if pause else [])]
    if any(
        voiced_sec_inside(runs, cut_start, cut_end) >= INTERIOR_SPEECH_MIN_SEC for runs in deleted
    ):
        return VoicedEdgeAssessment(cut_start, cut_end, "interior_speech")
    if pause and any(
        voiced_sec_inside(
            audible_runs(c.waveform, cut_start, cut_end, floor_db=c.profile.voice_floor_db),
            cut_start,
            cut_end,
        )
        >= INTERIOR_SPEECH_MIN_SEC
        for c in (audio_cache, *peer_caches)
    ):
        return VoicedEdgeAssessment(cut_start, cut_end, "interior_audio")
    return VoicedEdgeAssessment(cut_start, cut_end, "voiced_edge" if needs_review else None)


@dataclass(frozen=True)
class HeldAcoustics:
    flags: tuple[str, ...] = ()

    @property
    def needs_review(self) -> bool:
        return bool(self.flags)


MeasuredSources: TypeAlias = dict[tuple[Any, ...], tuple[HeldAcoustics, tuple[object, ...]]]
UnavailableAudioFinding: TypeAlias = Literal["audio_unavailable", "late_mpeg_audio"]
_JoinSubject: TypeAlias = tuple[str, float, Path, float, float]


@dataclass(frozen=True)
class AcousticsHooks:
    """Live call-time hooks supplied by ``cut_safety`` so monkeypatches remain active."""

    recording_cache: Callable[..., TrackAudioCache]
    assess_held_source: Callable[..., HeldAcoustics]
    assess_proposed_cut: Callable[..., JoinContinuityReport]
    ends_in_valley: Callable[
        [EpisodeProject, frozenset[str], CutAudioEffect, TrackAudioCache], bool
    ]
    pause_imperceptible: Callable[[float, float], bool]


def _heard_cache(
    project: EpisodeProject,
    effect: CutAudioEffect,
    heard: dict[str, TrackAudioCache],
    source: TrackAudioCache,
    defaults: dict[str, Any],
) -> TrackAudioCache:
    """The track of ``effect`` as heard, its mutes included, on the effect's source clock."""
    tid, before = effect.track_id, effect.before
    if (cache := heard.get(tid)) is None:
        audio = track_evidence.heard(project, tid, defaults, plain=effect.before_plain_graph)
        cache = heard[tid] = TrackAudioCache(audio.jump, audio.waveform)
    return _source_clock_cache(
        cache,
        0.0 if before is None else before.offset_at(effect.start),
        recording_profile=(source.jump.profile, source.waveform.profile),
    )


def _source_clock_cache(
    cache: TrackAudioCache,
    source_to_timeline_offset: float,
    *,
    recording_profile: tuple[LevelProfile, LevelProfile] | None = None,
) -> TrackAudioCache:
    return TrackAudioCache(
        jump=replace(
            cache.jump,
            timeline_offset_sec=-source_to_timeline_offset,
            recording_profile=recording_profile[0]
            if recording_profile
            else cache.jump.recording_profile,
        ),
        waveform=replace(
            cache.waveform,
            timeline_offset_sec=-source_to_timeline_offset,
            recording_profile=recording_profile[1]
            if recording_profile
            else cache.waveform.recording_profile,
        ),
    )


def _contributor_ends_in_valley(
    project: EpisodeProject, ids: frozenset[str], effect: CutAudioEffect, cache: TrackAudioCache
) -> bool:
    """Whether a contributing acoustic cut ends in the valley its sound decays into before
    the next kept word: the proposal's own rule (#1358), so approval holds what it held.

    The cut's own span decides, not the effect's: a mute's fade-in region starts in that
    valley and cannot see the hum before it.
    """
    transcript = project.transcript_for_source(effect.track_id, effect.source_id)
    for edit in project.edit_decisions:
        if edit.id not in ids or not is_acoustic_filler_reason(edit.reason):
            continue
        after = next_kept_word(transcript, edit.end)
        if after is not None and edge_decays_into_valley(cache, edit.start, edit.end, after.start):
            return True
    return False


def _effect_join_subject(
    project: EpisodeProject,
    effects: Sequence[CutAudioEffect],
    edit_id: str,
) -> _JoinSubject | None:
    edit = next((item for item in project.edit_decisions if item.id == edit_id), None)
    try:
        if edit is None:
            return None
        tid = pending_ops.require_track_id(edit)
        recording = recording_audio_path(project, tid, edit.source_id).resolve(strict=True)
        siblings = split_siblings(project, tid)
        placements: list[tuple[str, float]] = []
        unresolved_placement = False
        for effect in (e for e in effects if e.track_id not in siblings):
            if (
                edit_id not in effect.contributors
                or effect.envelope is not None
                or effect.join is not CutJoin.SPLICE
                or effect.start >= effect.end
                or effect.start >= edit.end
                or effect.end <= edit.start
            ):
                continue
            try:
                if not same_recording(effect.recording, recording):
                    continue
            except (OSError, ValueError, SubprocessError):
                unresolved_placement = True
                continue
            if effect.before is None:
                unresolved_placement = True
                continue
            offset = effect.before.offset_at(edit.start)
            if not any(
                track_id == effect.track_id
                and abs(existing_offset - offset) <= SOURCE_GEOMETRY_TOLERANCE_SEC
                for track_id, existing_offset in placements
            ):
                placements.append((effect.track_id, offset))
        return (
            None
            if unresolved_placement or len(placements) != 1
            else (*placements[0], recording, edit.start, edit.end)
        )
    except (KeyError, OSError, ValueError, SubprocessError):
        return None


def _collect_join_subjects(
    project: EpisodeProject,
    effects: Sequence[CutAudioEffect],
    pauses: Mapping[str, HeldPause | CutRejected | None] | None,
    manual_ids: frozenset[str],
    paused: set[str],
) -> dict[str, _JoinSubject | None]:
    return {
        edit_id: _effect_join_subject(project, effects, edit_id)
        for edit_id, pause in (pauses or {}).items()
        if pause is not None and edit_id not in manual_ids and edit_id not in paused
    }


def _matching_join_quality_ids(
    effect: CutAudioEffect,
    ids: frozenset[str],
    join_subjects: Mapping[str, _JoinSubject | None],
    joins: dict[str, str],
) -> list[str]:
    quality_ids: list[str] = []
    for edit_id in ids:
        if edit_id not in join_subjects:
            continue
        subject = join_subjects[edit_id]
        if subject is None:
            verdict_cache.mark_unstable()
            joins[edit_id] = "audio_unavailable"
            continue
        if effect.before is None or effect.track_id != subject[0]:
            continue
        if effect.start >= subject[4] or effect.end <= subject[3]:
            continue
        offset = effect.before.offset_at(subject[3])
        if abs(offset - subject[1]) > SOURCE_GEOMETRY_TOLERANCE_SEC:
            continue
        try:
            matches_recording = same_recording(effect.recording, subject[2])
        except (KeyError, OSError, ValueError, SubprocessError):
            verdict_cache.mark_unstable()
            joins[edit_id] = "audio_unavailable"
            continue
        if matches_recording:
            quality_ids.append(edit_id)
    return quality_ids


@dataclass
class _JoinGateState:
    enabled: bool
    pauses: Mapping[str, HeldPause | CutRejected | None] | None
    subjects: Mapping[str, _JoinSubject | None]
    scored: set[str]
    joins: dict[str, str]
    recording_cache: Callable[[Path], TrackAudioCache]
    defaults: dict[str, Any]
    assess_proposed_cut: Callable[..., JoinContinuityReport]


def _score_effect_join_continuity(
    project: EpisodeProject,
    effect: CutAudioEffect,
    quality_ids: Sequence[str],
    cache: TrackAudioCache,
    state: _JoinGateState,
) -> None:
    try:
        heard = heard_at_join(project, effect, cache, state.recording_cache)
        report = state.assess_proposed_cut(
            project,
            effect.track_id,
            effect.start,
            effect.end,
            timebase="source",
            defaults=state.defaults,
            config=JoinContinuityConfig.from_defaults(state.defaults),
            audio_caches={effect.track_id: heard},
        )
        if report.verdict != "pass":
            state.joins.update(
                (
                    edit_id,
                    "review_required" if report.verdict == "review" else "join_continuity",
                )
                for edit_id in quality_ids
            )
    except (OSError, ValueError, SubprocessError):
        verdict_cache.mark_unstable()
        state.joins.update((edit_id, "audio_unavailable") for edit_id in quality_ids)


def _select_effect_cache(
    project: EpisodeProject,
    effect: CutAudioEffect,
    *,
    window_bounds: dict[Path, tuple[float, float] | None],
    source_caches: dict[Path, TrackAudioCache],
    heard_caches: dict[str, TrackAudioCache],
    recording_cache: Callable[[Path], TrackAudioCache],
    defaults: dict[str, Any],
    prefetched: dict[tuple[Path, float, float], TrackAudioCache] | None = None,
) -> TrackAudioCache:
    if effect.is_handed_over(project):
        source_cache = recording_cache(effect.recording)
        at = (effect.track_id, effect.start, effect.end)
        return windowed_source_cache.carried_cache(project, *at, source_cache)
    if effect.mutes():
        source_cache = recording_cache(effect.recording)
        return _heard_cache(project, effect, heard_caches, source_cache, defaults)
    return windowed_source_cache.effect_source_cache(
        project,
        effect,
        window_bounds=window_bounds,
        source_caches=source_caches,
        full=recording_cache,
        prefetched=prefetched,
    )


def _pause_imperceptible_holds(
    effects: Sequence[CutAudioEffect],
    pauses: Mapping[str, HeldPause | CutRejected | None] | None,
    manual_ids: frozenset[str],
    pause_imperceptible_fn: Callable[[float, float], bool],
) -> list[CutScopeHold]:
    holds: list[CutScopeHold] = []
    for edit_id, pause in (pauses or {}).items():
        if edit_id in manual_ids or not isinstance(pause, HeldPause):
            continue
        removed = merge_intervals(
            (effect.timeline_start, effect.timeline_start + effect.end - effect.start)
            for effect in effects
            if edit_id in effect.contributors
            and effect.envelope is None
            and effect.start < effect.end
        )
        loss = sum(end - start for start, end in removed)
        if pause_imperceptible_fn(loss, pause.heard_pause):
            holds.append(CutScopeHold(edit_id, (), "pause_imperceptible"))
    return holds


def _build_acoustic_holds(
    pause_holds: Sequence[CutScopeHold],
    flags: Mapping[str, list[str]],
    joins: Mapping[str, str],
    pauses: Mapping[str, HeldPause | CutRejected | None] | None,
) -> list[CutScopeHold]:
    holds = [
        CutScopeHold(edit_id, (), "acoustic_edge", detail=",".join(dict.fromkeys(reasons)))
        for edit_id, reasons in flags.items()
        if reasons
    ]
    held_ids = {hold.edit_id for hold in holds}
    return [
        *pause_holds,
        *holds,
        *(
            CutScopeHold(
                edit_id,
                (),
                "pause_join" if (pauses or {}).get(edit_id) is not None else "acoustic_edge",
                detail=detail,
            )
            for edit_id, detail in joins.items()
            if edit_id not in held_ids
        ),
    ]


def _maybe_score_effect_join(
    project: EpisodeProject,
    effect: CutAudioEffect,
    ids: frozenset[str],
    cache: TrackAudioCache,
    state: _JoinGateState,
) -> None:
    if not (
        state.enabled
        and effect.envelope is None
        and any((state.pauses or {}).get(edit_id) is not None for edit_id in ids)
        and effect.start < effect.end
        and effect.join is CutJoin.SPLICE
    ):
        return
    quality_ids = _matching_join_quality_ids(effect, ids, state.subjects, state.joins)
    if not quality_ids:
        return
    state.scored.update(quality_ids)
    _score_effect_join_continuity(project, effect, quality_ids, cache, state)


def run_complete_effect_acoustics(
    project: EpisodeProject,
    effects: Sequence[CutAudioEffect],
    *,
    defaults: dict[str, Any],
    hooks: AcousticsHooks,
    manual_ids: frozenset[str] = frozenset(),
    pauses: Mapping[str, HeldPause | CutRejected | None] | None = None,
    join: CutJoin | None = None,
    unavailable: Mapping[str, UnavailableAudioFinding] | None = None,
    measured: MeasuredSources | None = None,
) -> list[CutScopeHold]:
    """Compute acoustic holds for ``effects`` on ``project``."""
    pause_holds = [
        CutScopeHold(
            edit_id,
            tuple(lane.track_id for lane in pause.unavailable_lanes),
            "pause_air",
            pause.unavailable_lanes,
            pause.skip,
        )
        for edit_id, pause in (pauses or {}).items()
        if edit_id not in manual_ids and isinstance(pause, CutRejected)
    ]
    paused = {hold.edit_id for hold in pause_holds}
    heard_caches: dict[str, TrackAudioCache] = {}
    source_caches: dict[Path, TrackAudioCache] = {}

    def recording_cache(recording: Path) -> TrackAudioCache:
        return windowed_source_cache.cached_recording(
            project, recording, source_caches, hooks.recording_cache
        )

    join_gate = bool(defaults.get("tighten", {}).get("join_continuity_gate", False))
    join_state = _JoinGateState(
        enabled=join_gate,
        pauses=pauses,
        subjects=(
            _collect_join_subjects(project, effects, pauses, manual_ids, paused)
            if join_gate
            else {}
        ),
        scored=set(),
        joins={},
        recording_cache=recording_cache,
        defaults=defaults,
        assess_proposed_cut=hooks.assess_proposed_cut,
    )
    unavailable = unavailable or {}
    unavailable_ids = frozenset(unavailable) - manual_ids - paused
    if unavailable_ids:
        verdict_cache.mark_unstable()
    flags: dict[str, list[str]] = {edit_id: [unavailable[edit_id]] for edit_id in unavailable_ids}
    excluded_ids = manual_ids | paused
    window_bounds = windowed_source_cache.effect_window_bounds(
        effects,
        excluded_ids=excluded_ids,
        join_gate=bool(join_state.subjects),
    )
    prefetched = windowed_source_cache.prefetch_effect_windows(
        project,
        effects,
        excluded_ids=excluded_ids,
        window_bounds=window_bounds,
        source_caches=source_caches,
    )
    for effect in effects:
        ids = effect.contributors - excluded_ids
        if not ids:
            continue
        effect_join = (
            CutJoin.PADDED
            if any((pauses or {}).get(edit_id) is not None for edit_id in ids)
            else join or effect.join
        )
        try:
            cache = _select_effect_cache(
                project,
                effect,
                window_bounds=window_bounds,
                source_caches=source_caches,
                heard_caches=heard_caches,
                recording_cache=recording_cache,
                defaults=defaults,
                prefetched=prefetched,
            )
            held, cache = windowed_source_cache.assess_effect_with_fallback(
                project,
                effect,
                ids,
                cache=cache,
                effect_join=effect_join,
                defaults=defaults,
                share=None if effect.mutes() else measured,
                fallback_cache=recording_cache,
                ends_in_valley=hooks.ends_in_valley,
                assess=hooks.assess_held_source,
            )
        except (OSError, ValueError, SubprocessError):
            verdict_cache.mark_unstable()
            for edit_id in ids:
                flags.setdefault(edit_id, []).append("audio_unavailable")
            continue
        for edit_id in ids:
            flags.setdefault(edit_id, []).extend(held.flags)
        _maybe_score_effect_join(project, effect, ids, cache, join_state)
    unscored = join_state.subjects.keys() - join_state.scored - join_state.joins.keys()
    if unscored:
        verdict_cache.mark_unstable()
    join_state.joins.update((edit_id, "audio_unavailable") for edit_id in unscored)
    pause_holds.extend(
        _pause_imperceptible_holds(effects, pauses, manual_ids, hooks.pause_imperceptible)
    )
    return _build_acoustic_holds(pause_holds, flags, join_state.joins, pauses)

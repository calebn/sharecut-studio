"""Peer sound and word measurements for cut policy.

``cut_safety`` owns cut scope and ripple disposition. These measurements share
current playback evidence without deciding whether a caller may apply a cut.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass

import numpy as np

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits import windowed_source_cache
from podcast_mcp.edits.audio_cache import track_level_profile
from podcast_mcp.edits.join_speech import JoinSpeechConfig
from podcast_mcp.edits.speech_energy_frames import (
    _BlockJudgeContext,
    _chained,
    _decision_blocks,
    _frame_coverage_mask,
    _judge_peer_block,
    _PeerFrames,
    _PeerSpan,
    _pitchless_independent_runs,
    _RemovedCells,
    _validate_peer_query_spans,
    _without_bleed_tails,
)
from podcast_mcp.edits.speech_energy_frames import _removal_cells as _frames_removal_cells
from podcast_mcp.edits.speech_energy_policy import CONFLICT_ACTIONS as CONFLICT_ACTIONS
from podcast_mcp.edits.speech_energy_policy import ConflictAction as ConflictAction
from podcast_mcp.edits.speech_energy_policy import PeerSpeechBlocked as PeerSpeechBlocked
from podcast_mcp.edits.speech_energy_policy import PeerSpeechLevels as PeerSpeechLevels
from podcast_mcp.edits.speech_energy_policy import (
    SpeechEnergyGuardResult as SpeechEnergyGuardResult,
)
from podcast_mcp.edits.speech_energy_policy import (
    _guard_cfg,
    _speech_words_with_reader,
    _word_voice_sounds_with_reader,
)
from podcast_mcp.edits.speech_energy_policy import guard_min_overlap_sec as guard_min_overlap_sec
from podcast_mcp.edits.speech_energy_policy import (
    speech_energy_guard_enabled as speech_energy_guard_enabled,
)
from podcast_mcp.edits.speech_energy_policy import (
    speech_energy_on_conflict as speech_energy_on_conflict,
)
from podcast_mcp.edits.speech_energy_policy import (
    validate_speech_energy_on_conflict as validate_speech_energy_on_conflict,
)
from podcast_mcp.engines.audio_audit import (
    measure_timeline_rms_db,
    timeline_frame_levels_db,
    timeline_window_samples,
)
from podcast_mcp.engines.clips_ops import clip_clear_of_range, clips_for_track
from podcast_mcp.engines.lane_window import (
    carried_spans,
    lane_coverage_spans,
    read_samples,
)
from podcast_mcp.engines.level_profile import LEVEL_FRAME_SEC, LevelProfile
from podcast_mcp.engines.pcm_cache import TrackRmsCacheSet
from podcast_mcp.models import CutSpeechWord, EpisodeProject
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB, frame_rms_db
from podcast_mcp.util.intervals import merge_intervals
from podcast_mcp.util.process import CalledProcessError
from podcast_mcp.util.tracks import dialogue_track_ids

log = logging.getLogger(__name__)


def _removal_cells(
    project: EpisodeProject,
    peer_track_id: str,
    start: float,
    end: float,
    caches: TrackRmsCacheSet | None,
    *,
    removal_span: tuple[float, float] | None,
    defaults: EffectiveConfig,
) -> _RemovedCells:
    return _frames_removal_cells(
        project,
        peer_track_id,
        start,
        end,
        caches,
        removal_span=removal_span,
        defaults=defaults,
        clip_clear_of_range_fn=clip_clear_of_range,
    )


def _owned_peer_frames(
    project: EpisodeProject,
    peer_track_id: str,
    start: float,
    end: float,
    *,
    owner_track_ids: Collection[str],
    dominance_db: float,
    caches: TrackRmsCacheSet | None,
    half_open: bool = False,
    defaults: EffectiveConfig,
) -> _PeerFrames | None:
    if half_open:
        start, end = (float(np.nextafter(point, np.inf)) for point in (start, end))
    else:
        end = float(np.nextafter(end, np.inf))
    levels = timeline_frame_levels_db(
        project,
        peer_track_id,
        start,
        end,
        frame_sec=LEVEL_FRAME_SEC,
        hop_sec=LEVEL_FRAME_SEC,
        caches=caches,
        defaults=defaults,
    )
    if levels is None:
        return None
    peer = project.track_by_id(peer_track_id)
    gain = peer.gain_db if peer else 0.0
    own = levels > DIGITAL_SILENCE_DB + gain
    refs = _voice_refs(project, [peer_track_id, *owner_track_ids], caches)
    peer_voice = gain + refs[peer_track_id]
    dominated = np.zeros(levels.size, dtype=bool)
    for tid in owner_track_ids:
        owner = timeline_frame_levels_db(
            project,
            tid,
            start,
            end,
            frame_sec=LEVEL_FRAME_SEC,
            hop_sec=LEVEL_FRAME_SEC,
            caches=caches,
            defaults=defaults,
        )
        if owner is None:
            continue
        track = project.track_by_id(tid)
        owner_gain = track.gain_db if track else 0.0
        owner_voice = owner_gain + refs[tid]
        size = min(levels.size, owner.size)
        # Which mic is louder is read on the recordings against each one's own voice, with no
        # balance gain: a gain is a listening choice (#1549).
        owner_louder = (owner[:size] > DIGITAL_SILENCE_DB + owner_gain) & (
            (owner[:size] - owner_voice) - (levels[:size] - peer_voice) >= dominance_db
        )
        dominated[:size] |= owner_louder
        own[:size] &= ~owner_louder
    own = _without_bleed_tails(levels, own, dominated)
    return _PeerFrames(
        levels,
        own,
        lambda: _pitchless_independent_runs(
            project,
            peer_track_id,
            start,
            end,
            own,
            caches,
            defaults=defaults,
            window_samples_fn=timeline_window_samples,
        ),
    )


@dataclass(frozen=True, slots=True)
class _PeerSpanReader:
    """Reads owned peer frames and lane coverage masks across sibling spans."""

    project: EpisodeProject
    peer_track_id: str
    owner_track_ids: Collection[str]
    dominance_db: float
    caches: TrackRmsCacheSet | None
    coverage: list[tuple[float, float]]
    defaults: EffectiveConfig

    def read(
        self,
        lo: float,
        hi: float,
        *,
        sealed: bool = False,
        source: TrackRmsCacheSet | None = None,
    ) -> _PeerSpan | None:
        if hi - lo < LEVEL_FRAME_SEC - 1e-9:
            return None
        active_source = self.caches if source is None else source
        evidence = _owned_peer_frames(
            self.project,
            self.peer_track_id,
            lo,
            hi,
            owner_track_ids=self.owner_track_ids,
            dominance_db=self.dominance_db,
            caches=active_source,
            half_open=sealed,
            defaults=self.defaults,
        )
        if evidence is None:
            return None
        levels, own, pitchless = evidence
        cache = active_source.get(self.peer_track_id) if active_source else None
        reference = _frame_coverage_mask(self.coverage, lo, levels.size, cache, sealed=sealed)
        if lo + levels.size * LEVEL_FRAME_SEC < hi - 1e-9:
            tail = _owned_peer_frames(
                self.project,
                self.peer_track_id,
                hi - LEVEL_FRAME_SEC,
                hi,
                owner_track_ids=self.owner_track_ids,
                dominance_db=self.dominance_db,
                caches=active_source,
                half_open=sealed,
                defaults=self.defaults,
            )
            if tail is None:
                return None
            levels = np.concatenate((levels, tail.levels))
            own = np.concatenate((own, tail.own))
            tail_mask = _frame_coverage_mask(
                self.coverage, hi - LEVEL_FRAME_SEC, tail.levels.size, cache, sealed=sealed
            )
            reference = np.concatenate((reference, tail_mask))
            pitchless = _chained(pitchless, tail.pitchless)
        return _PeerSpan(levels, own, reference, pitchless)


def _resolved_removal_source(
    project: EpisodeProject,
    peer_track_id: str,
    start: float,
    end: float,
    caches: TrackRmsCacheSet | None,
    *,
    admissible_span: tuple[float, float] | None,
    removal_span: tuple[float, float] | None,
    defaults: EffectiveConfig,
) -> tuple[list[tuple[float, float]], TrackRmsCacheSet | None, bool]:
    if admissible_span is None:
        return [(start, end)], caches, False
    removed = _removal_cells(
        project, peer_track_id, start, end, caches, removal_span=removal_span, defaults=defaults
    )
    decision_spans = removed.spans(removed.sole)
    if not removed.shared:
        return decision_spans, caches, False
    try:
        source = removed.removed_audio(
            project,
            peer_track_id,
            caches,
            read_samples_fn=read_samples,
            profile_fn=_peer_profile,
        )
        return merge_intervals([*decision_spans, *removed.spans(removed.shared)]), source, False
    except (OSError, ValueError):
        return decision_spans, caches, True


def _audible_floor_db(
    project: EpisodeProject, peer_track_id: str, caches: TrackRmsCacheSet | None, gain: float
) -> float:
    # Under the track's own voice floor a frame holds no voice, whatever its room is (#1549): a
    # peer whose room tone sits 40 dB under its speech never "speaks" in it.
    # A track with no recording, no live audio or no contrast has no voice level to read it against.
    track = project.track_by_id(peer_track_id)
    cache = caches.get(peer_track_id) if caches else None
    if track is None or (track.media is None and cache is None):
        return -math.inf
    try:
        audible = _peer_profile(project, peer_track_id, caches).audibility_floor_db + gain
    except (OSError, CodedValueError, CalledProcessError):
        return -math.inf
    return audible if math.isfinite(audible) else -math.inf


def _peer_speaks_near_span(
    project: EpisodeProject,
    peer_track_id: str,
    span: tuple[float, float],
    *,
    owner_track_ids: Collection[str],
    dominance_db: float,
    caches: TrackRmsCacheSet | None,
    admissible_span: tuple[float, float] | None = None,
    removal_span: tuple[float, float] | None = None,
    defaults: EffectiveConfig,
) -> bool | None:
    config = JoinSpeechConfig()
    start, end = (
        admissible_span
        if admissible_span is not None
        else (max(0.0, span[0] - config.pad_sec), span[1] + config.pad_sec)
    )
    if admissible_span is None and start > 0.0:
        start = float(np.nextafter(start, np.inf))
    track = project.track_by_id(peer_track_id)
    gain = track.gain_db if track else 0.0
    extent = max(
        (clip.timeline_end for clip in clips_for_track(project, peer_track_id)),
        default=track.media.duration_sec if track and track.media else None,
    )
    if extent is not None:
        end = min(end, extent)
    coverage = lane_coverage_spans(project, track) if track else []
    reader = _PeerSpanReader(
        project=project,
        peer_track_id=peer_track_id,
        owner_track_ids=owner_track_ids,
        dominance_db=dominance_db,
        caches=caches,
        coverage=coverage,
        defaults=defaults,
    )
    before = reader.read(max(0.0, start - 5.0), start)
    after = reader.read(end, min(end + 5.0, extent) if extent is not None else end + 5.0)
    decision_spans, source, unavailable = _resolved_removal_source(
        project,
        peer_track_id,
        start,
        end,
        caches,
        admissible_span=admissible_span,
        removal_span=removal_span,
        defaults=defaults,
    )
    audible = _audible_floor_db(project, peer_track_id, caches, gain)
    judge_ctx = _BlockJudgeContext(
        before=before, after=after, start=start, end=end, gain=gain, config=config, audible=audible
    )
    for block_start, block_end in _decision_blocks(decision_spans, admissible_span=admissible_span):
        evidence = reader.read(
            block_start, block_end, sealed=admissible_span is not None, source=source
        )
        if evidence is None:
            unavailable = True
            continue
        verdict = _judge_peer_block(judge_ctx, evidence, block_start, block_end)
        if verdict == "speak":
            return True
        if verdict == "unavailable":
            unavailable = True
    return None if unavailable else False


# A track whose voice level sits this far under the session's loudest voice carries residue,
# not a microphone. Relative, so the guard decides the same at any recording level (#1549).
_RESIDUE_UNDER_LOUDEST_DB = 40.0
# Contrast dialogue mics may sit just under the residue band after per-track level change;
# keep ``path_reference_db`` through this extra headroom so tighten proposals stay fixed (#1529).
_CONTRAST_MIC_RESIDUE_HEADROOM_DB = 12.0


def _gain_db(project: EpisodeProject, track_id: str) -> float:
    track = project.track_by_id(track_id)
    return track.gain_db if track else 0.0


def _peer_profile(
    project: EpisodeProject, track_id: str, caches: TrackRmsCacheSet | None
) -> LevelProfile:
    return windowed_source_cache.peer_level_profile(
        project, track_id, caches, fallback=track_level_profile
    )


def _track_voice_db(
    project: EpisodeProject, track_id: str, caches: TrackRmsCacheSet | None
) -> float | None:
    """``track_id``'s ``path_reference_db``, or ``None`` where it has no recording to read."""
    track = project.track_by_id(track_id)
    if track is None:
        return None
    cache = caches.get(track_id) if caches else None
    if track.media is None:
        return cache.profile.path_reference_db if cache is not None else None
    try:
        return _peer_profile(project, track_id, caches).path_reference_db
    except (OSError, CodedValueError, CalledProcessError):
        return None


def _voice_refs(
    project: EpisodeProject, track_ids: Iterable[str], caches: TrackRmsCacheSet | None
) -> dict[str, float]:
    """The offset (dB) that puts each track's own speaker at 0 on the common voice scale.

    A call recording can carry another speaker hotter than that speaker's own mic, so levels
    cannot be compared across mics as recorded; each track is read against its own voice
    (``LevelProfile.path_reference_db``), whenever the compared tracks all have a recording of
    their own to read. Otherwise (a track with no media reads its clips' sources, which have
    no voice level of their own; an unreadable file), all are read as recorded: a scale on one
    side of a comparison only is not a scale (#1495, #1549). A track with no contrast whose
    voice sits ``_RESIDUE_UNDER_LOUDEST_DB`` under the session's loudest carries residue, not a
    mic, and is read as recorded: its own residue level would make it out-sound all. A contrast dialogue mic within that band plus
    ``_CONTRAST_MIC_RESIDUE_HEADROOM_DB`` keeps ``path_reference_db`` so tightening does not
    move when one track alone is scaled (#1529).
    """
    tracks = list(dict.fromkeys(track_ids))
    references = {tid: _track_voice_db(project, tid, caches) for tid in tracks}
    if any(reference is None for reference in references.values()):
        return dict.fromkeys(tracks, 0.0)
    loudest = max(
        (
            v
            for t in project.timeline.tracks
            if (v := _track_voice_db(project, t.id, caches)) is not None
        ),
        default=0.0,
    )
    profiles = {tid: _peer_profile(project, tid, caches) for tid in tracks}

    def reference_db(track_id: str, reference: float) -> float:
        profile = profiles[track_id]
        if reference > loudest - _RESIDUE_UNDER_LOUDEST_DB:
            return reference
        if profile.has_contrast and reference > loudest - (
            _RESIDUE_UNDER_LOUDEST_DB + _CONTRAST_MIC_RESIDUE_HEADROOM_DB
        ):
            return reference
        return 0.0

    return {
        tid: reference_db(tid, reference)
        for tid, reference in references.items()
        if reference is not None
    }


def _voice_reach_db(
    project: EpisodeProject, track_id: str, caches: TrackRmsCacheSet | None
) -> float:
    """The level the mean of a stretch must reach to hold ``track_id``'s voice, in recorded dB."""
    track = project.track_by_id(track_id)
    if track and track.media is None and not (caches and caches.get(track_id)):
        return -math.inf  # an inserted segment has no recording of its own to read
    return _peer_profile(project, track_id, caches).voice_reach_db + _gain_db(project, track_id)


# The window a short word is read in where the frame evidence is missing: inside the 40-100 ms
# a syllable fills, so a word is not diluted by the seconds of silence around it.
_FALLBACK_WINDOW_SEC = 0.1


def _loudest_window_db(
    project: EpisodeProject,
    track_id: str,
    span: tuple[float, float],
    mean_db: float,
    caches: TrackRmsCacheSet | None,
    *,
    defaults: EffectiveConfig,
) -> float:
    """The loudest 100 ms window of ``span`` on ``track_id`` (recorded dB, balance gain included), at least ``mean_db``.

    A span's mean is diluted by its silence: a peer word 15 dB under its voice, inside a 3 s
    span, reads under the voice's reach. The loudest window is what a listener hears (#1419).
    ``mean_db`` where the span cannot be read in windows.
    """
    read = timeline_window_samples(project, track_id, *span, caches=caches, defaults=defaults)
    if read is None:
        return mean_db
    samples, rate = read
    frame = max(1, round(rate * _FALLBACK_WINDOW_SEC))
    levels = frame_rms_db(samples, frame, max(1, frame // 2), floor_db=DIGITAL_SILENCE_DB)
    if not levels.size:
        return mean_db
    return max(mean_db, float(levels.max()) + _gain_db(project, track_id))


def _peer_voice_in_level(
    project: EpisodeProject, peer_track_id: str, level_db: float, caches: TrackRmsCacheSet | None
) -> bool | None:
    """Whether a peer's ``level_db`` (recorded dB over a span) holds its voice.

    Where no frame-by-frame calibration can be made, the level is held to the one the peer's
    voice reaches (:attr:`~podcast_mcp.engines.level_profile.LevelProfile.voice_reach_db`):
    a peer with no live audio never speaks. A peer whose loudest frames show no contrast with
    its room has no voice level of its own to read, so it is held to the voice level of the
    session's other tracks (the median of theirs), at any recording level. A lane with no
    recording to read has none to give. ``None`` when the session has no track to read.
    """
    reach = _voice_reach_db(project, peer_track_id, caches)
    if reach == -math.inf:
        session = []
        for tid in dialogue_track_ids(project):
            try:
                other = _voice_reach_db(project, tid, caches)
            except (OSError, CodedValueError, CalledProcessError):
                continue
            if math.isfinite(other):
                session.append(other)
        if not session:
            return None
        reach = float(np.median(session))
    return level_db >= reach


def _span_owner_max_rms(
    project: EpisodeProject,
    checked: Sequence[tuple[float, float]],
    owner_track_ids: Collection[str],
    caches: TrackRmsCacheSet | None,
    defaults: EffectiveConfig,
) -> float | None:
    span_owner_rms = [
        max(
            (
                r
                for r in (
                    measure_timeline_rms_db(
                        project,
                        tid,
                        s,
                        e,
                        caches=caches,
                        floor_db=DIGITAL_SILENCE_DB,
                        defaults=defaults,
                    )
                    for tid in owner_track_ids
                )
                if r is not None
            ),
            default=None,
        )
        for s, e in checked
    ]
    return max((r for r in span_owner_rms if r is not None), default=None)


def _owner_relative_levels(
    project: EpisodeProject,
    checked: Sequence[tuple[float, float]],
    owner_track_ids: Collection[str],
    refs: dict[str, float],
    caches: TrackRmsCacheSet | None,
    *,
    windowed: bool,
    defaults: EffectiveConfig,
) -> list[float | None]:
    # Which mic is louder is read on the recordings against each one's own voice, without
    # the balance gains (#1549). A peer with a voice of its own is read in the loudest window
    # of the span, so the owner is too: the two levels are of the same kind (#1419).
    return [
        max(
            (
                (
                    _loudest_window_db(project, owner, (s, e), r, caches, defaults=defaults)
                    if windowed
                    else r
                )
                - _gain_db(project, owner)
                - refs[owner]
                for owner in owner_track_ids
                if (
                    r := measure_timeline_rms_db(
                        project,
                        owner,
                        s,
                        e,
                        caches=caches,
                        floor_db=DIGITAL_SILENCE_DB,
                        defaults=defaults,
                    )
                )
                is not None
            ),
            default=None,
        )
        for s, e in checked
    ]


@dataclass(frozen=True, slots=True)
class _PeerMeasureContext:
    """Shared session context across peer tracks in :func:`measure_peer_speech`."""

    project: EpisodeProject
    checked: list[tuple[float, float]]
    owner_track_ids: Collection[str]
    dominance: float
    min_overlap: float
    caches: TrackRmsCacheSet | None
    defaults: EffectiveConfig
    admissible_spans: Sequence[tuple[float, float]] | None
    removal_spans: Sequence[tuple[float, float]] | None


def _fallback_peer_speaks(
    ctx: _PeerMeasureContext,
    tid: str,
    tl_span: tuple[float, float],
    rms: float,
    peer_voice: float,
    span_owner: float | None,
    *,
    own_voice: bool,
) -> bool:
    heard = (
        _loudest_window_db(ctx.project, tid, tl_span, rms, ctx.caches, defaults=ctx.defaults)
        if own_voice
        else rms
    )
    voiced = _peer_voice_in_level(ctx.project, tid, heard, ctx.caches)
    raw = heard - peer_voice
    if voiced is None:
        return span_owner is None or raw - span_owner >= ctx.dominance
    return voiced and (span_owner is None or span_owner - raw < ctx.dominance)


def _measure_single_peer_track(
    ctx: _PeerMeasureContext,
    tid: str,
) -> tuple[bool, float | None, list[tuple[float, float]]]:
    speaks = False
    peer_max_rms: float | None = None
    tid_unread: list[tuple[float, float]] = []
    refs = _voice_refs(ctx.project, [tid, *ctx.owner_track_ids], ctx.caches)
    peer_voice = _gain_db(ctx.project, tid) + refs[tid]
    span_owner_mean: list[float | None] | None = None
    span_owner_loudest: list[float | None] | None = None
    for index, (tl_start, tl_end) in carried_spans(ctx.project, tid, ctx.checked, ctx.min_overlap):
        rms = measure_timeline_rms_db(
            ctx.project,
            tid,
            tl_start,
            tl_end,
            caches=ctx.caches,
            floor_db=DIGITAL_SILENCE_DB,
            defaults=ctx.defaults,
        )
        if rms is None:
            tid_unread.append((tl_start, tl_end))
            continue
        if peer_max_rms is None or rms > peer_max_rms:
            peer_max_rms = rms
        removal_span = (
            next(
                (c for c in ctx.removal_spans if c[0] <= tl_start and tl_end <= c[1]),
                None,
            )
            if ctx.removal_spans is not None
            else None
        )
        calibrated = _peer_speaks_near_span(
            ctx.project,
            tid,
            (tl_start, tl_end),
            owner_track_ids=ctx.owner_track_ids,
            dominance_db=ctx.dominance,
            caches=ctx.caches,
            admissible_span=(tl_start, tl_end) if ctx.admissible_spans is not None else None,
            removal_span=removal_span,
            defaults=ctx.defaults,
        )
        if calibrated is None:
            own_voice = math.isfinite(_voice_reach_db(ctx.project, tid, ctx.caches))
            if own_voice:
                if span_owner_loudest is None:
                    span_owner_loudest = _owner_relative_levels(
                        ctx.project,
                        ctx.checked,
                        ctx.owner_track_ids,
                        refs,
                        ctx.caches,
                        windowed=True,
                        defaults=ctx.defaults,
                    )
                span_owner = span_owner_loudest[index]
            else:
                if span_owner_mean is None:
                    span_owner_mean = _owner_relative_levels(
                        ctx.project,
                        ctx.checked,
                        ctx.owner_track_ids,
                        refs,
                        ctx.caches,
                        windowed=False,
                        defaults=ctx.defaults,
                    )
                span_owner = span_owner_mean[index]
            calibrated = _fallback_peer_speaks(
                ctx, tid, (tl_start, tl_end), rms, peer_voice, span_owner, own_voice=own_voice
            )
        speaks |= calibrated
    return speaks, peer_max_rms, tid_unread


def measure_peer_speech(
    project: EpisodeProject,
    timeline_spans: Sequence[tuple[float, float]],
    *,
    owner_track_ids: Collection[str],
    peer_track_ids: Iterable[str],
    defaults: EffectiveConfig,
    caches: TrackRmsCacheSet | None = None,
    _admissible_spans: Sequence[tuple[float, float]] | None = None,
    _removal_spans: Sequence[tuple[float, float]] | None = None,
) -> PeerSpeechLevels | None:
    _validate_peer_query_spans(timeline_spans, _admissible_spans, _removal_spans)
    cfg = _guard_cfg(defaults)
    dominance = float(cfg.get("dominance_db", 3.0))
    min_overlap = float(cfg.get("min_overlap_sec", 0.03))
    checked = [(s, e) for s, e in timeline_spans if e - s >= min_overlap]
    if not checked:
        return None
    owner_rms = _span_owner_max_rms(project, checked, owner_track_ids, caches, defaults)
    ctx = _PeerMeasureContext(
        project=project,
        checked=checked,
        owner_track_ids=owner_track_ids,
        dominance=dominance,
        min_overlap=min_overlap,
        caches=caches,
        defaults=defaults,
        admissible_spans=_admissible_spans,
        removal_spans=_removal_spans,
    )
    peer_rms: dict[str, float] = {}
    speaking: list[str] = []
    unread: dict[str, list[tuple[float, float]]] = {}
    for tid in peer_track_ids:
        if tid in owner_track_ids:
            continue
        speaks, peer_max_rms, tid_unread = _measure_single_peer_track(ctx, tid)
        if peer_max_rms is not None:
            peer_rms[tid] = peer_max_rms
        if tid_unread:
            unread[tid] = tid_unread
        if speaks:
            speaking.append(tid)
    return PeerSpeechLevels(
        owner_rms_db=owner_rms,
        peer_rms_db=peer_rms,
        speaking=tuple(speaking),
        unread=unread,
    )


def word_voice_sounds_in(
    project: EpisodeProject,
    track_id: str,
    word_spans: Sequence[tuple[float, float]],
    cut_spans: Sequence[tuple[float, float]],
    *,
    caches: TrackRmsCacheSet | None = None,
    defaults: EffectiveConfig,
) -> bool:
    """Whether a word's own voice on ``track_id`` sounds inside its cut spans."""
    return _word_voice_sounds_with_reader(
        project,
        track_id,
        word_spans,
        cut_spans,
        caches=caches,
        defaults=defaults,
        frame_levels_fn=timeline_frame_levels_db,
    )


def speech_words_in(
    project: EpisodeProject,
    track_id: str,
    parts: Sequence[tuple[float, float]],
    min_overlap: float,
    *,
    voiced: bool,
    caches: TrackRmsCacheSet | None = None,
    defaults: EffectiveConfig,
) -> list[CutSpeechWord]:
    """``track_id``'s unsuppressed, unignored words overlapping timeline ``parts``."""
    return _speech_words_with_reader(
        project,
        track_id,
        parts,
        min_overlap,
        voiced=voiced,
        caches=caches,
        defaults=defaults,
        frame_levels_fn=timeline_frame_levels_db,
    )

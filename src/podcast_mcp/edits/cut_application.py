from __future__ import annotations

import copy
import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, replace
from typing import Any, NamedTuple, TypeVar, cast

from pydantic import BaseModel

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits import (
    cut_effects,
    cut_placement,
    cut_policy,
    cut_safety,
    pad_binding,
    suggested_actions,
    verdict_cache,
)
from podcast_mcp.edits import pending_ops as _pending_ops
from podcast_mcp.edits.audio_cache import TrackAudioCache
from podcast_mcp.edits.audio_check_override import is_human_intent
from podcast_mcp.edits.cut_placement import CutScopeHold, pending_pad_source_spans
from podcast_mcp.edits.cut_proof import (
    BatchBase,
    CarriedTimelineRms,
    RebuiltTimelineRms,
    TimelineRms,
    shared_source_audio_caches,
    shared_timeline_rms_caches,
)
from podcast_mcp.edits.cut_quality import recommend_cut_fade_ms, recommend_post_pad_fade_in_ms
from podcast_mcp.edits.cut_speech import (
    CutSpeechConfirmation,
    SourceExtent,
    UnconfirmedCutSpeech,
    assess_cut_speech,
    confirmation_for,
    cut_speech_params,
    merge_cut_speech,
)
from podcast_mcp.edits.decisions import (
    AskedEdits,
    HeldEdit,
    _near,
    _near_on_timeline,
    _source_extents,
    edit_timeline_range,
    pre_pad_fade_out_ms,
    reject_edits,
    unplayed_pending_ids,
)
from podcast_mcp.edits.edit_log import RANGE_MUTE_SOURCE_SPANS, archive_decision
from podcast_mcp.edits.filler_pacing import filler_pad_mode, pause_trim_is_imperceptible
from podcast_mcp.edits.join_modes import automatic_fade_ms, cap_fade_ms
from podcast_mcp.edits.reinsert import PadEdges, edge_fade, pad_record
from podcast_mcp.edits.ripple import RippleRemoval, TrackExtent, TrimPlan, ripple_track_ids
from podcast_mcp.edits.session_air import SessionAir
from podcast_mcp.edits.source_removals import (
    STALE_REASON,
    ScopeChangedAtApproval,
    cut_label,
    long_fades,
    speakers_by_track,
)
from podcast_mcp.edits.split_restorer import archive_split_decision
from podcast_mcp.edits.suggested_actions import SuggestedActionsResult, record_sound_action
from podcast_mcp.edits.tighten_reasons import (
    FILLER_REASON_PREFIX,
    PAUSE_REASON_PREFIX,
    is_pause_reason,
)
from podcast_mcp.edits.timeline_ops import (
    LaneSample,
    RippledSpan,
    _write_punch_delete,
    _write_punch_delete_clips,
    _write_punch_delete_range,
    _write_ripple_delete,
    _write_ripple_delete_clips,
    _write_trim_clip_edge,
    insert_bound_room_tone_pad,
    insert_gap,
    mute_room_tone_fill,
    plan_ripple_delete,
    room_tone_pad,
    split_clips_at,
)
from podcast_mcp.engines.clips_ops import (
    SPLICE_SOURCE_EPS_SEC,
    abutting_pairs,
    clip_split_origin,
    clips_for_track,
    punch_timeline_range_from_clips,
    set_track_clips,
    shell_copy_clip,
)
from podcast_mcp.engines.ffmpeg import LateMpegAudioError
from podcast_mcp.engines.mute_regions import add_source_mute, range_mute_regions, spans_touch
from podcast_mcp.engines.off_speaker_regions import (
    MuteOwnership,
    add_off_speaker_mute,
    off_speaker_source_regions,
)
from podcast_mcp.engines.pcm_cache import TrackRmsCacheSet
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.engines.track_media import full_span_clip
from podcast_mcp.engines.transcript_sync import rebuild_combined
from podcast_mcp.engines.windowed_rms import WindowMiss
from podcast_mcp.models import (
    MUTE_FADE_MS,
    BoundPadLane,
    Clip,
    ClipJoinMode,
    ClipMuteRegion,
    ClipOffSpeakerMuteRegion,
    CutIntent,
    CutSpeech,
    EditDecision,
    EditDecisionType,
    EditMode,
    EpisodeProject,
    SourceRecording,
    SplitClipPair,
    UnmuteSource,
    UnmuteSpan,
)
from podcast_mcp.models.episode import (
    EditorialSection,
    ExactRangeTarget,
    ProjectMeta,
    RangeInterval,
    ReviewSection,
    TimelineSection,
    TranscriptsSection,
)
from podcast_mcp.project import merge as project_merge
from podcast_mcp.util.batch_scope import batch_scope, frozen_state, unscoped
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.intervals import subtract_intervals
from podcast_mcp.util.process import SubprocessError
from podcast_mcp.util.timebase import SourceSec, TimelineSec
from podcast_mcp.util.tracks import dialogue_track_ids

_PAD_EDGE_MATCH_SEC = 0.05
LOWER_GAIN_DB = -12.0
LOWER_FADE_MS = 20


def _completed_holds(
    before: EpisodeProject,
    candidate: EpisodeProject,
    ids: frozenset[str],
    *,
    defaults: dict[str, Any],
    manual_ids: frozenset[str] = frozenset(),
    pauses: Mapping[str, cut_safety.HeldPause | cut_placement.CutRejected | None] | None = None,
    contributors_by_clip: Mapping[str, frozenset[str]] | None = None,
    join: cut_policy.CutJoin | None = None,
    observation: cut_safety.SourceCutObservations | None = None,
    pads: Sequence[cut_effects.PadEffect] = (),
    peers: cut_safety.PeerObservations | None = None,
    owned: bool = True,
    exact_ranges: Mapping[str, ExactRangeTarget] | None = None,
    mode: cut_policy.CutMode | None = None,
    measured: cut_safety.MeasuredSources | None = None,
) -> list[cut_placement.CutScopeHold]:
    placement = [
        hold
        for edit_id in sorted(ids)
        if (
            hold := cut_safety.complete_effect_placement(
                before, candidate, edit_id, observation, pads, (exact_ranges or {}).get(edit_id)
            )
        )
        is not None
    ]
    if placement:
        placement = cut_safety.apply_safety_actions(
            before, placement, manual_ids=manual_ids, mode=mode
        )
        if placement:
            return placement
    if peers is not None:
        peer = cut_safety._peer_policy(
            peers, edit_id=next(iter(ids)), manual=ids <= manual_ids, owned=owned
        )
        edit = next((item for item in before.edit_decisions if item.id in ids), None)
        peer_mode = mode or (cut_policy.edit_time_behavior(edit) if edit is not None else "ripple")
        if isinstance(peer, CutSpeechConfirmation):
            policy = cut_policy.action_for_safety_observation("peer_speech", peer_mode)
            if policy.action == "review":
                raise UnconfirmedCutSpeech(peer)
        elif peer is not None:
            peer_holds = cut_safety.apply_safety_actions(
                before, [peer], manual_ids=manual_ids, mode=peer_mode
            )
            if peer_holds:
                return peer_holds
    if ids <= manual_ids:
        return []
    unavailable: dict[str, cut_safety.UnavailableAudioFinding] = {}
    try:
        effects = cut_effects.completed_audio_effects(
            before,
            candidate,
            ids,
            defaults=defaults,
            contributors_by_clip=contributors_by_clip,
            introduced_clips=frozenset(clip_id for pad in pads for clip_id in pad.clip_ids),
        )
    except cut_placement.DuplicateSourceOccurrence:
        return cut_safety.apply_safety_actions(
            before,
            [cut_placement.CutScopeHold(edit_id, (), "source_geometry") for edit_id in ids],
            manual_ids=manual_ids,
            mode=mode,
        )
    except LateMpegAudioError:
        verdict_cache.mark_unstable()
        effects = ()
        unavailable = dict.fromkeys(ids, "late_mpeg_audio")
    except (OSError, ValueError, SubprocessError):
        verdict_cache.mark_unstable()
        effects = ()
        unavailable = dict.fromkeys(ids, "audio_unavailable")
    return cut_safety.apply_safety_actions(
        before,
        cut_safety.complete_effect_acoustics(
            before,
            effects,
            defaults=defaults,
            manual_ids=manual_ids,
            pauses=pauses,
            join=join,
            unavailable=unavailable,
            measured=measured,
        ),
        manual_ids=manual_ids,
        mode=mode,
    )


def _checked_trim(
    project: EpisodeProject,
    plan: TrimPlan,
    *,
    application_intent: CutIntent,
    defaults: EffectiveConfig,
) -> tuple[EpisodeProject, dict[str, Any], list[CutScopeHold]]:
    """The project with ``plan`` applied, the change report, and what the audio checks hold."""
    candidate = _cut_copy(project)
    speech = assess_cut_speech(project, plan.removal, defaults=defaults) if plan.removal else None
    report = _write_trim_clip_edge(candidate, plan, cut_speech=speech, defaults=defaults)
    ids = frozenset({plan.clip_id})
    held = _completed_holds(
        project,
        candidate,
        ids,
        defaults=defaults,
        peers=cut_safety.PeerObservations(None, speech),
        owned=bool(plan.removal and plan.removal.selected),
        manual_ids=ids if is_human_intent(application_intent) else frozenset(),
        mode="ripple" if plan.mode is EditMode.RIPPLE else "mute",
    )
    if held:
        return candidate, report, held
    receipts = cut_effects.complete_effect_receipts(
        project, candidate, operation_ids=ids, trim=plan
    )
    return candidate, report, list(receipts)


@batch_scope()
def trim_holds(
    project: EpisodeProject,
    plan: TrimPlan,
    *,
    application_intent: CutIntent = CutIntent.PROGRAMMATIC,
    defaults: EffectiveConfig,
) -> list[CutScopeHold]:
    """What ``apply_trim`` would refuse ``plan`` for; the project is not changed."""
    return _checked_trim(project, plan, application_intent=application_intent, defaults=defaults)[2]


@batch_scope()
def apply_trim(
    project: EpisodeProject,
    plan: TrimPlan,
    *,
    application_intent: CutIntent,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    candidate, report, held = _checked_trim(
        project, plan, application_intent=application_intent, defaults=defaults
    )
    if held:
        raise ScopeChangedAtApproval.for_project(project, held, removal=plan.removal)
    project_merge.adopt_project_state(project, candidate)
    return report


@dataclass(frozen=True)
class TimelineCut:
    removal: RippleRemoval
    mode: EditMode
    clip_ids: tuple[str, ...] = ()


@batch_scope()
def apply_timeline_cut(
    project: EpisodeProject,
    request: TimelineCut,
    *,
    application_intent: CutIntent,
    params: dict[str, Any],
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    candidate = _cut_copy(project)
    speech = (
        assess_cut_speech(project, request.removal, defaults=defaults)
        if request.mode is EditMode.RIPPLE
        else None
    )
    if request.mode is EditMode.RIPPLE:
        report = (
            _write_ripple_delete_clips(
                candidate,
                list(request.clip_ids),
                request.removal,
                cut_speech=speech,
                defaults=defaults,
            )
            if request.clip_ids
            else _write_ripple_delete(
                candidate, request.removal, cut_speech=speech, params=params, defaults=defaults
            )
        )
    elif request.clip_ids:
        report = _write_punch_delete_clips(candidate, list(request.clip_ids), defaults=defaults)
    else:
        start, end = request.removal.spans[0]
        report = _write_punch_delete_range(
            candidate, start, end, list(request.removal.edited_track_ids), defaults=defaults
        )
    ids = frozenset({"timeline_cut"})
    held = _completed_holds(
        project,
        candidate,
        ids,
        defaults=defaults,
        peers=cut_safety.PeerObservations(None, speech),
        owned=bool(request.removal.selected),
        manual_ids=ids if is_human_intent(application_intent) else frozenset(),
        mode="ripple" if request.mode is EditMode.RIPPLE else "mute",
    )
    if held:
        raise ScopeChangedAtApproval.for_project(project, held, removal=request.removal)
    receipts = cut_effects.complete_effect_receipts(
        project, candidate, operation_ids=ids, removal=request.removal, clip_ids=request.clip_ids
    )
    if receipts:
        raise ScopeChangedAtApproval.for_project(project, receipts, removal=request.removal)
    project_merge.adopt_project_state(project, candidate)
    return report


def implicit_full_span_clips(project: EpisodeProject, track_ids: Iterable[str]) -> list[Clip]:
    """The whole-recording clip of each of ``track_ids`` that plays with no clip of its own."""
    implicit = []
    for tid in track_ids:
        track = project.track_by_id(tid)
        if (
            track
            and track.media
            and not track.timeline_empty
            and not any(c.track_id == tid for c in project.clips)
            and track.media.duration_sec is not None
            and math.isfinite(track.media.duration_sec)
            and track.media.duration_sec > 0
        ):
            implicit.append(full_span_clip(tid, track.media.duration_sec))
    return implicit


def _nearest_ripple_join_time(project: EpisodeProject, near_sec: float) -> float:
    best: float | None = None
    best_dist = float("inf")
    for tid in dialogue_track_ids(project):
        clips = clips_for_track(project, tid)
        for i in range(len(clips) - 1):
            left, right = clips[i], clips[i + 1]
            if abs(left.timeline_end - right.timeline_start) > 1e-3:
                continue
            dist = abs(left.timeline_end - near_sec)
            if dist < best_dist:
                best_dist = dist
                best = left.timeline_end
    return best if best is not None and best_dist < 0.1 else near_sec


def pad_start_for(
    project: EpisodeProject, edit: EditDecision, tl_start: float, *, exact_seam: bool = False
) -> float:
    """Where ``edit``'s pad opens: the cut's own seam, or the nearest ripple join to it."""
    if exact_seam or is_pause_reason(edit.reason):
        return tl_start
    return _nearest_ripple_join_time(project, tl_start)


def source_cut_placement(
    project: EpisodeProject, edit: EditDecision
) -> tuple[CutScopeHold | None, tuple[TimelineSec, TimelineSec]]:
    """The placement hold (if any) and the timeline span of a source remove; cheap."""
    placement = cut_placement.inspect_source_remove_placement(project, edit)
    if not isinstance(placement, CutScopeHold):
        return None, placement
    witness = edit.source_timeline_span
    spans = SessionTimeline(project).map_source_span(
        _pending_ops.require_track_id(edit), SourceSec(edit.start), SourceSec(edit.end)
    )
    span = (
        (TimelineSec(witness.start), TimelineSec(witness.end))
        if witness
        else spans[0]
        if spans
        else (TimelineSec(edit.start), TimelineSec(edit.end))
    )
    return placement, span


def lay_pad_for_binding(
    working: EpisodeProject,
    edit: EditDecision,
    promised: dict[str, list[tuple[float, float]]],
    *,
    defaults: EffectiveConfig,
) -> dict[str, BoundPadLane]:
    """Ripple ``edit`` out of ``working`` and open its pad; the lanes of the pick made."""
    placement, span = source_cut_placement(working, edit)
    gap = edit.replace_gap_sec
    if placement is not None or gap is None:
        return {}
    removal = RippleRemoval.of(
        [TrackExtent(_pending_ops.require_track_id(edit), float(span[0]), float(span[1]))]
    )
    working.clips.extend(
        implicit_full_span_clips(working, ripple_track_ids(working, removal.edited_track_ids))
    )
    report = _write_ripple_delete(
        working, removal, record_log=False, remap_anchors=False, restorable=False, defaults=defaults
    )
    plan = room_tone_pad(
        working,
        pad_start_for(working, edit, report["timeline_start"]),
        gap,
        avoid=pending_pad_source_spans(working, edit),
        also_taken=promised,
        bound=pad_binding.usable_lanes(edit),
        defaults=defaults,
    )
    insert_bound_room_tone_pad(working, plan, defaults=defaults)
    return {
        lane.track_id: pad_binding.bound_lane(working, lane.track_id, lane.selection, lane.seam)
        for lane in plan.lanes
        if isinstance(lane, LaneSample)
    }


class _PadWrite(NamedTuple):
    samples: list[dict[str, Any]]
    pad: PadEdges | None


def _apply_replace_gap_pad(
    project: EpisodeProject,
    edit: EditDecision,
    tl_start: float,
    *,
    exact_seam: bool = False,
    source_audio_caches: Mapping[str, TrackAudioCache] | None = None,
    effects: list[cut_effects.PadEffect],
    defaults: EffectiveConfig,
) -> _PadWrite:
    gap = edit.replace_gap_sec
    if gap is None or gap <= 0:
        return _PadWrite([], None)
    if getattr(edit, "scope", "session") == "track":
        return _PadWrite([], None)
    pad_start_sec = pad_start_for(project, edit, tl_start, exact_seam=exact_seam)
    before_ids = {clip.id for clip in project.clips}
    if filler_pad_mode(defaults=defaults) == "room_tone":
        plan = room_tone_pad(
            project,
            pad_start_sec,
            gap,
            avoid=pending_pad_source_spans(project, edit),
            bound=pad_binding.usable_lanes(edit),
            defaults=defaults,
        )
        report = insert_bound_room_tone_pad(project, plan, defaults=defaults)
        effect = cut_effects.PadEffect(
            edit.id,
            plan,
            frozenset(clip.id for clip in project.clips if clip.id not in before_ids),
        )
        effects.append(effect)
        cut_effects.native_pad_origins().update((clip_id, effect) for clip_id in effect.clip_ids)
        samples = report["pad_samples"]
    else:
        insert_gap(project, pad_start_sec, gap, defaults=defaults, shift_anchors=True)
        samples = []
    pad_end_sec = pad_start_sec + gap
    fills = [
        clip.id
        for clip in project.clips
        if clip.id not in before_ids
        and clip.timeline_start >= pad_start_sec - 1e-6
        and clip.timeline_end <= pad_end_sec + 1e-6
    ]
    left_edge = [
        clip
        for tid in dialogue_track_ids(project)
        for clip in clips_for_track(project, tid)
        if abs(clip.timeline_end - pad_start_sec) <= _PAD_EDGE_MATCH_SEC
    ]
    right_edge = [
        clip
        for tid in dialogue_track_ids(project)
        for clip in clips_for_track(project, tid)
        if abs(clip.timeline_start - pad_end_sec) <= _PAD_EDGE_MATCH_SEC
    ]
    recorded = PadEdges(
        pad_record(sec=gap, offset_from_seam=pad_start_sec - tl_start, room_tone_clip_ids=fills),
        [*(edge_fade(c, "out") for c in left_edge), *(edge_fade(c, "in") for c in right_edge)],
    )
    left_pad_fade_out_ms = pre_pad_fade_out_ms(defaults)
    for clip in left_edge:
        clip.fade_out_ms = automatic_fade_ms(
            project, clip.fade_out_ms, left_pad_fade_out_ms, defaults
        )
    for clip in right_edge:
        cache = (source_audio_caches or {}).get(clip.track_id)
        right_pad_fade_in_ms = recommend_post_pad_fade_in_ms(
            project,
            clip.track_id,
            clip.source_start,
            next_burst_sec=edit.next_burst_sec,
            defaults=defaults,
            audio_cache=cache,
        )
        if right_pad_fade_in_ms > 0:
            clip.fade_in_ms = automatic_fade_ms(
                project, clip.fade_in_ms, right_pad_fade_in_ms, defaults
            )
            clip.join_in_mode = ClipJoinMode.FADE
    return _PadWrite(samples, recorded)


_M = TypeVar("_M", bound=BaseModel)


def _replaced(model: _M, **fields: Any) -> _M:
    """A shallow copy with ``fields`` swapped in, leaving ``model_fields_set`` as it was.

    ``model_copy(update=...)`` marks every updated field as set, which changes
    ``exclude_unset`` dumps; a deep copy does not.
    """
    copied = model.model_copy()
    copied.__dict__.update(fields)
    return copied


def _shared(section: Any) -> Any:
    return section


def _sources_copy(sources: list[SourceRecording]) -> list[SourceRecording]:
    return list(sources)


def _meta_copy(meta: ProjectMeta) -> ProjectMeta:
    alignment = meta.ingest_alignment
    return _replaced(meta, ingest_alignment=None if alignment is None else dict(alignment))


def _timeline_copy(timeline: TimelineSection) -> TimelineSection:
    return _replaced(
        timeline,
        tracks=copy.deepcopy(timeline.tracks),
        clips=[shell_copy_clip(clip) for clip in timeline.clips],
    )


def _editorial_copy(editorial: EditorialSection) -> EditorialSection:
    return _replaced(
        editorial,
        # shallow copies: _apply_auto_removes rewrites the decisions it applied after the cut
        edit_decisions=[decision.model_copy() for decision in editorial.edit_decisions],
        edit_log=list(editorial.edit_log),
        chapters=list(editorial.chapters),
    )


def _transcripts_copy(section: TranscriptsSection) -> TranscriptsSection:
    return _replaced(
        section,
        per_track=[
            _replaced(
                transcript,
                words=copy.copy(transcript.words),
                archived_words=list(transcript.archived_words),
            )
            for transcript in section.per_track
        ],
    )


def _review_copy(review: ReviewSection) -> ReviewSection:
    return _replaced(review, comments=list(review.comments))


# Every project field needs a row; tests/test_cut_copy.py checks the table against the model.
_SECTION_COPIES: Mapping[str, Callable[[Any], Any]] = {
    "version": _shared,
    "meta": _meta_copy,  # a manual clip's split adds ingest_alignment entries
    "sources": _sources_copy,  # a long room-tone fill registers its synthesised source
    "timeline": _timeline_copy,  # clips and tracks are edited in place
    "editorial": _editorial_copy,  # edit_log appends, chapters are replaced
    "transcript_data": _transcripts_copy,  # words are replaced, archived words appended
    "mix": _shared,
    "render": _shared,
    "social": _shared,
    "feed": _shared,
    "review": _review_copy,  # comments are replaced; versions are never written
    "history": _shared,
    "document_sync": _shared,
}


class _ResumeMark(NamedTuple):
    """Where an Approve all pass stood before it applied a cut: its place in the pass, the
    project then, the applied ids then and how many removes were applied before it."""

    position: int
    project: EpisodeProject
    applied_ids: frozenset[str]
    removes: int


# Recent applied cuts an Approve all pass keeps a project copy for, to resume at one when a
# hold changes what its check read; a copy holds every clip shell and the word lists.
_RESUME_MARKS = 24


def _cut_copy(project: EpisodeProject) -> EpisodeProject:
    """A private copy of ``project`` for one cut that copies only what a cut writes.

    Sections a cut never writes, and the word and archive-entry objects (a cut archives
    and rebuilds words but never changes one), are shared with ``project``. Precondition:
    nothing writes a word of ``project`` in place while the copy or any copy of it is in
    use, because the words are shared with every one of them.
    """
    return _replaced(
        project,
        **{
            name: _SECTION_COPIES[name](getattr(project, name))
            for name in type(project).model_fields
        },
    )


def cut_copy(project: EpisodeProject) -> EpisodeProject:
    """Return a private cut-scoped copy of ``project`` for staging or checks."""
    return _cut_copy(project)


class SourceRemoved(NamedTuple):
    """What a source removal wrote: the first span, its tracks and params, and every span's cut."""

    timeline_start: float
    timeline_end: float
    track_ids: list[str]
    params: dict[str, Any]
    cuts: list[RippledSpan]

    @property
    def cut(self) -> tuple[Any, ...]:
        """The part a cached verdict must reproduce; the cuts carry ids minted per run."""
        return tuple(self[:4])


_Decided = tuple[EpisodeProject, SourceRemoved] | CutSpeechConfirmation | CutScopeHold
_MuteOut = tuple[float, float, list[str], dict[str, Any], UnmuteSource | None]


def _apply_source_remove(
    project: EpisodeProject,
    edit: EditDecision,
    *,
    defaults: EffectiveConfig,
    application_intent: CutIntent = CutIntent.PROGRAMMATIC,
    batch: Sequence[SourceExtent],
    record_log: bool = False,
    override_peer_holds: set[str] | None = None,
    measured: cut_safety.MeasuredSources | None = None,
    timeline: TimelineRms | None = None,
) -> _Decided:
    """Assess and write an ordinary source removal against current playback.

    Trusted human application intent can override acoustic peer evidence;
    ``override_peer_holds`` records those overrides for the caller's summary.
    Measurements share frozen state only until the first mutation. ``measured`` carries
    held-source measurements between cuts while ``project`` stays the same object.
    This writer completes every source, pad and edge write before policy can publish the copy.
    With the verdict cache on (#1958), a cut whose neighbourhood was already checked reuses
    that check; see ``verdict_cache``.
    """

    manual = is_human_intent(application_intent) or is_human_intent(edit.boundary_intent)
    key = entry = None
    placed = source_cut_placement(project, edit)
    stamp = _base_profile_stamp(project, timeline, defaults) if verdict_cache.enabled() else None
    if stamp is not None:
        key = verdict_cache.verdict_key(
            project,
            edit,
            defaults=defaults,
            manual=manual,
            batch=batch,
            span=placed[1],
            base_profile=stamp,
        )
        entry = verdict_cache.lookup(key)
        if entry is not None and not verdict_cache.verifying():
            if entry.outcome is not None:
                return entry.outcome
            reused = _check_source_remove(
                project,
                edit,
                defaults=defaults,
                manual=manual,
                batch=batch,
                record_log=record_log,
                override_peer_holds=override_peer_holds,
                measured=measured,
                timeline=timeline,
                placed=placed,
                key=key,
                cached=entry,
            )
            if reused is not None:
                return reused
            entry = None
    decided = _check_source_remove(
        project,
        edit,
        defaults=defaults,
        manual=manual,
        batch=batch,
        record_log=record_log,
        override_peer_holds=override_peer_holds,
        measured=measured,
        timeline=timeline,
        placed=placed,
        key=key,
        cached=None,
        verify=entry,
    )
    return cast(_Decided, decided)  # only a reused check can return None


def _base_profile_stamp(
    project: EpisodeProject, timeline: TimelineRms | None, defaults: EffectiveConfig
) -> str | None:
    """The batch-base profile digest a check's verdict key carries; ``None`` if not measurable.

    Every batch (approve, the idle warm, the auto-apply) asks its own ``BatchBase``; a check
    with no batch is a batch of one, whose base is ``project`` itself. The stamp reads the
    project and file stats (and, for a gated lane, a cached ffprobe stream count) and decodes no
    audio; it tolerates what a key tolerates, and with no key the check runs in full.
    """
    base = timeline.base if timeline is not None else BatchBase(project)
    try:
        return base.stamp(defaults=defaults)
    except (OSError, ValueError, KeyError):
        return None


def _observe(
    project: EpisodeProject,
    edit: EditDecision,
    *,
    defaults: EffectiveConfig,
    manual: bool,
    batch: Sequence[SourceExtent],
    audio_caches: dict[str, TrackAudioCache],
    timeline: TimelineRms | None,
    placed: tuple[CutScopeHold | None, tuple[TimelineSec, TimelineSec]],
) -> cut_safety.SourceCutObservations:
    """Observe the cut on the timeline caches ``timeline`` gives it, else on the project's own.

    A check on a windowed cache that reads outside its window (a word longer than the margin)
    is made again on caches built whole, never answered from a hole (#2357).
    """

    def observe(timeline_caches: TrackRmsCacheSet) -> cut_safety.SourceCutObservations:
        return cut_safety.observe_source_cut(
            project,
            edit,
            defaults=defaults,
            manual=manual,
            batch=batch,
            audio_caches=audio_caches,
            timeline_caches=timeline_caches,
            placed=placed,
        )

    if timeline is None:
        return observe(shared_timeline_rms_caches(project, defaults=defaults))
    reach = verdict_cache.check_reach_sec(project, edit, placed[1], defaults)
    try:
        return observe(timeline.caches_for(project, placed[1], reach=reach, defaults=defaults))
    except WindowMiss:
        return observe(timeline.whole(project, defaults=defaults))


def precompute_verdicts(
    project: EpisodeProject,
    ids: Iterable[str],
    *,
    defaults: EffectiveConfig,
    application_intent: CutIntent = CutIntent.PROGRAMMATIC,
    yield_to_approval: bool = False,
) -> int:
    """Check each pending source remove of ``ids`` now so a later approval can reuse the check.

    With ``yield_to_approval`` (the idle warm) it stops as soon as an approval is running: the
    checks already made stay cached and the approval does the rest rather than duplicating them.

    Nothing in ``project`` changes; every cut is checked on a copy, as ``approve_edits`` does.
    Returns how many cuts were checked; 0 while the verdict cache is off.
    """

    if not verdict_cache.enabled():
        return 0
    wanted = set(ids)
    removes = [
        e
        for e in project.edit_decisions
        if e.id in wanted
        and not e.applied
        and e.type == EditDecisionType.REMOVE
        and e.exact_range is None
        and e.timebase == "source"
    ]
    batch = _source_extents(removes)
    working = _cut_copy(project)
    measured: cut_safety.MeasuredSources = {}
    timeline = CarriedTimelineRms(working)
    checked = 0
    # Its own scope, never the caller's: what a check parks there (a consumed room-tone bed,
    # pad origins) belongs to one batch and must not leak from a trial into the real one.
    with unscoped(), batch_scope():
        # In approval order, each cut on the project as the earlier ones left it, so the
        # neighbourhood a check sees (and so its key) is the one the approval will see.
        for edit in sorted(removes, key=lambda e: e.start, reverse=True):
            if yield_to_approval and verdict_cache.approval_running():
                break
            checked += 1
            applied = _apply_source_remove(
                working,
                edit,
                defaults=defaults,
                application_intent=application_intent,
                batch=tuple(batch.values()),
                measured=measured,
                timeline=timeline,
            )
            if isinstance(applied, (CutSpeechConfirmation, CutScopeHold)):
                batch.pop(edit.id)  # held: the approval drops it from the batch too
                continue
            working = applied[0]
            measured.clear()
            timeline.applied(applied[1].timeline_start)
    return checked


def _check_source_remove(
    project: EpisodeProject,
    edit: EditDecision,
    *,
    defaults: EffectiveConfig,
    manual: bool,
    batch: Sequence[SourceExtent],
    record_log: bool,
    override_peer_holds: set[str] | None,
    measured: cut_safety.MeasuredSources | None,
    timeline: TimelineRms | None,
    placed: tuple[CutScopeHold | None, tuple[TimelineSec, TimelineSec]],
    key: str | None,
    cached: verdict_cache.CachedVerdict | None,
    verify: verdict_cache.CachedVerdict | None = None,
) -> tuple[EpisodeProject, SourceRemoved] | CutSpeechConfirmation | CutScopeHold | None:
    """One full check and write; with ``cached``, reuse its observation and skip the check.

    Returns ``None`` only for a reused check whose written cut differs from the recorded one.
    """

    candidate = _cut_copy(project)
    pads: list[cut_effects.PadEffect] = []
    with verdict_cache.recording() as marks, ExitStack() as proof:
        proof.enter_context(frozen_state())
        caches = shared_source_audio_caches(project)
        observation = (
            cached.observation
            if cached is not None
            else _observe(
                project,
                edit,
                defaults=defaults,
                manual=manual,
                batch=batch,
                audio_caches=caches,
                timeline=timeline,
                placed=placed,
            )
        )
        pause = observation.pause if isinstance(observation.pause, cut_safety.HeldPause) else None
        actual = (
            edit.model_copy(update={"replace_gap_sec": None})
            if is_pause_reason(edit.reason) and not manual
            else edit
        )
        result = _write_source_remove(
            candidate,
            edit,
            proof=proof,
            actual=actual,
            span=observation.span,
            prepared_pause=pause,
            removal=observation.removal,
            speech=observation.peers.removed,
            source_audio_caches=caches,
            record_log=record_log,
            pads=pads,
            defaults=defaults,
        )
        written = verdict_cache.written_digest(result.cut)
        padded = verdict_cache.pads_digest(pads)
        if cached is not None and (written, padded) != (cached.written, cached.pads):
            return None
        outcome: CutSpeechConfirmation | CutScopeHold | None = None
        if cached is None:
            ids = frozenset({edit.id})
            try:
                held = _completed_holds(
                    project,
                    candidate,
                    ids,
                    defaults=defaults,
                    manual_ids=ids if manual else frozenset(),
                    pauses={edit.id: observation.pause},
                    join=cut_policy.CutJoin.PADDED
                    if actual.replace_gap_sec
                    else cut_policy.CutJoin.SPLICE,
                    observation=observation,
                    pads=pads,
                    peers=observation.peers,
                    owned=observation.removal is not None and bool(observation.removal.selected),
                    measured=measured,
                )
            except UnconfirmedCutSpeech as asked:
                outcome = asked.confirmation
            else:
                outcome = held[0] if held else None
    if cached is None:
        if verify is not None:
            fresh = verdict_cache.written_digest((outcome, observation))
            known = verdict_cache.written_digest((verify.outcome, verify.observation))
            if (fresh, written, padded) != (known, verify.written, verify.pads):
                raise AssertionError(f"verdict cache entry differs from a full check ({edit.id})")
        verdict_cache.store(
            key, verdict_cache.CachedVerdict(observation, outcome, written, padded), marks
        )
    if outcome is not None:
        return outcome
    if (
        manual
        and override_peer_holds is not None
        and isinstance(observation.peers.mapped, cut_safety.ResolvedCutScope)
        and observation.peers.mapped.cause in {"peer_speech", "speaker_bleed"}
    ):
        override_peer_holds.add(edit.id)
    return candidate, result


def _write_source_remove(
    project: EpisodeProject,
    edit: EditDecision,
    *,
    proof: ExitStack,
    actual: EditDecision,
    span: tuple[TimelineSec, TimelineSec],
    prepared_pause: cut_safety.HeldPause | None,
    removal: RippleRemoval | None,
    speech: CutSpeech | None,
    source_audio_caches: Mapping[str, TrackAudioCache],
    record_log: bool,
    pads: list[cut_effects.PadEffect],
    defaults: EffectiveConfig,
) -> SourceRemoved:
    scope = edit.scope or "session"
    tl_start, tl_end = map(float, span)
    pause = prepared_pause is not None
    tid = _pending_ops.require_track_id(edit)
    tracks = [tid] if removal is None else ripple_track_ids(project, removal.edited_track_ids)
    consumed_inaudible_opt = False
    implicit = implicit_full_span_clips(project, tracks)
    proof.close()
    project.clips.extend(implicit)
    if scope == "track":
        report = _write_punch_delete(
            project, tid, tl_start, tl_end, record_log=record_log, defaults=defaults
        )
        return SourceRemoved(
            tl_start,
            tl_end,
            [tid],
            {
                "per_track_source": report["per_track_source"],
                "replace_gap_sec": None,
                "scope": scope,
                "use_inaudible_opt": consumed_inaudible_opt,
                "source_start": actual.start,
                "source_end": actual.end,
                **({"source_id": edit.source_id} if edit.source_timeline_span is not None else {}),
            },
            [RippledSpan(tl_start, tl_end, report["per_track_source"], None)],
        )
    assert removal is not None
    spans: list[RippledSpan] = []
    report = _write_ripple_delete(
        project,
        removal,
        cut_speech=speech,
        record_log=record_log,
        params={"use_inaudible_opt": consumed_inaudible_opt},
        defaults=defaults,
        spans_out=spans,
    )
    tl_start, tl_end = report["timeline_start"], report["timeline_end"]
    per_track = report["per_track_source"]
    track_ids = list(per_track.keys()) or dialogue_track_ids(project) or [edit.track_id]
    samples, pad = _apply_replace_gap_pad(
        project,
        actual,
        tl_start,
        exact_seam=pause,
        source_audio_caches=source_audio_caches,
        effects=pads,
        defaults=defaults,
    )
    effects = prepared_pause.effects if prepared_pause is not None else ()
    matches = [
        (edge, clips[0])
        for edge in effects
        if (clips := cut_effects.pause_edge_clips(project, edge))
    ]
    for edge, clip in matches:
        if edge.side == "left":
            clip.fade_out_ms = automatic_fade_ms(
                project,
                clip.fade_out_ms,
                edge.milliseconds,
                defaults,
                splice_fade_ms=edit.crossfade_ms,
            )
        else:
            clip.fade_in_ms = automatic_fade_ms(
                project,
                clip.fade_in_ms,
                edge.milliseconds,
                defaults,
                splice_fade_ms=edit.crossfade_ms,
            )
            clip.join_in_mode = ClipJoinMode.FADE
    first = spans[0]
    cuts = [first, *spans[1:]]
    if pad is not None and first.inverse is not None:
        cuts[0] = replace(
            first,
            inverse=first.inverse.model_copy(
                update={"pad": pad.pad, "edges": [*first.inverse.edges, *pad.edges]}
            ),
        )
    return SourceRemoved(
        tl_start,
        tl_end,
        track_ids,
        {
            "per_track_source": per_track,
            "replace_gap_sec": actual.replace_gap_sec,
            "scope": scope,
            "use_inaudible_opt": consumed_inaudible_opt,
            "source_start": actual.start,
            "source_end": actual.end,
            **({"source_id": edit.source_id} if edit.source_timeline_span is not None else {}),
            "crossfade_ms": actual.crossfade_ms,
            "next_burst_sec": actual.next_burst_sec,
            "pad_samples": samples,
            **(
                {
                    "loss_sec": tl_end - tl_start - (actual.replace_gap_sec or 0.0),
                    "edge_fades": [
                        {
                            "track_id": edge.track_id,
                            "source_id": edge.source_id,
                            "source_sec": edge.source_sec,
                            "timeline_sec": edge.timeline_sec,
                            "side": edge.side,
                            "milliseconds": edge.milliseconds,
                            "source_start": edge.source_start,
                            "source_end": edge.source_end,
                            "inherited_ms": edge.inherited_ms,
                        }
                        for edge in effects
                    ],
                }
                if pause
                else {}
            ),
            **cut_speech_params(speech),
        },
        cuts,
    )


def _write_join_fades(
    project: EpisodeProject,
    decisions: list[EditDecision],
    *,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    pad_origin_ids: set[str | None] = {*cut_effects.native_pad_origins()}
    by_track: dict[str, list[EditDecision]] = {}
    for d in decisions:
        if d.track_id is not None:
            by_track.setdefault(d.track_id, []).append(d)

    affected: set[str] = set()
    contributors: dict[str, frozenset[str]] = {}
    for tid, decs in by_track.items():
        for left, right in abutting_pairs(clips_for_track(project, tid)):
            if any(
                clip_split_origin(clip.id, pad_origin_ids) in pad_origin_ids
                for clip in (left, right)
            ):
                continue
            if right.source_start < left.source_end - SPLICE_SOURCE_EPS_SEC:
                continue
            join_src = left.source_end
            matching = [
                d
                for d in decs
                if (abs(d.end - join_src) < 0.08 or abs(d.start - join_src) < 0.08)
                and left.source_id in project.equivalent_source_ids(tid, d.source_id)
            ]
            if not matching:
                continue
            fade = max(d.crossfade_ms for d in matching)
            if fade <= 0:
                fade = recommend_cut_fade_ms(
                    project,
                    tid,
                    left.source_end,
                    right.source_start,
                    cut_kind="filler",
                    defaults=defaults,
                )
            fade = cap_fade_ms(project, tid, fade, defaults)
            left.fade_out_ms = max(left.fade_out_ms, fade)
            right.fade_in_ms = max(right.fade_in_ms, fade)
            right.join_in_mode = ClipJoinMode.FADE
            for clip in (left, right):
                contributors[clip.id] = contributors.get(clip.id, frozenset()) | frozenset(
                    d.id for d in matching
                )
            affected.add(tid)

    return {
        "operation": "apply_join_fades",
        "affected_tracks": sorted(affected),
        "clip_count": len(project.clips),
        "timeline_duration_sec": project.timeline.duration_sec,
        "contributors": contributors,
    }


def _apply_mute_edit(
    project: EpisodeProject,
    edit: EditDecision,
    *,
    application_intent: CutIntent = CutIntent.PROGRAMMATIC,
    defaults: EffectiveConfig,
) -> tuple[EpisodeProject, _MuteOut] | CutScopeHold:
    """Mute ``edit``'s source span in place, with the fill and fades a ripple pad gets.

    The region spans the edit plus its fades, so the edit itself is silent: the clip
    fades out into it as a padded cut fades into its pad, and back in after it over
    the post-pad fade-in, which ends before ``edit.next_burst_sec``. Clips do not move.
    """
    published = project
    project = _cut_copy(project)

    tid = _pending_ops.require_track_id(edit)
    room_tone = filler_pad_mode(defaults=defaults) == "room_tone"
    fade_out = pre_pad_fade_out_ms(defaults)
    fade_in = (
        recommend_post_pad_fade_in_ms(
            project,
            tid,
            edit.end,
            next_burst_sec=edit.next_burst_sec,
            defaults=defaults,
        )
        or MUTE_FADE_MS
    )
    placement = cut_placement.inspect_source_remove_placement(published, edit)
    observed = cut_safety.SourceCutObservations(
        (TimelineSec(edit.start), TimelineSec(edit.end))
        if isinstance(placement, CutScopeHold)
        else placement,
        placement if isinstance(placement, CutScopeHold) else None,
        None,
        cut_safety.PeerObservations(None, None),
        None,
    )
    tl_start, tl_end = map(float, observed.span)
    span = (max(0.0, edit.start - fade_out / 1000), edit.end + fade_in / 1000)
    written = False
    muted_source_id: str | None = None
    for clip in clips_for_track(project, tid):
        if clip.source_id not in project.equivalent_source_ids(tid, edit.source_id):
            continue
        if edit.end <= clip.source_start or edit.start >= clip.source_end:
            continue
        region = ClipMuteRegion(
            start_s=span[0],
            end_s=span[1],
            fill=mute_room_tone_fill(project, clip, edit.start, edit.end) if room_tone else None,
            fade_out_ms=fade_out,
            fade_in_ms=fade_in,
        )
        if add_source_mute(clip, region):
            written = True
            muted_source_id = muted_source_id or clip.source_id
    track_ids = [tid] if written else []
    ids = frozenset({edit.id})
    held = _completed_holds(
        published,
        project,
        ids,
        defaults=defaults,
        manual_ids=ids
        if is_human_intent(application_intent) or is_human_intent(edit.boundary_intent)
        else frozenset(),
        observation=observed,
    )
    if held:
        return held[0]
    return project, (
        tl_start,
        tl_end,
        track_ids,
        {
            "scope": getattr(edit, "scope", "session") or "session",
            "mute": True,
            **({"source_id": edit.source_id} if edit.source_id is not None else {}),
            # What reverting subtracts: the muted region, fades included.
            "per_track_source": {tid: list(span)} if written else {},
        },
        UnmuteSource(
            spans=[
                UnmuteSpan(
                    track_id=tid,
                    source_id=muted_source_id,
                    start=span[0],
                    end=span[1],
                )
            ]
        )
        if written
        else None,
    )


@batch_scope()
def approve_edits(
    project: EpisodeProject,
    ids: list[str],
    *,
    defaults: EffectiveConfig,
    application_intent: CutIntent = CutIntent.PROGRAMMATIC,
    held_out: list[HeldEdit] | None = None,
    asked_out: list[AskedEdits] | None = None,
    override_peer_holds: set[str] | None = None,
    accept_leaned_on: bool = False,
) -> int:
    """Apply selected edits on a private copy, then adopt the completed result.

    Trusted human application intent bypasses acoustic holds. Programmatic confirmation
    does not grant that intent. ``override_peer_holds`` records which trusted-human cuts
    overrode peer evidence, for the suggested-action summary.

    Without ``held_out``, a scope hold discards the whole candidate, including earlier
    mutes and provisional archives. With explicit partial reporting, held edits stay
    pending. ``asked_out`` additionally reports removals that cut unselected speech.
    A partial batch that relied on a held removal is refused unless its caller explicitly
    supplies ``accept_leaned_on``. Services retain persistence and history ownership.

    Precondition: the transcript words of ``project`` are shared with the working copy for
    the whole call, which is safe because the service path holds the project state and
    commit locks and no in-place word writer (ASR silence, word alignment, transcription,
    word spans, clipped onsets) runs in the approve path.
    """

    published = project
    project = _cut_copy(project)
    id_set = set(ids)
    applied_ids: set[str] = set()
    to_apply = [e for e in project.edit_decisions if e.id in id_set]
    unplayed = sorted(unplayed_pending_ids(project, id_set))
    if unplayed and held_out is not None:
        # A partial batch leaves a proposal whose audio was already cut away pending and
        # says so; the rest still apply.
        held_out.extend(
            HeldEdit(
                edit_id,
                cut_label(project, next(e for e in project.edit_decisions if e.id == edit_id)),
                STALE_REASON,
                "stale",
            )
            for edit_id in unplayed
        )
        id_set -= set(unplayed)
        to_apply = [e for e in to_apply if e.id in id_set]
        unplayed = []
    if unplayed:
        raise CodedValueError(
            f"{len(unplayed)} proposal(s) point at audio that was cut away and no longer plays "
            f"({', '.join(unplayed)}); reject them or run propose_edits again",
            code="edit_span_not_played",
        )
    exact = [e for e in to_apply if e.exact_range is not None]
    if exact:
        project = _range_candidate(
            project, exact, application_intent=application_intent, defaults=defaults
        )
        applied_ids.update(edit.id for edit in exact)
    pending = [e for e in to_apply if _pending_ops.is_pending_op(e)]
    to_apply = [e for e in to_apply if e.exact_range is None and not _pending_ops.is_pending_op(e)]
    # Mutes first (timeline-stable). Later removes first so earlier positions
    # stay valid after ripple+pad. Splits run after removes.
    mutes = [e for e in to_apply if e.type == EditDecisionType.MUTE]
    removes = [e for e in to_apply if e.type == EditDecisionType.REMOVE]
    splits = [e for e in to_apply if e.type == EditDecisionType.SPLIT]
    held: list[CutScopeHold] = []
    # Named before any ripple moves anything, so a held cut reads as the list shows it.
    labels = {e.id: cut_label(project, e) for e in (*mutes, *removes)}
    fades = long_fades(project, removes)
    for edit in sorted(mutes, key=lambda e: e.start, reverse=True):
        previous = project
        muted = _apply_mute_edit(
            project, edit, application_intent=application_intent, defaults=defaults
        )
        if isinstance(muted, CutScopeHold):
            held.append(muted)
            continue
        project, mute_report = muted
        tl_start, tl_end, track_ids, params, inverse = mute_report
        if not track_ids:
            continue
        archive_decision(
            project,
            edit,
            operation="approve_edits",
            timeline_start=tl_start,
            timeline_end=tl_end,
            track_ids=track_ids,
            params=params,
            inverse=inverse,
        )
        receipts = cut_effects.complete_effect_receipts(previous, project, [edit])
        if receipts:
            held.extend(receipts)
            project = previous
            continue
        applied_ids.add(edit.id)
    if verdict_cache.verifying():
        # Lab and tests: every check below then finds a cached one and compares against it.
        precompute_verdicts(
            project,
            [e.id for e in removes],
            defaults=defaults,
            application_intent=application_intent,
        )
    batch = _source_extents(removes)
    extents = batch.copy()
    applied_removes: list[str] = []
    partial = held_out is not None
    # Where each cut sits on the timeline before anything ripples: another track's clip can
    # shift its source time, so two cuts that overlap there need not be near in source time.
    on_timeline = {e.id: edit_timeline_range(project, e) for e in removes}
    asked: list[CutSpeechConfirmation] = []
    asked_ids: list[str] = []
    mute_base = _cut_copy(project)
    mute_ids = applied_ids.copy()
    excluded: set[str] = set()
    demoted: list[str] = []

    def _beside(a: str, x: str) -> bool:
        return x in extents and (
            _near(extents[a], extents[x]) or _near_on_timeline(on_timeline[a], on_timeline[x])
        )

    def _beside_any(a: str, others: Iterable[str]) -> bool:
        return any(_beside(a, x) for x in others)

    # The batch cuts each applied check of this pass read as removed (``None``: all of them).
    read_by: dict[str, frozenset[str] | None] = {}

    def _read(a: str, x: str) -> bool:
        cuts = read_by[a]
        return cuts is None or x in cuts

    order = sorted(removes, key=lambda e: e.start, reverse=True)
    # The project before each recently applied cut, so a pass resumes there (#1958).
    marks: dict[str, _ResumeMark] = {}
    resume: _ResumeMark | None = None
    base: BatchBase | None = None
    while True:
        if resume is None:
            first, project, applied_ids = 0, _cut_copy(mute_base), mute_ids.copy()
            applied_removes = []
            marks.clear()
        else:
            first, project, applied_ids = resume.position, resume.project, set(resume.applied_ids)
            applied_removes = applied_removes[: resume.removes]
            marks = {a: m for a, m in marks.items() if m.position < first}
        for gone in set(read_by) - set(applied_removes):
            del read_by[gone]
        batch = _source_extents([edit for edit in removes if edit.id not in excluded])
        newly_held: set[str] = set()
        # Cleared after each apply: the applied candidate is then written in place.
        measured: cut_safety.MeasuredSources = {}
        timeline = CarriedTimelineRms(project, base=base)
        base = timeline.base
        for position in range(first, len(order)):
            edit = order[position]
            if edit.id in excluded:
                continue
            previous = project
            read = verdict_cache.batch_cuts_read(
                project, edit, source_cut_placement(project, edit)[1], defaults, batch
            )
            applied = _apply_source_remove(
                project,
                edit,
                defaults=defaults,
                application_intent=application_intent,
                batch=tuple(batch.values()),
                record_log=False,
                override_peer_holds=override_peer_holds,
                measured=measured,
                timeline=timeline,
            )
            if isinstance(applied, CutSpeechConfirmation):
                asked.append(applied)
                asked_ids.append(edit.id)
                newly_held.add(edit.id)
                batch.pop(edit.id)
                continue
            if isinstance(applied, CutScopeHold):
                held.append(applied)
                newly_held.add(edit.id)
                batch.pop(edit.id)
                continue
            project, report = applied
            measured.clear()
            tl_start, track_ids, params, cuts = (
                report.timeline_start,
                report.track_ids,
                report.params,
                report.cuts,
            )
            if not track_ids:
                continue
            archive_removal(
                project,
                edit,
                operation="approve_edits",
                track_ids=track_ids,
                params=params,
                cuts=cuts,
            )
            receipts = cut_effects.complete_effect_receipts(previous, project, [edit])
            if receipts:
                held.extend(receipts)
                newly_held.add(edit.id)
                batch.pop(edit.id)
                project = previous
                continue
            marks[edit.id] = _ResumeMark(
                position, previous, frozenset(applied_ids), len(applied_removes)
            )
            if len(marks) > _RESUME_MARKS:
                del marks[next(iter(marks))]
            applied_ids.add(edit.id)
            applied_removes.append(edit.id)
            read_by[edit.id] = read
            timeline.applied(tl_start)
        # Only a cut applied before the hold was found counted that edit as removed, and only
        # if its check read it (the verdict cache's own rule, so the cache and this agree);
        # every other check is unchanged by running the pass again.
        excluded.update(newly_held)
        undone = newly_held
        if not any(_beside(a, x) or _read(a, x) for a in applied_removes for x in newly_held):
            leaning = (
                [
                    a
                    for a in applied_removes
                    if _beside_any(a, (*asked_ids, *(h.edit_id for h in held)))
                ]
                if partial and not accept_leaned_on
                else []
            )
            if not leaning:
                break
            # A partial batch holds back the cuts that sit beside a held one too, so the rest
            # still apply and nothing is applied on a guess.
            demoted.extend(leaning)
            excluded.update(leaning)
            undone = newly_held | set(leaning)
        # The pass resumes before the first applied cut that is undone or whose check read an
        # undone one: every cut applied before it checked what it would check again. A cut
        # further back than the kept marks, or the pass's first, replays it from the start.
        redo = next(
            a
            for a in applied_removes
            if a in undone or any(_beside(a, x) or _read(a, x) for x in undone)
        )
        resume = marks.get(redo) if redo != applied_removes[0] else None
    # An applied cut beside a left-pending one may have cleared speech on the assumption
    # that the other removes it: then nothing applies on a guess, as before.
    left_pending = (*asked_ids, *(h.edit_id for h in held))
    leaned_on = not accept_leaned_on and any(_beside_any(a, left_pending) for a in applied_removes)
    if asked:
        confirmation = confirmation_for(merge_cut_speech([a.speech for a in asked]))
        if asked_out is None or not partial or leaned_on:
            raise UnconfirmedCutSpeech(confirmation)
        asked_out.append(AskedEdits(tuple(asked_ids), confirmation))
    if held_out is not None and demoted and not leaned_on:
        held_out.extend(
            HeldEdit(
                edit_id,
                labels.get(edit_id, ""),
                "it sits right beside a held cut, so it waits with it",
                "waits_with_held",
            )
            for edit_id in demoted
        )
    if held:
        error = ScopeChangedAtApproval(
            held,
            speakers_by_track(project),
            {h.edit_id: labels[h.edit_id] for h in held if h.edit_id in labels},
            {h.edit_id: fades[h.edit_id] for h in held if h.edit_id in fades},
        )
        if held_out is None or leaned_on:
            raise error
        held_out.extend(
            HeldEdit(h.edit_id, labels.get(h.edit_id, ""), error.reason_for(h), h.reason)
            for h in held
        )
    for edit in sorted(splits, key=lambda e: e.start, reverse=True):
        tids = [t for t in (edit.track_ids or ([edit.track_id] if edit.track_id else [])) if t]
        split_pairs: list[SplitClipPair] = []
        split_report = split_clips_at(
            project,
            float(edit.start),
            tids,
            record_log=False,
            defaults=defaults,
            pairs_out=split_pairs,
        )
        archive_split_decision(project, edit, split_report, split_pairs)
        applied_ids.add(edit.id)
    applied_ids |= _pending_ops.apply_pending_ops(project, pending, defaults, held_out)

    before = len(project.edit_decisions)
    project.edit_decisions = [e for e in project.edit_decisions if e.id not in applied_ids]
    receipts = cut_effects.complete_effect_receipts(
        published, project, [e for e in published.edit_decisions if e.id in applied_ids]
    )
    if receipts:
        raise ScopeChangedAtApproval.for_project(
            published, receipts, [e for e in published.edit_decisions if e.id in applied_ids]
        )
    project_merge.adopt_project_state(published, project)
    return before - len(project.edit_decisions)


def archive_removal(
    project: EpisodeProject,
    edit: EditDecision,
    *,
    operation: str,
    track_ids: list[str],
    params: dict[str, Any],
    cuts: Sequence[RippledSpan],
) -> None:
    """One applied-edit record per removed span, each with the inverse that puts it back.

    The latest span is written first, as :func:`_write_ripple_delete` writes its own.
    """
    for span in reversed(cuts):
        archive_decision(
            project,
            edit,
            operation=operation,
            timeline_start=span.start,
            timeline_end=span.end,
            track_ids=track_ids,
            params={**params, "per_track_source": span.per_track_source},
            inverse=span.inverse,
        )


def _apply_auto_removes(
    project: EpisodeProject,
    removes: list[EditDecision],
    *,
    config_key: str,
    defaults: dict[str, Any],
) -> tuple[EpisodeProject, set[str]]:
    """Ripple ``removes`` right to left, each counting the others as chosen.

    Returns the ids of the removes held back because they would cut other speech.
    """
    batch = _source_extents(removes)
    held: set[str] = set()
    timeline = RebuiltTimelineRms(project)
    for edit in sorted(removes, key=lambda e: e.start, reverse=True):
        previous = project
        applied = _apply_source_remove(
            project,
            edit,
            defaults=defaults,
            batch=tuple(batch.values()),
            record_log=False,
            timeline=timeline,
        )
        if isinstance(applied, CutSpeechConfirmation | CutScopeHold):
            held.add(edit.id)
            batch.pop(edit.id)
            continue
        project, report = applied
        track_ids, params, cuts = report.track_ids, report.params, report.cuts
        if not track_ids:
            continue
        edit.start = params["source_start"]
        edit.end = params["source_end"]
        edit.crossfade_ms = params.get("crossfade_ms", edit.crossfade_ms)
        edit.replace_gap_sec = params["replace_gap_sec"]
        archive_removal(
            project,
            edit,
            operation="apply_prefix_edits",
            track_ids=track_ids,
            params={**params, "config_key": config_key},
            cuts=cuts,
        )
        if cut_effects.complete_effect_receipts(previous, project, [edit]):
            held.add(edit.id)
            batch.pop(edit.id)
            project = previous
    return project, held


@batch_scope()
def apply_prefix_edits(
    project: EpisodeProject,
    reason_prefix: str | tuple[str, ...],
    *,
    config_key: str,
    defaults: EffectiveConfig,
) -> int:
    """Apply auto-approved REMOVE (ripple) or MUTE (in-place) edits for reason prefixes.

    A remove whose ripple would cut other speech stays pending for review, and the
    speech it covers is chosen by none of the removes that apply.
    """
    published = project
    prefixes = (reason_prefix,) if isinstance(reason_prefix, str) else reason_prefix
    timeline: SessionTimeline | None = None
    selected_indices: list[int] = []
    for index, e in enumerate(published.edit_decisions):
        if e.review_required or e.type not in (
            EditDecisionType.REMOVE,
            EditDecisionType.MUTE,
        ):
            continue
        reason = e.reason or ""
        if not reason.startswith(prefixes):
            continue
        if timeline is None:
            timeline = SessionTimeline(published)
        mapped = edit_timeline_range(published, e, timeline)
        if mapped is None or mapped[1] <= mapped[0]:
            continue
        selected_indices.append(index)

    if not selected_indices:
        return 0

    project = _cut_copy(published)
    applied_decisions = [project.edit_decisions[i] for i in selected_indices]

    mutes = [e for e in applied_decisions if e.type == EditDecisionType.MUTE]
    removes = [e for e in applied_decisions if e.type == EditDecisionType.REMOVE]
    held_mutes: set[str] = set()
    for edit in sorted(mutes, key=lambda e: e.start, reverse=True):
        previous = project
        muted = _apply_mute_edit(project, edit, defaults=defaults)
        if isinstance(muted, CutScopeHold):
            held_mutes.add(edit.id)
            continue
        project, mute_report = muted
        tl_start, tl_end, track_ids, params, inverse = mute_report
        if not track_ids:
            continue
        params = {**params, "config_key": config_key}
        archive_decision(
            project,
            edit,
            operation="apply_prefix_edits",
            timeline_start=tl_start,
            timeline_end=tl_end,
            track_ids=track_ids,
            params=params,
            inverse=inverse,
        )
        if cut_effects.complete_effect_receipts(previous, project, [edit]):
            held_mutes.add(edit.id)
            project = previous
    remove_ids = {e.id for e in removes}
    held: set[str] = set()
    while True:
        working = _cut_copy(project)
        working, newly = _apply_auto_removes(
            working,
            [e for e in working.edit_decisions if e.id in remove_ids - held],
            config_key=config_key,
            defaults=defaults,
        )
        if newly:
            held |= newly
            continue
        before_fades = _cut_copy(working)
        fades = _write_join_fades(
            working,
            [
                e
                for e in working.edit_decisions
                if e.id in remove_ids - held and not is_pause_reason(e.reason)
            ],
            defaults=defaults,
        )

        effects_held = _completed_holds(
            before_fades,
            working,
            frozenset(remove_ids - held),
            defaults=defaults,
            manual_ids=frozenset(
                e.id for e in applied_decisions if is_human_intent(e.boundary_intent)
            ),
            contributors_by_clip=fades["contributors"],
        )
        if effects_held:
            held.update(h.edit_id for h in effects_held)
            continue

        project = working
        break
    applied_decisions = [e for e in applied_decisions if e.id not in held | held_mutes]

    id_set = {e.id for e in applied_decisions}
    before = len(project.edit_decisions)
    project.edit_decisions = [e for e in project.edit_decisions if e.id not in id_set]
    receipts = cut_effects.complete_effect_receipts(
        published, project, [e for e in published.edit_decisions if e.id in id_set]
    )
    if receipts:
        raise ScopeChangedAtApproval.for_project(
            published, receipts, [e for e in published.edit_decisions if e.id in id_set]
        )
    project_merge.adopt_project_state(published, project)
    return before - len(project.edit_decisions)


def apply_auto_edits(project: EpisodeProject, defaults: EffectiveConfig) -> int:
    return apply_prefix_edits(
        project,
        (FILLER_REASON_PREFIX, PAUSE_REASON_PREFIX),
        config_key="tighten",
        defaults=defaults,
    )


def _touches_region(
    regions: Sequence[ClipMuteRegion | ClipOffSpeakerMuteRegion], start: float, end: float
) -> bool:
    """True when a region overlaps or abuts ``[start, end)``, so a restore could not be exact."""
    return any(spans_touch(r.start_s, r.end_s, start, end) for r in regions)


_PriorMute = tuple[str, Sequence[ClipMuteRegion | ClipOffSpeakerMuteRegion]]


def _same_source_neighbour_holds(
    neighbours: Iterable[_PriorMute], clip_id: str, start: float, end: float
) -> bool:
    """True when another clip of this recording on the track already mutes near the span.

    Restore takes the span back from every clip of the recording, so such a region would go too.
    """
    return any(
        _touches_region(regions, start, end)
        for other_id, regions in neighbours
        if other_id != clip_id
    )


def _range_candidate(
    project: EpisodeProject,
    edits: list[EditDecision],
    *,
    application_intent: CutIntent = CutIntent.PROGRAMMATIC,
    mute_ownership: MuteOwnership = MuteOwnership.ORDINARY,
    defaults: EffectiveConfig,
) -> EpisodeProject:
    published = project
    plans = [(edit, edit.exact_range) for edit in edits if edit.exact_range is not None]
    if len(plans) != len(edits) or any(not target.clips for _, target in plans):
        raise CodedValueError(
            "No audible media in this range. Select a range that contains audio.",
            code="no_audible_media",
        )
    project = _cut_copy(project)
    if any(edit.type == EditDecisionType.REMOVE for edit, _target in plans):
        project.timeline.duration_sec = max(
            project.timeline.duration_sec or 0.0,
            timeline_duration_sec(project),
            max(c.timeline_end for _edit, target in plans for c in target.clips),
        )
    off_speaker = mute_ownership is MuteOwnership.OFF_SPEAKER
    prior_mutes: dict[tuple[str, str | None], list[_PriorMute]] = {}
    if any(edit.type == EditDecisionType.MUTE for edit, _target in plans):
        for other in published.clips:
            regions = other.off_speaker_mute_regions if off_speaker else other.mute_regions
            if regions:
                prior_mutes.setdefault((other.track_id, other.source_id), []).append(
                    (other.id, regions)
                )
    operations: dict[str, list[tuple[str, EditDecisionType, RangeInterval]]] = {}
    # An edit whose write Restore could not take back exactly stays a history-only record.
    written: dict[str, dict[tuple[str, str | None, int, int], UnmuteSpan]] = {}
    inexact: set[str] = set()
    # Mutes this batch already wrote, as (edit id, clip id, track, source, off_speaker, start, end).
    batch_writes: list[tuple[str, str, str, str | None, bool, float, float]] = []
    track_ids: set[str] = set()
    clip_ids = {clip.id for clip in project.clips}
    for edit, target in plans:
        track_ids.update(c.track_id for c in target.clips)
        for clip in target.clips:
            if clip.id not in clip_ids:
                project.clips.append(clip.model_copy(deep=True))
                clip_ids.add(clip.id)
            operations.setdefault(clip.id, []).extend(
                (edit.id, edit.type, interval) for interval in target.intervals
            )
    for tid in sorted(track_ids):
        replacements: list[Clip] = []
        for original in project.clips:
            if original.track_id != tid:
                continue
            actions = operations.get(original.id)
            if not actions:
                replacements.append(original)
                continue
            clip = original.model_copy(deep=True)
            cuts: list[tuple[float, float]] = []
            regions_before_edit: dict[
                str, tuple[list[ClipMuteRegion], list[ClipOffSpeakerMuteRegion]]
            ] = {}
            for edit_id, action, interval in actions:
                a = max(interval.start, clip.timeline_start)
                b = min(interval.end, clip.timeline_end)
                if b <= a:
                    continue
                if action == EditDecisionType.MUTE:
                    mute_regions: Sequence[ClipMuteRegion | ClipOffSpeakerMuteRegion]
                    if off_speaker:
                        mute_regions = off_speaker_source_regions(clip, a, b)
                    else:
                        mute_regions = range_mute_regions(
                            clip, a, b, ClipMuteRegion, clip.mute_regions
                        )
                    for mute_region in mute_regions:
                        start_s, end_s = mute_region.start_s, mute_region.end_s
                        ordinary_before, off_speaker_before = regions_before_edit.setdefault(
                            edit_id,
                            (list(clip.mute_regions), list(clip.off_speaker_mute_regions)),
                        )
                        if isinstance(mute_region, ClipOffSpeakerMuteRegion):
                            wrote = add_off_speaker_mute(clip, mute_region)
                            same_list_before: Sequence[
                                ClipMuteRegion | ClipOffSpeakerMuteRegion
                            ] = off_speaker_before
                        else:
                            wrote = add_source_mute(clip, mute_region)
                            same_list_before = ordinary_before
                        exact = (
                            wrote
                            and not _touches_region(same_list_before, start_s, end_s)
                            and not _same_source_neighbour_holds(
                                prior_mutes.get((clip.track_id, clip.source_id), ()),
                                clip.id,
                                start_s,
                                end_s,
                            )
                        )
                        if wrote:
                            batch_writes.append(
                                (
                                    edit_id,
                                    clip.id,
                                    clip.track_id,
                                    clip.source_id,
                                    off_speaker,
                                    start_s,
                                    end_s,
                                )
                            )
                        if exact:
                            written.setdefault(edit_id, {})[
                                (
                                    clip.track_id,
                                    clip.source_id,
                                    round(start_s * 1e6),
                                    round(end_s * 1e6),
                                )
                            ] = UnmuteSpan(
                                track_id=clip.track_id,
                                source_id=clip.source_id,
                                start=start_s,
                                end=end_s,
                            )
                        else:
                            inexact.add(edit_id)
                else:
                    cuts.append((a, b))
            if not cuts:
                replacements.append(clip)
                continue
            remaining = [clip]
            for start, end in sorted(cuts):
                remaining = punch_timeline_range_from_clips(
                    remaining, start, end, defaults=defaults
                )
            replacements.extend(remaining)
        set_track_clips(project, tid, replacements)
        if not replacements:
            track = project.track_by_id(tid)
            if track is not None:
                track.timeline_empty = True
    # Restore takes a span from every clip of its recording, so two edits of one batch that
    # touch each other, on any clip, would carve each other: neither can be undone alone.
    for i, (edit_a, _c, write_track, source, off, lo, hi) in enumerate(batch_writes):
        for edit_b, _d, other_track, other_source, off_b, lo_b, hi_b in batch_writes[i + 1 :]:
            if (
                edit_a != edit_b
                and (write_track, source, off) == (other_track, other_source, off_b)
                and spans_touch(lo, hi, lo_b, hi_b)
            ):
                inexact.update((edit_a, edit_b))
    history_only_writes: dict[str, list[dict[str, Any]]] = {}
    for edit_id, _, track_id, source_id, _, start_s, end_s in batch_writes:
        if edit_id in inexact:
            span = UnmuteSpan(track_id=track_id, source_id=source_id, start=start_s, end=end_s)
            history_only_writes.setdefault(edit_id, []).append(span.model_dump(mode="json"))
    rebuild_combined(project, defaults=defaults)
    for edit, target in plans:
        spans = written.get(edit.id)
        archive_decision(
            project,
            edit,
            inverse=(
                UnmuteSource(spans=list(spans.values()))
                if spans and edit.id not in inexact and edit.type == EditDecisionType.MUTE
                else None
            ),
            operation="edit_selected_range",
            timeline_start=target.intervals[0].start,
            timeline_end=target.intervals[-1].end,
            track_ids=target.track_ids,
            params={
                "exact_range": target.model_dump(mode="json"),
                "action_id": edit.id,
                "action": "mute" if edit.type == EditDecisionType.MUTE else "cut",
                **(
                    {RANGE_MUTE_SOURCE_SPANS: history_only_writes[edit.id]}
                    if edit.id in history_only_writes
                    else {}
                ),
                **(
                    {"mute_ownership": MuteOwnership.OFF_SPEAKER.value}
                    if edit.type == EditDecisionType.MUTE
                    and mute_ownership is MuteOwnership.OFF_SPEAKER
                    else {}
                ),
            },
        )

    ids = frozenset(edit.id for edit in edits)
    held = _completed_holds(
        published,
        project,
        ids,
        defaults=defaults,
        exact_ranges={edit.id: target for edit, target in plans},
        manual_ids=frozenset(
            edit.id
            for edit in edits
            if is_human_intent(application_intent) or is_human_intent(edit.boundary_intent)
        ),
    )
    if held:
        raise ScopeChangedAtApproval.for_project(published, held, edits)
    receipts = cut_effects.complete_effect_receipts(published, project, edits)
    if receipts:
        raise ScopeChangedAtApproval.for_project(published, receipts, edits)
    return project


@batch_scope()
def apply_ranges(
    project: EpisodeProject,
    edits: list[EditDecision],
    *,
    application_intent: CutIntent = CutIntent.PROGRAMMATIC,
    mute_ownership: MuteOwnership = MuteOwnership.ORDINARY,
    defaults: EffectiveConfig,
) -> None:
    candidate = _range_candidate(
        project,
        edits,
        application_intent=application_intent,
        mute_ownership=mute_ownership,
        defaults=defaults,
    )
    project_merge.adopt_project_state(project, candidate)


@batch_scope()
def assess_offer(
    project: EpisodeProject, edit: EditDecision, *, defaults: dict[str, Any]
) -> list[CutScopeHold]:
    if edit.exact_range is not None:
        try:
            _range_candidate(project, [edit], defaults=defaults)
        except ScopeChangedAtApproval as exc:
            return list(exc.held)
        return []
    result = (
        _apply_mute_edit(project, edit, defaults=defaults)
        if edit.type is EditDecisionType.MUTE
        else _apply_source_remove(project, edit, defaults=defaults, batch=())
    )
    if isinstance(result, CutScopeHold):
        return [result]
    if isinstance(result, CutSpeechConfirmation):
        return [CutScopeHold(edit.id, (), "peer_speech")]
    return []


def assess_source_offer(
    project: EpisodeProject, edit: EditDecision, *, defaults: dict[str, Any]
) -> None:
    if edit.boundary_intent is CutIntent.HUMAN_BOUNDARIES or _pending_ops.is_non_source(edit):
        return
    holds = assess_offer(project, edit, defaults=defaults)
    reason = (edit.reason or "").partition(":acoustic_review:")[0]
    edit.reason = reason
    mode: cut_policy.CutMode = "mute" if edit.type is EditDecisionType.MUTE else "ripple"
    labels = [
        cut_safety.safety_observation_label(hold)
        for hold in holds
        if cut_policy.action_for_safety_observation(
            cut_safety.safety_observation_label(hold), mode
        ).action
        == "review"
    ]
    if labels:
        edit.review_required = True
        edit.reason = f"{reason}:acoustic_review:{','.join(dict.fromkeys(labels))}"


def resize_source_remove(
    project: EpisodeProject, saved: EditDecision, *, start: float, end: float
) -> EditDecision:
    current = cut_placement.inspect_source_remove_placement(project, saved)
    if isinstance(current, CutScopeHold):
        raise ScopeChangedAtApproval([current], {}, {saved.id: cut_label(project, saved)})
    candidate = saved.model_copy(deep=True, update={"start": start, "end": end})
    placement = cut_placement.inspect_source_remove_placement(
        project, candidate, check_witness=False
    )
    if isinstance(placement, CutScopeHold):
        raise ScopeChangedAtApproval([placement], {}, {saved.id: cut_label(project, saved)})
    expected_start = float(current[0]) + (start - saved.start)
    expected_end = float(current[1]) + (end - saved.end)
    if (
        abs(float(placement[0]) - expected_start) > 1e-6
        or abs(float(placement[1]) - expected_end) > 1e-6
    ):
        hold = CutScopeHold(saved.id, (), "source_geometry")
        raise ScopeChangedAtApproval([hold], {}, {saved.id: cut_label(project, saved)})
    candidate.source_timeline_span = RangeInterval(
        start=float(placement[0]), end=float(placement[1])
    )
    return candidate


def record_suggested_cut_speech(
    project: EpisodeProject,
    decision: EditDecision,
    *,
    defaults: EffectiveConfig,
    timeline_caches: TrackRmsCacheSet | None = None,
    timeline: SessionTimeline | None = None,
) -> None:
    """Record on a suggested session ripple the other speech it would cut.

    Programmatic approval holds that speech for trusted interactive review as changed.
    """
    if decision.type != EditDecisionType.REMOVE:
        return
    span = cut_placement.inspect_source_remove_placement(project, decision, timeline=timeline)
    if isinstance(span, CutScopeHold):
        return
    decision.cut_speech = assess_cut_speech(
        project,
        plan_ripple_delete(
            project,
            float(span[0]),
            float(span[1]),
            edited_track_ids=[_pending_ops.require_track_id(decision)],
            use_inaudible_opt=False,
            timeline=timeline,
            defaults=defaults,
        ),
        defaults=defaults,
        timeline_caches=timeline_caches,
    )


@batch_scope()
def apply_lower(
    project: EpisodeProject,
    decision: EditDecision,
    db: float = LOWER_GAIN_DB,
    *,
    application_intent: CutIntent = CutIntent.PROGRAMMATIC,
    defaults: EffectiveConfig,
) -> bool:
    published = project
    project = _cut_copy(project)
    mapped = cut_placement.inspect_source_remove_placement(
        project, decision.model_copy(update={"type": EditDecisionType.MUTE})
    )
    observation = cut_safety.SourceCutObservations(
        (TimelineSec(decision.start), TimelineSec(decision.end))
        if isinstance(mapped, CutScopeHold)
        else mapped,
        mapped if isinstance(mapped, CutScopeHold) else None,
        None,
        cut_safety.PeerObservations(None, None),
        None,
    )
    tid = _pending_ops.require_track_id(decision)
    written_spans: list[tuple[float, float]] = []
    for clip in clips_for_track(project, tid):
        if clip.source_id not in project.equivalent_source_ids(tid, decision.source_id):
            continue
        if decision.end <= clip.source_start or decision.start >= clip.source_end:
            continue
        # Only the part no mute already silences: a lowered span never reopens, trims or
        # abuts a mute (render would hold the union at the mute's gain).
        hard = [(r.start_s, r.end_s) for r in clip.mute_regions if r.gain_db is None]
        for lo, hi in subtract_intervals([(decision.start, decision.end)], hard):
            if hi - lo < 1e-3:
                continue
            region = ClipMuteRegion(
                start_s=lo,
                end_s=hi,
                fade_out_ms=LOWER_FADE_MS,
                fade_in_ms=LOWER_FADE_MS,
                gain_db=db,
            )
            if add_source_mute(clip, region) and (lo, hi) not in written_spans:
                written_spans.append((lo, hi))
    if not written_spans:
        return False
    archive_decision(
        project,
        decision,
        operation="approve_edits",
        timeline_start=observation.span[0],
        timeline_end=observation.span[1],
        track_ids=[tid],
        params={
            "scope": "track",
            "mute": True,
            "source_id": decision.source_id,
            "lowered_db": db,
            "per_track_source": {tid: [decision.start, decision.end]},
        },
        inverse=UnmuteSource(
            spans=[
                UnmuteSpan(
                    track_id=tid,
                    source_id=decision.source_id,
                    start=lo,
                    end=hi,
                )
                for lo, hi in written_spans
            ]
        ),
    )
    ids = frozenset({decision.id})
    held = _completed_holds(
        published,
        project,
        ids,
        defaults=defaults,
        observation=observation,
        mode="mute",
        manual_ids=ids
        if is_human_intent(application_intent) or is_human_intent(decision.boundary_intent)
        else frozenset(),
    )
    if held:
        return False
    receipts = cut_effects.complete_effect_receipts(published, project, [decision])
    if receipts:
        return False
    project_merge.adopt_project_state(published, project)
    return True


@batch_scope()
def apply_suggested_to_project(
    project: EpisodeProject,
    actions: dict[str, str],
    result: SuggestedActionsResult,
    *,
    application_intent: CutIntent = CutIntent.PROGRAMMATIC,
    defaults: EffectiveConfig,
) -> None:
    """Apply ``actions`` (decision id -> cut / shorten / lower / leave) to ``project`` in place.

    The caller owns the transaction, so a service call and a pipeline step each get one
    undo step.  Lowers go first (a laugh nobody talks over becomes a leave), then leaves,
    then every cut together so the speech guard sees one batch.
    """

    published = project
    # record_sound_action appends to editorial.sound_actions, which _cut_copy shares.
    project = project.model_copy(deep=True)
    by_id = {e.id: e for e in project.edit_decisions}
    cut_ids = [i for i, a in actions.items() if a in ("cut", "shorten") and i in by_id]
    done: set[str] = set()
    for edit_id in [i for i, a in actions.items() if a == "lower" and i in by_id]:
        decision = by_id[edit_id]
        peer = suggested_actions.another_speaker_over(project, decision, defaults=defaults)
        if peer is None:
            result.held.append(edit_id)  # unreadable, so neither lowered nor recorded as left
        elif not peer:
            actions[edit_id] = "leave"
            result.left_no_overlap += 1
        elif apply_lower(
            project, decision, application_intent=application_intent, defaults=defaults
        ):
            record_sound_action(project, decision, "lower")
            done.add(edit_id)
            result.applied["lower"] = result.applied.get("lower", 0) + 1
        else:
            result.held.append(edit_id)
    leave_ids = [i for i, a in actions.items() if a == "leave" and i in by_id]
    for edit_id in leave_ids:
        record_sound_action(project, by_id[edit_id], "leave")
    reject_edits(project, leave_ids)
    if leave_ids:
        result.applied["leave"] = len(leave_ids)
    project.edit_decisions = [e for e in project.edit_decisions if e.id not in done]
    if not cut_ids:
        project_merge.adopt_project_state(published, project)
        return
    before = {e.id for e in project.edit_decisions}
    stale = unplayed_pending_ids(project, set(cut_ids))
    live = [i for i in cut_ids if i not in stale]
    for edit_id in live:
        decision = by_id[edit_id]
        if decision.scope != "track" and decision.exact_range is None:
            record_suggested_cut_speech(project, decision, defaults=defaults)
    over = {i for i in live if by_id[i].cut_speech is not None}
    held: list[HeldEdit] = []
    overridden: set[str] = set()
    approve_edits(
        project,
        live,
        application_intent=application_intent,
        held_out=held,
        override_peer_holds=overridden,
        accept_leaned_on=True,
        defaults=defaults,
    )
    gone = before - {e.id for e in project.edit_decisions}
    applied_cuts = [i for i in cut_ids if i in gone]
    for action in ("cut", "shorten"):
        n = sum(1 for i in applied_cuts if actions[i] == action)
        if n:
            result.applied[action] = n
    result.cut_over_speaker = len((over | overridden) & set(applied_cuts))
    result.held.extend(h.edit_id for h in held)
    result.held.extend(i for i in cut_ids if i not in gone and i not in result.held)

    project_merge.adopt_project_state(published, project)


@batch_scope()
def apply_edit_plan(
    project: EpisodeProject,
    edits: list[dict[str, Any]],
    *,
    crossfade_ms: int = 10,
    review_required: bool = True,
    use_inaudible_opt: bool | None = None,
    defaults: EffectiveConfig,
) -> list[EditDecision]:
    from podcast_mcp.edits.transcript_cuts import add_remove_decision

    candidate = _cut_copy(project)
    created: list[EditDecision] = []
    requested: set[str] = set()
    for raw in edits:
        apply_now = bool(raw.get("applied", False))
        prior_ids = {row.id for row in candidate.edit_decisions}
        merge_ids = {
            row.id for row in candidate.edit_decisions if (row.id in requested) == apply_now
        }
        decision = add_remove_decision(
            candidate,
            str(raw["track_id"]),
            float(raw["start"]),
            float(raw["end"]),
            reason=str(raw.get("reason", "agent:plan")),
            review_required=review_required
            if raw.get("review_required") is None
            else bool(raw["review_required"]),
            crossfade_ms=int(raw.get("crossfade_ms", crossfade_ms)),
            use_inaudible_opt=raw.get("use_inaudible_opt", use_inaudible_opt),
            merge_ids=merge_ids,
            defaults=defaults,
        )
        merged = prior_ids - {row.id for row in candidate.edit_decisions}
        created = [decision if row.id in merged else row for row in created]
        created.append(decision)
        requested -= merged
        if apply_now:
            requested.add(decision.id)
    if requested:
        approve_edits(candidate, sorted(requested), defaults=defaults)
    project_merge.adopt_project_state(project, candidate)
    return [row.model_copy(update={"applied": row.id in requested}) for row in created]


def inspect_source_remove(
    project: EpisodeProject,
    edit: EditDecision,
    *,
    heard_pause_sec: float | None = None,
    audio_caches: Mapping[str, TrackAudioCache] | None = None,
    placement: tuple[TimelineSec, TimelineSec] | None = None,
    pause_air: Callable[[], SessionAir] | None = None,
    timeline: SessionTimeline | None = None,
) -> tuple[float, float] | CutScopeHold:
    """Assess final SOURCE bounds, optionally sharing pause evidence from the same project state."""
    span: tuple[TimelineSec, TimelineSec] | CutScopeHold = (
        placement
        if placement is not None
        else cut_placement.inspect_source_remove_placement(project, edit, timeline=timeline)
    )
    if isinstance(span, CutScopeHold):
        return span
    if is_pause_reason(edit.reason):
        st = timeline or SessionTimeline(project)
        loss = float(span[1] - span[0]) - (edit.replace_gap_sec or 0.0)
        if loss <= 0:
            return CutScopeHold(edit.id, (), "pause_not_shorter")
        heard = heard_pause_sec
        if heard is None:
            air = (
                pause_air()
                if pause_air is not None
                else SessionAir(project, audio_caches=audio_caches)
            )
            heard = air.silence_around(float(span[0]), float(span[1]))
        if heard is None:
            tid = _pending_ops.require_track_id(edit)
            transcript = project.transcript_for_track(tid)
            words = (
                [w for w in transcript.words if not w.suppressed and not w.ignored]
                if transcript
                else []
            )
            before = max((w.end for w in words if w.end <= edit.start), default=None)
            after = min((w.start for w in words if w.start >= edit.end), default=None)
            if before is not None and after is not None:
                heard = sum(
                    float(e - s)
                    for s, e in st.map_source_span(tid, SourceSec(before), SourceSec(after))
                )
            else:
                heard = float(span[1] - span[0])
        if pause_trim_is_imperceptible(loss, heard):
            return CutScopeHold(edit.id, (), "pause_imperceptible")
    return float(span[0]), float(span[1])


def require_requested_source_span(project: EpisodeProject, edit: EditDecision) -> None:
    placement = cut_placement.inspect_source_remove_placement(project, edit)
    if isinstance(placement, CutScopeHold):
        raise ScopeChangedAtApproval([placement], {})


def require_source_remove(
    project: EpisodeProject, edit: EditDecision, *, heard_pause_sec: float | None = None
) -> None:
    if edit.type != EditDecisionType.REMOVE or edit.exact_range is not None or edit.applied:
        return
    assessment = inspect_source_remove(project, edit, heard_pause_sec=heard_pause_sec)
    if isinstance(assessment, CutScopeHold):
        raise ScopeChangedAtApproval([assessment], {}, {edit.id: cut_label(project, edit)})

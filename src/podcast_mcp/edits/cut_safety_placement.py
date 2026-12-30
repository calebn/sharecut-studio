"""Placement verification and safety-action policy helpers for cut_safety."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, TypeAlias

from podcast_mcp.edits.cut_effects import PadEffect, pause_edge_clips
from podcast_mcp.edits.cut_placement import CutRejected, CutScopeHold
from podcast_mcp.edits.cut_policy import (
    SAFETY_LABELS,
    CutMode,
    action_for_safety_observation,
    edit_time_behavior,
)
from podcast_mcp.edits.range_target import resolve_range
from podcast_mcp.edits.ripple import RippleRemoval
from podcast_mcp.edits.speech_energy_guard import SpeechEnergyGuardResult
from podcast_mcp.edits.timeline_ops import LaneSample
from podcast_mcp.engines import speaker_id
from podcast_mcp.engines.room_tone_pick import OwnQuietSample
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import Clip, CutSpeech, EpisodeProject, Track
from podcast_mcp.models.editorial import ExactRangeTarget
from podcast_mcp.util.timebase import TimelineSec

if TYPE_CHECKING:
    from podcast_mcp.edits.timeline_ops import PauseEdgeFade


@dataclass(frozen=True)
class ResolvedCutScope:
    cause: Literal["session_clear", "intentional_track", "peer_speech", "speaker_bleed"]
    guard: SpeechEnergyGuardResult | None = None

    @property
    def scope(self) -> Literal["session", "track"]:
        scopes: dict[str, Literal["session", "track"]] = {
            "session_clear": "session",
            "intentional_track": "track",
            "peer_speech": "track",
            "speaker_bleed": "track",
        }
        return scopes[self.cause]


@dataclass(frozen=True)
class CutScopeUnavailable:
    """Peer assessment failed without selecting an executable cut scope."""


CutScopeResolution: TypeAlias = ResolvedCutScope | CutScopeUnavailable


@dataclass(frozen=True)
class SpeakerScopeSnapshot:
    """Speaker profiles and their config, loaded once for a run of cut-scope checks."""

    profiles: Mapping[str, Any]
    config: Any
    # Roles scored in one analysis pass, shared with the bleed guard so a window is embedded once.
    role_memo: speaker_id.RoleMemo | None = field(default=None, compare=False)


@dataclass(frozen=True)
class PeerObservations:
    mapped: CutScopeResolution | None
    removed: CutSpeech | None


@dataclass(frozen=True)
class HeldPause:
    effects: tuple[PauseEdgeFade, ...]
    heard_pause: float
    peer_observation_span: tuple[float, float]


@dataclass(frozen=True)
class SourceCutObservations:
    span: tuple[TimelineSec, TimelineSec]
    placement: CutScopeHold | None
    pause: HeldPause | CutRejected | None
    peers: PeerObservations
    removal: RippleRemoval | None


def _check_observation_placement(
    candidate: EpisodeProject,
    edit_id: str,
    observation: SourceCutObservations | None,
) -> CutScopeHold | None:
    if observation is None:
        return None
    if observation.placement is not None:
        return observation.placement
    if isinstance(observation.pause, HeldPause) and any(
        len(pause_edge_clips(candidate, edge)) != 1 for edge in observation.pause.effects
    ):
        return CutScopeHold(edit_id, (), "source_geometry", detail="pause_effect_geometry")
    if isinstance(observation.pause, CutRejected) and observation.pause.skip == "source_geometry":
        return CutScopeHold(edit_id, (), "source_geometry")
    return None


def _check_unclipped_track_materialization(
    before: EpisodeProject,
    candidate: EpisodeProject,
    edit_id: str,
    timeline: SessionTimeline,
) -> CutScopeHold | None:
    for original_track in before.tracks:
        current_track = candidate.track_by_id(original_track.id)
        if not (
            not original_track.timeline_empty
            and original_track.media
            and not any(c.track_id == original_track.id for c in before.clips)
            and (
                any(c.track_id == original_track.id for c in candidate.clips)
                or bool(current_track and current_track.timeline_empty)
            )
        ):
            continue
        if timeline.origin_placement_lanes(
            original_track.id, TimelineSec(-math.inf), TimelineSec(math.inf)
        ) - {original_track.id}:
            return CutScopeHold(edit_id, (original_track.id,), "source_geometry")
        duration = original_track.media.duration_sec
        if duration is None or not math.isfinite(duration) or duration <= 0:
            return CutScopeHold(edit_id, (), "media_extent_unavailable")
    return None


def _check_clip_fill_bindings(
    candidate: EpisodeProject,
    track: Track,
    clip: Clip,
    edit_id: str,
    *,
    sources_by_id: Mapping[str, Any] | None = None,
) -> CutScopeHold | None:
    for region in clip.mute_regions:
        if region.fill is None:
            continue
        fill_source = (
            (
                sources_by_id.get(region.fill.source_id)
                if sources_by_id is not None
                else candidate.source_by_id(region.fill.source_id)
            )
            if region.fill.source_id is not None
            else track.media
        )
        if fill_source is None or (
            fill_source.duration_sec is not None
            and region.fill.end_s > fill_source.duration_sec + 1e-6
        ):
            return CutScopeHold(edit_id, (), "source_geometry", detail="fill_binding")
    return None


def _clip_bounds_valid(clip: Clip) -> bool:
    isfinite = math.isfinite
    s0 = clip.source_start
    s1 = clip.source_end
    t0 = clip.timeline_start
    fi = clip.fade_in_ms
    fo = clip.fade_out_ms
    return (
        isfinite(s0)
        and isfinite(s1)
        and isfinite(t0)
        and isfinite(fi)
        and isfinite(fo)
        and s0 >= 0
        and s1 > s0
        and t0 >= 0
        and fi >= 0
        and fo >= 0
    )


def _check_clip_invariants(
    before: EpisodeProject,
    candidate: EpisodeProject,
    edit_id: str,
) -> CutScopeHold | None:
    seen: set[str] = set()
    before_by_id: dict[str, Clip] = {}
    for old in before.clips:
        before_by_id.setdefault(old.id, old)
    tracks_by_id = {t.id: t for t in candidate.timeline.tracks}
    sources_by_id = {s.id: s for s in candidate.sources}
    for clip in candidate.clips:
        track = tracks_by_id.get(clip.track_id)
        source = (
            sources_by_id.get(clip.source_id)
            if clip.source_id is not None
            else track.media
            if track
            else None
        )
        if track is None or (clip.source_id is not None and source is None) or clip.id in seen:
            return CutScopeHold(edit_id, (), "source_geometry", detail="clip_identity")
        seen.add(clip.id)
        original = before_by_id.get(clip.id)
        if original is not None and (
            clip.track_id != original.track_id or clip.source_id != original.source_id
        ):
            return CutScopeHold(edit_id, (), "source_geometry", detail="clip_recording_identity")
        if not _clip_bounds_valid(clip):
            return CutScopeHold(edit_id, (), "source_geometry")
        if (
            source
            and source.duration_sec is not None
            and clip.source_end > source.duration_sec + 1e-6
        ):
            return CutScopeHold(edit_id, (), "source_geometry", detail="recording_extent")
        if (
            clip.mute_regions
            and (
                fill_hold := _check_clip_fill_bindings(
                    candidate, track, clip, edit_id, sources_by_id=sources_by_id
                )
            )
            is not None
        ):
            return fill_hold
    return None


def _check_pad_placements(
    candidate: EpisodeProject,
    observation: SourceCutObservations | None,
    pads: Sequence[PadEffect],
) -> CutScopeHold | None:
    for effect in pads:
        plan = effect.plan
        if (
            observation is None
            or plan.at_time < float(observation.span[0]) - 1e-6
            or plan.at_time > float(observation.span[1]) + 1e-6
        ):
            return CutScopeHold(effect.edit_id, (), "source_geometry", detail="pad_hull")
        clips = [clip for clip in candidate.clips if clip.id in effect.clip_ids]
        if len(clips) != len(effect.clip_ids):
            return CutScopeHold(effect.edit_id, (), "source_geometry", detail="pad_placement")
        for lane in plan.lanes:
            if not isinstance(lane, LaneSample):
                continue
            selected = lane.selection
            start, end, source_id = (
                (selected.sample.start, selected.sample.end, None)
                if isinstance(selected, OwnQuietSample)
                else (selected.start, selected.end, selected.source_id)
            )
            tiles = sorted(
                (clip for clip in clips if clip.track_id == lane.track_id),
                key=lambda clip: clip.timeline_start,
            )
            cursor = plan.at_time
            for tile in tiles:
                if (
                    tile.source_id != source_id
                    or tile.source_start < start - 1e-6
                    or tile.source_end > end + 1e-6
                    or abs(tile.timeline_start - cursor) > 1e-6
                ):
                    return CutScopeHold(
                        effect.edit_id, (), "source_geometry", detail="pad_source_binding"
                    )
                cursor = tile.timeline_end
            if abs(cursor - plan.at_time - plan.seconds) > 1e-6:
                return CutScopeHold(effect.edit_id, (), "source_geometry", detail="pad_coverage")
    return None


def run_complete_effect_placement(
    before: EpisodeProject,
    candidate: EpisodeProject,
    edit_id: str,
    observation: SourceCutObservations | None = None,
    pads: Sequence[PadEffect] = (),
    exact_range: ExactRangeTarget | None = None,
    *,
    timeline_cls: Callable[[EpisodeProject], SessionTimeline] = SessionTimeline,
) -> CutScopeHold | None:
    if exact_range is not None:
        resolve_range(before, exact_range)
    if (obs_hold := _check_observation_placement(candidate, edit_id, observation)) is not None:
        return obs_hold
    timeline = timeline_cls(before)
    if (
        mat_hold := _check_unclipped_track_materialization(before, candidate, edit_id, timeline)
    ) is not None:
        return mat_hold
    old_tracks = {track.id: track for track in before.tracks}
    if (
        {track.id for track in candidate.tracks} != old_tracks.keys()
        or any(track.media != old_tracks[track.id].media for track in candidate.tracks)
        or any(candidate.source_by_id(source.id) != source for source in before.sources)
    ):
        return CutScopeHold(edit_id, (), "source_geometry", detail="recording_identity")
    if (clip_hold := _check_clip_invariants(before, candidate, edit_id)) is not None:
        return clip_hold
    return _check_pad_placements(candidate, observation, pads)


def safety_observation_label(hold: CutScopeHold) -> str:
    if hold.detail in SAFETY_LABELS:
        return hold.detail
    if hold.detail and hold.detail.startswith("breath"):
        return "breath_edge"
    if hold.reason == "acoustic_edge" and hold.detail and "breath" in hold.detail:
        return "breath_edge"
    return hold.reason


def hold_is_overridable(hold: CutScopeHold) -> bool:
    """Whether the owner's audio-check override can clear this hold (an audio-quality or
    cut-position check, not a project-integrity one)."""
    return action_for_safety_observation(safety_observation_label(hold), "ripple").acoustic_override


def apply_safety_actions(
    project: EpisodeProject,
    holds: Sequence[CutScopeHold],
    *,
    manual_ids: frozenset[str] = frozenset(),
    mode: CutMode | None = None,
) -> list[CutScopeHold]:
    decisions = {edit.id: edit for edit in project.edit_decisions}
    retained: list[CutScopeHold] = []
    for hold in holds:
        edit = decisions.get(hold.edit_id)
        actual_mode = mode or (edit_time_behavior(edit) if edit is not None else "ripple")
        policy = action_for_safety_observation(safety_observation_label(hold), actual_mode)
        if policy.action != "review":
            continue
        if hold.edit_id in manual_ids and policy.acoustic_override:
            continue
        retained.append(hold)
    return retained

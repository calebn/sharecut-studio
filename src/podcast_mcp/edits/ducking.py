"""Pure ducking target selection and envelope planning."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from podcast_mcp.engines.duck_dips import has_own_dips, read_dips, with_settings
from podcast_mcp.engines.ducking import (
    DEFAULT_ATTACK_SEC,
    DEFAULT_HOLD_SEC,
    DEFAULT_MIN_GAP_SEC,
    DEFAULT_MIN_SPEECH_SEC,
    DEFAULT_RELEASE_SEC,
    DuckingParams,
    DuckingPlan,
    EnvPoint,
    a_voice_is_muted,
    dialogue_activity,
    dialogue_sources,
    lane_transcripts,
    plan_envelope,
    plan_token,
    restore_base,
    unread_ranges,
)
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.models import EpisodeProject, TrackRole
from podcast_mcp.models.pending_ops import ENVELOPE_POINTS_MAX
from podcast_mcp.segments.store import SegmentStore
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.tracks import track_has_audio

_AUTO_ROLES = frozenset({TrackRole.MUSIC})


class _DuckFlag(Protocol):
    duck_under_dialogue: bool


class SegmentLibrary(Protocol):
    def get(self, segment_id: str, version: int | None = None) -> _DuckFlag: ...


@dataclass
class DuckingTrackPlan:
    track_id: str
    plan: DuckingPlan
    current: list[EnvPoint]

    @property
    def changed(self) -> bool:
        return self.plan.points != self.current

    def summary(self, *, with_points: bool) -> Mapping[str, Any]:
        out: dict[str, Any] = {
            "track_id": self.track_id,
            "changed": self.changed,
            "regions": len(self.plan.regions),
            "points": len(self.plan.points),
            "generated": self.plan.generated,
            "lowered_user_points": self.plan.lowered,
            "replaced_generated": self.plan.replaced_generated,
            "kept_user_points": self.plan.kept_user_points,
            "coarsened": self.plan.coarsened,
            "min_gap_sec": self.plan.min_gap_sec,
        }
        if with_points:
            out["speech_regions"] = [[s, e] for s, e in self.plan.regions]
            out["envelope"] = [p._asdict() for p in self.plan.points]
        return out


@dataclass
class DuckingPlans:
    depth_db: float
    dialogue_track_ids: list[str]
    tracks: list[DuckingTrackPlan]
    warnings: list[str] = field(default_factory=list)

    @property
    def token(self) -> str:
        return plan_token({t.track_id: t.plan.points for t in self.tracks})

    @property
    def changed(self) -> bool:
        return any(t.changed for t in self.tracks)

    def envelopes(self) -> Mapping[str, list[dict[str, Any]]]:
        return {t.track_id: [p._asdict() for p in t.plan.points] for t in self.tracks}

    def result(self, *, with_points: bool) -> Mapping[str, Any]:
        return {
            "plan_token": self.token,
            "depth_db": self.depth_db,
            "dialogue_track_ids": self.dialogue_track_ids,
            "tracks": [t.summary(with_points=with_points) for t in self.tracks],
            "warnings": self.warnings,
        }


def _explicit_targets(project: EpisodeProject, track_ids: Sequence[str]) -> list[str]:
    out: list[str] = []
    for track_id in dict.fromkeys(track_ids):
        track = project.track_by_id(track_id)
        if track is None:
            raise CodedValueError(
                f"Track {track_id!r} does not exist, so it cannot be ducked.",
                code="ducking_unknown_track",
            )
        if track.role == TrackRole.DIALOGUE:
            raise CodedValueError(
                f"Track {track_id!r} is a dialogue track. Ducking lowers music and sound "
                "tracks under speech, never the speech itself.",
                code="ducking_dialogue_target",
            )
        out.append(track_id)
    return out


def _segment_tracks(
    project: EpisodeProject,
    store: SegmentLibrary | None,
    warnings: list[str],
    skip: frozenset[str] = frozenset(),
) -> list[str]:
    wanted: dict[str, bool] = {}
    library: SegmentLibrary | None = store
    found: list[str] = []
    for track in project.tracks:
        if track.role == TrackRole.DIALOGUE or track.muted or track.id in skip:
            continue
        for clip in project.clips:
            ref = clip.segment_ref
            if clip.track_id != track.id or ref is None:
                continue
            key = f"{ref.segment_id}@{ref.version}"
            if key not in wanted:
                library = library or SegmentStore()
                try:
                    wanted[key] = library.get(ref.segment_id, ref.version).duck_under_dialogue
                except (CodedValueError, OSError) as exc:
                    wanted[key] = False
                    warnings.append(
                        f"Segment {ref.segment_id} version {ref.version} on track "
                        f"{track.id!r} could not be read from the library ({exc}), so its "
                        "duck-under-dialogue setting was not applied."
                    )
            if wanted[key]:
                found.append(track.id)
                break
    return found


def select_targets(
    project: EpisodeProject,
    track_ids: Sequence[str] | None,
    warnings: list[str],
    store: SegmentLibrary | None = None,
) -> list[str]:
    if track_ids is not None:
        return _explicit_targets(project, track_ids)
    music = [
        t.id
        for t in project.tracks
        if t.role in _AUTO_ROLES and not t.muted and track_has_audio(project, t)
    ]
    segments = _segment_tracks(project, store, warnings, frozenset(music))
    chosen = list(dict.fromkeys([*music, *segments]))
    if not chosen:
        raise CodedValueError(
            "No music track, music segment lane or duck-under-dialogue segment track to duck. "
            "Name the tracks with track_ids.",
            code="ducking_no_targets",
        )
    return chosen


def _envelope_points(project: EpisodeProject, track_id: str) -> list[EnvPoint]:
    envelope = project.volume_envelope_for(track_id)
    if envelope is None:
        return []
    return [EnvPoint(p.id, p.time, p.value) for p in envelope.points]


def _only_dips_to_remove(
    project: EpisodeProject, targets: Sequence[str], sources: Sequence[str]
) -> bool:
    """Whether nobody is heard speaking any more, while dips from before still play.

    Speech that has no transcript is heard, so a project that waits for one keeps them.
    """
    if any(unread_ranges(project, track_id) for track_id in sources):
        return False
    current = [_envelope_points(project, track_id) for track_id in targets]
    return any(restore_base(points)[0] != points for points in current)


def plan_ducking(
    project: EpisodeProject,
    payload: Mapping[str, Any],
    defaults: Mapping[str, Any],
    store: SegmentLibrary | None = None,
) -> DuckingPlans:
    warnings: list[str] = []
    targets = select_targets(project, payload.get("track_ids"), warnings, store)
    sources = dialogue_sources(project, payload.get("dialogue_track_ids"))
    depth = payload.get("depth_db")
    removes = depth is not None and float(depth) >= 0.0
    if (
        not removes
        and not any(
            transcript.words
            for track_id in sources
            for _, transcript in lane_transcripts(project, track_id)
        )
        and not _only_dips_to_remove(project, targets, sources)
    ):
        raise CodedValueError(
            "No dialogue transcript to read speech from, so there is nothing to duck under. "
            "Transcribe the dialogue tracks first, or unmute them.",
            code="ducking_no_dialogue_activity",
        )
    params = DuckingParams(
        depth_db=float(defaults["mix"]["music_under_vo_db"] if depth is None else depth),
        attack_sec=float(payload.get("attack_sec", DEFAULT_ATTACK_SEC)),
        hold_sec=float(payload.get("hold_sec", DEFAULT_HOLD_SEC)),
        release_sec=float(payload.get("release_sec", DEFAULT_RELEASE_SEC)),
        min_gap_sec=float(payload.get("min_gap_sec", DEFAULT_MIN_GAP_SEC)),
        min_speech_sec=float(payload.get("min_speech_sec", DEFAULT_MIN_SPEECH_SEC)),
    )
    params.check()
    spans = dialogue_activity(project, sources)
    duration = timeline_duration_sec(project)
    keep_lost = a_voice_is_muted(project)
    tracks: list[DuckingTrackPlan] = []
    for track_id in targets:
        current = _envelope_points(project, track_id)
        plan = plan_envelope(
            spans, current, params, duration, ENVELOPE_POINTS_MAX, keep_lost=keep_lost
        )
        # A ducked bed that is away from the speech for now is still to be ducked when it is back.
        away = bool(spans) and has_own_dips(current) and not has_own_dips(plan.points)
        if params.depth_db < 0 and (away or read_dips(plan.points) is not None):
            plan = replace(plan, points=with_settings(plan.points, params))
        tracks.append(DuckingTrackPlan(track_id, plan, current))
    return DuckingPlans(params.depth_db, sources, tracks, warnings)

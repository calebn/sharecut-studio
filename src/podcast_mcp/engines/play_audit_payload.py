"""Track, media, hole-tone, and proxy payload builders for play audit fingerprints."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines import audio_identity as identity
from podcast_mcp.engines.clips_ops import (
    MuteIndex,
    clips_for_track,
    crossfade_borrow_sec,
    mute_index,
)
from podcast_mcp.engines.debleed_pipeline import debleed_payload
from podcast_mcp.engines.dragged_clips import carried_debleed
from podcast_mcp.engines.media_probe import has_several_audio_streams
from podcast_mcp.engines.mute_regions import (
    IgnoredWordRegions,
    ignored_word_regions,
    mute_regions_payload,
)
from podcast_mcp.engines.ranges import SPAN_EPS_S
from podcast_mcp.engines.timed_pieces import expand_timed_clips
from podcast_mcp.engines.track_placement import shell_micro_fade_ms
from podcast_mcp.engines.varispeed import timing_hash_payload
from podcast_mcp.models import AutomationEnvelope, Clip, EpisodeProject, FadeCurve, Track
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.project_state import FileRevision


class HoleRoomToneFn(Protocol):
    """Callback resolving a track's hole room-tone identity."""

    def __call__(
        self, project: EpisodeProject, track_id: str, *, stable: bool = False
    ) -> dict[str, Any] | None: ...


class MediaIdentityFn(Protocol):
    """Callback resolving selected media identity for a track or clip."""

    def __call__(
        self,
        project: EpisodeProject,
        track: Track | None,
        clip: Clip | None = None,
        *,
        stable: bool = False,
    ) -> dict[str, Any]: ...


class FileStampLike(Protocol):
    """Structural type for file stamp objects passed to ``build_proxy_render_hash``."""

    @property
    def size(self) -> int: ...

    @property
    def mtime_ns(self) -> int: ...


def envelope_audio_payload(envelope: AutomationEnvelope | None) -> dict[str, Any] | None:
    """Describe audible envelope state without editorial point identities."""
    if envelope is None:
        return None
    return {
        "track_id": envelope.track_id,
        "parameter": envelope.parameter,
        "points": [{"time": point.time, "value": point.value} for point in envelope.points],
    }


def _set_clip_audio_fields(clip_payload: dict[str, Any], clip: Clip) -> None:
    if not clip.auto_reduction:
        clip_payload["auto_reduction"] = False
    if clip.gain_db:
        clip_payload["gain_db"] = clip.gain_db
    if clip.fade_in_curve is not FadeCurve.LINEAR:
        clip_payload["fade_in_curve"] = clip.fade_in_curve.value
    if clip.fade_out_curve is not FadeCurve.LINEAR:
        clip_payload["fade_out_curve"] = clip.fade_out_curve.value


def _clip_audio_payload(
    project: EpisodeProject,
    clip: Clip,
    previous: Clip | None,
    media: dict[str, Any],
    *,
    mutes: MuteIndex,
    hole_joins: set[str],
    ignored_lookup: IgnoredWordRegions,
    defaults: EffectiveConfig,
    stable: bool,
) -> dict[str, Any]:
    clip_payload: dict[str, Any] = {
        "source_id": clip.source_id,
        "media": media,
        "source_start": clip.source_start,
        "source_end": clip.source_end,
        "timeline_start": clip.timeline_start,
        "fade_in_ms": clip.fade_in_ms,
        "fade_out_ms": clip.fade_out_ms,
        "join_in_mode": clip.join_in_mode.value,
        "mute_regions": mute_regions_payload(clip.mute_regions),
    }
    _set_clip_audio_fields(clip_payload, clip)
    borrow = crossfade_borrow_sec(project, previous, clip, mutes) if previous is not None else 0.0
    if borrow > 0:
        clip_payload["join_borrow_sec"] = borrow
        if previous is not None and previous.timeline_end - clip.timeline_start > SPAN_EPS_S:
            clip_payload["join_overlap_clock"] = 1
    if clip.id in hole_joins:
        clip_payload["join_after_hole"] = 1
    if clip.timing is not None:
        # Only while set (drift only when nonzero), so older hashes stay valid. `method`
        # and `evidence` are provenance; they change no sample.
        clip_payload.update(timing_hash_payload(clip.timing, stable=stable))
        clip_payload["micro_fade_ms"] = shell_micro_fade_ms([clip], defaults)
    if clip.bleed_restore is not None:
        clip_payload["bleed_restore"] = clip.bleed_restore.model_dump(mode="json")
    if ignored_lookup.raw_for_source(clip.track_id, clip.source_id) and (
        ignored_regions := mute_regions_payload(ignored_lookup.for_clip(clip))
    ):
        clip_payload["ignored_words"] = ignored_regions
    return clip_payload


def _track_edits_payload(
    project: EpisodeProject, track_id: str, *, stable: bool
) -> list[dict[str, Any]]:
    return [
        {
            **({} if stable else {"id": e.id}),
            "start": e.start,
            "end": e.end,
            "type": e.type.value,
            "applied": e.applied,
        }
        for e in project.edit_decisions
        if e.track_id == track_id and e.applied
    ]


def _track_clips_payload(
    project: EpisodeProject,
    track_id: str,
    track: Track | None,
    *,
    defaults: EffectiveConfig,
    stable: bool,
    media_identity_fn: MediaIdentityFn,
) -> tuple[list[Clip], list[dict[str, Any]]]:
    clips: list[dict[str, Any]] = []
    ignored_lookup = ignored_word_regions(project)
    mutes = mute_index(project)
    media_by_source: dict[str | None, dict[str, Any]] = {}
    previous: Clip | None = None
    track_clips = clips_for_track(project, track_id)
    hole_joins = clips_with_hole_blend(project, track_clips, mutes, defaults)
    for c in track_clips:
        if c.source_id not in media_by_source:
            media_by_source[c.source_id] = media_identity_fn(project, track, c, stable=stable)
        clips.append(
            _clip_audio_payload(
                project,
                c,
                previous,
                media_by_source[c.source_id],
                mutes=mutes,
                hole_joins=hole_joins,
                ignored_lookup=ignored_lookup,
                defaults=defaults,
                stable=stable,
            )
        )
        previous = c
    return track_clips, clips


def build_track_audio_payload(
    project: EpisodeProject,
    track_id: str,
    *,
    defaults: EffectiveConfig,
    stable: bool = False,
    render_rev: int,
    restore_rev: int,
    hole_room_tone_fn: HoleRoomToneFn,
    media_identity_fn: MediaIdentityFn,
    media_revision_fn: Callable[[Path], FileRevision | None],
) -> dict[str, Any]:
    """A track's render inputs; ``stable`` drops revisions, edit ids, file stamps and absolute paths."""
    track = project.track_by_id(track_id)
    chain = next((c for c in project.processing_chains if c.track_id == track_id), None)
    env = project.volume_envelope_for(track_id)
    edits = _track_edits_payload(project, track_id, stable=stable)
    track_clips, clips = _track_clips_payload(
        project,
        track_id,
        track,
        defaults=defaults,
        stable=stable,
        media_identity_fn=media_identity_fn,
    )
    payload: dict[str, Any] = {
        **({} if stable else {"render_rev": render_rev}),
        "track_id": track_id,
        "timeline_empty": bool(track and track.timeline_empty),
        "gain_db": track.gain_db if track else 0.0,
        # Stems never bake the mix mute (the mix step skips muted tracks). The
        # key stays, always false, so stem hashes written before it stay valid.
        "muted": False,
        "edits": edits,
        "clips": clips,
        "media": media_identity_fn(project, track, stable=stable) if not clips else None,
        "chain": chain.model_dump() if chain else None,
        "envelope": envelope_audio_payload(env),
    }
    curve = str(defaults.get("render", {}).get("crossfade_curve", "tri"))
    if curve != "tri" and any(
        "join_borrow_sec" in clip or "join_after_hole" in clip for clip in clips
    ):
        # Only a blending join renders through ``acrossfade``, and only off the default
        # curve, so stems hashed before the curve was read stay valid (#4922).
        payload["crossfade_curve"] = curve
    if any("timing" in clip for clip in clips) and (
        hole_tone := hole_room_tone_fn(project, track_id, stable=stable)
    ):
        # Only a timing hole reads the pool or the bed, and only while one exists, so
        # stems hashed before either was a key input stay valid.
        payload["hole_room_tone"] = hole_tone
        if any(
            c.timing and any(step.delta_sec > 0 for step in c.timing.steps) for c in track_clips
        ):
            payload["hole_room_tone_clock"] = 1
    if track is not None and track.gate_fill is not None:
        from podcast_mcp.engines.gate_fill import gate_fill_payload

        # Only while set, so stems hashed before gate fill existed stay valid.
        payload["gate_fill"] = (
            identity.stable_gate_fill_payload(project, track)
            if stable
            else gate_fill_payload(project, track)
        )
    debleed = identity.stable_debleed_payload if stable else debleed_payload
    if track is not None and (track.debleed is not None or track.debleed_disabled):
        payload["debleed"] = debleed(project, track)
    if track is not None and (carried := carried_debleed(project, track, track_clips, debleed)):
        payload["carried_debleed"] = carried
    if any(c.auto_reduction and c.bleed_restore is not None for c in track_clips):
        paths = identity.restore_media_paths(project, track_id, defaults=defaults)
        payload["bleed_restore_policy"] = {
            "revision": restore_rev,
            "media": identity.stable_media_map(project, paths)
            if stable
            else {str(path): media_revision_fn(path) for path in paths},
        }
    return payload


def build_hole_room_tone_identity(
    project: EpisodeProject,
    track_id: str,
    *,
    stable: bool = False,
    media_revision_fn: Callable[[Path], FileRevision | None],
) -> dict[str, Any] | None:
    """The room-tone pool and recorded bed a timing hole of ``track_id`` fills from, None
    when it has neither."""
    from podcast_mcp.engines.room_tone_pool import room_tone_pool_digest
    from podcast_mcp.engines.room_tone_recorded_bed import room_tone_source_id
    from podcast_mcp.util.workspace_paths import resolve_under_workspace

    track = project.track_by_id(track_id)
    bed: dict[str, Any] | None = None
    if track is not None and track.room_tone is not None:
        bed = {"duration_sec": track.room_tone.duration_sec, "path": None, "revision": None}
        source = project.source_by_id(room_tone_source_id(track_id))
        if source is not None:
            try:
                path = resolve_under_workspace(project, source.path)
            except ValueError:
                bed["path"] = source.path
            else:
                bed.update(
                    identity.stable_media_identity(project, path)
                    if stable
                    else {"path": str(path), "revision": media_revision_fn(path)}
                )
    pool = room_tone_pool_digest(project, track_id)
    return {"pool": pool, "bed": bed} if pool or bed else None


def clips_with_hole_blend(
    project: EpisodeProject, clips: list[Clip], mutes: MuteIndex, defaults: EffectiveConfig
) -> set[str]:
    """Ids of timed clips whose step hole is directly followed by a borrowing blend.

    A render blends that body into the clip before the hole, which the whole-clip
    ``join_borrow_sec`` cannot see, so these lanes re-render without a global revision bump.
    """
    if not any(c.timing is not None for c in clips):
        return set()
    try:
        expanded, holes = expand_timed_clips(
            clips, micro_fade_ms=shell_micro_fade_ms(clips, defaults)
        )
    except CodedValueError:
        return set()
    return {
        expanded[index].id
        for index in holes
        if crossfade_borrow_sec(project, expanded[index], expanded[index + 1], mutes) > 0
    }


def build_selected_media_identity(
    project: EpisodeProject,
    track: Track | None,
    clip: Clip | None = None,
    *,
    stable: bool = False,
    media_revision_fn: Callable[[Path], FileRevision | None],
) -> dict[str, Any]:
    """Resolve media path and revision (or stable identity) for a track or clip."""
    from podcast_mcp.engines.clip_sources import resolve_clip_audio_path
    from podcast_mcp.util.tracks import track_audio_path

    if track is None:
        return {"path": None, "revision": None}
    try:
        path = (
            resolve_clip_audio_path(project, track, clip)
            if clip is not None
            else track_audio_path(project, track.id)
        )
        extra = {"audio_stream": 0} if has_several_audio_streams(path) else {}
        if stable:
            source_id = getattr(clip, "source_id", None)
            return {**identity.stable_media_identity(project, path, source_id=source_id), **extra}
        return {"path": str(path), "revision": media_revision_fn(path), **extra}
    except (ValueError, OSError) as exc:
        return {"unresolved": type(exc).__name__, "source_id": getattr(clip, "source_id", None)}


def build_proxy_render_hash(
    project: EpisodeProject,
    track_id: str,
    *,
    defaults: EffectiveConfig,
    stamp_fn: Callable[[Path], FileStampLike],
    digest_fn: Callable[[str], str],
) -> str:
    """16-hex fingerprint of FX source-clock render inputs."""
    from podcast_mcp.util.tracks import track_audio_path

    track = project.track_by_id(track_id)
    chain = next((c for c in project.processing_chains if c.track_id == track_id), None)
    media_identity: dict[str, Any] | None = None
    try:
        src = track_audio_path(project, track_id)
        if src.is_file():
            stamp = stamp_fn(src)
            media_identity = {
                "name": src.name,
                "size": stamp.size,
                "mtime_ns": stamp.mtime_ns,
                **({"audio_stream": 0} if has_several_audio_streams(src) else {}),
            }
        else:
            media_identity = {"name": src.name, "size": None, "mtime_ns": None}
    except ValueError:
        media_identity = None
    payload: dict[str, Any] = {
        "track_id": track_id,
        "media": media_identity,
        "chain": chain.model_dump() if chain else None,
        "stream": "0:a:0",
    }
    if track is not None and (track.debleed is not None or track.debleed_disabled):
        payload["debleed"] = debleed_payload(project, track)
    _ = defaults
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return digest_fn(raw)

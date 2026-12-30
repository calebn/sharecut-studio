"""Track, media, hole-tone, and proxy payload builders for play audit fingerprints."""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines import audio_identity as identity
from podcast_mcp.engines.clips_ops import (
    MuteIndex,
    clips_for_track_readonly,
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
from podcast_mcp.models import (
    AutomationEnvelope,
    Clip,
    ClipJoinMode,
    EpisodeProject,
    FadeCurve,
    Track,
)
from podcast_mcp.util.batch_scope import frozen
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


_LINEAR = FadeCurve.LINEAR
_CROSSFADE = ClipJoinMode.CROSSFADE
_JOIN_MODE_VALUE: dict[ClipJoinMode, str] = {mode: mode.value for mode in ClipJoinMode}
_JOIN_MODE_STR: dict[ClipJoinMode, str] = {mode: json.dumps(mode.value) for mode in ClipJoinMode}
_FADE_CURVE_VALUE: dict[FadeCurve, str] = {curve: curve.value for curve in FadeCurve}
_SENTINEL = object()
_ISFINITE = math.isfinite
_JSON_DUMPS = json.dumps


def _scalar_json_str(value: Any) -> str:
    value_type = type(value)
    if (value_type is float and _ISFINITE(value)) or value_type is int:
        return repr(value)
    return _JSON_DUMPS(value, separators=(",", ":"))


def _fast_clip_json(clip: Clip, join_str: str, media_str: str, sid_str: str) -> str:
    fi = clip.fade_in_ms
    fo = clip.fade_out_ms
    se = clip.source_end
    ss = clip.source_start
    ts = clip.timeline_start
    if (
        ((type(fi) is float and _ISFINITE(fi)) or type(fi) is int)
        and ((type(fo) is float and _ISFINITE(fo)) or type(fo) is int)
        and ((type(se) is float and _ISFINITE(se)) or type(se) is int)
        and ((type(ss) is float and _ISFINITE(ss)) or type(ss) is int)
        and ((type(ts) is float and _ISFINITE(ts)) or type(ts) is int)
    ):
        return (
            f'{{"fade_in_ms":{fi!r},"fade_out_ms":{fo!r},"join_in_mode":{join_str},'
            f'"media":{media_str},"mute_regions":[],"source_end":{se!r},'
            f'"source_id":{sid_str},"source_start":{ss!r},"timeline_start":{ts!r}}}'
        )
    return (
        f'{{"fade_in_ms":{_scalar_json_str(fi)},"fade_out_ms":{_scalar_json_str(fo)},'
        f'"join_in_mode":{join_str},"media":{media_str},"mute_regions":[],'
        f'"source_end":{_scalar_json_str(se)},"source_id":{sid_str},'
        f'"source_start":{_scalar_json_str(ss)},"timeline_start":{_scalar_json_str(ts)}}}'
    )


@dataclass(slots=True)
class _SourceLookupCache:
    ignored_lookup: IgnoredWordRegions
    media_by_source: dict[tuple[str, str | None], dict[str, Any]]
    has_ignored_by_source: dict[tuple[str, str | None], bool]
    media_json_by_source: dict[tuple[str, str | None], str]
    sid_json_by_id: dict[str | None, str]

    def resolve(
        self,
        project: EpisodeProject,
        track: Track | None,
        clip: Clip,
        *,
        stable: bool,
        media_identity_fn: MediaIdentityFn,
        need_json: bool,
    ) -> tuple[dict[str, Any], str, str, bool]:
        key = (clip.track_id, clip.source_id)
        media = self.media_by_source.get(key)
        if media is None:
            media = media_identity_fn(project, track, clip, stable=stable)
            self.media_by_source[key] = media
        has_ignored = self.has_ignored_by_source.get(key)
        if has_ignored is None:
            has_ignored = bool(self.ignored_lookup.raw_for_source(clip.track_id, clip.source_id))
            self.has_ignored_by_source[key] = has_ignored
        if not need_json:
            return media, "", "", has_ignored
        media_json = self.media_json_by_source.get(key)
        if media_json is None:
            media_json = _JSON_DUMPS(media, sort_keys=True, separators=(",", ":"))
            self.media_json_by_source[key] = media_json
        sid = clip.source_id
        sid_json = self.sid_json_by_id.get(sid)
        if sid_json is None:
            sid_json = _JSON_DUMPS(sid, separators=(",", ":"))
            self.sid_json_by_id[sid] = sid_json
        return media, media_json, sid_json, has_ignored


def _fast_clip_dict(clip: Clip, media: dict[str, Any]) -> dict[str, Any]:
    join_mode = clip.join_in_mode
    return {
        "source_id": clip.source_id,
        "media": media,
        "source_start": clip.source_start,
        "source_end": clip.source_end,
        "timeline_start": clip.timeline_start,
        "fade_in_ms": clip.fade_in_ms,
        "fade_out_ms": clip.fade_out_ms,
        "join_in_mode": _JOIN_MODE_VALUE.get(join_mode) or join_mode.value,
        "mute_regions": [],
    }


def _clip_slow_entry(
    project: EpisodeProject,
    track_clips: list[Clip],
    clip: Clip,
    previous: Clip | None,
    media: dict[str, Any],
    *,
    mutes: MuteIndex | None,
    hole_joins: set[str] | None,
    ignored_lookup: IgnoredWordRegions | None,
    defaults: EffectiveConfig,
    stable: bool,
) -> tuple[dict[str, Any], MuteIndex | None, set[str] | None]:
    if (clip.join_in_mode is _CROSSFADE or clip.timing is not None) and mutes is None:
        mutes = mute_index(project)
    if clip.timing is not None and hole_joins is None:
        hole_joins = clips_with_hole_blend(
            project, track_clips, mutes if mutes is not None else mute_index(project), defaults
        )
    entry = _clip_audio_payload(
        project,
        clip,
        previous,
        media,
        mutes=mutes,
        hole_joins=hole_joins,
        ignored_lookup=ignored_lookup,
        defaults=defaults,
        stable=stable,
    )
    return entry, mutes, hole_joins


@dataclass(frozen=True, slots=True)
class _TrackClipsPayload:
    track_clips: list[Clip]
    clips: list[dict[str, Any]]
    has_join_blend: bool
    has_timing: bool
    has_bleed_restore: bool


def _set_clip_audio_fields(clip_payload: dict[str, Any], clip: Clip) -> None:
    if not clip.auto_reduction:
        clip_payload["auto_reduction"] = False
    if clip.gain_db:
        clip_payload["gain_db"] = clip.gain_db
    if clip.fade_in_curve is not _LINEAR:
        clip_payload["fade_in_curve"] = (
            _FADE_CURVE_VALUE.get(clip.fade_in_curve) or clip.fade_in_curve.value
        )
    if clip.fade_out_curve is not _LINEAR:
        clip_payload["fade_out_curve"] = (
            _FADE_CURVE_VALUE.get(clip.fade_out_curve) or clip.fade_out_curve.value
        )


def _clip_audio_payload(
    project: EpisodeProject,
    clip: Clip,
    previous: Clip | None,
    media: dict[str, Any],
    *,
    mutes: MuteIndex | None,
    hole_joins: set[str] | None,
    ignored_lookup: IgnoredWordRegions | None,
    defaults: EffectiveConfig,
    stable: bool,
) -> dict[str, Any]:
    clip_mutes = clip.mute_regions
    clip_payload: dict[str, Any] = {
        "source_id": clip.source_id,
        "media": media,
        "source_start": clip.source_start,
        "source_end": clip.source_end,
        "timeline_start": clip.timeline_start,
        "fade_in_ms": clip.fade_in_ms,
        "fade_out_ms": clip.fade_out_ms,
        "join_in_mode": _JOIN_MODE_VALUE.get(clip.join_in_mode) or clip.join_in_mode.value,
        "mute_regions": mute_regions_payload(clip_mutes) if clip_mutes else [],
    }
    _set_clip_audio_fields(clip_payload, clip)
    if previous is not None and clip.join_in_mode is _CROSSFADE:
        borrow = crossfade_borrow_sec(project, previous, clip, mutes)
        if borrow > 0:
            clip_payload["join_borrow_sec"] = borrow
            if previous.timeline_end - clip.timeline_start > SPAN_EPS_S:
                clip_payload["join_overlap_clock"] = 1
    if hole_joins and clip.id in hole_joins:
        clip_payload["join_after_hole"] = 1
    if clip.timing is not None:
        # Only while set (drift only when nonzero), so older hashes stay valid. `method`
        # and `evidence` are provenance; they change no sample.
        clip_payload.update(timing_hash_payload(clip.timing, stable=stable))
        clip_payload["micro_fade_ms"] = shell_micro_fade_ms([clip], defaults)
    if clip.bleed_restore is not None:
        clip_payload["bleed_restore"] = clip.bleed_restore.model_dump(mode="json")
    if ignored_lookup is not None and (
        ignored_regions := mute_regions_payload(ignored_lookup.for_clip(clip))
    ):
        clip_payload["ignored_words"] = ignored_regions
    return clip_payload


def _applied_edits_by_track(project: EpisodeProject) -> dict[str, list[Any]]:
    def build() -> dict[str, list[Any]]:
        grouped: dict[str, list[Any]] = {}
        for decision in project.edit_decisions:
            if decision.applied and decision.track_id is not None:
                grouped.setdefault(decision.track_id, []).append(decision)
        return grouped

    return frozen(("applied_edits_by_track", id(project)), build, keep=project)


def _track_edits_payload(
    project: EpisodeProject, track_id: str, *, stable: bool
) -> list[dict[str, Any]]:
    decisions = _applied_edits_by_track(project).get(track_id, ())
    if stable:
        return [
            {
                "start": e.start,
                "end": e.end,
                "type": e.type.value,
                "applied": e.applied,
            }
            for e in decisions
        ]
    return [
        {
            "id": e.id,
            "start": e.start,
            "end": e.end,
            "type": e.type.value,
            "applied": e.applied,
        }
        for e in decisions
    ]


def _walk_track_clips(
    project: EpisodeProject,
    track_id: str,
    track: Track | None,
    *,
    defaults: EffectiveConfig,
    stable: bool,
    media_identity_fn: MediaIdentityFn,
    stream_update: Callable[[bytes], None] | None = None,
    track_clips: list[Clip] | None = None,
) -> _TrackClipsPayload:
    clips: list[dict[str, Any]] = []
    if track_clips is None:
        track_clips = clips_for_track_readonly(project, track_id)
    ignored_lookup = ignored_word_regions(project)
    source_cache = _SourceLookupCache(ignored_lookup, {}, {}, {}, {})
    mutes: MuteIndex | None = None
    hole_joins: set[str] | None = None
    last_key: Any = _SENTINEL
    last_media: dict[str, Any] = {}
    last_media_json = last_sid_json = ""
    last_has_ignored = False
    previous: Clip | None = None
    has_join_blend = has_timing = has_bleed_restore = False
    join_str_map = _JOIN_MODE_STR
    append = clips.append
    chunks: list[str] = []
    append_chunk = chunks.append
    streaming = stream_update is not None
    for c in track_clips:
        key = (c.track_id, c.source_id)
        if key == last_key:
            media, media_json, sid_json, has_ignored = (
                last_media,
                last_media_json,
                last_sid_json,
                last_has_ignored,
            )
        else:
            media, media_json, sid_json, has_ignored = source_cache.resolve(
                project,
                track,
                c,
                stable=stable,
                media_identity_fn=media_identity_fn,
                need_json=streaming,
            )
            last_key, last_media, last_media_json, last_sid_json, last_has_ignored = (
                key,
                media,
                media_json,
                sid_json,
                has_ignored,
            )
        join_mode, timing, bleed_restore = c.join_in_mode, c.timing, c.bleed_restore
        if (
            c.auto_reduction
            and not c.gain_db
            and c.fade_in_curve is _LINEAR
            and c.fade_out_curve is _LINEAR
            and join_mode is not _CROSSFADE
            and timing is None
            and bleed_restore is None
            and not c.mute_regions
            and not has_ignored
        ):
            if streaming:
                join_str = join_str_map.get(join_mode) or _JSON_DUMPS(join_mode.value)
                append_chunk(_fast_clip_json(c, join_str, media_json, sid_json))
            else:
                append(_fast_clip_dict(c, media))
            previous = c
            continue
        entry, mutes, hole_joins = _clip_slow_entry(
            project,
            track_clips,
            c,
            previous,
            media,
            mutes=mutes,
            hole_joins=hole_joins,
            ignored_lookup=ignored_lookup if has_ignored else None,
            defaults=defaults,
            stable=stable,
        )
        if streaming:
            append_chunk(_JSON_DUMPS(entry, sort_keys=True, separators=(",", ":")))
        else:
            append(entry)
        if not has_join_blend and ("join_borrow_sec" in entry or "join_after_hole" in entry):
            has_join_blend = True
        if timing is not None:
            has_timing = True
        if c.auto_reduction and bleed_restore is not None:
            has_bleed_restore = True
        previous = c
    if stream_update is not None and chunks:
        stream_update(",".join(chunks).encode("utf-8"))
    return _TrackClipsPayload(
        track_clips=track_clips,
        clips=clips,
        has_join_blend=has_join_blend,
        has_timing=has_timing,
        has_bleed_restore=has_bleed_restore,
    )


def _build_outer_payload(
    project: EpisodeProject,
    track_id: str,
    track: Track | None,
    track_clips: list[Clip],
    clips_value: list[dict[str, Any]],
    *,
    defaults: EffectiveConfig,
    stable: bool,
    revs: tuple[int, int | None],
    media_identity_fn: MediaIdentityFn,
    media_revision_fn: Callable[[Path], FileRevision | None],
) -> dict[str, Any]:
    render_rev, bleed_restore_rev = revs
    chain = next((c for c in project.processing_chains if c.track_id == track_id), None)
    env = project.volume_envelope_for(track_id)
    payload: dict[str, Any] = {
        **({} if stable else {"render_rev": render_rev}),
        "track_id": track_id,
        "timeline_empty": bool(track and track.timeline_empty),
        "gain_db": track.gain_db if track else 0.0,
        # Stems never bake the mix mute (the mix step skips muted tracks). The
        # key stays, always false, so stem hashes written before it stay valid.
        "muted": False,
        "edits": _track_edits_payload(project, track_id, stable=stable),
        "clips": clips_value,
        "media": media_identity_fn(project, track, stable=stable) if not track_clips else None,
        "chain": chain.model_dump() if chain else None,
        "envelope": envelope_audio_payload(env),
    }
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
    if bleed_restore_rev is not None:
        paths = identity.restore_media_paths(project, track_id, defaults=defaults)
        payload["bleed_restore_policy"] = {
            "revision": bleed_restore_rev,
            "media": identity.stable_media_map(project, paths)
            if stable
            else {str(path): media_revision_fn(path) for path in paths},
        }
    return payload


def _attach_clip_derived_fields(
    payload: dict[str, Any],
    project: EpisodeProject,
    track_id: str,
    track_clips: list[Clip],
    *,
    defaults: EffectiveConfig,
    stable: bool,
    has_join_blend: bool,
    has_timing: bool,
    hole_room_tone_fn: HoleRoomToneFn,
) -> None:
    curve = str(defaults.get("render", {}).get("crossfade_curve", "tri"))
    if curve != "tri" and has_join_blend:
        # Only a blending join renders through ``acrossfade``, and only off the default
        # curve, so stems hashed before the curve was read stay valid (#4922).
        payload["crossfade_curve"] = curve
    if has_timing and (hole_tone := hole_room_tone_fn(project, track_id, stable=stable)):
        # Only a timing hole reads the pool or the bed, and only while one exists, so
        # stems hashed before either was a key input stay valid.
        payload["hole_room_tone"] = hole_tone
        if any(
            c.timing and any(step.delta_sec > 0 for step in c.timing.steps) for c in track_clips
        ):
            payload["hole_room_tone_clock"] = 1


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
    built = _walk_track_clips(
        project,
        track_id,
        track,
        defaults=defaults,
        stable=stable,
        media_identity_fn=media_identity_fn,
    )
    track_clips, clips = built.track_clips, built.clips
    payload = _build_outer_payload(
        project,
        track_id,
        track,
        track_clips,
        clips,
        defaults=defaults,
        stable=stable,
        revs=(render_rev, restore_rev if built.has_bleed_restore else None),
        media_identity_fn=media_identity_fn,
        media_revision_fn=media_revision_fn,
    )
    _attach_clip_derived_fields(
        payload,
        project,
        track_id,
        track_clips,
        defaults=defaults,
        stable=stable,
        has_join_blend=built.has_join_blend,
        has_timing=built.has_timing,
        hole_room_tone_fn=hole_room_tone_fn,
    )
    return payload


def _stream_outer_entries(
    update: Callable[[bytes], None], payload: dict[str, Any], keys: list[str], *, first: bool
) -> bool:
    for key in keys:
        update(b"{" if first else b",")
        first = False
        update(json.dumps(key).encode("ascii"))
        update(b":")
        update(json.dumps(payload[key], sort_keys=True, separators=(",", ":")).encode("utf-8"))
    return first


def track_render_digest(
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
) -> str:
    """16-hex SHA-256 prefix matching ``short_digest(json.dumps(build_track_audio_payload(...)))``."""
    track = project.track_by_id(track_id)
    track_clips = clips_for_track_readonly(project, track_id)
    has_bleed_restore = any(c.auto_reduction and c.bleed_restore is not None for c in track_clips)
    outer_payload = _build_outer_payload(
        project,
        track_id,
        track,
        track_clips,
        [],
        defaults=defaults,
        stable=stable,
        revs=(render_rev, restore_rev if has_bleed_restore else None),
        media_identity_fn=media_identity_fn,
        media_revision_fn=media_revision_fn,
    )
    digest = hashlib.sha256()
    update = digest.update
    first = _stream_outer_entries(
        update, outer_payload, sorted(k for k in outer_payload if k < "clips"), first=True
    )
    update(b'{"clips":[' if first else b',"clips":[')
    built = _walk_track_clips(
        project,
        track_id,
        track,
        defaults=defaults,
        stable=stable,
        media_identity_fn=media_identity_fn,
        stream_update=update,
        track_clips=track_clips,
    )
    update(b"]")
    _attach_clip_derived_fields(
        outer_payload,
        project,
        track_id,
        track_clips,
        defaults=defaults,
        stable=stable,
        has_join_blend=built.has_join_blend,
        has_timing=built.has_timing,
        hole_room_tone_fn=hole_room_tone_fn,
    )
    _stream_outer_entries(
        update, outer_payload, sorted(k for k in outer_payload if k > "clips"), first=False
    )
    update(b"}")
    return digest.hexdigest()[:16]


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

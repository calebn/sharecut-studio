from __future__ import annotations

import json
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.audio_identity import restore_media_paths
from podcast_mcp.engines.bleed_restore import RESTORE_RENDER_REV
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.engines.debleed_pipeline import debleed_payload
from podcast_mcp.engines.mute_regions import IgnoredWordRegions, mute_regions_payload
from podcast_mcp.engines.play_audit import (
    _media_revision,
    _selected_media_identity,
)
from podcast_mcp.engines.timeline_render import RENDER_SEMANTICS_REV
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.batch_scope import frozen
from podcast_mcp.util.hashing import short_digest


def recording_bindings(
    recordings: dict[str, tuple[str, str]], track_id: str
) -> list[tuple[str, str]]:
    return sorted((cid, key[1]) for cid, key in recordings.items() if key[0] == track_id)


def track_artifact_hash(
    project: EpisodeProject, track_id: str, *, defaults: EffectiveConfig
) -> str:
    track = project.track_by_id(track_id)
    track_clips = clips_for_track(project, track_id)
    one_per_source = {str(c.source_id): c for c in track_clips}
    media = {sid: _selected_media_identity(project, track, c) for sid, c in one_per_source.items()}
    restored_clips = [c for c in track_clips if not c.auto_reduction or c.bleed_restore is not None]
    restored_payload: list[dict[str, Any]] = []
    if restored_clips:
        ignored_lookup = frozen(
            ("ignored_word_regions", id(project)),
            lambda: IgnoredWordRegions(project),
            keep=project,
        )
        restored_payload = [
            {
                "id": c.id,
                "source_id": c.source_id,
                "source_start": c.source_start,
                "source_end": c.source_end,
                "auto_reduction": c.auto_reduction,
                "bleed_restore": c.bleed_restore.model_dump(mode="json")
                if c.bleed_restore is not None
                else None,
                "mute_regions": mute_regions_payload(c.mute_regions),
                "ignored_words": mute_regions_payload(ignored_lookup.for_render(c)),
            }
            for c in restored_clips
        ]
    payload: dict[str, Any] = {
        "render_rev": RENDER_SEMANTICS_REV,
        "track_id": track_id,
        "timeline_empty": bool(track and track.timeline_empty),
        "media": media if track_clips else _selected_media_identity(project, track),
        "restored_clips": restored_payload,
    }
    if track is not None and track.gate_fill is not None:
        from podcast_mcp.engines.gate_fill import gate_fill_payload

        payload["gate_fill"] = gate_fill_payload(project, track)
    if track is not None and (track.debleed is not None or track.debleed_disabled):
        payload["debleed"] = debleed_payload(project, track)
    if any(c.auto_reduction and c.bleed_restore is not None for c in restored_clips):
        payload["bleed_restore_policy"] = {
            "revision": RESTORE_RENDER_REV,
            "media": {
                str(path): _media_revision(path)
                for path in restore_media_paths(project, track_id, defaults=defaults)
            },
        }
    return short_digest(json.dumps(payload, sort_keys=True, separators=(",", ":")))

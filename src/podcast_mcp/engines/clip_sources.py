"""Which recording and gate fill each clip of a track reads."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from podcast_mcp.engines import debleed_pipeline, room_tone_recorded_bed
from podcast_mcp.engines.gate_fill import current_gate_fill_path
from podcast_mcp.models import Clip, EpisodeProject, Track
from podcast_mcp.util.workspace_paths import resolve_under_workspace
from podcast_mcp.util.workspace_paths import source_audio_path as _source_audio_path


def resolve_clip_audio_path(
    project: EpisodeProject,
    track: Track,
    clip: Clip,
) -> Path:
    """Media file for a clip: sources[source_id] when set, else track.media.

    Resolved paths must stay under the project workspace.
    """
    return _source_audio_path(project, track, clip.source_id, owner=f"clip {clip.id}")


def _placement_source_path(
    project: EpisodeProject, track: Track, clip: Clip, paths: dict[Any, Any]
) -> Path:
    """Resolve effective pre-compression source (de-bled + restore bypass if active, else raw)."""
    return debleed_pipeline.placement_source_path(
        project, track, clip, paths, lambda: resolve_clip_audio_path(project, track, clip)
    )


def _cached_gate_fill(
    project: EpisodeProject, track: Track, src: Path, paths: dict[Any, Any]
) -> Path | None:
    if (key := ("gf", src)) not in paths:
        paths[key] = gate_fill_paths(project, track, [src])[0]
    return paths[key]


def _fill_source_path(
    project: EpisodeProject,
    track: Track,
    clip: Clip,
    source_id: str | None,
    paths: dict[str | None, Path],
) -> Path:
    if (path := paths.get(source_id)) is None:
        path = paths[source_id] = _source_audio_path(
            project, track, source_id, owner=f"clip {clip.id} fill"
        )
    return path


def _hole_fill_paths(project: EpisodeProject, track: Track) -> dict[Path, None]:
    paths = {_source_audio_path(project, track, None, owner=f"track {track.id}"): None}
    bed = (
        project.source_by_id(room_tone_recorded_bed.room_tone_source_id(track.id))
        if track.room_tone
        else None
    )
    if bed is not None:
        paths[resolve_under_workspace(project, bed.path)] = None
    return paths


def gate_fill_paths(project: EpisodeProject, track: Track, paths: list[Path]) -> list[Path | None]:
    """The track's gate fill for each clip path over its own media, else None (#1111)."""
    fill = current_gate_fill_path(project, track)
    if fill is None or track.media is None:
        return [None] * len(paths)
    match = debleed_pipeline.is_primary_or_debleed_path
    return [fill if match(project, track, p) else None for p in paths]

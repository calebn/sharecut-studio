from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.media.video_export import _resolve_contained_path
from podcast_mcp.services.media.video_segment_landing import _decode_segment_meta


def landed_segment_paths(
    project: EpisodeProject, root: Path
) -> Mapping[tuple[str, int, str], Path]:
    """(take_id, segment_index, lowercase sha256) -> file, for segments a camera holds now."""
    sources = {source.id: source for source in project.sources}
    found: dict[tuple[str, int, str], Path] = {}
    for cam in project.timeline.cameras:
        for item in cam.media:
            source = sources.get(item.source_id)
            if item.kind != "segment" or source is None or source.storage is None:
                continue
            digest = source.storage.sha256
            if not digest:
                continue
            try:
                meta = _decode_segment_meta(item.label, item.id)
                path = _resolve_contained_path(root, source.path, label="segment_path")
            except (OSError, ValueError):
                continue
            found[(meta.take_id, meta.segment_index, digest.lower())] = path
    return found

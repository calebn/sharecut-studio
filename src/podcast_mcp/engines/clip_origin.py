"""Whose recording a clip plays, wherever the clip now sits."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from podcast_mcp.engines.split_lanes import clip_speaker, split_for_track
from podcast_mcp.models import Clip, EpisodeProject
from podcast_mcp.util.media_identity import same_recording
from podcast_mcp.util.workspace_paths import resolve_under_workspace

ClipOrigin = Callable[[Clip], str]
LanePlayer = Callable[[Clip, str], bool]


def clip_source_path(project: EpisodeProject, clip: Clip) -> str | None:
    """Path of the source recording ``clip.source_id`` names, else ``None``."""
    src = project.source_by_id(clip.source_id) if clip.source_id else None
    return src.path if src and src.path else None


def origin_resolver(project: EpisodeProject) -> ClipOrigin:
    """``origin_track_id_for_clip`` for many clips of one project state.

    Each distinct source and each track's media is resolved once, so a pass over every
    clip pays one path resolution per recording, not one per clip and track. The
    resolver reads the project as it is when called; build a new one after a mutation.

    The lanes of a speaker split share a file. There it is the lane of who talks in the clip.
    """
    by_source: dict[str, str | None] = {}
    track_media: dict[str, Path] = {}
    speakers: dict[str, Callable[[Clip], str | None]] = {}

    def media_of(track_id: str, stored: str) -> Path:
        if track_id not in track_media:
            track_media[track_id] = resolve_under_workspace(project, stored)
        return track_media[track_id]

    def origin_of_source(clip: Clip, source_id: str) -> str | None:
        if source_id not in by_source:
            path = clip_source_path(project, clip)
            if path is None:
                by_source[source_id] = None
                return None
            media = resolve_under_workspace(project, path)
            # Tracks are resolved in order and the scan stops at the first match, as the
            # per-clip answer always did, so a later track's bad path is never reached.
            by_source[source_id] = next(
                (
                    track.id
                    for track in project.tracks
                    if track.media is not None
                    and same_recording(media_of(track.id, track.media.path), media)
                ),
                None,
            )
        return by_source[source_id]

    def origin(clip: Clip) -> str:
        if clip.source_id is None:
            return clip.track_id
        first = origin_of_source(clip, clip.source_id)
        if first is None:  # a take, a pickup, room tone or a saved segment
            return clip.track_id
        if first not in speakers:
            split = split_for_track(project, first)
            speakers[first] = clip_speaker(project, split) if split else lambda _clip: None
        return speakers[first](clip) or first

    return origin


def origin_track_id_for_clip(project: EpisodeProject, clip: Clip) -> str:
    """Track whose media this clip plays (``source_id`` path, else current lane)."""
    return origin_resolver(project)(clip)


def lane_player(project: EpisodeProject, origin: ClipOrigin | None = None) -> LanePlayer:
    """Whether a clip plays a track's recording, for many clips of one project state.

    A clip moved to another lane keeps playing the lane it came from: its source is
    that lane's media, or a take with a transcript on that lane. Build a new one after a
    mutation, as with :func:`origin_resolver`, whose answers *origin* shares.
    """
    origin = origin or origin_resolver(project)
    takes = {(tr.track_id, tr.source_id) for tr in project.transcripts}

    def plays(clip: Clip, track_id: str) -> bool:
        return origin(clip) == track_id or (
            clip.source_id is not None and (track_id, clip.source_id) in takes
        )

    return plays

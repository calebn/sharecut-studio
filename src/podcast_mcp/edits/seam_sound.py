"""The sound of b-roll never keeps the talk of a cut from coming back (#6045).

A cut that names the track for b-roll sound keeps what it took of that too. But the sound goes
where the picture goes, plays another file once the b-roll does, and goes away with it. So what
the cut left beside it there can be gone, without anyone having touched the cut.
"""

from __future__ import annotations

from collections.abc import Iterator

from podcast_mcp.edits.overlay_sound_clips import cut_away, with_sound
from podcast_mcp.edits.overlay_sound_track import has_sound_track_id, plays_sound_file
from podcast_mcp.models import (
    AppliedEditRecord,
    EpisodeProject,
    ReinsertClips,
    SourceEdge,
    TrackSeam,
)


def without_sound(
    project: EpisodeProject, record: AppliedEditRecord, inverse: ReinsertClips
) -> Iterator[tuple[ReinsertClips, frozenset[str]]]:
    """What to try when *inverse* fits nowhere: less of b-roll's sound, and tracks to split nothing on.

    First without the sound that comes back with its picture, or whose b-roll is gone. What
    someone moved comes back while nothing plays where it goes. Then without any, unless the cut
    has a clip of someone's own from that track.
    """
    lanes = {*record.track_ids, *(seam.track_id for seam in inverse.tracks)}
    dragged = {seam.track_id for seam in inverse.tracks if _only_sound(project, seam)}
    lanes = {lane for lane in lanes if lane in dragged or has_sound_track_id(lane)}
    if not lanes:
        return
    overlays = [*with_sound(project).values(), *cut_away(project)]
    moved = {clip_id for o in overlays if o.sound for clip_id in o.sound.moved_clips}

    def own(edge: SourceEdge | None) -> SourceEdge | None:
        return None if edge is None or plays_sound_file(project, edge.source_id) else edge

    def less(seam: TrackSeam) -> TrackSeam:
        kept = [
            c for c in seam.removed if c.id in moved or not plays_sound_file(project, c.source_id)
        ]
        return seam.model_copy(
            update={"pre": own(seam.pre), "post": own(seam.post), "removed": kept}
        )

    seams = [less(seam) if seam.track_id in lanes else seam for seam in inverse.tracks]
    seams = [seam for seam in seams if seam.pre or seam.post or seam.removed]
    yield inverse.model_copy(update={"tracks": seams}), frozenset()
    theirs = {seam.track_id for seam in seams if any(c.id not in moved for c in seam.removed)}
    whole = frozenset(lane for lane in lanes - theirs if project.track_by_id(lane) is not None)
    seams = [seam for seam in seams if seam.track_id not in lanes - theirs]
    yield inverse.model_copy(update={"tracks": seams}), whole


def _only_sound(project: EpisodeProject, seam: TrackSeam) -> bool:
    """Whether a track has only b-roll's sound in a cut, as one that some was dragged to can."""
    edges = [edge.source_id for edge in (seam.pre, seam.post) if edge is not None]
    played = [*edges, *(clip.source_id for clip in seam.removed)]
    return bool(played) and all(plays_sound_file(project, source_id) for source_id in played)


__all__ = ["without_sound"]

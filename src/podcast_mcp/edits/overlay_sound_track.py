"""The tracks that the app makes for the sound of b-roll (#6045)."""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable

from podcast_mcp.edits.overlay_sound_clips import (
    EPS,
    cut_away,
    restorable,
    sounds_in_step,
    with_sound,
)
from podcast_mcp.edits.track_removal import drop_track
from podcast_mcp.engines.clips_ops import clips_for_track, set_track_clips
from podcast_mcp.models import Clip, EpisodeProject, Track, TrackRole

SOUND_TRACK_LABEL = "B-roll sound"
#: No track that someone adds has such an id, whatever they call it: ``slug_track_id`` takes the
#: underscore at its end away.
_TRACK_ID_RE = re.compile(r"b-roll_sound_(\d+_)?")
#: The WAV with the sound of a file (``services/media/video_overlay_sound.py``).
OVERLAY_FOLDER = "raw/overlays"
_SOUND_FILE_RE = re.compile(rf"{OVERLAY_FOLDER}/.*-sound-[^/]{{12}}\.wav")


def sound_file_ending(fingerprint: str) -> str:
    """How the name of the WAV with the sound of a file ends."""
    return f"-sound-{fingerprint[:12]}.wav"


def plays_sound_file(project: EpisodeProject, source_id: str | None) -> bool:
    """Whether a source is the WAV with the sound of a b-roll file."""
    source = project.source_by_id(source_id) if source_id is not None else None
    return source is not None and _SOUND_FILE_RE.fullmatch(source.path) is not None


def has_sound_track_id(track_id: str) -> bool:
    return _TRACK_ID_RE.fullmatch(track_id) is not None


def is_sound_track(track: Track) -> bool:
    return track.role is TrackRole.SFX and track.media is None and has_sound_track_id(track.id)


def _free(project: EpisodeProject, track_id: str, clip: Clip) -> bool:
    return all(
        other.timeline_end <= clip.timeline_start + EPS
        or other.timeline_start >= clip.timeline_end - EPS
        for other in clips_for_track(project, track_id)
    )


def _track_for(project: EpisodeProject, clip: Clip) -> str:
    """The track to put *clip* on: its own, else the first for b-roll sound with room, else a new one."""
    named = [clip.track_id] if project.track_by_id(clip.track_id) is not None else []
    named += [track.id for track in project.tracks if is_sound_track(track)]
    for track_id in named:
        if _free(project, track_id, clip):
            return track_id
    taken = {name for track in project.tracks for name in (track.id, track.label)}
    track_id, label, count = "b-roll_sound_", SOUND_TRACK_LABEL, 1
    while track_id in taken or label in taken:
        count += 1
        track_id, label = f"b-roll_sound_{count}_", f"{SOUND_TRACK_LABEL} {count}"
    project.tracks.append(Track(id=track_id, label=label, role=TrackRole.SFX, timeline_empty=True))
    return track_id


def put_clips(project: EpisodeProject, clips: Iterable[Clip]) -> set[str]:
    """Put *clips* on tracks with room, and return which."""
    changed: set[str] = set()
    for clip in sorted(clips, key=lambda c: c.timeline_start):
        track_id = _track_for(project, clip)
        lane = [*clips_for_track(project, track_id), clip.model_copy(update={"track_id": track_id})]
        set_track_clips(project, track_id, sorted(lane, key=lambda c: c.timeline_start))
        changed.add(track_id)
    return changed


def take_out(project: EpisodeProject, gone: Collection[str]) -> set[str]:
    """Take the clips with the ids *gone* off their tracks, and return which had one."""
    changed = {clip.track_id for clip in project.clips if clip.id in gone}
    for track_id in changed:
        left = [clip for clip in clips_for_track(project, track_id) if clip.id not in gone]
        set_track_clips(project, track_id, left)
    return changed


def drop_empty_tracks(project: EpisodeProject) -> None:
    """Take the empty tracks for b-roll sound away, unless something can still come back to one.

    It would be on a new track then, without the name, the volume and the mute of the old one, and
    what a cut that names the track took from it would not come back at all.
    """
    empty = [t for t in project.tracks if is_sound_track(t) and not clips_for_track(project, t.id)]
    if not empty:
        return
    overlays = with_sound(project)
    held = sounds_in_step(project, overlays)
    waits = any(
        not held[key] for key, o in overlays.items() if o.sound is not None and not o.sound.moved
    )
    if waits or any(o.sound is not None and not o.sound.moved for o in cut_away(project)):
        return
    taken_by_cuts = {
        clip.track_id
        for _record, inverse in restorable(project)
        for seam in inverse.tracks
        for clip in seam.removed
    }
    for track in empty:
        if track.id not in taken_by_cuts:
            drop_track(project, track.id)

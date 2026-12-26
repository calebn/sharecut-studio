"""``meta.ingest_alignment`` keys: the speaker label and the per-clip key built from it."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from podcast_mcp.models import Clip, EpisodeProject, SpeakerIngestAlignment, Track, TrackRole


def speaker_label(track: Track) -> str:
    return track.speaker or track.label or track.id


def ingest_alignment_key(track: Track, clip: Clip, *, per_clip: bool) -> str:
    """``meta.ingest_alignment`` key: ``track_id:clip_id`` per clip, else the speaker label."""
    return f"{track.id}:{clip.id}" if per_clip else speaker_label(track)


def speaker_key_unique(project: EpisodeProject, track: Track) -> bool:
    """True when no other dialogue track shares this track's speaker label."""
    label = speaker_label(track)
    return (
        sum(1 for t in project.tracks if t.role == TrackRole.DIALOGUE and speaker_label(t) == label)
        == 1
    )


def ingest_alignment_entry(
    project: EpisodeProject, track: Track, clip: Clip
) -> SpeakerIngestAlignment | None:
    """This clip's ``meta.ingest_alignment`` entry: its own key, else a unique speaker key."""
    meta = project.meta.ingest_alignment or {}
    entry = meta.get(ingest_alignment_key(track, clip, per_clip=True))
    if entry is None and speaker_key_unique(project, track):
        entry = meta.get(ingest_alignment_key(track, clip, per_clip=False))
    return entry


def pinned_ingest_alignment(
    project: EpisodeProject, track_id: str
) -> SpeakerIngestAlignment | None:
    """The offset somebody set by hand for the track, when all its clips share one."""
    track = project.track_by_id(track_id)
    clips = [clip for clip in project.clips if clip.track_id == track_id]
    if track is None or not clips:
        return None
    if track.role == TrackRole.DIALOGUE:
        first, *others = [ingest_alignment_entry(project, track, clip) for clip in clips]
    else:  # A name is only ever about a voice.
        held = project.meta.ingest_alignment or {}
        first, *others = [
            held.get(ingest_alignment_key(track, clip, per_clip=True)) for clip in clips
        ]
    pinned = first is not None and first.align_method == "manual"
    return first if pinned and all(entry == first for entry in others) else None


def _set_pin(project: EpisodeProject, track: Track, pin: SpeakerIngestAlignment) -> None:
    records = dict(project.meta.ingest_alignment or {})
    clip_keys = [
        ingest_alignment_key(track, clip, per_clip=True)
        for clip in project.clips
        if clip.track_id == track.id
    ]
    for key in clip_keys:
        records.pop(key, None)
    name = speaker_label(track)
    if (
        track.role == TrackRole.DIALOGUE
        and speaker_key_unique(project, track)
        and records.get(name, pin) == pin
    ):
        records[name] = pin
    else:  # The name says nothing about whose offset it is, so each clip gets it.
        records |= dict.fromkeys(clip_keys, pin)
    project.meta.ingest_alignment = records


@contextmanager
def ingest_pins_kept(project: EpisodeProject) -> Iterator[None]:
    """Keep the offsets set by hand while tracks in ``project`` get other names or roles."""
    pins = {
        track.id: (speaker_label(track), pin)
        for track in project.tracks
        if (pin := pinned_ingest_alignment(project, track.id)) is not None
    }
    yield
    records = dict(project.meta.ingest_alignment or {})
    for name, pin in pins.values():
        if records.get(name) == pin:
            del records[name]
    if pins:
        project.meta.ingest_alignment = records
    for track in project.tracks:
        if track.id in pins:
            _set_pin(project, track, pins[track.id][1])


def share_ingest_pin(project: EpisodeProject, track_id: str, copy_id: str) -> None:
    """Give a new track that plays ``track_id``'s recording the offset set by hand for it."""
    pin, copy = pinned_ingest_alignment(project, track_id), project.track_by_id(copy_id)
    if pin is not None and copy is not None:
        _set_pin(project, copy, pin)


def forget_ingest_alignment(project: EpisodeProject, track_id: str) -> None:
    """Drop the records of a track that goes, so that no later track of its name gets them."""
    track, held = project.track_by_id(track_id), project.meta.ingest_alignment
    if track is None or not held:
        return
    named = track.role == TrackRole.DIALOGUE and speaker_key_unique(project, track)
    records = {
        key: record
        for key, record in held.items()
        if not key.startswith(f"{track_id}:") and not (named and key == speaker_label(track))
    }
    project.meta.ingest_alignment = records or None

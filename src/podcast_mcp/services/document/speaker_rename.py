"""What names a speaker elsewhere in the project, and so follows when the speaker is renamed."""

from __future__ import annotations

import re

from podcast_mcp.engines.split_lanes import split_for_track
from podcast_mcp.feed.field_resolvers import PERSON_KEY, person_key
from podcast_mcp.feed.notes import clean_text
from podcast_mcp.models import EpisodeProject, Track, TrackRole

_SPLIT_NAME = re.compile(r"Speaker \d+")


def rename_split_lane(project: EpisodeProject, track: Track, old: str | None) -> None:
    """Name a speaker split's lane after the new name of its speaker.

    The split called the lane what it called the voice. A label somebody gave the lane stays.
    """
    named_by_split = track.label == old or _SPLIT_NAME.fullmatch(track.label)
    if track.speaker and named_by_split and split_for_track(project, track.id) is not None:
        track.label = track.speaker


def follow_speaker_rename(project: EpisodeProject, track_id: str, old: str | None) -> None:
    """Move what was set for *old* to the name that *track_id* has now.

    That is the person's pins in the podcast listing (role, picture, left out), the lower thirds
    with their name and the clips they speak in. While another voice still has the old name,
    the pins and lower thirds stay with that one. They stay too when another voice has the new
    name already: that is another person, whom this track is given to.
    """
    track = project.track_by_id(track_id)
    before = clean_text(old or "").strip()
    after = clean_text(track.speaker or "").strip() if track else ""
    if not before or not after or before == after:
        return
    for clip in project.social_clip_candidates:
        if clip.track_id == track_id and clip.speaker == old:
            clip.speaker = after
    taken = {before.casefold(), after.casefold()}
    if any(
        other.id != track_id
        and other.role is TrackRole.DIALOGUE
        and clean_text(other.speaker or "").strip().casefold() in taken
        for other in project.tracks
    ):
        return
    for overlay in project.timeline.program.overlays:
        if overlay.kind == "lower_third" and overlay.ref == old:
            overlay.ref = track_id
    pins = project.feed.pins
    theirs = {
        found["attr"]: key
        for key in pins
        if (found := PERSON_KEY.match(key)) and found["name"] == before
    }
    if not any(person_key(after, attr) in pins for attr in theirs):
        for attr, key in theirs.items():
            pins[person_key(after, attr)] = pins.pop(key)

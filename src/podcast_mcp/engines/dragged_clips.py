"""Clips that sit on another lane than the one their recording was made for."""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable
from typing import Any

from podcast_mcp.engines.camera_frame import PAD_SOURCE_PREFIXES
from podcast_mcp.engines.split_lanes import split_for_track, split_lane_ids
from podcast_mcp.models import Clip, EpisodeProject, Track, Transcript

_PINNED = "src_"
"""Starts the name that ``pin_clip_source_id`` gives to a recording without one."""


def is_primary_track_clip(project: EpisodeProject, track_id: str, clip: Clip) -> bool:
    """Whether ``clip`` reads ``track_id``'s primary recording (``source_id`` None or equivalent)."""
    return None in project.equivalent_source_ids(track_id, clip.source_id)


def is_pad(clip: Clip) -> bool:
    """Whether ``clip`` is room tone that was laid into a gap, which nobody recorded."""
    return clip.source_id is not None and clip.source_id.startswith(PAD_SOURCE_PREFIXES)


def reads_itself(
    project: EpisodeProject, track_id: str, source_id: str | None, *, among: Collection[str]
) -> bool:
    """Whether a lane has its own words for a recording that another lane made too.

    It does when it was given the same file and is not one of ``among``, the lanes of a split. An
    older version also transcribed a dragged clip a second time, for the lane it sits on.
    """
    if any(t.track_id == track_id and t.source_id == source_id for t in project.transcripts):
        return True
    return track_id not in among and None in project.equivalent_source_ids(track_id, source_id)


class RecordingTranscripts:
    """The transcripts with a clip's words: its lane's, and those of the lane it was dragged from.

    Built for one state of the project. Each recording on a lane is looked up once.
    """

    def __init__(self, project: EpisodeProject) -> None:
        self._project = project
        self._found: dict[tuple[str, str | None], list[Transcript]] = {}
        self._names: dict[int, frozenset[str | None]] = {}

    def of(self, clip: Clip) -> list[Transcript]:
        return [] if is_pad(clip) else self.of_recording(clip.track_id, clip.source_id)

    def of_recording(self, track_id: str, source_id: str | None) -> list[Transcript]:
        key = track_id, source_id
        if (found := self._found.get(key)) is None:
            own = self._project.transcript_for_source(track_id, source_id)
            found = [] if own is None else [own]
            named = own is not None and own.source_id == source_id
            if not (named or source_id is None or source_id.startswith(PAD_SOURCE_PREFIXES)):
                found += [
                    tr for tr in self._project.transcripts if self._left(tr, track_id, source_id)
                ]
            self._found[key] = found
        return found

    def _left(self, transcript: Transcript, track_id: str, source_id: str) -> bool:
        """Whether a clip of the transcript's recording was dragged from its lane to this one."""
        if transcript.track_id == track_id:
            return False
        if (names := self._names.get(id(transcript))) is None:
            names = self._names[id(transcript)] = self._project.equivalent_source_ids(
                transcript.track_id, transcript.source_id
            )
        if source_id not in names:
            return False
        split = split_for_track(self._project, transcript.track_id)
        lanes = split_lane_ids(split) if split is not None else ()
        return not reads_itself(self._project, track_id, source_id, among=lanes)


def mark_emptied_lanes(project: EpisodeProject, touched: Collection[str]) -> None:
    """Say of each lane in ``touched`` whether a clip is left on it.

    A lane without clips plays its whole recording unless it says that it is empty.
    """
    filled = {clip.track_id for clip in project.clips}
    for track in project.tracks:
        if track.id in touched:
            track.timeline_empty = track.id not in filled


def unpin_at_home(project: EpisodeProject, clip: Clip) -> None:
    """Drop the name that a drag gave the clip's recording, once it is back on its own lane.

    The clips beside it have none, and edits compare names. A take finds its clip by a name of its
    own, which stays. So does any name on the lanes of a split, which play one file.
    """
    if (
        clip.source_id is not None
        and clip.source_id.startswith(_PINNED)
        and split_for_track(project, clip.track_id) is None
        and is_primary_track_clip(project, clip.track_id, clip)
        and not any(t.key == (clip.track_id, clip.source_id) for t in project.transcripts)
    ):
        clip.source_id = None


def recorded_on(project: EpisodeProject, track: Track, clip: Clip) -> Track:
    """The track whose de-bled recording ``clip`` plays: another one when it was dragged here.

    It is ``track`` when nobody else's is de-bled, or when two tracks share that file, as after a
    split by speaker, because the clip doesn't say whose it was.
    """
    if clip.source_id is None or is_pad(clip):
        return track
    others = [t for t in project.tracks if t.id != track.id and t.media is not None]
    if not any(other.debleed for other in others) or is_primary_track_clip(project, track.id, clip):
        return track
    owners = [t for t in others if is_primary_track_clip(project, t.id, clip)]
    return owners[0] if len(owners) == 1 else track


def carried_debleed(
    project: EpisodeProject,
    track: Track,
    clips: Iterable[Clip],
    payload: Callable[[EpisodeProject, Track], Any],
) -> dict[str, Any]:
    """``payload`` of each other track whose de-bled recording plays on ``track``, by track id."""
    if not any(other.debleed for other in project.tracks if other.id != track.id):
        return {}
    by_source = {
        clip.source_id: clip for clip in clips if clip.source_id is not None and not is_pad(clip)
    }
    owners = {
        owner.id: owner for owner in (recorded_on(project, track, c) for c in by_source.values())
    }
    return {
        track_id: payload(project, owner)
        for track_id, owner in sorted(owners.items())
        if track_id != track.id and owner.debleed is not None
    }

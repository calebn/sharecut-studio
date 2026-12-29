"""B-roll that gets another file plays the sound of that one where the old one was (#6045).

What someone set on the sound was for its place in the show: its volume, its fades, and the parts
they muted. So those stay there. ``edits/overlay_sound.py`` puts the clips on the track.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from podcast_mcp.edits.overlay_sound_clips import MIN_SEC, fitted
from podcast_mcp.edits.seam_lanes import SourceSide
from podcast_mcp.models import (
    AppliedEditRecord,
    Clip,
    ClipMuteRegion,
    EdgeFade,
    EpisodeProject,
    Overlay,
    OverlaySound,
    ReinsertClips,
    SourceEdge,
    TrackSeam,
)

_EDGE_SEC = 1e-6


@dataclass(frozen=True)
class OtherFile:
    """How the sound that someone moved plays another file, at the same place."""

    was_ref: str
    ref: str
    #: How much later in the new file it plays what the old one had there.
    later: float
    #: How long the new one is.
    file_sec: float
    #: Its volume, or None to keep that of each clip.
    gain_db: float | None

    @classmethod
    def of(
        cls,
        was: Overlay,
        now: Overlay,
        sound: OverlaySound,
        file_sec: float | None,
        clips: Sequence[Clip] = (),
    ) -> OtherFile:
        """*sound* is what *now* plays, and *clips* are what has to stay whole.

        The first of them keeps its distance to where the b-roll starts in its file, if there is
        so much before that.
        """
        assert was.sound is not None
        later = now.source_start - was.source_start
        if clips:
            later = max(later, -min(clip.source_start for clip in clips))
        end = math.inf if file_sec is None else file_sec
        return cls(
            was.sound.ref, sound.ref, later, end, None if sound.volume_set else sound.gain_db
        )

    def clip(self, clip: Clip) -> Clip:
        """*clip* with the new file, however long that is."""
        changes: dict[str, object] = {} if self.gain_db is None else {"gain_db": self.gain_db}
        if self.ref != self.was_ref or abs(self.later) > _EDGE_SEC:
            start = clip.source_start + self.later
            changes |= {
                "source_id": self.ref,
                "source_start": start,
                "source_end": start + clip.timeline_end - clip.timeline_start,
                "mute_regions": self._muted(clip),
                # What was lined up by the seconds of the old file means nothing in this one.
                "timing": None,
                "bleed_restore": None,
            }
        return clip.model_copy(update=changes)

    def _muted(self, clip: Clip) -> list[ClipMuteRegion]:
        out = []
        for region in clip.mute_regions:
            start, end = region.start_s + self.later, region.end_s + self.later
            # Room tone from the old file isn't in the new one, so such a part is silent.
            own = region.fill is not None and region.fill.source_id in (None, self.was_ref)
            fill = None if own else region.fill
            if end > 0 and start < self.file_sec:
                changes: dict[str, object] = {"start_s": start, "end_s": end, "fill": fill}
                out.append(region.model_copy(update=changes))
        return out

    def in_file(self, clip: Clip) -> Clip | None:
        """*clip* with as much of the new file as there is, or None where that is too short."""
        clip = self.clip(clip)
        end = min(clip.source_end, self.file_sec)
        if end - clip.source_start < MIN_SEC:
            return None
        return fitted(clip.model_copy(update={"source_end": end}))


def with_what_was_set(was: OverlaySound, sound: OverlaySound) -> OverlaySound:
    """*sound* of another file with the volume that someone chose for *was*, and its fades."""
    kept: dict[str, object] = {"fade_in_ms": was.fade_in_ms, "fade_out_ms": was.fade_out_ms}
    if was.volume_set:
        kept |= {"gain_db": was.gain_db, "volume_set": True}
    return sound.model_copy(update=kept)


def cuts_with_other_file(project: EpisodeProject, change: OtherFile, clips: Sequence[Clip]) -> None:
    """Let the cuts that can be restored find *clips*, and what they took of them, in the new file.

    *clips* are as they were before it, those in a cut too (mutates *project*).
    """
    ids = {clip.id for clip in clips}

    def edge(
        track_id: str, source_id: str | None, sec: float, side: SourceSide
    ) -> tuple[str | None, float] | None:
        for clip in clips:
            if (clip.track_id, clip.source_id) != (track_id, source_id):
                continue
            if abs(getattr(clip, side) - sec) <= _EDGE_SEC:
                now = change.in_file(clip)
                at = math.inf if now is None else getattr(now, side)
                # Where the new file ends sooner, nothing is beside the cut any more.
                return (change.ref, at) if abs(at - sec - change.later) <= _EDGE_SEC else None
        return source_id, sec

    def beside(track_id: str, was: SourceEdge | None, side: SourceSide) -> SourceEdge | None:
        now = was and edge(track_id, was.source_id, was.sec, side)
        return SourceEdge(source_id=now[0], sec=now[1]) if now else None

    def seam(was: TrackSeam) -> TrackSeam:
        removed = [change.in_file(c) if c.id in ids else c for c in was.removed]
        return was.model_copy(
            update={
                "pre": beside(was.track_id, was.pre, "source_end"),
                "post": beside(was.track_id, was.post, "source_start"),
                "removed": [clip for clip in removed if clip is not None],
            }
        )

    def fade(was: EdgeFade) -> EdgeFade | None:
        side: SourceSide = "source_end" if was.side == "out" else "source_start"
        now = edge(was.track_id, was.source_id, was.source_sec, side)
        return now and was.model_copy(update={"source_id": now[0], "source_sec": now[1]})

    def record(was: AppliedEditRecord) -> AppliedEditRecord:
        lanes = {clip.track_id for clip in clips}
        inverse = was.inverse
        if not isinstance(inverse, ReinsertClips) or not any(
            row.track_id in lanes for row in inverse.tracks
        ):
            return was
        changes = {
            "tracks": [seam(row) for row in inverse.tracks],
            "edges": [now for row in inverse.edges if (now := fade(row)) is not None],
        }
        return was.model_copy(update={"inverse": inverse.model_copy(update=changes)})

    project.editorial.edit_log = [record(was) for was in project.editorial.edit_log]


__all__ = ["OtherFile", "cuts_with_other_file", "with_what_was_set"]

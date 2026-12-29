"""Make the edit log's cuts again, on a recording that was not there when they were made."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.cut_clock import Cut
from podcast_mcp.edits.reinsert import capture_seams
from podcast_mcp.edits.ripple import ripple_insert_clips
from podcast_mcp.engines.clips_ops import (
    clips_for_track,
    remove_timeline_range_from_clips,
    set_track_clips,
)
from podcast_mcp.models import (
    Clip,
    EdgeFade,
    EpisodeProject,
    ReinsertClips,
    Track,
    TrackSeam,
)

Seams = tuple[list[TrackSeam], list[EdgeFade]]


class Bench:
    """One recording alone, for making the log's cuts on it."""

    def __init__(
        self, project: EpisodeProject, lane: Sequence[Clip], defaults: EffectiveConfig
    ) -> None:
        self._lane = lane[0].track_id
        self._defaults = defaults
        # Its own track, because changing a lane's clips writes on the track too.
        track = Track(id=self._lane, label=self._lane)
        alone = project.timeline.model_copy(update={"clips": list(lane), "tracks": [track]})
        self._project = project.model_copy(update={"timeline": alone})

    @property
    def clips(self) -> list[Clip]:
        return clips_for_track(self._project, self._lane)

    def make(self, cut: Cut) -> Seams:
        """Make *cut* and its gap; what Restore has to know of it."""
        before, end = self.clips, cut.start + cut.duration
        after = remove_timeline_range_from_clips(before, cut.start, end, defaults=self._defaults)
        set_track_clips(self._project, self._lane, after)
        held = capture_seams(
            {self._lane: before}, self._project, cut.start, end, defaults=self._defaults
        )
        if cut.pad is not None:
            self.open(cut.start + cut.pad.offset_from_seam, cut.pad.sec)
        return held

    def open(self, at: float, sec: float) -> None:
        """Move everything from *at* on *sec* later."""
        ripple_insert_clips(
            self._project, at, sec, [self._lane], defaults=self._defaults, levels=False
        )


def log_seams(project: EpisodeProject, track_id: str, made: Mapping[str, Seams]) -> None:
    """Write into the edit log what its cuts did to *track_id*, so Restore brings that back too."""
    log = []
    for record in project.editorial.edit_log:
        if record.id in made and isinstance(record.inverse, ReinsertClips):
            seams, edges = made[record.id]
            inverse = record.inverse.model_copy(
                update={
                    "tracks": _with_seams(record.inverse.tracks, seams),
                    "edges": [*record.inverse.edges, *edges],
                }
            )
            ids = list(dict.fromkeys([*record.track_ids, track_id]))
            record = record.model_copy(update={"track_ids": ids, "inverse": inverse})
        log.append(record)
    project.editorial.edit_log = log


def _with_seams(there: Sequence[TrackSeam], new: Sequence[TrackSeam]) -> list[TrackSeam]:
    """*there* with each new seam: a track with an earlier recording keeps what the cut did to that.

    A track can have two seams there: its own, and that of a removed track whose clips it has.
    """
    out = list(there)
    for seam in new:
        at = next((i for i, old in enumerate(out) if old.track_id == seam.track_id), None)
        if at is None:
            out.append(seam)
            continue
        old = out[at]
        removed = sorted([*old.removed, *seam.removed], key=lambda c: c.timeline_start)
        update = {"pre": seam.pre or old.pre, "post": seam.post or old.post, "removed": removed}
        out[at] = seam.model_copy(update=update)
    return out


def forget_source(project: EpisodeProject, source_id: str) -> None:
    """Take a recording that left the project out of the edit log's cuts."""
    log = []
    for record in project.editorial.edit_log:
        inverse = record.inverse
        if isinstance(inverse, ReinsertClips):
            seams = [_without(seam, source_id) for seam in inverse.tracks]
            update = {
                "tracks": [seam for seam in seams if seam.pre or seam.post or seam.removed],
                "edges": [edge for edge in inverse.edges if edge.source_id != source_id],
            }
            record = record.model_copy(update={"inverse": inverse.model_copy(update=update)})
        log.append(record)
    project.editorial.edit_log = log


def _without(seam: TrackSeam, source_id: str) -> TrackSeam:
    pre, post = (
        None if edge is not None and edge.source_id == source_id else edge
        for edge in (seam.pre, seam.post)
    )
    removed = [clip for clip in seam.removed if clip.source_id != source_id]
    return seam.model_copy(update={"pre": pre, "post": post, "removed": removed})

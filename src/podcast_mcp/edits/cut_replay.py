"""Make the edit log's cuts again, on a recording that was not there when they were made."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import NamedTuple

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.reinsert import capture_seams
from podcast_mcp.edits.ripple import ripple_insert_clips
from podcast_mcp.engines.clips_ops import (
    clips_for_track,
    remove_timeline_range_from_clips,
    set_track_clips,
)
from podcast_mcp.engines.session_timeline import shift_at
from podcast_mcp.engines.track_media import full_span_clip
from podcast_mcp.models import (
    Clip,
    EdgeFade,
    EpisodeProject,
    ReinsertClips,
    ReinsertPad,
    Track,
    TrackSeam,
)

EPS = 1e-3
ZERO = 10_000.0
"""Where a clock has its first second, so that a cut may begin before that."""

_FOREVER = 1e6
_CLOCK = "clock"

Seams = tuple[list[TrackSeam], list[EdgeFade]]


class Cut(NamedTuple):
    """A cut of the edit log: ``start`` is on the clock of its moment, after the cuts before it."""

    record_id: str
    start: float
    duration: float
    pad: ReinsertPad | None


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

    @classmethod
    def clock(cls, project: EpisodeProject, defaults: EffectiveConfig) -> Bench:
        """A lane without an end, whose seconds say where each second before the cuts is now."""
        whole = full_span_clip(_CLOCK, _FOREVER).model_copy(update={"timeline_start": ZERO})
        return cls(project, [whole], defaults)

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


def place_on(clock: Sequence[Clip], sec: float) -> float | None:
    """Where second *sec* from before the cuts is on *clock*; None when they took it out."""
    for clip in clock:
        if clip.source_start - EPS <= sec < clip.source_end - EPS:
            return sec + shift_at(clip, sec)
    return None


def lags_behind(clips: Sequence[Clip], clock: Sequence[Clip]) -> list[tuple[float, float]]:
    """How much later than on *clock* each of *clips* plays, with its length."""
    lags: list[tuple[float, float]] = []
    for clip in clips:
        length = clip.source_end - clip.source_start
        middle = clip.source_start + length / 2
        if (at := place_on(clock, middle)) is not None:
            lags.append((clip.timeline_start + length / 2 - at, length))
    return sorted(lags)


def share_at(
    lag: float, clips: Sequence[Clip], clock: Sequence[Clip], *, within: float = EPS
) -> float:
    """The share of *clips* that plays *lag* later than on *clock*."""
    total = sum(clip.source_end - clip.source_start for clip in clips)
    lags = lags_behind(clips, clock)
    agreeing = sum(length for other, length in lags if abs(other - lag) <= within)
    return agreeing / total if total else 0.0


def lag_behind(clips: Sequence[Clip], clock: Sequence[Clip]) -> tuple[float, float]:
    """How much later than on *clock* most of *clips* plays, and the share that does."""
    total = sum(clip.source_end - clip.source_start for clip in clips)
    lag, passed = 0.0, 0.0
    for other, length in lags_behind(clips, clock):
        if passed < total / 2:
            lag = other
        passed += length
    return lag, share_at(lag, clips, clock)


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
    """One seam per track: a track with an earlier recording keeps what the cut did to that."""
    out = {seam.track_id: seam for seam in there}
    for seam in new:
        if (old := out.get(seam.track_id)) is not None:
            seam = seam.model_copy(
                update={
                    "pre": seam.pre or old.pre,
                    "post": seam.post or old.post,
                    "removed": sorted(
                        [*old.removed, *seam.removed], key=lambda c: c.timeline_start
                    ),
                }
            )
        out[seam.track_id] = seam
    return list(out.values())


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

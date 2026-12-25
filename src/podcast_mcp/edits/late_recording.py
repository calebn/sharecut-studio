"""A recording that arrives after the episode was cut gets the cuts already made.

Line up finds one offset per file. That places a new file right against an uncut episode, but
after a cut the rest of it would play too late by everything cut before. So the file is
measured against the episode as it was recorded, and the edit log's cuts are made on it.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import NamedTuple

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.align_clips import pick_reference_track
from podcast_mcp.edits.align_plan import UNSURE_METHODS
from podcast_mcp.edits.conversation_align import plan_conversation_alignment
from podcast_mcp.edits.reinsert import capture_seams
from podcast_mcp.edits.ripple import ripple_insert_clips
from podcast_mcp.edits.split_align import fold_split_lanes
from podcast_mcp.engines.clips_ops import (
    clips_for_track,
    remove_timeline_range_from_clips,
    set_track_clips,
    slice_timeline_range_from_clips,
)
from podcast_mcp.engines.session_timeline import shift_at
from podcast_mcp.engines.track_media import full_span_clip, refresh_timeline_duration
from podcast_mcp.engines.transcript_sync import words_follow_clips
from podcast_mcp.models import (
    Clip,
    EdgeFade,
    EpisodeProject,
    ReinsertClips,
    ReinsertPad,
    Track,
    TrackRole,
    TrackSeam,
)

_EPS = 1e-3
_FOREVER = 1e6
_CLOCK = "clock"
_NOT_PLACED = UNSURE_METHODS | {"manual"}
"""Line up's answers that leave a file where it is."""

_AGREES = 0.9
"""How much of the reference has to play where the edit log's cuts alone would put it."""


class _Cut(NamedTuple):
    """A cut of the edit log: ``start`` is on the clock of its moment, after the cuts before it."""

    record_id: str
    start: float
    duration: float
    pad: ReinsertPad | None


@dataclass(frozen=True)
class _Session:
    """The episode as recorded: a clock that ``reference``'s file starts at ``lead``."""

    reference: Track
    lead: float
    cuts: list[_Cut]
    now: list[Clip]
    """Where each second of the reference's file is after the cuts, without the lead."""


def join_earlier_cuts(project: EpisodeProject, *, defaults: EffectiveConfig) -> list[str]:
    """Make the edit log's cuts on each late recording; the ids of the tracks that got them.

    Late is a dialogue track that still plays its whole file from 0:00 and that no cut in the
    log knows. Restore then brings a cut back on it too. It stays as it is when Line up is
    unsure of its place, or when more than the log's cuts moved the others.
    """
    lanes = [t for t in project.tracks if t.role == TrackRole.DIALOGUE and t.media is not None]
    late = [track for track in lanes if _is_late(project, track)]
    there = [track for track in lanes if track not in late and _own_clips(project, track)]
    # The people of one file stay together, so when one of them was edited the others wait too.
    known = {track.media.path for track in there if track.media is not None}
    late = [t for t in late if t.media is not None and t.media.path not in known]
    if not late or (session := _session(project, there, defaults)) is None:
        return []
    folded = fold_split_lanes(_as_recorded(project, session, there, late))
    leads = {lane.track.id: lane.lead_track.id for lane in folded.followers}
    reference = session.reference.id
    plan = plan_conversation_alignment(
        folded.view, defaults=defaults, reference_id=leads.get(reference, reference)
    )
    placed = {
        p.track_id: p
        for p in plan.plans
        if p.skipped_reason is None and p.method not in _NOT_PLACED
    }
    placed.update({lane: placed[lead] for lane, lead in leads.items() if lead in placed})
    joined = [track.id for track in late if track.id in placed]
    for track_id in joined:
        [clip] = clips_for_track(project, track_id)
        found = placed[track_id]
        # A rounding below 0 would make a sliver of the start.
        start = round(found.offset_sec + session.lead, 6) + 0.0
        whole = clip.model_copy(update={"timeline_start": start, "timing": found.timing})
        _cut_like_the_others(project, session, whole, defaults)
    if joined:
        refresh_timeline_duration(project)
    return joined


def _is_late(project: EpisodeProject, track: Track) -> bool:
    log = project.editorial.edit_log
    cuts = [record for record in log if isinstance(record.inverse, ReinsertClips)]
    if not cuts or any(track.id in record.track_ids for record in cuts):
        return False
    clips = clips_for_track(project, track.id)
    if len(clips) != 1 or clips != _own_clips(project, track):
        return False
    [clip] = clips
    starts = clip.source_start <= _EPS and clip.timeline_start <= _EPS
    return starts and clip.timing is None and clip.source_end >= _length(track) - _EPS


def _own_clips(project: EpisodeProject, track: Track) -> list[Clip]:
    """The track's clips of its own file, without the room tone that cuts put in."""
    own = project.equivalent_source_ids(track.id, None)
    pads = {
        clip_id
        for record in project.editorial.edit_log
        if isinstance(record.inverse, ReinsertClips) and record.inverse.pad is not None
        for clip_id in record.inverse.pad.clip_ids
    }
    clips = clips_for_track(project, track.id)
    return [clip for clip in clips if clip.source_id in own and clip.id not in pads]


def _length(track: Track) -> float:
    return float(track.media.duration_sec or 0.0) if track.media is not None else 0.0


def _session(
    project: EpisodeProject, there: list[Track], defaults: EffectiveConfig
) -> _Session | None:
    """The clock of the first track, the usual reference before others, that the log explains."""
    if not there:
        return None
    usual = pick_reference_track(there)
    for track in (usual, *(track for track in there if track is not usual)):
        clips = _own_clips(project, track)
        if any(clip.timing is not None for clip in clips):
            continue
        if (replayed := _replay_log(project, track, defaults)) is None:
            continue
        cuts, now = replayed
        lead, share = _lag(clips, now)
        if share >= _AGREES:
            return _Session(track, lead, cuts, now)
    return None


def _replay_log(
    project: EpisodeProject, reference: Track, defaults: EffectiveConfig
) -> tuple[list[_Cut], list[Clip]] | None:
    """The log's cuts in order, and the reference's clock after them.

    A cut moves everybody, and is found by the reference's seconds in its record, as Restore
    finds it. None when the reference had stopped by one of them, or had not begun.
    """
    own = project.equivalent_source_ids(reference.id, None)
    clock = _Bench(project, full_span_clip(_CLOCK, _FOREVER), defaults)
    cuts: list[_Cut] = []
    for record in project.editorial.edit_log:
        inverse = record.inverse
        if not isinstance(inverse, ReinsertClips):
            continue
        seam = next((s for s in inverse.tracks if s.track_id == reference.id), None)
        if seam is None:
            return None
        known = [(c.source_start, c.timeline_start) for c in seam.removed if c.source_id in own]
        if seam.post is not None and seam.post.source_id in own:
            known.append((seam.post.sec, inverse.duration_sec))
        starts = [at - after for sec, after in known if (at := _at(clock.clips, sec)) is not None]
        if not starts:
            return None
        cut = _Cut(record.id, starts[0], inverse.duration_sec, inverse.pad)
        clock.make(cut)
        cuts.append(cut)
    return (cuts, clock.clips) if cuts else None


def _at(clock: Sequence[Clip], sec: float) -> float | None:
    """Where second *sec* of the reference's file is on *clock*."""
    for clip in clock:
        if clip.source_start - _EPS <= sec < clip.source_end - _EPS:
            return sec + shift_at(clip, sec)
    return None


def _lag(clips: Sequence[Clip], clock: Sequence[Clip]) -> tuple[float, float]:
    """How much later than on *clock* most of *clips* plays, and the share that does."""
    lags: list[tuple[float, float]] = []
    total = 0.0
    for clip in clips:
        length = clip.source_end - clip.source_start
        total += length
        middle = clip.source_start + length / 2
        if (at := _at(clock, middle)) is not None:
            lags.append((clip.timeline_start + length / 2 - at, length))
    lags.sort()
    lag, passed = 0.0, 0.0
    for other, length in lags:
        if passed < total / 2:
            lag = other
        passed += length
    agreeing = sum(length for other, length in lags if abs(other - lag) <= _EPS)
    return lag, agreeing / total if total else 0.0


def _as_recorded(
    project: EpisodeProject, session: _Session, there: list[Track], late: list[Track]
) -> EpisodeProject:
    """A copy to measure on: every recording whole, on one clock, with all its words."""
    clips: list[Clip] = []
    for track in there:
        lag, _share = _lag(_own_clips(project, track), session.now)
        offset = lag - session.lead
        place = {"source_start": max(0.0, -offset), "timeline_start": max(0.0, offset)}
        clips.append(full_span_clip(track.id, _length(track)).model_copy(update=place))
    clips += [clip for track in late for clip in clips_for_track(project, track.id)]
    tracks = [*there, *late]
    ids = {track.id for track in tracks}
    transcripts = [
        tr.model_copy(
            update={
                "words": sorted(
                    [*tr.words, *(gone.word for gone in tr.archived_words)], key=lambda w: w.start
                ),
                "archived_words": [],
            }
        )
        for tr in project.transcripts
        if tr.track_id in ids
    ]
    timeline = project.timeline.model_copy(update={"clips": clips, "tracks": tracks})
    data = project.transcript_data.model_copy(update={"per_track": transcripts})
    return project.model_copy(update={"timeline": timeline, "transcript_data": data})


class _Bench:
    """One recording alone, for making the log's cuts on it."""

    def __init__(self, project: EpisodeProject, whole: Clip, defaults: EffectiveConfig) -> None:
        self._lane = whole.track_id
        self._defaults = defaults
        alone = project.timeline.model_copy(update={"clips": [whole]})
        self._project = project.model_copy(update={"timeline": alone})

    @property
    def clips(self) -> list[Clip]:
        return clips_for_track(self._project, self._lane)

    def make(self, cut: _Cut) -> tuple[list[TrackSeam], list[EdgeFade]]:
        """Make *cut* and its gap; what Restore has to know of it."""
        before, end = self.clips, cut.start + cut.duration
        after = remove_timeline_range_from_clips(before, cut.start, end, defaults=self._defaults)
        set_track_clips(self._project, self._lane, after)
        held = capture_seams(
            {self._lane: before}, self._project, cut.start, end, defaults=self._defaults
        )
        if cut.pad is not None:
            at = cut.start + cut.pad.offset_from_seam
            ripple_insert_clips(
                self._project,
                at,
                cut.pad.sec,
                [self._lane],
                defaults=self._defaults,
                levels=False,
            )
        return held


def _cut_like_the_others(
    project: EpisodeProject, session: _Session, whole: Clip, defaults: EffectiveConfig
) -> None:
    track_id = whole.track_id
    if whole.timeline_start < 0:  # It began before the episode does.
        [whole] = slice_timeline_range_from_clips(
            [whole], 0.0, whole.timeline_end, defaults=defaults
        )
    bench = _Bench(project, whole, defaults)
    made = {
        cut.record_id: bench.make(cut._replace(start=cut.start + session.lead))
        for cut in session.cuts
    }
    with words_follow_clips(project, {track_id}):
        set_track_clips(project, track_id, bench.clips)
    log = []
    for record in project.editorial.edit_log:
        if record.id in made and isinstance(record.inverse, ReinsertClips):
            seams, edges = made[record.id]
            inverse = record.inverse.model_copy(
                update={
                    "tracks": [*record.inverse.tracks, *seams],
                    "edges": [*record.inverse.edges, *edges],
                }
            )
            ids = [*record.track_ids, track_id]
            record = record.model_copy(update={"track_ids": ids, "inverse": inverse})
        log.append(record)
    project.editorial.edit_log = log

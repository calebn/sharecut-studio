"""Room tone for pads and mute fills, chosen from the track's own audio (#1054).

A ripple pad or an approved mute (``tighten.filler_pad_mode: room_tone``) on a track is
filled with its recorded bed (``track.room_tone``) when it has one. Otherwise the fill is
a stretch of the track's own source audio that the audio shows is room tone. Word times
are not consulted: a transcript gap can hold speech the transcript missed, and a word
can be timed over silence (#979). Sampling from word gaps tiled speech and bleed as room
tone on the lab tape, one sample as loud as the speaker's own speech.

``room_tone_span`` answers one request: the recorded bed (``engines/room_tone_recorded_bed.py``),
else a pooled sample (``engines/room_tone_pool.py``), else a live pick
(``engines/room_tone_pick.py``) over the track's measured floor (``engines/room_tone_floor.py``).

A request on a track with a pool takes the nearest pooled sample with a piece of at least
``MIN_SAMPLE_SEC`` clear of ``avoid``, reading no audio; a track without one picks live.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from podcast_mcp.engines.room_tone_floor import (
    MIN_SAMPLE_SEC,
    DigitalSilence,
    LiveFloor,
    Sample,
    Span,
    Unmeasured,
    _warm_floors,
    track_floor,
)
from podcast_mcp.engines.room_tone_pick import (
    OwnQuietSample,
    SampleAbsent,
    _no_foreign_voice,
    _pick_sample,
    _window_nearest,
)
from podcast_mcp.engines.room_tone_pool import read_room_tone_pool
from podcast_mcp.engines.room_tone_recorded_bed import (
    BedUnavailable,
    RecordedBedSample,
    room_tone_bed,
)
from podcast_mcp.engines.session_timeline import source_span_on_timeline
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.intervals import subtract_intervals
from podcast_mcp.util.tracks import track_audio_path

RoomToneSelection = RecordedBedSample | OwnQuietSample | SampleAbsent


def _after_bed(bed: BedUnavailable, selected: OwnQuietSample | SampleAbsent) -> RoomToneSelection:
    return replace(selected, bed_failure=bed.cause, bed_rejected_checks=bed.rejected_checks)


def room_tone_span(
    project: EpisodeProject,
    track_id: str,
    *,
    near_sec: float,
    near_source_id: str | None,
    timeline_sec: float | None = None,
    duration_sec: float,
    avoid: Sequence[Span] = (),
    also_taken: Sequence[Span] = (),
    min_sample_sec: float = MIN_SAMPLE_SEC,
) -> RoomToneSelection:
    """Measured room tone or an actual absence cause for this request.

    ``near_sec`` is source seconds in ``near_source_id``. ``timeline_sec`` is the timeline
    position of a pad, which binds its sample at propose time: it ranks the pool's samples
    the project already plays nearby after the unused ones. A mute fill passes None and is
    a function of its source position alone, so a preview on a scratch copy and the real
    approve pick alike. ``avoid`` is source time a sample of the track's own audio may not
    come from: a pad that replays the source of a cut that has not been applied yet makes
    that cut play in two places, and approving it then removes everything between them. ``also_taken`` is source time the
    caller has already filled in this pass but not yet applied: it ranks like a fill that
    the project plays. The track's recorded bed wins (its ``source_id``); otherwise a
    sample of the track's own audio that may be shorter than ``duration_sec``, for the
    caller to tile; it is never shorter than ``min_sample_sec`` (or ``duration_sec`` when that
    is less).
    """
    if duration_sec <= 0:
        return SampleAbsent("no_fill_requested")
    bed = room_tone_bed(project, track_id)
    if isinstance(bed, RecordedBedSample):
        return replace(bed, end=min(bed.end, bed.start + duration_sec))
    track = project.track_by_id(track_id)
    if track is None:
        return _after_bed(bed, SampleAbsent("missing_track"))
    if track.media is None:
        return _after_bed(bed, SampleAbsent("missing_media"))

    on_primary = None in project.equivalent_source_ids(track_id, near_source_id)
    pool = read_room_tone_pool(project, track_id) or ()
    in_use = (
        [] if timeline_sec is None else _pool_spans_in_use(project, track_id, pool, timeline_sec)
    )
    taken = [*in_use, *also_taken]
    pooled = _from_pool(
        pool,
        near_sec=near_sec if on_primary else None,
        rotate_sec=near_sec if timeline_sec is None else timeline_sec,
        duration_sec=duration_sec,
        avoid=avoid,
        taken=taken,
        min_sec=min_sample_sec,
    )
    if pooled is not None:
        return _after_bed(bed, pooled)
    read = track_floor(track_audio_path(project, track_id))
    if isinstance(read, Unmeasured):
        return _after_bed(bed, SampleAbsent(read.cause))
    if isinstance(read, DigitalSilence):
        return _after_bed(bed, SampleAbsent("digital_silence"))
    if read.gated:
        return _after_bed(bed, SampleAbsent("gated_live"))
    _warm_floors(project)
    clear = _no_foreign_voice(project, track_id)
    # Off the pool's clock the cut's position means nothing here: start from the first run.
    near = near_sec if on_primary or not read.floor.runs else read.floor.runs[0][0]

    def pick(avoiding: Sequence[Span]) -> OwnQuietSample | SampleAbsent:
        return _pick_sample(
            read.floor,
            near_sec=near,
            duration_sec=duration_sec,
            avoid=avoiding,
            min_sec=min_sample_sec,
            clear=clear,
        )

    selected = pick([*avoid, *taken])
    if isinstance(selected, SampleAbsent) and taken:
        selected = pick(avoid)
    return _after_bed(bed, selected)


def lacks_room_tone(project: EpisodeProject, track_id: str) -> bool:
    """Whether :func:`room_tone_span` has nothing for this track, whatever is asked of it."""
    if isinstance(room_tone_bed(project, track_id), RecordedBedSample):
        return False
    track = project.track_by_id(track_id)
    if track is None or track.media is None:
        return True
    if read_room_tone_pool(project, track_id):
        return False
    read = track_floor(track_audio_path(project, track_id))
    return not isinstance(read, LiveFloor) or read.gated


# A pooled sample that a clip or mute fill this close to a pad (timeline seconds, either
# side) already plays ranks after the unused ones: the listener hears both fills together.
TAKEN_WINDOW_SEC = 120.0


def _pool_spans_in_use(
    project: EpisodeProject, track_id: str, pool: Sequence[Sample], timeline_sec: float
) -> list[Span]:
    """Source spans this track's fills play within ``TAKEN_WINDOW_SEC`` of the cut.

    A pad clip is a primary-recording clip that mostly plays one pooled sample; a speech
    clip that only grazes a sample is not a fill.
    """
    window = (timeline_sec - TAKEN_WINDOW_SEC, timeline_sec + TAKEN_WINDOW_SEC)
    spans: list[Span] = []
    for clip in project.clips:
        if clip.track_id != track_id:
            continue
        for region in clip.mute_regions:
            on_timeline = source_span_on_timeline(clip, region.start_s, region.end_s)
            if (
                region.fill is not None
                and region.fill.source_id is None
                and on_timeline
                and on_timeline[0][0] < window[1]
                and window[0] < on_timeline[-1][1]
            ):
                spans.append((region.fill.start_s, region.fill.end_s))
        if clip.timeline_end < window[0] or clip.timeline_start > window[1]:
            continue
        played = max(
            (min(clip.source_end, x.end) - max(clip.source_start, x.start) for x in pool),
            default=0.0,
        )
        if (
            played > 0
            and 2 * played >= clip.source_end - clip.source_start - 1e-6
            and None in project.equivalent_source_ids(track_id, clip.source_id)
        ):
            spans.append((clip.source_start, clip.source_end))
    return spans


def _from_pool(
    pool: Sequence[Sample],
    *,
    near_sec: float | None,
    rotate_sec: float,
    duration_sec: float,
    avoid: Sequence[Span],
    taken: Sequence[Span],
    min_sec: float = MIN_SAMPLE_SEC,
) -> OwnQuietSample | None:
    """The unused pooled sample nearest ``near_sec`` (first in recording order when None)
    with a clear piece of ``MIN_SAMPLE_SEC``, else None.

    With no ``near_sec`` (the cut is not on the pool's recording) the samples are taken in
    recording order, rotated by the ``TAKEN_WINDOW_SEC`` slot of ``rotate_sec`` so distant
    cuts spread over the pool.
    """
    need = min(duration_sec, min_sec)
    ordered = sorted(pool, key=lambda x: x.start)
    if near_sec is None and ordered:
        turn = int(rotate_sec // TAKEN_WINDOW_SEC) % len(ordered)
        ordered = ordered[turn:] + ordered[:turn]

    def rank(x: Sample) -> tuple[bool, float]:
        used = any(a < x.end and x.start < b for a, b in taken)
        if near_sec is None:
            return used, 0.0
        return used, max(x.start - near_sec, near_sec - x.end, 0.0)

    for sample in sorted(ordered, key=rank):
        for piece in subtract_intervals([(sample.start, sample.end)], avoid):
            if piece[1] - piece[0] >= need - 1e-9:
                centre = (piece[0] + piece[1]) / 2.0 if near_sec is None else near_sec
                start, end = _window_nearest(piece, centre, duration_sec)
                return OwnQuietSample(Sample(start, end, sample.rms_db, sample.speech_prob))
    return None

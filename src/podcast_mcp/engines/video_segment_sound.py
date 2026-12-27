"""Lines up the segments of a recorded camera by the sync sound in their files (#6040).

By the take's clock the segments of one recorder follow each other without a gap, but all of them
are off by how long the camera and its encoder needed to start. The sound says by how much. That
shift belongs to the whole run of a recorder, so a silent segment takes it from one that was
heard. Two clocks drift, so each segment that was heard has its own.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, replace

from podcast_mcp.engines.camera_frame import row_lead_sec
from podcast_mcp.engines.video_segment_landing import SEGMENT_OVERLAP_MAX_SEC
from podcast_mcp.engines.video_sync import (
    MAX_LINEAR_DRIFT_PPM,
    CameraSyncMeasurement,
    SyncStep,
    map_media_to_lead_sec,
)
from podcast_mcp.models.video import CameraSync

#: How far from the clock's place the sound is looked for, and believed.
SOUND_SHIFT_MAX_SEC = 1.5
#: Segments of one recorder agree on where its file's clock began, up to a guessed last frame.
_SAME_RUN_SEC = SEGMENT_OVERLAP_MAX_SEC
#: How far two clocks drift apart at most, and the last frame's length, which a browser guesses.
_DRIFT_MAX = 300e-6
_FRAME_SEC = 0.04
#: How much of an end moves to meet the next segment, where the rest has to stay.
_END_SEC = 1.0


@dataclass(frozen=True)
class SegmentPart:
    """A segment by the clock: *start_sec* since the take's Start, with the pauses in it, and
    *clock_offset_sec* from file to lead."""

    media_id: str
    lead_source_id: str
    start_sec: float
    length_sec: float
    first_pts_sec: float
    clock_offset_sec: float
    #: Where it is now; None for the one that is landing.
    row: CameraSync | None = None
    #: The other audio files of the person that it was recorded beside.
    other_leads: frozenset[str] = frozenset()

    @property
    def leads(self) -> frozenset[str]:
        return self.other_leads | {self.lead_source_id}

    @property
    def end_sec(self) -> float:
        return self.start_sec + self.length_sec

    @property
    def last_pts_sec(self) -> float:
        return self.first_pts_sec + self.length_sec

    @property
    def is_heard(self) -> bool:
        return self.row is not None and self.row.method == "audio" and self.row.usable

    def shift_at(self, pts_sec: float) -> float:
        """How much later than by the clock the picture of *pts_sec* is now."""
        return (
            0.0 if self.row is None else row_lead_sec(self.row, pts_sec) - self._by_clock(pts_sec)
        )

    def _by_clock(self, pts_sec: float) -> float:
        return pts_sec + self.clock_offset_sec

    def shift_of(self, measured: CameraSyncMeasurement, pts_sec: float) -> float:
        return map_media_to_lead_sec(pts_sec, measured) - self._by_clock(pts_sec)

    def moved(self, first: float, last: float, confidence: float) -> CameraSyncMeasurement:
        """It, later by *first* at its first picture and by *last* at its end."""
        limit = MAX_LINEAR_DRIFT_PPM * 1e-6
        slope = max(-limit, min(limit, (last - first) / self.length_sec))
        return CameraSyncMeasurement(
            media_id=self.media_id,
            lead_source_id=self.lead_source_id,
            offset_sec=self.clock_offset_sec + first - slope * self.first_pts_sec,
            drift_ppm=slope * 1e6,
            method="audio",
            confidence=confidence,
            status="synced",
        )


def is_near_clock(part: SegmentPart, measured: CameraSyncMeasurement) -> bool:
    """Whether the sound puts *part* close enough to the clock's place to be believed."""
    ends = (part.first_pts_sec, part.last_pts_sec)
    return measured.director_eligible and all(
        abs(part.shift_of(measured, pts)) <= SOUND_SHIFT_MAX_SEC for pts in ends
    )


def _gap(before: SegmentPart, after: SegmentPart, shifts: tuple[float, float]) -> float:
    """The gap that drift leaves between two segments, which shows as a flash of no picture.

    Only what drift can explain, and by one recording: more is something that really happened.
    """
    gap = after.start_sec + shifts[1] - before.end_sec - shifts[0]
    most = _DRIFT_MAX * max(before.length_sec, after.length_sec) + _FRAME_SEC
    return gap if before.leads & after.leads and 0.0 < gap <= most else 0.0


def _ends_moved(
    part: SegmentPart, measured: CameraSyncMeasurement, first: float, last: float
) -> CameraSyncMeasurement:
    """*measured*, with only the ends of *part* later by *first* and by *last*: its steps are what was
    lost and when, so what lies between them stays."""
    if not measured.steps:
        return measured
    end = min(_END_SEC, part.length_sec / 4.0)
    ends = SyncStep(part.first_pts_sec + end, -first), SyncStep(part.last_pts_sec - end, last)
    steps = [*measured.steps, *(step for step in ends if step.delta_sec)]
    return replace(
        measured,
        offset_sec=measured.offset_sec + first,
        steps=tuple(sorted(steps, key=lambda step: step.at_sec)),
    )


def line_up(
    part: SegmentPart, measured: CameraSyncMeasurement | None, others: Sequence[SegmentPart]
) -> dict[str, CameraSyncMeasurement]:
    """Where *part* goes, and which of *others* move with it, by media id.

    *measured* is what its own sound said, or None. Nothing is given for what stays on the clock.
    """
    origin = part.start_sec - part.first_pts_sec
    run = sorted(
        (o for o in others if abs(o.start_sec - o.first_pts_sec - origin) <= _SAME_RUN_SEC),
        key=lambda other: other.start_sec,
    )
    before = [other for other in run if other.start_sec < part.start_sec]
    after = [other for other in run if other.start_sec > part.start_sec]
    left = next((other for other in reversed(before) if other.is_heard), None)
    right = next((other for other in after if other.is_heard), None)
    near = left or right
    if measured is not None:
        first, last = (
            part.shift_of(measured, at) for at in (part.first_pts_sec, part.last_pts_sec)
        )
        confidence = measured.confidence
    elif near is not None and near.row is not None:
        first = near.shift_at(near.last_pts_sec if near is left else near.first_pts_sec)
        last, confidence = first, near.row.confidence
    else:
        return {}
    begin, end = first, last
    if left is not None:
        first -= _gap(left, part, (left.shift_at(left.last_pts_sec), first))
    if right is not None:
        last += _gap(part, right, (last, right.shift_at(right.first_pts_sec)))
    if measured is None or (not measured.steps and (first, last) != (begin, end)):
        out = {part.media_id: part.moved(first, last, confidence)}
    else:
        out = {part.media_id: _ends_moved(part, measured, first - begin, last - end)}
    for side, shift in ((reversed(before), first), (after, last)):
        for other in side:
            if other.row is None or other.row.method != "ledger":
                break
            out[other.media_id] = other.moved(shift, shift, confidence)
    return out


__all__ = ["SOUND_SHIFT_MAX_SEC", "SegmentPart", "is_near_clock", "line_up"]

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from podcast_mcp.models import Camera, EpisodeProject
from podcast_mcp.services.media import segment_media_take_id

CAMERA_PREFIX = "cam_rec_"
_HALF = 0.5


@dataclass(frozen=True)
class AudioSpan:
    """An audio file of the person, from *start_sec* since Start with the pauses in it."""

    segment_index: int
    start_sec: float
    length_sec: float | None
    landed: bool


@dataclass(frozen=True)
class Lead:
    segment_index: int
    start_sec: float
    length_sec: float


def _overlap(start: float, length: float, span: AudioSpan) -> float:
    assert span.length_sec is not None
    low = max(start, span.start_sec)
    high = min(start + length, span.start_sec + span.length_sec)
    return max(0.0, high - low)


def _distance(start: float, length: float, span: AudioSpan) -> float:
    assert span.length_sec is not None
    return max(span.start_sec - (start + length), start - (span.start_sec + span.length_sec), 0.0)


def _closest(start: float, length: float, spans: Sequence[AudioSpan]) -> AudioSpan:
    return max(
        spans,
        key=lambda span: (
            _overlap(start, length, span),
            -_distance(start, length, span),
            span.start_sec,
        ),
    )


def choose_lead(
    *,
    start_sec: float,
    length_sec: float,
    spans: Sequence[AudioSpan],
    owed: int,
    excluded: Sequence[int] = (),
) -> Lead | None:
    landed = [span for span in spans if span.landed and span.length_sec is not None]
    if landed:
        best = _closest(start_sec, length_sec, landed)
        if _overlap(start_sec, length_sec, best) > length_sec * _HALF:
            return _lead(best)
    accounted = {span.segment_index for span in spans} | set(excluded)
    if any(index not in accounted for index in range(owed)):
        return None
    if len(landed) != len(spans) or not landed:
        return None
    return _lead(_closest(start_sec, length_sec, landed))


def _lead(span: AudioSpan) -> Lead:
    assert span.length_sec is not None
    return Lead(span.segment_index, span.start_sec, span.length_sec)


def pick_camera(project: EpisodeProject, *, track_id: str, take_id: str) -> tuple[str, bool]:
    followers = [cam for cam in project.timeline.cameras if cam.follows_track_id == track_id]
    for cam in followers:
        if any(segment_media_take_id(media) == take_id for media in cam.media):
            return cam.id, True
    existing = {cam.id: cam for cam in project.timeline.cameras}
    index = 1
    while True:
        candidate = (
            f"{CAMERA_PREFIX}{track_id}" if index == 1 else f"{CAMERA_PREFIX}{track_id}_{index}"
        )
        found: Camera | None = existing.get(candidate)
        if found is None:
            return candidate, False
        if found.follows_track_id == track_id:
            return candidate, True
        index += 1


__all__ = ["AudioSpan", "Lead", "choose_lead", "pick_camera"]

"""What the video director is given and what it gives back, each checked when it is made.

The rules are in ``engines/video_director.py``; the numbers here are their defaults
(``D-video-stored-windowed-director`` in ``docs/video-editing.md``).
"""

from __future__ import annotations

import math
from dataclasses import dataclass, fields
from typing import Literal

from podcast_mcp.util.coded_error import CodedValueError

MIN_SHOT_SEC = 2.0
MAX_SHOT_SEC = 12.0
INTERJECTION_MAX_SEC = 0.8
CUT_LEAD_SEC = 0.120
HOLD_HOLE_MAX_SEC = 0.5
WINDOW_HALF_SEC = 12.0
MIN_SYNC_CONFIDENCE = 3.0

CameraRole = Literal["speaker", "wide", "cutaway"]
ShotKind = Literal["camera", "hold", "no_camera"]
ShotOrigin = Literal["auto", "pinned"]
AudioSeamKind = Literal["cut", "pad", "mute"]


def round_t(value: float) -> float:
    return round(float(value), 6)


def check(cond: bool, msg: str) -> None:
    if not cond:
        raise CodedValueError(msg, code="invalid_arguments")


def require_finite(value: float, name: str) -> float:
    check(
        not isinstance(value, bool) and math.isfinite(value),
        f"{name} must be finite, got {value!r}",
    )
    return float(value)


def _set_attrs(obj: object, **pairs: object) -> None:
    for key, val in pairs.items():
        object.__setattr__(obj, key, val)


def _validate_bounds(
    start_sec: float, end_sec: float, *, strict: bool = False
) -> tuple[float, float]:
    s, e = require_finite(start_sec, "start_sec"), require_finite(end_sec, "end_sec")
    check(s >= 0.0 and (e > s if strict else e >= s), f"invalid bounds [{s!r}, {e!r})")
    return round_t(s), round_t(e)


@dataclass(frozen=True)
class TimeSpan:
    """Half-open timeline interval ``[start_sec, end_sec)``."""

    start_sec: float
    end_sec: float

    def __post_init__(self) -> None:
        s, e = _validate_bounds(self.start_sec, self.end_sec)
        _set_attrs(self, start_sec=s, end_sec=e)

    @property
    def duration_sec(self) -> float:
        return round_t(self.end_sec - self.start_sec)


@dataclass(frozen=True)
class CameraAngle:
    """Candidate camera angle and its measured sync/media availability."""

    camera_id: str
    role: CameraRole = "speaker"
    follows_track_id: str | None = None
    synced: bool = True
    sync_confidence: float | None = None
    available_spans: tuple[TimeSpan, ...] | None = None
    priority: int = 0

    def __post_init__(self) -> None:
        check(bool(self.camera_id.strip()), "camera_id must be non-empty")
        if self.sync_confidence is not None:
            require_finite(self.sync_confidence, "sync_confidence")

    def is_synced(self, min_confidence: float = MIN_SYNC_CONFIDENCE) -> bool:
        return self.synced and (
            self.sync_confidence is None or self.sync_confidence >= min_confidence
        )


@dataclass(frozen=True)
class SpeechTurn:
    """Timed dialogue turn on a track used to drive speaker switches."""

    track_id: str
    start_sec: float
    end_sec: float
    first_word_sec: float | None = None
    confidence: float = 1.0

    def __post_init__(self) -> None:
        check(bool(self.track_id.strip()), "track_id must be non-empty")
        s, e = _validate_bounds(self.start_sec, self.end_sec)
        fw = s if self.first_word_sec is None else require_finite(self.first_word_sec, "fw")
        check(fw >= 0.0, f"first_word_sec must be >= 0, got {fw!r}")
        require_finite(self.confidence, "confidence")
        _set_attrs(self, start_sec=s, end_sec=e, first_word_sec=round_t(fw))

    @property
    def duration_sec(self) -> float:
        return round_t(self.end_sec - self.start_sec)


@dataclass(frozen=True)
class AudioSeam:
    """Timeline marker for an edit seam, pad, or mute region."""

    time_sec: float
    track_id: str | None = None
    kind: AudioSeamKind = "cut"

    def __post_init__(self) -> None:
        t = require_finite(self.time_sec, "time_sec")
        check(t >= 0.0, f"time_sec must be >= 0, got {t!r}")
        _set_attrs(self, time_sec=round_t(t))


@dataclass(frozen=True)
class DirectorShot:
    """One contiguous shot on the Program timeline."""

    shot_id: str
    start_sec: float
    end_sec: float
    kind: ShotKind = "camera"
    camera_id: str | None = None
    origin: ShotOrigin = "auto"
    reviewed: bool = False
    commented: bool = False
    held_from_sec: float | None = None
    reason: str = ""

    def __post_init__(self) -> None:
        s, e = _validate_bounds(self.start_sec, self.end_sec, strict=True)
        check(
            not (self.kind == "no_camera" and self.camera_id is not None),
            "no_camera shot must have camera_id=None",
        )
        check(
            self.kind == "no_camera" or bool(self.camera_id and self.camera_id.strip()),
            f"{self.kind} shot requires camera_id",
        )
        _set_attrs(self, start_sec=s, end_sec=e)

    @property
    def duration_sec(self) -> float:
        return round_t(self.end_sec - self.start_sec)

    @property
    def is_locked(self) -> bool:
        return self.origin == "pinned" or self.reviewed or self.commented


@dataclass(frozen=True)
class DirectorConfig:
    """Director switch thresholds and picture-rule bounds."""

    min_shot_sec: float = MIN_SHOT_SEC
    max_shot_sec: float = MAX_SHOT_SEC
    interjection_max_sec: float = INTERJECTION_MAX_SEC
    cut_lead_sec: float = CUT_LEAD_SEC
    hold_hole_max_sec: float = HOLD_HOLE_MAX_SEC
    window_sec: float = WINDOW_HALF_SEC
    min_sync_confidence: float = MIN_SYNC_CONFIDENCE

    def __post_init__(self) -> None:
        for f in fields(self):
            check(require_finite(getattr(self, f.name), f.name) >= 0.0, f"{f.name} must be >= 0")
        check(
            0.0 < self.min_shot_sec <= self.max_shot_sec, "require 0 < min_shot_sec <= max_shot_sec"
        )


@dataclass(frozen=True)
class DirectorPlan:
    """Deterministic Program output for an episode timeline."""

    duration_sec: float
    shots: tuple[DirectorShot, ...]
    switch_count: int
    no_camera_spans: tuple[TimeSpan, ...]
    skipped_unsynced_camera_ids: tuple[str, ...]

    def summary(self) -> str:
        noun = "switch" if self.switch_count == 1 else "switches"
        return f"Director made {self.switch_count} {noun}"

from collections.abc import Mapping
from typing import Any, Literal

from typing_extensions import TypedDict


class SpeakerDoctor(TypedDict):
    available_backends: list[str]
    recommended: str | None


class SpeakerCountSaved(TypedDict):
    expected_speaker_count: int
    speaker_count_source: str
    saved_to: str


class SpeakerEnrollment(TypedDict):
    enrolled: list[str]
    backend: str


class PairComparison(TypedDict):
    same_speaker_likely: bool
    window_a: Mapping[str, Any]
    window_b: Mapping[str, Any]


class CompareError(TypedDict):
    error: str


class AttributionSummary(TypedDict):
    dry_run: bool
    speakers: list[str]
    method: Literal["enroll", "cluster"]
    backend: str
    turns: int
    seconds_by_speaker: dict[str, float]
    crosstalk_sec: float
    low_confidence_sec: float

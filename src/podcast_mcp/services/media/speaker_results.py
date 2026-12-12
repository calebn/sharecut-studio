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


class VoicePreviewClip(TypedDict):
    start_sec: float
    end_sec: float
    speakers: list[str]


class TimelineSpanSummary(TypedDict):
    start_s: float
    end_s: float


class AttributionTurn(TypedDict):
    start_sec: float
    end_sec: float
    speakers: list[str]
    confidence: float
    unsure: bool
    overlapping: bool
    timeline_spans: list[TimelineSpanSummary]


class SpeakerVoiceSample(TypedDict):
    speaker: str
    start_sec: float
    end_sec: float
    confidence: float
    timeline_spans: list[TimelineSpanSummary]


class AttributionSummary(TypedDict):
    dry_run: bool
    speakers: list[str]
    method: Literal["enroll", "cluster"]
    backend: str
    turns: int
    seconds_by_speaker: dict[str, float]
    crosstalk_sec: float
    low_confidence_sec: float
    # Source seconds to play before splitting: one hand-over window for two voices, else
    # a short clip of each voice (``engines/voice_preview.py``).
    preview: list[VoicePreviewClip]
    turn_details: list[AttributionTurn]
    voice_clips: list[SpeakerVoiceSample]

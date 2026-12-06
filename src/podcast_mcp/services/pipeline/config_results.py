from collections.abc import Mapping
from typing import Any, Literal, NotRequired

from typing_extensions import TypedDict

from podcast_mcp.export.presets import ExportPresetCatalogue


class FfmpegStatus(TypedDict):
    state: Literal["installed", "missing"]
    path: NotRequired[str]
    source: NotRequired[str]
    hint: NotRequired[str]


ComponentStatuses = TypedDict(
    "ComponentStatuses",
    {
        "ffmpeg": FfmpegStatus,
        "whisper": Mapping[str, Any],
        "rnnoise": Mapping[str, Any],
        "word-aligner": Mapping[str, Any],
    },
)


class ConfigPayload(TypedDict):
    defaults: dict[str, Any]
    config: dict[str, Any]
    enabled_steps: list[str]
    unattended: bool
    steps: list[dict[str, Any]]
    params: list[dict[str, Any]]
    components: ComponentStatuses
    forced_alignment: dict[str, Any]
    whisper_models: list[dict[str, Any]]
    step_names: list[str]
    export_presets: ExportPresetCatalogue


class Reason(TypedDict):
    code: str
    message: str
    evidence: Mapping[str, Any]
    track_id: NotRequired[str]
    suggested_skip_steps: NotRequired[list[str]]


class _TrackId(TypedDict):
    track_id: str


class TrackRow(_TrackId, total=False):
    noise_floor_db: float | None
    peak_level_db: float | None
    rms_level_db: float | None
    flat_factor: float | None
    dynamic_range_db: float | None
    hum_detected: bool
    gate_risk: str | None
    gate_issue_count: int
    bleed_ratio: float | None
    digital_silence_fraction: float | None
    digital_silence_skipped: str


class ReportSummary(TypedDict):
    track_count: int
    reason_count: int
    tracks: list[TrackRow]


class PipelineTuning(TypedDict):
    proposed_config: dict[str, Any]
    patches: dict[str, Any]
    reasons: list[Reason]
    report_summary: ReportSummary


class AnalyzeWorkingSetResult(PipelineTuning):
    applied: bool
    config: NotRequired[ConfigPayload]

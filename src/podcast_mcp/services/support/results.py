from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal, NotRequired

from typing_extensions import TypedDict

DoctorStatus = Literal["ok", "fail", "warn"]


class DoctorCheckJson(TypedDict):
    status: DoctorStatus
    message: str
    extra: str | None


class DoctorReportJson(TypedDict):
    passed: bool
    error_count: int
    checks: list[DoctorCheckJson]


class FFmpegToolInfo(TypedDict):
    ok: bool
    version: str
    path: str
    source: NotRequired[str]
    build_id: NotRequired[str | None]


class VideoEncoderFailureInfo(TypedDict):
    encoder: str
    reason: str


class VideoEncoderProbeInfo(TypedDict):
    tier: Literal["hw", "openh264", "none"]
    encoder: str | None
    hw_status: str
    candidates_listed: list[str]
    failed_candidates: list[VideoEncoderFailureInfo]
    ffmpeg_sha256: str
    cached: bool
    draws_text: bool
    summary: str


class FFmpegProbeInfo(TypedDict):
    ffmpeg: FFmpegToolInfo
    ffprobe: FFmpegToolInfo
    video_encoder: NotRequired[VideoEncoderProbeInfo]


class PythonRuntimeInfo(TypedDict):
    version: str
    implementation: str


class SubmitBundleResult(TypedDict):
    status: str
    status_url: str
    support_reference: str | None
    issue_url: str | None


class ReportStatusResult(TypedDict):
    status: str
    issue_url: str | None
    support_reference: str | None


class GpuFlags(TypedDict):
    cuda: bool
    coreml: bool


class ProjectCounts(TypedDict):
    schema_version: str
    tracks: int
    clips: int
    decisions: int
    comments: int


class RedactKwargs(TypedDict):
    home: Path
    workspace: Path | None
    extra: list[tuple[Path, str]]
    field_names: frozenset[str]


class EpisodeNotOpenedPayload(TypedDict):
    code: str
    statement: str


class DiagnosticsOsInfo(TypedDict):
    system: str
    release: str
    machine: str


class DiagnosticsWhisperInfo(TypedDict):
    model: str
    cached: bool


class DiagnosticsMetaResult(TypedDict):
    report_available: bool
    pending_reports_count: int
    support_url: str
    privacy_url: str
    repository_url: str
    release_manifest_url: str | None


class DiagnosticsBundleResult(TypedDict):
    files: list[str]
    app_version: str
    created_at: str
    path: str
    filename: str
    support_url: str
    size_bytes: int


class DiagnosticsReportPayload(TypedDict):
    app_version: str
    python: PythonRuntimeInfo
    os: DiagnosticsOsInfo
    ffmpeg: FFmpegProbeInfo
    whisper: DiagnosticsWhisperInfo
    gpu: GpuFlags
    hardware: dict[str, Any]
    gui_dist_present: bool
    doctor: DoctorReportJson
    bootstrap: Mapping[str, Any]
    disk_free_bytes: int | None
    project: ProjectCounts | None
    jobs: list[dict[str, Any]]
    env: Mapping[str, str]
    created_at: str
    episode_not_opened: NotRequired[EpisodeNotOpenedPayload]

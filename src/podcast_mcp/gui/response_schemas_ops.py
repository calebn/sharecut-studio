"""Pydantic response schemas for Studio diagnostics, pipeline, and host utility routes (#3123)."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from podcast_mcp.gui.response_schemas import BootstrapWhisperModelChoiceResponse
from podcast_mcp.services.jobs import JobSnapshot
from podcast_mcp.services.support import OutboxState


class DiagnosticsMetaResponse(BaseModel):
    """Wire payload for ``GET /api/diagnostics``."""

    report_available: bool
    pending_reports_count: int
    support_url: str
    privacy_url: str
    repository_url: str
    release_manifest_url: str | None


class DiagnosticsBundleResponse(BaseModel):
    """Wire payload for ``POST /api/diagnostics/bundle``."""

    files: list[str]
    app_version: str
    created_at: str
    path: str
    filename: str
    support_url: str
    size_bytes: int


class DiagnosticsSubmitResponse(BaseModel):
    """Wire payload for ``POST /api/diagnostics/submit``."""

    status: str
    status_url: str
    support_reference: str | None
    issue_url: str | None


class DiagnosticsReportStatusResponse(BaseModel):
    """Wire payload for ``GET /api/diagnostics/report-status``."""

    status: str
    issue_url: str | None
    support_reference: str | None


class DiagnosticsOutboxEntryResponse(BaseModel):
    """Sanitized diagnostics outbox entry payload."""

    id: str
    state: OutboxState
    queued_at: str
    expires_at: str
    updated_at: str
    app_version: str
    bundle_size_bytes: int
    attempts: int
    has_local_payload: bool
    cancelled_in_flight: bool
    can_retry: bool
    can_cancel: bool
    can_discard_local: bool
    can_delete: bool
    last_error_code: str | None
    support_reference: str | None
    status_url: str | None
    report_status: str | None
    issue_url: str | None
    accepted_at: str | None
    receipt_expires_at: str | None


class DiagnosticsOutboxListResponse(BaseModel):
    """Wire payload for ``GET /api/diagnostics/outbox``."""

    entries: list[DiagnosticsOutboxEntryResponse]
    pending_count: int


class DiagnosticsOutboxDeleteResponse(BaseModel):
    """Wire payload for ``DELETE /api/diagnostics/outbox/{entry_id}``."""

    deleted: Literal[True]
    id: str


class PipelineStepsResponse(BaseModel):
    """Wire payload for ``GET /api/pipeline/steps``."""

    steps: list[str]


class PipelineStepMetaResponse(BaseModel):
    """One pipeline step definition in ``PipelineConfigResponse.steps``."""

    id: str
    index: int
    group: str
    title: str
    summary: str
    kind: Literal["tooling", "gate", "heuristic"]
    depends_on: list[str]
    requires_components: list[str]
    param_sections: list[str]
    enabled_by_default: bool


class PipelineParamFieldResponse(BaseModel):
    """One curated pipeline parameter field in ``PipelineConfigResponse.params``."""

    path: str
    label: str
    description: str
    type: Literal["number", "integer", "boolean", "string", "enum", "object"]
    default: Any
    group: Literal["common", "advanced"]
    section: str
    affects: list[str]
    minimum: float | None = None
    maximum: float | None = None
    unit: str | None = None
    enum: list[str] | None = None


class PipelineFfmpegComponentResponse(BaseModel):
    """FFmpeg readiness block inside ``PipelineConfigResponse.components``."""

    state: Literal["installed", "missing"]
    path: str | None = None
    source: str | None = None
    hint: str | None = None


class PipelineModelComponentResponse(BaseModel):
    """Model readiness block inside ``PipelineConfigResponse.components``."""

    id: str | None = None
    state: str
    model: str | None = None
    label: str | None = None
    purpose: str | None = None
    tier: Literal["required", "recommended"] | None = None
    size: str | None = None
    size_bytes: int | None = None
    path: str | None = None
    hint: str | None = None
    bootstrap: str | None = None


class PipelineComponentsResponse(BaseModel):
    """Host component readiness map inside ``PipelineConfigResponse``."""

    model_config = ConfigDict(populate_by_name=True)

    ffmpeg: PipelineFfmpegComponentResponse
    whisper: PipelineModelComponentResponse
    rnnoise: PipelineModelComponentResponse
    word_aligner: PipelineModelComponentResponse = Field(alias="word-aligner")


class PipelineForcedAlignmentResponse(BaseModel):
    """Resolved forced-alignment availability inside ``PipelineConfigResponse``."""

    enabled: bool
    model: str | None
    requested: bool | None
    installed: bool
    blocked: bool
    reason: str


class ExportPresetResponse(BaseModel):
    """One ordinary audio format offered by the server, not a configured recipe."""

    key: Literal["wav", "mp3", "flac", "m4a"]
    spec: dict[str, Any]
    encoder: str
    muxer: str
    label: str
    guidance: str
    available: bool
    unavailable_reason: str | None


class ExportPresetCatalogueResponse(BaseModel):
    deliver: list[ExportPresetResponse]
    bounce: list[ExportPresetResponse]


class PipelineConfigResponse(BaseModel):
    """Wire payload for ``GET /api/pipeline/config`` and ``PUT /api/pipeline/config``."""

    defaults: dict[str, Any]
    config: dict[str, Any]
    enabled_steps: list[str]
    unattended: bool
    steps: list[PipelineStepMetaResponse]
    params: list[PipelineParamFieldResponse]
    components: PipelineComponentsResponse
    forced_alignment: PipelineForcedAlignmentResponse
    whisper_models: list[BootstrapWhisperModelChoiceResponse]
    step_names: list[str]
    export_presets: ExportPresetCatalogueResponse


class PipelineStatusResponse(BaseModel):
    """Wire payload for ``GET /api/pipeline/status``."""

    running: bool
    job: JobSnapshot | None
    jobs: list[JobSnapshot]
    running_count: int
    waiting_for_setup: bool | None = None


class PipelineSetupRunResponse(BaseModel):
    """Wire payload for ``POST /api/pipeline/setup-run``."""

    queued: bool


class PipelineJobResponse(BaseModel):
    """Wire payload for pipeline job start/retry/cancel endpoints."""

    job: JobSnapshot


class HealthResponse(BaseModel):
    """Wire payload for ``GET /api/health``."""

    ok: Literal[True]


class FeaturesManifestResponse(BaseModel):
    """Wire payload for ``GET /api/features``."""

    api_version: int
    features: list[str]


class ImportInboxDropResponse(BaseModel):
    """Wire payload for ``DELETE /api/import/inbox/{inbox_id}``."""

    dropped: str

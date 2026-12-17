from collections.abc import Mapping
from typing import Any, Literal, NotRequired

from typing_extensions import TypedDict

from podcast_mcp.export.render_record import ExportCurrencyKind
from podcast_mcp.services.pipeline.export_config import ExportSettingsRecord


class ExportQcSummary(TypedDict):
    ok: bool
    issues: list[str]
    warnings: list[str]


class PipelineRunJobResult(TypedDict):
    export_qc: ExportQcSummary
    export_qc_path: str | None


class AudioExportJobResult(TypedDict):
    paths: list[str]
    master: Mapping[str, Any] | None
    edit_head_id: NotRequired[str]
    applied_settings: NotRequired[ExportSettingsRecord]


class VariantJobResult(TypedDict):
    file_ids: list[str]
    target: str
    master: Mapping[str, Any]
    edit_head_id: str | None
    applied_settings: NotRequired[ExportSettingsRecord]


class ExportMasterQcStatus(TypedDict):
    target_integrated_lufs: float | None
    target_true_peak_db: float | None
    qc_true_peak_tolerance_db: float
    measured_integrated_lufs: float | None
    measured_true_peak_db: float | None
    too_loud: bool
    loudness_changed_lufs: float | None


class DeliverExportStatus(TypedDict):
    exporting: bool
    marker_only_exporting: bool
    currency: ExportCurrencyKind
    export_id: str | None
    finished_at: str | None
    edit_head_id: str | None
    applied_settings: Mapping[str, Any] | None
    configured_settings: ExportSettingsRecord | None
    configured_unavailable_code: Literal["export_settings_unavailable"] | None
    master_qc: ExportMasterQcStatus | None

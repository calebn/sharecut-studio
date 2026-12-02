from collections.abc import Mapping
from typing import Any, NotRequired

from typing_extensions import TypedDict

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

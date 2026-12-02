from __future__ import annotations

from pathlib import Path
from typing import get_type_hints

from podcast_mcp.engines.mastering import MasterQcLimits, MasterTarget
from podcast_mcp.services.pipeline import AudioExportResult, PipelineRunResult
from podcast_mcp.services.pipeline.export_config import ExportSettingsEvidence, ExportSettingsRecord
from podcast_mcp.services.pipeline.service_results import (
    AudioExportJobResult,
    ExportQcSummary,
    PipelineRunJobResult,
)


def _keys(typed: type) -> set[str]:
    return set(get_type_hints(typed))


def test_pipeline_run_job_result_keys_are_exactly_the_typed_dict() -> None:
    run = PipelineRunResult(
        last_step="export_deliverables",
        steps=[],
        export_qc={"ok": True, "issues": [], "warnings": [], "timebase": {}},
        export_qc_path=Path("export_qc.json"),
    )
    result = run.job_result()
    assert result is not None
    assert set(result) == _keys(PipelineRunJobResult) == PipelineRunJobResult.__required_keys__
    assert set(result["export_qc"]) == _keys(ExportQcSummary) == ExportQcSummary.__required_keys__
    assert PipelineRunResult(last_step="x", steps=[]).job_result() is None


def test_audio_export_job_result_optional_keys_follow_the_evidence() -> None:
    required = AudioExportJobResult.__required_keys__
    optional = AudioExportJobResult.__optional_keys__
    assert required == {"paths", "master"}
    assert optional == {"edit_head_id", "applied_settings"}
    bare = AudioExportResult([Path("a.wav")], None).job_result()
    assert set(bare) == required
    evidence = ExportSettingsEvidence("basis", None, MasterTarget(), MasterQcLimits(), ("wav",))
    full = AudioExportResult([Path("a.wav")], {"measured": None}, "head", evidence).job_result()
    assert set(full) == required | optional
    assert set(full["applied_settings"]) == _keys(ExportSettingsRecord)

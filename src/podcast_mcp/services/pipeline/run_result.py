"""What a pipeline run came to: its steps and, when it exported, the verdict on the files."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from podcast_mcp.models import EpisodeProject, PipelineRun, PipelineStepLog
from podcast_mcp.pipeline import steps as pipeline_steps
from podcast_mcp.services.pipeline.service_results import PipelineRunJobResult
from podcast_mcp.util.text import count_noun


def format_export_qc_lines(
    export_qc: Mapping[str, Any] | None, qc_path: Path | str | None
) -> list[str]:
    """`Export QC: ok|FAILED (N issue[s]), M warning[s] (<path>)` plus one `  - issue` line each; [] if no export ran."""
    if export_qc is None:
        return []
    verdict = "ok" if export_qc.get("ok") else "FAILED"
    issues = list(export_qc.get("issues") or [])
    warnings = list(export_qc.get("warnings") or [])
    lines = [
        f"Export QC: {verdict} ({count_noun(len(issues), 'issue')}), "
        f"{count_noun(len(warnings), 'warning')} ({qc_path})"
    ]
    lines.extend(f"  - {issue}" for issue in issues)
    return lines


def format_step_lines(steps: Sequence[PipelineStepLog]) -> list[str]:
    """One `  <status> <step>[: <summary>]` line per step this run logged, as CLI `pipeline run` prints."""
    lines = []
    for log in steps:
        line = f"  {log.status:<5} {log.step}"
        lines.append(f"{line}: {log.message}" if log.message else line)
    return lines


@dataclass(frozen=True)
class PipelineRunResult:
    """Outcome of a `PipelineService.run()` call: the last step and this run's QC verdict."""

    last_step: str
    steps: list[PipelineStepLog]
    export_qc: dict[str, Any] | None = None
    export_qc_path: Path | None = None

    @property
    def ok(self) -> bool:
        """True when this run exported no QC (nothing to fail), or its QC verdict is ok."""
        return self.export_qc is None or bool(self.export_qc.get("ok"))

    def qc_report_lines(self) -> list[str]:
        """This run's export QC verdict lines (empty when the run did not export)."""
        return format_export_qc_lines(self.export_qc, self.export_qc_path)

    def job_result(self) -> PipelineRunJobResult | None:
        """Compact QC verdict for a Studio job's terminal `result`; None when the run did not export."""
        if self.export_qc is None:
            return None
        return {
            "export_qc": {
                "ok": bool(self.export_qc.get("ok")),
                "issues": list(self.export_qc.get("issues") or []),
                "warnings": list(self.export_qc.get("warnings") or []),
            },
            "export_qc_path": str(self.export_qc_path) if self.export_qc_path else None,
        }


def run_result(project: EpisodeProject, pipeline_run: PipelineRun) -> PipelineRunResult:
    """What the run that just ended on ``project`` came to."""
    last_step = project.last_completed_step or ""
    exported_ok = any(
        log.step == "export_deliverables" and log.status == "ok" for log in pipeline_run.steps
    )
    export_qc: dict[str, Any] | None = None
    qc_path: Path | None = None
    if exported_ok:
        qc_path = pipeline_steps.export_qc_path(project)
        try:
            export_qc = pipeline_steps.read_export_qc(project)
        except ValueError as exc:
            export_qc = {
                "ok": False,
                "issues": [f"export_qc.json unreadable: {exc}"],
                "warnings": [],
            }
        if export_qc is None:
            export_qc = {
                "ok": False,
                "issues": ["export_qc.json missing after export"],
                "warnings": [],
            }
    return PipelineRunResult(
        last_step=last_step,
        steps=list(pipeline_run.steps),
        export_qc=export_qc,
        export_qc_path=qc_path,
    )

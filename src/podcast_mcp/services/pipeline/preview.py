from __future__ import annotations

import json
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.transcript_reconcile import maybe_auto_reconcile
from podcast_mcp.engines.analysis_policy import AnalysisPolicy
from podcast_mcp.engines.play_audit import premix_path
from podcast_mcp.engines.reconciliation_state import (
    audio_state_fingerprint,
    mark_reconciliation_fresh,
    mark_reconciliation_stale,
    reconciliation_is_stale,
)
from podcast_mcp.models import EpisodeProject
from podcast_mcp.pipeline import PipelineRunner
from podcast_mcp.services.pipeline.preview_results import PreviewRender
from podcast_mcp.util.progress import NullProgress, ProgressReporter, resolve_progress_task
from podcast_mcp.util.project_state import with_render_lock


@with_render_lock
def rerender_preview(
    project: EpisodeProject,
    *,
    defaults: EffectiveConfig,
    reconcile: bool | None = None,
    progress: ProgressReporter | None = None,
    defer_reconcile: bool = False,
) -> PreviewRender:
    """Rebuild the timeline and mix, reconciling the transcript unless it is deferred.

    ``defer_reconcile`` returns at premix time with the project reconcile-stale and sets
    ``reconciliation_deferred`` and ``reconcile_fingerprint`` on an ok result, for the caller
    to reconcile afterward. A gated track still reconciles first, and a not-ok result is never
    marked deferred.
    """
    runner = PipelineRunner(defaults=defaults)
    policy = AnalysisPolicy.from_defaults(defaults)
    should_reconcile = reconcile
    if should_reconcile is None:
        should_reconcile = policy.reconcile_on_render and policy.transcript_mode != "off"
    reconcile_before_gate = should_reconcile and any(
        track.transcript_gate for track in project.tracks
    )
    reconcile_fingerprint_at_start = (
        audio_state_fingerprint(project, defaults=defaults) if should_reconcile else None
    )
    run_reconcile = bool(should_reconcile and reconciliation_is_stale(project, defaults=defaults))
    defer = defer_reconcile and run_reconcile and not reconcile_before_gate
    reconciliation_result: dict[str, Any] | None = None
    reconciled_fingerprint: str | None = None
    with resolve_progress_task(
        "render",
        "Rendering preview",
        total=3,
        prefer_parent=True,
        progress=progress,
    ) as task:
        if reconcile_before_gate and run_reconcile:
            reconciliation_result = maybe_auto_reconcile(
                project, force=True, policy=policy, defaults=defaults, progress=None
            )
            if not project.reconciliation_stale:
                reconciled_fingerprint = project.last_reconciliation_hash
        runner.run(project, only_step="assemble_timeline", progress=NullProgress())
        task.advance(1, message="Assembled timeline", total=3)
        runner.run(project, only_step="mix_with_music", progress=NullProgress())
        task.advance(1, message="Mixed music", total=3)
        premix = premix_path(project)
        edit_count = len(project.editorial.edit_log)
        if defer:
            mark_reconciliation_stale(project)
            task.advance(1, message="Mix ready", total=3)
        elif should_reconcile:
            if run_reconcile and not reconcile_before_gate:
                reconciliation_result = maybe_auto_reconcile(
                    project,
                    force=True,
                    policy=policy,
                    defaults=defaults,
                    progress=None,
                )
            elif run_reconcile and reconciled_fingerprint == audio_state_fingerprint(
                project, defaults=defaults
            ):
                mark_reconciliation_fresh(project, defaults=defaults)
            if reconciliation_result is not None:
                reconciliation_result["stale"] = project.reconciliation_stale
            elif (
                not run_reconcile
                and reconcile_fingerprint_at_start is not None
                and audio_state_fingerprint(project, defaults=defaults)
                == reconcile_fingerprint_at_start
            ):
                mark_reconciliation_fresh(project, defaults=defaults)
            message = "Reconciled transcript" if run_reconcile else "Reconciliation up to date"
            task.advance(1, message=message, total=3)
        else:
            mark_reconciliation_stale(project)
            task.advance(1, message="Skipped reconciliation", total=3)
        if not premix.is_file():
            out: PreviewRender = {
                "path": None,
                "ok": False,
                "edit_count": edit_count,
            }
            if reconciliation_result is not None:
                out["reconciliation"] = reconciliation_result
            return out
        out = {
            "path": str(premix),
            "ok": True,
            "edit_count": edit_count,
        }
        if reconciliation_result is not None:
            out["reconciliation"] = reconciliation_result
        if defer:
            _mark_deferred(out, project, defaults)
        return out


def _mark_deferred(out: PreviewRender, project: EpisodeProject, defaults: EffectiveConfig) -> None:
    out["reconciliation_deferred"] = True
    out["reconcile_fingerprint"] = audio_state_fingerprint(project, defaults=defaults)


def render_preview_result(
    project: EpisodeProject, *, defaults: EffectiveConfig, rerender: bool = True
) -> str:
    if rerender:
        info = rerender_preview(project, defaults=defaults)
    else:
        premix = premix_path(project)
        info = {
            "path": str(premix) if premix.is_file() else None,
            "ok": premix.is_file(),
            "edit_count": len(project.editorial.edit_log),
        }
    return json.dumps(info, indent=2)

from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.envelopes import apply_envelopes as apply_domain_envelopes
from podcast_mcp.engines.stale_audio_streams import stale_stream_files, stale_stream_lines
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.export.audio import ExportFormatSpec
from podcast_mcp.export.names import (
    classify_part_name,
    next_part_number,
    part_export_stem,
    part_stem_number,
    validate_part_name,
)
from podcast_mcp.export.part import (
    PartExport,
    check_part_target,
    export_part,
    validate_part_range,
)
from podcast_mcp.export.part_record import write_export_part
from podcast_mcp.models import (
    EpisodeProject,
    PipelineRun,
    PipelineStepLog,
)
from podcast_mcp.pipeline import PipelineRunner
from podcast_mcp.pipeline import steps as pipeline_steps
from podcast_mcp.pipeline.helpers import ffmpeg
from podcast_mcp.pipeline.results import StepReuseReporter
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import restore_freed
from podcast_mcp.services.pipeline.export_config import (
    ExportSettingsEvidence,
    canonical_export_defaults,
    canonical_settings_evidence,
)
from podcast_mcp.services.pipeline.export_variant import (
    ExportTarget,
    VariantExportResult,
    capture_variant_checkpoint,
    export_variant_bundle,
    project_commit_guard,
)
from podcast_mcp.services.pipeline.mutation import (
    submit_pipeline_mutation,
    submit_pipeline_save_merged,
)
from podcast_mcp.services.pipeline.preview import render_preview_result, rerender_preview
from podcast_mcp.services.pipeline.preview_results import PreviewRender
from podcast_mcp.services.pipeline.reconcile_background import (
    reserve_reconcile,
    start_reserved_reconcile,
)
from podcast_mcp.services.pipeline.run_intent import PipelineRetryUnavailable, PipelineRunIntent
from podcast_mcp.services.pipeline.service_results import AudioExportJobResult, PipelineRunJobResult
from podcast_mcp.util.atomic_render import recover_replace_journals
from podcast_mcp.util.coded_error import (
    CodedFileExistsError,
    CodedPermissionError,
    CodedValueError,
)
from podcast_mcp.util.export_marker import export_marker, merge_base_marker
from podcast_mcp.util.model_missing import ModelMissing
from podcast_mcp.util.owned_stage import owned_stage_supported
from podcast_mcp.util.progress import (
    ProgressReporter,
    raise_if_cancel_requested,
    resolve_progress_task,
)
from podcast_mcp.util.project_state import (
    FileRevision,
    project_file_revision,
    render_cancel_scope,
    render_lock,
)
from podcast_mcp.util.text import count_noun, signed_number

log = logging.getLogger(__name__)

EXPORT_CANCELLED = "Export cancelled"


def _existing_part_files(
    export_dir: Path, episode_name: str, stem: str, overwrite: bool
) -> list[Path]:
    """The earlier files of Part *stem*; ``export_part_name_exists`` when there are some and
    *overwrite* is off, ``export_part_name_reserved`` when the name is not the Part's to take."""
    existing = classify_part_name(export_dir, episode_name, stem)
    if existing and not overwrite:
        names = ", ".join(path.name for path in existing)
        raise CodedFileExistsError(
            f"A part named '{stem}' already exists ({names}). "
            "Choose another name, or overwrite to replace it.",
            code="export_part_name_exists",
        )
    return existing


def validate_part_request(
    project_path: Path,
    start_s: float,
    end_s: float,
    target: ExportTarget | None,
    name: str | None = None,
    overwrite: bool = False,
) -> str | None:
    """Raise a coded error unless a Part of this range and name is allowed for this project.

    ``export_range_target_conflict`` with a named target; ``export_range_invalid`` for a range
    that is not finite, ends before it starts, is under a second or leaves the timeline;
    ``export_part_name_invalid`` for a name that cannot be a file name. The name check against
    the export folder (``export_part_name_exists``, ``export_part_name_reserved``) is advisory
    here; ``PipelineService.export_part`` repeats it under the render lock. Returns the
    normalised name, or ``None`` when none was given.
    """
    check_part_target(target)
    ws = ProjectWorkspace.open(project_path, adopt=False)
    validate_part_range(start_s, end_s, timeline_duration_sec(ws.project))
    if name is None:
        return None
    stem = validate_part_name(name, ws.project.name)
    _existing_part_files(ws.project.export_dir(), ws.project.name, stem, overwrite)
    return stem


def stale_stream_notices(project: EpisodeProject) -> list[str]:
    """Notice lines for multi-stream media analyzed before analysis read the first stream."""
    return stale_stream_lines(project, stale_stream_files(project))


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


@dataclass(frozen=True)
class AudioExportResult:
    """The files an export wrote, and the master they were encoded from."""

    paths: list[Path]
    # ``master_qc.json``: the configured target and ceiling, the measured master and the
    # verdict. None when the master has no QC report.
    master: dict[str, Any] | None
    edit_head_id: str | None = None
    applied_settings: ExportSettingsEvidence | None = None

    def master_summary(self) -> str:
        """One line naming the configured target and ceiling and what the master measured."""
        if not self.master:
            return "Master QC report missing"
        target = (
            f"{signed_number(self.master['target_integrated_lufs'])} LUFS / "
            f"{signed_number(self.master['target_true_peak_db'])} dBTP"
        )
        measured = self.master.get("measured") or {}
        if measured.get("integrated_lufs") is None:
            return f"Mastered to target {target} (loudness unmeasured)"
        peak = measured.get("true_peak_db")
        # None (unread, or digital silence, which the parser stores as None) and non-finite
        # values are not a level; neither are bools or strings.
        peak_text = (
            f"{signed_number(peak)} dBTP"
            if isinstance(peak, int | float) and not isinstance(peak, bool) and math.isfinite(peak)
            else "no true-peak reading"
        )
        return (
            f"Mastered to target {target}; "
            f"measured {signed_number(measured['integrated_lufs'])} LUFS / "
            f"{peak_text}"
        )

    def job_result(self) -> AudioExportJobResult:
        result: AudioExportJobResult = {
            "paths": [str(p) for p in self.paths],
            "master": self.master,
        }
        if self.edit_head_id is not None:
            result["edit_head_id"] = self.edit_head_id
        if self.applied_settings is not None:
            result["applied_settings"] = self.applied_settings.to_record()
        return result


class PipelineService:
    def __init__(self, workspace: ProjectWorkspace) -> None:
        self.ws = workspace

    def _run_defaults(self) -> EffectiveConfig:
        """The config a run or export uses: the Pipeline tab's staged working set, else shipped defaults."""
        from podcast_mcp.services.pipeline.config import run_defaults_for

        return dict(run_defaults_for(self.ws.path))

    def run(
        self,
        *,
        from_step: str | None = None,
        only_step: str | None = None,
        skip_steps: list[str] | None = None,
        progress: ProgressReporter | None = None,
        unattended: bool = False,
        config: Mapping[str, Any] | None = None,
        cancel_check: Callable[[], bool] | None = None,
        on_model_wait: Callable[[PipelineRunIntent | PipelineRetryUnavailable], None] | None = None,
        on_step_reuse: StepReuseReporter | None = None,
    ) -> PipelineRunResult:
        from podcast_mcp.services.pipeline.config import merge_pipeline_config

        defaults = (
            dict(merge_pipeline_config(config)) if config is not None else self._run_defaults()
        )
        restore_freed(self.ws, cancel_check=cancel_check)
        with merge_base_marker(self.ws.project):
            return self._run_effective(
                defaults=copy.deepcopy(defaults),
                from_step=from_step,
                only_step=only_step,
                skip_steps=skip_steps,
                progress=progress,
                unattended=unattended,
                cancel_check=cancel_check,
                on_model_wait=on_model_wait,
                on_step_reuse=on_step_reuse,
            )

    def retry(
        self,
        intent: PipelineRunIntent,
        *,
        progress: ProgressReporter | None = None,
        cancel_check: Callable[[], bool] | None = None,
        on_model_wait: Callable[[PipelineRunIntent | PipelineRetryUnavailable], None] | None = None,
        on_step_reuse: StepReuseReporter | None = None,
    ) -> PipelineRunResult:
        restore_freed(self.ws, cancel_check=cancel_check)
        with merge_base_marker(self.ws.project):
            return self._run_effective(
                defaults=copy.deepcopy(intent.config),
                from_step=intent.from_step,
                only_step=intent.only_step,
                skip_steps=list(intent.skip_steps) or None,
                progress=progress,
                unattended=intent.unattended,
                cancel_check=cancel_check,
                on_model_wait=on_model_wait,
                on_step_reuse=on_step_reuse,
                intent=intent,
            )

    def _run_effective(
        self,
        *,
        defaults: dict[str, Any],
        from_step: str | None,
        only_step: str | None,
        skip_steps: list[str] | None,
        progress: ProgressReporter | None,
        unattended: bool,
        cancel_check: Callable[[], bool] | None,
        on_model_wait: Callable[[PipelineRunIntent | PipelineRetryUnavailable], None] | None,
        on_step_reuse: StepReuseReporter | None,
        intent: PipelineRunIntent | None = None,
    ) -> PipelineRunResult:
        from podcast_mcp.services.pipeline.config import (
            ensure_whisper_cached_for_run,
            ensure_word_aligner_for_run,
            ensure_word_aligner_override_supported_for_run,
        )

        revision = intent.saved_revision if intent is not None else self.ws.loaded_file_revision
        targets_unchanged = True
        transcribe = defaults.get("transcribe", {})
        destructive = bool(
            transcribe.get("overwrite_edited")
            and (transcribe.get("overwrite") or transcribe.get("retime_words"))
        )

        def transcript_target() -> str:
            data = self.ws.project.transcript_data.model_dump(mode="json")
            return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()

        initial_target = transcript_target() if destructive else None

        def save_progress(history_label: str | None = None) -> None:
            nonlocal revision, targets_unchanged
            before = transcript_target() if destructive else None
            revision = None
            revision = submit_pipeline_save_merged(
                self.ws,
                history_label or "pipeline step",
                history_label=history_label,
            )
            if before is not None and before != transcript_target():
                targets_unchanged = False

        def catch_up() -> None:
            if project_file_revision(self.ws.project) != revision:
                save_progress()

        try:
            ensure_word_aligner_override_supported_for_run(
                defaults,
                resolved=True,
                from_step=from_step,
                only_step=only_step,
                skip_steps=skip_steps,
            )
            ensure_whisper_cached_for_run(
                config=defaults,
                resolved=True,
                from_step=from_step,
                only_step=only_step,
                skip_steps=skip_steps,
            )
            ensure_word_aligner_for_run(
                defaults,
                from_step=from_step,
                only_step=only_step,
                skip_steps=skip_steps,
                resolved=True,
            )
            with self.ws.transaction() if intent is not None else nullcontext():
                if intent is not None and (
                    self.ws.path.resolve() != intent.project_path
                    or self.ws.loaded_file_revision != intent.saved_revision
                ):
                    raise CodedValueError(
                        "The project changed. Review it before starting the run again.",
                        code="pipeline_retry_stale",
                    )
                self.ws.checkpoint()
                if initial_target is not None and initial_target != transcript_target():
                    targets_unchanged = False
                save_progress("before pipeline run")
            runner = PipelineRunner(defaults=copy.deepcopy(defaults))
            pipeline_run = runner.run(
                self.ws.project,
                from_step=from_step,
                only_step=only_step,
                skip_steps=skip_steps,
                on_step_complete=lambda step: save_progress(f"after {step}"),
                on_step_reuse=on_step_reuse,
                persist=save_progress,
                catch_up=catch_up,
                progress=progress,
                unattended=unattended,
                cancel_check=cancel_check,
            )
            save_progress("after pipeline run")
        except ModelMissing:
            if on_model_wait is not None:
                state: PipelineRunIntent | PipelineRetryUnavailable
                if not targets_unchanged:
                    state = PipelineRetryUnavailable("changed_targets")
                elif revision is None:
                    state = PipelineRetryUnavailable("unknown_revision")
                else:
                    state = PipelineRunIntent(
                        project_path=self.ws.path.resolve(),
                        config=copy.deepcopy(defaults),
                        from_step=from_step,
                        only_step=only_step,
                        skip_steps=tuple(skip_steps or []),
                        unattended=unattended,
                        saved_revision=revision,
                    )
                on_model_wait(state)
            raise
        return self._run_result(pipeline_run)

    def _run_result(self, pipeline_run: PipelineRun) -> PipelineRunResult:
        last_step = self.ws.project.last_completed_step or ""
        exported_ok = any(
            log.step == "export_deliverables" and log.status == "ok" for log in pipeline_run.steps
        )
        export_qc: dict[str, Any] | None = None
        qc_path: Path | None = None
        if exported_ok:
            qc_path = pipeline_steps.export_qc_path(self.ws.project)
            try:
                export_qc = pipeline_steps.read_export_qc(self.ws.project)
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

    def set_envelope(self, track_id: str, points: list[dict[str, Any]]) -> int:
        return self.set_envelopes({track_id: points})[track_id]

    @classmethod
    def apply_envelopes(
        cls, project: EpisodeProject, envelopes: Mapping[str, Sequence[Mapping[str, Any]]]
    ) -> Mapping[str, int]:
        return apply_domain_envelopes(project, envelopes)

    def set_envelopes(
        self,
        envelopes: Mapping[str, list[dict[str, Any]]],
        *,
        operation: str | None = None,
        label: str = "set envelope",
    ) -> Mapping[str, int]:
        return submit_pipeline_mutation(
            self.ws,
            label,
            lambda p: self.apply_envelopes(p, envelopes),
            before=f"before {label}",
            after=f"after {label} {', '.join(envelopes)}",
            operation=operation,
        )

    def _save_merged_callback(self, label: str) -> Callable[[], object]:
        return lambda: submit_pipeline_save_merged(self.ws, label)

    def _mutate_render_preview(
        self,
        fn: Callable[[Any], Any],
        *,
        on_committed: Callable[[FileRevision | None], None] | None = None,
    ) -> Any:
        return submit_pipeline_mutation(
            self.ws,
            "render preview",
            fn,
            before="before render preview",
            after="after render preview",
            operation="render_preview",
            on_committed=on_committed,
        )

    def reconcile_after_render(self, fingerprint: str | None) -> bool:
        """Reconcile a stale transcript under the render lock; True when it wrote the project.

        Skips, without touching the project, when it is already fresh or when its audio state no
        longer has ``fingerprint`` (``None`` skips that check). The check runs again on the
        project the write reloads under the lock, so an edit committed meanwhile is never
        reconciled against stems that do not match it.
        """
        from podcast_mcp.edits.transcript_reconcile import maybe_auto_reconcile
        from podcast_mcp.engines.reconciliation_state import (
            audio_state_fingerprint,
            reconciliation_is_stale,
        )
        from podcast_mcp.services.document_sync import SkipSystemMutation
        from podcast_mcp.util.project_state import render_lock as hold_render_lock

        with hold_render_lock(self.ws.project):
            current = ProjectWorkspace.open(self.ws.path)
            defaults = current.effective_config()
            if not reconciliation_is_stale(current.project, defaults=defaults):
                return False
            if (
                fingerprint is not None
                and audio_state_fingerprint(current.project, defaults=defaults) != fingerprint
            ):
                return False

            def reconcile(p: EpisodeProject) -> bool:
                if not reconciliation_is_stale(p, defaults=defaults):
                    raise SkipSystemMutation(False)
                if (
                    fingerprint is not None
                    and audio_state_fingerprint(p, defaults=defaults) != fingerprint
                ):
                    raise SkipSystemMutation(False)
                maybe_auto_reconcile(p, force=True, defaults=defaults)
                return True

            return bool(self._mutate_render_preview(reconcile))

    def render_preview(
        self,
        *,
        rerender: bool = True,
        progress: ProgressReporter | None = None,
        cancel_check: Callable[[], bool] | None = None,
        defer_reconcile: bool = False,
    ) -> PreviewRender:
        """Rebuild the premix and return at once, or only report it with ``rerender=False``.

        With ``defer_reconcile`` (the Studio render job), a stale transcript is not reconciled
        before returning: the result is marked ``reconciliation_deferred`` with the audio
        state's ``reconcile_fingerprint``, and a background thread reconciles it right after,
        so the job's done no longer includes the transcript reconcile.
        """
        if rerender:
            restore_freed(self.ws, cancel_check=cancel_check)
            reserved_fp: str | None = None
            result: PreviewRender | None = None

            def mutate(p: EpisodeProject) -> PreviewRender:
                nonlocal result
                result = rerender_preview(
                    p,
                    progress=progress,
                    defaults=self.ws.effective_config(),
                    defer_reconcile=defer_reconcile,
                )
                return result

            def reserve_on_commit(_rev: FileRevision | None) -> None:
                nonlocal reserved_fp
                if (
                    result is None
                    or not result.get("ok")
                    or not result.get("reconciliation_deferred")
                ):
                    return
                fingerprint = result.get("reconcile_fingerprint")
                if fingerprint is not None and reserve_reconcile(self.ws.path, fingerprint):
                    reserved_fp = fingerprint

            # submit_system_mutation re-reads the saved project under the cross-process lock,
            # so Refresh renders it. The render lock comes before project locks (lock order, #482).
            # The cancel scope also stops the render between its steps (assemble, mix).
            try:
                with render_cancel_scope(cancel_check), render_lock(self.ws.project):
                    result = self._mutate_render_preview(mutate, on_committed=reserve_on_commit)
            finally:
                if reserved_fp is not None:
                    start_reserved_reconcile(self.ws.path, reserved_fp)
            return result
        return cast(
            PreviewRender,
            json.loads(
                render_preview_result(
                    self.ws.project, rerender=False, defaults=self.ws.effective_config()
                )
            ),
        )

    def render_final(self) -> Path:
        # Lock, then checkpoint: the wait can last minutes and the render must see the
        # project as saved when it ends (#482). The steps' own render_lock re-enters this hold.
        restore_freed(self.ws)
        persist = self._save_merged_callback("render final")
        with merge_base_marker(self.ws.project), render_lock(self.ws.project):
            self.ws.checkpoint()
            PipelineRunner(defaults=self._run_defaults()).run(
                self.ws.project, from_step="master_loudness", persist=persist
            )
            persist()
        from podcast_mcp.export.names import sanitize_export_stem

        wav = self.ws.project.export_dir() / f"{sanitize_export_stem(self.ws.project.name)}.wav"
        return wav if wav.is_file() else self.ws.project.export_dir()

    def export_audio(
        self,
        formats: list[dict[str, Any]] | None = None,
        *,
        cancel_check: Callable[[], bool] | None = None,
    ) -> AudioExportResult:
        restore_freed(self.ws, cancel_check=cancel_check)
        defaults = canonical_export_defaults(self._run_defaults(), formats)
        captured: list[tuple[ExportFormatSpec, ...]] = []
        persist = self._save_merged_callback("export audio")
        from podcast_mcp.export.episode import export_episode_deliverables
        from podcast_mcp.util.progress import raise_if_cancel_requested, resolve_progress_task

        with (
            resolve_progress_task(
                "export",
                "Exporting deliverables",
                total=2,
                prefer_parent=True,
            ) as prog,
            merge_base_marker(self.ws.project),
            export_marker(self.ws.project),
        ):
            with render_lock(self.ws.project, cancel_check=cancel_check):
                # Checkpoint after the wait: a render that held the lock may have committed
                # edits and published hashes for them meanwhile (#482).
                self.ws.checkpoint()
                edit_head_id = self.ws.project.history.edit_head_id()
                raise_if_cancel_requested(cancel_check, EXPORT_CANCELLED)
                prog.set_phase("master", "Preparing mastered WAV…")
                mastered = pipeline_steps.ensure_current_master(self.ws.project, defaults)
                prog.advance(1, message="Mastered WAV ready")
                raise_if_cancel_requested(cancel_check, EXPORT_CANCELLED)
                prog.set_phase("encode", "Writing deliverables…")
                paths = export_episode_deliverables(
                    self.ws.project,
                    ffmpeg(),
                    mastered,
                    defaults,
                    cancel_check=cancel_check,
                    persist_project=persist,
                    capture_audio_plan=captured.append,
                )
            persist()
            result = AudioExportResult(
                paths,
                pipeline_steps.read_master_qc(self.ws.project),
                edit_head_id,
                canonical_settings_evidence(defaults, captured[0]) if captured else None,
            )
            prog.advance(1, message=f"Export complete. {result.master_summary()}")
            return result

    def export_part(
        self,
        start_s: float,
        end_s: float,
        formats: list[dict[str, Any]] | None = None,
        *,
        name: str | None = None,
        overwrite: bool = False,
        cancel_check: Callable[[], bool] | None = None,
    ) -> PartExport:
        """Export the timeline range ``[start_s, end_s)`` as ``name``, default the next ``<Episode> - Part N``.

        The Part is cut from the premix and mastered on its own to the export's target, so it
        lands on target whatever the rest of the episode measures. The episode's mastered
        audio, its QC, ``export_render.json`` and the feed are not touched. A default name takes the
        next number, picked under the render lock. A name that already has files is refused
        (``export_part_name_exists``) unless *overwrite*, which replaces every earlier file of that
        name, never the episode's own (``export_part_name_reserved``). ``edit_head_id`` goes to
        ``artifacts/export_parts.json`` for staleness. An overwrite an earlier process left half done
        is rolled back or finished first (``recover_replace_journals``).
        """
        restore_freed(self.ws, cancel_check=cancel_check)
        defaults = canonical_export_defaults(self._run_defaults(), formats)
        with resolve_progress_task(
            "export_part", "Exporting a part", total=2, prefer_parent=True
        ) as prog:
            with render_lock(self.ws.project, cancel_check=cancel_check):
                try:
                    recover_replace_journals(self.ws.project.export_dir(), self.ws.project.name)
                except OSError as exc:
                    raise CodedPermissionError(
                        "An earlier part export was interrupted and its files could not be "
                        "put back; they may be open in another program. Close it and export again.",
                        code="export_part_recovery_failed",
                    ) from exc
                self.ws.checkpoint()
                project = self.ws.project
                validate_part_range(start_s, end_s, timeline_duration_sec(project))
                if name is not None:
                    name = validate_part_name(name, project.name)
                stem = name or part_export_stem(
                    project.name, next_part_number(project.export_dir(), project.name)
                )
                number = part_stem_number(project.name, stem)
                existing = _existing_part_files(project.export_dir(), project.name, stem, overwrite)
                head = project.history.edit_head_id()
                raise_if_cancel_requested(cancel_check, EXPORT_CANCELLED)
                prog.set_phase("premix", "Preparing the mix…")
                pipeline_steps.ensure_current_premix(project, defaults)
                prog.advance(1, message="Mix ready")
                raise_if_cancel_requested(cancel_check, EXPORT_CANCELLED)
                prog.set_phase("encode", "Mastering and writing the part…")
                from podcast_mcp.engines.play_audit import premix_path

                result = export_part(
                    project,
                    ffmpeg(),
                    premix_path(project),
                    defaults,
                    start_s=start_s,
                    end_s=end_s,
                    stem=stem,
                    number=number,
                    replace=existing,
                    cancel_check=cancel_check,
                )
                try:
                    write_export_part(project, stem, number, head, start_s, end_s, result.paths)
                except (OSError, ValueError):
                    log.warning(
                        "could not record Part %s; it will list as not current",
                        stem,
                        exc_info=True,
                    )
            prog.advance(1, message=f"{stem} exported")
            return result

    def export_variant(
        self,
        target: ExportTarget,
        formats: list[dict[str, Any]] | None = None,
        *,
        cancel_check: Callable[[], bool] | None = None,
    ) -> VariantExportResult:
        """Export a named loudness variant from a positively verified current premix."""
        from podcast_mcp.util.progress import resolve_progress_task

        if not owned_stage_supported():
            raise CodedValueError(
                "This host cannot safely store isolated exports. Use the default export.",
                code="export_variant_storage_invalid",
            )

        restore_freed(self.ws, cancel_check=cancel_check)
        with (
            resolve_progress_task(
                "export_variant",
                "Exporting loudness variant",
                total=1,
                prefer_parent=True,
            ) as _progress,
            merge_base_marker(self.ws.project),
            render_lock(self.ws.project, cancel_check=cancel_check),
        ):
            self.ws.checkpoint()
            defaults = self._run_defaults()
            checkpoint = capture_variant_checkpoint(self.ws.project)

            def commit_guard(source_digest: str, identity: str) -> AbstractContextManager[str]:
                return project_commit_guard(
                    self.ws,
                    self._run_defaults,
                    target,
                    formats,
                    source_digest,
                    identity,
                    checkpoint,
                )

            result = export_variant_bundle(
                self.ws.project,
                defaults,
                target,
                formats,
                pipeline_steps.ffmpeg(),
                generation_edit_head_id=checkpoint.edit_head_id,
                cancel_check=cancel_check,
                commit_guard=commit_guard,
            )
            _progress.advance(1, message="Loudness variant complete")
            return result

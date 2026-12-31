from __future__ import annotations

import copy
import hashlib
import json
import logging
import math
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.envelopes import apply_envelopes as apply_domain_envelopes
from podcast_mcp.engines.stale_audio_streams import stale_stream_files, stale_stream_lines
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.export.audio import ExportFormatSpec
from podcast_mcp.export.episode import episode_destinations, refuse_when_all_is_cut
from podcast_mcp.export.names import (
    next_part_number,
    part_export_stem,
    part_stem_number,
    refuse_existing,
    validate_part_name,
)
from podcast_mcp.export.part import (
    PartExport,
    export_part,
    validate_part_range,
)
from podcast_mcp.export.part_record import write_export_part
from podcast_mcp.models import (
    EpisodeProject,
)
from podcast_mcp.pipeline import PipelineRunner, SavedProject
from podcast_mcp.pipeline import steps as pipeline_steps
from podcast_mcp.pipeline.helpers import ffmpeg
from podcast_mcp.pipeline.results import StepReuseReporter
from podcast_mcp.pipeline.run_dependencies import (
    DependencyFacet,
    run_input_facets,
    step_input_facets,
)
from podcast_mcp.pipeline.runner import select_pipeline_steps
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
from podcast_mcp.services.pipeline.part_request import existing_part_files
from podcast_mcp.services.pipeline.preview import render_preview_result, rerender_preview
from podcast_mcp.services.pipeline.preview_results import PreviewRender
from podcast_mcp.services.pipeline.reconcile_background import (
    reserve_reconcile,
    start_reserved_reconcile,
)
from podcast_mcp.services.pipeline.run_intent import PipelineRetryUnavailable, PipelineRunIntent
from podcast_mcp.services.pipeline.run_limits import runnable_config
from podcast_mcp.services.pipeline.run_result import PipelineRunResult, run_result
from podcast_mcp.services.pipeline.service_results import AudioExportJobResult
from podcast_mcp.util.atomic_render import recover_replace_journals
from podcast_mcp.util.coded_error import (
    CodedPermissionError,
    CodedValueError,
)
from podcast_mcp.util.export_marker import (
    ActiveRunHandle,
    ActiveRunScope,
    export_marker,
    merge_base_marker,
)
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
from podcast_mcp.util.text import signed_number

log = logging.getLogger(__name__)

EXPORT_CANCELLED = "Export cancelled"


def stale_stream_notices(project: EpisodeProject) -> list[str]:
    """Notice lines for multi-stream media analyzed before analysis read the first stream."""
    return stale_stream_lines(project, stale_stream_files(project))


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


def _selected_step_names(
    from_step: str | None,
    only_step: str | None,
    skip_steps: list[str] | None,
) -> list[str] | None:
    try:
        return [
            name for name, _ in select_pipeline_steps(from_step, only_step, set(skip_steps or []))
        ]
    except CodedValueError:
        return None


def _ensure_run_models(defaults: dict[str, Any], scope: ActiveRunScope) -> None:
    from podcast_mcp.services.pipeline.config import (
        ensure_whisper_cached_for_run,
        ensure_word_aligner_for_run,
        ensure_word_aligner_override_supported_for_run,
    )

    skip = list(scope.skip_steps) or None
    ensure_word_aligner_override_supported_for_run(
        defaults,
        resolved=True,
        from_step=scope.from_step,
        only_step=scope.only_step,
        skip_steps=skip,
    )
    ensure_whisper_cached_for_run(
        config=defaults,
        resolved=True,
        from_step=scope.from_step,
        only_step=scope.only_step,
        skip_steps=skip,
    )
    ensure_word_aligner_for_run(
        defaults,
        from_step=scope.from_step,
        only_step=scope.only_step,
        skip_steps=skip,
        resolved=True,
    )


def _model_wait_state(
    project_path: Path,
    defaults: dict[str, Any],
    scope: ActiveRunScope,
    *,
    targets_unchanged: bool,
    revision: FileRevision | None,
) -> PipelineRunIntent | PipelineRetryUnavailable:
    if not targets_unchanged:
        return PipelineRetryUnavailable("changed_targets")
    if revision is None:
        return PipelineRetryUnavailable("unknown_revision")
    return PipelineRunIntent(
        project_path=project_path.resolve(),
        config=copy.deepcopy(defaults),
        from_step=scope.from_step,
        only_step=scope.only_step,
        skip_steps=tuple(scope.skip_steps),
        unattended=scope.unattended,
        saved_revision=revision,
    )


def _transcript_target_hash(project: EpisodeProject) -> str:
    data = project.transcript_data.model_dump(mode="json")
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


class PipelineService:
    def __init__(self, workspace: ProjectWorkspace) -> None:
        self.ws = workspace

    def _run_defaults(self) -> EffectiveConfig:
        """The config a run or export uses: Prepare's staged working set, else shipped defaults."""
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
        job_id: str | None = None,
    ) -> PipelineRunResult:
        from podcast_mcp.services.pipeline.config import merge_project_config

        defaults = runnable_config(
            merge_project_config(self.ws.path, config)
            if config is not None
            else self._run_defaults(),
            from_step=from_step,
            only_step=only_step,
            skip_steps=skip_steps,
        )
        restore_freed(self.ws, cancel_check=cancel_check)
        scope = ActiveRunScope(
            kind="pipeline",
            steps=_selected_step_names(from_step, only_step, skip_steps),
            completed_steps=0,
            job_id=job_id,
            from_step=from_step,
            only_step=only_step,
            skip_steps=list(skip_steps or []),
            unattended=unattended,
        )
        with merge_base_marker(self.ws.project, scope=scope) as run_handle:
            return self._run_effective(
                defaults=copy.deepcopy(defaults),
                scope=scope,
                progress=progress,
                cancel_check=cancel_check,
                on_model_wait=on_model_wait,
                on_step_reuse=on_step_reuse,
                run_handle=run_handle,
            )

    def retry(
        self,
        intent: PipelineRunIntent,
        *,
        progress: ProgressReporter | None = None,
        cancel_check: Callable[[], bool] | None = None,
        on_model_wait: Callable[[PipelineRunIntent | PipelineRetryUnavailable], None] | None = None,
        on_step_reuse: StepReuseReporter | None = None,
        job_id: str | None = None,
    ) -> PipelineRunResult:
        restore_freed(self.ws, cancel_check=cancel_check)
        skip_list = list(intent.skip_steps) or None
        scope = ActiveRunScope(
            kind="pipeline",
            steps=_selected_step_names(intent.from_step, intent.only_step, skip_list),
            completed_steps=0,
            job_id=job_id,
            from_step=intent.from_step,
            only_step=intent.only_step,
            skip_steps=list(intent.skip_steps),
            unattended=intent.unattended,
        )
        with merge_base_marker(self.ws.project, scope=scope) as run_handle:
            return self._run_effective(
                defaults=copy.deepcopy(intent.config),
                scope=scope,
                progress=progress,
                cancel_check=cancel_check,
                on_model_wait=on_model_wait,
                on_step_reuse=on_step_reuse,
                intent=intent,
                run_handle=run_handle,
            )

    def _run_effective(
        self,
        *,
        defaults: dict[str, Any],
        scope: ActiveRunScope,
        progress: ProgressReporter | None,
        cancel_check: Callable[[], bool] | None,
        on_model_wait: Callable[[PipelineRunIntent | PipelineRetryUnavailable], None] | None,
        on_step_reuse: StepReuseReporter | None,
        intent: PipelineRunIntent | None = None,
        run_handle: ActiveRunHandle | None = None,
    ) -> PipelineRunResult:
        revision = intent.saved_revision if intent is not None else self.ws.loaded_file_revision
        targets_unchanged = True
        transcribe = defaults.get("transcribe", {})
        destructive = bool(
            transcribe.get("overwrite_edited")
            and (transcribe.get("overwrite") or transcribe.get("retime_words"))
        )
        initial_target = _transcript_target_hash(self.ws.project) if destructive else None

        def save_progress(
            history_label: str | None = None,
            *,
            required_facets: frozenset[DependencyFacet] | None = None,
        ) -> None:
            nonlocal revision, targets_unchanged
            before = _transcript_target_hash(self.ws.project) if destructive else None
            revision = None
            revision = submit_pipeline_save_merged(
                self.ws,
                history_label or "pipeline step",
                history_label=history_label,
                required_facets=required_facets,
            )
            if before is not None and before != _transcript_target_hash(self.ws.project):
                targets_unchanged = False

        def on_step_complete(step: str) -> None:
            save_progress(f"after {step}", required_facets=step_input_facets(step))
            if run_handle is not None:
                run_handle.mark_step_completed()

        def catch_up() -> None:
            if project_file_revision(self.ws.project) != revision:
                save_progress()

        try:
            _ensure_run_models(defaults, scope)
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
                if initial_target is not None and initial_target != _transcript_target_hash(
                    self.ws.project
                ):
                    targets_unchanged = False
                save_progress(
                    "before pipeline run",
                    required_facets=run_input_facets("pipeline", scope.steps),
                )
            runner = PipelineRunner(defaults=copy.deepcopy(defaults))
            pipeline_run = runner.run(
                self.ws.project,
                from_step=scope.from_step,
                only_step=scope.only_step,
                skip_steps=list(scope.skip_steps) or None,
                on_step_complete=on_step_complete,
                on_step_reuse=on_step_reuse,
                saved=SavedProject(save_progress, catch_up),
                progress=progress,
                unattended=scope.unattended,
                cancel_check=cancel_check,
            )
            save_progress("after pipeline run")
        except ModelMissing:
            if on_model_wait is not None:
                on_model_wait(
                    _model_wait_state(
                        self.ws.path,
                        defaults,
                        scope,
                        targets_unchanged=targets_unchanged,
                        revision=revision,
                    )
                )
            raise
        return run_result(self.ws.project, pipeline_run)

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

    def _save_merged_callback(
        self, label: str, *, required_facets: frozenset[DependencyFacet] | None = None
    ) -> Callable[[], object]:
        return lambda: submit_pipeline_save_merged(self.ws, label, required_facets=required_facets)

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

    def check_export_replaces(
        self, defaults: EffectiveConfig, replaceable: Collection[str] | None
    ) -> None:
        """Raise ``ExportFilesExistError`` if an episode export would replace another file."""
        if replaceable is None:
            return
        written, removed = episode_destinations(self.ws.project, defaults.get("export", {}))
        refuse_existing([*written, *removed], replaceable)

    def render_final(self, *, replaceable: Collection[str] | None = None) -> Path:
        self.check_export_replaces(self._run_defaults(), replaceable)
        # Lock, then checkpoint: the wait can last minutes and the render must see the
        # project as saved when it ends (#482). The steps' own render_lock re-enters this hold.
        restore_freed(self.ws)
        persist = self._save_merged_callback(
            "render final", required_facets=run_input_facets("render_final")
        )
        with (
            merge_base_marker(self.ws.project, scope=ActiveRunScope(kind="render_final")),
            render_lock(self.ws.project),
        ):
            self.ws.checkpoint()
            self.check_export_replaces(self._run_defaults(), replaceable)
            PipelineRunner(defaults=self._run_defaults()).run(
                self.ws.project, from_step="master_loudness", saved=SavedProject(persist)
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
        replaceable: Collection[str] | None = None,
        run_defaults: EffectiveConfig | None = None,
        job_id: str | None = None,
    ) -> AudioExportResult:
        """Export the episode. ``replaceable`` and ``run_defaults`` as in ``export_part``."""
        defaults = canonical_export_defaults(run_defaults or self._run_defaults(), formats)
        self.check_export_replaces(defaults, replaceable)
        restore_freed(self.ws, cancel_check=cancel_check)
        captured: list[tuple[ExportFormatSpec, ...]] = []
        persist = self._save_merged_callback(
            "export audio", required_facets=run_input_facets("export")
        )
        from podcast_mcp.export.episode import export_episode_deliverables
        from podcast_mcp.util.progress import raise_if_cancel_requested, resolve_progress_task

        with (
            resolve_progress_task(
                "export",
                "Exporting deliverables",
                total=2,
                prefer_parent=True,
            ) as prog,
            merge_base_marker(self.ws.project, scope=ActiveRunScope(kind="export", job_id=job_id)),
            export_marker(self.ws.project),
        ):
            with render_lock(self.ws.project, cancel_check=cancel_check):
                # Checkpoint after the wait: a render that held the lock may have committed
                # edits and published hashes for them meanwhile (#482).
                self.ws.checkpoint()
                self.check_export_replaces(defaults, replaceable)
                refuse_when_all_is_cut(self.ws.project)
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
        replaceable: Collection[str] | None = None,
        run_defaults: EffectiveConfig | None = None,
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

        ``replaceable`` names the files this call may replace (``None``: any), and
        ``run_defaults`` is the config to run with, by default the staged one.
        """
        restore_freed(self.ws, cancel_check=cancel_check)
        defaults = canonical_export_defaults(run_defaults or self._run_defaults(), formats)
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
                refuse_when_all_is_cut(project)
                validate_part_range(start_s, end_s, timeline_duration_sec(project))
                if name is not None:
                    name = validate_part_name(name, project.name)
                stem = name or part_export_stem(
                    project.name, next_part_number(project.export_dir(), project.name)
                )
                number = part_stem_number(project.name, stem)
                existing = existing_part_files(project.export_dir(), project.name, stem, overwrite)
                if replaceable is not None:
                    refuse_existing(existing, replaceable)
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
        job_id: str | None = None,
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
            merge_base_marker(self.ws.project, scope=ActiveRunScope(kind="export", job_id=job_id)),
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

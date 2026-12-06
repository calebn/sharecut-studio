from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.audibility_reuse import audibility_run_scope
from podcast_mcp.engines.reconciliation_state import (
    mark_reconciliation_stale,
    reconciliation_is_stale,
)
from podcast_mcp.engines.transcript_sync import (
    combined_inputs_key,
    rebuild_combined_if_inputs_moved,
)
from podcast_mcp.models import (
    EpisodeProject,
    PipelineRun,
    PipelineStepLog,
)
from podcast_mcp.pipeline import steps as pipeline_steps
from podcast_mcp.pipeline.results import StepOutcome, StepReuseReporter
from podcast_mcp.project.merge import (
    ProjectMergeConflict,
    project_merge_data,
    publish_project_changes,
)
from podcast_mcp.project.store import commit_landed
from podcast_mcp.util.progress import (
    ProgressReporter,
    bind_progress,
    progress_task,
    raise_if_cancel_requested,
    resolve_progress,
)
from podcast_mcp.util.project_state import (
    current_cancel_check,
    project_commit_lock,
    project_file_revision,
    project_state_lock,
    render_cancel_scope,
    step_copy,
)

logger = logging.getLogger(__name__)

StepFn = Callable[[EpisodeProject, dict[str, Any]], str | StepOutcome | None]


def _run_step_published(
    project: EpisodeProject,
    name: str,
    fn: StepFn,
    step_defaults: dict[str, Any],
    persist: Callable[[], object] | None = None,
) -> str | StepOutcome | None:
    """Run ``fn`` on a private copy of ``project``; publish its changes in one locked swap (#357).

    Render snapshots taken meanwhile see the project from before the step, never half of
    it, and the step's FFmpeg work holds no ``project_state_lock``. A failed or cancelled step
    (``CancelledProgress``, ``KeyboardInterrupt``) still publishes what it changed, as when
    steps mutated ``project`` in place; if that conflicts with a concurrent edit, the partial
    changes are dropped with a warning and the step's own exception propagates. ``step_copy``
    lets guards inside the step compare against the live project (``live_project``).
    A step must not hand ``work`` to work that outlives it: background jobs capture paths,
    not the project (``schedule_stem_waveforms`` resolves its refs before queueing).

    ``persist`` reaches the step as ``defaults["_pipeline_persist"]``: it publishes the
    step's changes so far, then saves, for a step that makes something public from state it
    just minted (the feed's identity) and must not rely on the save after the step.
    """
    with project_state_lock(project):
        work = project.model_copy(deep=True)
    # ``work`` equals ``project`` as of the copy and nothing else touches it, so its dump is
    # the merge base; taking it outside the lock keeps the locked section to the copy.
    base = project_merge_data(work)

    def persist_step() -> None:
        nonlocal base
        publish_project_changes(project, base, work)
        base = project_merge_data(work)
        if persist is not None:
            persist()

    if persist is not None:
        step_defaults = {**step_defaults, "_pipeline_persist": persist_step}
    try:
        with step_copy(project, work):
            summary = fn(work, step_defaults)
    except BaseException:
        try:
            publish_project_changes(project, base, work)
        except ProjectMergeConflict:
            logger.warning(
                "pipeline step %s failed; its partial changes conflict with a concurrent "
                "edit and were dropped",
                name,
            )
        except Exception:
            logger.exception(
                "pipeline step %s failed, and publishing its partial changes failed too", name
            )
        raise
    # A conflict here drops the step's project changes; stems, premix or master it already
    # wrote stay on disk. Each .hash names the snapshot it was built from, so freshness
    # judges them against the live project, and the re-run the conflict asks for reconciles.
    publish_project_changes(project, base, work)
    return summary


# Steps that change dialogue audio, which reconciliation measures. mix_with_music is not
# one: it only writes music/intro/outro envelopes and stems and mixes (#621). A stem step
# that rendered nothing is exempt only while the audio fingerprint still matches: the stem
# hash omits non-volume envelopes (pan) that the fingerprint covers.
AUDIO_AFFECTING_STEPS = frozenset(
    {
        "align_tracks",
        "extract_room_tone_beds",
        "fill_gate_holes",
        "clean_audio",
        "compress_tracks",
        "balance_tracks",
        "focus_from_transcript",
        "tighten_from_transcript",
        "apply_sound_actions",
        "render_dialogue_stems",
        "assemble_timeline",
    }
)

_STEP_MAP: dict[str, StepFn] = {
    "ingest_tracks": pipeline_steps.ingest_tracks,
    "transcribe_tracks": pipeline_steps.transcribe_tracks,
    "align_tracks": pipeline_steps.align_tracks,
    "require_align_accept": pipeline_steps.require_align_accept,
    "extract_room_tone_beds": pipeline_steps.extract_room_tone_beds,
    "merge_transcript": pipeline_steps.merge_transcript,
    "render_dialogue_stems": pipeline_steps.render_dialogue_stems,
    "reconcile_transcript": pipeline_steps.reconcile_transcript,
    "precorrect_transcript": pipeline_steps.precorrect_transcript,
    "require_transcript_refine": pipeline_steps.require_transcript_refine,
    "analyze_prosody": pipeline_steps.analyze_prosody,
    "analyze_focus_cuts": pipeline_steps.analyze_focus_cuts,
    "focus_from_transcript": pipeline_steps.focus_from_transcript,
    "analyze_fillers_pauses": pipeline_steps.analyze_fillers_pauses,
    "tighten_from_transcript": pipeline_steps.tighten_from_transcript,
    "apply_sound_actions": pipeline_steps.apply_sound_actions,
    "fill_gate_holes": pipeline_steps.fill_gate_holes,
    "clean_audio": pipeline_steps.clean_audio,
    "compress_tracks": pipeline_steps.compress_tracks,
    "balance_tracks": pipeline_steps.balance_tracks,
    "assemble_timeline": pipeline_steps.assemble_timeline,
    "mix_with_music": pipeline_steps.mix_with_music,
    "master_loudness": pipeline_steps.master_loudness,
    "export_deliverables": pipeline_steps.export_deliverables,
}

ORDERED_STEP_NAMES: list[str] = [
    "ingest_tracks",
    "transcribe_tracks",
    "align_tracks",
    "require_align_accept",
    "extract_room_tone_beds",
    "merge_transcript",
    "render_dialogue_stems",
    "reconcile_transcript",
    "precorrect_transcript",
    "require_transcript_refine",
    "analyze_prosody",
    "analyze_focus_cuts",
    "focus_from_transcript",
    "analyze_fillers_pauses",
    "tighten_from_transcript",
    "apply_sound_actions",
    "fill_gate_holes",
    "clean_audio",
    "compress_tracks",
    "balance_tracks",
    "assemble_timeline",
    "reconcile_transcript",
    "mix_with_music",
    "master_loudness",
    "export_deliverables",
]

PIPELINE_STEPS: list[tuple[str, StepFn]] = [(name, _STEP_MAP[name]) for name in ORDERED_STEP_NAMES]

STEP_NAMES = ORDERED_STEP_NAMES

TRANSCRIBE_STEP = "transcribe_tracks"


def _current_run(project: EpisodeProject, run: PipelineRun) -> PipelineRun:
    """The run as the project holds it now: a merged save can swap the object."""
    return next((r for r in project.pipeline_runs if r.id == run.id), run)


def _current_log(
    project: EpisodeProject, run: PipelineRun, log: PipelineStepLog
) -> PipelineStepLog:
    """The step log as the project holds it now: a merged publish can swap ``pipeline_runs``."""
    return next(
        (
            s
            for s in reversed(_current_run(project, run).steps)
            if s.step == log.step and s.started_at == log.started_at
        ),
        log,
    )


def select_pipeline_steps(
    from_step: str | None,
    only_step: str | None,
    skip_steps: set[str] | None = None,
) -> list[tuple[str, StepFn]]:
    """Resolve which pipeline steps will run for the given selection args."""
    skip = skip_steps or set()
    if only_step:
        if only_step not in _STEP_MAP:
            raise ValueError(f"unknown step: {only_step}")
        if only_step in skip:
            return []
        return [(only_step, _STEP_MAP[only_step])]

    steps_list = list(PIPELINE_STEPS)
    if from_step:
        if from_step not in _STEP_MAP:
            raise ValueError(f"unknown step: {from_step}")
        idx = STEP_NAMES.index(from_step)
        steps_list = steps_list[idx:]
    if skip:
        steps_list = [(n, fn) for n, fn in steps_list if n not in skip]
    return steps_list


def _complete_step(
    project: EpisodeProject, name: str, on_step_complete: Callable[[str], None]
) -> None:
    """Mark ``name`` done and let ``on_step_complete`` save it (and record ``after <name>``).

    If the save fails before the project file is replaced (a merge conflict, a failed
    commit or lock, an invalid history entry), the step is un-marked in memory so a later
    save cannot persist a step that never saved. If the file was replaced and only a later
    write failed, the saved state (step done) stays. The commit lock is held across the
    check so no other writer can replace the file in between.
    """
    previous_step = project.last_completed_step
    with project_commit_lock(project):
        before = project_file_revision(project)
        project.last_completed_step = name
        try:
            on_step_complete(name)
        except BaseException:
            # None (the file cannot be stat'ed) counts as not landed: never claim a step
            # that may not be saved.
            if not commit_landed(project, before):
                project.last_completed_step = previous_step
            raise


class PipelineRunner:
    def __init__(self, defaults: EffectiveConfig) -> None:
        self.defaults = defaults

    def run(
        self,
        project: EpisodeProject,
        *,
        from_step: str | None = None,
        only_step: str | None = None,
        skip_steps: list[str] | None = None,
        on_step_complete: Callable[[str], None] | None = None,
        on_step_reuse: StepReuseReporter | None = None,
        persist: Callable[[], object] | None = None,
        progress: ProgressReporter | None = None,
        unattended: bool = False,
        cancel_check: Callable[[], bool] | None = None,
    ) -> PipelineRun:
        run = PipelineRun(
            id=uuid.uuid4().hex[:12],
            started_at=datetime.now(UTC).isoformat(),
        )
        with project_state_lock(project):
            project.pipeline_runs.append(run)

        reporter = resolve_progress(progress)
        skip = set(skip_steps or [])
        unknown = skip - set(_STEP_MAP)
        if unknown:
            raise ValueError(f"unknown skip_steps: {sorted(unknown)}")
        selected = self._select_steps(from_step, only_step, skip)
        if not selected:
            raise ValueError("no pipeline steps selected to run")
        step_defaults = dict(self.defaults)
        if cancel_check is None:
            # A run nested in a cancellable scope (an MCP request, an outer run) keeps its check.
            cancel_check = current_cancel_check()
        if unattended:
            step_defaults["_pipeline_unattended"] = True
        if cancel_check is not None:
            step_defaults["_pipeline_cancel_check"] = cancel_check

        with (
            bind_progress(reporter),
            render_cancel_scope(cancel_check),
            audibility_run_scope(),
            progress_task(
                "pipeline",
                "Pipeline",
                total=len(selected),
                reporter=reporter,
                mark_id="pipeline",
            ) as pipe,
        ):
            for step_idx, (name, fn) in enumerate(selected, start=1):
                run = _current_run(project, run)
                # progress_task's __exit__ emits the pipe's cancel event for CancelledProgress.
                raise_if_cancel_requested(cancel_check, "Pipeline cancelled")
                log = PipelineStepLog(
                    step=name,
                    started_at=datetime.now(UTC).isoformat(),
                )
                run.steps.append(log)
                title = name
                try:
                    from podcast_mcp.pipeline.meta import step_meta

                    title = step_meta(name).title
                except KeyError:
                    pass
                with pipe.child(name, title) as step_prog:
                    # GUI job parser keys off "Running {step_id}" on the
                    # parent pipeline task (see services/jobs/reporter.JobProgressReporter).
                    # Do not prefix child phase with "Running " — that would
                    # double-append step rows in the GUI parser.
                    reporter.message("pipeline", f"Running {name}")
                    step_prog.set_phase("running", title)
                    try:
                        inputs_before = combined_inputs_key(project)
                        try:
                            outcome = _run_step_published(project, name, fn, step_defaults, persist)
                        except BaseException:
                            try:
                                with project_state_lock(project):
                                    rebuild_combined_if_inputs_moved(
                                        project, inputs_before, defaults=self.defaults
                                    )
                            except Exception:
                                logger.exception(
                                    "pipeline step %s failed, and rebuilding the combined "
                                    "transcript failed too",
                                    name,
                                )
                            raise
                        with project_state_lock(project):
                            rebuild_combined_if_inputs_moved(
                                project, inputs_before, defaults=self.defaults
                            )
                        summary = outcome.summary if isinstance(outcome, StepOutcome) else outcome
                        log = _current_log(project, run, log)
                        log.status = "ok"
                        if summary:
                            log.message = summary
                        log.finished_at = datetime.now(UTC).isoformat()
                        if name in AUDIO_AFFECTING_STEPS and (
                            not pipeline_steps.stem_render_was_noop(name, summary)
                            or reconciliation_is_stale(project, defaults=self.defaults)
                        ):
                            mark_reconciliation_stale(project)
                        if on_step_complete is None:
                            project.last_completed_step = name
                        else:
                            _complete_step(project, name, on_step_complete)
                        if (
                            on_step_reuse is not None
                            and isinstance(outcome, StepOutcome)
                            and outcome.reuse is not None
                        ):
                            on_step_reuse(name, outcome.reuse)
                        done_msg = f"Completed {name}"
                        if summary:
                            done_msg = f"{done_msg}: {summary}"
                        reporter.update(
                            "pipeline",
                            step_idx,
                            total=len(selected),
                            message=done_msg,
                        )
                        pipe.current = step_idx
                    except Exception as exc:
                        log = _current_log(project, run, log)
                        log.status = "error"
                        log.message = str(exc)
                        log.finished_at = datetime.now(UTC).isoformat()
                        raise

        return _current_run(project, run)

    def _select_steps(
        self,
        from_step: str | None,
        only_step: str | None,
        skip_steps: set[str] | None = None,
    ) -> list[tuple[str, StepFn]]:
        return select_pipeline_steps(from_step, only_step, skip_steps)

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.timeline_follow import seal_waiting_ranges, waiting_range_media
from podcast_mcp.edits.timeline_moves import take_moves, watching_moves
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
from podcast_mcp.pipeline.step_publish import publish_step
from podcast_mcp.project.merge import (
    ProjectMergeConflict,
    project_merge_data,
)
from podcast_mcp.project.store import commit_landed
from podcast_mcp.util.coded_error import CodedValueError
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


@dataclass(frozen=True)
class SavedProject:
    """How a run reaches the saved project between its steps' own saves."""

    #: Saves what the project has now.
    persist: Callable[[], object] | None = None
    #: Merges what others saved meanwhile into the project. It is called for a step that cut
    #: something, before the cuts are put on it, and no other save lands between that and the
    #: step's own.
    catch_up: Callable[[], object] | None = None


def _run_step_published(
    project: EpisodeProject,
    name: str,
    fn: StepFn,
    step_defaults: dict[str, Any],
    persist: Callable[[], object] | None = None,
    catch_up: Callable[[], object] | None = None,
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

    ``catch_up`` brings ``project`` up to date with the saved file. Only a step that cut
    something needs it: what others saved meanwhile has to move with the cuts.
    """
    with project_state_lock(project):
        work = project.model_copy(deep=True)
    # ``work`` equals ``project`` as of the copy and nothing else touches it, so its dump is
    # the merge base; taking it outside the lock keeps the locked section to the copy.
    base = project_merge_data(work)
    ranges = waiting_range_media(work)

    def publish(catch_up: Callable[[], object] | None = None) -> None:
        seal_waiting_ranges(work, ranges)
        moves = take_moves(work)
        if moves and catch_up is not None:
            catch_up()
        with project_state_lock(project):
            inputs_before = combined_inputs_key(project)
            publish_step(project, base, work, moves, step_name=name)
            rebuild_combined_if_inputs_moved(project, inputs_before, defaults=step_defaults)

    def persist_step() -> None:
        nonlocal base, ranges
        publish()
        base = project_merge_data(work)
        ranges = waiting_range_media(work)
        if persist is not None:
            persist()

    if persist is not None:
        step_defaults = {**step_defaults, "_pipeline_persist": persist_step}
    with watching_moves(work):
        try:
            with step_copy(project, work):
                summary = fn(work, step_defaults)
        except BaseException:
            try:
                publish()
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
        publish(catch_up)
    return summary


# Steps that change dialogue audio, which reconciliation measures. mix_with_music is not
# one: it only writes music/intro/outro envelopes and stems and mixes (#621). A stem step
# that rendered nothing is exempt only while the audio fingerprint still matches: the stem
# hash omits non-volume envelopes (pan) that the fingerprint covers.
AUDIO_AFFECTING_STEPS = frozenset(
    {
        "align_tracks",
        "debleed_tracks",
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
    "debleed_tracks": pipeline_steps.debleed_tracks,
    "extract_room_tone_beds": pipeline_steps.extract_room_tone_beds,
    "fill_gate_holes": pipeline_steps.fill_gate_holes,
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
    "debleed_tracks",
    "extract_room_tone_beds",
    "fill_gate_holes",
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
    "debleed_tracks",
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
EXPORT_STEP = "export_deliverables"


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
            raise CodedValueError(f"unknown step: {only_step}", code="pipeline_only_step_unknown")
        if only_step in skip:
            return []
        return [(only_step, _STEP_MAP[only_step])]

    steps_list = list(PIPELINE_STEPS)
    if from_step:
        if from_step not in _STEP_MAP:
            raise CodedValueError(f"unknown step: {from_step}", code="pipeline_from_step_unknown")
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


class _StepRun:
    """One step of a run, with its line in the run's log."""

    def __init__(
        self, project: EpisodeProject, run: PipelineRun, name: str, saved: SavedProject
    ) -> None:
        self.project, self.run, self.name, self.saved = project, run, name, saved
        self._caught_up = False
        self._log = PipelineStepLog(
            step=name, started_at=datetime.now(UTC).isoformat(), status="running"
        )
        run.steps.append(self._log)

    def _finish(self, status: str, message: str | None) -> None:
        log = _current_log(self.project, self.run, self._log)
        log.status = status
        if message:
            log.message = message
        log.finished_at = datetime.now(UTC).isoformat()

    def _catch_up_under(self, held: ExitStack) -> Callable[[], object] | None:
        """``catch_up`` under the commit lock, which stays with ``held``: nothing saves in between."""
        catch_up = self.saved.catch_up
        if catch_up is None:
            return None

        def caught_up() -> None:
            held.enter_context(project_commit_lock(self.project))
            catch_up()
            self._caught_up = True

        return caught_up

    def do(
        self,
        fn: StepFn,
        step_defaults: dict[str, Any],
        *,
        defaults: EffectiveConfig,
        on_step_complete: Callable[[str], None] | None,
    ) -> str | StepOutcome | None:
        """Run ``fn``, put its changes into the project and save them."""
        project, name = self.project, self.name
        published = False
        try:
            with ExitStack() as held:
                outcome = _run_step_published(
                    project,
                    name,
                    fn,
                    step_defaults,
                    self.saved.persist,
                    self._catch_up_under(held),
                )
                published = True
                summary = _summary(outcome)
                self._finish("ok", summary)
                if name in AUDIO_AFFECTING_STEPS and (
                    not pipeline_steps.stem_render_was_noop(name, summary)
                    or reconciliation_is_stale(project, defaults=defaults)
                ):
                    mark_reconciliation_stale(project)
                if on_step_complete is None:
                    project.last_completed_step = name
                else:
                    _complete_step(project, name, on_step_complete)
            return outcome
        except Exception as exc:
            self._finish("error", str(exc))
            if isinstance(exc, ProjectMergeConflict) and self._caught_up and not published:
                self._save_stopped()
            raise

    def _save_stopped(self) -> None:
        """Say in the saved project that the step stopped: catching up saved it as running."""
        if self.saved.persist is None:
            return
        try:
            self.saved.persist()
        except Exception:
            logger.warning("could not save that step %s stopped", self.name, exc_info=True)


def _summary(outcome: str | StepOutcome | None) -> str | None:
    return outcome.summary if isinstance(outcome, StepOutcome) else outcome


def _step_title(name: str) -> str:
    from podcast_mcp.pipeline.meta import step_meta

    try:
        return step_meta(name).title
    except KeyError:
        return name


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
        saved: SavedProject = SavedProject(),
        progress: ProgressReporter | None = None,
        unattended: bool = False,
        cancel_check: Callable[[], bool] | None = None,
    ) -> PipelineRun:
        """Run the selected steps on ``project``. ``on_step_complete`` saves each one's result."""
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
            raise CodedValueError(
                f"unknown skip_steps: {sorted(unknown)}", code="pipeline_skip_steps_unknown"
            )
        selected = self._select_steps(from_step, only_step, skip)
        if not selected:
            raise CodedValueError("no pipeline steps selected to run", code="pipeline_no_steps")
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
                step = _StepRun(project, run, name, saved)
                title = _step_title(name)
                with pipe.child(name, title) as step_prog:
                    # GUI job parser keys off "Running {step_id}" on the
                    # parent pipeline task (see services/jobs/reporter.JobProgressReporter).
                    # Do not prefix child phase with "Running " — that would
                    # double-append step rows in the GUI parser.
                    reporter.message("pipeline", f"Running {name}")
                    step_prog.set_phase("running", title)
                    outcome = step.do(
                        fn, step_defaults, defaults=self.defaults, on_step_complete=on_step_complete
                    )
                    if (
                        on_step_reuse is not None
                        and isinstance(outcome, StepOutcome)
                        and outcome.reuse is not None
                    ):
                        on_step_reuse(name, outcome.reuse)
                    done_msg = f"Completed {name}"
                    if summary := _summary(outcome):
                        done_msg = f"{done_msg}: {summary}"
                    reporter.update("pipeline", step_idx, total=len(selected), message=done_msg)
                    pipe.current = step_idx

        return _current_run(project, run)

    def _select_steps(
        self,
        from_step: str | None,
        only_step: str | None,
        skip_steps: set[str] | None = None,
    ) -> list[tuple[str, StepFn]]:
        return select_pipeline_steps(from_step, only_step, skip_steps)

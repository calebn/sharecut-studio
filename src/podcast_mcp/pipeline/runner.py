from __future__ import annotations

import logging
import uuid
from collections.abc import Callable
from contextlib import ExitStack
from datetime import UTC, datetime
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.comment_anchors import sync_comment_anchors
from podcast_mcp.edits.comment_remap import replay_moves
from podcast_mcp.edits.program_direct import redirect_after_moves
from podcast_mcp.edits.timeline_follow import seal_waiting_ranges, waiting_range_media
from podcast_mcp.edits.timeline_moves import TimelineMove, take_moves, watching_moves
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
    HISTORY_LINEAGE_CONFLICT,
    ProjectMergeConflict,
    adopt_project_state,
    descends_from_base,
    merged_project,
    project_merge_data,
    publish_project_changes,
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


def _placed_anew(before: dict[str, Any], after: dict[str, Any]) -> set[str]:
    """The tracks whose clips sit elsewhere, or play something else, than ``before``."""
    old, new = (
        {
            (c["track_id"], c["id"], c["timeline_start"], c["source_start"], c["source_end"])
            for c in side["timeline"]["clips"]
        }
        for side in (before, after)
    )
    return {track_id for track_id, *_ in old ^ new}


def _publish_step(
    project: EpisodeProject,
    base: dict[str, Any],
    work: EpisodeProject,
    moves: tuple[TimelineMove, ...],
) -> None:
    """Put a step's changes since ``base`` into ``project``; the caller holds its state lock.

    What was added to ``project`` meanwhile (a pinned shot, a title, a comment) has the times
    from before the step's cuts (``moves``), so it moves with them, as it would have had it
    been there when the step began.
    """
    if not moves:
        publish_project_changes(project, base, work)
        return
    theirs = project_merge_data(project)
    if theirs == base:
        adopt_project_state(project, work)
    elif not descends_from_base(base["history"], theirs["history"]):
        raise ProjectMergeConflict([HISTORY_LINEAGE_CONFLICT])
    else:
        made = project_merge_data(work)
        # Two cuts can give the same lane new clips each, which a merge by id would lay over
        # one another.
        if lanes := _placed_anew(base, made) & _placed_anew(base, theirs):
            raise ProjectMergeConflict([f"timeline.clips[{lane}]" for lane in sorted(lanes)])
        sides = [EpisodeProject.model_validate(side) for side in (base, theirs)]
        for side in sides:
            replay_moves(side, moves)
        moved_base, moved_theirs = (project_merge_data(side) for side in sides)
        merged = merged_project(moved_base, made, moved_theirs)
        sync_comment_anchors(merged)
        adopt_project_state(project, merged)
    redirect_after_moves(project, moves)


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
            _publish_step(project, base, work, moves)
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


def _held_catch_up(
    project: EpisodeProject, held: ExitStack, catch_up: Callable[[], object] | None
) -> Callable[[], object] | None:
    """``catch_up`` under the commit lock, which stays with ``held``: nothing saves in between."""
    if catch_up is None:
        return None

    def run() -> None:
        held.enter_context(project_commit_lock(project))
        catch_up()

    return run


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
        catch_up: Callable[[], object] | None = None,
        progress: ProgressReporter | None = None,
        unattended: bool = False,
        cancel_check: Callable[[], bool] | None = None,
    ) -> PipelineRun:
        """Run the selected steps on ``project``.

        ``catch_up`` merges what others saved meanwhile into ``project``. It is called for a
        step that cut something, before the cuts are put on it, and no other save lands
        between that and ``on_step_complete``.
        """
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
                        with ExitStack() as held:
                            outcome = _run_step_published(
                                project,
                                name,
                                fn,
                                step_defaults,
                                persist,
                                _held_catch_up(project, held, catch_up),
                            )
                            summary = (
                                outcome.summary if isinstance(outcome, StepOutcome) else outcome
                            )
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

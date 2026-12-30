"""Typed pipeline orchestration, held-run inspection, and export helpers for adapters."""

from __future__ import annotations

import copy
import functools
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from podcast_mcp.export.names import ExportFilesExistError
from podcast_mcp.export.part import PartRequest
from podcast_mcp.models import PipelineStepLog
from podcast_mcp.models.actor import HostAgent, agent_is_held, author_of, must_ask, peek_actor
from podcast_mcp.models.irreversible import Effect
from podcast_mcp.pipeline.meta import set_by_path
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import FEED_NOT_WRITTEN
from podcast_mcp.services.jobs import JobManager, JobOrigin, StepTiming
from podcast_mcp.services.pipeline.agent_export import (
    AgentSplitRun,
    export_split_run,
    queue_split_export,
    split_agent_run,
)
from podcast_mcp.services.pipeline.agent_limits import (
    agent_staged_config,
    held_agent_config,
    held_agent_run_config,
    held_agent_skip_steps,
    refuse_agent_export_args,
    refuse_held_agent_run_settings,
    refuse_held_agent_transcript_overwrite,
)
from podcast_mcp.services.pipeline.agent_runs import AgentRunPlan, plan_agent_run
from podcast_mcp.services.pipeline.config import (
    ConfigPayload,
    build_config_payload,
    config_store,
    ensure_whisper_cached_for_run,
    ensure_word_aligner_for_run,
    ensure_word_aligner_override_supported_for_run,
    merge_project_config,
    project_defaults,
    run_defaults_for,
    skip_steps_from_enabled,
    transcribe_run_config,
)
from podcast_mcp.services.pipeline.export_variant import ExportTarget
from podcast_mcp.services.pipeline.held_export import held_audio_request, held_part_request
from podcast_mcp.services.pipeline.models import OnnxOverrideUnsupportedError
from podcast_mcp.services.pipeline.project_settings import (
    room_tone_switch,
    shipped_room_tone_switch,
)
from podcast_mcp.services.pipeline.run_result import format_export_qc_lines, format_step_lines
from podcast_mcp.services.pipeline.service import PipelineService, stale_stream_notices
from podcast_mcp.util.coded_error import CodedError, CodedFileExistsError, CodedValueError
from podcast_mcp.util.dicts import get_by_path
from podcast_mcp.util.export_marker import export_in_progress
from podcast_mcp.util.model_missing import ModelMissing
from podcast_mcp.util.progress.task import HandedOff

if TYPE_CHECKING:
    from podcast_mcp.pipeline.working_set import WorkingSet

_HELD_RUN_NOTE = (
    " The run starts when the host approves. To see how it went, call pipeline_get_config_tool "
    "and read `run`."
)

_CONFIRM_EDITED = "transcribe.overwrite_edited"


class PipelineRunError(CodedError, RuntimeError):
    """A Studio pipeline job that failed or was cancelled, coded so its message reaches the
    MCP client: the failure's own code, else ``pipeline_failed`` or ``pipeline_cancelled``."""


@dataclass(frozen=True)
class PreparedAgentRunConfig:
    """Resolved staged/run config and skip steps for an MCP or Studio pipeline launch."""

    staged: Mapping[str, Any] | None
    skip_steps: list[str] | None
    run_config: Mapping[str, Any] | None


@dataclass(frozen=True)
class HostCommandPayload:
    """JSON-ready result payload from a host command or completed export part."""

    payload: Mapping[str, Any]


@dataclass(frozen=True)
class StudioPipelineRunSummary:
    """Newest Studio pipeline job summary for a project."""

    item_id: str | None
    status: str
    error: str | None
    error_code: str | None
    steps: list[Any]


@dataclass(frozen=True)
class StudioHeldJobSummary:
    """Newest Studio job summary per approved held item."""

    item_id: str
    kind: str
    status: str
    error: str | None
    error_code: str | None
    result: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class FinalRenderOutcome:
    """Outcome of rendering the final mastered deliverable or holding on existing files."""

    path: Path | None = None
    held_payload: Mapping[str, Any] | None = None
    feed_note: str | None = None


@dataclass(frozen=True)
class PipelineRunRequest:
    """Caller options for launching a pipeline run via MCP or Studio."""

    from_step: str | None = None
    only_step: str | None = None
    unattended: bool | None = None
    skip_steps: list[str] | None = None
    config: Mapping[str, Any] | None = None
    use_working_set: bool = True
    force_transcribe: bool = False
    retime_words: bool = False


@dataclass(frozen=True)
class PipelineRunHooks:
    """Injected model-check, runner, and cancellation collaborators for adapter patching."""

    pipeline_service_cls: Callable[[ProjectWorkspace], Any] = PipelineService
    ensure_override_supported: Callable[..., Any] = ensure_word_aligner_override_supported_for_run
    ensure_whisper: Callable[..., Any] = ensure_whisper_cached_for_run
    ensure_word_aligner: Callable[..., Any] = ensure_word_aligner_for_run
    cancel_check: Callable[[], bool] | None = None


@dataclass(frozen=True)
class PipelineRunOutcome:
    """Outcome of orchestrating a pipeline run: human summary text or held host payload."""

    text: str | None = None
    held_payload: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class ExportCancellationResult:
    """Result of requesting cancellation for an in-flight Studio export job."""

    cancelled: bool
    project_path: str
    job_id: str | None = None
    status: str | None = None


def format_run_message(
    last_step: str,
    job_result: Mapping[str, Any] | None,
    notices: Sequence[str] = (),
    steps: Sequence[PipelineStepLog] = (),
) -> str:
    """Format ``Completed through <step>``, per-step summaries, export QC lines, and notices."""
    qc = job_result or {}
    lines = [f"Completed through {last_step}"]
    lines.extend(format_step_lines(steps))
    lines.extend(format_export_qc_lines(qc.get("export_qc"), qc.get("export_qc_path")))
    lines.extend(notices)
    return "\n".join(lines)


def with_finished_steps(message: str, steps: Sequence[StepTiming]) -> str:
    """Append finished step summaries onto a failed or cancelled Studio job message."""
    done = [step for step in steps if step.status == "ok"]
    if not done:
        return message
    lines = [f"  ok    {s.name}: {s.summary}" if s.summary else f"  ok    {s.name}" for s in done]
    return "\n".join([message, "Finished before it stopped:", *lines])


def prepare_agent_run_configs(
    ws: ProjectWorkspace,
    working: WorkingSet | None,
    request: PipelineRunRequest = PipelineRunRequest(),
) -> PreparedAgentRunConfig:
    """Resolve staged config, effective run config, and skip steps respecting held limits."""
    held = agent_is_held(ws.project)
    if held:
        refuse_held_agent_run_settings(unattended=request.unattended, skip_steps=request.skip_steps)

    staged: Mapping[str, Any] | None = None
    if request.config is not None and held:
        staged = dict(
            held_agent_config(
                request.config, run_defaults_for(ws.path), base=project_defaults(ws.path)
            )
        )
    elif request.config is not None and working is not None and must_ask(Effect.STAGED_SETTINGS):
        merged = agent_staged_config(ws, request.config)
        staged = None if merged is None else dict(merged)
    elif request.config is not None:
        staged = dict(merge_project_config(ws.path, request.config))
    elif working is not None:
        staged = working.config

    skip_steps = request.skip_steps
    if skip_steps is None and working is not None and working.enabled_steps is not None:
        skip_steps = skip_steps_from_enabled(working.enabled_steps)

    run_config = transcribe_run_config(
        staged,
        force=request.force_transcribe,
        retime_words=request.retime_words,
        base=project_defaults(ws.path),
    )
    if held:
        run_config = held_agent_run_config(
            run_config if run_config is not None else run_defaults_for(ws.path)
        )
        skip_steps = held_agent_skip_steps(
            ws.project, run_config, request.from_step, request.only_step, skip_steps
        )
        refuse_held_agent_transcript_overwrite(
            ws.project, run_config, request.from_step, request.only_step, skip_steps
        )
    return PreparedAgentRunConfig(staged=staged, skip_steps=skip_steps, run_config=run_config)


def hold_agent_pipeline_run(project_path: Path | str, planned: AgentRunPlan) -> HostCommandPayload:
    """Submit a held ``RunPipeline`` command, annotating ``HeldForHost`` for callers."""
    from podcast_mcp.services.document_sync import HeldForHost, submit_host_command_result

    try:
        return HostCommandPayload(
            submit_host_command_result(str(project_path), "RunPipeline", planned)
        )
    except HeldForHost as held:
        held.envelope["message"] += _HELD_RUN_NOTE
        raise


def last_studio_pipeline_run(project_path: str) -> StudioPipelineRunSummary | None:
    """Return the newest Studio pipeline job summary for ``project_path``, if any."""
    from podcast_mcp.services.jobs import studio_job_manager

    manager = studio_job_manager()
    if manager is None:
        return None
    jobs = manager.status(project_path)["jobs"]
    job = next((j for j in jobs if j["kind"] == "pipeline"), None)
    if job is None:
        return None
    return StudioPipelineRunSummary(
        item_id=job.get("item_id"),
        status=job["status"],
        error=job["error"],
        error_code=job["error_code"],
        steps=job["steps"],
    )


def list_studio_held_runs(project_path: str) -> list[StudioHeldJobSummary]:
    """List the newest Studio job summary per approved held item for ``project_path``."""
    from podcast_mcp.services.jobs import studio_job_manager

    manager = studio_job_manager()
    if manager is None:
        return []
    runs: dict[str, StudioHeldJobSummary] = {}
    for job in manager.status(project_path)["jobs"]:
        item = str(job.get("item_id") or "")
        if not item or item in runs:
            continue
        status = job["status"]
        raw_error_code = job.get("error_code")
        error_code = raw_error_code if isinstance(raw_error_code, str) else None
        result: Mapping[str, Any] | None = None
        if job["kind"] in ("storage_sync", "storage_restore"):
            storage_result = job.get("result") or {}
            result = storage_result
            if storage_result.get("stopped_for_recording"):
                status = "stopped"
                error_code = "stopped_for_recording"
        runs[item] = StudioHeldJobSummary(
            item_id=item,
            kind=job["kind"],
            status=status,
            error=job["error"],
            error_code=error_code,
            result=result,
        )
    return list(runs.values())


def _agent_job_origin() -> JobOrigin:
    actor = peek_actor()
    return JobOrigin(author=author_of(actor) if isinstance(actor, HostAgent) else None)


def execute_studio_pipeline_run(
    jobs: JobManager,
    ws: ProjectWorkspace,
    *,
    from_step: str | None,
    only_step: str | None,
    skip_steps: list[str] | None,
    unattended: bool,
    run_config: Mapping[str, Any] | None,
    hooks: PipelineRunHooks = PipelineRunHooks(),
) -> str:
    """Validate models, run a Studio background pipeline job to completion, and format output."""
    hooks.ensure_override_supported(
        run_config, from_step=from_step, only_step=only_step, skip_steps=skip_steps
    )
    hooks.ensure_whisper(
        config=run_config, from_step=from_step, only_step=only_step, skip_steps=skip_steps
    )
    hooks.ensure_word_aligner(
        run_config, from_step=from_step, only_step=only_step, skip_steps=skip_steps
    )
    job = jobs.start(
        ws.path,
        from_step=from_step,
        only_step=only_step,
        skip_steps=skip_steps,
        unattended=unattended,
        config=run_config,
        origin=_agent_job_origin(),
    )
    jobs.wait(job)
    with job._lock:  # status is set before error and message in one locked step
        status, message, steps = job.status, job.message, list(job.steps)
        error, error_code, error_model = job.error, job.error_code, job.error_model
        error_detail = job.error_detail
    if status == "error":
        if error_model is not None:
            raise ModelMissing(**error_model)
        # A coded failure's message is written for the host, so it goes whole. Otherwise
        # job.error is the cleaned first line (no traceback or host path); job.message can
        # fall back to the raw exception text, which must not reach the client.
        text = error_detail or error or "Pipeline failed"
        if error_code == OnnxOverrideUnsupportedError.code:
            raise OnnxOverrideUnsupportedError(text)
        code = error_code or "pipeline_failed"
        raise PipelineRunError(with_finished_steps(text, steps), code=code)
    if status == "cancelled":
        text = with_finished_steps(message or "Pipeline cancelled", steps)
        raise PipelineRunError(text, code="pipeline_cancelled")
    return format_run_message(
        job.result_step or "", job.result, stale_stream_notices(ws.project), job.result_steps
    )


def orchestrate_pipeline_run(
    ws: ProjectWorkspace,
    request: PipelineRunRequest = PipelineRunRequest(),
    *,
    hooks: PipelineRunHooks = PipelineRunHooks(),
) -> PipelineRunOutcome:
    """Coordinate pipeline config prep, held approval, Studio job execution, or direct run."""
    store = config_store()
    working = store.get(ws.path) if request.use_working_set else None
    prepared = prepare_agent_run_configs(ws, working, request)
    if agent_is_held(ws.project) and prepared.run_config is not None:
        planned = plan_agent_run(
            prepared.run_config,
            from_step=request.from_step,
            only_step=request.only_step,
            skip_steps=prepared.skip_steps,
        )
        return PipelineRunOutcome(held_payload=hold_agent_pipeline_run(ws.path, planned).payload)

    split = split_agent_run(
        ws,
        prepared.run_config,
        from_step=request.from_step,
        only_step=request.only_step,
        skip_steps=prepared.skip_steps,
    )
    if request.use_working_set:
        staged = prepared.staged
        if split is not None and get_by_path(split.config, _CONFIRM_EDITED):
            # An assistant's confirmation to replace edits is for its own run, like ``unattended``.
            kept = copy.deepcopy(dict(staged or {}))
            was = get_by_path(run_defaults_for(ws.path), _CONFIRM_EDITED)
            set_by_path(kept, _CONFIRM_EDITED, was)
            staged = kept
        # An assistant's ``unattended`` is for its own run: the host's next one would waive with it.
        store.put(
            ws.path,
            config=staged,
            unattended=request.unattended if split is None else None,
        )
    run_unattended = (
        bool(request.unattended)
        if request.unattended is not None
        else bool(working.unattended if working is not None else False)
    )
    run = functools.partial(
        _run_now,
        ws,
        from_step=request.from_step,
        only_step=request.only_step,
        unattended=run_unattended,
        hooks=hooks,
    )
    if split is None:
        return PipelineRunOutcome(
            text=run(skip_steps=prepared.skip_steps, run_config=prepared.run_config)
        )
    if not split.exports:
        return PipelineRunOutcome(text=run(skip_steps=split.skip_steps, run_config=split.config))
    ran = run(skip_steps=split.skip_steps, run_config=split.config) if split.runs_steps else None
    return PipelineRunOutcome(text=_with_split_export(ws, split, ran, hooks.cancel_check))


def _run_now(
    ws: ProjectWorkspace,
    *,
    from_step: str | None,
    only_step: str | None,
    skip_steps: list[str] | None,
    unattended: bool,
    run_config: Mapping[str, Any] | None,
    hooks: PipelineRunHooks,
) -> str:
    """Run these steps now, as a Studio job when this process serves Studio."""
    from podcast_mcp.services.jobs import studio_job_manager

    jobs = studio_job_manager()
    if jobs is not None:
        return execute_studio_pipeline_run(
            jobs,
            ws,
            from_step=from_step,
            only_step=only_step,
            skip_steps=skip_steps,
            unattended=unattended,
            run_config=run_config,
            hooks=hooks,
        )

    result = hooks.pipeline_service_cls(ws).run(
        from_step=from_step,
        only_step=only_step,
        skip_steps=skip_steps,
        unattended=unattended,
        config=run_config,
        cancel_check=hooks.cancel_check,
    )
    return format_run_message(
        result.last_step, result.job_result(), stale_stream_notices(ws.project), result.steps
    )


def _with_split_export(
    ws: ProjectWorkspace,
    split: AgentSplitRun,
    ran: str | None,
    cancel_check: Callable[[], bool] | None,
) -> str:
    try:
        done = export_split_run(ws.path, split, cancel_check=cancel_check)
    except ExportFilesExistError:
        return "\n".join(filter(None, [ran, queue_split_export(ws.path, split)]))
    return "\n".join(
        [
            ran or "Completed through export_deliverables",
            f"Exported: {', '.join(path.name for path in done.paths)}",
            *done.qc_lines,
            FEED_NOT_WRITTEN,
        ]
    )


def update_working_pipeline_config(
    ws: ProjectWorkspace,
    *,
    config: Mapping[str, Any] | None = None,
    enabled_steps: list[str] | None = None,
    unattended: bool | None = None,
    reset: bool = False,
) -> ConfigPayload:
    """Validate actor limits, persist working-set config updates, and return the config payload."""
    staged_config = dict(config) if config is not None else None
    if reset and must_ask(Effect.STAGED_SETTINGS):
        refuse_held_agent_run_settings(unattended=None, reset=True)
    held = agent_is_held(ws.project)
    if held:
        refuse_held_agent_run_settings(unattended=unattended)
        current = run_defaults_for(ws.path)
        if staged_config is not None:
            staged_config = dict(held_agent_config(staged_config, current, base=current))
    if must_ask(Effect.STAGED_SETTINGS):
        merged = agent_staged_config(ws, staged_config)
        staged_config = None if merged is None else dict(merged)
    store = config_store()
    if reset and ws.project.meta.room_tone_extract_bed is not None:
        _save_room_tone_switch(ws, shipped_room_tone_switch())
    before = store.get(ws.path, stage=False).config
    after = store.put(
        ws.path,
        config=staged_config,
        enabled_steps=enabled_steps,
        unattended=unattended,
        reset=reset,
    ).config
    if not reset and room_tone_switch(after) != room_tone_switch(before):
        try:
            _save_room_tone_switch(ws, room_tone_switch(after))
        except HandedOff:
            raise
        except Exception:
            store.put(ws.path, config=before)
            raise
    return build_config_payload(ws.path)


def _save_room_tone_switch(ws: ProjectWorkspace, enabled: bool) -> None:
    from podcast_mcp.services.document_sync import submit_host_command_result

    submit_host_command_result(ws.path, "SetRoomToneExtract", {"enabled": enabled})


def hold_audio_export_command(
    ws: ProjectWorkspace, formats: list[dict[str, Any]] | None
) -> HostCommandPayload:
    """Submit a held ``ExportAudio`` command for host approval."""
    from podcast_mcp.services.document_sync import submit_host_command_result

    request = held_audio_request(ws.project, dict(run_defaults_for(ws.path)), formats)
    return HostCommandPayload(
        submit_host_command_result(ws.path, "ExportAudio", request, client_id="mcp:host")
    )


def export_part_for_agent(
    service: PipelineService,
    asked: PartRequest,
    formats: list[dict[str, Any]] | None,
    *,
    cancel_check: Callable[[], bool] | None = None,
) -> HostCommandPayload:
    """Export a range Part, holding for host approval when an assistant asks to overwrite."""
    from podcast_mcp.services.document_sync import submit_host_command_result

    ws = service.ws
    held = must_ask(Effect.REPLACE_FILE)
    try:
        part = service.export_part(
            asked.start_s,
            asked.end_s,
            formats,
            name=asked.name,
            overwrite=asked.overwrite and not held,
            cancel_check=cancel_check,
        )
    except CodedFileExistsError as exc:
        taken = ("export_part_name_exists", "export_part_name_taken")
        if not (held and asked.overwrite and asked.name and exc.code in taken):
            raise
        request = held_part_request(
            ws.project,
            dict(run_defaults_for(ws.path)),
            formats,
            start_s=asked.start_s,
            end_s=asked.end_s,
            name=asked.name,
        )
        if not request["files"]:
            raise
        return HostCommandPayload(
            submit_host_command_result(ws.path, "ExportPart", request, client_id="mcp:host")
        )
    return HostCommandPayload(part.job_result())


def orchestrate_render_final(ws: ProjectWorkspace, service: PipelineService) -> FinalRenderOutcome:
    """Run final mastered render or hold when existing export files block an assistant."""
    refuse_agent_export_args(ws, None)
    try:
        path = service.render_final(replaceable=() if must_ask(Effect.REPLACE_FILE) else None)
    except ExportFilesExistError:
        return FinalRenderOutcome(held_payload=hold_audio_export_command(ws, None).payload)
    return FinalRenderOutcome(
        path=path, feed_note=FEED_NOT_WRITTEN if must_ask(Effect.FEED) else None
    )


def orchestrate_export_audio(
    ws: ProjectWorkspace,
    service: PipelineService,
    *,
    formats: list[dict[str, Any]] | None = None,
    parsed_target: ExportTarget | None = None,
    asked_part: PartRequest | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> HostCommandPayload:
    """Execute part, variant, or full-episode export orchestration respecting held review."""
    refuse_agent_export_args(ws, formats)
    if asked_part is not None:
        return export_part_for_agent(service, asked_part, formats, cancel_check=cancel_check)
    if parsed_target is not None:
        variant = service.export_variant(parsed_target, formats, cancel_check=cancel_check)
        return HostCommandPayload(variant.job_result())
    try:
        result = service.export_audio(
            formats,
            cancel_check=cancel_check,
            replaceable=() if must_ask(Effect.REPLACE_FILE) else None,
        )
    except ExportFilesExistError:
        return hold_audio_export_command(ws, formats)
    note = {"feed": FEED_NOT_WRITTEN} if must_ask(Effect.FEED) else {}
    return HostCommandPayload({**result.job_result(), **note})


def cancel_studio_export(
    ws: ProjectWorkspace, *, jobs: JobManager | None = None
) -> ExportCancellationResult:
    """Cancel an in-flight Studio export job or report idle/external-process state."""
    from podcast_mcp.services.jobs import current_job_manager

    manager = current_job_manager() if jobs is None else jobs
    cancelled = manager.cancel_export(ws.path) if manager is not None else None
    if cancelled is not None:
        return ExportCancellationResult(
            cancelled=True, job_id=cancelled.id, project_path=str(ws.path)
        )
    if export_in_progress(ws.project.workspace_path()):
        raise CodedValueError(
            "An export is running in another process and cannot be cancelled here. "
            "Stop it where you started it.",
            code="export_running_elsewhere",
        )
    return ExportCancellationResult(cancelled=False, status="idle", project_path=str(ws.path))

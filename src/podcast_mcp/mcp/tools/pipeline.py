from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any

from mcp.server import MCPServer

from podcast_mcp.export.names import ExportFilesExistError
from podcast_mcp.export.part import PartRequest, check_part_target, parse_part_request
from podcast_mcp.mcp.actor_boundary import refuse_host_agent
from podcast_mcp.mcp.args import JsonObject, JsonObjectList
from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.models import PipelineStepLog
from podcast_mcp.models.actor import HostAgent, agent_is_held, author_of, peek_actor
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import FEED_NOT_WRITTEN
from podcast_mcp.services.jobs import JobOrigin, current_job_manager
from podcast_mcp.services.pipeline import (
    OnnxOverrideUnsupportedError,
    PipelineService,
    ensure_whisper_cached_for_run,
    ensure_word_aligner_for_run,
    ensure_word_aligner_override_supported_for_run,
    format_export_qc_lines,
    format_step_lines,
    held_agent_config,
    held_agent_run_config,
    held_agent_skip_steps,
    held_audio_request,
    held_part_request,
    parse_export_target,
    plan_agent_run,
    refuse_held_agent_dropped_gates,
    refuse_held_agent_extra_args,
    refuse_held_agent_run_settings,
    refuse_held_agent_transcript_overwrite,
    run_defaults_for,
    stale_stream_notices,
)
from podcast_mcp.util.coded_error import CodedError, CodedFileExistsError, CodedValueError
from podcast_mcp.util.export_marker import export_in_progress
from podcast_mcp.util.model_missing import ModelMissing
from podcast_mcp.util.project_state import current_cancel_check

if TYPE_CHECKING:
    from podcast_mcp.pipeline.meta import WorkingSet
    from podcast_mcp.services.jobs import JobManager, StepTiming
    from podcast_mcp.services.pipeline import AgentRunPlan


def _run_message(
    last_step: str,
    job_result: Mapping[str, Any] | None,
    notices: Sequence[str] = (),
    steps: Sequence[PipelineStepLog] = (),
) -> str:
    """`Completed through <step>`, a line per step with its summary, the export QC verdict
    lines when this run exported, then notices."""
    qc = job_result or {}
    lines = [f"Completed through {last_step}"]
    lines.extend(format_step_lines(steps))
    lines.extend(format_export_qc_lines(qc.get("export_qc"), qc.get("export_qc_path")))
    lines.extend(notices)
    return "\n".join(lines)


class PipelineRunError(CodedError, RuntimeError):
    """A Studio pipeline job that failed or was cancelled, coded so its message reaches the
    MCP client: the failure's own code, else ``pipeline_failed`` or ``pipeline_cancelled``."""


def _with_finished_steps(message: str, steps: Sequence[StepTiming]) -> str:
    """A failed or cancelled run's message, then the steps it finished with their summaries."""
    done = [step for step in steps if step.status == "ok"]
    if not done:
        return message
    lines = [f"  ok    {s.name}: {s.summary}" if s.summary else f"  ok    {s.name}" for s in done]
    return "\n".join([message, "Finished before it stopped:", *lines])


def _stale_notices(ws: ProjectWorkspace) -> list[str]:
    return stale_stream_notices(ws.project)


def _run_configs(
    ws: ProjectWorkspace,
    working: WorkingSet | None,
    *,
    config: JsonObject | None,
    unattended: bool | None,
    from_step: str | None,
    only_step: str | None,
    skip_steps: list[str] | None,
    force_transcribe: bool,
    retime_words: bool,
) -> tuple[Mapping[str, Any] | None, list[str] | None, Mapping[str, Any] | None]:
    from podcast_mcp.services.pipeline import (
        merge_pipeline_config,
        run_defaults_for,
        skip_steps_from_enabled,
        transcribe_run_config,
    )

    held = agent_is_held(ws.project)
    if held:
        refuse_held_agent_run_settings(unattended=unattended, skip_steps=skip_steps)

    staged: Mapping[str, Any] | None = None
    if config is not None:
        staged = dict(
            held_agent_config(config, run_defaults_for(ws.path))
            if held
            else merge_pipeline_config(config)
        )
    elif working is not None:
        staged = working.config

    if skip_steps is None and working is not None and working.enabled_steps is not None:
        skip_steps = skip_steps_from_enabled(working.enabled_steps)

    run_config = transcribe_run_config(staged, force=force_transcribe, retime_words=retime_words)
    if held:
        run_config = held_agent_run_config(
            run_config if run_config is not None else run_defaults_for(ws.path)
        )
        skip_steps = held_agent_skip_steps(ws.project, run_config, from_step, only_step, skip_steps)
        refuse_held_agent_transcript_overwrite(
            ws.project, run_config, from_step, only_step, skip_steps
        )
    return staged, skip_steps, run_config


def _agent_origin() -> JobOrigin:
    actor = peek_actor()
    return JobOrigin(author=author_of(actor) if isinstance(actor, HostAgent) else None)


_HELD_RUN_NOTE = (
    " The run starts when the host approves. To see how it went, call pipeline_get_config_tool "
    "and read `run`."
)


def hold_run(ws: ProjectWorkspace, planned: AgentRunPlan) -> str:
    from podcast_mcp.services.document_sync import HeldForHost, submit_host_command_result

    try:
        return to_json(submit_host_command_result(str(ws.path), "RunPipeline", planned))
    except HeldForHost as held:
        held.envelope["message"] += _HELD_RUN_NOTE
        raise


def _last_run(project_path: str) -> dict[str, Any] | None:
    from podcast_mcp.services.jobs import studio_job_manager

    manager = studio_job_manager()
    if manager is None:
        return None
    jobs = manager.status(project_path)["jobs"]
    job = next((j for j in jobs if j["kind"] == "pipeline"), None)
    if job is None:
        return None
    return {
        "item_id": job.get("item_id"),
        "status": job["status"],
        "error": job["error"],
        "error_code": job["error_code"],
        "steps": job["steps"],
    }


def _held_runs(project_path: str) -> list[dict[str, Any]]:
    from podcast_mcp.services.jobs import studio_job_manager

    manager = studio_job_manager()
    if manager is None:
        return []
    runs: dict[str, dict[str, Any]] = {}
    for job in manager.status(project_path)["jobs"]:
        item = str(job.get("item_id") or "")
        if not item or item in runs:
            continue
        runs[item] = {
            key: job.get(key) for key in ("item_id", "kind", "status", "error", "error_code")
        }
        if job["kind"] in ("storage_sync", "storage_restore"):
            result = job.get("result") or {}
            runs[item]["result"] = result
            if result.get("stopped_for_recording"):
                runs[item]["status"] = "stopped"
                runs[item]["error_code"] = "stopped_for_recording"
    return list(runs.values())


def _studio_run(
    jobs: JobManager,
    ws: ProjectWorkspace,
    *,
    from_step: str | None,
    only_step: str | None,
    skip_steps: list[str] | None,
    unattended: bool,
    run_config: Mapping[str, Any] | None,
) -> str:
    ensure_word_aligner_override_supported_for_run(
        run_config, from_step=from_step, only_step=only_step, skip_steps=skip_steps
    )
    ensure_whisper_cached_for_run(
        config=run_config, from_step=from_step, only_step=only_step, skip_steps=skip_steps
    )
    ensure_word_aligner_for_run(
        run_config, from_step=from_step, only_step=only_step, skip_steps=skip_steps
    )
    job = jobs.start(
        ws.path,
        from_step=from_step,
        only_step=only_step,
        skip_steps=skip_steps,
        unattended=unattended,
        config=run_config,
        origin=_agent_origin(),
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
        raise PipelineRunError(_with_finished_steps(text, steps), code=code)
    if status == "cancelled":
        text = _with_finished_steps(message or "Pipeline cancelled", steps)
        raise PipelineRunError(text, code="pipeline_cancelled")
    return _run_message(job.result_step or "", job.result, _stale_notices(ws), job.result_steps)


def pipeline_run(
    project_path: str,
    from_step: str | None = None,
    only_step: str | None = None,
    unattended: bool | None = None,
    skip_steps: list[str] | None = None,
    config: JsonObject | None = None,
    use_working_set: bool = True,
    force_transcribe: bool = False,
    retime_words: bool = False,
) -> str:
    """Run the production pipeline. Optional skip_steps (step names) / config (object) override yaml.

    When use_working_set is true (default), also reads/writes the GUI session
    working set so agents and ShareCut Studio share the same visible config.
    Omit ``unattended`` to leave the working-set Batch mode unchanged.
    Existing transcripts are reused; ``force_transcribe=true`` re-runs ASR for this run
    only (not persisted). ``retime_words=true`` re-times stored transcripts with the forced
    aligner from their ASR cache for this run only (no Whisper; hand-edited transcripts are
    skipped); check ``transcript_timing.json`` → ``forced_alignment.retime`` for skipped and
    failed tracks; not with ``force_transcribe``. It fails before changing any transcript
    when the word aligner is not downloaded (the error names
    ``podcast bootstrap --component word-aligner``). Forced alignment is otherwise on by
    default whenever that model is installed (``transcribe.forced_alignment.enabled`` unset);
    ``forced_alignment.reason`` in ``transcript_timing.json`` says what a run resolved to.
    Replacing edited transcripts is refused when
    ``unattended``; the host runs attended, or confirms in Studio (Prepare, Advanced,
    More on Transcribe each track, Run again from here).
    While the host's ``agent_review`` is ``required``, the call runs nothing: it is held, the reply
    is ``pending_host_approval``, and ``config`` is not saved to the working set. Stop and wait; do
    not call it again. When the host approves in Studio, a background job runs exactly the listed
    steps with the settings on the card; read ``run`` from ``pipeline_get_config_tool`` to see how
    it went. ``run`` is the project's newest pipeline job. It is yours only if ``run.item_id`` is
    your proposal id; any other value, or null, means yours has not started or its record is gone.
    If it failed or was stopped with no ``steps``, call ``list_edit_decisions_tool``: while your
    proposal id is listed, the request is still waiting in Review, so do not ask again; once it is
    gone, the request is closed, so tell the host how it ended and ask again only if they want it.
    If steps ran, they stay and you must ask again. The exception is ``error_code``
    ``model_needed``: Studio runs it again itself once the model is downloaded, under the same
    ``item_id``, if the host downloads it with the project open, so do not ask again. If ``run``
    still says ``model_needed``, ask the host before asking again. Approving
    a run is not approving a review: the align and refine gates still stop it, and a run with a
    later step but no gate step (``from_step``, ``only_step``, unticked in the working set) is
    refused up front if that gate is unclear (``align_accept_required`` /
    ``transcript_refine_required``; for align, a done or waived review of the current align plans
    that ``align_tracks`` has not reset counts, so host-approved cuts, clip moves, added media and
    a host undo of ``align_tracks`` do not re-arm it). ``unattended=true``, skipping a gate step,
    changing a gate mode or ``analysis.speaker_id``'s speaker count, setting
    ``transcribe.overwrite_edited`` and a run that would replace a hand-edited transcript are
    refused (``actor_not_permitted``).
    Returns ``Completed through <step>``, then one ``  <status> <step>[: <summary>]`` line
    per step this run logged (an align summary carries notes such as an uncorrected clock
    drift); when this run exported, the next lines are the export QC verdict (same as CLI
    ``pipeline run``). When a Studio run fails or is cancelled, the error ends with the
    steps it finished, each with its summary. Its code is the failure's own (such as
    ``transcript_overwrite_refused``), ``pipeline_failed`` for an uncoded failure or
    ``pipeline_cancelled``; a missing model or an unsupported override keeps its own error.
    """
    from podcast_mcp.services.pipeline import config_store

    ws = ProjectWorkspace.open(project_path)
    store = config_store()
    working = store.get(ws.path) if use_working_set else None
    staged, skip_steps, run_config = _run_configs(
        ws,
        working,
        config=config,
        unattended=unattended,
        from_step=from_step,
        only_step=only_step,
        skip_steps=skip_steps,
        force_transcribe=force_transcribe,
        retime_words=retime_words,
    )
    if agent_is_held(ws.project) and run_config is not None:
        planned = plan_agent_run(
            run_config, from_step=from_step, only_step=only_step, skip_steps=skip_steps
        )
        return hold_run(ws, planned)

    if use_working_set:
        store.put(ws.path, config=staged, unattended=unattended)
    run_unattended = (
        bool(unattended)
        if unattended is not None
        else bool(working.unattended if working is not None else False)
    )
    from podcast_mcp.services.jobs import studio_job_manager

    jobs = studio_job_manager()
    if jobs is not None:
        return _studio_run(
            jobs,
            ws,
            from_step=from_step,
            only_step=only_step,
            skip_steps=skip_steps,
            unattended=run_unattended,
            run_config=run_config,
        )

    result = PipelineService(ws).run(
        from_step=from_step,
        only_step=only_step,
        skip_steps=skip_steps,
        unattended=run_unattended,
        config=run_config,
        cancel_check=current_cancel_check(),
    )
    return _run_message(result.last_step, result.job_result(), _stale_notices(ws), result.steps)


def pipeline_get_config_tool(project_path: str) -> str:
    """Return effective pipeline config, step metadata, and param schema (same as GUI).

    ``forced_alignment`` is the resolved Precise word boundaries state (``enabled``,
    ``requested``, ``installed``, ``blocked``, ``reason``): on by default when the word
    aligner is downloaded, unavailable until then (#780).

    ``run`` is the newest Studio pipeline job of the project as ``{item_id, status, error,
    error_code, steps}``, or null. ``item_id`` is the proposal id of the held ``pipeline_run`` it
    carries out, so ``run`` is yours only when that is your proposal id; a retry after a
    model download keeps it. It is null after a Studio restart, and a later run replaces it;
    ``history_list`` still shows the finished steps.

    ``held_runs`` lists the newest Studio job of each approved item, of any kind, as ``{item_id,
    kind, status, error, error_code}``; storage jobs add ``result``. A copy can end ``ok`` with
    files that failed (``result.failed``) and a get-back with files still in the bucket
    (``result.remaining``); one that a recording stopped has status ``stopped``. It is empty when
    this server is not Studio's, and after a Studio restart.
    """
    from podcast_mcp.services.pipeline import build_config_payload

    ws = ProjectWorkspace.open(project_path)
    project = str(ws.path)
    return to_json(
        {
            **build_config_payload(ws.path),
            "run": _last_run(project),
            "held_runs": _held_runs(project),
        }
    )


def pipeline_set_config_tool(
    project_path: str,
    config: JsonObject | None = None,
    enabled_steps: list[str] | None = None,
    unattended: bool | None = None,
    reset: bool = False,
) -> str:
    """Update the shared GUI/agent pipeline working set (visible params).

    While the host's ``agent_review`` is ``required``, an assistant cannot set
    ``unattended=true``, ``reset``, turn a review gate step off (unticking ``align_tracks``
    turns the align gate off with it), set ``transcribe.overwrite_edited``, change a gate mode
    or the speaker count, or pass ``export.formats[].extra_args`` other than the staged ones.
    """
    from podcast_mcp.services.pipeline import (
        build_config_payload,
        config_store,
        run_defaults_for,
    )

    ws = ProjectWorkspace.open(project_path)
    if agent_is_held(ws.project):
        refuse_held_agent_run_settings(unattended=unattended, reset=reset)
        current = run_defaults_for(ws.path)
        if enabled_steps is not None:
            staged = config_store().peek(ws.path)
            previous = staged.enabled_steps if staged is not None else None
            refuse_held_agent_dropped_gates(enabled_steps, previous, current)
        if config is not None:
            config = dict(held_agent_config(config, current))
    config_store().put(
        ws.path,
        config=config,
        enabled_steps=enabled_steps,
        unattended=unattended,
        reset=reset,
    )
    return to_json(build_config_payload(ws.path))


def pipeline_analyze_tool(project_path: str, apply: bool = False) -> str:
    """Heuristic Analyze: propose pipeline param patches from audio diagnostics."""
    from podcast_mcp.services.pipeline import analyze_working_set

    ws = ProjectWorkspace.open(project_path)
    return to_json(analyze_working_set(ws.path, ws.project, apply=apply))


def set_envelope(
    project_path: str,
    track_id: str,
    points: JsonObjectList,
    expected_points: JsonObjectList | None = None,
) -> str:
    """Propose a volume automation envelope for a track; the host approves it unless the host
    let assistants apply directly (check ``status``).

    Submits ``ProposeEnvelope`` to queue a reviewable pending proposal without mutating
    track envelopes; it waits in Studio's Review Queue unless the host let assistants apply
    directly.
    ``expected_points`` is the ``[{id, time, value}]`` list you last read; if the envelope
    changed since, the call fails with a conflict instead of overwriting the edit. When
    omitted, the envelope as read at call time is the baseline.
    """
    from podcast_mcp.edits.envelopes import volume_envelope_baseline
    from podcast_mcp.services.document_sync import submit_host_command_result

    if expected_points is None:
        expected_points = volume_envelope_baseline(
            ProjectWorkspace.open(project_path).project, track_id
        )
    return to_json(
        submit_host_command_result(
            project_path,
            "ProposeEnvelope",
            {"track_id": track_id, "points": points, "expected_points": expected_points},
        )
    )


def apply_ducking_tool(
    project_path: str,
    track_ids: list[str] | None = None,
    dialogue_track_ids: list[str] | None = None,
    depth_db: float | None = None,
    timing: JsonObject | None = None,
    dry_run: bool = False,
    expected_plan_token: str | None = None,
) -> str:
    """Duck music under speech: propose volume keyframes while people speak (dry_run previews).

    ``dry_run=true`` previews. Otherwise it submits ``ProposeDucking`` to queue a reviewable
    pending proposal without mutating track envelopes; it waits in Studio unless the host let
    assistants apply directly.

    ``timing`` optionally overrides ``attack_sec``, ``hold_sec``, ``release_sec``,
    ``min_gap_sec``, or ``min_speech_sec``. ``track_ids`` omitted ducks every unmuted music
    track (a music segment lane included) and every segment track marked duck-under-dialogue;
    name tracks to duck others (a dialogue track is refused). ``depth_db`` omitted is the
    project's ``mix.music_under_vo_db`` (-18 dB by default). Preview with ``dry_run=true``
    (no write, no history entry; the reply carries each track's envelope and speech regions),
    then pass the reply's ``plan_token`` as ``expected_plan_token``; a changed project is a
    conflict. Speech that has no transcript does not duck.
    """
    from podcast_mcp.services.document_sync import (
        submit_host_command_result,
        validate_ducking_timing,
    )

    given: dict[str, object] = {
        "track_ids": track_ids,
        "dialogue_track_ids": dialogue_track_ids,
        "depth_db": depth_db,
        **validate_ducking_timing(timing),
        "expected_plan_token": expected_plan_token,
    }
    payload: dict[str, object] = {k: v for k, v in given.items() if v is not None}
    if dry_run:
        payload["dry_run"] = dry_run
        return to_json(submit_host_command_result(project_path, "ApplyDucking", payload))
    return to_json(submit_host_command_result(project_path, "ProposeDucking", payload))


def render_preview(project_path: str, rerender: bool = True) -> str:
    """Render a preview mix and return its status and path."""
    ws = ProjectWorkspace.open(project_path)
    info = PipelineService(ws).render_preview(
        rerender=rerender, cancel_check=current_cancel_check()
    )
    return to_json(info)


def _refuse_extra_args(ws: ProjectWorkspace, formats: JsonObjectList | None) -> None:
    if agent_is_held(ws.project):
        asked = {"export": {"formats": formats}}
        refuse_held_agent_extra_args(run_defaults_for(ws.path) if formats is None else asked)


def _hold_audio_export(
    service: PipelineService, formats: JsonObjectList | None
) -> Mapping[str, Any]:
    from podcast_mcp.services.document_sync import submit_host_command_result

    ws = service.ws
    request = held_audio_request(ws.project, dict(run_defaults_for(ws.path)), formats)
    return submit_host_command_result(ws.path, "ExportAudio", request, client_id="mcp:host")


def _export_part(
    service: PipelineService, asked: PartRequest, formats: JsonObjectList | None
) -> Mapping[str, Any]:
    """Export the Part. An assistant the host reviews overwrites nothing itself: a taken name
    it asked to overwrite waits for the host."""
    from podcast_mcp.services.document_sync import submit_host_command_result

    ws = service.ws
    held = agent_is_held(ws.project)
    try:
        part = service.export_part(
            asked.start_s,
            asked.end_s,
            formats,
            name=asked.name,
            overwrite=asked.overwrite and not held,
            cancel_check=current_cancel_check(),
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
        return submit_host_command_result(ws.path, "ExportPart", request, client_id="mcp:host")
    return part.job_result()


def render_final(project_path: str) -> str:
    """Render the final mastered export and return its path.

    At agent review `required` (the default) an assistant's render that runs at once writes no
    feed file; a second line of the reply says to call `feed_write`. If a file it would write is
    already there, the whole call waits: the reply is ``pending_host_approval``, so stop and do not retry. An
    assistant is also refused (`actor_not_permitted`) while the staged export formats carry
    ``extra_args``.
    """
    ws = ProjectWorkspace.open(project_path)
    service = PipelineService(ws)
    _refuse_extra_args(ws, None)
    try:
        path = service.render_final(replaceable=() if agent_is_held(ws.project) else None)
    except ExportFilesExistError:
        return to_json(_hold_audio_export(service, None))
    return f"{path}\n{FEED_NOT_WRITTEN}" if agent_is_held(ws.project) else str(path)


def export_audio_tool(
    project_path: str,
    formats: JsonObjectList | None = None,
    start_s: float | None = None,
    end_s: float | None = None,
    name: str | None = None,
    overwrite: bool = False,
    target: str | None = None,
) -> str:
    """Encode mastered audio to export/ using pipeline.yaml formats, or ``formats`` objects.

    All or nothing: files replace ``export/`` only after every one is written. When the client
    cancels the request (``notifications/cancelled``) the encode stops, the tool raises
    ``CancelledProgress("Export cancelled")`` and an earlier export is left untouched. Do not
    wait for a reply to the cancelled request (over JSON-RPC there is none); check ``export/``.

    ``formats`` objects name an extension (``{"ext": "mp3"}``, ``{"ext": "flac"}``); a bare
    ``{"ext": "m4a"}`` is the 128 kbps AAC preset. Their ``extra_args`` are the host's: at agent
    review `required` an assistant is refused (``actor_not_permitted``) when the formats used,
    passed here or staged, carry them.

    ``target`` exports a standalone one-off loudness copy (``"broadcast"``, ``"podcast"``,
    or ``"streaming"``) without modifying the episode's own export files, master QC, or feed.
    Refused with ``export_range_target_conflict`` when combined with a Part range.

    ``start_s`` and ``end_s`` (timeline seconds, given together) export that range as the next
    ``<Episode> - Part N``, or as ``name`` (the file name without extension; ``name`` and
    ``overwrite`` need a range): cut from the premix, mastered on its own to the export target, with
    captions, Markdown and chapters cut to the range. The episode's own files, master and feed
    are untouched. A name that already has files is refused with ``export_part_name_exists``, an
    unusable one with ``export_part_name_invalid``, and the episode's own file names with
    ``export_part_name_reserved``. ``overwrite=true`` replaces the whole earlier set of that name
    but never the episode's files; ask the user before passing it. The result adds ``part``
    (``number``, ``name``, ``replaced``) and ``file_ids``.

    At agent review `required` (the default) an assistant's export of the episode (no range, no
    ``target``) that runs at once writes no feed file; the result's ``feed`` says to call ``feed_write``. If any
    file of the episode export is already there, the whole call waits, and so does
    ``overwrite=true`` of a Part name that is taken: the reply is ``pending_host_approval``,
    nothing is written until the host approves it in Studio, so stop and do not retry. A
    ``target`` copy never waits.
    """
    parsed_target = parse_export_target(target)
    asked_part = parse_part_request(start_s, end_s, name, overwrite)
    if asked_part is not None:
        check_part_target(parsed_target)
    ws = ProjectWorkspace.open(project_path)
    service = PipelineService(ws)
    _refuse_extra_args(ws, formats)
    if asked_part is not None:
        return to_json(_export_part(service, asked_part, formats))
    if parsed_target is not None:
        variant = service.export_variant(
            parsed_target, formats, cancel_check=current_cancel_check()
        )
        return to_json(variant.job_result())
    try:
        result = service.export_audio(
            formats,
            cancel_check=current_cancel_check(),
            replaceable=() if agent_is_held(ws.project) else None,
        )
    except ExportFilesExistError:
        return to_json(_hold_audio_export(service, formats))
    note = {"feed": FEED_NOT_WRITTEN} if agent_is_held(ws.project) else {}
    return to_json({**result.job_result(), **note})


def cancel_export_tool(project_path: str) -> str:
    """Cancel an in-flight export job running in the serving ShareCut Studio process.

    Refuses with ``export_running_elsewhere`` when another process (CLI or stdio MCP) is
    writing exports; stop it where that export was started.

    At agent review `required` (the default) an assistant is refused (`actor_not_permitted`); the host does this in Studio.
    """
    ws = ProjectWorkspace.open(project_path, adopt=False)
    if agent_is_held(ws.project):
        refuse_host_agent(
            "cancel_export_tool",
            "ask the host to use Cancel export in Studio; to stop an export you started, "
            "cancel your own request",
        )
    jobs = current_job_manager()
    cancelled = jobs.cancel_export(ws.path) if jobs is not None else None
    if cancelled is not None:
        return to_json(
            {
                "cancelled": True,
                "job_id": cancelled.id,
                "project_path": str(ws.path),
            }
        )
    if export_in_progress(ws.project.workspace_path()):
        raise CodedValueError(
            "An export is running in another process and cannot be cancelled here. "
            "Stop it where you started it.",
            code="export_running_elsewhere",
        )
    return to_json({"cancelled": False, "status": "idle", "project_path": str(ws.path)})


def bounce_audio_tool(
    project_path: str,
    track_ids: list[str] | None = None,
    start_s: float | None = None,
    end_s: float | None = None,
    formats: list[str] | None = None,
) -> str:
    """Bounce selected (or all) stems to export/bounces/ without mastering.

    Times are timeline seconds. ``track_ids`` lists the stems, or omit for all
    non-muted mixable tracks. ``formats`` lists extensions (e.g. ``["wav", "mp3", "m4a"]``);
    default wav only.
    """
    from podcast_mcp.services.media import BounceRequest, BounceService

    ws = ProjectWorkspace.open(project_path)
    paths = BounceService(ws).bounce(
        BounceRequest(
            track_ids=track_ids,
            start_s=start_s,
            end_s=end_s,
            formats=formats,
        ),
        cancel_check=current_cancel_check(),
    )
    return to_json([str(p) for p in paths])


def register(mcp: MCPServer) -> None:
    """Register pipeline and render tools on the MCP server."""
    for fn in (
        pipeline_run,
        pipeline_get_config_tool,
        pipeline_set_config_tool,
        pipeline_analyze_tool,
        set_envelope,
        apply_ducking_tool,
        render_preview,
        render_final,
        export_audio_tool,
        cancel_export_tool,
        bounce_audio_tool,
    ):
        mcp.tool()(fn)

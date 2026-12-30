from __future__ import annotations

from dataclasses import asdict
from typing import TYPE_CHECKING, Any

from mcp.server import MCPServer

from podcast_mcp.export.part import check_part_target, parse_part_request
from podcast_mcp.mcp.actor_boundary import refuse_host_agent
from podcast_mcp.mcp.args import JsonObject, JsonObjectList
from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.models.actor import must_ask
from podcast_mcp.models.irreversible import Effect
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.jobs import current_job_manager
from podcast_mcp.services.pipeline import (
    PipelineRunError,
    PipelineRunHooks,
    PipelineRunRequest,
    PipelineService,
    cancel_studio_export,
    ensure_whisper_cached_for_run,
    ensure_word_aligner_for_run,
    ensure_word_aligner_override_supported_for_run,
    hold_agent_pipeline_run,
    last_studio_pipeline_run,
    list_studio_held_runs,
    orchestrate_export_audio,
    orchestrate_pipeline_run,
    orchestrate_render_final,
    parse_export_target,
    update_working_pipeline_config,
)
from podcast_mcp.util.project_state import current_cancel_check

if TYPE_CHECKING:
    from podcast_mcp.services.pipeline import AgentRunPlan

__all__ = [
    "PipelineRunError",
    "apply_ducking_tool",
    "bounce_audio_tool",
    "cancel_export_tool",
    "export_audio_tool",
    "hold_run",
    "pipeline_analyze_tool",
    "pipeline_get_config_tool",
    "pipeline_run",
    "pipeline_set_config_tool",
    "register",
    "render_final",
    "render_preview",
    "set_envelope",
]


def hold_run(ws: ProjectWorkspace, planned: AgentRunPlan) -> str:
    return to_json(hold_agent_pipeline_run(ws.path, planned).payload)


def _format_held_runs(project_path: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for run in list_studio_held_runs(project_path):
        row: dict[str, Any] = {
            "item_id": run.item_id,
            "kind": run.kind,
            "status": run.status,
            "error": run.error,
            "error_code": run.error_code,
        }
        if run.result is not None:
            row["result"] = run.result
        rows.append(row)
    return rows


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
    At ``off`` an assistant's ``config`` is saved over the staged settings it does not name, and its
    ``unattended`` is not saved. A run that reaches the export does not replace a file: taken
    names wait for the host (``pending_host_approval``), no gate is waived, and ``extra_args``
    are refused. A ``config`` that changes the staged ``extra_args`` is also refused when the run
    stops before the export, unless ``use_working_set=false``. A ``config`` that moves a gate mode
    toward ``off`` or raises ``align.large_move_sec`` is refused, or ignored with
    ``use_working_set=false``. Replacing
    edited transcripts is refused when ``unattended``; the host runs attended, or confirms in
    Studio (Prepare, Advanced, More on Transcribe each track, Run again from here).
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
    that ``align_tracks`` has not reset counts, so host-approved cuts, clip moves and added media
    do not re-arm it; a host Undo or Go back restores the sign-off of that step, and a step with
    none reads an older build's status file, if any). ``unattended=true``, skipping a gate step,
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
    ws = ProjectWorkspace.open(project_path)
    outcome = orchestrate_pipeline_run(
        ws,
        PipelineRunRequest(
            from_step=from_step,
            only_step=only_step,
            unattended=unattended,
            skip_steps=skip_steps,
            config=config,
            use_working_set=use_working_set,
            force_transcribe=force_transcribe,
            retime_words=retime_words,
        ),
        hooks=PipelineRunHooks(
            pipeline_service_cls=PipelineService,
            ensure_override_supported=ensure_word_aligner_override_supported_for_run,
            ensure_whisper=ensure_whisper_cached_for_run,
            ensure_word_aligner=ensure_word_aligner_for_run,
            cancel_check=current_cancel_check(),
        ),
    )
    return to_json(outcome.held_payload) if outcome.held_payload is not None else outcome.text or ""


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
    last = last_studio_pipeline_run(project)
    return to_json(
        {
            **build_config_payload(ws.path),
            "run": asdict(last) if last is not None else None,
            "held_runs": _format_held_runs(project),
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

    An assistant's ``config`` changes only the values it names: the rest of what is staged stays.
    At either agent review setting an assistant cannot ``reset``, pass
    ``export.formats[].extra_args`` other than the staged ones or drop those, set
    ``transcribe.overwrite_edited``, or let the host's next run skip or waive a review: move a
    gate mode toward ``off``, turn a review gate step off (unticking ``align_tracks`` turns the
    align gate off with it), set ``unattended=true`` over a gate that would then waive itself, or
    raise ``align.large_move_sec``. While the host's ``agent_review`` is ``required``, it also
    cannot set ``unattended=true`` at all, or change a gate mode or the speaker count.
    """
    ws = ProjectWorkspace.open(project_path)
    payload = update_working_pipeline_config(
        ws,
        config=config,
        enabled_steps=enabled_steps,
        unattended=unattended,
        reset=reset,
    )
    return to_json(payload)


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
    from podcast_mcp.services.document import EditService
    from podcast_mcp.services.document_sync import submit_host_command_result

    if expected_points is None:
        expected_points = EditService(ProjectWorkspace.open(project_path)).envelope_points(track_id)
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
    conflict. Speech that has no transcript does not duck. After a cut the next mix lays the
    dips where the speech is now, unless someone edited them.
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


def render_final(project_path: str) -> str:
    """Render the final mastered export and return its path.

    At either agent review setting an assistant's render that runs at once writes no
    feed file; a second line of the reply says to call `feed_write`. If a file it would write is
    already there, the whole call waits: the reply is ``pending_host_approval``, so stop and do not retry. An
    assistant is also refused (`actor_not_permitted`) while the staged export formats carry
    ``extra_args``.
    """
    ws = ProjectWorkspace.open(project_path)
    outcome = orchestrate_render_final(ws, PipelineService(ws))
    if outcome.held_payload is not None:
        return to_json(outcome.held_payload)
    return f"{outcome.path}\n{outcome.feed_note}" if outcome.feed_note else str(outcome.path)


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
    ``{"ext": "m4a"}`` is the 128 kbps AAC preset. Their ``extra_args`` are the host's: at either
    agent review setting an assistant is refused (``actor_not_permitted``) when the formats used,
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

    At either agent review setting an assistant's export of the episode (no range, no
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
    outcome = orchestrate_export_audio(
        ws,
        PipelineService(ws),
        formats=formats,
        parsed_target=parsed_target,
        asked_part=asked_part,
        cancel_check=current_cancel_check(),
    )
    return to_json(outcome.payload)


def cancel_export_tool(project_path: str) -> str:
    """Cancel an in-flight export job running in the serving ShareCut Studio process.

    Refuses with ``export_running_elsewhere`` when another process (CLI or stdio MCP) is
    writing exports; stop it where that export was started.

    At either agent review setting an assistant is refused (`actor_not_permitted`); the host does this in Studio.
    """
    ws = ProjectWorkspace.open(project_path, adopt=False)
    if must_ask(Effect.HOST_JOB):
        refuse_host_agent(
            "cancel_export_tool",
            "ask the host to use Cancel export in Studio; to stop an export you started, "
            "cancel your own request",
        )
    outcome = cancel_studio_export(ws, jobs=current_job_manager())
    if outcome.cancelled:
        return to_json(
            {"cancelled": True, "job_id": outcome.job_id, "project_path": outcome.project_path}
        )
    return to_json(
        {"cancelled": False, "status": outcome.status, "project_path": outcome.project_path}
    )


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

"""Start, wait on and cancel Studio jobs; the catalog owns their shared state."""

from __future__ import annotations

import copy
import logging
import threading
import time
import uuid
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path
from typing import Any

from podcast_mcp.export.daw_format import DawFormat
from podcast_mcp.export.part import PartRequest, check_part_target
from podcast_mcp.models.editorial import ExactRangeTarget
from podcast_mcp.project.history.author import SYSTEM_AUTHOR, history_author
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.jobs.catalog import JobCatalog, assert_job_workspace_admitted
from podcast_mcp.services.jobs.events import LIVE_JOB_STATUSES, TERMINAL_JOB_STATUSES
from podcast_mcp.services.jobs.file_runs import run_bounce, run_video_export
from podcast_mcp.services.jobs.held_run_job import HeldRunConfig
from podcast_mcp.services.jobs.job import (
    BootstrapSlotBusyError,
    Job,
    JobKind,
    JobOrigin,
    JobSlotBusyError,
    cancelled_copy,
    short_fail_message,
)
from podcast_mcp.services.jobs.job_results import JobSnapshot
from podcast_mcp.services.jobs.kind_runners import KIND_RUNNERS
from podcast_mcp.services.jobs.reporter import JobProgressReporter, SsePublishReporter
from podcast_mcp.services.jobs.restore_job import refuse_while_restoring, run_restore, start_restore
from podcast_mcp.services.jobs.status_results import JobsStatus
from podcast_mcp.services.media import (
    BounceRequest,
    BounceService,
    SpeakerService,
    VideoExportRequest,
)
from podcast_mcp.services.pipeline import (
    BootstrapRequest,
    ExportTarget,
    PipelineRetryUnavailable,
    PipelineRunIntent,
    PipelineService,
    model_spec,
    reconcile_pending,
    run_bootstrap,
)
from podcast_mcp.util.coded_error import CodedError, CodedFileNotFoundError, CodedValueError
from podcast_mcp.util.export_marker import export_in_progress
from podcast_mcp.util.model_missing import ModelMissing, failure_text
from podcast_mcp.util.progress import CancelledProgress, bind_progress
from podcast_mcp.util.project_state import file_revision
from podcast_mcp.util.workspace_admission import WorkspaceRef, lease_worker, operation

logger = logging.getLogger(__name__)

EXPORT_PREVIEW_WAIT_S = 120.0
MIX_REBUILD_MAX_SEC = 900.0
RECONCILE_POLL_S = 0.1
SLOT_BUSY = "Another job is still running. Try again when it finishes."
VIDEO_BUSY = "A video export is already running. Try again when it finishes."
MIX_STILL_UPDATING = "The mix is still updating. Try again when it finishes."
TRANSCRIPT_STILL_UPDATING = "The transcript is still updating. Try again when it finishes."


class JobManager:
    """Start and wait on jobs while the catalog owns their shared state."""

    hosts_held_runs: bool = False

    def __init__(self) -> None:
        self._catalog = JobCatalog()
        self._lock = self._catalog._lock
        self._model_removal_lock = threading.Lock()
        self._host_tool_lock = threading.Lock()
        self._host_tool_calls: set[object] = set()
        self._removing_model = False

    @property
    def _job(self) -> Job | None:
        return self._catalog._job

    @_job.setter
    def _job(self, value: Job | None) -> None:
        self._catalog._job = value

    @property
    def _finished_limit(self) -> int:
        return self._catalog._finished_limit

    @_finished_limit.setter
    def _finished_limit(self, value: int) -> None:
        self._catalog._finished_limit = value

    @property
    def _agent_live_limit(self) -> int:
        return self._catalog._agent_live_limit

    @_agent_live_limit.setter
    def _agent_live_limit(self, value: int) -> None:
        self._catalog._agent_live_limit = value

    def _archive_job(self, job: Job) -> None:
        self._catalog._archive_job(job)

    def set_served_project(self, project_path: Path | str | None) -> None:
        self._catalog.set_served_project(project_path)

    def status(self, project_path: str | None = None) -> JobsStatus:
        return self._catalog.status(project_path)

    def export_running(self, ws: ProjectWorkspace) -> bool:
        """True when this process or an external marker is running an export for *ws*."""
        return self.server_export_running(ws) or export_in_progress(ws.project.workspace_path())

    def server_export_running(self, ws: ProjectWorkspace) -> bool:
        """Whether this server process holds a queued or running export job for *ws*."""
        return self._catalog.live_export_job(ws.path) is not None

    def cancel_export(self, project_path: Path) -> Job | None:
        """Cancel this server's live export job for *project_path*, if any."""
        job = self._catalog.live_export_job(project_path)
        return self.cancel(job.id) if job is not None else None

    def recent_snapshots(self, *, limit: int = 10) -> list[JobSnapshot]:
        return self._catalog.recent_snapshots(limit=limit)

    def get_job(self, job_id: str | None = None) -> Job | None:
        return self._catalog.get_job(job_id)

    def adopt_agent_job(
        self, *, tool_id: str, label: str, claim: str, project_path: str = ""
    ) -> Job:
        with self._model_removal_lock:
            return self._catalog.adopt_agent_job(
                tool_id=tool_id, label=label, claim=claim, project_path=project_path
            )

    def complete_agent_job(
        self, job: Job, *, status: str, message: str | None = None, error: str | None = None
    ) -> None:
        self._catalog.complete_agent_job(job, status=status, message=message, error=error)

    def listening_job(self, task_id: str) -> Job | None:
        return self._catalog.listening_job(task_id)

    def listening_progress_reporter(self) -> SsePublishReporter | None:
        """Publish-only SSE sink when the pipeline job itself has listeners."""
        with self._catalog._lock:
            job = self._catalog._job
            if job is None or job.status not in LIVE_JOB_STATUSES:
                return None
            if not job.has_listeners():
                return None
        return SsePublishReporter(self)

    def wait(self, job: Job, *, timeout: float | None = None) -> Job:
        """Block until ``job`` leaves queued/running (host MCP pipeline_run)."""
        deadline = None if timeout is None else time.monotonic() + timeout
        while job.status in LIVE_JOB_STATUSES:
            if deadline is not None and time.monotonic() >= deadline:
                raise TimeoutError(f"Timed out waiting for job {job.id}")
            time.sleep(0.05)
        return job

    def start(
        self,
        project_path: Path,
        *,
        from_step: str | None = None,
        only_step: str | None = None,
        skip_steps: list[str] | None = None,
        unattended: bool = False,
        config: Mapping[str, Any] | None = None,
        share_id: str | None = None,
    ) -> Job:
        return self._spawn(
            project_path,
            kind="pipeline",
            from_step=from_step,
            only_step=only_step,
            skip_steps=skip_steps,
            unattended=unattended,
            config=None if config is None else dict(config),
            origin=JobOrigin(share_id=share_id),
        )

    def start_render_preview(self, project_path: Path, *, share_id: str | None = None) -> Job:
        """Rebuild stems/premix via ``PipelineService.render_preview``."""
        return self._spawn(
            project_path, kind="render_preview", label="Render preview", origin=JobOrigin(share_id)
        )

    def start_restore(self, project_path: Path) -> str | None:
        return start_restore(self._catalog, self._spawn, project_path)

    def start_analyze(self, project_path: Path, *, apply: bool) -> Job:
        """Heuristic Analyze via ``analyze_working_set`` (same single-flight slot as pipeline)."""
        return self._spawn(project_path, kind="analyze", label="Analyze", config={"apply": apply})

    def start_split_speakers(
        self,
        project_path: Path,
        *,
        track_id: str,
        speaker_count: int,
        names: list[str] | None = None,
        enrollment: dict[str, list[tuple[float, float]]] | None = None,
        dry_run: bool = False,
        share_id: str | None = None,
        author: str | None = None,
        before_commit: Callable[[], None] | None = None,
    ) -> Job:
        """Split a one-track recording into a lane per speaker via ``SpeakerService``.

        ``enrollment`` holds each named speaker's source-second spans, as the CLI and MCP take them.
        """

        def validate_split() -> None:
            SpeakerService(ProjectWorkspace.open(project_path)).check_split(
                track_id, speaker_count=speaker_count, names=names, enrollment=enrollment
            )

        cfg = {
            "track_id": track_id,
            "speaker_count": speaker_count,
            "names": names,
            "enrollment": enrollment,
            "dry_run": dry_run,
        }
        return self._spawn(
            project_path,
            kind="split_speakers",
            label="Split speakers",
            config=cfg,
            validate=validate_split,
            origin=JobOrigin(share_id=share_id, author=author, before_commit=before_commit),
        )

    def start_bounce(
        self,
        project_path: Path,
        *,
        track_ids: list[str] | None = None,
        start_s: float | None = None,
        end_s: float | None = None,
        formats: list[str] | None = None,
        exact_range: ExactRangeTarget | None = None,
    ) -> Job:
        """Bounce stems/range via ``BounceService`` (same single-flight slot as pipeline)."""
        req = BounceRequest(
            track_ids=track_ids,
            start_s=start_s,
            end_s=end_s,
            formats=formats,
            exact_range=exact_range,
        )

        def validate_bounce() -> None:
            BounceService(ProjectWorkspace.open(project_path)).validate(req)

        return self._spawn(
            project_path,
            kind="bounce",
            label="Bounce",
            config={
                "track_ids": track_ids,
                "start_s": start_s,
                "end_s": end_s,
                "formats": formats,
                "exact_range": exact_range.model_dump(mode="json") if exact_range else None,
            },
            validate=validate_bounce,
        )

    def start_daw_export(self, project_path: Path, format: DawFormat) -> Job:
        from podcast_mcp.services.media import daw_format_blocker

        if blocker := daw_format_blocker(format):
            raise CodedValueError(blocker, code="daw_export_unavailable")
        return self._spawn(
            project_path, kind="daw_export", label="Export DAW session", config={"format": format}
        )

    def start_video_export(self, project_path: Path, request: VideoExportRequest) -> Job:
        """Render the program or one social clip. Refuses at once what can't be rendered."""
        from podcast_mcp.services.media import check_video_export

        return self._spawn(
            project_path,
            kind="video_export",
            label="Render video" if request.clip is None else "Render social clip",
            config={"request": request},
            validate=lambda: check_video_export(ProjectWorkspace.open(project_path), request),
        )

    def start_held_run(self, project_path: Path, cfg: HeldRunConfig) -> Job:
        return self._spawn(project_path, kind="debleed", label="Remove bleed", config=asdict(cfg))

    def start_export(
        self,
        project_path: Path,
        *,
        formats: list[dict[str, Any]] | None = None,
        target: ExportTarget | None = None,
        range: PartRequest | None = None,
        wait_for_rebuild: bool = True,
        share_id: str | None = None,
    ) -> Job:
        """Mastered deliverables via ``PipelineService.export_audio``.

        With ``range`` (timeline seconds, an optional name and overwrite) the job exports that range as
        a Part via ``PipelineService.export_part`` instead. The kind stays ``export``, so the one
        slot and the job row are shared. A named ``target`` is whole-episode and refuses a range.

        A mix rebuild of the same project (the automatic refresh after an edit, Undo or Redo)
        holds the slot only briefly, so the export queues behind it instead of refusing.
        ``wait_for_rebuild=False`` tries the slot once and refuses at once when it is taken.

        Whatever ``wait_for_rebuild`` says, the export also waits for a background transcript
        reconcile of the project (the one a Studio render leaves running), up to the same
        deadline, and then refuses with "The transcript is still updating."
        """
        if range is not None:
            check_part_target(target)
        formats = copy.deepcopy(formats)
        config: dict[str, Any] = {"formats": formats, "target": target.value if target else None}
        if range is not None:
            config["range"] = {
                "start_s": range.start_s,
                "end_s": range.end_s,
                "name": range.name,
                "overwrite": range.overwrite,
            }
        deadline = time.monotonic() + EXPORT_PREVIEW_WAIT_S
        scope = str(project_path.resolve())
        while True:
            if wait_for_rebuild:
                self._wait_out_mix_rebuild(scope, deadline)
            self._wait_out_reconcile(scope, deadline)
            try:
                return self._spawn(
                    project_path,
                    kind="export",
                    label="Export deliverables",
                    config=config,
                    origin=JobOrigin(share_id=share_id),
                )
            except JobSlotBusyError:
                if not wait_for_rebuild or self._live_mix_rebuild(scope) is None:
                    raise

    def _wait_out_mix_rebuild(self, scope: str, deadline: float) -> None:
        while (rebuild := self._live_mix_rebuild(scope)) is not None:
            try:
                self.wait(rebuild, timeout=max(0.0, deadline - time.monotonic()))
            except TimeoutError:
                raise JobSlotBusyError(MIX_STILL_UPDATING) from None

    def _wait_out_reconcile(self, scope: str, deadline: float) -> None:
        while reconcile_pending(Path(scope)):
            if time.monotonic() >= deadline:
                raise JobSlotBusyError(TRANSCRIPT_STILL_UPDATING)
            time.sleep(RECONCILE_POLL_S)

    def mix_rebuild_until(self, project_path: Path) -> float | None:
        """Epoch second a live premix rebuild of *project_path* stops counting, else ``None``.

        Derived from the live ``render_preview`` job, so it clears itself when the job
        finishes, is cancelled or dies; the cap only bounds a job that never ends.
        """
        job = self._live_mix_rebuild(str(project_path.resolve()))
        if job is None:
            return None
        started = job.started_wall_at if job.started_wall_at is not None else job.created_wall_at
        until = started + MIX_REBUILD_MAX_SEC
        return until if until > time.time() else None

    def _live_mix_rebuild(self, scope: str) -> Job | None:
        with self._catalog._lock:
            job = self._catalog._job
        if (
            job is not None
            and job.kind == "render_preview"
            and job.project_path == scope
            and job.status in LIVE_JOB_STATUSES
        ):
            return job
        return None

    @staticmethod
    def _cancel_slot(job: Job | None, job_id: str | None) -> Job | None:
        if job is None or (job_id is not None and job.id != job_id):
            return None
        if job.status in LIVE_JOB_STATUSES:
            job.cancel_requested = True
            job.message = "Cancel requested…"
        return job

    def cancel(self, job_id: str | None = None) -> Job | None:
        with self._catalog._lock:
            video = self._catalog.slot_job_locked("video_export")
            job = video if video is not None and video.id == job_id else self._catalog._job
            return self._cancel_slot(job, job_id)

    @contextmanager
    def host_tool_call(self) -> Iterator[None]:
        operation = object()
        with self._host_tool_lock:
            if self._removing_model:
                raise JobSlotBusyError("A model is being removed. Try again when it finishes.")
            self._host_tool_calls.add(operation)
        try:
            yield
        finally:
            with self._host_tool_lock:
                self._host_tool_calls.remove(operation)

    @contextmanager
    def model_removal(self) -> Iterator[None]:
        """Exclude job admission through removal, without blocking status or cancellation."""
        with self._model_removal_lock:
            with self._host_tool_lock:
                if self._host_tool_calls:
                    raise JobSlotBusyError("A job is running; remove the model when it finishes")
                self._removing_model = True
            try:
                live = self.get_bootstrap_job()
                if live is not None and live.status in LIVE_JOB_STATUSES:
                    raise BootstrapSlotBusyError(
                        "A download is running; remove the model when it finishes",
                        running=list(live.components),
                        cancelling=live.cancel_requested,
                    )
                if self.status()["running"]:
                    raise JobSlotBusyError("A job is running; remove the model when it finishes")
                yield
            finally:
                with self._host_tool_lock:
                    self._removing_model = False

    def start_bootstrap(
        self,
        *,
        components: list[str] | None = None,
        whisper_model: str | None = None,
        force: bool = False,
    ) -> tuple[Job, bool]:
        """First-run model download in the second slot: at most one, independent of ``_spawn``.

        Returns the job and whether it was already running. A request the live job already
        covers (see ``BootstrapRequest.covered_by``) joins it. Any other request while one
        runs, or while it is stopping, raises ``BootstrapSlotBusyError``, and so does a retry
        of a component the live job already failed: the slot holds one job, so the retry
        waits for it to end rather than joining a failure.
        """
        request = BootstrapRequest.of(
            components, whisper_model=whisper_model, force=force, catalog_only=True
        )
        with self._model_removal_lock, self._catalog._lock:
            current = self._catalog._bootstrap_job
            if current is not None and current.status in LIVE_JOB_STATUSES:
                running = list(current.components)
                live = BootstrapRequest(tuple(running), current.whisper_model, current.force)
                retries_failed = not set(request.components).isdisjoint(current.failed_components)
                if not current.cancel_requested and not retries_failed and request.covered_by(live):
                    return current, True
                raise BootstrapSlotBusyError(
                    "The running download is stopping; try again in a moment"
                    if current.cancel_requested
                    else f"Another download is already running ({', '.join(running)}); "
                    "try again when it finishes",
                    running=running,
                    cancelling=current.cancel_requested,
                )
            if current is not None and current.status in TERMINAL_JOB_STATUSES:
                self._catalog._archive_bootstrap_locked(current)
            job = Job.bootstrap(
                uuid.uuid4().hex[:12],
                list(request.components),
                whisper_model=request.whisper_model,
                force=request.force,
            )
            self._catalog._bootstrap_job = job

        thread = threading.Thread(
            target=self._run_bootstrap_job,
            args=(job,),
            daemon=True,
            name=f"bootstrap-job-{job.id}",
        )
        try:
            thread.start()
        except Exception:
            with job._lock:
                job.status = "error"
                job.finished_at = time.monotonic()
            with self._catalog._lock:
                if self._catalog._bootstrap_job is job:
                    self._catalog._bootstrap_job = current
            raise
        return job, False

    @staticmethod
    def _note_result(job: Job, name: str, info: Mapping[str, Any]) -> None:
        if not info.get("ok"):
            with job._lock:
                job.failed_components.append(name)

    def get_bootstrap_job(self, job_id: str | None = None) -> Job | None:
        return self._catalog.get_bootstrap_job(job_id)

    def cancel_bootstrap(self, job_id: str | None = None) -> Job | None:
        with self._catalog._lock:
            return self._cancel_slot(self._catalog._bootstrap_job, job_id)

    def _run_bootstrap_job(self, job: Job) -> None:
        job.status = "running"
        job.started_at = time.monotonic()
        job.publish({"type": "status", "job": job.snapshot()})
        reporter = JobProgressReporter(job)
        try:
            if job.cancel_requested:
                raise CancelledProgress("cancelled before it started")
            result = run_bootstrap(
                job.components or None,
                whisper_model=job.whisper_model,
                force=job.force,
                progress=reporter,
                cancel_check=lambda: job.cancel_requested,
                on_result=lambda name, info: self._note_result(job, name, info),
            )
            with job._lock:
                if job.cancel_requested:
                    job.status = "cancelled"
                    job.message = cancelled_copy(job.kind)
                elif not result.get("ok", False):
                    job.status = "error"
                    first = next(
                        (
                            info
                            for info in (result.get("results") or {}).values()
                            if isinstance(info, Mapping) and not info.get("ok")
                        ),
                        {},
                    )
                    job.failure = first.get("failure")
                    job.error = first.get("error") or "Bootstrap failed"
                    job.message = job.error
                else:
                    job.status = "ok"
                    job.message = "Bootstrap complete"
                    if unloadable := [
                        model_spec(name).label
                        for name, info in (result.get("results") or {}).items()
                        if isinstance(info, Mapping) and info.get("loads") is False
                    ]:
                        job.message = (
                            f"Download finished, but {', '.join(unloadable)} "
                            "cannot be loaded on this machine"
                        )
                job.result = dict(result)
                job.finished_at = time.monotonic()
        except Exception as exc:
            if isinstance(exc, CancelledProgress):
                logger.info("bootstrap job %s cancelled", job.id)
            else:
                logger.exception("bootstrap job %s failed", job.id)
            with job._lock:
                if job.cancel_requested:
                    job.status = "cancelled"
                    job.message = cancelled_copy(job.kind)
                else:
                    job.status = "error"
                    job.error = job.message = "The download could not be completed."
                job.finished_at = time.monotonic()
        finally:
            reporter.close()
        job.publish({"type": "done", "job": job.snapshot()})

    def retry_pipeline(self, project_path: Path, job_id: str) -> Job:
        original = self.get_job(job_id)
        path = project_path.resolve()
        if original is None or original.kind != "pipeline" or original.project_path != str(path):
            raise CodedValueError(
                "That run is no longer available. Start the run again.",
                code="pipeline_retry_unavailable",
            )
        with original._retry_lock:
            with original._lock:
                successor_id = original._retry_successor_id
                state = original._retry_state
                eligible = original.status == "error" and original.error_code == "model_needed"
            if successor_id is not None:
                successor = self.get_job(successor_id)
                if successor is not None:
                    return successor
                raise CodedValueError(
                    "That retry is no longer available. Check the run's result.",
                    code="pipeline_retry_unavailable",
                )
            if isinstance(state, PipelineRetryUnavailable) and state.reason == "changed_targets":
                raise CodedValueError(
                    "The transcript changed. Review it before starting the run again.",
                    code="pipeline_retry_stale",
                )
            if not eligible or not isinstance(state, PipelineRunIntent):
                raise CodedValueError(
                    "That run cannot resume. Start the run again.",
                    code="pipeline_retry_unavailable",
                )

            def validate() -> None:
                try:
                    unchanged = file_revision(path) == state.saved_revision
                except OSError:
                    unchanged = False
                if not unchanged:
                    raise CodedValueError(
                        "The project changed. Review it before starting the run again.",
                        code="pipeline_retry_stale",
                    )
                from podcast_mcp.services.pipeline import (
                    ensure_whisper_cached_for_run,
                    ensure_word_aligner_for_run,
                    ensure_word_aligner_override_supported_for_run,
                )

                ensure_word_aligner_override_supported_for_run(
                    state.config,
                    from_step=state.from_step,
                    only_step=state.only_step,
                    skip_steps=list(state.skip_steps),
                    resolved=True,
                )
                ensure_whisper_cached_for_run(
                    config=state.config,
                    from_step=state.from_step,
                    only_step=state.only_step,
                    skip_steps=list(state.skip_steps),
                    resolved=True,
                )
                ensure_word_aligner_for_run(
                    state.config,
                    from_step=state.from_step,
                    only_step=state.only_step,
                    skip_steps=list(state.skip_steps),
                    resolved=True,
                )

            try:
                successor = self._spawn(
                    path,
                    kind="pipeline",
                    from_step=state.from_step,
                    only_step=state.only_step,
                    skip_steps=list(state.skip_steps),
                    unattended=state.unattended,
                    retry=(state, original.id),
                    origin=JobOrigin(share_id=original.share_id),
                    validate=validate,
                    workspace_ref=original._workspace_ref,
                )
            except CodedFileNotFoundError as exc:
                raise CodedValueError(
                    "The project changed. Review it before starting the run again.",
                    code="pipeline_retry_stale",
                ) from exc
            with original._lock:
                original._retry_successor_id = successor.id
            return successor

    def _spawn(
        self,
        project_path: Path,
        *,
        kind: JobKind,
        from_step: str | None = None,
        only_step: str | None = None,
        skip_steps: list[str] | None = None,
        unattended: bool = False,
        config: dict[str, Any] | None = None,
        label: str | None = None,
        validate: Callable[[], None] | None = None,
        retry: tuple[PipelineRunIntent, str] | None = None,
        origin: JobOrigin | None = None,
        workspace_ref: WorkspaceRef | None = None,
    ) -> Job:
        busy = VIDEO_BUSY if kind == "video_export" else SLOT_BUSY
        refuse_while_restoring(self._catalog, project_path, kind)
        self._catalog.assert_slot_available(project_path, kind, busy_message=busy)
        with operation(workspace_ref or project_path.parent) as workspace:
            assert_job_workspace_admitted(project_path)
            if validate is not None:
                validate()
            with self._model_removal_lock, self._catalog._lock:
                self._catalog.assert_slot_available_locked(project_path, kind, busy_message=busy)
                current = self._catalog.slot_job_locked(kind)
                if current is not None and current.status in TERMINAL_JOB_STATUSES:
                    self._catalog._archive_job(current)
                retry_source, retry_of = retry if retry is not None else (None, None)
                src = origin or JobOrigin()
                job = Job(
                    id=uuid.uuid4().hex[:12],
                    project_path=str(project_path.resolve()),
                    from_step=from_step,
                    only_step=only_step,
                    kind=kind,
                    label=label,
                    skip_steps=list(skip_steps or []),
                    unattended=unattended,
                    config=copy.deepcopy(config),
                    share_id=src.share_id,
                    author=src.author,
                    before_commit=src.before_commit,
                    _retry_source=retry_source,
                    _workspace_ref=WorkspaceRef(
                        workspace.path, workspace.generation, project_path.name
                    ),
                    retry_of=retry_of,
                )
                self._catalog.set_slot_job_locked(kind, job)

            try:
                with lease_worker(workspace, self._run_job) as run:
                    threading.Thread(
                        target=run,
                        args=(job,),
                        daemon=True,
                        name=f"pipeline-job-{job.id}",
                    ).start()
            except Exception:
                with job._lock:
                    job.status = "error"
                    job.finished_at = time.monotonic()
                with self._catalog._lock:
                    if self._catalog.slot_job_locked(kind) is job:
                        self._catalog.set_slot_job_locked(kind, current)
                raise
            return job

    def _run_job(self, job: Job) -> None:
        with history_author(job.author or SYSTEM_AUTHOR):
            self._run_job_as_system(job)

    def _run_job_as_system(self, job: Job) -> None:
        with job._lock:
            job.status = "running"
            job.started_at = time.monotonic()
            job.started_wall_at = time.time()
            job.last_progress_at = job.started_wall_at
        job.publish({"type": "status", "job": job.snapshot()})
        self._announce_mix_rebuild(job)
        reporter = JobProgressReporter(job)
        try:
            try:
                with bind_progress(reporter):
                    done_message, result = self._execute_job(job, reporter)
                with job._lock:
                    if job.stopped:
                        job.status = "cancelled"
                        job.message = cancelled_copy(job.kind)
                        if result is not None:
                            job.result = (
                                {
                                    key: value
                                    for key, value in result.items()
                                    if key != "applied_settings"
                                }
                                if job.kind == "export"
                                else result
                            )
                    else:
                        job.status = "ok"
                        job.message = job.message or done_message
                        if result is not None:
                            job.result = result
                    job.finished_at = time.monotonic()
                    if job.steps and job.steps[-1].status == "running":
                        job.steps[-1].finished_at = job.finished_at
                        job.steps[-1].status = "error" if job.status == "cancelled" else "ok"
            except Exception as exc:
                with job._lock:
                    cancelled = (
                        job.cancel_requested
                        or isinstance(exc, CancelledProgress)
                        or "cancelled" in str(exc).lower()
                    )
                    job.status = "cancelled" if cancelled else "error"
                    job.finished_at = time.monotonic()
                    short = None if cancelled else short_fail_message(failure_text(exc))
                    job.error = short
                    if not cancelled:
                        job.error_code = exc.code if isinstance(exc, CodedError) else None
                        job.error_model = exc.payload() if isinstance(exc, ModelMissing) else None
                    job.message = (
                        cancelled_copy(job.kind) if cancelled else (short or failure_text(exc))
                    )
                    if job.steps and job.steps[-1].status == "running":
                        job.steps[-1].status = "error"
                        job.steps[-1].error = short
                        job.steps[-1].finished_at = job.finished_at
        finally:
            reporter.close()
        with self._catalog._lock:
            current = self._catalog.slot_job_locked(job.kind)
            if current is job and job.status in TERMINAL_JOB_STATUSES:
                self._catalog._archive_job(job)
        job.publish({"type": "done", "job": job.snapshot()})
        self._announce_mix_rebuild(job)

    @staticmethod
    def _announce_mix_rebuild(job: Job) -> None:
        """Push the premix's rebuilding flag to open tabs when a premix rebuild starts or ends."""
        if job.kind != "render_preview":
            return
        from podcast_mcp.services.document_sync import notify_document_changed

        notify_document_changed(job.project_path)

    def _execute_job(
        self,
        job: Job,
        reporter: JobProgressReporter,
    ) -> tuple[str, dict[str, Any] | None]:
        if (run := KIND_RUNNERS.get(job.kind)) is not None:
            return run(job, reporter)
        raw_target = (job.config or {}).get("target") if job.kind == "export" else None
        variant_target = ExportTarget(raw_target) if raw_target is not None else None
        path = Path(job.project_path)
        if variant_target is not None:
            ws = ProjectWorkspace.open(path, adopt=False)
        elif job.author is not None:
            ws = ProjectWorkspace.open(path, share_author=job.author)
        else:
            ws = ProjectWorkspace.open(path)

        def cancel_check() -> bool:
            return job.cancel_requested

        if job.cancel_requested:
            raise CancelledProgress(cancelled_copy(job.kind))
        if job.kind == "video_export":
            return run_video_export(ws, job, cancel_check)
        if job.kind == "storage_restore":
            return run_restore(ws, cancel_check)
        if job.kind == "bounce":
            return run_bounce(ws, job, cancel_check)
        if job.kind == "split_speakers":
            return SpeakerService.run_job(
                ws,
                job.config or {},
                progress=reporter,
                cancel_check=cancel_check,
                before_commit=job.before_commit,
            )
        if job.kind == "analyze":
            from podcast_mcp.services.pipeline import analyze_working_set

            cfg = job.config or {}
            result = analyze_working_set(
                Path(job.project_path),
                ws.project,
                apply=bool(cfg.get("apply")),
                cancel_check=cancel_check,
            )
            return "Analyze complete", dict(result)
        svc = PipelineService(ws)
        if job.kind == "export":
            cfg = job.config or {}
            if cfg.get("range"):
                part = svc.export_part(
                    cfg["range"]["start_s"],
                    cfg["range"]["end_s"],
                    cfg.get("formats"),
                    name=cfg["range"].get("name"),
                    overwrite=bool(cfg["range"].get("overwrite")),
                    cancel_check=cancel_check,
                )
                return "Export complete", part.job_result()
            if variant_target is not None:
                v = svc.export_variant(
                    variant_target, cfg.get("formats"), cancel_check=cancel_check
                )
                return "Export complete", dict(v.job_result())
            canonical_export = svc.export_audio(cfg.get("formats"), cancel_check=cancel_check)
            return "Export complete", dict(canonical_export.job_result())
        if job.kind == "render_preview":
            info = svc.render_preview(
                rerender=True,
                progress=reporter,
                cancel_check=cancel_check,
                defer_reconcile=True,
            )
            if isinstance(info, Mapping) and not info.get("ok", True):
                raise RuntimeError(
                    str(info.get("error") or "Render preview failed (premix missing)")
                )
            return "Render preview complete", None

        def capture_retry(state: PipelineRunIntent | PipelineRetryUnavailable) -> None:
            with job._lock:
                job._retry_state = state

        if job._retry_source is not None:
            run_result = svc.retry(
                job._retry_source,
                progress=reporter,
                cancel_check=cancel_check,
                on_model_wait=capture_retry,
                on_step_reuse=reporter.record_step_reuse,
            )
        else:
            run_result = svc.run(
                from_step=job.from_step,
                only_step=job.only_step,
                skip_steps=job.skip_steps or None,
                progress=reporter,
                unattended=job.unattended,
                config=job.config,
                cancel_check=cancel_check,
                on_model_wait=capture_retry,
                on_step_reuse=reporter.record_step_reuse,
            )
        job.result_step, job.result_steps = run_result.last_step, list(run_result.steps)
        job_result = run_result.job_result()
        return "Pipeline complete", None if job_result is None else dict(job_result)


_SHARED_JOBS: JobManager | None = None


def shared_job_manager(*, reset: bool = False) -> JobManager:
    """Process-wide job manager so host GUI and guest MCP share one render lock.

    Pass ``reset=True`` from ``create_app`` so each GUI process/test app starts
    with a clean lock (avoids leftover jobs across TestClient apps).
    """
    global _SHARED_JOBS
    if reset or _SHARED_JOBS is None:
        _SHARED_JOBS = JobManager()
        _SHARED_JOBS.hosts_held_runs = reset
    return _SHARED_JOBS


def studio_job_manager() -> JobManager | None:
    """Studio job manager if ``create_app`` (or a test) already constructed one."""
    return _SHARED_JOBS


def hosted_job_manager() -> JobManager | None:
    """The manager the Studio app made, else ``None``: only that process outlives a request."""
    jobs = _SHARED_JOBS
    return jobs if jobs is not None and jobs.hosts_held_runs else None

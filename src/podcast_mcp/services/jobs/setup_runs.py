"""Host-owned first runs for episodes imported while Studio setup is pending."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, nullcontext
from pathlib import Path
from typing import Any

from filelock import Timeout
from pydantic import BaseModel, TypeAdapter

from podcast_mcp import settings
from podcast_mcp.engines.onnx_session import OnnxOverrideUnsupportedError
from podcast_mcp.models import EpisodeProject, TrackRole, load_project
from podcast_mcp.services.jobs import LIVE_JOB_STATUSES, JobManager, JobSlotBusyError
from podcast_mcp.services.jobs.job import Job
from podcast_mcp.services.pipeline import (
    config_store,
    ensure_whisper_cached_for_run,
    ensure_word_aligner_for_run,
    ensure_word_aligner_override_supported_for_run,
    merge_pipeline_config,
    run_lacks_word_aligner,
    skip_steps_from_enabled,
)
from podcast_mcp.util import host_platform
from podcast_mcp.util.atomic_file import atomic_write
from podcast_mcp.util.file_locks import hold_shared_file_lock
from podcast_mcp.util.model_missing import ModelMissing
from podcast_mcp.util.workspace_admission import WorkspaceRef, operation

logger = logging.getLogger(__name__)

_POLL_SECONDS = 2.0


class SetupRun(BaseModel):
    path: Path
    created_at: str
    generation: str | None = None
    config: dict[str, Any]
    skip_steps: list[str] | None
    unattended: bool
    launch_project: Path | None = None


_RUNS = TypeAdapter(list[SetupRun])


def _needs_transcription(project: EpisodeProject) -> bool:
    dialogue = {
        track.id for track in project.tracks if track.media and track.role == TrackRole.DIALOGUE
    }
    return any(
        project.transcript_for_source(track_id, source_id) is None
        for track_id, source_id in {
            (clip.track_id, clip.source_id) for clip in project.clips if clip.track_id in dialogue
        }
    )


def _models_ready(entry: SetupRun) -> bool:
    ensure_word_aligner_override_supported_for_run(entry.config, skip_steps=entry.skip_steps)
    try:
        ensure_whisper_cached_for_run(
            config=entry.config, skip_steps=entry.skip_steps, memoize=True
        )
        ensure_word_aligner_for_run(entry.config, skip_steps=entry.skip_steps)
    except ModelMissing:
        return False
    return True


class SetupRunQueue:
    """Persist import intent outside the project and use the existing pipeline job slot."""

    def __init__(
        self,
        jobs: JobManager,
        path: Path | None = None,
        *,
        initial_project: Path | None = None,
        is_closing: Callable[[], bool] = lambda: False,
    ) -> None:
        self.jobs = jobs
        self._is_closing = is_closing
        self.path = path or settings.config_dir() / "setup-runs.json"
        self._launch_project = initial_project.resolve() if initial_project else None
        self._parked: dict[Path, tuple[str | None, str | None]] = {}

    def _read(self) -> list[SetupRun]:
        try:
            return _RUNS.validate_json(self.path.read_bytes())
        except FileNotFoundError:
            return []

    def _replace(self, entries: list[SetupRun]) -> None:
        atomic_write(self.path, lambda handle: handle.write(_RUNS.dump_json(entries)))

    def _owns(self, entry: SetupRun) -> bool:
        return self._launch_project is None or self._launch_project in (
            entry.path,
            entry.launch_project,
        )

    def waiting(self, project_path: Path | str) -> bool:
        path = Path(project_path).resolve()
        try:
            parked = self._parked.get(path) == self._model_epoch()
            return not parked and any(
                entry.path == path and entry.generation is not None and self._owns(entry)
                for entry in self._read()
            )
        except (OSError, ValueError):
            logger.warning("Could not read queued setup runs")
            return False

    def _live_download(self, component: str) -> Job | None:
        download = self.jobs.get_bootstrap_job()
        if (
            download is not None
            and download.status in LIVE_JOB_STATUSES
            and not download.cancel_requested
            and component in download.components
        ):
            return download
        return None

    def _downloading_whisper_model(self) -> str | None:
        download = self._live_download("whisper")
        return None if download is None else download.whisper_model

    def _word_timing_on_its_way(self, run: SetupRun) -> bool:
        """A live download still owes the word aligner this run would use.

        A first run that starts without it keeps Whisper's rough word times for good.
        """
        download = self._live_download("word-aligner")
        return (
            download is not None
            and "word-aligner" not in download.failed_components
            and run_lacks_word_aligner(run.config, skip_steps=run.skip_steps)
        )

    def _model_epoch(self) -> tuple[str | None, str | None]:
        download = self.jobs.get_bootstrap_job()
        return (None, None) if download is None else (download.id, download.status)

    def _resolve_model(self, entry: SetupRun, downloading_model: str | None) -> SetupRun:
        config = dict(merge_pipeline_config(entry.config))
        if downloading_model is not None:
            config["transcribe"]["model"] = downloading_model
        return entry.model_copy(update={"config": config})

    def enqueue(self, project_path: Path) -> bool:
        path = project_path.resolve()
        with operation(path.parent) as workspace:
            return self._enqueue_admitted(path, workspace.generation)

    def _enqueue_admitted(self, path: Path, generation: str) -> bool:
        project = load_project(path)
        if (
            not _needs_transcription(project)
            or host_platform.current().transcription == "unavailable"
        ):
            return False
        working = config_store().get(path, stage=False)
        # Home applies the current Prepare defaults before upload. The Whisper model for a
        # first run follows Setup, whose preference may change while the episode is waiting.
        transcribe = working.config.get("transcribe")
        staged_model = transcribe.pop("model", None) if isinstance(transcribe, dict) else None
        intent = SetupRun(
            path=path,
            created_at=project.created_at,
            generation=generation,
            config=working.config,
            skip_steps=(
                skip_steps_from_enabled(working.enabled_steps)
                if working.enabled_steps is not None
                else None
            ),
            unattended=working.unattended,
            launch_project=self._launch_project,
        )
        with hold_shared_file_lock(self.path.with_suffix(".lock"), timeout=2):
            self._parked.pop(path, None)
            entries = self._read()
            existing = next(
                (
                    entry
                    for entry in entries
                    if (entry.path, entry.generation) == (path, generation)
                ),
                None,
            )
            if existing is not None:
                return self._owns(existing)
            downloading_model = self._downloading_whisper_model()
            run = self._resolve_model(intent, downloading_model)
            model_changed = (
                staged_model is not None and staged_model != run.config["transcribe"]["model"]
            )
            if downloading_model is not None or model_changed:
                ensure_word_aligner_override_supported_for_run(
                    run.config, skip_steps=run.skip_steps
                )
            elif _models_ready(run) and not self._word_timing_on_its_way(run):
                return False
            self._replace([*(entry for entry in entries if entry.path != path), intent])
        return True

    def moved(
        self, old_project: Path, new_project: Path, *, source: WorkspaceRef | None = None
    ) -> None:
        """Follow an episode Studio moved: queued runs that name its old project file name the new one.

        The episode's own run follows, and so does its park. When this Studio was launched on
        the episode, the runs it queued for other episodes follow too, so it still owns them
        after the move and after a restart there. Another Studio's runs keep their owner.
        """
        old, new = old_project.resolve(), new_project.resolve()
        launched_here = self._launch_project == old

        admission = operation(new.parent, timeout=2) if source is not None else nullcontext()
        with admission as target, hold_shared_file_lock(self.path.with_suffix(".lock"), timeout=2):
            entries = self._read()
            followed = [
                entry.model_copy(
                    update={
                        "path": new if entry.path == old else entry.path,
                        "generation": (
                            target.generation
                            if target is not None
                            and source is not None
                            and entry.path == old
                            and entry.generation == source.generation
                            else entry.generation
                        ),
                        "launch_project": (
                            new
                            if launched_here and entry.launch_project == old
                            else entry.launch_project
                        ),
                    }
                )
                for entry in entries
            ]
            if followed != entries:
                self._replace(followed)
            if old in self._parked:
                self._parked[new] = self._parked.pop(old)
            if launched_here:
                self._launch_project = new

    def _remove(self, entry: SetupRun) -> None:
        # Matched by episode, not by every field: a move may have re-keyed the entry's launching
        # Studio while its run was going (#4088).
        with hold_shared_file_lock(self.path.with_suffix(".lock"), timeout=2):
            self._replace(
                [
                    queued
                    for queued in self._read()
                    if (queued.path, queued.created_at, queued.generation)
                    != (entry.path, entry.created_at, entry.generation)
                ]
            )

    def _dispatch(self, stop: threading.Event) -> None:
        job = self.jobs.get_job()
        if job is not None and job.status in LIVE_JOB_STATUSES:
            return
        for entry in self._read():
            if stop.is_set() or self._is_closing():
                return
            # Older intents keep their settings on disk. An explicit request can enqueue
            # the current episode, whose identity an older intent did not capture.
            if entry.generation is None or not self._owns(entry):
                continue
            epoch = self._model_epoch()
            try:
                with operation(entry.path.parent, timeout=0) as workspace:
                    if workspace.generation != entry.generation:
                        self._parked.pop(entry.path, None)
                        self._remove(entry)
                        continue
                    job = self._start_entry(entry, epoch, stop)
            except FileNotFoundError:
                if entry.path.parent.is_dir():
                    self._parked.pop(entry.path, None)
                    self._remove(entry)
                continue
            except (OSError, Timeout, ValueError):
                continue
            except JobSlotBusyError:
                return
            if job is None:
                continue
            while job.status in LIVE_JOB_STATUSES:
                if stop.wait(_POLL_SECONDS):
                    if not job.cancel_requested:
                        return
                    break
            # A foreground signal can end ffprobe before the server cancels its job.
            if job.status != "ok" and (
                job.interrupted_by_shutdown or (self._is_closing() and not job.cancel_requested)
            ):
                return
            if job.error_code == "model_needed":
                self._parked[entry.path] = epoch
            else:
                self._parked.pop(entry.path, None)
                self._remove(entry)
            return

    def _start_entry(
        self, entry: SetupRun, epoch: tuple[str | None, str | None], stop: threading.Event
    ) -> Job | None:
        project = load_project(entry.path)
        if project.created_at != entry.created_at or not _needs_transcription(project):
            self._parked.pop(entry.path, None)
            self._remove(entry)
            return None
        if self._parked.get(entry.path) == epoch:
            return None
        run = self._resolve_model(entry, self._downloading_whisper_model())
        try:
            if not _models_ready(run) or self._word_timing_on_its_way(run):
                return None
        except OnnxOverrideUnsupportedError:
            # The pipeline job reports the refusal before it opens a model.
            pass
        if stop.is_set() or self._is_closing():
            return None
        return self.jobs.start(
            entry.path,
            config=run.config,
            skip_steps=entry.skip_steps,
            unattended=entry.unattended,
        )

    def _run(self, stop: threading.Event) -> None:
        while not stop.wait(_POLL_SECONDS):
            if not self.path.is_file():
                continue
            try:
                with hold_shared_file_lock(self.path.with_suffix(".dispatch.lock"), timeout=0):
                    self._dispatch(stop)
            except Timeout:
                continue
            except Exception:
                logger.exception("Could not dispatch a first-run episode")
                if stop.wait(30):
                    return

    @asynccontextmanager
    async def running(self) -> AsyncIterator[None]:
        stop = threading.Event()
        thread = threading.Thread(
            target=self._run, args=(stop,), name="setup-run-queue", daemon=True
        )
        thread.start()
        try:
            yield
        finally:
            stop.set()
            await asyncio.to_thread(thread.join)

"""Job lookup, cancel and run start shared by the owner pipeline routes and the guest twins."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fastapi import HTTPException

from podcast_mcp.config.defaults import DefaultsFileError
from podcast_mcp.gui.routes.deps import bad_request_error, coded_exception_error, coded_http_error
from podcast_mcp.services.jobs import Job, JobManager
from podcast_mcp.services.pipeline import (
    OnnxOverrideUnsupportedError,
    ensure_whisper_cached_for_run,
    ensure_word_aligner_for_run,
    ensure_word_aligner_override_supported_for_run,
    project_defaults,
    transcribe_run_config,
)
from podcast_mcp.services.pipeline import (
    check_steps as validate_pipeline_steps,
)
from podcast_mcp.util.coded_error import CodedValueError

NO_PIPELINE_JOB = "No pipeline job"


def _found(job: Job | None, detail: str) -> Job:
    if job is None:
        raise coded_http_error(404, detail, code="job_not_found")
    return job


def find_job(jobs: JobManager, job_id: str | None) -> Job:
    return _found(jobs.get_job(job_id), NO_PIPELINE_JOB)


def cancel_job(jobs: JobManager, job_id: str | None, *, detail: str = NO_PIPELINE_JOB) -> Job:
    return _found(jobs.cancel(job_id), detail)


def check_steps(from_step: str | None, only_step: str | None, skip_steps: list[str] | None) -> None:
    try:
        validate_pipeline_steps(from_step, only_step, skip_steps)
    except CodedValueError as exc:
        raise coded_http_error(400, str(exc), code=exc.code) from exc


def owner_busy_error(exc: RuntimeError) -> HTTPException:
    return coded_exception_error(409, exc, code="pipeline_busy")


@dataclass(frozen=True)
class PipelineJobStartSpec:
    """Explicit parameters for starting a pipeline job."""

    config: dict[str, Any] | None
    from_step: str | None
    only_step: str | None
    skip_steps: list[str] | None
    unattended: bool
    force_transcribe: bool
    overwrite_edited: bool
    retime_words: bool
    persist: Callable[[], None] | None = None
    busy_error: Callable[[RuntimeError], HTTPException] | None = None


def start_pipeline_job(
    jobs: JobManager,
    project_path: Path,
    spec: PipelineJobStartSpec,
) -> Job:
    """``spec.persist`` runs before the model checks; a guest passes none."""
    try:
        run_config = transcribe_run_config(
            spec.config,
            force=spec.force_transcribe,
            overwrite_edited=spec.overwrite_edited,
            retime_words=spec.retime_words,
            base=project_defaults(project_path),
        )
        if spec.persist is not None:
            spec.persist()
    except DefaultsFileError:
        raise
    except ValueError as exc:
        raise bad_request_error(exc) from exc

    try:
        ensure_word_aligner_override_supported_for_run(
            run_config,
            from_step=spec.from_step,
            only_step=spec.only_step,
            skip_steps=spec.skip_steps,
        )
        ensure_whisper_cached_for_run(
            config=run_config,
            from_step=spec.from_step,
            only_step=spec.only_step,
            skip_steps=spec.skip_steps,
            memoize=True,  # early 409 only; PipelineService.run re-hashes before its checkpoint
        )
        ensure_word_aligner_for_run(
            run_config,
            from_step=spec.from_step,
            only_step=spec.only_step,
            skip_steps=spec.skip_steps,
        )
    except OnnxOverrideUnsupportedError as exc:
        raise coded_http_error(409, str(exc), code=exc.code) from exc

    try:
        return jobs.start(
            project_path,
            from_step=spec.from_step,
            only_step=spec.only_step,
            skip_steps=spec.skip_steps,
            unattended=spec.unattended,
            config=run_config,
        )
    except RuntimeError as exc:
        if spec.busy_error is None:
            raise
        raise spec.busy_error(exc) from exc

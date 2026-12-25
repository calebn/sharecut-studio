"""What a ``pipeline`` slot job hands to ``PipelineService`` and records from it."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.jobs import Job, JobManager
from podcast_mcp.services.pipeline import PipelineRunResult, PipelineService


@pytest.mark.parametrize("author", [None, "guest:abc"])
def test_a_pipeline_job_opens_as_its_author_and_records_the_run(
    minimal_project: str, monkeypatch: pytest.MonkeyPatch, author: str | None
) -> None:
    opened: list[dict[str, Any]] = []
    ran: list[dict[str, Any]] = []
    real_open = ProjectWorkspace.open

    def recording_open(path: Path, **kwargs: Any) -> ProjectWorkspace:
        opened.append(kwargs)
        return real_open(path)

    def run(_self: PipelineService, **kwargs: Any) -> PipelineRunResult:
        ran.append(kwargs)
        return PipelineRunResult(last_step="ingest_tracks", steps=[])

    monkeypatch.setattr(ProjectWorkspace, "open", recording_open)
    monkeypatch.setattr(PipelineService, "run", run)
    job = Job(
        id="pipe",
        project_path=str(minimal_project),
        only_step="ingest_tracks",
        unattended=True,
        author=author,
    )

    JobManager()._run_job(job)

    assert (job.status, job.message) == ("ok", "Pipeline complete")
    assert (job.result_step, job.result_steps) == ("ingest_tracks", [])
    assert opened == [{} if author is None else {"share_author": author}]
    asked = ran[0]
    assert (asked["only_step"], asked["skip_steps"], asked["unattended"]) == (
        "ingest_tracks",
        None,
        True,
    )


def test_a_pipeline_job_cancelled_before_it_starts_runs_no_step(
    minimal_project: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(PipelineService, "run", lambda *_a, **_k: pytest.fail("ran"))
    job = Job(id="stopped", project_path=str(minimal_project), cancel_requested=True)

    JobManager()._run_job(job)

    assert job.status == "cancelled"

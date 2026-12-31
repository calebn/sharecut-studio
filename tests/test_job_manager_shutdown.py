import threading
import time

from fastapi.testclient import TestClient

from podcast_mcp.gui.server import create_app
from podcast_mcp.services.jobs.manager import JobManager
from podcast_mcp.util.progress import CancelledProgress


def test_studio_shutdown_cancels_its_jobs_and_waits_for_their_threads(minimal_project, monkeypatch):
    def until_cancelled(_self, job, _reporter):
        while not job.cancel_requested:
            time.sleep(0.01)
        raise CancelledProgress("cancelled")

    monkeypatch.setattr(JobManager, "_execute_job", until_cancelled)
    app = create_app(served_project=minimal_project)
    with TestClient(app):
        job = app.state.jobs.start_analyze(minimal_project, apply=False)
    try:
        assert f"pipeline-job-{job.id}" not in {thread.name for thread in threading.enumerate()}
        assert job.status == "cancelled"
    finally:
        job.cancel_requested = True

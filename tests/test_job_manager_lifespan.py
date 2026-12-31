from fastapi.testclient import TestClient

from podcast_mcp.gui.server import create_app
from podcast_mcp.services.jobs import hosted_job_manager, shared_job_manager


def test_standalone_tools_after_studio_exit_get_a_fresh_manager():
    app = create_app()
    with TestClient(app):
        assert shared_job_manager() is app.state.jobs
    assert hosted_job_manager() is None
    assert shared_job_manager() is not app.state.jobs


def test_closing_one_app_cannot_release_another_apps_manager():
    with TestClient(create_app()):
        newer = create_app()
    assert shared_job_manager() is newer.state.jobs

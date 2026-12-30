"""A Studio that listens beyond loopback runs with strict session checks or does not start."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from podcast_mcp import settings
from podcast_mcp.cli.main import app
from podcast_mcp.gui import serve
from podcast_mcp.services.app import ensure_viewer
from podcast_mcp.services.session_sync import ensure_non_loopback_session_auth

AUTHZ = "PODCAST_SESSION_AUTHZ"
NETWORK_HOSTS = ["0.0.0.0", "::", "192.168.1.20", ""]


@pytest.mark.parametrize("host", NETWORK_HOSTS)
@pytest.mark.parametrize("configured", [None, "", "  ", "strict", "STRICT", " true ", "1"])
def test_network_bind_runs_strict(monkeypatch, host, configured):
    if configured is not None:
        monkeypatch.setenv(AUTHZ, configured)

    assert ensure_non_loopback_session_auth(host)
    assert settings.value(AUTHZ) == "strict"


@pytest.mark.parametrize("host", NETWORK_HOSTS)
@pytest.mark.parametrize("configured", ["off", "0", "false", "stric"])
def test_network_bind_refuses_a_non_strict_setting(monkeypatch, host, configured):
    monkeypatch.setenv(AUTHZ, configured)

    with pytest.raises(ValueError, match=AUTHZ):
        ensure_non_loopback_session_auth(host)
    assert settings.value(AUTHZ) == configured


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "localhost"])
def test_loopback_bind_keeps_the_setting(monkeypatch, host):
    monkeypatch.setenv(AUTHZ, "off")

    assert ensure_non_loopback_session_auth(host) is None
    assert settings.value(AUTHZ) == "off"


def test_cli_gui_says_why_it_does_not_start(monkeypatch, minimal_project):
    monkeypatch.setenv(AUTHZ, "off")

    with patch("podcast_mcp.gui.bind.run_gui_server") as run:
        result = CliRunner().invoke(
            app,
            ["gui", "--project", str(minimal_project), "--host", "0.0.0.0", "--no-open"],
        )

    assert result.exit_code == 1
    assert AUTHZ in result.output
    run.assert_not_called()


def test_gui_server_process_says_why_it_does_not_start(monkeypatch):
    monkeypatch.setenv(AUTHZ, "off")

    with patch("podcast_mcp.gui.bind.run_gui_server") as run, pytest.raises(SystemExit) as exit_:
        serve.main(["--host", "0.0.0.0"])

    assert AUTHZ in str(exit_.value)
    run.assert_not_called()


def test_background_viewer_reports_why_it_does_not_start(monkeypatch, minimal_project):
    monkeypatch.setenv(AUTHZ, "off")

    with patch("podcast_mcp.services.app.gui_launch.popen") as popen:
        result = ensure_viewer(minimal_project, host="0.0.0.0", open_browser=False)

    assert not result.ok
    assert result.error is not None and AUTHZ in result.error
    popen.assert_not_called()

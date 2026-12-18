from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from host_session_helpers import LOOPBACK_PEER, exchange
from podcast_mcp.gui.server import create_app
from podcast_mcp.util.video_gate import video_enabled


@pytest.fixture(autouse=True)
def _isolate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PODCAST_MCP_CACHE", str(tmp_path / "cache"))
    monkeypatch.setenv("PODCAST_SESSION_TOKEN", "route-token")
    monkeypatch.delenv("PODCAST_VIDEO", raising=False)


def _bootstrap_host() -> dict[str, Any]:
    app = create_app()
    client = TestClient(app, client=LOOPBACK_PEER)
    headers: dict[str, str] = {}
    if app.state.host_sessions is None:
        headers["X-Podcast-Token"] = "route-token"
    else:
        exchange(client, app)
    response = client.get("/api/bootstrap/status", headers=headers)
    assert response.status_code == 200
    return response.json()["host"]


@pytest.mark.parametrize("value", ["1", "true", "yes", "on", "TRUE", " On "])
def test_video_is_on_for_each_on_value(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", value)
    assert video_enabled() is True


@pytest.mark.parametrize("value", ["0", "false", "no", "off", "2", "enabled"])
def test_video_is_off_for_any_other_value(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", value)
    assert video_enabled() is False


def test_video_is_off_when_unset() -> None:
    assert video_enabled() is False


@pytest.mark.parametrize("value", ["", "   "])
def test_video_is_off_when_blank(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", value)
    assert video_enabled() is False


def test_the_host_payload_reports_video_off_by_default() -> None:
    assert _bootstrap_host()["video"] is False


def test_the_host_payload_reports_video_on_when_the_host_turns_it_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    assert _bootstrap_host()["video"] is True

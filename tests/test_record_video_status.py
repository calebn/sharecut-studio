"""``podcast record video``, ``record_video_tool`` and the sessions route say the same."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.test_record_landing import _cmd
from tests.video_guest_fixtures import presign_body, video_room
from typer.testing import CliRunner

from podcast_mcp.cli.record import record_app
from podcast_mcp.gui.routes import record_video_upload
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp.tools.record import record_video_tool
from podcast_mcp.services.record.video_segment_states import VideoRefusal
from podcast_mcp.services.record.video_status import record_video_status


def test_cli_and_mcp_report_the_video_the_sessions_route_does_and_no_link(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with video_room(minimal_project, sample_wav, monkeypatch, guests=2, stop=False) as built:
        built.upload(b"video" * 100)
        built.store().note_refusal(
            built.key(segment=1),
            sha256="a" * 64,
            reason=VideoRefusal.TOO_LARGE,
            duration_sec=2.0,
        )
        removed = built.guests[1].pid
        built.store().note_refusal(
            built.key(guest=1),
            sha256="b" * 64,
            reason=VideoRefusal.HOST_AWAY,
            duration_sec=2.0,
            now_ns=0,
        )
        built.service().submit(
            _cmd("RemoveParticipant", payload={"participant_id": removed}), now_wall_ms=12_000
        )
        path = str(built.ws.path)
        shown = CliRunner().invoke(record_app, ["video", "--project", path])
        assert shown.exit_code == 0, shown.output
        cli = json.loads(shown.output)
        assert cli == json.loads(record_video_tool(path))
        route = TestClient(create_app(), base_url="http://127.0.0.1").get(
            "/api/record/sessions", params={"path": path}
        )
        assert route.status_code == 200, route.text
        [listed] = route.json()["sessions"]
        [session] = cli["sessions"]
        assert set(session) == {
            "session_id",
            "number",
            "name",
            "state",
            "video_status",
            "people",
        }
        for key in ("session_id", "number", "name", "state", "video_status"):
            assert session[key] == listed[key]
        people = {person["participant_id"]: person for person in session["people"]}
        rows = {p["participant_id"]: p for p in listed["participants"] + listed["removed_people"]}
        assert set(people) == set(rows)
        assert people[removed]["removed"] is True
        for pid, person in people.items():
            assert set(person) == {
                "participant_id",
                "display_label",
                "removed",
                "recorded_until",
                "video",
            }
            assert person["video"] == rows[pid]["video"]
            assert person["recorded_until"] == rows[pid]["recorded_until"]
        assert people[built.guests[0].pid]["video"]["refused"][0]["reason"] == "too_large"
        said = shown.output
        assert "/rec/" not in said and '"url"' not in said
        assert built.token not in said
        assert str(built.room["producer"]["token"]) not in said


def test_video_for_the_hosts_page_reads_unfinished_once_its_guest_is_removed(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    start = int(time.time() * 1000) - 20_000
    with video_room(minimal_project, sample_wav, monkeypatch, stop=False, start_ms=start) as built:
        monkeypatch.setattr(record_video_upload, "_store_client", lambda: None)
        guest = built.guests[0]
        sent = built.http.post(
            built.url("/presign"), json=presign_body(b"video" * 100), headers=guest.headers
        )
        assert sent.json()["mode"] == "peer"
        built.service().submit(
            _cmd("RemoveParticipant", payload={"participant_id": guest.pid}),
            now_wall_ms=start + 12_000,
        )
        [session] = record_video_status(built.ws.project)["sessions"]
        [video] = [p["video"] for p in session["people"] if p["removed"]]
        assert video["sending_sec"] == 0.0
        assert video["unfinished_sec"] > 0

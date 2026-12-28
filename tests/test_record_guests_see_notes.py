"""Host/producer setting `guests_see_notes`, per-note visibility, CLI/MCP, and event filtering."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient
from tests.test_held_av_exports import _review
from tests.test_record_ws import _drain_until, _join, _record_command
from typer.testing import CliRunner

from actors import HOST_AGENT, HOST_PERSON
from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp.tools import record as record_tools
from podcast_mcp.mcp.tools.record import record_guests_see_notes_tool, record_state_tool
from podcast_mcp.models import load_project, save_project
from podcast_mcp.models.actor import acting_as
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import (
    CAP_COMMENT,
    CAP_JOIN,
    CAP_MONITOR,
    RECORD_ROLE_PRESETS,
    RECORD_ROLE_PRODUCER,
)
from podcast_mcp.services.record.commands import (
    COMMAND_TYPES,
    HOST_ONLY,
    HOST_OR_PRODUCER_COMMENT,
    RecordAuthzError,
    RecordCommand,
    authorize_record_command,
)
from podcast_mcp.services.record.live_comments import (
    RecordLiveCommentError,
    RecordLiveCommentStore,
    upsert_live_comment,
)
from podcast_mcp.services.record.reducer import apply_record_command
from podcast_mcp.services.record.service import (
    RecordSessionService,
    filter_record_event_for_guest,
    next_record_client_seq,
    reset_record_runtime_for_tests,
)
from podcast_mcp.services.record.state import RecordSnapshot, empty_record_snapshot
from podcast_mcp.util.coded_error import CodedValueError


def _cmd(payload, *, role="host", pid="p_host") -> RecordCommand:
    return RecordCommand.parse(
        command_type="SetGuestsSeeNotes",
        payload=payload,
        client_id="c",
        role=role,
        participant_id=pid,
        client_seq=1,
    )


def _set(snap: RecordSnapshot, enabled: bool) -> RecordSnapshot:
    return apply_record_command(snap, _cmd({"enabled": enabled}), now_wall_ms=1)


def _seed_ws(minimal_project, sample_wav) -> ProjectWorkspace:
    reset_record_runtime_for_tests()
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    return ProjectWorkspace.open(minimal_project)


def test_snapshot_default_off_and_field_present() -> None:
    snap = empty_record_snapshot("s")
    assert snap.guests_see_notes is False
    assert snap.model_dump()["guests_see_notes"] is False


@pytest.mark.parametrize("state", ["lobby", "recording", "paused", "stopped"])
def test_set_guests_see_notes_sets_and_clears_in_any_state(state: str) -> None:
    snap = empty_record_snapshot("s").model_copy(update={"state": state})
    on = _set(snap, True)
    assert on.guests_see_notes is True
    assert _set(on, True).guests_see_notes is True
    assert _set(on, False).guests_see_notes is False
    assert snap.guests_see_notes is False


def test_set_guests_see_notes_authz_and_producer_caps() -> None:
    assert "SetGuestsSeeNotes" in HOST_OR_PRODUCER_COMMENT
    assert "SetGuestsSeeNotes" not in HOST_ONLY
    assert "SetGuestsSeeNotes" in COMMAND_TYPES
    producer_caps = RECORD_ROLE_PRESETS[RECORD_ROLE_PRODUCER]
    assert "control" not in producer_caps
    assert set(producer_caps) == {CAP_MONITOR, CAP_COMMENT}

    caps_path = Path(__file__).resolve().parents[1] / "contracts" / "caps.json"
    caps_json = json.loads(caps_path.read_text(encoding="utf-8"))
    assert "control" not in caps_json["capabilities"]

    authorize_record_command(role="host", capabilities=[], command_type="SetGuestsSeeNotes")
    authorize_record_command(
        role="producer", capabilities=[CAP_MONITOR, CAP_COMMENT], command_type="SetGuestsSeeNotes"
    )
    with pytest.raises(RecordAuthzError, match="host or producer comment capability required"):
        authorize_record_command(
            role="producer", capabilities=[CAP_MONITOR], command_type="SetGuestsSeeNotes"
        )
    with pytest.raises(RecordAuthzError, match="host or producer comment capability required"):
        authorize_record_command(
            role="guest",
            capabilities=[CAP_JOIN, CAP_MONITOR, CAP_COMMENT],
            command_type="SetGuestsSeeNotes",
        )


@pytest.mark.parametrize("payload", [{}, {"enabled": "yes"}, {"enabled": 1}, {"enabled": None}])
def test_set_guests_see_notes_rejects_invalid_payload(payload) -> None:
    with pytest.raises(CodedValueError):
        _cmd(payload)


def _row(
    cid: str,
    author: str,
    body: str,
    *,
    visibility: str | None = None,
) -> dict:
    return {"id": cid, "author": author, "body": body, "visibility": visibility}


COMMENTS = [
    _row("own", "p_me", "my note"),
    _row("note", "p_other", "their note"),
    _row("everyone", "p_host", "for everyone", visibility="everyone"),
    _row("hosts_only", "p_host", "host secret", visibility="hosts"),
    _row("marker", "p_other", "Marker"),
    _row("spaced", "p_other", " Marker "),
]


def _visible(role: str, pid: str, *, flag: bool | None, shape: str = "event") -> list[str]:
    snap: dict = {"comments": [dict(c) for c in COMMENTS]}
    if flag is not None:
        snap["guests_see_notes"] = flag
    event = {"type": "Applied", "snapshot": snap} if shape == "event" else snap
    out = filter_record_event_for_guest(event, participant_id=pid, role=role)
    assert out is not None
    body = out["snapshot"] if shape == "event" else out
    return [c["id"] for c in body["comments"]]


@pytest.mark.parametrize("shape", ["event", "bare"])
def test_guest_filter_setting_off(shape: str) -> None:
    for flag in (False, None):
        assert _visible("guest", "p_me", flag=flag, shape=shape) == [
            "own",
            "everyone",
            "marker",
        ]


@pytest.mark.parametrize("shape", ["event", "bare"])
def test_guest_filter_setting_on(shape: str) -> None:
    assert _visible("guest", "p_me", flag=True, shape=shape) == [
        "own",
        "note",
        "everyone",
        "marker",
        "spaced",
    ]


def test_guest_without_comments_sees_markers_and_everyone_when_off() -> None:
    assert _visible("guest", "p_new", flag=False) == ["everyone", "marker"]


@pytest.mark.parametrize("role", ["host", "producer"])
def test_host_and_producer_see_everything_with_setting_off(role: str) -> None:
    assert _visible(role, "p_x", flag=False) == [
        "own",
        "note",
        "everyone",
        "hosts_only",
        "marker",
        "spaced",
    ]


def test_setting_applies_only_to_the_snapshot_that_carries_it() -> None:
    event = {
        "type": "Applied",
        "snapshot": {"guests_see_notes": True, "comments": [dict(c) for c in COMMENTS]},
        "history": [{"snapshot": {"comments": [dict(c) for c in COMMENTS]}}],
    }
    out = filter_record_event_for_guest(event, participant_id="p_me", role="guest")
    assert out is not None
    assert [c["id"] for c in out["snapshot"]["comments"]] == [
        "own",
        "note",
        "everyone",
        "marker",
        "spaced",
    ]
    assert [c["id"] for c in out["history"][0]["snapshot"]["comments"]] == [
        "own",
        "everyone",
        "marker",
    ]


@pytest.mark.parametrize("role", ["guest", "producer", "host"])
def test_filter_record_event_for_guest_all_event_shapes(role: str) -> None:
    snap = {
        "session_id": "s1",
        "target": {"kind": "end"},
        "guests_see_notes": False,
        "participants": [
            {"participant_id": "p_me", "lease": "secret-lease", "lease_hash": "hash-1"},
        ],
        "comments": [dict(c) for c in COMMENTS],
    }
    applied = {
        "plane": "record",
        "type": "Applied",
        "lease_token": "leak",
        "command": {"type": "Comment", "participant_id": "p_host"},
        "snapshot": dict(snap),
    }
    snapshot_ev = {
        "plane": "record",
        "type": "Snapshot",
        "snapshot": dict(snap),
    }
    echo = {
        "plane": "record",
        "type": "Echo",
        "command_type": "Join",
        "participant_id": "p_me",
        "lease": "echo-secret-lease",
        "snapshot": dict(snap),
    }
    signal_mine = {
        "plane": "record",
        "type": "Signal",
        "from": "p_host",
        "to": "p_me",
        "lease": "x",
    }
    signal_other = {"plane": "record", "type": "Signal", "from": "p_host", "to": "p_other"}

    for ev in (applied, snapshot_ev, echo):
        filtered = filter_record_event_for_guest(ev, participant_id="p_me", role=role)
        assert filtered is not None
        assert "lease" not in str(filtered).lower()
        if role == "guest":
            assert "target" not in filtered["snapshot"]
            assert [c["id"] for c in filtered["snapshot"]["comments"]] == [
                "own",
                "everyone",
                "marker",
            ]
        else:
            assert filtered["snapshot"]["target"] == {"kind": "end"}
            assert [c["id"] for c in filtered["snapshot"]["comments"]] == [
                "own",
                "note",
                "everyone",
                "hosts_only",
                "marker",
                "spaced",
            ]

    assert filter_record_event_for_guest(signal_other, participant_id="p_me", role=role) is None
    kept_sig = filter_record_event_for_guest(signal_mine, participant_id="p_me", role=role)
    assert kept_sig is not None
    assert "lease" not in kept_sig
    assert kept_sig["to"] == "p_me"


def test_comment_visibility_validation_and_role_normalization(minimal_project, sample_wav) -> None:
    with pytest.raises(CodedValueError):
        RecordCommand.parse(
            command_type="Comment",
            payload={"id": "live-bad", "body": "note", "visibility": "public"},
            client_id="c",
            role="host",
            participant_id="p_host",
            client_seq=1,
        )

    ws = _seed_ws(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    guest_echo, _ = svc.join(
        share_id=room["guest"]["id"],
        role="guest",
        display_name="Ava",
        client_id="rec-g",
        connection_id="c-g",
        capabilities=["join", "monitor", "comment"],
        client_seq=1,
    )
    guest_id = str(guest_echo["participant_id"])
    prod_echo, _ = svc.join(
        share_id=room["producer"]["id"],
        role="producer",
        display_name="Pat",
        client_id="rec-p",
        connection_id="c-p",
        capabilities=["monitor", "comment"],
        client_seq=1,
    )
    prod_id = str(prod_echo["participant_id"])
    svc.submit(
        RecordCommand.parse(
            command_type="Join",
            payload={"display_name": "Host"},
            client_id="c-host",
            role="host",
            participant_id="p_host",
            client_seq=next_record_client_seq(),
        ),
        now_wall_ms=0,
    )
    svc.submit(
        RecordCommand.parse(
            command_type="Consent",
            payload={"accepted": True},
            client_id="rec-g",
            role="guest",
            participant_id=guest_id,
            client_seq=next_record_client_seq(),
        ),
        now_wall_ms=0,
        capabilities=["join", "monitor", "comment"],
    )
    svc.submit(
        RecordCommand.parse(
            command_type="Start",
            payload={},
            client_id="c-host",
            role="host",
            participant_id="p_host",
            client_seq=next_record_client_seq(),
        ),
        now_wall_ms=0,
    )

    # Guest cannot force visibility="hosts" or "everyone" — normalized to None.
    for cid, vis in (("live-g1", "hosts"), ("live-g2", "everyone")):
        svc.submit(
            RecordCommand.parse(
                command_type="Comment",
                payload={"id": cid, "body": f"guest {vis}", "visibility": vis},
                client_id="rec-g",
                role="guest",
                participant_id=guest_id,
                client_seq=next_record_client_seq(),
            ),
            now_wall_ms=1000,
            capabilities=["join", "monitor", "comment"],
        )

    # Marker always normalizes visibility to None even from host.
    svc.submit(
        RecordCommand.parse(
            command_type="Comment",
            payload={"id": "live-hm", "body": "Marker", "visibility": "hosts"},
            client_id="c-host",
            role="host",
            participant_id="p_host",
            client_seq=next_record_client_seq(),
        ),
        now_wall_ms=1100,
    )

    # Host and producer preserve explicit visibility.
    svc.submit(
        RecordCommand.parse(
            command_type="Comment",
            payload={"id": "live-he", "body": "host public", "visibility": "everyone"},
            client_id="c-host",
            role="host",
            participant_id="p_host",
            client_seq=next_record_client_seq(),
        ),
        now_wall_ms=1200,
    )
    svc.submit(
        RecordCommand.parse(
            command_type="Comment",
            payload={"id": "live-ph", "body": "prod private", "visibility": "hosts"},
            client_id="rec-p",
            role="producer",
            participant_id=prod_id,
            client_seq=next_record_client_seq(),
        ),
        now_wall_ms=1300,
        capabilities=["monitor", "comment"],
    )

    by_id = {c["id"]: c for c in svc.snapshot()["comments"]}
    assert by_id["live-g1"]["visibility"] is None
    assert by_id["live-g2"]["visibility"] is None
    assert by_id["live-hm"]["visibility"] is None
    assert by_id["live-he"]["visibility"] == "everyone"
    assert by_id["live-ph"]["visibility"] == "hosts"


def test_live_comment_store_migrates_legacy_db_and_rejects_bad_visibility(tmp_path) -> None:
    db_path = tmp_path / "sync.db"
    conn = sqlite3.connect(db_path)
    conn.execute(
        """
        CREATE TABLE record_live_comments (
          session_id TEXT NOT NULL,
          comment_id TEXT NOT NULL,
          take_index INTEGER NOT NULL,
          recording_ms INTEGER NOT NULL,
          pressed_wall_ms INTEGER NOT NULL,
          author TEXT NOT NULL,
          body TEXT NOT NULL,
          created_ns INTEGER NOT NULL,
          landed_ns INTEGER,
          PRIMARY KEY (session_id, comment_id)
        )
        """
    )
    conn.execute(
        """
        INSERT INTO record_live_comments (
          session_id, comment_id, take_index, recording_ms,
          pressed_wall_ms, author, body, created_ns, landed_ns
        ) VALUES ('s1', 'live-old', 0, 100, 100, 'p_a', 'legacy', 1, NULL)
        """
    )
    conn.commit()
    conn.close()

    store = RecordLiveCommentStore(db_path)
    try:
        cols = {str(r[1]) for r in store._conn.execute("PRAGMA table_info(record_live_comments)")}
        assert "visibility" in cols
        legacy = store.get("s1", "live-old")
        assert legacy is not None
        assert legacy["visibility"] is None

        created = store.upsert(
            session_id="s1",
            comment_id="live-new",
            take_index=0,
            recording_ms=200,
            pressed_wall_ms=200,
            author="p_host",
            body="only hosts",
            visibility="hosts",
        )
        assert created["visibility"] == "hosts"
        assert [r["comment_id"] for r in store.list_unlanded("s1")] == ["live-old", "live-new"]
        assert [r["visibility"] for r in store.list_for_session("s1")] == [None, "hosts"]

        with pytest.raises(RecordLiveCommentError, match="invalid comment visibility"):
            upsert_live_comment(
                store._conn,
                session_id="s1",
                comment_id="live-bad",
                take_index=0,
                recording_ms=300,
                pressed_wall_ms=300,
                author="p_host",
                body="bad",
                visibility=cast(Any, "secret"),
            )
    finally:
        store.close()


def test_cli_and_mcp_guests_see_notes_toggle_end_to_end(minimal_project, sample_wav) -> None:
    ws = _seed_ws(minimal_project, sample_wav)
    ShareService(ws).create_record_room()
    path = str(minimal_project)

    assert json.loads(record_state_tool(path))["guests_see_notes"] is False
    runner = CliRunner()
    on_res = runner.invoke(cli_app, ["record", "guests-see-notes", "--on", "--project", path])
    assert on_res.exit_code == 0, on_res.output
    assert json.loads(on_res.output)["guests_see_notes"] is True
    assert json.loads(record_state_tool(path))["guests_see_notes"] is True

    off_res = runner.invoke(cli_app, ["record", "guests-see-notes", "--off", "--project", path])
    assert off_res.exit_code == 0, off_res.output
    assert json.loads(off_res.output)["guests_see_notes"] is False

    mcp_on = json.loads(record_guests_see_notes_tool(path, True))
    assert mcp_on["guests_see_notes"] is True
    assert json.loads(record_state_tool(path))["guests_see_notes"] is True
    mcp_off = json.loads(record_guests_see_notes_tool(path, False))
    assert mcp_off["guests_see_notes"] is False


def test_guests_see_notes_tool_is_registered() -> None:
    from mcp.server import MCPServer

    mcp = MCPServer("t")
    record_tools.register(mcp)
    assert "record_guests_see_notes_tool" in {t.name for t in mcp._tool_manager.list_tools()}


def test_a_new_room_starts_with_the_setting_off() -> None:
    first = _set(empty_record_snapshot("room-one"), True)
    assert first.guests_see_notes is True
    assert empty_record_snapshot("room-two").guests_see_notes is False


@pytest.mark.parametrize("review", ["required", "off"])
@pytest.mark.parametrize("assistant", [True, False], ids=["assistant", "person"])
def test_only_a_persons_producer_link_shows_guests_the_notes(
    minimal_project, sample_wav, assistant: bool, review: str
) -> None:
    ws = _seed_ws(minimal_project, sample_wav)
    _review(ws.path, review)
    with acting_as(HOST_AGENT if assistant else HOST_PERSON):
        room = ShareService(ws).create_record_room()
    svc = RecordSessionService(ws.project, session_id=room["session_id"])

    with TestClient(create_app()).websocket_connect(
        f"/api/rec/{room['producer']['token']}/ws"
    ) as producer:
        _join(producer, name="Pat")
        _drain_until(producer, lambda m: m.get("type") == "Snapshot")
        producer.send_json(_record_command("SetGuestsSeeNotes", {"enabled": True}, seq=2))
        reply = _drain_until(
            producer,
            lambda m: m.get("type") == "Error" or m.get("command_type") == "SetGuestsSeeNotes",
        )
        assert reply.get("code") == ("forbidden" if assistant else None)
        assert svc.snapshot()["guests_see_notes"] is not assistant

        producer.send_json(_record_command("SetGuestsSeeNotes", {"enabled": False}, seq=3))
        _drain_until(producer, lambda m: m.get("command_type") == "SetGuestsSeeNotes")
        assert svc.snapshot()["guests_see_notes"] is False

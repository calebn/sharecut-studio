from __future__ import annotations

import copy
import json
import sqlite3
import time
from collections.abc import Callable, Mapping
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from podcast_mcp.gui.routes import review_share
from podcast_mcp.gui.routes.session import apply_ws_client_message
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import share_capabilities as caps
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.session_sync import SyncCommand
from podcast_mcp.services.session_sync.access import (
    GuestSeat,
    access_for_host_role,
    access_for_review_guest,
    guest_seat,
    strip_link_roles,
)
from podcast_mcp.services.session_sync.log import SyncStore
from podcast_mcp.services.session_sync.service import SessionSyncService

ROLES = ("viewer", "commenter", "editor")


def _seed(minimal_project: Path, sample_wav: Path) -> ProjectWorkspace:
    project = load_project(minimal_project)
    artifacts = Path(project.workspace_dir) / "artifacts"
    artifacts.mkdir(parents=True, exist_ok=True)
    (artifacts / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(project, minimal_project)
    return ProjectWorkspace.open(minimal_project)


def _links(workspace: ProjectWorkspace) -> dict[str, str]:
    version = ReviewService(workspace).publish(label="Roles")
    return {
        role: ShareService(workspace).create(
            review_version_id=version["id"], capabilities=caps.capabilities_for_role(role)
        )["token"]
        for role in ROLES
    }


def _clients_of(frame: Mapping[str, Any]) -> list[dict[str, Any]]:
    snapshot = frame.get("snapshot")
    inner = snapshot.get("clients") if isinstance(snapshot, Mapping) else None
    return list(frame.get("clients") or inner or [])


def _read_until(socket: Any, accept: Callable[[dict[str, Any]], bool], limit: int = 40):
    for _ in range(limit):
        frame = socket.receive_json()
        if frame.get("plane") == "session" and accept(frame):
            return frame
    raise AssertionError("expected session frame never arrived")


def _guest(clients: list[dict[str, Any]], suffix: str) -> dict[str, Any]:
    return next(c for c in clients if str(c["client_id"]).endswith(f"-{suffix}"))


def _rows(workspace: ProjectWorkspace) -> dict[str, dict[str, Any]]:
    clients = SessionSyncService(workspace.project).snapshot()["clients"]
    return {c["client_id"]: c for c in clients}


def _access(role: str | None) -> dict[str, Any]:
    return {"kind": "guest", **({"link_role": role} if role else {})}


def test_review_guest_access_carries_the_link_role_of_each_link() -> None:
    for role in ROLES:
        row = {"capabilities": caps.capabilities_for_role(role)}
        assert access_for_review_guest(row) == {"kind": "guest", "link_role": role}
    assert access_for_review_guest({"capabilities": ["play"]}) == {"kind": "guest"}
    assert access_for_review_guest({}) == {"kind": "guest"}


def test_host_transport_roles_map_to_host_or_agent_kinds() -> None:
    assert access_for_host_role("viewer") == {"kind": "host"}
    assert access_for_host_role("cli") == {"kind": "host"}
    assert access_for_host_role("agent") == {"kind": "agent"}


SEAT = {"base": "Guest", "n": 2}


def _roster_event() -> dict[str, Any]:
    row = {"client_id": "guest-s-a", "role": "viewer", "access": _access("editor"), "seat": SEAT}
    host = {"client_id": "host-1", "role": "viewer", "access": {"kind": "host"}, "seat": SEAT}
    return {
        "type": "Presence",
        "clients": [row, host],
        "snapshot": {"clients": [row, host]},
        "changes": {"access": _access("editor"), "label": "Guest"},
    }


@pytest.mark.parametrize("receiver", ["viewer", "commenter", None])
def test_link_roles_are_stripped_for_receivers_below_editor(receiver: str | None) -> None:
    event = _roster_event()
    out = strip_link_roles(event, receiver)
    for clients in (out["clients"], out["snapshot"]["clients"]):
        assert clients[0]["access"] == {"kind": "guest"}
        assert clients[1]["access"] == {"kind": "host"}
        assert clients[0]["seat"] == SEAT
    assert out["changes"]["access"] == {"kind": "guest"}
    assert event["clients"][0]["access"] == _access("editor")


def test_a_delta_stripped_for_a_viewer_keeps_its_other_changes() -> None:
    delta = {
        "type": "PresenceDelta",
        "author_client_id": "guest-s-a",
        "changes": {"access": _access("viewer"), "seat": SEAT, "label": "Guest"},
    }
    out = strip_link_roles(delta, "viewer")
    assert out["changes"] == {"access": {"kind": "guest"}, "seat": SEAT, "label": "Guest"}


def test_editor_receivers_keep_link_roles() -> None:
    event = _roster_event()
    assert strip_link_roles(event, "editor") == event


def test_stripping_composes_after_the_frozen_sanitiser() -> None:
    seat = GuestSeat("guest-s-v", "Guest", _access("viewer"))
    frame = review_share._guest_session_frame(
        {
            "type": "Presence",
            "clients": [
                {
                    "client_id": "host-1",
                    "role": "viewer",
                    "playhead_sec": 12.5,
                    "access": {"kind": "host"},
                    "meta": {"selection": {"kind": "clip"}, "display_name": "Host"},
                },
                {"client_id": "guest-s-a", "role": "viewer", "access": _access("editor")},
            ],
        },
        seat=seat,
        frozen=True,
    )
    host, guest = frame["clients"]
    assert host["playhead_sec"] is None and "selection" not in host["meta"]
    assert host["access"] == {"kind": "host"}
    assert guest["access"] == {"kind": "guest"}
    assert frame["client_id"] == "guest-s-v" and frame["plane"] == "session"


def test_store_stamps_access_once_and_seats_on_every_touch(tmp_path: Path) -> None:
    store = SyncStore(tmp_path / "sync.db")
    try:
        store.touch_client("c1", role="viewer", access=_access("editor"))
        first = store.list_clients()[0]
        store.touch_client("c1", role="viewer", access=_access("viewer"))
        store.touch_client("c1", role="viewer")
        again = store.list_clients()[0]
        assert first["access"] == _access("editor")
        assert again["access"] == _access("editor")
        assert again["seat"] == first["seat"] == {"base": "c1", "n": 1}
        assert again["last_seen_ns"] >= first["last_seen_ns"]
        store.touch_client("c2", role="viewer")
        assert {c["client_id"]: c["access"] for c in store.list_clients()}["c2"] is None
    finally:
        store.close()


def test_store_drops_malformed_stored_access(tmp_path: Path) -> None:
    store = SyncStore(tmp_path / "sync.db")
    try:
        store.touch_client("c1", role="viewer", access={"kind": "root", "link_role": "owner"})
        store.touch_client("c2", role="viewer", access={"kind": "guest", "link_role": "owner"})
        by_id = {c["client_id"]: c["access"] for c in store.list_clients()}
        assert by_id == {"c1": None, "c2": {"kind": "guest"}}
    finally:
        store.close()


@pytest.mark.parametrize("create", [True, False])
def test_a_clients_table_without_the_columns_migrates(tmp_path: Path, create: bool) -> None:
    db_path = tmp_path / "legacy.db"
    seen_ns = time.time_ns()
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            "CREATE TABLE clients (client_id TEXT PRIMARY KEY, role TEXT NOT NULL, label TEXT, "
            "acked_server_seq INTEGER NOT NULL DEFAULT 0, last_seen_ns INTEGER NOT NULL, "
            "playhead_sec REAL, meta TEXT)"
        )
        conn.execute(
            "INSERT INTO clients VALUES ('old', 'viewer', 'Old', 0, ?, NULL, NULL)",
            (seen_ns,),
        )
        conn.commit()
    store = SyncStore(db_path, create=create)
    try:
        cols = {r[1] for r in store._conn.execute("PRAGMA table_info(clients)").fetchall()}
        assert {"access", "seat_base", "seat"} <= cols
        old = store.list_clients(max_age_ns=30_000_000_000)[0]
        assert old["access"] is None
        assert old["seat"] is None
        store.touch_client("old", role="viewer", access=_access("viewer"))
        stamped = store.list_clients(max_age_ns=30_000_000_000)[0]
        assert stamped["access"] == _access("viewer")
        assert stamped["seat"] == {"base": "Old", "n": 1}
    finally:
        store.close()


def test_host_cli_and_agent_clients_are_stamped_by_transport_role(
    minimal_project: Path,
) -> None:
    svc = SessionSyncService(load_project(minimal_project))
    for client_id, role in (("web-1", "viewer"), ("cli-1", "cli"), ("agent-1", "agent")):
        svc.submit(
            SyncCommand(
                type="PresenceHeartbeat",
                payload={"label": client_id, "playhead_sec": None, "meta": None},
                client_id=client_id,
                role=role,  # type: ignore[arg-type]
                client_seq=1,
            )
        )
    svc.submit(
        SyncCommand(
            type="SetPlayhead",
            payload={"playhead_sec": 1.0},
            client_id="agent-2",
            role="agent",
            client_seq=1,
        )
    )
    by_id = {c["client_id"]: c for c in svc.snapshot()["clients"]}
    assert by_id["web-1"]["access"] == {"kind": "host"}
    assert by_id["cli-1"]["access"] == {"kind": "host"}
    assert by_id["agent-1"]["access"] == {"kind": "agent"}
    assert by_id["agent-2"]["access"] == {"kind": "agent"}
    assert all(c["seat"]["n"] == 1 for c in by_id.values())


def test_a_guest_prefixed_client_without_a_seat_is_a_guest_without_a_role(
    minimal_project: Path,
) -> None:
    svc = SessionSyncService(load_project(minimal_project))
    svc.submit(
        SyncCommand(
            type="PresenceHeartbeat",
            payload={"label": "Guest", "meta": None},
            client_id="guest-abc-tab",
            role="viewer",
            client_seq=1,
        )
    )
    row = next(c for c in svc.snapshot()["clients"] if c["client_id"] == "guest-abc-tab")
    assert row["access"] == {"kind": "guest"}


def test_a_client_sent_access_or_seat_is_ignored_by_the_ws_message_path(
    minimal_project: Path,
) -> None:
    svc = SessionSyncService(load_project(minimal_project))
    seat = guest_seat({"capabilities": caps.capabilities_for_role("viewer")}, "guest-s-tab", "G")
    apply_ws_client_message(
        svc,
        {"type": "Presence", "client_seq": 1},
        client_id=seat.client_id,
        role="viewer",
        label=seat.label,
        access=seat.access,
        seq=1,
    )
    forged = {
        "type": "Presence",
        "client_seq": 2,
        "access": _access("editor"),
        "seat": {"base": "Admin", "n": 9},
        "meta": {
            "access": _access("editor"),
            "seat": {"base": "Admin", "n": 9},
            "display_name": "G",
        },
    }
    apply_ws_client_message(
        svc,
        forged,
        client_id=seat.client_id,
        role="viewer",
        label=seat.label,
        access=seat.access,
        seq=2,
    )
    row = next(c for c in svc.snapshot()["clients"] if c["client_id"] == seat.client_id)
    assert row["access"] == _access("viewer")
    assert row["seat"] == {"base": "G", "n": 1}
    assert "access" not in (row["meta"] or {}) and "seat" not in (row["meta"] or {})


@pytest.mark.parametrize("role", ROLES)
def test_guest_join_and_presence_frames_stamp_the_link_role(
    minimal_project: Path, sample_wav: Path, role: str
) -> None:
    ws = _seed(minimal_project, sample_wav)
    token = _links(ws)[role]
    with TestClient(create_app()).websocket_connect(
        f"/api/review/{token}/daw/ws?client_id=tab-a"
    ) as sock:
        hello = _read_until(sock, lambda f: f["type"] == "Snapshot")
        (own,) = [c for c in _clients_of(hello) if c["client_id"].endswith("-tab-a")]
        assert own["access"] == (_access("editor") if role == "editor" else _access(None))
        (row,) = [r for r in _rows(ws).values() if r["client_id"].endswith("-tab-a")]
        assert row["access"] == _access(role)
        seat = row["seat"]
        SessionSyncService(ws.project).store.remove_client(row["client_id"])
        for seq in range(2, 40):
            sock.send_json({"type": "Presence", "client_seq": seq, "playhead_sec": 1.0})
            sock.send_json({"type": "RosterRequest"})
            _read_until(sock, lambda f: f["type"] == "Presence")
            back = [r for r in _rows(ws).values() if r["client_id"].endswith("-tab-a")]
            if back:
                break
        (again,) = back
        assert again["access"] == _access(role)
        assert again["seat"] == seat


def test_a_forged_access_frame_over_the_guest_socket_does_not_change_the_stamp(
    minimal_project: Path, sample_wav: Path
) -> None:
    ws = _seed(minimal_project, sample_wav)
    token = _links(ws)["viewer"]
    with TestClient(create_app()).websocket_connect(
        f"/api/review/{token}/daw/ws?client_id=tab-a"
    ) as sock:
        _read_until(sock, lambda f: f["type"] == "Snapshot")
        sock.send_json(
            {
                "type": "Presence",
                "client_seq": 2,
                "access": _access("editor"),
                "seat": {"base": "Admin", "n": 9},
                "meta": {"access": {"kind": "host"}, "seat": {"base": "Admin", "n": 9}},
            }
        )
        sock.send_json({"type": "RosterRequest"})
        _read_until(sock, lambda f: f["type"] == "Presence")
        (row,) = [r for r in _rows(ws).values() if r["client_id"].endswith("-tab-a")]
        assert row["access"] == _access("viewer")
        assert row["seat"]["n"] == 1


def test_only_editor_receivers_see_link_roles_on_hello_roster_reply_and_delta(
    minimal_project: Path, sample_wav: Path
) -> None:
    ws = _seed(minimal_project, sample_wav)
    links = _links(ws)
    client = TestClient(create_app())
    sockets: dict[str, Any] = {}
    with client.websocket_connect(
        f"/api/review/{links['editor']}/daw/ws?client_id=tab-e"
    ) as editor:
        sockets["editor"] = editor
        _read_until(editor, lambda f: f["type"] == "Snapshot")
        with (
            client.websocket_connect(
                f"/api/review/{links['viewer']}/daw/ws?client_id=tab-v"
            ) as viewer,
            client.websocket_connect(
                f"/api/review/{links['commenter']}/daw/ws?client_id=tab-c"
            ) as commenter,
        ):
            seen = _read_until(
                editor,
                lambda f: {"tab-v", "tab-c"} <= {c["client_id"][-5:] for c in _clients_of(f)},
            )
            assert _guest(_clients_of(seen), "tab-v")["access"] == _access("viewer")
            assert _guest(_clients_of(seen), "tab-c")["access"] == _access("commenter")

            for name, sock in (("viewer", viewer), ("commenter", commenter)):
                hello = _read_until(sock, lambda f: f["type"] == "Snapshot")
                assert all("link_role" not in c["access"] for c in _clients_of(hello)), name
                sock.send_json({"type": "RosterRequest"})
                reply = _read_until(
                    sock, lambda f: f["type"] == "Presence" and len(_clients_of(f)) == 3
                )
                guests = _clients_of(reply)
                assert all(c["access"] == {"kind": "guest"} for c in guests), name
            editor.send_json({"type": "RosterRequest"})
            mine = _read_until(
                editor, lambda f: f["type"] == "Presence" and len(_clients_of(f)) == 3
            )
            roles = {c["client_id"][-5:]: c["access"].get("link_role") for c in _clients_of(mine)}
            assert roles == {"tab-e": "editor", "tab-v": "viewer", "tab-c": "commenter"}

            viewer.send_json({"type": "Presence", "client_seq": 3, "playhead_sec": 2.0})
            delta = _read_until(
                commenter,
                lambda f: f["type"] == "PresenceDelta" and f["author_client_id"].endswith("tab-v"),
            )
            assert "link_role" not in (delta["changes"].get("access") or {})
            stamped = {r["client_id"][-5:]: r["access"] for r in _rows(ws).values()}
            assert stamped == {
                "tab-e": _access("editor"),
                "tab-v": _access("viewer"),
                "tab-c": _access("commenter"),
            }


def test_revoking_the_link_closes_the_socket_and_drops_the_client(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("podcast_mcp.gui.routes.guest_ws_common.GUEST_SHARE_RECHECK_S", 0.05)
    ws = _seed(minimal_project, sample_wav)
    token = _links(ws)["viewer"]
    client = TestClient(create_app())
    with client.websocket_connect(f"/api/review/{token}/daw/ws?client_id=tab-v") as sock:
        _read_until(sock, lambda f: f["type"] == "Snapshot")
        assert any(r["access"] == _access("viewer") for r in _rows(ws).values())
        ShareService(ws).revoke(token)
        with pytest.raises(WebSocketDisconnect) as closed:
            for _ in range(60):
                sock.receive_json()
        assert closed.value.code == 4403
    assert not [r for r in _rows(ws).values() if r["client_id"].startswith("guest-")]


def test_the_host_roster_for_agents_carries_access_and_the_guest_tool_strips_it(
    minimal_project: Path, sample_wav: Path
) -> None:
    from podcast_mcp.services.collaboration import SessionControlService
    from podcast_mcp.services.remote_mcp import tools as rt
    from podcast_mcp.services.remote_mcp.context import (
        clear_remote_mcp_context,
        resolve_remote_mcp_context,
        set_remote_mcp_context,
    )

    ws = _seed(minimal_project, sample_wav)
    version = ReviewService(ws).publish(label="Roles")
    svc = SessionSyncService(ws.project)
    seat = guest_seat({"capabilities": caps.capabilities_for_role("editor")}, "guest-s-e", "G")
    svc.submit(
        SyncCommand(
            type="PresenceHeartbeat",
            payload={"label": "G", "meta": None},
            client_id=seat.client_id,
            role="viewer",
            client_seq=1,
            access=seat.access,
        )
    )
    host_rows = SessionControlService(ws).presence()
    assert host_rows[0]["access"] == _access("editor") and host_rows[0]["seat"]["n"] == 1
    for role in ("viewer", "editor"):
        token = ShareService(ws).create(
            review_version_id=version["id"],
            capabilities=[*caps.capabilities_for_role(role), "mcp"],
        )["token"]
        set_remote_mcp_context(resolve_remote_mcp_context(token))
        try:
            roster = rt.guest_get_session_presence()["clients"]
        finally:
            clear_remote_mcp_context()
        seen = next(c for c in roster if c["client_id"] == seat.client_id)["access"]
        assert seen == (_access("editor") if role == "editor" else {"kind": "guest"})


def test_link_roles_are_stripped_from_a_roster_row_list_under_any_key() -> None:
    event = {"type": "Presence", "rows": [{"client_id": "g", "access": _access("editor")}]}
    out = strip_link_roles(event, "viewer")
    assert out["rows"][0]["access"] == {"kind": "guest"}


def test_link_roles_are_stripped_from_a_deeply_nested_access() -> None:
    event = {"x": {"y": [{"access": _access("commenter"), "keep": 1}], "z": (1, 2)}}
    before = copy.deepcopy(event)
    out = strip_link_roles(event, "commenter")
    assert out["x"]["y"][0] == {"access": {"kind": "guest"}, "keep": 1}
    assert out["x"]["z"] == (1, 2)
    assert event == before


def test_a_pathologically_deep_event_fails_closed_without_recursing_forever() -> None:
    event: dict[str, Any] = {"access": _access("editor")}
    for _ in range(5000):
        event = {"next": event}
    out = strip_link_roles(event, "viewer")
    depth = 0
    node: Any = out
    while isinstance(node, dict) and "next" in node:
        node = node["next"]
        depth += 1
    assert node is None
    assert depth < 5000


def test_stripping_never_mutates_the_input_and_shares_untouched_branches() -> None:
    event = _roster_event()
    before = copy.deepcopy(event)
    out = strip_link_roles(event, "viewer")
    assert event == before
    assert out is not event
    untouched = {"a": [1, 2]}
    assert strip_link_roles({"k": untouched}, "viewer")["k"] is untouched


def test_an_editor_receives_the_event_unchanged() -> None:
    event = {"x": {"y": [{"access": _access("editor")}]}}
    assert strip_link_roles(event, "editor") is event


def test_a_malformed_stored_access_is_replaced_by_the_next_explicit_stamp(
    tmp_path: Path,
) -> None:
    store = SyncStore(tmp_path / "sync.db")
    try:
        store.touch_client("c1", role="viewer")
        store._conn.execute("UPDATE clients SET access = 'not json' WHERE client_id = 'c1'")
        store.touch_client("c1", role="viewer", access=_access("viewer"))
        assert store.list_clients()[0]["access"] is None
        store.touch_client("c1", role="viewer", access=_access("editor"), access_explicit=True)
        assert store.list_clients()[0]["access"] == _access("editor")
    finally:
        store.close()


def test_an_inferred_stamp_never_overwrites_an_explicit_one(tmp_path: Path) -> None:
    store = SyncStore(tmp_path / "sync.db")
    try:
        store.touch_client("g", role="viewer", access=_access("viewer"), access_explicit=True)
        store.touch_client("g", role="viewer", access=_access(None))
        store.touch_client("g", role="viewer")
        assert store.list_clients()[0]["access"] == _access("viewer")
        store.touch_client("g", role="viewer", access=_access("editor"), access_explicit=True)
        assert store.list_clients()[0]["access"] == _access("editor")
    finally:
        store.close()


def test_the_viewer_default_client_is_host_plane_and_stamps_host(minimal_project: Path) -> None:
    svc = SessionSyncService(load_project(minimal_project))
    svc.submit(
        SyncCommand(
            type="PresenceHeartbeat",
            payload={"label": "Viewer", "meta": None},
            client_id="viewer-default",
            role="viewer",
            client_seq=1,
        )
    )
    row = next(c for c in svc.snapshot()["clients"] if c["client_id"] == "viewer-default")
    assert row["access"] == {"kind": "host"}


def test_a_hub_pumped_presence_delta_reaches_a_commenter_without_the_link_role(
    minimal_project: Path, sample_wav: Path
) -> None:
    ws = _seed(minimal_project, sample_wav)
    links = _links(ws)
    client = TestClient(create_app())
    with (
        client.websocket_connect(f"/api/review/{links['editor']}/daw/ws?client_id=tab-e") as editor,
        client.websocket_connect(
            f"/api/review/{links['commenter']}/daw/ws?client_id=tab-c"
        ) as commenter,
    ):
        _read_until(editor, lambda f: f["type"] == "Snapshot")
        _read_until(commenter, lambda f: f["type"] == "Snapshot")
        # A delta needs both seats in the last fanned-out roster. Until then a playhead change
        # can coalesce with the join and arrive as a full ``Presence``. The hello Snapshot
        # does not prove it, so wait for the hub's own frame.
        _read_until(
            commenter,
            lambda f: (
                f["type"] == "Presence"
                and {c["client_id"].rsplit("-", 1)[-1] for c in _clients_of(f)} == {"c", "e"}
            ),
        )
        editor.send_json({"type": "Presence", "client_seq": 3, "playhead_sec": 2.0})
        seen = _read_until(
            commenter,
            lambda f: f["type"] == "PresenceDelta" and f["author_client_id"].endswith("tab-e"),
        )
        assert seen["changes"]["playhead_sec"] == 2.0
        assert "link_role" not in json.dumps(seen)

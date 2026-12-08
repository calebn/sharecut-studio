from __future__ import annotations

import json
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from podcast_mcp.gui.routes.session import apply_ws_client_message
from podcast_mcp.models import load_project
from podcast_mcp.services.collaboration import SessionControlService
from podcast_mcp.services.session_sync import SyncCommand
from podcast_mcp.services.session_sync import log as sync_log
from podcast_mcp.services.session_sync.log import SyncStore
from podcast_mcp.services.session_sync.presence_delta import row_changes
from podcast_mcp.services.session_sync.seats import seat_base, spoken_name
from podcast_mcp.services.session_sync.service import SessionSyncService

NS = 1_000_000_000
FIXTURE = Path(__file__).parent / "fixtures" / "person_names.json"


class Clock:
    def __init__(self) -> None:
        self.now = 1_000_000 * NS

    def advance(self, seconds: float) -> None:
        self.now += int(seconds * NS)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> Clock:
    fake = Clock()
    monkeypatch.setattr(
        sync_log,
        "time",
        SimpleNamespace(time_ns=lambda: fake.now, monotonic=time.monotonic),
    )
    return fake


@pytest.fixture
def store(tmp_path: Path, clock: Clock) -> Iterator[SyncStore]:
    opened = SyncStore(tmp_path / "sync.db")
    try:
        yield opened
    finally:
        opened.close()


def _seats(store: SyncStore) -> dict[str, tuple[str, int]]:
    return {
        c["client_id"]: (c["seat"]["base"], c["seat"]["n"])
        for c in store.list_clients()
        if c["seat"] is not None
    }


def _join(store: SyncStore, client_id: str, label: str = "Guest", **kw: Any) -> None:
    store.touch_client(client_id, role="viewer", label=label, **kw)


def test_seat_base_prefers_display_name_then_label_then_the_client_id() -> None:
    assert seat_base("Guest", {"display_name": " Rosa "}, "c1") == "Rosa"
    assert seat_base(" Guest ", {"display_name": "  "}, "c1") == "Guest"
    assert seat_base(None, None, "c1") == "c1"
    assert seat_base("", {}, "c1") == "c1"


def test_spoken_name_drops_the_number_one_only() -> None:
    assert spoken_name("Guest", 1) == "Guest"
    assert spoken_name("Guest", 3) == "Guest 3"


def test_the_shared_fixture_matches_the_server_naming_rules() -> None:
    data = json.loads(FIXTURE.read_text())
    for case in data["bases"]:
        meta = {"display_name": case["display_name"]}
        assert seat_base(case["label"], meta, case["client_id"]) == case["base"]
    for roster in data["rosters"]:
        for client in roster["clients"]:
            assert (
                spoken_name(client["base"], client["n"]) == roster["srNames"][client["client_id"]]
            )


def test_lowest_free_number_per_base_counts_bases_separately(store: SyncStore) -> None:
    for cid in ("a", "b", "c"):
        _join(store, cid)
    _join(store, "d", "Rosa")
    assert _seats(store) == {
        "a": ("Guest", 1),
        "b": ("Guest", 2),
        "c": ("Guest", 3),
        "d": ("Rosa", 1),
    }


def test_a_number_is_held_while_its_holder_is_present(store: SyncStore, clock: Clock) -> None:
    for cid in ("a", "b", "c"):
        _join(store, cid)
    store.remove_client("a")
    clock.advance(70)
    for cid in ("b", "c"):
        _join(store, cid)
    _join(store, "d")
    assert _seats(store) == {"b": ("Guest", 2), "c": ("Guest", 3), "d": ("Guest", 1)}
    for _ in range(3):
        clock.advance(5)
        for cid in ("b", "c", "d"):
            _join(store, cid)
    assert _seats(store) == {"b": ("Guest", 2), "c": ("Guest", 3), "d": ("Guest", 1)}


def test_a_reload_with_the_same_client_id_gets_its_number_back(
    store: SyncStore, clock: Clock
) -> None:
    for cid in ("a", "b", "c"):
        _join(store, cid)
    store.remove_client("b")
    _join(store, "newcomer")
    assert _seats(store)["newcomer"] == ("Guest", 4)
    store.remove_client("c")
    clock.advance(2)
    _join(store, "c")
    assert _seats(store)["c"] == ("Guest", 3)
    clock.advance(300)
    store.remove_client("a")
    clock.advance(300)
    _join(store, "a")
    assert _seats(store)["a"] == ("Guest", 1)


def test_a_newcomer_skips_a_number_in_its_reconnect_grace(store: SyncStore, clock: Clock) -> None:
    for cid in ("a", "b", "c"):
        _join(store, cid)
    store.remove_client("b")
    clock.advance(10)
    _join(store, "n1")
    assert _seats(store)["n1"] == ("Guest", 4)
    clock.advance(61)
    for cid in ("a", "c", "n1"):
        _join(store, cid)
    _join(store, "n2")
    assert _seats(store)["n2"] == ("Guest", 2)


def test_a_reconnect_after_the_reclaim_window_is_a_newcomer(store: SyncStore, clock: Clock) -> None:
    _join(store, "a")
    _join(store, "b")
    store.remove_client("a")
    clock.advance(590)
    _join(store, "b")
    clock.advance(11)
    _join(store, "z")
    _join(store, "a")
    assert _seats(store)["z"] == ("Guest", 1)
    assert _seats(store)["a"] == ("Guest", 3)


def test_a_pruned_stale_row_does_not_reserve_its_number_past_the_window(
    store: SyncStore, clock: Clock
) -> None:
    _join(store, "a")
    _join(store, "b")
    clock.advance(650)
    _join(store, "c")
    assert _seats(store) == {"c": ("Guest", 1)}


def test_removing_a_client_releases_and_deletes_in_one_transaction(
    store: SyncStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _join(store, "a")
    entered: list[bool] = []
    original = store.write_transaction

    def spy() -> Any:
        entered.append(True)
        return original()

    monkeypatch.setattr(store, "write_transaction", spy)
    assert store.remove_client("a")
    assert entered == [True]
    assert "a" not in _seats(store)


def test_a_sleeper_frees_its_number_and_is_reseated_when_it_was_taken(
    store: SyncStore, clock: Clock
) -> None:
    _join(store, "a")
    _join(store, "b")
    clock.advance(40)
    _join(store, "b")
    _join(store, "c")
    assert _seats(store)["c"] == ("Guest", 1)
    _join(store, "a")
    assert _seats(store) == {"a": ("Guest", 3), "b": ("Guest", 2), "c": ("Guest", 1)}


def test_a_sleeper_keeps_its_number_when_nobody_took_it(store: SyncStore, clock: Clock) -> None:
    _join(store, "a")
    _join(store, "b")
    clock.advance(40)
    _join(store, "a")
    assert _seats(store)["a"] == ("Guest", 1)


def test_a_rename_reseats_under_the_new_base(store: SyncStore) -> None:
    _join(store, "a")
    _join(store, "b")
    store.touch_client("b", role="viewer", label="Guest", meta={"display_name": "Rosa"})
    assert _seats(store)["b"] == ("Rosa", 1)
    store.touch_client("b", role="viewer", label="Guest", meta={"display_name": None})
    assert _seats(store)["b"] == ("Guest", 2)


def test_two_connections_on_one_database_never_hand_out_the_same_seat(
    tmp_path: Path, clock: Clock
) -> None:
    first = SyncStore(tmp_path / "sync.db")
    second = SyncStore(tmp_path / "sync.db")
    try:
        for i in range(6):
            (first if i % 2 == 0 else second).touch_client(f"c{i}", role="viewer", label="Guest")
        numbers = sorted(n for _, n in _seats(first).values())
        assert numbers == [1, 2, 3, 4, 5, 6]
        assert _seats(first) == _seats(second)
    finally:
        first.close()
        second.close()


@pytest.mark.parametrize("create", [True, False])
def test_a_legacy_clients_table_migrates_and_is_seated_on_first_touch(
    tmp_path: Path, clock: Clock, create: bool
) -> None:
    db_path = tmp_path / "legacy.db"
    with closing(sqlite3.connect(db_path)) as conn:
        conn.execute(
            "CREATE TABLE clients (client_id TEXT PRIMARY KEY, role TEXT NOT NULL, label TEXT, "
            "acked_server_seq INTEGER NOT NULL DEFAULT 0, last_seen_ns INTEGER NOT NULL, "
            "playhead_sec REAL, meta TEXT)"
        )
        conn.execute(
            "INSERT INTO clients VALUES ('old', 'viewer', 'Old', 0, ?, NULL, NULL)",
            (clock.now,),
        )
        conn.commit()
    store = SyncStore(db_path, create=create)
    try:
        cols = {r[1] for r in store._conn.execute("PRAGMA table_info(clients)").fetchall()}
        assert {"seat_base", "seat"} <= cols
        tables = {r[0] for r in store._conn.execute("SELECT name FROM sqlite_master").fetchall()}
        assert "released_seats" in tables
        assert store.list_clients()[0]["seat"] is None
        store.touch_client("old", role="viewer")
        assert _seats(store) == {"old": ("Old", 1)}
        store.remove_client("old")
    finally:
        store.close()


def test_a_forged_seat_or_joined_ns_from_the_client_is_ignored(
    minimal_project: Path,
) -> None:
    svc = SessionSyncService(load_project(minimal_project))
    apply_ws_client_message(
        svc,
        {"type": "Presence", "client_seq": 1},
        client_id="guest-s-tab",
        role="viewer",
        label="G",
        access=None,
        seq=1,
    )
    forged = {
        "type": "Presence",
        "client_seq": 2,
        "seat": {"base": "Admin", "n": 9},
        "joined_ns": 1,
        "meta": {"seat": {"base": "Admin", "n": 9}, "display_name": "G"},
    }
    apply_ws_client_message(
        svc,
        forged,
        client_id="guest-s-tab",
        role="viewer",
        label="G",
        access=None,
        seq=2,
    )
    row = next(c for c in svc.snapshot()["clients"] if c["client_id"] == "guest-s-tab")
    assert row["seat"] == {"base": "G", "n": 1}
    assert "joined_ns" not in row


def test_a_seat_change_travels_in_the_presence_delta() -> None:
    prev = {"client_id": "c", "last_seen_ns": 1, "seat": {"base": "Guest", "n": 1}}
    curr = {"client_id": "c", "last_seen_ns": 2, "seat": {"base": "Guest", "n": 2}}
    assert row_changes(prev, curr)["seat"] == {"base": "Guest", "n": 2}
    assert "seat" not in row_changes(prev, {**prev, "last_seen_ns": 3})


def test_the_mcp_presence_row_names_people_like_the_screens_do(
    minimal_project: Path,
) -> None:
    from podcast_mcp.services.app import ProjectWorkspace

    svc = SessionSyncService(load_project(minimal_project))
    for cid in ("guest-s-a", "guest-s-b"):
        svc.submit(
            SyncCommand(
                type="PresenceHeartbeat",
                payload={"label": "Guest", "meta": None},
                client_id=cid,
                role="viewer",
                client_seq=1,
            )
        )
    rows = SessionControlService(ProjectWorkspace.open(minimal_project)).presence()
    by_id = {r["client_id"]: r for r in rows}
    assert by_id["guest-s-a"]["seat"] == {"base": "Guest", "n": 1}
    assert by_id["guest-s-a"]["spoken_name"] == "Guest"
    assert by_id["guest-s-b"]["seat"] == {"base": "Guest", "n": 2}
    assert by_id["guest-s-b"]["spoken_name"] == "Guest 2"
    assert all("joined_ns" not in r for r in rows)

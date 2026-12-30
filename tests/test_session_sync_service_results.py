from __future__ import annotations

import ast
import typing
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

import test_service_result_types as guard
from podcast_mcp.models import load_project
from podcast_mcp.services import session_sync as session_sync_facade
from podcast_mcp.services.app.workspace import ProjectWorkspace
from podcast_mcp.services.collaboration.session_control import SessionControlService
from podcast_mcp.services.session_sync import (
    AgentPlaySubmission,
    CommandAudit,
    JournalCommandRow,
    PresenceRosterEvent,
    SessionApiSnapshot,
    SessionAppliedEvent,
    SessionMeta,
    SessionSyncService,
    SubmitAckResult,
    SubmitAppliedResult,
    SubmitPresenceResult,
    SubmitResult,
    SyncCommand,
    SyncStore,
    TransportRole,
    WireSessionEvent,
    publish_agent_play,
    publish_viewer_snapshot,
    read_session_state,
    session_meta,
    wire_session_event,
    write_command_audit,
)
from podcast_mcp.services.session_sync import log as log_mod
from podcast_mcp.services.session_sync import results as results_mod
from podcast_mcp.services.session_sync import service as service_mod
from podcast_mcp.services.session_sync import viewer as viewer_mod
from sync_helpers import _foreign_session_write


def _strict_validate(tp: Any, value: Any) -> Any:
    if hasattr(tp, "__required_keys__"):
        keys = set(value)
        assert tp.__required_keys__ <= keys <= (tp.__required_keys__ | tp.__optional_keys__)
    return TypeAdapter(tp).validate_python(value, strict=True, extra="forbid")


def test_public_service_result_types_exported_from_session_sync_facade() -> None:
    exported = (
        ("JournalCommandRow", JournalCommandRow),
        ("SessionApiSnapshot", SessionApiSnapshot),
        ("SessionAppliedEvent", SessionAppliedEvent),
        ("SessionMeta", SessionMeta),
        ("SubmitAckResult", SubmitAckResult),
        ("SubmitAppliedResult", SubmitAppliedResult),
        ("SubmitPresenceResult", SubmitPresenceResult),
        ("WireSessionEvent", WireSessionEvent),
    )
    for name, cls in exported:
        assert getattr(session_sync_facade, name) is cls
        assert getattr(results_mod, name) is cls

    assert session_sync_facade.SubmitResult == SubmitResult
    assert results_mod.SubmitResult == SubmitResult
    assert session_sync_facade.TransportRole == TransportRole
    assert results_mod.TransportRole == TransportRole
    assert session_sync_facade._MODULE_BY_NAME["TransportRole"] == "results"


def test_service_typeddict_required_and_optional_keys() -> None:
    assert JournalCommandRow.__required_keys__ == frozenset(
        {
            "server_seq",
            "command_id",
            "client_id",
            "client_seq",
            "role",
            "type",
            "payload",
            "causation_id",
            "ts_ns",
        }
    )
    assert JournalCommandRow.__optional_keys__ == frozenset({"audit"})

    assert SessionMeta.__required_keys__ == frozenset(
        {"path", "mtime_ns", "size", "exists", "server_seq"}
    )
    assert SessionMeta.__optional_keys__ == frozenset()

    assert SessionAppliedEvent.__required_keys__ == frozenset(
        {"type", "command", "snapshot", "server_seq", "author_client_id", "roster_version"}
    )
    assert SessionAppliedEvent.__optional_keys__ == frozenset()

    assert WireSessionEvent.__required_keys__ == frozenset(
        {
            "type",
            "command",
            "snapshot",
            "server_seq",
            "author_client_id",
            "roster_version",
            "prev_seq",
        }
    )
    assert WireSessionEvent.__optional_keys__ == frozenset()

    assert SubmitAckResult.__required_keys__ == frozenset(
        {"ok", "type", "server_seq", "snapshot", "command"}
    )
    assert SubmitAckResult.__optional_keys__ == frozenset()

    assert SubmitPresenceResult.__required_keys__ == frozenset(
        {"ok", "type", "clients", "server_seq", "server_time_ns", "snapshot", "command"}
    )
    assert SubmitPresenceResult.__optional_keys__ == frozenset()

    assert SubmitAppliedResult.__required_keys__ == (SessionAppliedEvent.__required_keys__ | {"ok"})
    assert SubmitAppliedResult.__optional_keys__ == frozenset({"idempotent"})


def test_all_session_sync_and_session_control_modules_have_no_bare_dict_returns() -> None:
    session_sync_dir = Path(results_mod.__file__).resolve().parent
    session_control_path = session_sync_dir.parent / "collaboration" / "session_control.py"
    targets = [*sorted(session_sync_dir.glob("*.py")), session_control_path]
    bare_dicts: list[str] = []
    for path in targets:
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and guard._is_dict(
                node.returns
            ):
                bare_dicts.append(f"{path.name}:{node.lineno}:{node.name}")
    assert bare_dicts == []


def test_session_sync_service_viewer_and_session_control_runtime_type_hints() -> None:
    assert typing.get_type_hints(SyncStore._get_snapshot_unlocked)["return"] == (
        Mapping[str, Any] | None
    )
    assert typing.get_type_hints(SyncStore.get_snapshot)["return"] == Mapping[str, Any] | None
    assert typing.get_type_hints(SyncStore.mutate_snapshot)["return"] == Mapping[str, Any] | None
    assert typing.get_type_hints(SyncStore._find_by_client_seq_unlocked)["return"] == (
        JournalCommandRow | None
    )
    assert typing.get_type_hints(SyncStore.find_by_client_seq)["return"] == (
        JournalCommandRow | None
    )
    assert typing.get_type_hints(SyncStore.find_by_command_id)["return"] == (
        JournalCommandRow | None
    )
    assert typing.get_type_hints(SyncStore._find_by_command_id_unlocked)["return"] == (
        JournalCommandRow | None
    )
    assert typing.get_type_hints(SyncStore.command_at)["return"] == JournalCommandRow | None
    assert typing.get_type_hints(log_mod.cross_process_command)["return"] == (
        JournalCommandRow | None
    )
    assert typing.get_type_hints(SyncStore.append_command)["return"] is JournalCommandRow
    assert typing.get_type_hints(SyncStore._append_command_unlocked)["return"] is JournalCommandRow
    assert typing.get_type_hints(SyncStore._row_to_cmd)["return"] is JournalCommandRow
    assert typing.get_type_hints(SyncStore._merge_client_meta)["return"] == Mapping[str, Any]
    assert (
        typing.get_type_hints(SyncStore.append_and_apply)["return"]
        == (tuple[JournalCommandRow, Mapping[str, Any], bool])
    )
    assert typing.get_type_hints(SyncStore.commands_after)["return"] == list[JournalCommandRow]

    assert typing.get_type_hints(service_mod._missing_session_meta)["return"] is SessionMeta
    assert typing.get_type_hints(service_mod._read_session_meta)["return"] is SessionMeta
    assert typing.get_type_hints(service_mod.session_meta_at)["return"] is SessionMeta
    assert typing.get_type_hints(service_mod.session_meta)["return"] is SessionMeta
    assert typing.get_type_hints(SessionSyncService.meta)["return"] is SessionMeta
    assert typing.get_type_hints(service_mod._applied_session_snapshot)["return"] == (
        Mapping[str, Any] | None
    )
    assert typing.get_type_hints(service_mod._applied_event)["return"] is SessionAppliedEvent
    assert typing.get_type_hints(wire_session_event)["return"] is WireSessionEvent
    assert typing.get_type_hints(SessionSyncService.publish_cross_process_head)["return"] == (
        WireSessionEvent | None
    )
    assert typing.get_type_hints(SessionSyncService.snapshot)["return"] is SessionApiSnapshot
    assert typing.get_type_hints(SessionSyncService.state_or_none)["return"] == (
        SessionApiSnapshot | None
    )
    assert typing.get_type_hints(read_session_state)["return"] == SessionApiSnapshot | None
    assert typing.get_type_hints(SessionSyncService.roster_event)["return"] is PresenceRosterEvent
    assert (
        typing.get_type_hints(SessionSyncService._touch_and_fanout)["return"]
        is SubmitPresenceResult
    )
    assert typing.get_type_hints(SessionSyncService.submit)["return"] == SubmitResult
    assert typing.get_type_hints(SessionSyncService.submit_play)["return"] == SubmitResult
    assert typing.get_type_hints(SessionSyncService.submit_control)["return"] == SubmitResult

    assert typing.get_type_hints(publish_agent_play)["return"] is SessionApiSnapshot
    assert typing.get_type_hints(viewer_mod.publish_agent_play)["return"] is SessionApiSnapshot
    assert typing.get_type_hints(publish_viewer_snapshot)["return"] is SessionApiSnapshot
    assert typing.get_type_hints(viewer_mod.publish_viewer_snapshot)["return"] is SessionApiSnapshot

    assert typing.get_type_hints(SessionControlService.get_state)["return"] == (
        SessionApiSnapshot | None
    )
    for method in (
        SessionControlService.seek,
        SessionControlService.set_selection,
        SessionControlService.set_playing,
        SessionControlService.stop,
        SessionControlService.set_mode,
        SessionControlService.set_region,
    ):
        assert typing.get_type_hints(method)["return"] is SessionApiSnapshot


def test_log_journal_row_and_mutate_snapshot_wire_parity(tmp_path: Path) -> None:
    store = SyncStore(tmp_path / "sync.db")
    try:
        explicit = store.append_command(
            command_id="cmd-1",
            client_id="viewer-1",
            client_seq=1,
            role="viewer",
            type="SetPlayhead",
            payload={"playhead_sec": 3.5},
            causation_id=None,
        )
        assert type(explicit) is dict
        _strict_validate(JournalCommandRow, explicit)
        assert store.find_by_client_seq("viewer-1", 1) == explicit
        assert store.find_by_command_id("cmd-1") == explicit
        assert store.command_at(explicit["server_seq"]) == explicit
        assert log_mod.cross_process_command(store, [explicit["server_seq"]]) == explicit

        generated = store.append_command(
            command_id="cmd-2",
            client_id="agent-1",
            client_seq=None,
            role="agent",
            type="SetPlaying",
            payload={"is_playing": True},
            causation_id="cmd-1",
        )
        _strict_validate(JournalCommandRow, generated)
        assert generated["client_seq"] < 0
        assert (
            log_mod.cross_process_command(store, [explicit["server_seq"], generated["server_seq"]])
            == generated
        )

        with store.write_transaction():
            write_command_audit(
                store._conn,
                store.table_prefix,
                explicit["server_seq"],
                CommandAudit(
                    actor_kind="agent",
                    actor_author="agent-1",
                    outcome="applied",
                    file_before={"mtime_ns": 10, "size": 20},
                    file_after={"mtime_ns": 11, "size": 21},
                ),
            )
        audited = store.command_at(explicit["server_seq"])
        assert audited is not None and "audit" in audited
        _strict_validate(JournalCommandRow, audited)

        store.put_snapshot(1, {"playhead_sec": 1.0})
        caller_payload = {"playhead_sec": 2.0, "server_seq": 999, "updated_at_ns": 123}
        mutated = store.mutate_snapshot(lambda _snap: caller_payload)
        assert mutated is not None
        assert mutated["server_seq"] == 1
        assert mutated["playhead_sec"] == 2.0
        assert caller_payload == {"playhead_sec": 2.0, "server_seq": 999, "updated_at_ns": 123}
    finally:
        store.close()


def test_service_viewer_and_session_control_wire_parity(minimal_project: Path) -> None:
    project = load_project(minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    svc = SessionSyncService(project)
    ctrl = SessionControlService(ws)

    missing_meta = session_meta(minimal_project)
    assert type(missing_meta) is dict
    assert missing_meta["exists"] is False
    _strict_validate(SessionMeta, missing_meta)
    assert read_session_state(project) is None
    assert ctrl.get_state() is None

    ack = svc.submit(
        SyncCommand(
            type="Ack",
            payload={"acked_server_seq": 0, "playhead_sec": 1.0, "label": "Host"},
            client_id="viewer-1",
            role="viewer",
            client_seq=1,
        )
    )
    assert ack["type"] == "Ack"
    _strict_validate(SubmitAckResult, ack)
    _strict_validate(SubmitResult, ack)

    presence = svc.submit(
        SyncCommand(
            type="PresenceHeartbeat",
            payload={"playhead_sec": 1.5, "label": "Host"},
            client_id="viewer-1",
            role="viewer",
            client_seq=2,
        )
    )
    assert presence["type"] == "Presence"
    _strict_validate(SubmitPresenceResult, presence)
    _strict_validate(SubmitResult, presence)

    roster = svc.roster_event()
    assert type(roster) is dict
    _strict_validate(PresenceRosterEvent, roster)

    playhead_cmd = SyncCommand(
        type="SetPlayhead",
        payload={"playhead_sec": 4.0},
        client_id="viewer-1",
        role="viewer",
        client_seq=3,
    )
    applied = svc.submit(playhead_cmd)
    assert applied["type"] == "Applied"
    assert "idempotent" not in applied
    _strict_validate(SubmitAppliedResult, applied)
    _strict_validate(SubmitResult, applied)

    retry = svc.submit(playhead_cmd)
    assert retry["type"] == "Applied"
    assert retry.get("idempotent") is True
    _strict_validate(SubmitAppliedResult, retry)
    _strict_validate(SubmitResult, retry)

    wire_ev = wire_session_event(applied["command"], applied["snapshot"], roster_version=0)
    assert type(wire_ev) is dict
    _strict_validate(WireSessionEvent, wire_ev)

    live_meta = svc.meta()
    assert live_meta["exists"] is True
    _strict_validate(SessionMeta, live_meta)

    snap = svc.snapshot()
    _strict_validate(SessionApiSnapshot, snap)
    state = ctrl.get_state()
    assert state is not None
    _strict_validate(SessionApiSnapshot, state)
    state_direct = read_session_state(project)
    assert state_direct is not None
    _strict_validate(SessionApiSnapshot, state_direct)

    viewer_snap = publish_viewer_snapshot(
        project,
        {"client_id": "viewer-1", "playhead_sec": 5.0, "is_playing": False},
    )
    _strict_validate(SessionApiSnapshot, viewer_snap)

    play_snap = publish_agent_play(
        project,
        AgentPlaySubmission(
            timeline_start_sec=1.0,
            timeline_end_sec=3.0,
            source="premix",
            tier="premix",
            dry_run=True,
        ),
    )
    _strict_validate(SessionApiSnapshot, play_snap)

    _strict_validate(SessionApiSnapshot, ctrl.seek(2.5, selection={"kind": "track", "id": "t1"}))
    _strict_validate(SessionApiSnapshot, ctrl.set_selection(None))
    _strict_validate(SessionApiSnapshot, ctrl.set_playing(True))
    _strict_validate(SessionApiSnapshot, ctrl.stop())
    _strict_validate(SessionApiSnapshot, ctrl.set_mode("fx"))
    _strict_validate(SessionApiSnapshot, ctrl.set_region(1.0, 4.0, playing=False))

    _foreign_session_write(project, 9.0)
    cross_ev = svc.publish_cross_process_head()
    assert cross_ev is not None
    _strict_validate(WireSessionEvent, cross_ev)

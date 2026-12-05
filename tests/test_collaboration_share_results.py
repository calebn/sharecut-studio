from __future__ import annotations

import ast
import json
import typing
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

import test_service_result_types as guard
from podcast_mcp.models import (
    EpisodeProject,
    ReviewMixVersion,
    load_project,
    save_project,
)
from podcast_mcp.services import collaboration as collaboration_facade
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    SHARE_KIND_RECORD,
    SHARE_KIND_REVIEW,
    RecordBootstrapBuild,
    RecordBootstrapEpisode,
    RecordBootstrapLivePayload,
    RecordBootstrapPayload,
    RecordBootstrapRecoveryPayload,
    RecordBootstrapRoomCaps,
    RecordRecoveryBootstrapTake,
    RecordRecoveryUploadStatus,
    ReviewActiveResult,
    ReviewService,
    ReviewVersionResult,
    ReviewVersionView,
    ShareRegistryRow,
    ShareService,
    TunnelPhase,
    TunnelStatusRecord,
    get_share_registry,
    read_tunnel_status,
    record_bootstrap,
)
from podcast_mcp.services.collaboration import record_share as record_share_mod
from podcast_mcp.services.collaboration import review as review_mod
from podcast_mcp.services.collaboration import review_shares as review_shares_mod
from podcast_mcp.services.collaboration import share_registry as share_registry_mod
from podcast_mcp.services.collaboration import share_results as share_results_mod
from podcast_mcp.services.collaboration import tunnel as tunnel_mod
from podcast_mcp.services.collaboration import tunnel_status as tunnel_status_mod
from podcast_mcp.services.collaboration.tunnel_failure import FailureKind, TunnelFailure
from podcast_mcp.services.collaboration.tunnel_status import TunnelStatus
from podcast_mcp.services.record import RecordCommand, RecordSessionService, apply_record_ws_message
from review_platform import (
    requires_safe_failed_cleanup,
)
from review_platform import (
    unmarked_tests_run_as_unsupported_platform as unmarked_tests_run_as_unsupported_platform,
)

_SLICE_6B_MODULES = (
    "record_share.py",
    "review.py",
    "review_shares.py",
    "share_registry.py",
    "tunnel.py",
    "tunnel_status.py",
)


def _strict_validate(tp: Any, value: Any) -> Any:
    if hasattr(tp, "__required_keys__"):
        keys = set(value)
        assert tp.__required_keys__ <= keys <= (tp.__required_keys__ | tp.__optional_keys__)
    return TypeAdapter(tp).validate_python(value, strict=True, extra="forbid")


def test_public_result_types_exported_from_collaboration_facade() -> None:
    exported = (
        ("RecordBootstrapBuild", RecordBootstrapBuild),
        ("RecordBootstrapEpisode", RecordBootstrapEpisode),
        ("RecordBootstrapLivePayload", RecordBootstrapLivePayload),
        ("RecordBootstrapPayload", RecordBootstrapPayload),
        ("RecordBootstrapRecoveryPayload", RecordBootstrapRecoveryPayload),
        ("RecordBootstrapRoomCaps", RecordBootstrapRoomCaps),
        ("RecordRecoveryBootstrapTake", RecordRecoveryBootstrapTake),
        ("RecordRecoveryUploadStatus", RecordRecoveryUploadStatus),
        ("ReviewActiveResult", ReviewActiveResult),
        ("ReviewVersionResult", ReviewVersionResult),
        ("ReviewVersionView", ReviewVersionView),
        ("ShareRegistryRow", ShareRegistryRow),
        ("TunnelStatusRecord", TunnelStatusRecord),
    )
    for name, cls in exported:
        assert getattr(collaboration_facade, name) is cls
        assert getattr(share_results_mod, name) is cls


def test_typeddict_required_and_optional_keys() -> None:
    assert TunnelStatusRecord.__required_keys__ == frozenset(
        {
            "schema",
            "phase",
            "state",
            "relay_host",
            "public_base_url",
            "share_count",
            "reason",
            "reason_kind",
            "retry_at",
            "since",
            "updated_at",
        }
    )
    assert TunnelStatusRecord.__optional_keys__ == frozenset({"reason_code", "limit"})

    assert ShareRegistryRow.__required_keys__ == frozenset(
        {
            "token",
            "id",
            "project_workspace",
            "review_version_id",
            "created_at",
            "last_used_at",
            "expires_at",
            "capabilities",
            "kind",
            "role",
            "session_id",
            "revoked",
        }
    )
    assert ShareRegistryRow.__optional_keys__ == frozenset(
        {"participant_id", "general_access", "require_sign_in", "follow_latest"}
    )

    assert ReviewActiveResult.__required_keys__ == frozenset({"active_version_id"})
    assert ReviewActiveResult.__optional_keys__ == frozenset()

    assert ReviewVersionResult.__required_keys__ == frozenset(
        {
            "id",
            "label",
            "created_at",
            "audio_relpath",
            "duration_sec",
            "sha256",
            "source",
            "mp3_relpath",
            "object_store_key",
            "object_store_uploaded_at",
        }
    )
    assert ReviewVersionResult.__optional_keys__ == frozenset()

    assert ReviewVersionView.__required_keys__ == ReviewVersionResult.__required_keys__ | {
        "active",
        "audio_path",
    }
    assert ReviewVersionView.__optional_keys__ == frozenset()

    assert RecordBootstrapEpisode.__required_keys__ == frozenset({"name"})
    assert RecordBootstrapRoomCaps.__required_keys__ == frozenset({"recorded_cap", "producer_cap"})
    assert RecordBootstrapBuild.__required_keys__ == frozenset({"capture", "monitor", "upload"})
    assert RecordRecoveryBootstrapTake.__required_keys__ == frozenset(
        {"take_index", "recording_ms", "stopped_wall_ms", "owed_segments"}
    )
    assert RecordRecoveryUploadStatus.__required_keys__ == frozenset(
        {"session_id", "segments", "room_tone_status"}
    )
    assert RecordBootstrapLivePayload.__required_keys__ == frozenset(
        {
            "mode",
            "kind",
            "token",
            "role",
            "session_id",
            "capabilities",
            "episode",
            "room",
            "build",
            "expires_at",
        }
    )
    assert RecordBootstrapRecoveryPayload.__required_keys__ == frozenset(
        {
            "mode",
            "kind",
            "token",
            "role",
            "session_id",
            "participant_id",
            "participant_name",
            "capabilities",
            "episode",
            "build",
            "takes",
            "uploads",
            "expires_at",
        }
    )


def test_slice_6b_modules_have_no_bare_dict_returns() -> None:
    collab_dir = Path(share_results_mod.__file__).resolve().parent
    bare_dicts: list[str] = []
    for filename in _SLICE_6B_MODULES:
        path = collab_dir / filename
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef) and guard._is_dict(
                node.returns
            ):
                bare_dicts.append(f"{filename}:{node.lineno}:{node.name}")
    assert bare_dicts == []


def test_slice_6b_runtime_type_hints() -> None:
    assert typing.get_type_hints(tunnel_mod.TunnelClient._expect_ack)["return"] == Mapping[str, Any]

    assert typing.get_type_hints(tunnel_status_mod.TunnelStatus.to_record)["return"] is (
        TunnelStatusRecord
    )
    assert typing.get_type_hints(tunnel_status_mod._inactive_record)["return"] is TunnelStatusRecord
    assert typing.get_type_hints(tunnel_status_mod._view)["return"] is TunnelStatusRecord
    assert typing.get_type_hints(tunnel_status_mod.read_tunnel_status)["return"] is (
        TunnelStatusRecord
    )
    assert typing.get_type_hints(read_tunnel_status)["return"] is TunnelStatusRecord

    assert (
        typing.get_type_hints(share_registry_mod.SqliteShareRegistry.get_active)["return"]
        == ShareRegistryRow | None
    )
    assert (
        typing.get_type_hints(share_registry_mod.SqliteShareRegistry.list_active_for_workspace)[
            "return"
        ]
        == list[ShareRegistryRow]
    )
    assert (
        typing.get_type_hints(share_registry_mod.SqliteShareRegistry._active_row_to_dict)["return"]
        is ShareRegistryRow
    )
    assert (
        typing.get_type_hints(share_registry_mod.claim_with_mint_retry)["return"]
        == Mapping[str, Any]
    )

    assert typing.get_type_hints(review_shares_mod.create_share)["return"] is ShareRegistryRow
    assert (
        typing.get_type_hints(review_shares_mod.sidecar_share)["return"] == Mapping[str, Any] | None
    )
    assert (
        typing.get_type_hints(review_shares_mod.resolve_share)["return"] == ShareRegistryRow | None
    )
    assert (
        typing.get_type_hints(review_shares_mod.registry_only_shares)["return"]
        == list[ShareRegistryRow]
    )

    assert (
        typing.get_type_hints(record_share_mod.lookup_record_share)["return"] == Mapping[str, Any]
    )
    assert (
        typing.get_type_hints(record_share_mod.record_bootstrap)["return"] == RecordBootstrapPayload
    )

    assert (
        typing.get_type_hints(review_mod.ReviewService.get_version)["return"] is ReviewVersionView
    )
    assert typing.get_type_hints(review_mod.ReviewService.publish)["return"] is ReviewVersionResult
    assert (
        typing.get_type_hints(review_mod.ReviewService.set_active)["return"] is ReviewActiveResult
    )


def test_tunnel_status_record_wire_parity(tmp_path: Path) -> None:
    not_set_up = read_tunnel_status(relay_configured=False, directory=tmp_path)
    assert type(not_set_up) is dict
    assert len(not_set_up) == 13
    _strict_validate(TunnelStatusRecord, not_set_up)

    off = read_tunnel_status(relay_configured=True, directory=tmp_path)
    assert type(off) is dict
    assert len(off) == 13
    _strict_validate(TunnelStatusRecord, off)

    live_status = TunnelStatus(
        phase=TunnelPhase.CONNECTED,
        relay_host="relay.example.test",
        since=1000.0,
        updated_at=1005.0,
        public_base_url="https://share.example.test",
        share_count=3,
        limit="shares",
    )
    live_rec = live_status.to_record()
    assert type(live_rec) is dict
    assert len(live_rec) == 13
    _strict_validate(TunnelStatusRecord, live_rec)

    failed_status = TunnelStatus(
        phase=TunnelPhase.FAILED,
        relay_host="relay.example.test",
        since=1000.0,
        updated_at=1005.0,
        failure=TunnelFailure(FailureKind.CONFIG, "older", reason_code="relay_older"),
    )
    failed_rec = failed_status.to_record()
    _strict_validate(TunnelStatusRecord, failed_rec)

    (tmp_path / "live.json").write_text(json.dumps({**live_rec, "pid": 4242}), encoding="utf-8")
    shown = read_tunnel_status(
        relay_configured=True, directory=tmp_path, now=1010.0, pid_alive=lambda pid: pid == 4242
    )
    assert "pid" not in shown
    _strict_validate(TunnelStatusRecord, shown)

    legacy_dir = tmp_path / "legacy"
    legacy_dir.mkdir()
    legacy_rec = {k: v for k, v in failed_rec.items() if k not in {"reason_code", "limit"}}
    (legacy_dir / "old.json").write_text(json.dumps(legacy_rec), encoding="utf-8")
    legacy_shown = read_tunnel_status(relay_configured=True, directory=legacy_dir, now=1010.0)
    _strict_validate(TunnelStatusRecord, legacy_shown)


def test_share_registry_row_wire_parity(tmp_workspace: Path) -> None:
    project = EpisodeProject.create("share-results", str(tmp_workspace))
    project.ensure_dirs()
    project.review.versions.append(
        ReviewMixVersion(
            id="ver-1",
            label="Mix 1",
            created_at="2026-12-05T00:00:00Z",
            audio_relpath="artifacts/review/ver-1/mix.wav",
        )
    )
    save_project(project)

    review_row = review_shares_mod.create_share(
        project,
        review_version_id="ver-1",
        capabilities=["view", "play"],
        follow_latest=True,
    )
    assert type(review_row) is dict
    _strict_validate(ShareRegistryRow, review_row)

    rec_row = review_shares_mod.create_share(
        project,
        review_version_id=share_registry_mod.RECORD_REVIEW_VERSION_SENTINEL,
        kind=SHARE_KIND_RECORD,
        role="recovery",
        session_id="sess-1",
        participant_id="p_guest1",
    )
    assert type(rec_row) is dict
    assert rec_row["participant_id"] == "p_guest1"
    _strict_validate(ShareRegistryRow, rec_row)

    registry = get_share_registry()
    for token in (review_row["token"], rec_row["token"]):
        active = registry.get_active(token)
        assert active is not None
        _strict_validate(ShareRegistryRow, active)

        resolved = review_shares_mod.resolve_share(token)
        assert resolved is not None
        _strict_validate(ShareRegistryRow, resolved)

    ws_rows = registry.list_active_for_workspace(str(tmp_workspace.resolve()))
    assert len(ws_rows) == 2
    for ws_row in ws_rows:
        _strict_validate(ShareRegistryRow, ws_row)


def test_review_active_and_get_version_wire_parity(tmp_workspace: Path) -> None:
    project = EpisodeProject.create("review-results", str(tmp_workspace))
    project.ensure_dirs()
    ver = ReviewMixVersion(
        id="ver-1",
        label="Mix 1",
        created_at="2026-12-05T00:00:00Z",
        audio_relpath="artifacts/review/ver-1/mix.wav",
    )
    audio_file = tmp_workspace / ver.audio_relpath
    audio_file.parent.mkdir(parents=True, exist_ok=True)
    audio_file.write_bytes(b"RIFF")
    project.review.versions.append(ver)
    project_path = save_project(project)

    svc = ReviewService(ProjectWorkspace.open(project_path))
    activated = svc.set_active("ver-1")
    assert type(activated) is dict
    assert activated == {"active_version_id": "ver-1"}
    _strict_validate(ReviewActiveResult, activated)

    view = svc.get_version("ver-1")
    assert type(view) is dict
    assert view["active"] is True
    _strict_validate(ReviewVersionView, view)

    cleared = svc.set_active(None)
    assert cleared == {"active_version_id": None}
    _strict_validate(ReviewActiveResult, cleared)


@requires_safe_failed_cleanup
def test_review_publish_wire_parity(minimal_project: Path, sample_wav: Path) -> None:
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)

    svc = ReviewService(ProjectWorkspace.open(minimal_project))
    published = svc.publish(label="v1")
    assert type(published) is dict
    _strict_validate(ReviewVersionResult, published)

    view = svc.get_version(published["id"])
    _strict_validate(ReviewVersionView, view)


def test_record_bootstrap_wire_parity(tmp_workspace: Path) -> None:
    project = EpisodeProject.create("record-bootstrap", str(tmp_workspace))
    project.ensure_dirs()
    project_path = save_project(project)
    ws = ProjectWorkspace.open(project_path)
    room = ShareService(ws).create_record_room()
    session_id = room["session_id"]

    svc = RecordSessionService(ws.project, session_id=session_id)
    echo, _snap = svc.join(
        share_id=room["guest"]["id"],
        role="guest",
        display_name="Guest One",
        client_id="rec-guest",
        connection_id="c1",
        capabilities=["join", "monitor"],
        client_seq=1,
    )
    participant_id = echo["participant_id"]
    apply_record_ws_message(
        svc,
        {
            "type": "Record",
            "command_type": "Consent",
            "payload": {"accepted": True},
            "client_seq": 2,
        },
        client_id="rec-guest",
        role="guest",
        participant_id=participant_id,
        seq=2,
        capabilities=["join", "monitor"],
        connection_id="c1",
    )
    svc.submit(
        RecordCommand.parse(
            command_type="Join",
            payload={"display_name": "Host"},
            client_id="cli",
            role="host",
            participant_id="p_host",
            client_seq=1,
        ),
        now_wall_ms=0,
    )
    svc.submit(
        RecordCommand.parse(
            command_type="Start",
            payload={},
            client_id="cli",
            role="host",
            participant_id="p_host",
            client_seq=2,
        ),
        now_wall_ms=1000,
    )
    svc.submit(
        RecordCommand.parse(
            command_type="Stop",
            payload={},
            client_id="cli",
            role="host",
            participant_id="p_host",
            client_seq=3,
        ),
        now_wall_ms=5000,
    )

    live_lookup = record_share_mod.lookup_record_share(room["guest"]["token"])
    live_payload = record_bootstrap(live_lookup)
    assert type(live_payload) is dict
    assert live_payload["mode"] == "record"
    _strict_validate(RecordBootstrapLivePayload, live_payload)
    _strict_validate(RecordBootstrapPayload, live_payload)

    rec_row = review_shares_mod.create_share(
        ws.project,
        review_version_id=share_registry_mod.RECORD_REVIEW_VERSION_SENTINEL,
        kind=SHARE_KIND_RECORD,
        role="recovery",
        session_id=session_id,
        participant_id=participant_id,
    )
    rec_lookup = record_share_mod.lookup_record_share(rec_row["token"])
    rec_payload = record_bootstrap(rec_lookup)
    assert type(rec_payload) is dict
    assert rec_payload["mode"] == "record_recovery"
    _strict_validate(RecordBootstrapRecoveryPayload, rec_payload)
    _strict_validate(RecordBootstrapPayload, rec_payload)
    assert SHARE_KIND_REVIEW == "review"

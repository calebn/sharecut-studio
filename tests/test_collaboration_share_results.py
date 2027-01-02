from __future__ import annotations

import ast
import json
import typing
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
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
    GuestFileSignature,
    GuestHistoryState,
    GuestNewerVersion,
    GuestReviewMeta,
    GuestReviewVersion,
    PresentedShare,
    RecordBootstrapBuild,
    RecordBootstrapEpisode,
    RecordBootstrapLivePayload,
    RecordBootstrapPayload,
    RecordBootstrapRecoveryPayload,
    RecordBootstrapRoomCaps,
    RecordRecoveryBootstrapTake,
    RecordRecoveryInbox,
    RecordRecoveryUploadStatus,
    RecordRoomCreated,
    ReviewActiveResult,
    ReviewService,
    ReviewVersionResult,
    ReviewVersionView,
    RevokedRoom,
    RevokedShare,
    ShareDawMeta,
    SharePendingPreviewInfo,
    ShareProjectView,
    ShareRegistryRow,
    ShareService,
    ShareWarning,
    TunnelPhase,
    TunnelStatusRecord,
    get_share_registry,
    lookup_share,
    read_tunnel_status,
    record_bootstrap,
    sanitize_guest_document_event,
    sanitize_guest_session_event,
    sanitize_guest_session_snapshot,
    share_add_comment,
    share_add_reply,
    share_audition_context_info,
    share_daw_meta,
    share_daw_project_view,
    share_pending_preview_info,
    share_present,
    share_preview,
    share_project_view,
    share_proxy_manifest,
    share_sanitize,
    share_set_action_done,
)
from podcast_mcp.services.collaboration import record_share as record_share_mod
from podcast_mcp.services.collaboration import review as review_mod
from podcast_mcp.services.collaboration import review_shares as review_shares_mod
from podcast_mcp.services.collaboration import share_registry as share_registry_mod
from podcast_mcp.services.collaboration import share_results as share_results_mod
from podcast_mcp.services.collaboration import tunnel as tunnel_mod
from podcast_mcp.services.collaboration import tunnel_status as tunnel_status_mod
from podcast_mcp.services.collaboration.review_shares import RecordShareTarget
from podcast_mcp.services.collaboration.tunnel_failure import FailureKind, TunnelFailure
from podcast_mcp.services.collaboration.tunnel_http import RelayLimits
from podcast_mcp.services.collaboration.tunnel_status import TunnelStatus
from podcast_mcp.services.record import RecordCommand, RecordSessionService, apply_record_ws_message
from review_platform import (
    requires_safe_failed_cleanup,
)
from review_platform import (
    unmarked_tests_run_as_unsupported_platform as unmarked_tests_run_as_unsupported_platform,
)
from share_patches import patch_share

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
        ("GuestFileSignature", GuestFileSignature),
        ("GuestHistoryState", GuestHistoryState),
        ("GuestNewerVersion", GuestNewerVersion),
        ("GuestReviewMeta", GuestReviewMeta),
        ("GuestReviewVersion", GuestReviewVersion),
        ("PresentedShare", PresentedShare),
        ("RecordBootstrapBuild", RecordBootstrapBuild),
        ("RecordBootstrapEpisode", RecordBootstrapEpisode),
        ("RecordBootstrapLivePayload", RecordBootstrapLivePayload),
        ("RecordBootstrapPayload", RecordBootstrapPayload),
        ("RecordBootstrapRecoveryPayload", RecordBootstrapRecoveryPayload),
        ("RecordBootstrapRoomCaps", RecordBootstrapRoomCaps),
        ("RecordRecoveryBootstrapTake", RecordRecoveryBootstrapTake),
        ("RecordRecoveryUploadStatus", RecordRecoveryUploadStatus),
        ("RecordRoomCreated", RecordRoomCreated),
        ("ReviewActiveResult", ReviewActiveResult),
        ("ReviewVersionResult", ReviewVersionResult),
        ("ReviewVersionView", ReviewVersionView),
        ("RevokedRoom", RevokedRoom),
        ("RevokedShare", RevokedShare),
        ("ShareDawMeta", ShareDawMeta),
        ("SharePendingPreviewInfo", SharePendingPreviewInfo),
        ("ShareProjectView", ShareProjectView),
        ("ShareRegistryRow", ShareRegistryRow),
        ("ShareWarning", ShareWarning),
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
    assert TunnelStatusRecord.__optional_keys__ == frozenset(
        {"reason_code", "limit", "video_budget"}
    )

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
        {
            "participant_id",
            "general_access",
            "require_sign_in",
            "follow_latest",
            "mcp_profile",
            "deliver_listen",
            "paused",
            "paused_at",
            "minted_by",
        }
    )

    assert RecordBootstrapRecoveryPayload.__optional_keys__ == frozenset({"inbox"})
    assert RecordRecoveryInbox.__required_keys__ == frozenset({"broker_origin"})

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
    assert RecordBootstrapRoomCaps.__required_keys__ == frozenset(
        {"recorded_cap", "producer_cap", "live_media"}
    )
    assert RecordBootstrapBuild.__required_keys__ == frozenset({"capture", "monitor", "upload"})
    assert RecordRecoveryBootstrapTake.__required_keys__ == frozenset(
        {
            "take_index",
            "recording_ms",
            "stopped_wall_ms",
            "session_start_wall_ms",
            "pauses",
            "excluded_segments",
            "owed_segments",
            "consent_lead_ms",
            "declined_spans",
        }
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
            "ice_servers",
            "ice_expires_in_ms",
            "expires_at",
            "video_enabled",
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

    assert ShareWarning.__required_keys__ == frozenset({"code", "message"})
    assert ShareWarning.__optional_keys__ == frozenset({"origin", "rule"})

    assert PresentedShare.__required_keys__ == frozenset(
        {
            "url",
            "kind",
            "record_role",
            "session_id",
            "guest_mode",
            "docs_role",
            "mcp_url",
            "usable",
            "invite_closed",
        }
    )
    assert PresentedShare.__optional_keys__ == frozenset(
        {
            "id",
            "token",
            "review_version_id",
            "review_version_label",
            "created_at",
            "last_used_at",
            "expires_at",
            "capabilities",
            "role",
            "revoked",
            "revoked_at",
            "restorable_until",
            "participant_id",
            "general_access",
            "require_sign_in",
            "follow_latest",
            "mcp_profile",
            "deliver_listen",
            "paused",
            "paused_at",
            "tracked",
            "older",
            "warnings",
            "minted_by",
            "link_hidden",
        }
    )

    assert RecordRoomCreated.__required_keys__ == frozenset(
        {
            "session_id",
            "guest",
            "producer",
            "unlanded_take",
            "unlanded_takes",
            "unlanded_saving",
            "unlanded_stalled",
            "land_first_possible",
        }
    )
    assert RecordRoomCreated.__optional_keys__ == frozenset(
        {"landed_first", "left_behind", "left_behind_message", "warning", "live_keys_note"}
    )

    assert RevokedRoom.__required_keys__ == frozenset({"session_id", "revoked"})
    assert RevokedRoom.__optional_keys__ == frozenset({"restorable_until", "not_restorable"})

    assert RevokedShare.__required_keys__ == frozenset({"revoked", "token"})
    assert RevokedShare.__optional_keys__ == frozenset({"restorable_until"})

    assert GuestFileSignature.__required_keys__ == frozenset({"mtime_ns", "size"})
    assert GuestFileSignature.__optional_keys__ == frozenset()

    assert ShareDawMeta.__required_keys__ == frozenset({"mtime_ns", "size"})
    assert ShareDawMeta.__optional_keys__ == frozenset({"server_seq"})

    assert GuestHistoryState.__required_keys__ == frozenset(
        {"cursor", "can_undo", "can_redo", "entries", "groups", "head_id"}
    )
    assert GuestHistoryState.__optional_keys__ == frozenset({"edit_head_id"})

    assert GuestReviewMeta.__required_keys__ == frozenset({"name"})
    assert GuestReviewMeta.__optional_keys__ == frozenset()

    assert GuestNewerVersion.__required_keys__ == frozenset({"id", "label"})
    assert GuestNewerVersion.__optional_keys__ == frozenset()

    assert GuestReviewVersion.__required_keys__ == frozenset(
        {
            "id",
            "label",
            "created_at",
            "audio_relpath",
            "duration_sec",
            "sha256",
            "source",
            "mp3_relpath",
        }
    )
    assert GuestReviewVersion.__optional_keys__ == frozenset()

    assert ShareProjectView.__required_keys__ == frozenset(
        {
            "mode",
            "guest_mode",
            "reads_transcript_words",
            "video_enabled",
            "token",
            "author",
            "meta",
            "timeline_duration_sec",
            "review_version",
            "frozen_review_view",
            "link_follows_latest",
            "newer_version",
            "comments",
            "tracks",
            "capabilities",
        }
    )
    assert ShareProjectView.__optional_keys__ == frozenset(
        {"sharing_paused", "paused_at", "live_approval", "review_picture"}
    )

    assert SharePendingPreviewInfo.__required_keys__ == frozenset(
        {
            "audio_path",
            "edit_id",
            "mode",
            "pad_sec",
            "play_start",
            "play_end",
            "start_sec",
            "end_sec",
            "timeline_start",
            "timeline_end",
            "suggest_reason",
            "note",
        }
    )
    assert SharePendingPreviewInfo.__optional_keys__ == frozenset({"wave_path", "spec_path"})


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
    assert len(not_set_up) == 14
    _strict_validate(TunnelStatusRecord, not_set_up)

    off = read_tunnel_status(relay_configured=True, directory=tmp_path)
    assert type(off) is dict
    assert len(off) == 14
    _strict_validate(TunnelStatusRecord, off)

    live_status = TunnelStatus(
        phase=TunnelPhase.CONNECTED,
        relay_host="relay.example.test",
        since=1000.0,
        updated_at=1005.0,
        public_base_url="https://share.example.test",
        share_count=3,
        limits=RelayLimits("shares", "low"),
    )
    live_rec = live_status.to_record()
    assert type(live_rec) is dict
    assert len(live_rec) == 14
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
    legacy_rec = {
        k: v for k, v in failed_rec.items() if k not in {"reason_code", "limit", "video_budget"}
    }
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
        record=RecordShareTarget(role="recovery", session_id="sess-1", participant_id="p_guest1"),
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
    assert live_payload["video_enabled"] is False
    _strict_validate(RecordBootstrapLivePayload, live_payload)
    _strict_validate(RecordBootstrapPayload, live_payload)

    rec_row = review_shares_mod.create_share(
        ws.project,
        review_version_id=share_registry_mod.RECORD_REVIEW_VERSION_SENTINEL,
        kind=SHARE_KIND_RECORD,
        record=RecordShareTarget(
            role="recovery", session_id=session_id, participant_id=participant_id
        ),
    )
    rec_lookup = record_share_mod.lookup_record_share(rec_row["token"])
    rec_payload = record_bootstrap(rec_lookup)
    assert type(rec_payload) is dict
    assert rec_payload["mode"] == "record_recovery"
    assert "video_enabled" not in rec_payload
    _strict_validate(RecordBootstrapRecoveryPayload, rec_payload)
    _strict_validate(RecordBootstrapPayload, rec_payload)

    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("PODCAST_GUEST_INBOX_ORIGIN", "https://upload.example.com")
        configured = record_bootstrap(rec_lookup)
    assert configured["inbox"] == {"broker_origin": "https://upload.example.com"}
    _strict_validate(RecordBootstrapRecoveryPayload, configured)
    assert SHARE_KIND_REVIEW == "review"


def test_collaboration_package_has_no_bare_dict_returns() -> None:
    collab_bare = [k for k in guard._counts() if k.startswith("collaboration/")]
    assert collab_bare == []


def test_slice_6c_runtime_type_hints() -> None:
    assert typing.get_type_hints(share_present.present_share)["return"] is PresentedShare
    assert typing.get_type_hints(ShareService.create)["return"] is PresentedShare
    assert typing.get_type_hints(ShareService.create_for_host)["return"] is PresentedShare
    assert typing.get_type_hints(ShareService.create_record_token)["return"] is PresentedShare
    assert (
        typing.get_type_hints(ShareService.replace_closed_record_invite)["return"] is PresentedShare
    )
    assert typing.get_type_hints(ShareService.create_record_room)["return"] is RecordRoomCreated
    assert typing.get_type_hints(ShareService.revoke_room)["return"] is RevokedRoom
    assert typing.get_type_hints(ShareService.revoke)["return"] is RevokedShare
    assert typing.get_type_hints(share_sanitize._guest_history)["return"] is GuestHistoryState
    assert (
        typing.get_type_hints(share_sanitize._guest_file_signature)["return"]
        == GuestFileSignature | None
    )
    assert typing.get_type_hints(share_project_view)["return"] is ShareProjectView
    assert typing.get_type_hints(share_daw_meta)["return"] is ShareDawMeta
    assert typing.get_type_hints(share_pending_preview_info)["return"] is SharePendingPreviewInfo

    for fn in (
        lookup_share,
        share_sanitize._with_viewer_flags,
        share_sanitize.sanitize_guest_project_view,
        sanitize_guest_document_event,
        sanitize_guest_session_snapshot,
        sanitize_guest_session_event,
        share_daw_project_view,
        share_proxy_manifest,
        share_preview._guest_prosody,
        share_audition_context_info,
        share_add_comment,
        share_add_reply,
        share_set_action_done,
    ):
        assert typing.get_type_hints(fn)["return"] == Mapping[str, Any]


@requires_safe_failed_cleanup
def test_share_service_wire_parity(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)

    ws = ProjectWorkspace.open(minimal_project)
    svc = ShareService(ws)
    ver1 = ReviewService(ws).publish(label="Mix 1")
    patch_share(monkeypatch, "ready_relay_config", lambda: None)

    created = svc.create(review_version_id=ver1["id"], capabilities=["view", "play", "comment"])
    assert type(created) is dict
    _strict_validate(PresentedShare, created)
    for warning in created.get("warnings") or []:
        _strict_validate(ShareWarning, warning)

    host_share = svc.create_for_host(role="editor", with_mcp=True)
    _strict_validate(PresentedShare, host_share)

    ver2 = ReviewService(ws).publish(label="Mix 2")
    assert ver2["id"] != ver1["id"]
    proj_view = share_project_view(created["token"])
    assert type(proj_view) is dict
    _strict_validate(ShareProjectView, proj_view)
    _strict_validate(GuestReviewMeta, proj_view["meta"])
    _strict_validate(GuestReviewVersion, proj_view["review_version"])
    assert proj_view["newer_version"] is not None
    _strict_validate(GuestNewerVersion, proj_view["newer_version"])

    daw_meta = share_daw_meta(host_share["token"])
    assert type(daw_meta) is dict
    _strict_validate(ShareDawMeta, daw_meta)

    parked_share = svc.revoke(created["token"], restorable_for=60.0)
    assert type(parked_share) is dict
    _strict_validate(RevokedShare, parked_share)

    revoked_share = svc.revoke(host_share["token"])
    assert type(revoked_share) is dict
    _strict_validate(RevokedShare, revoked_share)

    room = svc.create_record_room()
    assert type(room) is dict
    _strict_validate(RecordRoomCreated, room)
    _strict_validate(PresentedShare, room["guest"])
    _strict_validate(PresentedShare, room["producer"])

    rec_token = svc.create_record_token(role="guest", session_id=room["session_id"])
    _strict_validate(PresentedShare, rec_token)

    parked_room = svc.revoke_room(room["session_id"], restorable_for=60.0)
    assert type(parked_room) is dict
    _strict_validate(RevokedRoom, parked_room)

    revoked_room = svc.revoke_room(room["session_id"])
    assert type(revoked_room) is dict
    _strict_validate(RevokedRoom, revoked_room)


def test_guest_helpers_and_pending_preview_wire_parity(
    minimal_project: Path, sample_wav: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sig = share_sanitize._guest_file_signature({"mtime_ns": 123, "size": 456, "dev": 9})
    assert sig == {"mtime_ns": 123, "size": 456}
    _strict_validate(GuestFileSignature, sig)
    assert share_sanitize._guest_file_signature({"mtime_ns": True, "size": 456}) is None

    hist = share_sanitize._guest_history({"head_id": "abc123", "edit_head_id": "0123456789ab"})
    _strict_validate(GuestHistoryState, hist)

    from podcast_mcp.edits.pending_preview import PendingPreviewSpan, PendingPreviewWindow
    from podcast_mcp.services.document import PlayService

    ws = ProjectWorkspace.open(minimal_project)
    ver = ReviewMixVersion(
        id="ver-1",
        label="Mix 1",
        created_at="2026-12-05T00:00:00Z",
        audio_relpath="artifacts/review/ver-1/mix.wav",
    )
    (ws.path.parent / ver.audio_relpath).parent.mkdir(parents=True, exist_ok=True)
    (ws.path.parent / ver.audio_relpath).write_bytes(sample_wav.read_bytes())
    ws.project.review.versions.append(ver)
    save_project(ws.project, minimal_project)

    art = ws.project.artifacts_dir()
    art.mkdir(parents=True, exist_ok=True)
    premix = art / "premix.wav"
    premix.write_bytes(sample_wav.read_bytes())

    link = ShareService(ws).create(
        review_version_id="ver-1", capabilities=["view", "play", "edit"], follow_latest=True
    )
    dummy_wav = art / "dummy_preview.wav"
    dummy_wav.write_bytes(sample_wav.read_bytes())
    monkeypatch.setattr(
        "podcast_mcp.edits.pending_preview.resolve_pending_preview",
        lambda *_a, **_kw: PendingPreviewWindow(
            edit_id="cut1",
            timeline_start=1.0,
            timeline_end=2.0,
            play_start=0.5,
            play_end=2.5,
            suggest_reason=None,
        ),
    )
    monkeypatch.setattr(
        PlayService,
        "play_pending_preview",
        lambda *_a, **_kw: type("_R", (), {"wav_path": dummy_wav})(),
    )
    monkeypatch.setattr(
        PlayService,
        "pending_preview_span",
        lambda *_a, **_kw: PendingPreviewSpan(
            edit_id="cut1",
            mode="suggested",
            pad_sec=0.5,
            start_sec=0.5,
            end_sec=2.5,
            edit_start_sec=1.0,
            edit_end_sec=2.0,
            suggested_at_sec=0.0,
            shift_sec=0.0,
        ),
    )
    monkeypatch.setattr(
        "podcast_mcp.engines.ffmpeg.FFmpegEngine.render_showwavespic",
        lambda _self, _src, dest, **_kw: (dest.write_bytes(b"\x89PNG"), dest)[1],
    )
    monkeypatch.setattr(
        "podcast_mcp.engines.ffmpeg.FFmpegEngine.render_spectrogram",
        lambda _self, _src, dest, **_kw: (dest.write_bytes(b"\x89PNG"), dest)[1],
    )

    info_plain = share_pending_preview_info(link["token"], edit_id="cut1", visual=False)
    _strict_validate(SharePendingPreviewInfo, info_plain)
    info_vis = share_pending_preview_info(link["token"], edit_id="cut1", visual=True)
    _strict_validate(SharePendingPreviewInfo, info_vis)

from __future__ import annotations

import logging

import pytest
from filelock import Timeout

from podcast_mcp.models.episode import load_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    share,
    share_access,
    share_playback,
    share_present,
    share_preview,
    share_sanitize,
    share_service_base,
)
from podcast_mcp.services.collaboration.frozen_view import frozen_review_unavailable
from podcast_mcp.services.collaboration.share_rows import ShareSidecarCorruptError
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.project_state import file_revision
from share_patches import patch_share
from test_share_restorable_revoke import _review_share, _seed


def test_sharing_warning_check_that_fails_adds_no_warning(monkeypatch):
    def boom():
        raise RuntimeError("no relay config")

    patch_share(monkeypatch, "ready_relay_config", boom)
    assert share_present.online_sharing_warnings() == []


def test_record_mint_refuses_the_recovery_role_and_a_non_positive_ttl(minimal_project):
    service = share.ShareService(ProjectWorkspace.open(minimal_project))
    with pytest.raises(ValueError, match="create_record_recovery_link"):
        service.create_record_token(role="recovery", session_id="abc123abc123")
    with pytest.raises(ValueError, match="positive integer"):
        service.create_record_recovery_link(
            session_id="abc123abc123", participant_id="p_host", ttl_hours=0
        )


@pytest.mark.parametrize("failure", ["lookup", "resolve"])
def test_replacing_an_invite_refuses_when_its_registry_row_cannot_be_read(
    minimal_project, monkeypatch, failure
):
    service = share.ShareService(ProjectWorkspace.open(minimal_project))
    source = {
        "token": "tok",
        "kind": "record",
        "role": "guest",
        "session_id": "s1",
        "capabilities": ["join"],
    }
    patch_share(monkeypatch, "list_shares", lambda _project: [source])

    def lookup(_token, *, kind=None):
        if failure == "lookup":
            raise KeyError("gone")
        return {"project_workspace": "\0"}

    patch_share(monkeypatch, "lookup_share", lookup)
    error = KeyError if failure == "lookup" else (KeyError, ValueError)
    with pytest.raises(error):
        service.replace_closed_record_invite("tok")


def test_a_failed_sweep_of_one_workspace_is_logged_and_skipped(tmp_path, monkeypatch, caplog):
    class Registry:
        def list_pending(self, _workspace):
            return [{"project_workspace": str(tmp_path / "missing")}]

        def finalize_unresolvable_pending(self):
            return 0

        def demote_expired_unresolvable_active(self, *, now=None):
            return 0

    patch_share(monkeypatch, "get_share_registry", Registry)
    with caplog.at_level(logging.WARNING, logger="podcast_mcp.services.collaboration.share"):
        assert share_service_base.sweep_all_pending() == 0
    assert "sweeping revoked shares of" in caplog.text


def test_guest_sanitizers_drop_values_of_the_wrong_shape():
    view = share_sanitize.sanitize_guest_project_view(
        {"render_status": "busy", "edit_boundaries": "none"}
    )
    assert view["render_status"] == "busy"
    assert view["edit_boundaries"] == []
    assert (
        share_sanitize.sanitize_guest_project_view({"edit_boundaries": ["x"]})["edit_boundaries"]
        == []
    )
    for bad in ("x", {"mtime_ns": "1", "size": 2}, {"mtime_ns": 1, "size": True}):
        event = share_sanitize.sanitize_guest_document_event({"snapshot": {"file": bad}})
        assert "file" not in event["snapshot"]


def test_frozen_session_event_blanks_host_playhead_and_selection():
    event = share_sanitize.sanitize_guest_session_event(
        {"playhead_sec": 3.0, "selection": {"start": 1}}, frozen=True
    )
    assert (event["playhead_sec"], event["selection"]) == (None, None)


def test_version_index_refuses_a_stale_revision(minimal_project):
    stale = file_revision(minimal_project)
    minimal_project.write_text(minimal_project.read_text() + "\n")
    with pytest.raises(share_playback._ReviewVersionChanged):
        share_playback._review_versions_at_revision(minimal_project, stale)


def test_frozen_link_with_no_version_serves_no_waveform_tiles(minimal_project, monkeypatch):
    row = {
        "project_workspace": str(minimal_project.parent),
        "review_version_id": "",
        "capabilities": ["view"],
    }
    patch_share(monkeypatch, "lookup_share", lambda _token, *, kind=None: row)
    patch_share(monkeypatch, "is_pinned_frozen", lambda _row: True)
    with pytest.raises(CodedError) as refused:
        share_playback.share_daw_waveform_tiles(
            "tok", ref="track:host", key="k", level=0, start=0, count=1
        )
    assert refused.value.code == frozen_review_unavailable().code


def test_audition_image_refuses_an_unknown_kind():
    with pytest.raises(ValueError, match="wave or spec"):
        share_preview.share_audition_context_image(
            "tok", start=0.0, end=1.0, track_id="host", kind="png"
        )


def test_redirect_still_presigns_when_the_lazy_upload_fails(minimal_project, monkeypatch, caplog):
    from podcast_mcp.services import media

    ws = ProjectWorkspace(minimal_project, load_project(minimal_project))
    row = {"review_version_id": "v1", "capabilities": ["play"], "expires_at": None}

    def boom(*_args):
        raise OSError("bucket down")

    patch_share(monkeypatch, "open_share_workspace", lambda _token, **_kwargs: (row, ws))
    patch_share(monkeypatch, "keeps_pinned_mix", lambda _row: True)
    monkeypatch.setattr(media, "review_version_awaits_upload", lambda *_args: True)
    patch_share(monkeypatch, "upload_review_version_to_object_store", boom)
    monkeypatch.setattr(media, "presigned_review_audio_url", lambda *_a, **_k: "https://x/v1")
    with caplog.at_level(logging.WARNING, logger="podcast_mcp.services.collaboration.share"):
        assert share_playback.resolve_share_audio_redirect("tok") == "https://x/v1"
    assert "Lazy object storage upload failed" in caplog.text


@pytest.mark.parametrize("error", [Timeout("shares.json.lock"), ShareSidecarCorruptError()])
def test_review_link_is_refused_when_its_list_fails_at_the_last_used_save(
    minimal_project, sample_wav, tmp_workspace, monkeypatch, error
):
    token = _review_share(_seed(minimal_project, sample_wav))["token"]

    def refuse(_workspace, _token):
        raise error

    patch_share(monkeypatch, "touch_share_last_used_for_workspace", refuse)
    with pytest.raises(type(error)):
        share_access.lookup_share(token, kind="review")

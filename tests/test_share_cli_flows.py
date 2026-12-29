"""Unit and CLI parity tests for ``podcast_mcp.services.collaboration.share_cli_flows``."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from podcast_mcp.cli.main import app as cli_app
from podcast_mcp.models import load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration import (
    CliShareCreateRequest,
    ListenConflictsError,
    RecordRoomCreateOutcome,
    RecordTokenCreateOutcome,
    ReviewService,
    ReviewShareCreateOutcome,
    ShareCliUsageError,
    ShareInviteNotFoundError,
    create_cli_share,
    invite_share_acl,
    revoke_project_share,
    revoke_share_acl,
)
from podcast_mcp.services.share_auth.store import reset_identity_store_for_tests
from podcast_mcp.util.coded_error import CodedKeyError, CodedValueError


def _seed_premix(minimal_project: Path, sample_wav: Path) -> ProjectWorkspace:
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    return ProjectWorkspace.open(minimal_project)


@pytest.mark.parametrize(
    ("request_factory", "match"),
    [
        (
            lambda p: CliShareCreateRequest(project=p, kind="record", listen=True),
            "--listen cannot be combined with --kind record",
        ),
        (
            lambda p: CliShareCreateRequest(project=p, kind="record", mcp_profile="review"),
            "--mcp-profile only applies with --kind review",
        ),
        (
            lambda p: CliShareCreateRequest(project=p, kind="review", land_first=True),
            "--land-first only applies with --kind record",
        ),
        (
            lambda p: CliShareCreateRequest(project=p, kind="unknown"),
            "unknown share kind",
        ),
        (
            lambda p: CliShareCreateRequest(
                project=p, kind="record", session_id="rec-1", land_first=True
            ),
            "--land-first only applies",
        ),
        (
            lambda p: CliShareCreateRequest(project=p, kind="record", with_mcp=True),
            "record links do not support",
        ),
        (
            lambda p: CliShareCreateRequest(project=p, kind="record", general_access="restricted"),
            "record links do not support",
        ),
        (
            lambda p: CliShareCreateRequest(project=p, kind="record", require_sign_in=True),
            "record links do not support",
        ),
        (
            lambda p: CliShareCreateRequest(project=p, kind="record", invite=("a@example.com",)),
            "record links do not support",
        ),
        (
            lambda p: CliShareCreateRequest(project=p, kind="record", session_id="rec-1"),
            "record re-invite requires --role",
        ),
    ],
)
def test_create_cli_share_usage_errors(
    minimal_project: Path,
    request_factory: object,
    match: str,
) -> None:
    assert callable(request_factory)
    request = request_factory(minimal_project)
    assert isinstance(request, CliShareCreateRequest)
    with pytest.raises(ShareCliUsageError, match=match):
        create_cli_share(request)


def test_create_cli_share_review_and_acl_flows(
    minimal_project: Path,
    sample_wav: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("PODCAST_SHARE_ACCOUNTS", "1")
    monkeypatch.setenv("PODCAST_SHARE_IDENTITY", str(tmp_path / "identity.sqlite"))
    reset_identity_store_for_tests()

    ws = _seed_premix(minimal_project, sample_wav)
    ver = ReviewService(ws).publish(label="v-flow")

    plain = create_cli_share(
        CliShareCreateRequest(
            project=minimal_project,
            base_url="http://relay.test",
            version=ver["id"],
        )
    )
    assert isinstance(plain, ReviewShareCreateOutcome)
    assert plain.payload["docs_role"] == "commenter"
    assert "invites" not in plain.payload

    restricted = create_cli_share(
        CliShareCreateRequest(
            project=minimal_project,
            base_url="http://relay.test",
            version=ver["id"],
            pin=True,
            role="editor",
            general_access="restricted",
            require_sign_in=True,
            invite=("alice@example.com",),
        )
    )
    assert isinstance(restricted, ReviewShareCreateOutcome)
    assert restricted.payload["general_access"] == "restricted"
    assert [row["email"] for row in restricted.payload["invites"]] == ["alice@example.com"]
    token = str(restricted.payload["token"])

    added = invite_share_acl(token, email="bob@example.com", role="viewer")
    assert added["email"] == "bob@example.com"
    assert added["role"] == "viewer"
    with pytest.raises(CodedKeyError, match="share not found"):
        invite_share_acl("no-such-link", email="bob@example.com", role="viewer")
    with pytest.raises(CodedValueError, match="unknown share role"):
        invite_share_acl(token, email="bob@example.com", role="edtor")

    revoked = revoke_share_acl(token, email="bob@example.com")
    assert revoked == {"revoked": True, "token": token, "email": "bob@example.com"}

    with pytest.raises(ShareInviteNotFoundError, match="invite not found"):
        revoke_share_acl(token, email="bob@example.com")


def test_create_cli_share_listen_conflicts(minimal_project: Path) -> None:
    with pytest.raises(ListenConflictsError):
        create_cli_share(
            CliShareCreateRequest(
                project=minimal_project,
                listen=True,
                role="editor",
            )
        )


def test_create_cli_share_record_and_revoke(minimal_project: Path) -> None:
    created = create_cli_share(
        CliShareCreateRequest(
            project=minimal_project,
            base_url="http://relay.test",
            kind="record",
        )
    )
    assert isinstance(created, RecordRoomCreateOutcome)
    session_id = str(created.room["session_id"])

    reinvited = create_cli_share(
        CliShareCreateRequest(
            project=minimal_project,
            base_url="http://relay.test",
            kind="record",
            session_id=session_id,
            role="producer",
        )
    )
    assert isinstance(reinvited, RecordTokenCreateOutcome)
    assert reinvited.row["record_role"] == "producer"

    with pytest.raises(ShareCliUsageError, match="provide exactly one of --token or --session-id"):
        revoke_project_share(minimal_project)
    with pytest.raises(ShareCliUsageError, match="provide exactly one of --token or --session-id"):
        revoke_project_share(
            minimal_project,
            token=str(reinvited.row["token"]),
            session_id=session_id,
        )

    revoked_room = revoke_project_share(minimal_project, session_id=session_id)
    assert revoked_room.get("session_id") == session_id


def test_cli_review_share_usage_exit_codes_and_output(
    minimal_project: Path,
    sample_wav: Path,
) -> None:
    runner = CliRunner()
    bad = runner.invoke(
        cli_app,
        ["review", "share", "--project", str(minimal_project), "--kind", "bogus"],
    )
    assert bad.exit_code == 2
    assert "unknown share kind" in bad.output

    bad_listen = runner.invoke(
        cli_app,
        ["review", "share", "--project", str(minimal_project), "--listen", "--kind", "record"],
    )
    assert bad_listen.exit_code == 2
    assert "--listen cannot be combined with --kind record" in bad_listen.output

    _seed_premix(minimal_project, sample_wav)
    ok = runner.invoke(
        cli_app,
        ["review", "share", "--project", str(minimal_project), "--base-url", "http://relay.test"],
    )
    assert ok.exit_code == 0, ok.output
    payload = json.loads(ok.stdout)
    assert payload["docs_role"] == "commenter"
    assert "Share URL:" in ok.stderr

"""Adversarial contract tests for central guest error projection (#1686)."""

from __future__ import annotations

import logging
import re
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from podcast_mcp.engines.room_tone_pool import RoomToneMeasuringError
from podcast_mcp.feed.resolve import FeedValueInvalidError
from podcast_mcp.gui.middleware_share_identity import ShareIdentityMiddleware
from podcast_mcp.gui.routes import auth, deps, record_share, remote_mcp, review_share
from podcast_mcp.gui.routes.deps import (
    ERROR_CODE_HEADER,
    document_conflict_error,
    guard_exception_handler,
    guard_http_error,
    project_busy_exception_handler,
    project_unreadable_exception_handler,
    project_version_exception_handler,
    room_tone_measuring_error,
    stale_workspace_exception_handler,
)
from podcast_mcp.gui.routes.guest_errors import guest_http_error, guest_ws_error
from podcast_mcp.models.episode import ProjectUnreadableError
from podcast_mcp.models.project_format import (
    ProjectVersionNewerError,
    ProjectVersionUnsupportedError,
)
from podcast_mcp.services.app import WorkspaceQuiescingError
from podcast_mcp.services.document_sync import DocumentConflictError
from podcast_mcp.services.media import TranscriptContextBusyError
from podcast_mcp.services.remote_mcp.protocol import _tool_failure
from podcast_mcp.services.session_sync import AuthzDecision
from podcast_mcp.services.share_auth import flows as share_auth_flows
from podcast_mcp.services.share_auth.store import ShareIdentityStore
from podcast_mcp.util.coded_error import (
    _GUEST_MESSAGES,
    GENERIC_GUEST_MESSAGE,
    AccessDeniedError,
    CodedValueError,
    GuardRefusal,
    SignInRequiredError,
    UnknownShareError,
    guest_message_for_code,
)
from podcast_mcp.util.project_state import PROJECT_BUSY_CODE
from podcast_mcp.util.redact import mentions_host_path
from podcast_mcp.util.tool_refusal import ToolRefusal, tool_refusal
from podcast_mcp.util.workspace_admission import StaleWorkspaceError, WorkspaceAuthorityError
from podcast_mcp.util.workspace_paths import SourceCancelledError, SourceReleasedError

SECRET_WITH_PATH = "SECRET_HOST_DIAG_9f3a /Users/host/private/secret.wav"
SECRET_NO_PATH = "SECRET_HOST_DIAG_NO_PATH_9f3a"
SECRETS = [SECRET_WITH_PATH, SECRET_NO_PATH]

_FORBIDDEN_EXCEPTION_RE = re.compile(
    r"\b(?:Traceback|ValueError|KeyError|RuntimeError|PermissionError|FileNotFoundError|Exception)\b"
)


def test_guest_message_table_entries_are_safe_actionable_and_path_free() -> None:
    for code, message in [("__generic__", GENERIC_GUEST_MESSAGE), *_GUEST_MESSAGES.items()]:
        assert isinstance(message, str)
        assert message.strip() == message and message, f"empty guest message for {code}"
        assert not mentions_host_path(message), f"host path detected in {code}: {message!r}"
        assert not _FORBIDDEN_EXCEPTION_RE.search(message), (
            f"raw exception/traceback wording in {code}: {message!r}"
        )

    for required_code in (
        "feed_value_invalid",
        "rerender_not_allowed",
        "oauth_provider_unavailable",
        "oauth_provider_error",
        "passkey_invalid",
        "sign_in_required",
        "passkey_registration_challenge_invalid",
        "passkey_authentication_challenge_invalid",
        "passkey_signature_required",
        "passkey_verification_unavailable",
        "chapter_title_required",
        "chapter_time_taken",
        "source_cancelled",
    ):
        assert required_code in _GUEST_MESSAGES
        assert guest_message_for_code(required_code) != GENERIC_GUEST_MESSAGE


def _assert_no_secret(text: str, secret: str) -> None:
    assert secret not in text
    assert "SECRET_HOST_DIAG" not in text
    assert "/Users/host" not in text


@pytest.mark.parametrize("secret", SECRETS, ids=["with-path", "no-path"])
def test_coded_value_and_feed_errors_never_leak_on_guest_surfaces(secret: str) -> None:
    logger = logging.getLogger("test_guest_error_contract")
    cases = [
        (
            CodedValueError(secret, code="track_not_found"),
            guest_message_for_code("track_not_found"),
        ),
        (CodedValueError(secret, code="unregistered_code_9f3a"), GENERIC_GUEST_MESSAGE),
        (FeedValueInvalidError(secret), guest_message_for_code("feed_value_invalid")),
    ]
    for exc, expected_guest in cases:
        assert str(exc) == secret
        assert tool_refusal(exc, for_guest=False) == ToolRefusal(secret, exc.code)
        assert exc.guest_message() == expected_guest
        assert tool_refusal(exc, for_guest=True) == ToolRefusal(expected_guest, exc.code)

        http_exc = guest_http_error(exc, logger=logger, operation="probe")
        assert http_exc.detail == expected_guest
        _assert_no_secret(str(http_exc.detail), secret)

        ws_exc = guest_ws_error(exc, logger=logger, operation="probe")
        assert ws_exc.detail == expected_guest
        _assert_no_secret(ws_exc.detail, secret)

        mcp_err = _tool_failure(1, "probe", exc)["result"]
        assert mcp_err["content"][0]["text"] == expected_guest
        assert mcp_err["structuredContent"]["error"] == expected_guest
        _assert_no_secret(str(mcp_err), secret)


@pytest.mark.parametrize("secret", SECRETS, ids=["with-path", "no-path"])
def test_guard_refusals_never_leak_on_guest_routes_middleware_or_mcp(
    secret: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    for exc in (
        SignInRequiredError(secret),
        AccessDeniedError(secret, code="authz_denied"),
        AccessDeniedError(secret, code="share_acl_denied"),
        UnknownShareError(secret, code="share_not_found"),
    ):
        projected = guard_http_error(exc)
        _assert_no_secret(str(projected.detail), secret)
        expected = guest_message_for_code(exc.code)
        if isinstance(exc, SignInRequiredError):
            assert projected.status_code == 401
            assert projected.detail["message"] == expected
        else:
            assert projected.detail == expected

    # Middleware: SignInRequiredError and AccessDeniedError
    monkeypatch.setattr(
        "podcast_mcp.gui.middleware_share_identity.lookup_share",
        lambda _token, kind=None: {"token": "tok"},
    )
    app = FastAPI()
    app.add_middleware(ShareIdentityMiddleware)

    @app.get("/api/review/{token}/daw/project")
    def _ok_review() -> dict[str, bool]:
        return {"ok": True}

    client = TestClient(app)
    for err in (
        SignInRequiredError(secret),
        AccessDeniedError(secret, code="share_acl_denied"),
    ):
        monkeypatch.setattr(
            "podcast_mcp.gui.middleware_share_identity.require_share_access",
            lambda _req, _row, e=err: (_ for _ in ()).throw(e),
        )
        res = client.get("/api/review/tok/daw/project")
        _assert_no_secret(res.text, secret)
        assert res.headers[ERROR_CODE_HEADER] == err.code

    # Guest route guard_exception_handler (both relayed and direct)
    review_app = FastAPI()
    review_app.add_exception_handler(GuardRefusal, guard_exception_handler)
    review_app.include_router(review_share.router)
    review_app.include_router(remote_mcp.router)
    monkeypatch.setattr(
        review_share,
        "_check_token",
        lambda _token: (_ for _ in ()).throw(UnknownShareError(secret, code="share_not_found")),
    )
    review_client = TestClient(review_app)
    for headers in ({}, {"X-Sharecut-Relayed": "1"}):
        res = review_client.get("/api/review/tok/daw/project", headers=headers)
        assert res.status_code == 404
        assert res.json() == {"detail": guest_message_for_code("share_not_found")}
        _assert_no_secret(res.text, secret)

    # Remote MCP preflight
    monkeypatch.setattr(
        remote_mcp,
        "share_allows_mcp",
        lambda _token: (_ for _ in ()).throw(KeyError(secret)),
    )
    mcp_res = review_client.post(
        "/mcp/tok/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"}
    )
    assert mcp_res.status_code == 404
    assert mcp_res.json() == {"detail": guest_message_for_code("share_not_found")}
    _assert_no_secret(mcp_res.text, secret)

    monkeypatch.setattr(remote_mcp, "share_allows_mcp", lambda _token: False)
    mcp_denied = review_client.post(
        "/mcp/tok/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize"}
    )
    assert mcp_denied.status_code == 403
    assert mcp_denied.json() == {"detail": guest_message_for_code("share_capability_required")}

    # Host guard refusal without path preserves host diagnostic when for_guest=False
    host_only = guard_http_error(
        AccessDeniedError(SECRET_NO_PATH, code="authz_denied"), for_guest=False
    )
    assert host_only.detail == SECRET_NO_PATH


@pytest.mark.parametrize("secret", SECRETS, ids=["with-path", "no-path"])
def test_room_tone_measuring_is_projected_for_guests_and_preserved_for_host(
    secret: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    logger = logging.getLogger("test_guest_error_contract")
    exc = RoomToneMeasuringError(secret)

    guest_direct = guest_http_error(exc, logger=logger, operation="pending preview")
    assert guest_direct.status_code == 503
    assert guest_direct.detail == guest_message_for_code("room_tone_measuring")
    assert guest_direct.headers is not None
    assert guest_direct.headers[ERROR_CODE_HEADER] == "room_tone_measuring"
    assert guest_direct.headers["Cache-Control"] == "no-store"
    assert "Retry-After" in guest_direct.headers
    _assert_no_secret(str(guest_direct.detail), secret)

    host_direct = room_tone_measuring_error(exc)
    assert host_direct.status_code == 503
    assert host_direct.detail == secret

    @contextmanager
    def _noop_op(_token: str):
        yield SimpleNamespace(path=None)

    monkeypatch.setattr(review_share, "_review_media_operation", _noop_op)
    monkeypatch.setattr(
        review_share,
        "share_pending_preview_wav_cached",
        lambda *_a, **_k: (_ for _ in ()).throw(RoomToneMeasuringError(secret)),
    )
    app = FastAPI()
    app.include_router(review_share.router)
    res = TestClient(app).get("/api/review/tok/daw/pending-preview?edit_id=e1")
    assert res.status_code == 503
    assert res.headers[ERROR_CODE_HEADER] == "room_tone_measuring"
    assert res.headers["Cache-Control"] == "no-store"
    assert "Retry-After" in res.headers
    assert res.json() == {"detail": guest_message_for_code("room_tone_measuring")}
    _assert_no_secret(res.text, secret)


@pytest.mark.parametrize("secret", SECRETS, ids=["with-path", "no-path"])
def test_app_wide_handlers_protect_guests_and_preserve_host_diagnostics(secret: str) -> None:
    cases = [
        (TranscriptContextBusyError(secret), 503, PROJECT_BUSY_CODE),
        (WorkspaceQuiescingError(secret), 503, PROJECT_BUSY_CODE),
        (ProjectUnreadableError(secret), 500, "project_unreadable"),
        (WorkspaceAuthorityError(secret, code="project_unreadable"), 500, "project_unreadable"),
        (StaleWorkspaceError(secret, code="project_not_found"), 404, "project_not_found"),
        (ProjectVersionNewerError(secret), 400, "project_version_newer"),
        (ProjectVersionUnsupportedError(secret), 400, "project_version_unsupported"),
    ]
    for exc, expected_status, expected_code in cases:
        app = FastAPI()
        app.add_exception_handler(TranscriptContextBusyError, project_busy_exception_handler)
        app.add_exception_handler(WorkspaceQuiescingError, project_busy_exception_handler)
        app.add_exception_handler(ProjectUnreadableError, project_unreadable_exception_handler)
        app.add_exception_handler(WorkspaceAuthorityError, project_unreadable_exception_handler)
        app.add_exception_handler(StaleWorkspaceError, stale_workspace_exception_handler)
        app.add_exception_handler(ProjectVersionNewerError, project_version_exception_handler)
        app.add_exception_handler(ProjectVersionUnsupportedError, project_version_exception_handler)

        def _make_probe(err: Exception):
            def _probe() -> None:
                raise err

            return _probe

        app.add_api_route("/api/host-probe", _make_probe(exc), methods=["GET"])
        app.add_api_route("/api/review/{token}/probe", _make_probe(exc), methods=["GET"])

        client = TestClient(app, client=("127.0.0.1", 50000), raise_server_exceptions=False)

        host_res = client.get("/api/host-probe")
        assert host_res.status_code == expected_status
        assert host_res.headers[ERROR_CODE_HEADER] == expected_code
        assert host_res.json() == {"detail": secret}

        relayed_res = client.get("/api/host-probe", headers={"X-Sharecut-Relayed": "1"})
        assert relayed_res.status_code == expected_status
        assert relayed_res.headers[ERROR_CODE_HEADER] == expected_code
        assert relayed_res.headers["Cache-Control"] == "no-store"
        assert relayed_res.json() == {"detail": guest_message_for_code(expected_code)}
        _assert_no_secret(relayed_res.text, secret)

        guest_path_res = client.get("/api/review/tok/probe")
        assert guest_path_res.status_code == expected_status
        assert guest_path_res.headers[ERROR_CODE_HEADER] == expected_code
        assert guest_path_res.json() == {"detail": guest_message_for_code(expected_code)}
        _assert_no_secret(guest_path_res.text, secret)


@pytest.mark.parametrize("secret", SECRETS, ids=["with-path", "no-path"])
def test_a_fetch_cancelled_through_the_link_tells_its_guest_to_press_play(secret: str) -> None:
    app = FastAPI()
    app.add_exception_handler(SourceReleasedError, deps.source_released_exception_handler)

    def probe() -> None:
        raise SourceCancelledError(secret)

    app.add_api_route("/api/host-probe", probe, methods=["GET"])
    app.add_api_route("/api/review/{token}/probe", probe, methods=["GET"])
    client = TestClient(app, client=("127.0.0.1", 50000), raise_server_exceptions=False)

    guest = client.get("/api/review/tok/probe")
    host = client.get("/api/host-probe")

    assert (guest.status_code, guest.headers[ERROR_CODE_HEADER]) == (404, "source_cancelled")
    assert guest.json() == {"detail": guest_message_for_code("source_cancelled")}
    assert "Press Play" in guest.json()["detail"]
    _assert_no_secret(guest.text, secret)
    assert (host.status_code, host.headers[ERROR_CODE_HEADER]) == (404, "source_cancelled")
    assert host.json() == {"detail": secret}


@pytest.mark.parametrize("secret", SECRETS, ids=["with-path", "no-path"])
def test_auth_routes_never_leak_exception_text_or_query_error(
    secret: str, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = ShareIdentityStore(tmp_path / "identity.sqlite")
    try:
        user = store.create_or_get_email_user("guest@example.com", email_verified=True)
        session = store.create_session(user["id"])
        monkeypatch.setattr(auth, "get_identity_store", lambda: store)
        monkeypatch.setattr(
            share_auth_flows,
            "authorization_url",
            lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError(secret)),
        )
        monkeypatch.setattr(
            share_auth_flows,
            "finish_registration",
            lambda *_a, **_k: (_ for _ in ()).throw(ValueError(secret)),
        )
        monkeypatch.setattr(
            share_auth_flows,
            "finish_authentication",
            lambda *_a, **_k: (_ for _ in ()).throw(
                CodedValueError(secret, code="passkey_authentication_challenge_invalid")
            ),
        )
        app = FastAPI()
        app.include_router(auth.router)
        client = TestClient(app)

        start = client.get("/auth/login/google", follow_redirects=False)
        assert start.status_code == 503
        assert start.headers[ERROR_CODE_HEADER] == "oauth_provider_unavailable"
        assert start.json() == {"detail": guest_message_for_code("oauth_provider_unavailable")}
        _assert_no_secret(start.text, secret)

        callback = client.get("/auth/callback/google", params={"error": secret})
        assert callback.status_code == 400
        assert callback.headers[ERROR_CODE_HEADER] == "oauth_provider_error"
        assert callback.json() == {"detail": guest_message_for_code("oauth_provider_error")}
        _assert_no_secret(callback.text, secret)

        client.cookies.set(deps.SESSION_COOKIE, session)
        from podcast_mcp.services.share_auth import SESSION_COOKIE as SHARE_SESSION_COOKIE

        client.cookies.set(SHARE_SESSION_COOKIE, session)
        reg_finish = client.post(
            "/auth/passkey/register/finish",
            json={"credential_id": "c1", "public_key_b64": "k", "challenge": "ch"},
        )
        assert reg_finish.status_code == 400
        assert reg_finish.headers[ERROR_CODE_HEADER] == "passkey_invalid"
        assert reg_finish.json() == {"detail": guest_message_for_code("passkey_invalid")}
        _assert_no_secret(reg_finish.text, secret)

        login_finish = client.post(
            "/auth/passkey/login/finish",
            json={"credential_id": "c1", "challenge": "ch"},
        )
        assert login_finish.status_code == 400
        assert login_finish.headers[ERROR_CODE_HEADER] == "passkey_authentication_challenge_invalid"
        assert login_finish.json() == {
            "detail": guest_message_for_code("passkey_authentication_challenge_invalid")
        }
        _assert_no_secret(login_finish.text, secret)
    finally:
        store.close()


@pytest.mark.parametrize("secret", SECRETS, ids=["with-path", "no-path"])
@pytest.mark.asyncio
async def test_review_rerender_conflict_and_ws_denial_and_close_reasons(
    secret: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # DocumentConflictError helper separates guest and host
    conflict = DocumentConflictError(secret, code="history_stale")
    assert document_conflict_error(conflict, for_guest=True).detail == {
        "detail": guest_message_for_code("history_stale"),
        "conflict": True,
    }
    assert document_conflict_error(conflict, for_guest=False).detail == {
        "detail": secret,
        "conflict": True,
    }

    # review_share rerender_not_allowed uses approved copy
    @contextmanager
    def _noop_op(_token: str):
        yield SimpleNamespace(path=None)

    monkeypatch.setattr(review_share, "_review_media_operation", _noop_op)
    app = FastAPI()
    app.include_router(review_share.router)
    rerender = TestClient(app).get("/api/review/tok/daw/audio", params={"rerender": "true"})
    assert rerender.status_code == 403
    assert rerender.headers[ERROR_CODE_HEADER] == "rerender_not_allowed"
    assert rerender.json() == {"detail": guest_message_for_code("rerender_not_allowed")}

    # _review_ws_denial never leaks decision.reason or hardcoded auth text
    ws = SimpleNamespace(headers={}, cookies={})
    monkeypatch.setattr(
        review_share,
        "authorize_share_token",
        lambda **_k: AuthzDecision(False, secret),
    )
    denial = review_share._review_ws_denial(ws, "tok", {"token": "other"}, admission=True)
    assert denial is not None
    assert denial.code == 4403
    assert denial.reason == guest_message_for_code("share_token_mismatch")
    assert len(denial.reason.encode("utf-8")) <= 123
    _assert_no_secret(denial.reason, secret)

    monkeypatch.setattr(
        review_share,
        "authorize_share_token",
        lambda **_k: AuthzDecision(True, "ok"),
    )
    monkeypatch.setattr(review_share, "access_required", lambda _row: True)
    monkeypatch.setattr(review_share, "guest_restricted_origin_allowed", lambda _o: True)
    monkeypatch.setattr(review_share, "_restricted_principal_ok", lambda _w, _t: False)
    adm_denial = review_share._review_ws_denial(
        ws, "tok", {"token": "tok", "capabilities": ["view"]}, admission=True
    )
    assert adm_denial is not None
    assert (adm_denial.code, adm_denial.reason) == (
        4401,
        guest_message_for_code("authentication_required"),
    )
    recheck_denial = review_share._review_ws_denial(
        ws, "tok", {"token": "tok", "capabilities": ["view"]}, admission=False
    )
    assert recheck_denial is not None
    assert (recheck_denial.code, recheck_denial.reason) == (
        4403,
        guest_message_for_code("authz_denied"),
    )

    # Fallback websocket.close when guard is None uses bounded failure.close_reason
    async def _fake_share_row(_ws, _token, *, kind):
        return {
            "id": "s1",
            "token": "tok",
            "kind": kind,
            "capabilities": ["view", "monitor"],
            "role": "guest",
            "session_id": "sess1",
        }

    long_err = CodedValueError("é" * 100 + " " + secret, code="unregistered_long_code")

    class _DummyConn:
        async def start(self, *_a, **_k):
            raise long_err

        def release(self) -> None:
            pass

        async def stop_tasks(self) -> None:
            pass

    async def _fake_admit(*_a, **_k):
        return _DummyConn()

    dummy_ws_proj = SimpleNamespace(
        project=SimpleNamespace(workspace_path=lambda: Path(".")),
    )

    class _DummyParticipant:
        def __init__(self, *args, **kwargs) -> None:
            pass

        def register(self, *_a, **_k) -> None:
            pass

        async def run_in_threadpool(self, *_a, **_k):
            raise long_err

        async def close_for_drain(self, *_a, **_k) -> None:
            pass

        async def wait_in_flight(self) -> None:
            pass

        def can_cleanup_presence(self) -> bool:
            return False

        def mark_drained(self) -> None:
            pass

    for mod, handler, kwargs in (
        (review_share, review_share.daw_ws, {"token": "tok"}),
        (record_share, record_share.record_ws, {"token": "tok"}),
    ):
        monkeypatch.setattr(mod, "guest_ws_share_row", _fake_share_row)
        monkeypatch.setattr(mod, "admit_guest_ws", _fake_admit)
        monkeypatch.setattr(mod, "WsQuiesceParticipant", _DummyParticipant)
        if mod is review_share:
            monkeypatch.setattr(
                mod,
                "_resolve_review_ws",
                lambda *_a, **_k: (
                    {"id": "s1", "token": "tok", "capabilities": ["view"]},
                    dummy_ws_proj,
                ),
            )
        else:
            monkeypatch.setattr(
                mod,
                "open_share_workspace",
                lambda *_a, **_k: (
                    {
                        "id": "s1",
                        "token": "tok",
                        "capabilities": ["monitor"],
                        "role": "guest",
                        "session_id": "sess1",
                    },
                    dummy_ws_proj,
                ),
            )
        closed: list[tuple[int, str]] = []

        async def _fake_close(
            code: int, reason: str, *, sink: list[tuple[int, str]] = closed
        ) -> None:
            sink.append((code, reason))

        fake_ws = SimpleNamespace(
            application_state=review_share.WebSocketState.CONNECTED,
            close=AsyncMock(side_effect=_fake_close),
            headers={},
            cookies={},
        )
        await handler(fake_ws, **kwargs)
        assert len(closed) == 1
        close_code, close_reason = closed[0]
        assert close_code == 4403
        assert len(close_reason.encode("utf-8")) <= 123
        _assert_no_secret(close_reason, secret)

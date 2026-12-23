"""The host's Cloudflare Realtime SFU client, against a stand-in API (#6557)."""

from __future__ import annotations

import http.client
import http.server
import json
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from podcast_mcp.config.live_media import LiveMediaConfig
from podcast_mcp.config.runtime import configured_secrets
from podcast_mcp.services.collaboration import sfu_cloudflare
from podcast_mcp.services.collaboration.sfu_cloudflare import (
    CLOUDFLARE_SFU_BASE,
    MAX_TRACKS_PER_REQUEST,
    REFUSED_CODE,
    UNAVAILABLE_CODE,
    CloudflareSfu,
    _default_transport,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.redact import redact_secrets

MAX_REPLY_BYTES = sfu_cloudflare._MAX_BODY_BYTES

_APP = "0123456789abcdef0123456789abcdef"
_SECRET = "app-secret-value"
_CONFIG = LiveMediaConfig(
    provider="cloudflare", cloudflare_app_id=_APP, cloudflare_app_secret=_SECRET
)


class FakeSfu:
    """Records calls and answers each with the next queued (status, json) pair."""

    def __init__(self, *replies: tuple[int, Any]) -> None:
        self.replies = list(replies)
        self.calls: list[tuple[str, str, dict[str, str], Any]] = []

    def __call__(
        self, method: str, url: str, headers: Mapping[str, str], body: bytes | None
    ) -> tuple[int, bytes]:
        self.calls.append((method, url, dict(headers), json.loads(body) if body else None))
        status, payload = self.replies.pop(0)
        raw = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        return status, raw


def _sfu(*replies: tuple[int, Any]) -> tuple[CloudflareSfu, FakeSfu]:
    fake = FakeSfu(*replies)
    return CloudflareSfu(_CONFIG, transport=fake), fake


def test_a_session_is_created_with_the_secret_kept_server_side() -> None:
    sfu, fake = _sfu((201, {"sessionId": "sess_A"}))

    assert sfu.new_session() == "sess_A"

    method, url, headers, body = fake.calls[0]
    assert (method, url, body) == ("POST", f"{CLOUDFLARE_SFU_BASE}/apps/{_APP}/sessions/new", None)
    assert headers["Authorization"] == f"Bearer {_SECRET}"
    assert _SECRET not in repr(sfu)


def test_publishing_sends_the_offer_and_returns_the_answer() -> None:
    sfu, fake = _sfu(
        (
            200,
            {
                "requiresImmediateRenegotiation": False,
                "sessionDescription": {"type": "answer", "sdp": "v=0 answer"},
                "tracks": [
                    {"mid": "0", "trackName": "maya-mic"},
                    {"mid": "1", "trackName": "maya-cam"},
                ],
            },
        )
    )

    result = sfu.push_tracks(
        "sess_A",
        "v=0 offer",
        [{"mid": "0", "track_name": "maya-mic"}, {"mid": "1", "track_name": "maya-cam"}],
    )

    assert (result.sdp_type, result.sdp, result.requires_renegotiation) == (
        "answer",
        "v=0 answer",
        False,
    )
    assert [t.track_name for t in result.tracks] == ["maya-mic", "maya-cam"]
    _, url, _, body = fake.calls[0]
    assert url.endswith("/sessions/sess_A/tracks/new")
    assert body == {
        "sessionDescription": {"type": "offer", "sdp": "v=0 offer"},
        "tracks": [
            {"location": "local", "mid": "0", "trackName": "maya-mic"},
            {"location": "local", "mid": "1", "trackName": "maya-cam"},
        ],
    }


def test_receiving_pulls_by_publisher_session_and_then_answers_the_offer() -> None:
    sfu, fake = _sfu(
        (
            200,
            {
                "requiresImmediateRenegotiation": True,
                "sessionDescription": {"type": "offer", "sdp": "v=0 sfu offer"},
                "tracks": [{"mid": "4", "trackName": "maya-cam", "sessionId": "sess_A"}],
            },
        ),
        (200, {}),
    )

    pulled = sfu.pull_tracks(
        "sess_B", [{"session_id": "sess_A", "track_name": "maya-cam"}], preferred_rid="h"
    )
    sfu.renegotiate("sess_B", "v=0 browser answer")

    assert (pulled.sdp_type, pulled.requires_renegotiation) == ("offer", True)
    assert pulled.tracks[0].session_id == "sess_A"
    assert fake.calls[0][3] == {
        "tracks": [
            {
                "location": "remote",
                "sessionId": "sess_A",
                "trackName": "maya-cam",
                "simulcast": {"preferredRid": "h"},
            }
        ]
    }
    method, url, _, body = fake.calls[1]
    assert (method, url.rsplit("/apps/", 1)[1]) == ("PUT", f"{_APP}/sessions/sess_B/renegotiate")
    assert body == {"sessionDescription": {"type": "answer", "sdp": "v=0 browser answer"}}


def test_layer_switch_and_close_use_the_update_and_close_calls() -> None:
    sfu, fake = _sfu((200, {"tracks": [{"mid": "4"}]}), (200, {"tracks": [{"mid": "4"}]}))

    sfu.set_layer("sess_B", "4", "q")
    sfu.close_tracks("sess_B", ["4"])
    sfu.close_tracks("sess_B", [])  # nothing to close: no call

    assert [(c[0], c[1].rsplit("/", 2)[-2:], c[3]) for c in fake.calls] == [
        (
            "PUT",
            ["tracks", "update"],
            {"tracks": [{"mid": "4", "simulcast": {"preferredRid": "q"}}]},
        ),
        ("PUT", ["tracks", "close"], {"tracks": [{"mid": "4"}], "force": True}),
    ]


def test_a_per_track_failure_inside_a_200_reply_is_a_refusal() -> None:
    sfu, _ = _sfu(
        (
            200,
            {
                "sessionDescription": {"type": "offer", "sdp": "v=0"},
                "tracks": [{"trackName": "gone-cam", "errorCode": "not_found_track_error"}],
            },
        )
    )
    with pytest.raises(CodedValueError) as refused:
        sfu.pull_tracks("sess_B", [{"session_id": "sess_A", "track_name": "gone-cam"}])
    assert refused.value.code == REFUSED_CODE
    assert "not_found_track_error" in str(refused.value)


@pytest.mark.parametrize(
    ("status", "payload", "code"),
    [
        (401, {"errorCode": "unauthorized"}, UNAVAILABLE_CODE),
        (503, {}, UNAVAILABLE_CODE),
        (200, b"<html>", UNAVAILABLE_CODE),
        (200, [1, 2], UNAVAILABLE_CODE),
        (200, {"errorCode": "session_error"}, REFUSED_CODE),
        (400, {"errorCode": "invalid_params"}, REFUSED_CODE),
        (201, {}, UNAVAILABLE_CODE),  # no session id
        (201, {"sessionId": "../other-app"}, REFUSED_CODE),
        (307, b"", UNAVAILABLE_CODE),  # a refused redirect is no answer
        (403, b"<html>denied</html>", UNAVAILABLE_CODE),
        (404, b"<html>not found</html>", REFUSED_CODE),
        (204, b"x" * (MAX_REPLY_BYTES + 1), UNAVAILABLE_CODE),
    ],
)
def test_server_failures_say_unavailable_and_refusals_say_refused(
    status: int, payload: Any, code: str
) -> None:
    sfu, _ = _sfu((status, payload))
    with pytest.raises(CodedValueError) as failed:
        sfu.new_session()
    assert failed.value.code == code
    assert _SECRET not in str(failed.value)


@pytest.mark.parametrize(
    "error", [OSError("network down"), http.client.IncompleteRead(b"half", 10)]
)
def test_no_connection_is_unavailable(error: Exception) -> None:
    def broken(*_args: object) -> tuple[int, bytes]:
        raise error

    with pytest.raises(CodedValueError) as failed:
        CloudflareSfu(_CONFIG, transport=broken).new_session()
    assert failed.value.code == UNAVAILABLE_CODE


def test_the_real_transport_does_not_follow_a_redirect() -> None:
    seen: list[str] = []

    class Redirect(http.server.BaseHTTPRequestHandler):
        def do_PUT(self) -> None:
            seen.append(self.path)
            self.send_response(307)
            self.send_header("Location", "/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_args: object) -> None:
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Redirect)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/renegotiate"
        status, _ = _default_transport("PUT", url, {"Authorization": "Bearer x"}, b"{}")
    finally:
        server.shutdown()
        server.server_close()
    assert status == 307
    assert seen == ["/renegotiate"]  # the secret went to one URL only


def test_the_app_secret_is_a_configured_secret_and_is_masked_in_logs(tmp_path: Path) -> None:
    path = tmp_path / "relay.yaml"
    path.write_text(
        f"live_media:\n  provider: cloudflare\n  cloudflare_app_id: {_APP}\n"
        "  cloudflare_app_secret: yaml-sfu-secret-0123456789\n",
        encoding="utf-8",
    )
    found = set(
        configured_secrets(path, environ={"PODCAST_CLOUDFLARE_SFU_APP_SECRET": "env-sfu-secret-99"})
    )
    assert {"yaml-sfu-secret-0123456789", "env-sfu-secret-99"} <= found
    # A key-value line is masked even when the value is not a configured secret (rotated, short).
    for line in ("cloudflare_app_secret: oldkey", '{"PODCAST_CLOUDFLARE_SFU_APP_SECRET": "short"}'):
        assert "oldkey" not in redact_secrets(line) and "short" not in redact_secrets(line)


def test_bad_ids_and_track_counts_never_reach_the_server() -> None:
    sfu, fake = _sfu()
    with pytest.raises(CodedValueError, match="malformed session id"):
        sfu.renegotiate("a/../b", "v=0")
    with pytest.raises(CodedValueError, match="no tracks"):
        sfu.push_tracks("sess_A", "v=0", [])
    many = [{"mid": str(i), "track_name": f"t{i}"} for i in range(MAX_TRACKS_PER_REQUEST + 1)]
    with pytest.raises(CodedValueError, match="more than 64"):
        sfu.push_tracks("sess_A", "v=0", many)  # type: ignore[arg-type]
    assert fake.calls == []


def test_a_room_without_a_media_server_has_no_client() -> None:
    with pytest.raises(CodedValueError) as refused:
        CloudflareSfu(LiveMediaConfig())
    assert refused.value.code == UNAVAILABLE_CODE


@pytest.mark.parametrize("status", [301, 307, 308, 101])
def test_a_redirect_never_reads_as_a_change_that_was_applied(status: int) -> None:
    sfu, _ = _sfu((status, b""))
    with pytest.raises(CodedValueError) as failed:
        sfu.renegotiate("sess_B", "v=0 answer")
    assert failed.value.code == UNAVAILABLE_CODE

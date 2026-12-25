"""Cloudflare Realtime SFU client: the host's side of a record room's media server (#6557).

The host holds the app secret and makes every call for each person in the room, so no guest
ever sees a media server credential (``docs/record-sfu.md``). Calls follow Cloudflare's
Realtime SFU HTTPS API: a session per person, local tracks pushed with the browser's offer,
remote tracks pulled by the publisher's session id and track name, then a renegotiation.

The HTTP transport is injected so tests run against a stand-in; the default refuses
redirects (the Bearer secret must never follow one) and caps the response size.
"""

from __future__ import annotations

import http.client
import json
import logging
import re
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import IO, Any, Literal

from typing_extensions import TypedDict

from podcast_mcp.config.live_media import LiveMediaConfig
from podcast_mcp.util.asset_sources import https_context
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.ws_limits import RECORD_LIVE_FRAME_MAX_BYTES

log = logging.getLogger(__name__)

CLOUDFLARE_SFU_BASE = "https://rtc.live.cloudflare.com/v1"
_TIMEOUT_SEC = 5.0
# Cloudflare takes at most 64 tracks in one request.
MAX_TRACKS_PER_REQUEST = 64
# A reply's session description goes back to the browser in a Live reply, so it may be as large
# as a browser's (JSON-escaped, in a Live frame's bound); each track's entry adds well under
# 512 bytes.
_MAX_BODY_BYTES = RECORD_LIVE_FRAME_MAX_BYTES + MAX_TRACKS_PER_REQUEST * 512
_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,128}$")

# (method, url, headers, body) -> (status, body bytes)
SfuTransport = Callable[[str, str, Mapping[str, str], bytes | None], tuple[int, bytes]]

UNAVAILABLE_CODE = "live_media_unavailable"
REFUSED_CODE = "live_media_refused"


class LocalTrack(TypedDict):
    """A track this person publishes: the transceiver's ``mid`` and a room-unique name."""

    mid: str
    track_name: str


class RemoteTrack(TypedDict):
    """Another person's published track to receive."""

    session_id: str
    track_name: str


@dataclass(frozen=True)
class TrackResult:
    mid: str
    track_name: str
    session_id: str | None = None


@dataclass(frozen=True)
class TracksResult:
    """What a push or pull returned: the SFU's SDP and the tracks it set up."""

    sdp_type: Literal["offer", "answer"] | None
    sdp: str | None
    requires_renegotiation: bool
    tracks: tuple[TrackResult, ...] = field(default_factory=tuple)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse redirects so the app secret is never sent to another origin."""

    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: IO[bytes],
        code: int,
        msg: str,
        headers: http.client.HTTPMessage,
        newurl: str,
    ) -> urllib.request.Request | None:
        raise urllib.error.HTTPError(
            req.full_url, code, "redirects are not permitted for the media server", headers, None
        )


def _default_transport(
    method: str, url: str, headers: Mapping[str, str], body: bytes | None
) -> tuple[int, bytes]:
    request = urllib.request.Request(url, data=body, method=method, headers=dict(headers))
    opener = urllib.request.build_opener(
        urllib.request.HTTPSHandler(context=https_context()), _NoRedirectHandler()
    )
    try:
        with opener.open(request, timeout=_TIMEOUT_SEC) as response:
            return response.status, response.read(_MAX_BODY_BYTES + 1)
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read(_MAX_BODY_BYTES + 1) if exc.fp is not None else b""


def _unavailable(detail: str) -> CodedValueError:
    return CodedValueError(
        f"The media server for live video and audio is unavailable ({detail}).",
        code=UNAVAILABLE_CODE,
    )


def _refused(detail: str) -> CodedValueError:
    return CodedValueError(
        f"The media server refused the live video and audio request ({detail}).",
        code=REFUSED_CODE,
    )


def _checked_id(kind: str, value: str) -> str:
    if not _ID_RE.match(value):
        raise _refused(f"malformed {kind}")
    return value


class CloudflareSfu:
    """Calls Cloudflare's Realtime SFU for one configured app."""

    def __init__(self, config: LiveMediaConfig, *, transport: SfuTransport | None = None):
        if not config.uses_media_server:
            raise CodedValueError(
                "No media server is set up for live video and audio.", code=UNAVAILABLE_CODE
            )
        self._app_id = _checked_id("app id", config.cloudflare_app_id)
        self._secret = config.cloudflare_app_secret
        self._transport = transport or _default_transport

    def __repr__(self) -> str:
        return f"CloudflareSfu(app_id={self._app_id!r})"

    # --- HTTP -------------------------------------------------------------------------------

    def _call(self, method: str, path: str, payload: Mapping[str, Any] | None) -> Mapping[str, Any]:
        url = f"{CLOUDFLARE_SFU_BASE}/apps/{self._app_id}/{path}"
        headers = {"Authorization": f"Bearer {self._secret}"}
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload).encode("utf-8")
        try:
            status, raw = self._transport(method, url, headers, body)
        except (OSError, urllib.error.URLError, http.client.HTTPException) as exc:
            log.warning("Media server call failed: %s", type(exc).__name__)
            raise _unavailable("no connection") from exc
        if status in (401, 403):
            raise _unavailable("the app id or secret was not accepted")
        if status >= 500 or status < 200 or 300 <= status < 400:
            # A redirect is refused (the secret never follows one), so it is no answer.
            raise _unavailable(f"HTTP {status}")
        if len(raw) > _MAX_BODY_BYTES:
            raise _unavailable("reply too large")
        try:
            data = json.loads(raw.decode("utf-8")) if raw else {}
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            if status >= 400:
                raise _refused(f"HTTP {status}") from exc
            raise _unavailable(f"unreadable reply, HTTP {status}") from exc
        if not isinstance(data, dict):
            raise _unavailable(f"unexpected reply, HTTP {status}")
        error_code = data.get("errorCode")
        if error_code == "unauthorized":
            raise _unavailable("the app id or secret was not accepted")
        if status >= 400 or error_code:
            raise _refused(str(error_code or f"HTTP {status}"))
        return data

    @staticmethod
    def _tracks(data: Mapping[str, Any]) -> tuple[TrackResult, ...]:
        """Per-track results; Cloudflare reports per-track failures inside a 200 reply."""
        out: list[TrackResult] = []
        for item in data.get("tracks") or []:
            if not isinstance(item, dict):
                raise _unavailable("unexpected track entry")
            if item.get("errorCode"):
                raise _refused(
                    f"track {item.get('trackName') or item.get('mid')}: {item['errorCode']}"
                )
            out.append(
                TrackResult(
                    mid=str(item.get("mid") or ""),
                    track_name=str(item.get("trackName") or ""),
                    session_id=item.get("sessionId"),
                )
            )
        return tuple(out)

    @staticmethod
    def _description(
        data: Mapping[str, Any],
    ) -> tuple[Literal["offer", "answer"] | None, str | None]:
        desc = data.get("sessionDescription")
        if not isinstance(desc, dict):
            return None, None
        kind = desc.get("type")
        sdp = desc.get("sdp")
        if kind not in ("offer", "answer") or not isinstance(sdp, str):
            raise _unavailable("unexpected session description")
        return kind, sdp

    # --- API --------------------------------------------------------------------------------

    def new_session(self) -> str:
        """A new SFU session for one person's browser connection."""
        data = self._call("POST", "sessions/new", None)
        session_id = data.get("sessionId")
        if not isinstance(session_id, str):
            raise _unavailable("no session id")
        return _checked_id("session id", session_id)

    def push_tracks(
        self, session_id: str, offer_sdp: str, tracks: Sequence[LocalTrack]
    ) -> TracksResult:
        """Publish this person's tracks with their browser's offer; returns the SFU's answer."""
        self._check_count(tracks)
        data = self._call(
            "POST",
            f"sessions/{_checked_id('session id', session_id)}/tracks/new",
            {
                "sessionDescription": {"type": "offer", "sdp": offer_sdp},
                "tracks": [
                    {"location": "local", "mid": t["mid"], "trackName": t["track_name"]}
                    for t in tracks
                ],
            },
        )
        kind, sdp = self._description(data)
        return TracksResult(
            sdp_type=kind,
            sdp=sdp,
            requires_renegotiation=bool(data.get("requiresImmediateRenegotiation")),
            tracks=self._tracks(data),
        )

    def pull_tracks(
        self,
        session_id: str,
        tracks: Sequence[RemoteTrack],
        *,
        preferred_rid: str | None = None,
    ) -> TracksResult:
        """Receive other people's tracks; the SFU replies with an offer to answer."""
        self._check_count(tracks)
        entries: list[dict[str, Any]] = []
        for t in tracks:
            entry: dict[str, Any] = {
                "location": "remote",
                "sessionId": _checked_id("session id", t["session_id"]),
                "trackName": t["track_name"],
            }
            if preferred_rid is not None:
                entry["simulcast"] = {"preferredRid": preferred_rid}
            entries.append(entry)
        data = self._call(
            "POST",
            f"sessions/{_checked_id('session id', session_id)}/tracks/new",
            {"tracks": entries},
        )
        kind, sdp = self._description(data)
        return TracksResult(
            sdp_type=kind,
            sdp=sdp,
            requires_renegotiation=bool(data.get("requiresImmediateRenegotiation")),
            tracks=self._tracks(data),
        )

    def renegotiate(self, session_id: str, answer_sdp: str) -> None:
        """Send the browser's answer to the SFU's offer from a pull."""
        self._call(
            "PUT",
            f"sessions/{_checked_id('session id', session_id)}/renegotiate",
            {"sessionDescription": {"type": "answer", "sdp": answer_sdp}},
        )

    def set_layer(self, session_id: str, mid: str, rid: str) -> None:
        """Switch a received camera to another simulcast layer (bigger or smaller tile)."""
        data = self._call(
            "PUT",
            f"sessions/{_checked_id('session id', session_id)}/tracks/update",
            {"tracks": [{"mid": mid, "simulcast": {"preferredRid": rid}}]},
        )
        self._tracks(data)

    def close_tracks(self, session_id: str, mids: Sequence[str]) -> None:
        """Stop sending or receiving these tracks without a renegotiation."""
        if not mids:
            return
        self._check_count(mids)
        data = self._call(
            "PUT",
            f"sessions/{_checked_id('session id', session_id)}/tracks/close",
            {"tracks": [{"mid": mid} for mid in mids], "force": True},
        )
        self._tracks(data)

    @staticmethod
    def _check_count(items: Sequence[object]) -> None:
        if not items:
            raise _refused("no tracks")
        if len(items) > MAX_TRACKS_PER_REQUEST:
            raise _refused(f"more than {MAX_TRACKS_PER_REQUEST} tracks in one request")

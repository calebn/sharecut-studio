"""Size limits for a media server room's ``Live`` frames (#6557).

A browser holds one connection to the media server, so its descriptions carry an m-section for
every track it sends and receives. The sections built here follow Chromium's offers: a camera
section with every codec Chromium offers is about 4,000 characters, an audio one about 1,000,
and the two with the session lines about 5,400.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.routes.record_share import _guest_frame, _within_rate_limits
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.record import live_media
from podcast_mcp.services.record.service import reset_record_runtime_for_tests
from podcast_mcp.services.record.sfu_cloudflare import LocalTrack, TrackResult, TracksResult
from podcast_mcp.services.remote_mcp.limits import get_host_limiters, reset_host_limiters_for_tests
from podcast_mcp.util.ws_limits import (
    GUEST_FRAME_MAX_BYTES,
    RECORD_GUEST_FRAME_MAX_BYTES,
    RECORD_LIVE_FRAME_MAX_BYTES,
    RECORD_LIVE_SDP_MAX_CHARS,
    RECORD_LIVE_SDP_SECTION_MAX_CHARS,
    RECORD_SIGNAL_FRAME_MAX_BYTES,
    RECORD_SIGNAL_SDP_MAX_CHARS,
)

_FINGERPRINT = ":".join(f"{n:02X}" for n in range(32))
_EXTMAPS = (
    "urn:ietf:params:rtp-hdrext:toffset",
    "http://www.webrtc.org/experiments/rtp-hdrext/abs-send-time",
    "urn:3gpp:video-orientation",
    "http://www.ietf.org/id/draft-holmer-rmcat-transport-wide-cc-extensions-01",
    "http://www.webrtc.org/experiments/rtp-hdrext/playout-delay",
    "http://www.webrtc.org/experiments/rtp-hdrext/video-content-type",
    "http://www.webrtc.org/experiments/rtp-hdrext/video-timing",
    "http://www.webrtc.org/experiments/rtp-hdrext/color-space",
    "urn:ietf:params:rtp-hdrext:sdes:mid",
    "urn:ietf:params:rtp-hdrext:sdes:rtp-stream-id",
    "urn:ietf:params:rtp-hdrext:sdes:repaired-rtp-stream-id",
)
_H264 = "level-asymmetry-allowed=1;packetization-mode={mode};profile-level-id={profile}"
_VIDEO_CODECS: tuple[tuple[str, str | None], ...] = (
    ("VP8", None),
    ("VP9", "profile-id=0"),
    ("VP9", "profile-id=2"),
    *(
        ("H264", _H264.format(mode=mode, profile=profile))
        for profile in ("42001f", "42e01f", "4d001f")
        for mode in (1, 0)
    ),
    ("AV1", "level-idx=5;profile=0;tier=0"),
    ("H265", "level-id=93;profile-id=1;tier-flag=0;tx-mode=SRST"),
)


def _transport(mid: str, direction: str) -> list[str]:
    return [
        "c=IN IP4 0.0.0.0",
        "a=rtcp:9 IN IP4 0.0.0.0",
        "a=ice-ufrag:Xq3b",
        "a=ice-pwd:dJ8kLm2nPq4rSt6uVw8xYz0a",
        "a=ice-options:trickle",
        f"a=fingerprint:sha-256 {_FINGERPRINT}",
        "a=setup:actpass",
        f"a=mid:{mid}",
        f"a={direction}",
        "a=msid:- 6c1f0a3e-8d2b-4c5e-9f7a-1b2c3d4e5f60",
        "a=rtcp-mux",
    ]


def _video_section(mid: str, direction: str = "sendonly") -> str:
    pt = 96
    types: list[int] = []
    codecs: list[str] = []
    for name, fmtp in _VIDEO_CODECS:
        types += [pt, pt + 1]
        codecs.append(f"a=rtpmap:{pt} {name}/90000")
        codecs += [
            f"a=rtcp-fb:{pt} {fb}"
            for fb in ("goog-remb", "transport-cc", "ccm fir", "nack", "nack pli")
        ]
        if fmtp:
            codecs.append(f"a=fmtp:{pt} {fmtp}")
        codecs += [f"a=rtpmap:{pt + 1} rtx/90000", f"a=fmtp:{pt + 1} apt={pt}"]
        pt += 2
    types += [pt, pt + 1, pt + 2]
    codecs += [
        f"a=rtpmap:{pt} red/90000",
        f"a=rtpmap:{pt + 1} rtx/90000",
        f"a=fmtp:{pt + 1} apt={pt}",
        f"a=rtpmap:{pt + 2} ulpfec/90000",
    ]
    lines = [
        f"m=video 9 UDP/TLS/RTP/SAVPF {' '.join(map(str, types))}",
        *_transport(mid, direction),
        "a=rtcp-rsize",
        *(f"a=extmap:{n} {uri}" for n, uri in enumerate(_EXTMAPS, start=1)),
        *codecs,
        "a=rid:f send",
        "a=rid:s send",
        "a=simulcast:send f;s",
    ]
    return "\r\n".join(lines) + "\r\n"


def _audio_section(mid: str, direction: str = "sendonly") -> str:
    lines = [
        "m=audio 9 UDP/TLS/RTP/SAVPF 111 63 9 0 8 13 110 126",
        *_transport(mid, direction),
        "a=extmap:1 urn:ietf:params:rtp-hdrext:ssrc-audio-level",
        "a=extmap:2 http://www.webrtc.org/experiments/rtp-hdrext/abs-send-time",
        "a=extmap:3 http://www.ietf.org/id/draft-holmer-rmcat-transport-wide-cc-extensions-01",
        "a=extmap:4 urn:ietf:params:rtp-hdrext:sdes:mid",
        "a=rtpmap:111 opus/48000/2",
        "a=rtcp-fb:111 transport-cc",
        "a=fmtp:111 minptime=10;useinbandfec=1",
        "a=rtpmap:63 red/48000/2",
        "a=fmtp:63 111/111",
        "a=rtpmap:9 G722/8000",
        "a=rtpmap:0 PCMU/8000",
        "a=rtpmap:8 PCMA/8000",
        "a=rtpmap:13 CN/8000",
        "a=rtpmap:110 telephone-event/48000",
        "a=rtpmap:126 telephone-event/8000",
        "a=ssrc:1844916215 cname:Yf3kq9Lm2Np4Rs6T",
        "a=ssrc:1844916215 msid:- 6c1f0a3e-8d2b-4c5e-9f7a-1b2c3d4e5f60",
    ]
    return "\r\n".join(lines) + "\r\n"


def _offer(sections: list[str]) -> str:
    mids = " ".join(str(n) for n in range(len(sections)))
    header = (
        "v=0\r\no=- 4611731400430051336 2 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n"
        f"a=group:BUNDLE {mids}\r\na=extmap-allow-mixed\r\na=msid-semantic: WMS\r\n"
    )
    return header + "".join(sections)


def _room_offer(people: int, *, cameras: bool = True, screens: bool = False) -> str:
    """One person's offer in a room of ``people``: their own tracks up, everyone else's down."""
    kinds = [_audio_section] + ([_video_section] if cameras else [])
    kinds += [_video_section] if screens else []
    sections = [kind(str(n)) for n, kind in enumerate(kinds)]
    for _other in range(people - 1):
        sections += [kind(str(len(sections)), "recvonly") for kind in kinds]
    return _offer(sections)


def _live_frame(payload: dict[str, object]) -> dict[str, object]:
    return {"type": "Record", "command_type": "Live", "payload": payload, "client_seq": 2**53}


def _publish(offer: str, tracks: int = 2) -> dict[str, object]:
    return {
        "op": "publish",
        "offer": offer,
        "tracks": [{"mid": f"{n:032d}", "name": "c" * 24} for n in range(tracks)],
        "request_id": "r" * 32,
        "peer": "p" * 32,
    }


def test_the_sections_built_here_are_the_size_of_chromiums():
    camera, mic = len(_video_section("1")), len(_audio_section("0"))
    assert 3_800 <= camera <= 4_400, camera
    assert 900 <= mic <= 1_300
    # Chromium's audio and video offer is about 5,400 characters.
    assert 5_000 <= len(_offer([_audio_section("0"), _video_section("1")])) <= 5_800
    assert camera * 3 // 2 <= RECORD_LIVE_SDP_SECTION_MAX_CHARS


def test_the_live_limits_follow_the_track_caps():
    sections = live_media.MAX_PUBLISHED_TRACKS + live_media.MAX_PULLED_TRACKS
    assert sections * RECORD_LIVE_SDP_SECTION_MAX_CHARS < RECORD_LIVE_SDP_MAX_CHARS
    assert RECORD_LIVE_FRAME_MAX_BYTES > 2 * RECORD_LIVE_SDP_MAX_CHARS
    assert RECORD_GUEST_FRAME_MAX_BYTES == RECORD_LIVE_FRAME_MAX_BYTES
    # Mesh rooms and every other guest frame keep their limits.
    assert (RECORD_SIGNAL_SDP_MAX_CHARS, RECORD_SIGNAL_FRAME_MAX_BYTES) == (12 * 1024, 16 * 1024)
    assert GUEST_FRAME_MAX_BYTES == 4096


def test_two_people_with_cameras_fit_the_mesh_limit_and_three_do_not():
    assert len(_room_offer(2)) <= RECORD_SIGNAL_SDP_MAX_CHARS
    assert len(_room_offer(3)) > RECORD_SIGNAL_SDP_MAX_CHARS  # what refused it before (#6557)


@pytest.mark.parametrize(
    ("people", "screens"),
    [(3, False), (4, False), (10, False), (10, True)],
)
def test_a_full_rooms_offer_fits_a_live_frame(people, screens):
    offer = _room_offer(people, screens=screens)
    frame = json.dumps(_live_frame(_publish(offer)))
    assert len(frame) <= RECORD_LIVE_FRAME_MAX_BYTES
    assert _guest_frame(frame)["payload"]["offer"] == offer
    assert live_media._parse(_publish(offer)).op == "publish"


def test_every_track_the_caps_allow_fits_a_live_frame():
    published = [_video_section(str(n)) for n in range(live_media.MAX_PUBLISHED_TRACKS)]
    pulled = [
        _video_section(str(n), "recvonly")
        for n in range(len(published), len(published) + live_media.MAX_PULLED_TRACKS)
    ]
    offer = _offer(published + pulled)
    assert len(offer) <= RECORD_LIVE_SDP_MAX_CHARS
    frame = json.dumps(_live_frame(_publish(offer, tracks=live_media.MAX_PUBLISHED_TRACKS)))
    assert len(frame) <= RECORD_LIVE_FRAME_MAX_BYTES
    assert live_media._parse(_publish(offer)).op == "publish"


def test_the_longest_description_fits_one_live_frame_however_it_escapes():
    sdp = "\r\n" * (RECORD_LIVE_SDP_MAX_CHARS // 2)  # every character escapes to two
    answer: dict[str, object] = {
        "op": "answer",
        "answer": sdp,
        "request_id": "r" * 32,
        "peer": "p" * 32,
    }
    for payload in (_publish(sdp, tracks=live_media.MAX_PUBLISHED_TRACKS), answer):
        frame = json.dumps(_live_frame(payload))
        assert len(frame) <= RECORD_LIVE_FRAME_MAX_BYTES
        assert _guest_frame(frame)["payload"] == payload
        assert live_media._parse(payload).op == payload["op"]
    with pytest.raises(ValueError, match="invalid live media request"):
        live_media._parse(_publish(sdp + "a"))


def _padded(command_type: object, size: int) -> str:
    """A frame of exactly ``size`` characters."""
    base = json.dumps({"type": "Record", "command_type": command_type, "payload": {"pad": ""}})
    text = base.replace('"pad": ""', '"pad": "' + "a" * (size - len(base)) + '"')
    assert len(text) == size
    return text


@pytest.mark.parametrize(
    ("command_type", "limit"),
    [
        ("Live", RECORD_LIVE_FRAME_MAX_BYTES),
        ("Signal", RECORD_SIGNAL_FRAME_MAX_BYTES),
        ("Heartbeat", GUEST_FRAME_MAX_BYTES),
        ("Comment", GUEST_FRAME_MAX_BYTES),
        (["Live"], GUEST_FRAME_MAX_BYTES),
        (None, GUEST_FRAME_MAX_BYTES),
    ],
)
def test_the_host_holds_each_guest_frame_to_its_commands_limit(command_type, limit):
    assert _guest_frame(_padded(command_type, limit))["command_type"] == command_type
    with pytest.raises(ValueError, match="frame too large"):
        _guest_frame(_padded(command_type, limit + 1))


def test_a_frame_over_the_largest_limit_is_refused_before_it_is_parsed():
    with pytest.raises(ValueError, match="frame too large"):
        _guest_frame("[" * (RECORD_GUEST_FRAME_MAX_BYTES + 1))


# --- over the record socket ----------------------------------------------------------------


class _EchoSfu:
    """Answers each publish with an answer as large as the browser's offer."""

    def __init__(self) -> None:
        self.offers: list[str] = []

    def new_session(self) -> str:
        return "sess1"

    def push_tracks(
        self, session_id: str, offer_sdp: str, tracks: list[LocalTrack]
    ) -> TracksResult:
        self.offers.append(offer_sdp)
        return TracksResult(
            sdp_type="answer",
            sdp=offer_sdp.replace("sendonly", "recvonly"),
            requires_renegotiation=False,
            tracks=tuple(TrackResult(mid=t["mid"], track_name=t["track_name"]) for t in tracks),
        )

    def close_tracks(self, session_id: str, mids: list[str]) -> None:
        pass


@pytest.fixture
def _client(minimal_project, sample_wav, tmp_workspace):
    reset_record_runtime_for_tests()
    sfu = _EchoSfu()
    live_media.set_live_media_provider_for_tests(sfu)  # type: ignore[arg-type]
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    room = ShareService(ProjectWorkspace.open(minimal_project)).create_record_room()
    yield sfu, room["guest"]["token"], TestClient(create_app())
    reset_record_runtime_for_tests()


def _until(sock, predicate, n: int = 40):
    for _ in range(n):
        msg = sock.receive_json()
        if predicate(msg):
            return msg
    raise AssertionError("expected message not received")


def _join(sock) -> None:
    sock.send_json(
        {
            "type": "Record",
            "command_type": "Join",
            "payload": {"display_name": "Ava"},
            "client_seq": 1,
        }
    )
    _until(sock, lambda m: m.get("type") == "Echo")
    _until(sock, lambda m: m.get("type") == "Snapshot")


def test_a_ten_person_rooms_offer_goes_through_the_record_socket(_client):
    sfu, token, client = _client
    offer = _room_offer(10, screens=True)
    with client.websocket_connect(f"/api/rec/{token}/ws?name=Ava") as sock:
        _join(sock)
        tracks = [{"mid": "0", "name": "mic"}, {"mid": "1", "name": "cam"}]
        too_big = "\r\n" * (RECORD_LIVE_FRAME_MAX_BYTES // 4) + "v=0"
        sock.send_json(_live_frame({"op": "publish", "offer": too_big, "tracks": tracks}))
        sock.send_json(_live_frame({"op": "publish", "offer": offer, "tracks": tracks}))
        # The frame over the limit is dropped unanswered; the room-sized one is answered whole.
        echo = _until(sock, lambda m: m.get("command_type") == "Live")
        assert "error" not in echo
        assert echo["sdp"] == offer.replace("sendonly", "recvonly")
    assert sfu.offers == [offer]


# --- the byte budget -----------------------------------------------------------------------

_LARGEST = RECORD_LIVE_FRAME_MAX_BYTES


class _Clock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def _clock(monkeypatch):
    monkeypatch.setenv("PODCAST_RATE_LIMIT", "1")
    clock = _Clock()
    reset_host_limiters_for_tests(clock=clock)
    yield clock
    reset_host_limiters_for_tests()


def test_the_byte_budget_always_has_room_for_the_largest_frames(_clock):
    lim = get_host_limiters()
    for bucket in (lim.guest_ws_record_live_bytes, lim.guest_ws_record_live_bytes_token):
        assert bucket.burst >= 2 * _LARGEST
    assert lim.guest_ws_record_live_bytes_token.burst > lim.guest_ws_record_live_bytes.burst


def test_a_connections_live_bytes_run_out_and_come_back(_clock):
    fits = int(get_host_limiters().guest_ws_record_live_bytes.burst // _LARGEST)
    assert fits >= 2
    assert all(_within_rate_limits("Live", "tok", "tok:a", _LARGEST) for _ in range(fits))
    assert not _within_rate_limits("Live", "tok", "tok:a", _LARGEST)
    # Signal and every other command keep their own buckets; another connection has its own.
    assert _within_rate_limits("Signal", "tok", "tok:a", RECORD_SIGNAL_FRAME_MAX_BYTES)
    assert _within_rate_limits("Comment", "tok", "tok:a", GUEST_FRAME_MAX_BYTES)
    assert _within_rate_limits("Live", "tok", "tok:b", _LARGEST)
    _clock.now += 60.0
    assert _within_rate_limits("Live", "tok", "tok:a", _LARGEST)


def test_one_links_live_bytes_run_out_across_its_connections(_clock):
    lim = get_host_limiters()
    per_conn = int(lim.guest_ws_record_live_bytes.burst // _LARGEST)
    per_link = int(lim.guest_ws_record_live_bytes_token.burst // _LARGEST)
    sent = 0
    for conn in range(per_link // per_conn + 1):
        while _within_rate_limits("Live", "tok", f"tok:{conn}", _LARGEST):
            sent += 1
    assert sent == per_link
    assert not _within_rate_limits("Live", "tok", "tok:fresh", _LARGEST)
    assert _within_rate_limits("Live", "other", "other:a", _LARGEST)


def test_live_bytes_past_the_budget_are_refused_on_the_record_socket(_client, _clock):
    sfu, token, client = _client
    sdp = "\r\n" * (RECORD_LIVE_SDP_MAX_CHARS // 2)
    tracks = [{"mid": "0", "name": "mic"}]
    frame = _live_frame({"op": "publish", "offer": sdp, "tracks": tracks})
    size = len(json.dumps(frame))
    assert _LARGEST - GUEST_FRAME_MAX_BYTES < size <= _LARGEST
    fits = int(get_host_limiters().guest_ws_record_live_bytes.burst // size)
    with client.websocket_connect(f"/api/rec/{token}/ws?name=Ava") as sock:
        _join(sock)
        for _ in range(fits):
            sock.send_json(frame)
            echo = _until(sock, lambda m: m.get("command_type") == "Live" or "code" in m)
            assert echo["type"] == "Echo" and "error" not in echo
        sock.send_json(frame)
        refused = _until(sock, lambda m: m.get("command_type") == "Live" or "code" in m)
        assert (refused["type"], refused["code"]) == ("Error", "rate_limited")
        # A small Live request, a Signal and a heartbeat still go through.
        sock.send_json(_live_frame({"op": "list"}))
        listed = _until(sock, lambda m: m.get("command_type") == "Live" or "code" in m)
        assert listed["type"] == "Echo" and "published" in listed
        sock.send_json(
            {
                "type": "Record",
                "command_type": "Signal",
                "payload": {"to": "p_missing", "description": {"type": "offer", "sdp": "v=0"}},
                "client_seq": 9,
            }
        )
        signal = _until(sock, lambda m: m.get("type") in ("Echo", "Error"))
        assert signal.get("code") != "rate_limited"
    assert len(sfu.offers) == fits

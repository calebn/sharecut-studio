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
from tests.record_sdp import (
    audio_section,
    live_frame,
    publish,
    room_offer,
    session_offer,
    video_section,
)

from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.record import live_media
from podcast_mcp.services.record.guest_frames import parse_guest_frame, rate_spends
from podcast_mcp.services.record.service import reset_record_runtime_for_tests
from podcast_mcp.services.record.sfu_cloudflare import LocalTrack, TrackResult, TracksResult
from podcast_mcp.services.remote_mcp.limits import get_host_limiters, reset_host_limiters_for_tests
from podcast_mcp.util.rate_limit import allow_all
from podcast_mcp.util.ws_limits import (
    GUEST_FRAME_MAX_BYTES,
    RECORD_GUEST_FRAME_MAX_BYTES,
    RECORD_LIVE_FRAME_MAX_BYTES,
    RECORD_LIVE_SDP_MAX_CHARS,
    RECORD_LIVE_SDP_SECTION_MAX_CHARS,
    RECORD_SIGNAL_FRAME_MAX_BYTES,
    RECORD_SIGNAL_SDP_MAX_CHARS,
)


def test_the_sections_built_here_are_the_size_of_chromiums():
    camera, mic = len(video_section("1")), len(audio_section("0"))
    assert 3_800 <= camera <= 4_400, camera
    assert 900 <= mic <= 1_300
    # Chromium's audio and video offer is about 5,400 characters.
    assert 5_000 <= len(session_offer([audio_section("0"), video_section("1")])) <= 5_800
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
    assert len(room_offer(2)) <= RECORD_SIGNAL_SDP_MAX_CHARS
    assert len(room_offer(3)) > RECORD_SIGNAL_SDP_MAX_CHARS  # what refused it before (#6557)


@pytest.mark.parametrize(
    ("people", "screens"),
    [(3, False), (4, False), (10, False), (10, True)],
)
def test_a_full_rooms_offer_fits_a_live_frame(people, screens):
    offer = room_offer(people, screens=screens)
    frame = json.dumps(live_frame(publish(offer)))
    assert len(frame) <= RECORD_LIVE_FRAME_MAX_BYTES
    assert parse_guest_frame(frame)[0]["payload"]["offer"] == offer
    assert live_media._parse(publish(offer)).op == "publish"


def test_every_track_the_caps_allow_fits_a_live_frame():
    published = [video_section(str(n)) for n in range(live_media.MAX_PUBLISHED_TRACKS)]
    pulled = [
        video_section(str(n), "recvonly")
        for n in range(len(published), len(published) + live_media.MAX_PULLED_TRACKS)
    ]
    offer = session_offer(published + pulled)
    assert len(offer) <= RECORD_LIVE_SDP_MAX_CHARS
    frame = json.dumps(live_frame(publish(offer, tracks=live_media.MAX_PUBLISHED_TRACKS)))
    assert len(frame) <= RECORD_LIVE_FRAME_MAX_BYTES
    assert live_media._parse(publish(offer)).op == "publish"


def test_the_longest_description_fits_one_live_frame_however_it_escapes():
    sdp = "\r\n" * (RECORD_LIVE_SDP_MAX_CHARS // 2)  # every character escapes to two
    answer: dict[str, object] = {
        "op": "answer",
        "answer": sdp,
        "request_id": "r" * 32,
        "peer": "p" * 32,
    }
    for payload in (publish(sdp, tracks=live_media.MAX_PUBLISHED_TRACKS), answer):
        frame = json.dumps(live_frame(payload))
        assert len(frame) <= RECORD_LIVE_FRAME_MAX_BYTES
        assert parse_guest_frame(frame)[0]["payload"] == payload
        assert live_media._parse(payload).op == payload["op"]
    with pytest.raises(ValueError, match="invalid live media request"):
        live_media._parse(publish(sdp + "a"))


def _padded(command_type: object, size: int, *, kind: str = "Record", pad: str = "a") -> str:
    """A frame of exactly ``size`` UTF-8 bytes (``pad`` is one character)."""
    base = json.dumps({"type": kind, "command_type": command_type, "payload": {"pad": ""}})
    count, rest = divmod(size - len(base), len(pad.encode("utf-8")))
    text = base.replace('"pad": ""', '"pad": "' + pad * count + "a" * rest + '"')
    assert len(text.encode("utf-8")) == size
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
    msg, size = parse_guest_frame(_padded(command_type, limit))
    assert (msg["command_type"], size) == (command_type, limit)
    with pytest.raises(ValueError, match="frame too large"):
        parse_guest_frame(_padded(command_type, limit + 1))


@pytest.mark.parametrize("command_type", ["Live", "Signal"])
def test_only_a_record_frame_takes_the_larger_limits(command_type):
    assert parse_guest_frame(_padded(command_type, GUEST_FRAME_MAX_BYTES, kind="Comment"))
    with pytest.raises(ValueError, match="frame too large"):
        parse_guest_frame(_padded(command_type, GUEST_FRAME_MAX_BYTES + 1, kind="Comment"))


def test_a_frames_size_is_its_utf8_bytes():
    text = _padded("Heartbeat", GUEST_FRAME_MAX_BYTES, pad="\u00e9")
    assert len(text) < GUEST_FRAME_MAX_BYTES
    assert parse_guest_frame(text)[1] == GUEST_FRAME_MAX_BYTES
    with pytest.raises(ValueError, match="frame too large"):
        parse_guest_frame(_padded("Heartbeat", GUEST_FRAME_MAX_BYTES + 2, pad="\u00e9"))


def test_a_frame_over_the_largest_limit_is_refused_before_it_is_parsed():
    with pytest.raises(ValueError, match="frame too large"):
        parse_guest_frame("[" * (RECORD_GUEST_FRAME_MAX_BYTES + 1))


@pytest.mark.parametrize("command_type", ["Live", "Signal"])
def test_before_join_every_frame_keeps_the_plain_limit_unparsed(command_type, monkeypatch):
    assert parse_guest_frame(_padded(command_type, GUEST_FRAME_MAX_BYTES), joined=False)
    parsed: list[str] = []
    real_loads = json.loads
    monkeypatch.setattr(json, "loads", lambda text: parsed.append(text) or real_loads(text))
    with pytest.raises(ValueError, match="frame too large"):
        parse_guest_frame(_padded(command_type, GUEST_FRAME_MAX_BYTES + 1), joined=False)
    assert parsed == []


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
    offer = room_offer(10, screens=True)
    with client.websocket_connect(f"/api/rec/{token}/ws?name=Ava") as sock:
        _join(sock)
        tracks = [{"mid": "0", "name": "mic"}, {"mid": "1", "name": "cam"}]
        too_big = "\r\n" * (RECORD_LIVE_FRAME_MAX_BYTES // 4) + "v=0"
        sock.send_json(live_frame({"op": "publish", "offer": too_big, "tracks": tracks}))
        sock.send_json(live_frame({"op": "publish", "offer": offer, "tracks": tracks}))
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
    assert get_host_limiters().guest_ws_record_live_bytes.burst >= 2 * _LARGEST


def _signal_buckets_left(conn_key: str) -> int:
    """How many more Signal messages the connection's bucket takes (spending them)."""
    lim = get_host_limiters()
    left = 0
    while lim.guest_ws_record_signal.allow(conn_key).allowed:
        left += 1
    return left


def _live(person: str | None, conn: str = "tok:a", size: int = _LARGEST) -> bool:
    return allow_all(rate_spends("Live", "tok", conn, person, size)).allowed


def test_a_persons_live_bytes_run_out_and_come_back(_clock):
    fits = int(get_host_limiters().guest_ws_record_live_bytes.burst // _LARGEST)
    assert fits >= 2
    assert all(_live("p_ava") for _ in range(fits))
    assert not _live("p_ava")
    assert not _live("p_ava", conn="tok:b"), "all of one person's sockets share it"
    # Another person on the same link has their own; a socket that has not joined spends none.
    assert _live("p_bea") and _live(None)
    # Signal and every other command keep their own buckets.
    assert allow_all(rate_spends("Signal", "tok", "tok:a", "p_ava", _LARGEST)).allowed
    assert allow_all(rate_spends("Comment", "tok", "tok:a", "p_ava", 10)).allowed
    _clock.now += 60.0
    assert _live("p_ava")


def test_a_frame_the_byte_budget_refuses_spends_no_message_bucket(_clock):
    full = _signal_buckets_left("tok:fresh")
    while _live("p_ava", conn="tok:other"):
        pass
    for _ in range(5):
        assert not _live("p_ava")
    assert _signal_buckets_left("tok:a") == full


def test_a_frame_the_links_bucket_refuses_spends_nothing_from_its_connections(monkeypatch):
    monkeypatch.setenv("PODCAST_GUEST_WS_RECORD_SIGNAL_TOKEN_BURST", "1")
    monkeypatch.setenv("PODCAST_GUEST_WS_RECORD_SIGNAL_TOKEN_RPM", "0")
    reset_host_limiters_for_tests(clock=_Clock())
    full = _signal_buckets_left("tok:fresh")
    assert allow_all(rate_spends("Signal", "tok", "tok:a", "p_ava", 10)).allowed
    refused = allow_all(rate_spends("Signal", "tok", "tok:a", "p_ava", 10))
    assert (refused.allowed, refused.bucket) == (False, "guest_ws_record_signal_token")
    assert _signal_buckets_left("tok:a") == full - 1  # only the frame that passed spent
    reset_host_limiters_for_tests()


def test_live_bytes_past_the_budget_are_refused_on_the_record_socket(_client, _clock):
    sfu, token, client = _client
    sdp = "\r\n" * (RECORD_LIVE_SDP_MAX_CHARS // 2)
    tracks = [{"mid": "0", "name": "mic"}]
    frame = live_frame({"op": "publish", "offer": sdp, "tracks": tracks, "request_id": "big"})
    size = len(json.dumps(frame))
    assert _LARGEST - GUEST_FRAME_MAX_BYTES < size <= _LARGEST
    fits = int(get_host_limiters().guest_ws_record_live_bytes.burst // size)
    with client.websocket_connect(f"/api/rec/{token}/ws?name=Ava") as sock:
        # Before the Join, a large frame is dropped unparsed and a small Live request is
        # refused by name; neither spends anybody's byte budget.
        sock.send_json(frame)
        sock.send_json(live_frame({"op": "list", "request_id": "early"}))
        assert _until(sock, lambda m: "code" in m) == {
            "plane": "record",
            "type": "Error",
            "code": "join_first",
            "command_type": "Live",
            "request_id": "early",
        }
        _join(sock)
        for _ in range(fits):
            sock.send_json(frame)
            echo = _until(sock, lambda m: m.get("command_type") == "Live" or "code" in m)
            assert echo["type"] == "Echo" and "error" not in echo
        sock.send_json(frame)
        refused = _until(sock, lambda m: m.get("command_type") == "Live" or "code" in m)
        # The refusal names the request, so the browser fails it at once.
        assert (refused["type"], refused["code"]) == ("Error", "rate_limited")
        assert (refused["command_type"], refused["request_id"]) == ("Live", "big")
        # A small Live request, a Signal and a heartbeat still go through.
        sock.send_json(live_frame({"op": "list"}))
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

"""Signaling load of a full media server room: 10 recorded people and 2 producers (#6557).

The pages' messages and their timing are in ``tests/record_room_load.py``. The limiters
run on a clock the tests move, so "everyone joins at once" is one instant with no
refill, the worst case of everyone joining within a second.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.record_room_load import (
    FIRST_MINUTE_TICKS,
    HELLO_TICK_S,
    PRODUCERS,
    RECORDED,
    Page,
    guest_commands,
    heartbeat,
    hello,
    join,
    live_join,
    seal,
)
from tests.record_sdp import audio_section, session_offer, video_section
from tests.relay_live import live_relay
from tests.test_record_live_media import FakeSfu
from tests.test_relay_ws import _tunnel_hello_register, _ws_recv
from websockets.sync.client import connect as ws_connect

from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.record import live_media
from podcast_mcp.services.record.service import record_hub_key, reset_record_runtime_for_tests
from podcast_mcp.services.record.state import DEFAULT_PRODUCER_CAP, MEDIA_SERVER_RECORDED_CAP
from podcast_mcp.services.remote_mcp.limits import get_host_limiters, reset_host_limiters_for_tests
from podcast_mcp.services.session_sync import get_hub
from podcast_mcp.util.ws_limits import RECORD_LINK_GUEST_SEATS
from podcast_relay.limits import reset_relay_limiters_for_tests

GUESTS = RECORDED - 1
GUEST_LIVE_REQUESTS = 3 + 5 * GUESTS
PRODUCER_LIVE_REQUESTS = 1 + 5 * RECORDED


class _Clock:
    now = 0.0

    def __call__(self) -> float:
        return self.now


def test_the_room_modelled_is_the_largest_one():
    assert (RECORDED, PRODUCERS) == (MEDIA_SERVER_RECORDED_CAP, DEFAULT_PRODUCER_CAP)
    assert RECORD_LINK_GUEST_SEATS == GUESTS


class _SizedSfu(FakeSfu):
    """Offers and answers grow with what each session holds, as the media server's do."""

    def __init__(self) -> None:
        super().__init__()
        self.sections: dict[str, list[str]] = {}

    def _sdp(self, session_id: str, names: Sequence[str]) -> str:
        held = self.sections.setdefault(session_id, [])
        for name in names:
            kind = video_section if name.endswith("cam") else audio_section
            held.append(kind(str(len(held)), "recvonly"))
        return session_offer(held)

    def push_tracks(self, session_id, offer_sdp, tracks):
        result = super().push_tracks(session_id, offer_sdp, tracks)
        sdp = self._sdp(session_id, [t["track_name"] for t in tracks])
        return type(result)(**{**result.__dict__, "sdp": sdp})

    def pull_tracks(self, session_id, tracks, *, preferred_rid=None):
        result = super().pull_tracks(session_id, tracks, preferred_rid=preferred_rid)
        sdp = self._sdp(session_id, [t["track_name"] for t in tracks])
        return type(result)(**{**result.__dict__, "sdp": sdp})


class _Seat:
    """One page's record socket: every frame it sends gets one reply."""

    def __init__(self, sock: Any) -> None:
        self.sock = sock
        self.participant_id = ""
        self.refused: list[str] = []
        self.events: list[dict[str, Any]] = []

    def _next(self) -> dict[str, Any]:
        return json.loads(self.sock.receive_text())

    def send(self, frame: dict[str, Any]) -> dict[str, Any]:
        self.sock.send_text(json.dumps(frame))
        while True:
            msg = self._next()
            if msg.get("plane") != "record" or msg["type"] not in ("Echo", "Error"):
                self.events.append(msg)
                continue
            if msg["type"] == "Error" or "error" in msg:
                self.refused.append(f"{frame['command_type']}: {msg.get('code') or msg['error']}")
            return msg

    def drain(self) -> None:
        while (msg := self._next()).get("type") != "Done":
            self.events.append(msg)

    def e2ee(self, kind: str) -> int:
        return sum(m.get("type") == "E2ee" and m.get("kind") == kind for m in self.events)


def _run_together(pages: list[tuple[_Seat, Page]]) -> None:
    """Every page one request at a time, all of them in step. A page that only watches
    starts once the others have published."""
    waiting = [(seat, page, next(page)) for seat, page in pages]
    while waiting:
        after = []
        for seat, page, frame in waiting:
            reply = seat.send(frame)
            with contextlib.suppress(StopIteration):
                after.append((seat, page, page.send(reply)))
        waiting = after


def _used(limiter: str) -> float:
    """The most any one key has taken from a bucket, while the clock stands still."""
    held = getattr(get_host_limiters(), limiter)
    return max((held.burst - b._tokens for b in held._buckets.values()), default=0.0)


@pytest.fixture
def _clock(monkeypatch):
    monkeypatch.setenv("PODCAST_RATE_LIMIT", "1")
    clock = _Clock()
    reset_host_limiters_for_tests(clock=clock)
    yield clock
    reset_host_limiters_for_tests()


@pytest.fixture
def _room(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    reset_record_runtime_for_tests()
    # A room opens with 10 seats only where a media server is configured.
    monkeypatch.setenv("PODCAST_LIVE_MEDIA_PROVIDER", "cloudflare")
    monkeypatch.setenv("PODCAST_CLOUDFLARE_SFU_APP_ID", "app")
    monkeypatch.setenv("PODCAST_CLOUDFLARE_SFU_APP_SECRET", "secret")
    live_media.set_live_media_provider_for_tests(_SizedSfu())
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    yield ws, ShareService(ws).create_record_room()
    reset_record_runtime_for_tests()


def test_a_full_room_joins_and_talks_for_a_minute_with_nothing_refused(_room, _clock):
    ws, room = _room
    with TestClient(create_app()) as client:
        host_url = f"/api/host/ws?document_client_id=load&client_id=host&role=viewer&path={ws.path}"
        with client.websocket_connect(host_url) as host_sock:
            host = _Seat(host_sock)
            while (msg := host._next()).get("plane") != "record" or msg["type"] != "Echo":
                pass
            host.participant_id = msg["participant_id"]
            seats = [host]
            opened = []
            try:
                links = [room["guest"]] * GUESTS + [room["producer"]] * PRODUCERS
                for n, link in enumerate(links):
                    context = client.websocket_connect(f"/api/rec/{link['token']}/ws?name=P{n}")
                    seat = _Seat(context.__enter__())
                    opened.append(context)
                    echo = seat.send(join(f"P{n}"))
                    assert echo["type"] == "Echo", echo
                    seat.participant_id = echo["participant_id"]
                    seats.append(seat)
                _join_and_talk(ws, seats, _clock)
            finally:
                for context in reversed(opened):
                    context.__exit__(None, None, None)


def _join_and_talk(ws: ProjectWorkspace, seats: list[_Seat], clock: _Clock) -> None:
    host, guests, producers = seats[0], seats[1:RECORDED], seats[RECORDED:]
    publishers = [s.participant_id for s in seats[:RECORDED]]

    def media(tag: str) -> None:
        pages = [
            (s, live_join(s.participant_id, publishers, publishes=True, peer=tag))
            for s in seats[:RECORDED]
        ]
        _run_together(pages)
        _run_together(
            [
                (s, live_join(s.participant_id, publishers, publishes=False, peer=tag))
                for s in producers
            ]
        )

    def seal_for(listeners: list[_Seat]) -> None:
        for seat in listeners:
            host.send(seal(seat.participant_id))

    for seat, recorded in [(s, True) for s in guests] + [(s, False) for s in producers]:
        for frame in guest_commands(recorded=recorded):
            seat.send(frame)
    seal_for(guests + producers)
    media("a")
    assert [s.refused for s in seats] == [[]] * len(seats)
    assert _used("guest_ws_record_signal_token") == GUESTS * GUEST_LIVE_REQUESTS
    assert _used("guest_ws_record_signal") == PRODUCER_LIVE_REQUESTS
    assert _used("guest_ws_record_token") == GUESTS * 3  # Join, Consent and the hello
    assert (
        _used("guest_ws_record_live_bytes") < get_host_limiters().guest_ws_record_live_bytes.burst
    )

    # The first minute, at its worst: no page ever gets its key, so each says hello every
    # 2.5 s and the host seals one for each; everyone beats every 5 s.
    for tick in range(FIRST_MINUTE_TICKS):
        clock.now += HELLO_TICK_S
        for seat in guests + producers:
            seat.send(hello())
        seal_for(guests + producers)
        if tick % 2:
            for seat in seats:
                seat.send(heartbeat())

    media("b")
    assert [s.refused for s in seats] == [[]] * len(seats)

    get_hub().publish(record_hub_key(ws.project), {"plane": "record", "type": "Done"})
    for seat in seats:
        seat.drain()
    hellos = 1 + FIRST_MINUTE_TICKS
    assert host.e2ee("hello") == len(guests + producers) * hellos
    assert [s.e2ee("key") for s in guests + producers] == [hellos] * len(guests + producers)


def _relay_frames(me: str, publishers: Sequence[str]) -> list[str]:
    """What one guest page sends at Join, with the host's replies stood in for."""
    frames = [join(me), *guest_commands(recorded=True)]
    page = live_join(me, publishers, publishes=True)
    frame = next(page)
    while True:
        frames.append(frame)
        try:
            frame = page.send({"tracks": [{"mid": "100"}]})
        except StopIteration:
            return [json.dumps(f, separators=(",", ":")) for f in frames]


def test_the_relay_carries_every_guests_frames_on_the_one_link(monkeypatch):
    monkeypatch.setenv("PODCAST_RELAY_RATE_LIMIT", "1")
    clock = _Clock()
    reset_relay_limiters_for_tests(clock=clock)
    people = ["p_host"] + [f"p_{n}" for n in range(GUESTS)]
    with live_relay(monkeypatch) as base:
        with _tunnel_hello_register(
            base, host_id="host-load", token="tok", capabilities=["monitor"]
        ) as tunnel:
            guests: list[Any] = []

            def arrives(guest: Any, text: str) -> None:
                guest.send(text)
                while (got := _ws_recv(tunnel))["type"] != "ws_data":
                    assert got["type"] == "ws_open", got
                assert got["text"] == text

            try:
                for _ in range(GUESTS):
                    guests.append(ws_connect(f"{base}/api/rec/tok/ws", open_timeout=5))
                scripts = [_relay_frames(me, people) for me in people[1:]]

                def together(steps: Sequence[list[str]]) -> None:
                    for step in zip(*steps, strict=True):
                        for guest, text in zip(guests, step, strict=True):
                            arrives(guest, text)

                together(scripts)
                for tick in range(FIRST_MINUTE_TICKS):
                    clock.now += HELLO_TICK_S
                    for guest in guests:
                        arrives(guest, json.dumps(hello()))
                        if tick % 2:
                            arrives(guest, json.dumps(heartbeat()))
                # Skip Join, HeadphonesAck, Consent and hello: only the media is rebuilt.
                together([script[4:] for script in scripts])
            finally:
                for guest in guests:
                    guest.close()
    reset_relay_limiters_for_tests()

"""A record room's live media through the host's media server (#6557), against a fake one."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Sequence
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from podcast_mcp.gui.server import create_app
from podcast_mcp.models import load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.record_share import live_media_mode
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.record import live_media
from podcast_mcp.services.record.commands import RecordAuthzError, RecordCommand
from podcast_mcp.services.record.live_media import LiveRoom, live_room
from podcast_mcp.services.record.reducer import RecordStateError
from podcast_mcp.services.record.service import (
    RecordSessionService,
    next_record_client_seq,
    reset_record_runtime_for_tests,
)
from podcast_mcp.services.record.sfu_cloudflare import (
    LocalTrack,
    RemoteTrack,
    TrackResult,
    TracksResult,
)
from podcast_mcp.services.session_sync import get_hub
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.ws_limits import GUEST_FRAME_MAX_BYTES

HUB = "record:test-live"


class FakeSfu:
    """Answers like the media server and records every call."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[object, ...]]] = []
        self.closed = threading.Event()
        self.changed = threading.Condition()
        self._n = 0
        self._mid = 100

    def new_session(self) -> str:
        self._n += 1
        self.calls.append(("new_session", ()))
        return f"sess{self._n}"

    def push_tracks(
        self, session_id: str, offer_sdp: str, tracks: Sequence[LocalTrack]
    ) -> TracksResult:
        self.calls.append(("push", (session_id, offer_sdp, list(tracks))))
        return TracksResult(
            sdp_type="answer",
            sdp="v=0 answer",
            requires_renegotiation=False,
            tracks=tuple(TrackResult(mid=t["mid"], track_name=t["track_name"]) for t in tracks),
        )

    def pull_tracks(
        self,
        session_id: str,
        tracks: Sequence[RemoteTrack],
        *,
        preferred_rid: str | None = None,
    ) -> TracksResult:
        self.calls.append(("pull", (session_id, list(tracks), preferred_rid)))
        out = []
        for t in tracks:
            self._mid += 1
            out.append(
                TrackResult(
                    mid=str(self._mid), track_name=t["track_name"], session_id=t["session_id"]
                )
            )
        return TracksResult(
            sdp_type="offer", sdp="v=0 offer", requires_renegotiation=True, tracks=tuple(out)
        )

    def renegotiate(self, session_id: str, answer_sdp: str) -> None:
        self.calls.append(("renegotiate", (session_id, answer_sdp)))

    def set_layer(self, session_id: str, mid: str, rid: str) -> None:
        self.calls.append(("layer", (session_id, mid, rid)))

    def close_tracks(self, session_id: str, mids: Sequence[str]) -> None:
        with self.changed:
            self.calls.append(("close", (session_id, list(mids))))
            self.changed.notify_all()
        self.closed.set()


@pytest.fixture(autouse=True)
def _isolate():
    reset_record_runtime_for_tests()
    yield
    reset_record_runtime_for_tests()


def _events(fn):
    """Run ``fn`` and return the record events it fanned out on ``HUB``."""
    loop = asyncio.new_event_loop()
    try:
        q = get_hub().subscribe(HUB, loop)
        try:
            fn()
            loop.call_soon(loop.stop)  # one turn of the loop delivers what was published
            loop.run_forever()
            out = []
            while not q.empty():
                out.append(q.get_nowait())
            return out
        finally:
            get_hub().unsubscribe(HUB, q)
    finally:
        loop.close()


def _publish(room: LiveRoom, who: str, *names: str) -> dict:
    return room.handle(
        who,
        "guest",
        {
            "op": "publish",
            "offer": "v=0 offer",
            "tracks": [{"mid": str(i), "name": n} for i, n in enumerate(names)],
        },
    )


def test_publish_names_tracks_in_the_room_and_announces_them():
    sfu = FakeSfu()
    room = LiveRoom(HUB, sfu)
    events = _events(lambda: _publish(room, "p_ava", "mic", "cam"))
    assert sfu.calls[0] == ("new_session", ())
    assert sfu.calls[1][1][2] == [
        {"mid": "0", "track_name": "p_ava-mic"},
        {"mid": "1", "track_name": "p_ava-cam"},
    ]
    assert events == [
        {
            "plane": "record",
            "type": "LiveTracks",
            "participant_id": "p_ava",
            "tracks": {"mic": 1, "cam": 2},
        }
    ]
    echo = _publish(room, "p_ava", "mic")
    assert echo["command_type"] == "Live" and echo["op"] == "publish"
    assert echo["sdp_type"] == "answer" and echo["sdp"] == "v=0 answer"
    # One media server session per person, kept across publishes.
    assert [c[0] for c in sfu.calls].count("new_session") == 1
    assert room.published() == {"p_ava": {"mic": 3, "cam": 2}}


def test_pull_never_shows_a_session_id_and_answer_layer_close_follow():
    sfu = FakeSfu()
    room = LiveRoom(HUB, sfu)
    _publish(room, "p_ava", "mic", "cam")
    echo = room.handle(
        "p_bea",
        "producer",
        {"op": "pull", "tracks": [{"participant_id": "p_ava", "name": "cam"}], "rid": "f"},
    )
    assert echo["sdp_type"] == "offer" and echo["renegotiate"] is True
    assert echo["tracks"] == [{"mid": "101", "name": "cam", "participant_id": "p_ava"}]
    assert "sess" not in repr(echo)
    assert sfu.calls[-1] == (
        "pull",
        ("sess2", [{"session_id": "sess1", "track_name": "p_ava-cam"}], "f"),
    )
    room.handle("p_bea", "producer", {"op": "answer", "answer": "v=0 answer"})
    assert sfu.calls[-1] == ("renegotiate", ("sess2", "v=0 answer"))
    room.handle("p_bea", "producer", {"op": "layer", "mid": "101", "rid": "h"})
    assert sfu.calls[-1] == ("layer", ("sess2", "101", "h"))
    with pytest.raises(CodedValueError) as not_received:
        room.handle("p_bea", "producer", {"op": "layer", "mid": "0", "rid": "h"})
    assert not_received.value.code == "invalid_record_request"
    room.handle("p_bea", "producer", {"op": "close", "mids": ["101"]})
    assert sfu.calls[-1] == ("close", ("sess2", ["101"]))
    listed = room.handle("p_bea", "producer", {"op": "list"})
    assert listed["published"] == {"p_ava": {"mic": 1, "cam": 2}}


def test_closing_your_own_track_tells_the_room():
    sfu = FakeSfu()
    room = LiveRoom(HUB, sfu)
    _publish(room, "p_ava", "mic", "cam")
    events = _events(lambda: room.handle("p_ava", "guest", {"op": "close", "mids": ["1"]}))
    assert list(events[-1]["tracks"]) == ["mic"]
    with pytest.raises(CodedValueError) as foreign:
        room.handle("p_ava", "guest", {"op": "close", "mids": ["999"]})
    assert foreign.value.code == "invalid_record_request"


@pytest.mark.parametrize(
    ("who", "role", "payload", "code"),
    [
        (
            "p_bea",
            "guest",
            {"op": "pull", "tracks": [{"participant_id": "p_x", "name": "cam"}]},
            "live_track_gone",
        ),
        (
            "p_bea",
            "guest",
            {"op": "pull", "tracks": [{"participant_id": "p_ava", "name": "scr"}]},
            "live_track_gone",
        ),
        (
            "p_ava",
            "guest",
            {"op": "pull", "tracks": [{"participant_id": "p_ava", "name": "cam"}]},
            "invalid_record_request",
        ),
        ("p_bea", "guest", {"op": "answer", "answer": "v=0"}, "invalid_record_request"),
        (
            "p_bea",
            "guest",
            {"op": "publish", "offer": "v=0", "tracks": []},
            "invalid_record_request",
        ),
        (
            "p_bea",
            "guest",
            {"op": "publish", "offer": "v=0", "tracks": [{"mid": "0", "name": "Cam!"}]},
            "invalid_record_request",
        ),
        (
            "p_bea",
            "guest",
            {
                "op": "publish",
                "offer": "v=0",
                "tracks": [{"mid": "0", "name": "a"}, {"mid": "0", "name": "b"}],
            },
            "invalid_record_request",
        ),
        (
            "p_bea",
            "guest",
            {
                "op": "pull",
                "tracks": [{"participant_id": "p_ava", "name": "cam", "session_id": "sess1"}],
            },
            "invalid_record_request",
        ),
        ("p_bea", "guest", {"op": "dance"}, "invalid_record_request"),
        ("p_bea", "guest", "not a dict", "invalid_record_request"),
    ],
)
def test_bad_requests_are_coded(who, role, payload, code):
    sfu = FakeSfu()
    room = LiveRoom(HUB, sfu)
    _publish(room, "p_ava", "mic", "cam")
    calls = len(sfu.calls)
    with pytest.raises(CodedValueError) as failure:
        room.handle(who, role, payload)
    assert failure.value.code == code
    assert len(sfu.calls) == calls  # refused before any media server call


def test_producers_only_watch_and_listen():
    room = LiveRoom(HUB, FakeSfu())
    with pytest.raises(RecordAuthzError):
        room.handle(
            "p_pro",
            "producer",
            {"op": "publish", "offer": "v=0", "tracks": [{"mid": "0", "name": "mic"}]},
        )


def test_a_person_who_leaves_is_dropped_and_their_tracks_close_in_the_background():
    sfu = FakeSfu()
    room = LiveRoom(HUB, sfu)
    _publish(room, "p_ava", "mic")
    room.handle(
        "p_bea", "guest", {"op": "pull", "tracks": [{"participant_id": "p_ava", "name": "mic"}]}
    )
    events = _events(lambda: room.drop("p_ava"))
    assert events[-1] == {
        "plane": "record",
        "type": "LiveTracks",
        "participant_id": "p_ava",
        "tracks": {},
    }
    assert sfu.closed.wait(5)
    assert ("close", ("sess1", ["0"])) in sfu.calls
    with pytest.raises(CodedValueError) as gone:
        room.handle(
            "p_bea", "guest", {"op": "pull", "tracks": [{"participant_id": "p_ava", "name": "mic"}]}
        )
    assert gone.value.code == "live_track_gone"
    room.drop("p_nobody")  # nothing to do


def test_media_server_failures_pass_through_coded():
    sfu = FakeSfu()

    def refuse(*_a, **_k):
        raise CodedValueError("Live video and audio couldn't start.", code="live_media_refused")

    sfu.push_tracks = refuse  # type: ignore[method-assign]
    room = LiveRoom(HUB, sfu)
    with pytest.raises(CodedValueError) as failure:
        _publish(room, "p_ava", "mic")
    assert failure.value.code == "live_media_refused"
    assert room.published() == {}


def test_no_media_server_means_live_commands_are_off(monkeypatch):
    monkeypatch.delenv("PODCAST_LIVE_MEDIA_PROVIDER", raising=False)
    live_media.set_live_media_provider_for_tests(None)
    assert live_room(HUB, "s1") is None
    reply = live_media.answer(
        None, "p_ava", "guest", {"op": "list", "request_id": "r1"}, None, None, 0
    )
    assert reply["error"]["code"] == "live_media_off"
    assert reply["request_id"] == "r1" and reply["op"] == "list"


def test_refusals_come_back_as_the_commands_own_reply():
    room = LiveRoom(HUB, FakeSfu())
    gone = live_media.answer(
        room,
        "p_bea",
        "guest",
        {"op": "pull", "request_id": "q-7", "tracks": [{"participant_id": "p_x", "name": "mic"}]},
        None,
        None,
        0,
    )
    assert gone["error"] == {
        "code": "live_track_gone",
        "detail": "That person's live video or audio has stopped. Your recording on this device carries on.",
    }
    assert gone["request_id"] == "q-7"
    odd = live_media.answer(room, "p_bea", "guest", {"op": ["x"], "request_id": 5}, None, None, 0)
    assert odd["error"]["code"] == "invalid_record_request" and "op" not in odd
    bad = live_media.answer(
        room, "p_bea", "guest", {"op": "dance", "request_id": "x y"}, None, None, 0
    )
    assert bad["error"]["code"] == "invalid_record_request"
    assert "request_id" not in bad and "op" not in bad
    ok = live_media.answer(
        room, "p_bea", "guest", {"op": "list", "request_id": "q-8"}, None, None, 0
    )
    assert ok["request_id"] == "q-8" and "error" not in ok
    with pytest.raises(RecordAuthzError):  # a permission refusal still raises
        live_media.answer(
            room,
            "p_pro",
            "producer",
            {"op": "publish", "offer": "v=0", "tracks": [{"mid": "0", "name": "mic"}]},
            None,
            None,
            0,
        )


def test_a_new_room_starts_with_no_live_state():
    live_media.set_live_media_provider_for_tests(FakeSfu())
    first = live_room(HUB, "s1")
    assert live_room(HUB, "s1") is first
    assert live_room(HUB, "s2") is not first


def test_the_provider_comes_from_the_settings(monkeypatch):
    monkeypatch.setenv("PODCAST_LIVE_MEDIA_PROVIDER", "cloudflare")
    monkeypatch.setenv("PODCAST_CLOUDFLARE_SFU_APP_ID", "app123")
    monkeypatch.setenv("PODCAST_CLOUDFLARE_SFU_APP_SECRET", "sekret-value")
    assert type(live_media.live_media_provider()).__name__ == "CloudflareSfu"
    assert live_media_mode() == "sfu"
    monkeypatch.delenv("PODCAST_LIVE_MEDIA_PROVIDER")
    assert live_media_mode() == "sfu"  # read once: settings change only with a restart
    live_media.reset_live_media_for_tests()
    assert live_media_mode() == "mesh"
    assert live_media.live_media_provider() is None


# --- over the record socket ----------------------------------------------------------------


def _room(minimal_project, sample_wav):
    proj = load_project(minimal_project)
    art = Path(proj.workspace_dir) / "artifacts"
    art.mkdir(parents=True, exist_ok=True)
    (art / "premix.wav").write_bytes(sample_wav.read_bytes())
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    return ShareService(ws).create_record_room(), TestClient(create_app())


def _join(sock, name: str) -> str:
    sock.send_json(
        {
            "type": "Record",
            "command_type": "Join",
            "payload": {"display_name": name},
            "client_seq": 1,
        }
    )
    pid = _until(sock, lambda m: m.get("type") == "Echo")["participant_id"]
    _until(sock, lambda m: m.get("type") == "Snapshot")
    return pid


def _until(sock, predicate, n: int = 40):
    for _ in range(n):
        msg = sock.receive_json()
        if predicate(msg):
            return msg
    raise AssertionError("expected message not received")


def _live(sock, payload, seq):
    sock.send_json(
        {"type": "Record", "command_type": "Live", "payload": payload, "client_seq": seq}
    )


def test_guests_publish_and_pull_over_the_record_socket(minimal_project, sample_wav, tmp_workspace):
    sfu = FakeSfu()
    live_media.set_live_media_provider_for_tests(sfu)
    room, client = _room(minimal_project, sample_wav)
    token = room["guest"]["token"]
    big_offer = "v=0\r\n" + "a=x\r\n" * 1200  # a real offer is bigger than a plain frame
    assert len(big_offer) > GUEST_FRAME_MAX_BYTES
    with client.websocket_connect(f"/api/rec/{token}/ws?name=Ava") as a:
        pid_a = _join(a, "Ava")
        with client.websocket_connect(f"/api/rec/{token}/ws?name=Bea") as b:
            _join(b, "Bea")
            _live(
                a, {"op": "publish", "offer": big_offer, "tracks": [{"mid": "0", "name": "mic"}]}, 2
            )
            echo = _until(a, lambda m: m.get("command_type") == "Live")
            assert echo["type"] == "Echo" and echo["sdp"] == "v=0 answer"
            told = _until(b, lambda m: m.get("type") == "LiveTracks")
            assert told == {
                "plane": "record",
                "type": "LiveTracks",
                "participant_id": pid_a,
                "tracks": {"mic": 1},
            }
            _live(b, {"op": "pull", "tracks": [{"participant_id": pid_a, "name": "mic"}]}, 2)
            pulled = _until(b, lambda m: m.get("command_type") == "Live")
            assert pulled["tracks"][0]["participant_id"] == pid_a
            assert pulled["sdp_type"] == "offer"
            _live(b, {"op": "pull", "tracks": [{"participant_id": "p_gone", "name": "mic"}]}, 3)
            err = _until(b, lambda m: m.get("command_type") == "Live")
            assert err["error"]["code"] == "live_track_gone"
    assert sfu.calls[1][1][1] == big_offer


def test_live_is_refused_without_a_media_server(minimal_project, sample_wav, tmp_workspace):
    live_media.set_live_media_provider_for_tests(None)
    room, client = _room(minimal_project, sample_wav)
    token = room["guest"]["token"]
    with client.websocket_connect(f"/api/rec/{token}/ws?name=Ava") as a:
        _join(a, "Ava")
        _live(a, {"op": "list"}, 2)
        err = _until(a, lambda m: m.get("command_type") == "Live")
        assert err["error"]["code"] == "live_media_off"
        assert "carries on" in err["error"]["detail"]


def test_live_needs_a_join_first(minimal_project, sample_wav, tmp_workspace):
    live_media.set_live_media_provider_for_tests(FakeSfu())
    room, client = _room(minimal_project, sample_wav)
    token = room["guest"]["token"]
    with client.websocket_connect(f"/api/rec/{token}/ws?name=Ava") as a:
        _live(a, {"op": "list"}, 1)
        err = _until(a, lambda m: m.get("type") == "Error")
        assert err["code"] == "join_first"


def test_bootstrap_says_how_live_media_travels(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    monkeypatch.delenv("PODCAST_LIVE_MEDIA_PROVIDER", raising=False)
    room, client = _room(minimal_project, sample_wav)
    token = room["guest"]["token"]
    body = client.get(f"/api/rec/{token}/bootstrap").json()
    assert body["room"]["live_media"] == "mesh"
    assert body["room"]["recorded_cap"] == 4
    monkeypatch.setenv("PODCAST_LIVE_MEDIA_PROVIDER", "cloudflare")
    monkeypatch.setenv("PODCAST_CLOUDFLARE_SFU_APP_ID", "app123")
    monkeypatch.setenv("PODCAST_CLOUDFLARE_SFU_APP_SECRET", "sekret-value")
    live_media.reset_live_media_for_tests()
    body = client.get(f"/api/rec/{token}/bootstrap").json()
    assert body["room"]["live_media"] == "sfu"
    assert body["room"]["recorded_cap"] == 10


def test_leaving_the_room_closes_their_live_tracks(minimal_project, sample_wav, tmp_workspace):
    sfu = FakeSfu()
    live_media.set_live_media_provider_for_tests(sfu)
    room, client = _room(minimal_project, sample_wav)
    token = room["guest"]["token"]
    with client.websocket_connect(f"/api/rec/{token}/ws?name=Bea") as b:
        _join(b, "Bea")
        with client.websocket_connect(f"/api/rec/{token}/ws?name=Ava") as a:
            pid_a = _join(a, "Ava")
            _live(a, {"op": "publish", "offer": "v=0", "tracks": [{"mid": "0", "name": "mic"}]}, 2)
            _until(a, lambda m: m.get("command_type") == "Live")
            _until(b, lambda m: m.get("type") == "LiveTracks" and list(m["tracks"]) == ["mic"])
            a.close(code=4100)  # the person chose Leave: no reconnect hold
        told = _until(b, lambda m: m.get("type") == "LiveTracks" and m["tracks"] == {})
        assert told["participant_id"] == pid_a
    assert sfu.closed.wait(5)
    assert ("close", ("sess1", ["0"])) in sfu.calls


def test_a_new_browser_connection_gets_a_new_media_server_session():
    sfu = FakeSfu()
    room = LiveRoom(HUB, sfu)
    pub = {"op": "publish", "offer": "v=0", "tracks": [{"mid": "0", "name": "mic"}]}
    room.handle("p_ava", "guest", pub, connection_id="c1")
    room.handle("p_ava", "guest", pub, connection_id="c1")
    assert [c[0] for c in sfu.calls].count("new_session") == 1
    events = _events(lambda: room.handle("p_ava", "guest", pub, connection_id="c2"))
    # The old connection's tracks stopped, then the new ones started, on a new session.
    assert [list(e["tracks"]) for e in events] == [[], ["mic"]]
    assert [c[0] for c in sfu.calls].count("new_session") == 2
    assert sfu.closed.wait(5)
    assert ("close", ("sess1", ["0"])) in sfu.calls
    assert [c[1][0] for c in sfu.calls if c[0] == "push"] == ["sess1", "sess1", "sess2"]


def test_someone_forgotten_mid_call_does_not_come_back():
    sfu = FakeSfu()
    room = LiveRoom(HUB, sfu)
    start = sfu.new_session

    def slow_session() -> str:
        sid = start()
        room.drop("p_ava")  # removed while the media server call ran
        return sid

    sfu.new_session = slow_session  # type: ignore[method-assign]
    with pytest.raises(RecordStateError):
        _publish(room, "p_ava", "mic")
    assert room.published() == {}
    assert not any(c[0] == "push" for c in sfu.calls)


def _closes(sfu: FakeSfu, call: tuple) -> bool:
    """Wait for a background close to reach the media server."""
    with sfu.changed:
        return sfu.changed.wait_for(lambda: call in sfu.calls, timeout=5)


def test_tracks_set_up_for_someone_forgotten_mid_call_are_closed():
    sfu = FakeSfu()
    room = LiveRoom(HUB, sfu)
    _publish(room, "p_ava", "mic")  # p_ava has a session already, mic on mid 0
    push = sfu.push_tracks

    def push_then_removed(*a, **k):
        result = push(*a, **k)
        room.drop("p_ava")
        return result

    sfu.push_tracks = push_then_removed  # type: ignore[method-assign]
    cam = {"op": "publish", "offer": "v=0", "tracks": [{"mid": "7", "name": "cam"}]}
    with pytest.raises(RecordStateError):
        room.handle("p_ava", "guest", cam)
    assert room.published() == {}
    assert _closes(sfu, ("close", ("sess1", ["7"])))  # the new track, not only the old one


def test_a_removal_while_a_command_waits_refuses_it():
    sfu = FakeSfu()
    room = LiveRoom(HUB, sfu)
    epoch = room.epoch("p_ava")  # the room checked them here
    room.drop("p_ava")  # then they were removed, before the command ran
    with pytest.raises(RecordStateError):
        room.handle(
            "p_ava",
            "guest",
            {"op": "publish", "offer": "v=0", "tracks": [{"mid": "0", "name": "mic"}]},
            epoch=epoch,
        )
    assert sfu.calls == []
    assert room.published() == {}


def test_the_newest_connection_takes_over_and_an_older_one_changes_nothing():
    sfu = FakeSfu()
    room = LiveRoom(HUB, sfu)
    pub = {"op": "publish", "offer": "v=0", "tracks": [{"mid": "0", "name": "mic"}]}
    room.handle("p_host", "host", pub, connection_id="tab1")
    # Another tab only looking does not take over.
    assert room.handle("p_host", "host", {"op": "list"}, connection_id="tab2")["published"] == {
        "p_host": {"mic": 1}
    }
    with pytest.raises(RecordStateError, match="stale_connection"):
        room.handle("p_host", "host", {"op": "answer", "answer": "v=0"}, connection_id="tab2")
    room.handle("p_host", "host", pub, connection_id="tab2")
    with pytest.raises(RecordStateError, match="stale_connection"):
        room.handle("p_host", "host", {"op": "close", "mids": ["0"]}, connection_id="tab1")
    assert [c[1][0] for c in sfu.calls if c[0] == "push"] == ["sess1", "sess2"]


def test_a_restarted_monitor_on_the_same_socket_gets_a_new_session():
    sfu = FakeSfu()
    room = LiveRoom(HUB, sfu)
    pub = {"op": "publish", "offer": "v=0", "tracks": [{"mid": "0", "name": "mic"}]}
    room.handle("p_ava", "guest", {**pub, "peer": "pc1"}, connection_id="c1")
    room.handle("p_ava", "guest", {**pub, "peer": "pc1"}, connection_id="c1")
    assert [c for c, _ in sfu.calls].count("new_session") == 1
    room.handle("p_ava", "guest", {**pub, "peer": "pc2"}, connection_id="c1")
    assert [c for c, _ in sfu.calls].count("new_session") == 2
    assert _closes(sfu, ("close", ("sess1", ["0"])))
    with pytest.raises(RecordStateError, match="stale_connection"):
        room.handle(
            "p_ava", "guest", {"op": "answer", "answer": "v=0", "peer": "pc1"}, connection_id="c1"
        )
    # A restart that only looks (nothing to send yet) still lets go of the old session.
    room.handle("p_ava", "guest", {"op": "list", "peer": "pc3"}, connection_id="c1")
    assert _closes(sfu, ("close", ("sess2", ["0"])))
    assert room.published() == {}
    # Another socket that only looks takes nothing over.
    room.handle("p_ava", "guest", {**pub, "peer": "pc4"}, connection_id="c1")
    room.handle("p_ava", "guest", {"op": "list", "peer": "pcx"}, connection_id="c9")
    assert list(room.published()["p_ava"]) == ["mic"]


def test_a_republished_track_never_reuses_a_revision():
    room = LiveRoom(HUB, FakeSfu())
    seen = []
    for _ in range(2):
        events = _events(lambda: _publish(room, "p_ava", "mic"))
        seen.append(events[-1]["tracks"]["mic"])
    room.drop("p_ava")
    _publish(room, "p_ava", "mic")
    seen.append(room.published()["p_ava"]["mic"])
    assert seen == sorted(set(seen))


def test_publishing_is_capped_and_a_moved_track_closes_its_old_one():
    sfu = FakeSfu()
    room = LiveRoom(HUB, sfu)
    _publish(room, "p_ava", *[f"t{i}" for i in range(live_media.MAX_PUBLISHED_TRACKS)])
    with pytest.raises(CodedValueError) as capped:
        room.handle(
            "p_ava",
            "guest",
            {"op": "publish", "offer": "v=0", "tracks": [{"mid": "50", "name": "extra"}]},
        )
    assert capped.value.code == "live_media_refused"
    room.handle(
        "p_ava", "guest", {"op": "publish", "offer": "v=0", "tracks": [{"mid": "60", "name": "t0"}]}
    )
    assert _closes(sfu, ("close", ("sess1", ["0"])))
    assert len(room.published()["p_ava"]) == live_media.MAX_PUBLISHED_TRACKS


def test_a_close_that_finishes_after_a_drop_announces_nothing():
    sfu = FakeSfu()
    room = LiveRoom(HUB, sfu)
    _publish(room, "p_ava", "mic", "cam")
    close = sfu.close_tracks

    def close_then_dropped(session_id, mids):
        close(session_id, mids)
        room.drop("p_ava")

    sfu.close_tracks = close_then_dropped  # type: ignore[method-assign]
    events = _events(lambda: room.handle("p_ava", "guest", {"op": "close", "mids": ["1"]}))
    assert [e["tracks"] for e in events] == [{}]


def test_a_removed_persons_tracks_cannot_be_pulled():
    room = LiveRoom(HUB, FakeSfu())
    _publish(room, "p_ava", "mic")
    pull = {"op": "pull", "tracks": [{"participant_id": "p_ava", "name": "mic"}]}
    with pytest.raises(CodedValueError) as gone:
        room.handle("p_bea", "guest", pull, roster={"p_bea", "p_host"})
    assert gone.value.code == "live_track_gone"
    room.handle("p_bea", "guest", pull, roster={"p_bea", "p_ava"})


def test_receiving_is_capped():
    room = LiveRoom(HUB, FakeSfu())
    _publish(room, "p_ava", *[f"t{i}" for i in range(8)])
    pull = {
        "op": "pull",
        "tracks": [{"participant_id": "p_ava", "name": f"t{i}"} for i in range(8)],
    }
    for _ in range(live_media.MAX_PULLED_TRACKS // 8):
        room.handle("p_bea", "guest", pull)
    with pytest.raises(CodedValueError) as capped:
        room.handle("p_bea", "guest", pull)
    assert capped.value.code == "live_media_refused"


def _guest_in_room(minimal_project, sample_wav):
    room, _client = _room(minimal_project, sample_wav)
    ws = ProjectWorkspace.open(minimal_project)
    svc = RecordSessionService(ws.project, session_id=room["session_id"])
    echo, _snap = svc.join(
        share_id=room["guest"]["id"],
        role="guest",
        display_name="Ava",
        client_id="rec-c1",
        connection_id="c1",
        capabilities=["join", "monitor"],
        client_seq=1,
    )
    return svc, echo["participant_id"]


def test_live_is_checked_like_a_signal(minimal_project, sample_wav, tmp_workspace):
    sfu = FakeSfu()
    live_media.set_live_media_provider_for_tests(sfu)
    svc, pid = _guest_in_room(minimal_project, sample_wav)
    ask = {"participant_id": pid, "payload": {"op": "list"}, "role": "guest"}
    assert svc.live(connection_id="c1", capabilities=["join", "monitor"], **ask)["op"] == "list"
    with pytest.raises(RecordAuthzError):
        svc.live(connection_id="c1", capabilities=["join"], **ask)
    stale = svc.live(
        connection_id="c-old",
        capabilities=["join", "monitor"],
        **{**ask, "payload": {"op": "list", "request_id": "r9"}},
    )
    assert stale["error"]["code"] == "stale_connection" and stale["request_id"] == "r9"
    nobody = svc.live(
        connection_id="c1",
        capabilities=["join", "monitor"],
        **{**ask, "participant_id": "p_nobody"},
    )
    assert nobody["error"]["code"] == "participant_removed"


def test_removing_someone_drops_their_live_tracks_at_once(
    minimal_project, sample_wav, tmp_workspace
):
    sfu = FakeSfu()
    live_media.set_live_media_provider_for_tests(sfu)
    svc, pid = _guest_in_room(minimal_project, sample_wav)
    caps = ["join", "monitor"]
    svc.live(
        participant_id=pid,
        connection_id="c1",
        payload={"op": "publish", "offer": "v=0", "tracks": [{"mid": "0", "name": "mic"}]},
        role="guest",
        capabilities=caps,
    )
    svc.submit(
        RecordCommand.parse(
            command_type="Join",
            payload={"display_name": "Host"},
            client_id="c-host",
            role="host",
            participant_id="p_host",
            client_seq=next_record_client_seq(),
        ),
        now_wall_ms=0,
    )
    assert live_media.live_room(svc._hub_key, svc.session_id).published() == {pid: {"mic": 1}}
    svc.submit(
        RecordCommand.parse(
            command_type="RemoveParticipant",
            payload={"participant_id": pid},
            client_id="c-host",
            role="host",
            participant_id="p_host",
            client_seq=next_record_client_seq(),
        ),
        now_wall_ms=0,
    )
    assert live_media.live_room(svc._hub_key, svc.session_id).published() == {}
    assert sfu.closed.wait(5)
    after = svc.live(
        participant_id=pid,
        connection_id="c1",
        payload={"op": "list"},
        role="guest",
        capabilities=caps,
    )
    assert after["error"]["code"] == "participant_removed"


def test_ice_servers_say_how_live_media_travels(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    room, client = _room(minimal_project, sample_wav)
    token = room["guest"]["token"]
    with client.websocket_connect(f"/api/rec/{token}/ws?name=Ava") as a:
        _join(a, "Ava")
        assert client.get(f"/api/rec/{token}/ice-servers").json()["live_media"] == "mesh"
        monkeypatch.setenv("PODCAST_LIVE_MEDIA_PROVIDER", "cloudflare")
        monkeypatch.setenv("PODCAST_CLOUDFLARE_SFU_APP_ID", "app123")
        monkeypatch.setenv("PODCAST_CLOUDFLARE_SFU_APP_SECRET", "sekret-value")
        live_media.reset_live_media_for_tests()
        guest = client.get(f"/api/rec/{token}/ice-servers").json()
        assert guest["live_media"] == "sfu"
        assert "sekret-value" not in str(guest)
        host = client.get("/api/record/ice-servers", params={"path": str(minimal_project)})
        assert host.status_code == 200
        assert host.json()["live_media"] == "sfu"

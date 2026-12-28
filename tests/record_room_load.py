"""What the record page sends when a full media server room joins (#6557).

The mix and the timing follow the web client:

- ``useRecordSync``: ``Join`` on open, a ``Heartbeat`` every 5 s after it.
- ``useGuestRoom``: ``HeadphonesAck`` and, at Join, ``Consent`` (producers send neither).
- ``monitor/liveKeys.ts``: an ``E2ee`` hello at once, then every 2.5 s until a key
  arrives and every 5 s after; the host seals the key for each hello.
- ``monitor/sfu.ts`` and ``useSfuVideoWants``: ``list``, ``publish`` for the microphone
  and for the camera (not producers), then for each other publisher a ``pull`` and an
  ``answer`` for the microphone and again for the camera, and a ``layer`` switch once
  the tiles are measured as small. (``start()`` queues the publishes ahead of ``list``;
  the order does not change the counts.)

A page is a generator: it yields a frame and is sent the room's reply to it.
"""

from __future__ import annotations

from collections.abc import Generator, Mapping, Sequence
from typing import Any

from tests.record_sdp import audio_section, session_offer, video_section

RECORDED = 10
PRODUCERS = 2
HELLO_TICK_S = 2.5
FIRST_MINUTE_TICKS = 24

Frame = dict[str, Any]
Page = Generator[Frame, Mapping[str, Any], None]


def command(command_type: str, payload: Mapping[str, object] | None = None) -> Frame:
    return {
        "type": "Record",
        "command_type": command_type,
        "payload": dict(payload or {}),
        "client_seq": 1_000_000,
    }


def join(name: str) -> Frame:
    return command("Join", {"display_name": name})


def heartbeat() -> Frame:
    return command("Heartbeat")


def hello() -> Frame:
    # The exchange key is a P-256 point, a dot and an ML-KEM-768 public key.
    return command(
        "E2ee", {"kind": "hello", "public_key": "A" * 87 + "." + "B" * 1579, "proof": "C" * 43}
    )


def seal(to: str) -> Frame:
    wrapped = {
        "epoch": 1,
        "keyId": 1,
        "ephemeral": "D" * 87,
        "kem": "E" * 1451,
        "iv": "F" * 16,
        "sealed": "G" * 64,
        "host": "H" * 87,
        "signature": "I" * 86,
    }
    return command("E2ee", {"kind": "key", "to": to, "wrapped": wrapped})


def description(own: int, pulled: Sequence[str]) -> str:
    """One browser's SDP: ``own`` tracks up (microphone, camera), then each one pulled."""
    kinds = [audio_section, video_section][:own]
    sections = [kind(str(n)) for n, kind in enumerate(kinds)]
    for name in pulled:
        kind = audio_section if name == "mic" else video_section
        sections.append(kind(str(len(sections)), "recvonly"))
    return session_offer(sections)


def guest_commands(*, recorded: bool) -> list[Frame]:
    """A guest page's room commands at Join, before its media starts."""
    return (
        [command("HeadphonesAck", {"ok": True}), command("Consent", {"accepted": True})]
        if recorded
        else []
    ) + [hello()]


def live_join(me: str, publishers: Sequence[str], *, publishes: bool, peer: str = "a") -> Page:
    """Every ``Live`` request of one page joining a room where ``publishers`` publish.
    ``peer`` names its media connection, a new one each time it is rebuilt."""
    ids = iter(range(1, 1000))

    def live(op: str, **fields: object) -> Frame:
        return command("Live", {"op": op, "request_id": f"l{next(ids)}", "peer": peer, **fields})

    yield live("list")
    own = 0
    if publishes:
        for mid, name in enumerate(("mic", "cam")):
            own += 1
            yield live(
                "publish", offer=description(own, []), tracks=[{"mid": str(mid), "name": name}]
            )
    pulled: list[str] = []
    cameras: list[str] = []
    for other in publishers:
        if other == me:
            continue
        for name in ("mic", "cam"):
            reply = yield live("pull", tracks=[{"participant_id": other, "name": name}])
            pulled.append(name)
            yield live("answer", answer=description(own, pulled))
            if name == "cam":
                cameras.append(reply["tracks"][0]["mid"])
    for mid in cameras:
        yield live("layer", mid=mid, rid="s")

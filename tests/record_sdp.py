"""Chromium-like SDP for media server room tests (#6557).

A camera section with every codec Chromium offers is about 4,000 characters, an audio one about
1,000, and the two with the session lines about 5,400.
"""

from __future__ import annotations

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


def video_section(mid: str, direction: str = "sendonly") -> str:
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


def audio_section(mid: str, direction: str = "sendonly") -> str:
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


def session_offer(sections: list[str]) -> str:
    mids = " ".join(str(n) for n in range(len(sections)))
    header = (
        "v=0\r\no=- 4611731400430051336 2 IN IP4 127.0.0.1\r\ns=-\r\nt=0 0\r\n"
        f"a=group:BUNDLE {mids}\r\na=extmap-allow-mixed\r\na=msid-semantic: WMS\r\n"
    )
    return header + "".join(sections)


def room_offer(people: int, *, cameras: bool = True, screens: bool = False) -> str:
    """One person's offer in a room of ``people``: their own tracks up, everyone else's down."""
    kinds = [audio_section] + ([video_section] if cameras else [])
    kinds += [video_section] if screens else []
    sections = [kind(str(n)) for n, kind in enumerate(kinds)]
    for _other in range(people - 1):
        sections += [kind(str(len(sections)), "recvonly") for kind in kinds]
    return session_offer(sections)


def live_frame(payload: dict[str, object]) -> dict[str, object]:
    return {"type": "Record", "command_type": "Live", "payload": payload, "client_seq": 2**53}


def publish(offer: str, tracks: int = 2) -> dict[str, object]:
    return {
        "op": "publish",
        "offer": offer,
        "tracks": [{"mid": f"{n:032d}", "name": "c" * 24} for n in range(tracks)],
        "request_id": "r" * 32,
        "peer": "p" * 32,
    }

"""The host app packs big answers at a light level, for a faster answer (#6503)."""

from __future__ import annotations

import zlib

from fastapi.testclient import TestClient

from podcast_mcp.gui.server import create_app


def test_a_big_answer_is_packed_at_a_light_level() -> None:
    app = create_app()
    text = "".join(f'{{"id":"w{n}","start":{n / 7:.6f}}},' for n in range(20_000))

    @app.get("/api/probe-big")
    def big() -> str:
        return text

    client = TestClient(app)
    with client.stream("GET", "/api/probe-big", headers={"accept-encoding": "gzip"}) as answer:
        assert answer.headers["content-encoding"] == "gzip"
        packed = b"".join(answer.iter_raw())
    plain = zlib.decompress(packed, wbits=31)

    def size(level: int) -> int:
        packer = zlib.compressobj(level, zlib.DEFLATED, 31)
        return len(packer.compress(plain) + packer.flush())

    assert abs(len(packed) - size(5)) < abs(len(packed) - size(9))
    assert size(5) < 1.1 * size(9)

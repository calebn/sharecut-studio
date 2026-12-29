"""Record guests share one link: its limits are sized for a full room, and each person has their own."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from tests.video_guest_fixtures import VideoRoom, presign_body, sha, video_room

import podcast_mcp.services.record.reducer as reducer
import podcast_mcp.services.record.state as record_state
import podcast_mcp.services.remote_mcp.limits as limits

PAYLOAD = b"v" * 4096


@pytest.fixture
def limiters(monkeypatch: pytest.MonkeyPatch) -> Any:
    def build() -> limits.HostLimiters:
        built = limits.HostLimiters(clock=lambda: 0.0)
        monkeypatch.setattr(limits, "get_host_limiters", lambda: built)
        return built

    return build


@pytest.fixture
def room(
    minimal_project: Path, sample_wav: Path, tmp_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[VideoRoom]:
    monkeypatch.setattr(record_state, "recorded_cap", lambda: 10)
    monkeypatch.setattr(reducer, "recorded_cap", lambda: 10)
    with video_room(minimal_project, sample_wav, monkeypatch, guests=9) as built:
        yield built


def audio(room: VideoRoom, method: str, tail: str, headers: dict[str, str], **kw: Any) -> Any:
    return room.http.request(method, f"/api/rec/{room.token}/upload{tail}", headers=headers, **kw)


def part(seq: int = 0) -> dict[str, Any]:
    return {
        "take_index": 0,
        "segment_index": 0,
        "part_seq": seq,
        "byte_length": len(PAYLOAD),
        "sha256": sha(PAYLOAD),
    }


def video_part() -> dict[str, Any]:
    return {"take_index": 0, "segment_index": 0, "sha256": sha(PAYLOAD)}


ROUTES: dict[str, tuple[str, Any]] = {
    "upload status": ("READ", lambda r, h: audio(r, "GET", "", h)),
    "upload": (
        "MUTATE",
        lambda r, h: audio(r, "POST", "", h, params={**part(), "final": False}, content=PAYLOAD),
    ),
    "presign": ("MUTATE", lambda r, h: audio(r, "POST", "/presign", h, json=part())),
    "commit": (
        "MUTATE",
        lambda r, h: audio(r, "POST", "/commit", h, json={**part(), "object_key": "nope"}),
    ),
    "delete": (
        "MUTATE",
        lambda r, h: audio(r, "DELETE", "", h, params={"kind": "room_tone"}),
    ),
    "video status": ("READ", lambda r, h: r.http.get(r.url(), headers=h)),
    "video presign": (
        "VIDEO_UPLOAD",
        lambda r, h: r.http.post(r.url("/presign"), json=presign_body(PAYLOAD), headers=h),
    ),
    "video complete": (
        "VIDEO_UPLOAD",
        lambda r, h: r.http.post(r.url("/complete"), json=video_part(), headers=h),
    ),
}


def test_nine_guests_save_a_five_minute_take_without_a_429(room: VideoRoom, limiters: Any) -> None:
    limiters()
    statuses = [
        audio(room, "POST", "/presign", guest.headers, json=part(seq)).status_code
        for guest in room.guests
        for _post in range(2)
        for seq in range(10)
    ]
    assert statuses == [200] * 180


@pytest.mark.parametrize("name", list(ROUTES))
def test_each_guest_has_their_own_limit_on_every_record_route(
    room: VideoRoom, limiters: Any, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    env, send = ROUTES[name]
    person = "VIDEO_UPLOAD" if env == "VIDEO_UPLOAD" else f"RECORD_{env}"
    monkeypatch.setenv(f"PODCAST_RATE_LIMIT_{person}_BURST", "1")
    limiters()
    first, second = room.guests[0].headers, room.guests[1].headers
    assert send(room, first).status_code != 429
    refused = send(room, first)
    assert refused.status_code == 429
    assert int(refused.headers["retry-after"]) >= 1
    assert send(room, second).status_code != 429


@pytest.mark.parametrize("name", list(ROUTES))
def test_the_link_limit_holds_before_anyone_is_checked(
    room: VideoRoom, limiters: Any, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    env, send = ROUTES[name]
    monkeypatch.setenv(f"PODCAST_RATE_LIMIT_RECORD_LINK_{env}_BURST", "1")
    limiters()
    forged = {**room.guests[0].headers, "X-Record-Lease": "nope"}
    assert send(room, forged).status_code == 403
    assert send(room, room.guests[1].headers).status_code == 429


def test_forged_people_get_no_bucket_and_spend_nobody_elses(room: VideoRoom, limiters: Any) -> None:
    built = limiters()
    victim = room.guests[0]
    assert audio(room, "POST", "/presign", victim.headers, json=part()).status_code == 200
    held = len(built.record_mutate._buckets)
    for i in range(100):
        headers = {
            **victim.headers,
            "X-Record-Participant": victim.pid if i % 2 else f"p_{i:012x}",
            "X-Record-Lease": "nope",
        }
        assert audio(room, "POST", "/presign", headers, json=part()).status_code != 200
    assert len(built.record_mutate._buckets) == held
    statuses = [
        audio(room, "POST", "/presign", victim.headers, json=part()).status_code for _ in range(19)
    ]
    assert statuses == [200] * 19


def test_a_guest_over_their_own_limit_leaves_the_links_to_the_others(
    room: VideoRoom, limiters: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_RATE_LIMIT_RECORD_MUTATE_BURST", "1")
    monkeypatch.setenv("PODCAST_RATE_LIMIT_RECORD_LINK_MUTATE_BURST", "2")
    limiters()
    send = ROUTES["presign"][1]
    first, second = room.guests[0].headers, room.guests[1].headers
    assert [send(room, first).status_code for _ in range(4)] == [200, 429, 429, 429]
    assert send(room, second).status_code == 200

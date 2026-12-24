"""``list_record_sessions``: camera video per person, and of people the host removed."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from tests.test_record_landing import _cmd
from tests.video_guest_fixtures import consent, video_room

from podcast_mcp.gui.response_schemas_record import RecordSessionsListResponse
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.record import list_record_sessions
from podcast_mcp.services.record.sessions_video import (
    recorded_until,
    session_videos,
    summarize_video,
)
from podcast_mcp.services.record.state import RecordSnapshot
from podcast_mcp.services.record.upload import RecordUploadService
from podcast_mcp.services.record.video_segment_store import (
    VideoSegmentReason,
    VideoSegmentState,
    VideoSegmentTotal,
)
from podcast_mcp.services.record.video_upload_caps import VIDEO_PRESIGN_TTL_S

_S = VideoSegmentState
_R = VideoSegmentReason
PAYLOAD = b"video" * 100


def _totals(
    *items: tuple[VideoSegmentState, VideoSegmentReason | None, float], lapsed: bool = False
) -> list[VideoSegmentTotal]:
    return [
        VideoSegmentTotal("p1", 0, state, None if reason is None else reason.value, lapsed, seconds)
        for state, reason, seconds in items
    ]


def test_each_state_counts_once_in_the_words_the_host_reads() -> None:
    video = summarize_video(
        _totals(
            (_S.LANDED, None, 300),
            (_S.OPEN, None, 10),
            (_S.COMPLETING, None, 20),
            (_S.UPLOADED, None, 30),
            (_S.STAGED, _R.PROJECT_BUSY, 40),
            (_S.REFUSED, _R.CONSENT_WITHDRAWN, 50),
            (_S.REFUSED, _R.PERSON_REMOVED, 60),
            (_S.EXPIRED, None, 70),
            (_S.REFUSED, _R.NOT_RECORDED_ROLE, 80),
            (_S.FAILED, _R.NOT_VIDEO, 90),
            (_S.LAND_FAILED, _R.SEGMENT_OVERLAP, 100),
            (_S.DISCARDED, None, 1_000),
        ),
        ended=True,
    )["p1"]
    assert video == {
        "saved_sec": 300,
        "arriving_sec": 100,
        "held": [],
        "not_agreed_sec": 50,
        "unfinished_sec": 130,
        "failed_sec": 270,
    }


def test_every_state_is_sorted() -> None:
    for state in _S:
        video = summarize_video(_totals((state, None, 5)), ended=False)
        assert bool(video) is (state is not _S.DISCARDED)


def test_a_discarded_take_does_not_take_another_takes_video_along(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with video_room(minimal_project, sample_wav, monkeypatch) as built:
        svc = built.service()
        svc.submit(_cmd("Start"), now_wall_ms=30_000)
        svc.submit(_cmd("Stop"), now_wall_ms=50_000)
        built.upload(PAYLOAD)
        built.upload(PAYLOAD, take_index=1, duration_sec=3.0)
        project = ProjectWorkspace.open(built.ws.path).project
        videos = session_videos(project, built.sid, ended=False, tombstoned={0})
        assert videos[built.guests[0].pid]["arriving_sec"] == 3.0


@pytest.mark.parametrize(
    ("lapsed", "ended", "bucket"),
    [
        (True, True, "unfinished_sec"),
        (True, False, "arriving_sec"),
        (False, True, "arriving_sec"),
    ],
)
def test_an_upload_left_open_when_the_room_ended_is_not_still_arriving(
    lapsed: bool, ended: bool, bucket: str
) -> None:
    video = summarize_video(_totals((_S.OPEN, None, 5.0), lapsed=lapsed), ended=ended)["p1"]
    assert video[bucket] == 5.0


def test_video_that_waits_is_summed_by_reason_what_the_host_can_fix_first() -> None:
    video = summarize_video(
        _totals(
            (_S.STAGED, _R.WAITING_AUDIO, 5.0),
            (_S.UPLOADED, _R.DISK_FULL, 6.0),
            (_S.COMPLETING, _R.TAKE_OPEN, 7.0),
            (_S.LANDED, _R.WAITING_AUDIO, 8.0),
        )
        + _totals((_S.UPLOADED, _R.WAITING_AUDIO, 1.0)),
        ended=True,
    )["p1"]
    assert video["held"] == [
        {"reason": "disk_full", "sec": 6.0},
        {"reason": "waiting_audio", "sec": 6.0},
    ]
    assert (video["arriving_sec"], video["saved_sec"]) == (7.0, 8.0)


def test_the_list_shows_a_guests_video_and_a_removed_guests_apart(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with video_room(minimal_project, sample_wav, monkeypatch, guests=2, stop=False) as built:
        stays, removed = built.guests[0].pid, built.guests[1].pid
        built.upload(PAYLOAD, guest=0)
        built.upload(PAYLOAD, guest=0, segment_index=1, start_session_sec=2.0)
        built.upload(PAYLOAD, guest=1)
        svc = built.service()
        svc.submit(
            _cmd("RemoveParticipant", payload={"participant_id": removed}), now_wall_ms=12_000
        )
        svc.submit(_cmd("Stop"), now_wall_ms=20_000)
        project = ProjectWorkspace.open(built.ws.path).project
        [item] = list_record_sessions(project)
        people = {person["participant_id"]: person for person in item["participants"]}
        assert removed not in people
        assert people[stays]["video"]["arriving_sec"] == 4.0
        assert people[stays]["recorded_until"] == []
        assert [p["video"] for pid, p in people.items() if pid != stays] == [None]
        [gone] = item["removed_people"]
        assert gone["participant_id"] == removed
        assert gone["video"]["arriving_sec"] == 2.0
        assert gone["recorded_until"] == [{"take_index": 0, "recording_ms": 12_000}]
        RecordSessionsListResponse.model_validate({"sessions": [item]})

        with monkeypatch.context() as patch:
            patch.delenv("PODCAST_VIDEO")
            [off] = list_record_sessions(project)
        assert [person["video"] for person in off["removed_people"]] == [None]
        assert {person["video"] for person in off["participants"]} == {None}

        RecordUploadService(project).tombstone_take(built.sid, 0)
        [discarded] = list_record_sessions(project)
        assert discarded["removed_people"] == []
        assert {person["video"] for person in discarded["participants"]} == {None}

        store = built.store()
        assert store.session_totals("another-room") == []
        late = time.time_ns() + (VIDEO_PRESIGN_TTL_S + 60) * 10**9
        assert {total.lapsed for total in store.session_totals(built.sid)} == {False}
        assert {total.lapsed for total in store.session_totals(built.sid, now_ns=late)} == {True}


def test_a_decline_says_when_and_a_whole_or_rejoined_take_says_nothing(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with video_room(minimal_project, sample_wav, monkeypatch, stop=False) as built:
        svc, guest = built.service(), built.guests[0]

        def until(tombstoned: frozenset[int] = frozenset()) -> list[dict[str, int]]:
            snap = RecordSnapshot.model_validate(svc.snapshot())
            return [dict(row) for row in recorded_until(snap, guest.pid, tombstoned)]

        consent(svc, guest, False, at_ms=5_000)
        assert until() == []
        svc.submit(_cmd("Stop"), now_wall_ms=20_000)
        assert until() == [{"take_index": 0, "recording_ms": 5_000}]
        assert until(frozenset({0})) == []
        consent(svc, guest, True, at_ms=30_000)
        svc.submit(_cmd("Start"), now_wall_ms=40_000)
        consent(svc, guest, False, at_ms=41_000)
        consent(svc, guest, True, at_ms=42_000)
        svc.submit(_cmd("Stop"), now_wall_ms=50_000)
        assert [row["take_index"] for row in until()] == [0]
        svc.submit(_cmd("Start"), now_wall_ms=60_000)
        svc.submit(_cmd("Pause"), now_wall_ms=65_000)
        consent(svc, guest, False, at_ms=66_000)
        svc.submit(_cmd("Stop"), now_wall_ms=70_000)
        assert [row["take_index"] for row in until()] == [0]


def test_a_removed_namesake_keeps_their_number_in_the_list(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with video_room(minimal_project, sample_wav, monkeypatch, guests=2, stop=False) as built:
        first, second = built.guests[0].pid, built.guests[1].pid
        svc = built.service()
        for pid in (first, second):
            svc.submit(
                _cmd("UpdateName", pid=pid, payload={"display_name": "Ava"}), now_wall_ms=11_000
            )
        svc.submit(
            _cmd("RemoveParticipant", payload={"participant_id": second}), now_wall_ms=12_000
        )
        svc.submit(_cmd("Stop"), now_wall_ms=20_000)
        [item] = list_record_sessions(ProjectWorkspace.open(built.ws.path).project)
        [gone] = item["removed_people"]
        assert (gone["display_name"], gone["display_label"]) == ("Ava", "Ava (2)")
        RecordSessionsListResponse.model_validate({"sessions": [item]})

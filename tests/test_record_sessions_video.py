"""``list_record_sessions``: camera video per person, and of people the host removed."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from tests.test_record_landing import _cmd
from tests.test_record_video_guest_upload import presign
from tests.video_guest_fixtures import consent, video_room

from podcast_mcp.gui.response_schemas_record import RecordSessionsListResponse
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.record import list_record_sessions
from podcast_mcp.services.record.sessions_video import (
    recorded_until,
    session_videos,
    summarize_video,
)
from podcast_mcp.services.record.state import HOST_PARTICIPANT_ID, RecordSnapshot
from podcast_mcp.services.record.upload import RecordUploadService
from podcast_mcp.services.record.video_segment_states import VideoRefusal
from podcast_mcp.services.record.video_segment_store import (
    VideoRefusalTotal,
    VideoSegmentReason,
    VideoSegmentState,
    VideoSegmentTotal,
    VideoTotals,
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
        "sending_sec": 10,
        "held": [],
        "refused": [],
        "not_agreed_sec": 50,
        "unfinished_sec": 130,
        "failed_sec": 270,
        "unused": [],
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
        video = session_videos(project, built.sid, None, ended=False, tombstoned={0})
        assert video.status == "ok"
        assert video.by_person[built.guests[0].pid]["arriving_sec"] == 3.0


def test_a_segment_with_no_digest_yet_does_not_make_the_video_unreadable(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An open segment has no digest, so no saved file to look for; nor has it once discarded."""
    with video_room(minimal_project, sample_wav, monkeypatch, stop=False) as built:
        presign(built, built.client, sha256=None, parts=False)
        assert (built.row().state, built.row().sha256) == (_S.OPEN, "")
        project = ProjectWorkspace.open(built.ws.path).project
        [item] = list_record_sessions(project)
        assert item["video_status"] == "ok"
        [video] = [p["video"] for p in item["participants"] if p["video"]]
        assert video["sending_sec"] == built.row().duration_sec

        RecordUploadService(project).tombstone_take(built.sid, 0)
        built.store().mark_take_discarded(built.sid, 0)
        assert (built.row().state, built.row().sha256) == (_S.DISCARDED, "")
        [discarded] = list_record_sessions(project)
        assert discarded["video_status"] == "ok"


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


@pytest.mark.parametrize(("to_host", "bucket"), [(True, "unfinished_sec"), (False, "arriving_sec")])
def test_a_removed_guests_open_upload_arrives_only_through_a_bucket(
    to_host: bool, bucket: str
) -> None:
    total = VideoSegmentTotal("p1", 0, _S.OPEN, None, False, 5.0, to_host)
    video = summarize_video([total], ended=False, removed={"p1"})["p1"]
    assert video[bucket] == 5.0
    assert summarize_video([total], ended=False)["p1"]["sending_sec"] == 5.0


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


@pytest.mark.parametrize(
    ("ended", "reason", "bucket"),
    [
        (False, None, "saved_sec"),
        (False, _R.PROJECT_BUSY, "saved_sec"),
        (True, None, "arriving_sec"),
    ],
)
def test_video_on_this_computer_is_saved_while_the_room_is_open(
    ended: bool, reason: VideoSegmentReason | None, bucket: str
) -> None:
    video = summarize_video(_totals((_S.STAGED, reason, 5.0)), ended=ended)["p1"]
    assert video[bucket] == 5.0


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
        assert store.session_totals("another-room") == VideoTotals([], [])
        late = time.time_ns() + (VIDEO_PRESIGN_TTL_S + 60) * 10**9
        assert {t.lapsed for t in store.session_totals(built.sid).segments} == {False}
        assert {t.lapsed for t in store.session_totals(built.sid, now_ns=late).segments} == {True}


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


def _said(
    *items: tuple[VideoRefusal, float], take: int = 0, pid: str = "p1"
) -> list[VideoRefusalTotal]:
    return [VideoRefusalTotal(pid, take, reason, sec) for reason, sec in items]


def test_video_being_sent_is_the_part_of_what_arrives_that_is_still_open() -> None:
    video = summarize_video(_totals((_S.OPEN, None, 5.0), (_S.UPLOADED, None, 7.0)), ended=False)[
        "p1"
    ]
    assert (video["arriving_sec"], video["sending_sec"]) == (12.0, 5.0)


def test_the_hosts_own_video_is_never_being_sent_or_lost_with_its_urls() -> None:
    totals = [
        VideoSegmentTotal(
            HOST_PARTICIPANT_ID, 0, VideoSegmentState.OPEN, None, True, 4.0, to_host=True
        )
    ]
    for ended in (False, True):
        own = summarize_video(totals, ended=ended)[HOST_PARTICIPANT_ID]
        assert (own["arriving_sec"], own["sending_sec"], own["unfinished_sec"]) == (4.0, 0.0, 0.0)


def test_refusals_are_listed_in_the_order_of_the_reasons_with_their_takes() -> None:
    video = summarize_video(
        [],
        _said((VideoRefusal.TOO_LARGE, 3.0), (VideoRefusal.HOST_AWAY, 2.0), take=1)
        + _said((VideoRefusal.TOO_LARGE, 4.0)),
        ended=False,
    )["p1"]
    assert video["refused"] == [
        {"reason": "host_away", "sec": 2.0, "takes": [1], "may_arrive": True},
        {"reason": "too_large", "sec": 7.0, "takes": [0, 1], "may_arrive": False},
    ]


def test_video_not_agreed_to_is_said_as_the_ledger_says_it() -> None:
    video = summarize_video(
        _totals((_S.REFUSED, _R.CONSENT_WITHDRAWN, 5.0)),
        _said((VideoRefusal.NOT_AGREED, 3.0)),
        ended=False,
    )["p1"]
    assert (video["not_agreed_sec"], video["refused"]) == (8.0, [])


@pytest.mark.parametrize("reason", [r for r in VideoRefusal if r != VideoRefusal.NOT_AGREED])
@pytest.mark.parametrize(
    ("ended", "refused", "removed"),
    [(False, False, False), (True, False, False), (False, True, False), (False, False, True)],
)
def test_only_a_reason_that_clears_may_still_arrive_while_the_room_can_take_it(
    reason: VideoRefusal, ended: bool, refused: bool, removed: bool
) -> None:
    video = summarize_video(
        [],
        _said((reason, 1.0)),
        ended=ended,
        refused={"p1"} if refused else set(),
        removed={"p1"} if removed else set(),
    )["p1"]
    retryable = reason.value in {"host_away", "store_unreachable"}
    [line] = video["refused"]
    no_route = removed and reason is VideoRefusal.HOST_AWAY
    assert line["may_arrive"] is (retryable and not (ended or refused or no_route))


def test_a_removed_persons_open_upload_is_still_arriving() -> None:
    video = summarize_video(_totals((_S.OPEN, None, 5.0)), ended=False, removed={"p1"})["p1"]
    assert (video["arriving_sec"], video["unfinished_sec"]) == (5.0, 0.0)


def test_an_uploaded_segment_and_a_refused_one_are_both_kept() -> None:
    video = summarize_video(
        _totals((_S.UPLOADED, None, 300.0)),
        _said((VideoRefusal.REJECTED, 300.0)),
        ended=False,
    )["p1"]
    assert video["arriving_sec"] == 300.0
    assert [(line["reason"], line["sec"]) for line in video["refused"]] == [("rejected", 300.0)]


@pytest.mark.parametrize("revoked", [False, True])
def test_the_list_says_an_unreachable_bucket_at_once_after_the_room_ends(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    revoked: bool,
) -> None:
    with video_room(minimal_project, sample_wav, monkeypatch) as built:
        built.store().note_refusal(
            built.key(),
            sha256="a" * 64,
            reason=VideoRefusal.STORE_UNREACHABLE,
            duration_sec=2.0,
        )
        if revoked:
            ShareService(built.ws).revoke_room(built.sid)
        [item] = list_record_sessions(ProjectWorkspace.open(built.ws.path).project)
        [guest] = [p for p in item["participants"] if p["participant_id"] == built.guests[0].pid]
        video = guest["video"]
        said = [line["reason"] for line in video["refused"]] if video else []
        assert said == (["store_unreachable"] if revoked else [])


def test_a_removed_guests_video_for_the_hosts_page_promises_no_retry(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with video_room(minimal_project, sample_wav, monkeypatch, stop=False) as built:
        built.store().note_refusal(
            built.key(), sha256="a" * 64, reason=VideoRefusal.HOST_AWAY, duration_sec=2.0, now_ns=0
        )
        built.service().submit(
            _cmd("RemoveParticipant", payload={"participant_id": built.guests[0].pid}),
            now_wall_ms=12_000,
        )
        [item] = list_record_sessions(ProjectWorkspace.open(built.ws.path).project)
        assert item["state"] == "open"
        [gone] = item["removed_people"]
        [line] = gone["video"]["refused"]
        assert (line["reason"], line["may_arrive"]) == ("host_away", False)


def test_refused_time_never_passes_what_was_recorded_in_the_take() -> None:
    video = summarize_video(
        [],
        _said((VideoRefusal.HOST_AWAY, 30.0), (VideoRefusal.TOO_LARGE, 30.0))
        + _said((VideoRefusal.TOO_LARGE, 30.0), take=1),
        ended=False,
        recorded={0: 40.0, 1: 0.0},
    )["p1"]
    assert [(line["reason"], line["sec"], line["takes"]) for line in video["refused"]] == [
        ("host_away", 30.0, [0]),
        ("too_large", 10.0, [0]),
    ]


@pytest.mark.parametrize("stop", [True, False])
def test_the_list_carries_refusals_clamped_to_the_takes_length(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    stop: bool,
) -> None:
    now_ms = int(time.time() * 1000)
    with video_room(
        minimal_project, sample_wav, monkeypatch, stop=stop, start_ms=now_ms - 100_000
    ) as built:
        built.store().note_refusal(
            built.key(), sha256="a" * 64, reason=VideoRefusal.TOO_LARGE, duration_sec=900.0
        )
        project = ProjectWorkspace.open(built.ws.path).project
        [item] = list_record_sessions(project)
        assert item["video_status"] == "ok"
        [guest] = [p for p in item["participants"] if p["participant_id"] == built.guests[0].pid]
        [line] = guest["video"]["refused"]
        if stop:
            assert line["sec"] == 20.0
        else:
            assert 100.0 <= line["sec"] < 160.0
        RecordSessionsListResponse.model_validate({"sessions": [item]})


def test_a_removed_person_with_only_refused_video_has_a_row(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with video_room(minimal_project, sample_wav, monkeypatch, stop=False) as built:
        pid = built.guests[0].pid
        built.store().note_refusal(
            built.key(), sha256="a" * 64, reason=VideoRefusal.TOO_LARGE, duration_sec=2.0
        )
        built.service().submit(
            _cmd("RemoveParticipant", payload={"participant_id": pid}), now_wall_ms=12_000
        )
        built.service().submit(_cmd("Stop"), now_wall_ms=20_000)
        [item] = list_record_sessions(ProjectWorkspace.open(built.ws.path).project)
        [gone] = item["removed_people"]
        assert gone["video"]["refused"][0]["reason"] == "too_large"


def test_video_that_is_off_or_cannot_be_read_says_so(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with video_room(minimal_project, sample_wav, monkeypatch) as built:
        project = ProjectWorkspace.open(built.ws.path).project
        with monkeypatch.context() as patch:
            patch.delenv("PODCAST_VIDEO")
            assert list_record_sessions(project)[0]["video_status"] == "off"
        with monkeypatch.context() as patch:

            def broken(*_a: object, **_k: object) -> None:
                raise OSError("disk")

            patch.setattr(
                "podcast_mcp.services.record.video_segment_store.VideoSegmentStore.session_totals",
                broken,
            )
            assert list_record_sessions(project)[0]["video_status"] == "unreadable"
        assert "Could not read video" in caplog.text

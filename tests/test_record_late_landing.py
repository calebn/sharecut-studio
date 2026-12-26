"""Files that arrive, and takes that go, after the host edited the session (#1449)."""

from __future__ import annotations

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.edit_log import apply_restores, plan_restores
from podcast_mcp.edits.record_placement import ClipSpan, TakeSource, place_take_clips
from podcast_mcp.edits.ripple import ripple_insert_clips
from podcast_mcp.edits.timeline_ops import copy_segment, paste_segment
from podcast_mcp.models import ChapterMarker, EditMode
from podcast_mcp.models.clip_timing import ClipTiming
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.record.landing import RecordLandingService
from podcast_mcp.services.record.landing_math import record_source_id
from podcast_mcp.services.record.landing_rollback import capture_prior, revert_registration
from podcast_mcp.services.record.service import RecordSessionService
from podcast_mcp.services.record.state import HOST_PARTICIPANT_ID
from podcast_mcp.services.record.upload import (
    KEEPER_SAMPLE_RATE,
    RecordUploadService,
    sha256_hex,
)
from podcast_mcp.util.wav import pcm_wav_header
from test_late_recording import _range_cut
from test_record_landing import _ack_pcm, _cmd
from test_record_live_comments import _comment_payload
from test_record_recovery import _pcm_samples, _setup_stopped_session

DEFAULTS = load_defaults()


@pytest.fixture
def room(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    def open_room(**kwargs):
        ws, room, _svc, guest, _client = _setup_stopped_session(
            minimal_project, sample_wav, monkeypatch, host_land=False, **kwargs
        )
        return ws, room["session_id"], guest

    return open_room


def _send(ws, session_id, person, *, take=0, segment=0, start_ms=0, seconds=3.0, value=1000):
    _ack_pcm(
        RecordUploadService(ws.project),
        session_id=session_id,
        take=take,
        pid=person,
        segment=segment,
        join_offset_ms=start_ms,
        pcm=_pcm_samples(round(seconds * KEEPER_SAMPLE_RATE), value=value),
    )
    out = RecordLandingService(ws, session_id=session_id).land(align=lambda _p: None)
    ws.reload()
    return out


def _edit(ws, change) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.mutate("before the edit", "after the edit", change)


def _cut(ws, start, end) -> None:
    _edit(ws, lambda project: _range_cut(project, f"cut {start}", start, end))


def _put_in(ws, at, seconds) -> None:
    def change(project):
        lanes = [track.id for track in project.tracks]
        ripple_insert_clips(project, at, seconds, lanes, defaults=DEFAULTS)

    _edit(ws, change)


def _places(ws, source_id):
    clips = [clip for clip in ws.project.clips if clip.source_id == source_id]
    return [
        tuple(round(n, 3) for n in (c.source_start, c.source_end, c.timeline_start))
        for c in sorted(clips, key=lambda c: c.timeline_start)
    ]


def _origin(ws, session_id) -> float:
    [(_start, _end, at)] = _places(ws, record_source_id(session_id, 0, HOST_PARTICIPANT_ID, 0))
    return at


@pytest.mark.parametrize("target", [None, "start"], ids=["at the end", "at the start"])
def test_a_guest_who_lands_after_a_cut_is_in_step(room, target):
    ws, session_id, guest = room(target=target)
    _send(ws, session_id, HOST_PARTICIPANT_ID)
    origin = _origin(ws, session_id)
    others = [c.model_copy() for c in ws.project.clips if not c.source_id.startswith("rec-")]
    _cut(ws, origin + 1.0, origin + 1.5)
    length = ws.project.timeline.duration_sec

    landed = _send(ws, session_id, guest)
    source_id = record_source_id(session_id, 0, guest, 0)
    assert _places(ws, source_id) == [
        (0.0, 1.0, pytest.approx(origin)),
        (1.5, 3.0, pytest.approx(origin + 1.0)),
    ]
    assert _places(ws, source_id) == _places(
        ws, record_source_id(session_id, 0, HOST_PARTICIPANT_ID, 0)
    )
    assert [clip["timeline_start"] for clip in landed["clips"]] == [
        pytest.approx(origin),
        pytest.approx(origin + 1.0),
    ]
    assert ws.project.timeline.duration_sec == pytest.approx(length)
    for clip in others:  # Nothing opens up for the part that was cut.
        [now] = [c for c in ws.project.clips if c.id == clip.id]
        moved = 0.5 if clip.timeline_start > origin else 0.0
        assert now.timeline_start == pytest.approx(clip.timeline_start - moved)

    again = RecordLandingService(ws, session_id=session_id).land(align=lambda _p: None)
    assert again["clips"] == []
    assert not any(row["land_failed"] for row in _rows(ws, session_id))


def _rows(ws, session_id):
    return RecordUploadService(ws.project).status(session_id=session_id)["segments"]


def test_a_guest_who_lands_after_an_intro_was_put_in(room):
    ws, session_id, guest = room()
    _send(ws, session_id, HOST_PARTICIPANT_ID)
    origin = _origin(ws, session_id)
    _put_in(ws, 0.0, 8.0)
    _send(ws, session_id, guest)
    assert _places(ws, record_source_id(session_id, 0, guest, 0)) == [
        (0.0, 3.0, pytest.approx(origin + 8.0))
    ]


def test_a_second_file_of_someone_already_there(room):
    ws, session_id, guest = room()
    _send(ws, session_id, HOST_PARTICIPANT_ID)
    origin = _origin(ws, session_id)
    _send(ws, session_id, guest, segment=1, start_ms=1_600, seconds=1.4)
    _cut(ws, origin + 0.5, origin + 1.5)
    # The later file is now where the earlier one was recorded. That is no conflict.
    _send(ws, session_id, guest, segment=0, seconds=1.2)
    assert _places(ws, record_source_id(session_id, 0, guest, 0)) == [
        (0.0, 0.5, pytest.approx(origin))
    ]
    assert _places(ws, record_source_id(session_id, 0, guest, 1)) == [
        (0.0, 1.4, pytest.approx(origin + 0.6))
    ]
    assert not any(row["land_failed"] for row in _rows(ws, session_id))


def test_a_new_take_lands_after_the_edits_of_the_one_before(room):
    ws, session_id, guest = room(num_takes=3)
    _send(ws, session_id, HOST_PARTICIPANT_ID)
    origin = _origin(ws, session_id)
    _cut(ws, origin + 1.0, origin + 2.0)
    for person in (HOST_PARTICIPANT_ID, guest):
        _send(ws, session_id, person, take=1)
    people = (HOST_PARTICIPANT_ID, guest)
    assert _take_places(ws, session_id, 1, *people) == [(0.0, 3.0, pytest.approx(origin + 4.0))]
    _put_in(ws, 0.0, 8.0)
    for person in people:
        _send(ws, session_id, person, take=2)
    assert _take_places(ws, session_id, 1, *people) == [(0.0, 3.0, pytest.approx(origin + 12.0))]
    assert _take_places(ws, session_id, 2, *people) == [(0.0, 3.0, pytest.approx(origin + 17.0))]


def test_silence_left_at_the_end_of_a_take_stays_before_the_next(room):
    ws, session_id, guest = room(num_takes=2)
    _send(ws, session_id, HOST_PARTICIPANT_ID)
    origin = _origin(ws, session_id)

    def leave_a_gap(project):
        [clip] = [c for c in project.clips if c.source_id.startswith("rec-")]
        clip.source_end = 1.5

    _edit(ws, leave_a_gap)
    _send(ws, session_id, HOST_PARTICIPANT_ID, take=1)
    _send(ws, session_id, guest)
    assert _take_places(ws, session_id, 1, HOST_PARTICIPANT_ID) == [
        (0.0, 3.0, pytest.approx(origin + 5.0))
    ]
    assert _take_places(ws, session_id, 0, guest) == [(0.0, 3.0, pytest.approx(origin))]


@pytest.mark.parametrize(
    ("at", "seconds", "later"), [(4.0, 16.0, 0.0), (5.0, 4.0, 4.0)], ids=["music under it", "ad"]
)
def test_a_first_take_that_comes_last_keeps_its_place_before_the_next(room, at, seconds, later):
    ws, session_id, _guest = room(num_takes=2)
    _send(ws, session_id, HOST_PARTICIPANT_ID, take=1)
    second = record_source_id(session_id, 1, HOST_PARTICIPANT_ID, 0)
    [(_start, _end, begins)] = _places(ws, second)
    origin = begins - 5.0
    if later:
        _put_in(ws, origin + at, later)

    def add(project):
        source = TakeSource("other", "raw/other.wav", 60.0, KEEPER_SAMPLE_RATE, 1)
        spans = [ClipSpan(0.0, seconds, origin + at)]
        place_take_clips(
            project, track_id="other", label="Other", source=source, spans=spans, previous_rel=None
        )

    _edit(ws, add)
    _send(ws, session_id, HOST_PARTICIPANT_ID)
    assert _origin(ws, session_id) == pytest.approx(origin + later)


@pytest.mark.parametrize("early", [0.0, 0.2], ids=["together", "the guest first"])
@pytest.mark.parametrize("late", [1, 2], ids=["one take", "and the next"])
def test_a_take_stays_whole_after_an_ad_in_the_pause_before_it(room, early, late):
    ws, session_id, guest = room(num_takes=3)
    _send(ws, session_id, HOST_PARTICIPANT_ID)
    origin = _origin(ws, session_id)
    for take in (1, 2):
        begins = {"start_ms": round(early * 1000), "seconds": 3.0 - early}
        _send(ws, session_id, HOST_PARTICIPANT_ID, take=take, **begins)
    _put_in(ws, origin + 4.0, 4.0)
    for take in range(late + 1):
        _send(ws, session_id, guest, take=take)
    places = [(0.0, 3.0, pytest.approx(origin + at)) for at in (0.0, 9.0, 14.0)]
    for take in range(late + 1):
        assert _take_places(ws, session_id, take, guest) == [places[take]]


def test_a_new_take_after_the_time_before_it_was_closed(room):
    ws, session_id, guest = room(num_takes=2)
    _send(ws, session_id, HOST_PARTICIPANT_ID, take=1)

    def close(project):
        for clip in project.clips:
            if clip.source_id.startswith("rec-"):
                clip.timeline_start -= 5.0

    _edit(ws, close)
    _send(ws, session_id, guest, take=0)  # It has no place left. Nothing of it may go.
    [(start, end, _at)] = _take_places(ws, session_id, 0, guest)
    assert (start, end) == (0.0, 3.0)


def test_a_landing_that_is_taken_back_leaves_the_cuts_too(room):
    ws, session_id, guest = room()
    _send(ws, session_id, HOST_PARTICIPANT_ID)
    origin = _origin(ws, session_id)
    _cut(ws, origin + 1.0, origin + 1.5)
    project = ws.project.model_copy(deep=True)
    source_id = record_source_id(session_id, 0, guest, 0)
    _send(ws, session_id, guest)
    [clip, *_] = [c for c in ws.project.clips if c.source_id == source_id]
    source = ws.project.source_by_id(source_id)
    prior = capture_prior(
        project, track_id=clip.track_id, source_id=source_id, rel=source.path, room_tone=False
    )

    def seams(project):
        return [
            [clip.source_id for clip in seam.removed]
            for record in project.editorial.edit_log
            for seam in record.inverse.tracks
        ]

    assert [source_id] in seams(ws.project)
    assert revert_registration(ws.project, prior)
    assert seams(ws.project) == seams(project)


def test_a_take_that_was_cut_whole_stays_cut_for_the_guest(room):
    ws, session_id, guest = room(num_takes=2)
    for take in (0, 1):
        _send(ws, session_id, HOST_PARTICIPANT_ID, take=take)
    origin = _origin(ws, session_id)
    _cut(ws, origin, origin + 5.0)
    for take in (0, 1):
        _send(ws, session_id, guest, take=take)
    assert _places(ws, record_source_id(session_id, 0, guest, 0)) == []
    host = _places(ws, record_source_id(session_id, 1, HOST_PARTICIPANT_ID, 0))
    assert _places(ws, record_source_id(session_id, 1, guest, 0)) == host
    [record] = ws.project.editorial.edit_log
    plans, _conflicts = plan_restores(ws.project, [record.id], defaults=DEFAULTS)
    _edit(ws, lambda project: apply_restores(project, plans, defaults=DEFAULTS))
    assert _places(ws, record_source_id(session_id, 0, guest, 0)) == [
        (0.0, 3.0, pytest.approx(origin))
    ]


def test_other_bytes_for_the_same_file_after_a_cut(room):
    ws, session_id, guest = room()
    for person in (HOST_PARTICIPANT_ID, guest):
        _send(ws, session_id, person)
    origin = _origin(ws, session_id)
    source_id = record_source_id(session_id, 0, guest, 0)

    def fade(project):
        for clip in project.clips:
            if clip.source_id == source_id:
                clip.fade_in_ms, clip.fade_out_ms = 400, 700

    _edit(ws, fade)
    _cut(ws, origin + 1.0, origin + 1.5)
    before = _places(ws, source_id)
    [record] = ws.project.editorial.edit_log
    guests = [seam for seam in record.inverse.tracks if seam.removed[0].source_id == source_id]
    uploads = RecordUploadService(ws.project)
    pcm = _pcm_samples(3 * KEEPER_SAMPLE_RATE, value=1500)
    wav = pcm_wav_header(len(pcm)) + pcm
    uploads.acked_wav(session_id, 0, guest, 0).write_bytes(wav)
    uploads._store.mark_file(
        session_id=session_id,
        take_index=0,
        participant_id=guest,
        segment_index=0,
        file_sha256=sha256_hex(wav),
        byte_length=len(wav),
    )
    landed = RecordLandingService(ws, session_id=session_id).land(align=lambda _p: None)
    ws.reload()
    assert len(landed["clips"]) == 2
    assert _places(ws, source_id) == before
    ends = sorted(
        (c for c in ws.project.clips if c.source_id == source_id), key=lambda c: c.source_start
    )
    assert (ends[0].fade_in_ms, ends[-1].fade_out_ms) == (400, 700)
    [record] = ws.project.editorial.edit_log
    [seam] = [s for s in record.inverse.tracks if s.track_id == guests[0].track_id]
    assert [(c.source_start, c.source_end) for c in seam.removed] == [
        (pytest.approx(1.0), pytest.approx(1.5))
    ]


def test_a_file_put_in_place_of_a_partial_one_after_a_cut(room):
    ws, session_id, guest = room()
    _send(ws, session_id, HOST_PARTICIPANT_ID)
    _send(ws, session_id, guest, seconds=2.0)
    origin = _origin(ws, session_id)
    _cut(ws, origin + 1.0, origin + 1.5)
    _send(ws, session_id, guest, segment=1, seconds=3.0)
    assert [row["land_failed"] for row in _rows(ws, session_id)].count(True) == 1
    RecordLandingService(ws, session_id=session_id).land(
        align=lambda _p: None, conflict_mode="replace"
    )
    ws.reload()
    old, new = (record_source_id(session_id, 0, guest, segment) for segment in (0, 1))
    assert _places(ws, old) == []
    assert _places(ws, new) == _places(ws, record_source_id(session_id, 0, HOST_PARTICIPANT_ID, 0))
    [record] = ws.project.editorial.edit_log
    taken = [clip.source_id for seam in record.inverse.tracks for clip in seam.removed]
    assert old not in taken
    assert new in taken


def test_a_pickup_is_not_moved_by_the_edits_around_it(room):
    ws, session_id, _guest = room(target={"kind": "insert", "at_sec": 0.0})
    _send(ws, session_id, HOST_PARTICIPANT_ID)
    project = ws.project.model_copy(deep=True)
    source_id = record_source_id(session_id, 0, HOST_PARTICIPANT_ID, 0)
    place_take_clips(
        project,
        track_id="host",
        label="Host",
        source=TakeSource(source_id, "raw/pickup.wav", 3.0, KEEPER_SAMPLE_RATE, 1),
        spans=[ClipSpan(0.0, 3.0, 5.0)],
        previous_rel=None,
    )
    landing = RecordLandingService(ws, session_id=session_id)
    assert landing._edits_since_landing(project, landing._read_land_inputs(), []) is None


def _three_takes(room, **kwargs):
    ws, session_id, guest = room(num_takes=3, **kwargs)
    for take in range(3):
        for person in (HOST_PARTICIPANT_ID, guest):
            _send(ws, session_id, person, take=take)
    return ws, session_id, guest


def _clip(project, clip_id):
    [clip] = [c for c in project.clips if c.id == clip_id]
    return clip


def _discard(ws, session_id, take):
    out = RecordLandingService(ws, session_id=session_id).delete_take(take)
    ws.reload()
    return out


def _take_places(ws, session_id, take, *people):
    """Where the take plays; everybody in it plays at the same places."""
    found = {tuple(_places(ws, record_source_id(session_id, take, p, 0))) for p in people}
    assert len(found) == 1
    return list(found.pop())


@pytest.mark.parametrize("take", [1, 2], ids=["the middle take", "the last take"])
def test_discarding_a_take_keeps_the_edits_of_the_others(room, take):
    ws, session_id, guest = _three_takes(room)
    people = (HOST_PARTICIPANT_ID, guest)
    origin = _take_places(ws, session_id, 0, *people)[0][2]
    _cut(ws, origin + 11.0, origin + 11.5)
    _cut(ws, origin + 1.0, origin + 2.0)
    project = ws.project
    first = next(c for c in project.clips if c.timeline_start == pytest.approx(origin))
    _edit(ws, lambda p: setattr(_clip(p, first.id), "fade_in_ms", 400))
    before = {t: _take_places(ws, session_id, t, *people) for t in range(3)}

    out = _discard(ws, session_id, take)
    assert out["clips"] == []
    assert _take_places(ws, session_id, 0, *people) == before[0]
    assert _clip(ws.project, first.id).fade_in_ms == 400
    assert _take_places(ws, session_id, take, *people) == []
    if take == 1:
        assert before[2] == [
            (0.0, 1.0, pytest.approx(origin + 9.0)),
            (1.5, 3.0, pytest.approx(origin + 10.0)),
        ]
        assert _take_places(ws, session_id, 2, *people) == [
            (a, b, pytest.approx(at - 5.0)) for a, b, at in before[2]
        ]
    log = [record.id for record in ws.project.editorial.edit_log]
    assert len(log) == 2
    for record_id in log if take == 1 else log[1:]:
        plans, conflicts = plan_restores(ws.project, [record_id], defaults=DEFAULTS)
        assert not conflicts
        _edit(ws, lambda p, plans=plans: apply_restores(p, plans, defaults=DEFAULTS))
    assert [at - start for start, _end, at in _take_places(ws, session_id, 0, *people)] == [
        pytest.approx(origin)
    ] * 3
    if take == 1:
        assert [at - start for start, _end, at in _take_places(ws, session_id, 2, *people)] == [
            pytest.approx(origin + 5.0)
        ] * 3


def test_discarding_the_last_take_at_the_start_keeps_the_edits_of_the_others(room):
    ws, session_id, guest = _three_takes(room, target="start")
    people = (HOST_PARTICIPANT_ID, guest)
    _cut(ws, 1.0, 2.0)
    before = {take: _take_places(ws, session_id, take, *people) for take in (0, 1)}
    _discard(ws, session_id, 2)
    assert {take: _take_places(ws, session_id, take, *people) for take in (0, 1)} == before
    assert before[1] == [(0.0, 3.0, pytest.approx(4.0))]
    assert ws.project.timeline.duration_sec == pytest.approx(7.0)


def test_a_discarded_take_that_was_edited_gives_back_what_was_left_of_it(room):
    ws, session_id, guest = _three_takes(room)
    people = (HOST_PARTICIPANT_ID, guest)
    origin = _take_places(ws, session_id, 0, *people)[0][2]
    _put_in(ws, origin + 5.0, 4.0)
    _cut(ws, origin + 8.5, origin + 10.0)
    _discard(ws, session_id, 1)
    # The room put in before the take stays, like the pause after the first one.
    assert _take_places(ws, session_id, 2, *people) == [(0.0, 3.0, pytest.approx(origin + 8.5))]


def test_a_take_that_goes_after_music_was_put_under_it_leaves_its_time(room):
    ws, session_id, guest = _three_takes(room)
    people = (HOST_PARTICIPANT_ID, guest)
    origin = _take_places(ws, session_id, 0, *people)[0][2]

    def music(project):
        source = TakeSource("music", "raw/music.wav", 60.0, KEEPER_SAMPLE_RATE, 1)
        spans = [ClipSpan(0.0, 13.0, origin)]
        place_take_clips(
            project, track_id="bed", label="Bed", source=source, spans=spans, previous_rel=None
        )

    _edit(ws, music)
    _discard(ws, session_id, 1)
    assert _take_places(ws, session_id, 2, *people) == [(0.0, 3.0, pytest.approx(origin + 10))]


@pytest.mark.parametrize("corrected", [False, True], ids=["moved a little", "clocks corrected"])
def test_a_take_after_line_up_moves_up_as_a_whole(room, corrected):
    ws, session_id, guest = _three_takes(room)
    origin = _take_places(ws, session_id, 0, HOST_PARTICIPANT_ID, guest)[0][2]

    def line_up(project):
        for clip in project.clips:
            if clip.source_id == record_source_id(session_id, 2, guest, 0):
                clip.timeline_start -= 0.08
            if corrected and clip.source_id.startswith("rec-"):
                clip.timing = ClipTiming(steps=[], drift_ppm=40.0)

    _edit(ws, line_up)
    _discard(ws, session_id, 1)
    [(_a, _b, host)] = _places(ws, record_source_id(session_id, 2, HOST_PARTICIPANT_ID, 0))
    [(_a, _b, late)] = _places(ws, record_source_id(session_id, 2, guest, 0))
    assert host == pytest.approx(origin + 5.0, abs=0.081)
    assert late == pytest.approx(host - 0.08)


def test_a_discard_that_stopped_halfway_can_be_done_again(room, monkeypatch):
    ws, session_id, guest = _three_takes(room)
    people = (HOST_PARTICIPANT_ID, guest)
    origin = _take_places(ws, session_id, 0, *people)[0][2]
    _cut(ws, origin + 1.0, origin + 2.0)

    def stop(*_args, **_kwargs):
        raise OSError("disk full")

    with monkeypatch.context() as broken, pytest.raises(OSError, match="disk full"):
        broken.setattr(RecordUploadService, "tombstone_take", stop)
        RecordLandingService(ws, session_id=session_id).delete_take(1)
    ws.reload()
    after = [(0.0, 3.0, pytest.approx(origin + 4.0))]
    assert _take_places(ws, session_id, 2, *people) == after
    _discard(ws, session_id, 1)
    assert _take_places(ws, session_id, 2, *people) == after


def test_a_guest_who_lands_after_a_cut_and_a_discarded_take(room):
    ws, session_id, guest = room(num_takes=3)
    for take in range(3):
        _send(ws, session_id, HOST_PARTICIPANT_ID, take=take)
    origin = _take_places(ws, session_id, 0, HOST_PARTICIPANT_ID)[0][2]
    _cut(ws, origin + 1.0, origin + 2.0)
    _send(ws, session_id, guest, take=1)
    _discard(ws, session_id, 1)
    _send(ws, session_id, guest, take=2)
    assert _take_places(ws, session_id, 2, HOST_PARTICIPANT_ID, guest) == [
        (0.0, 3.0, pytest.approx(origin + 4.0))
    ]


def test_a_comment_of_a_new_take_lands_after_the_edits_too(room):
    ws, session_id, _guest = room()
    _send(ws, session_id, HOST_PARTICIPANT_ID)
    origin = _origin(ws, session_id)
    _cut(ws, origin + 1.0, origin + 2.0)
    service = RecordSessionService(ws.project, session_id=session_id)
    service.submit(_cmd("Start"), now_wall_ms=20_000)
    service.submit(
        _cmd("Comment", payload=_comment_payload("one", body="here", pressed=21_000)),
        now_wall_ms=22_000,
        capabilities=["join", "monitor", "comment"],
    )
    service.submit(_cmd("Stop"), now_wall_ms=23_000)
    _send(ws, session_id, HOST_PARTICIPANT_ID, take=1)
    [(_start, _end, at)] = _places(ws, record_source_id(session_id, 1, HOST_PARTICIPANT_ID, 0))
    assert at == pytest.approx(origin + 4.0)
    [comment] = ws.project.comments
    assert comment.timeline_start == pytest.approx(at + 1.0)


@pytest.mark.parametrize("sooner", [0.0, 0.3], ids=["together", "one person sooner"])
def test_discarding_the_first_take_at_the_start_of_the_episode(room, sooner):
    ws, session_id, guest = _three_takes(room)
    people = (HOST_PARTICIPANT_ID, guest)
    assert _take_places(ws, session_id, 0, *people)[0][2] == 0.0
    _cut(ws, 6.0, 7.0)

    def change(project):
        for clip in project.clips:
            if clip.source_id == record_source_id(session_id, 1, guest, 0):
                clip.timeline_start -= sooner
        times = {"One": 0.0, "Aside": 2.0, "Two": 4.6, "Three": 9.0}
        project.editorial.chapters = [
            ChapterMarker(time=at, title=title) for title, at in times.items()
        ]

    _edit(ws, change)
    before = {p: _places(ws, record_source_id(session_id, 1, p, 0)) for p in people}
    _discard(ws, session_id, 0)
    for person in people:
        assert _places(ws, record_source_id(session_id, 1, person, 0)) == [
            (a, b, pytest.approx(at - 5.0 + sooner)) for a, b, at in before[person]
        ]
    assert [(c.title, round(c.time, 3)) for c in ws.project.editorial.chapters] == [
        ("Two", 0.0),  # In the pause before the next take.
        ("Three", pytest.approx(4.0 + sooner)),
    ]


def test_two_new_takes_after_a_cut_past_the_end_keep_their_distance(room):
    ws, session_id, _guest = room(num_takes=3)
    _send(ws, session_id, HOST_PARTICIPANT_ID)
    origin = _origin(ws, session_id)

    def outro(project):
        source = TakeSource("outro", "raw/outro.wav", 60.0, KEEPER_SAMPLE_RATE, 1)
        spans = [ClipSpan(0.0, 20.0, origin + 3.0)]
        place_take_clips(
            project, track_id="outro", label="Outro", source=source, spans=spans, previous_rel=None
        )

    _edit(ws, outro)
    _cut(ws, origin + 2.5, origin + 15.0)
    uploads = RecordUploadService(ws.project)
    for take in (1, 2):
        _ack_pcm(
            uploads,
            session_id=session_id,
            take=take,
            pid=HOST_PARTICIPANT_ID,
            segment=0,
            join_offset_ms=0,
            pcm=_pcm_samples(3 * KEEPER_SAMPLE_RATE, value=1000),
        )
    RecordLandingService(ws, session_id=session_id).land(align=lambda _p: None)
    ws.reload()
    first, second = (
        _places(ws, record_source_id(session_id, take, HOST_PARTICIPANT_ID, 0)) for take in (1, 2)
    )
    assert second[0][2] - first[0][2] == pytest.approx(5.0)


def test_a_comment_of_a_take_that_began_while_a_file_was_copied_waits_for_it(room, monkeypatch):
    ws, session_id, guest = room()
    _send(ws, session_id, HOST_PARTICIPANT_ID)
    service = RecordSessionService(ws.project, session_id=session_id)
    copy = RecordLandingService._copy_pending

    def begin_a_take(self, *args, **kwargs):
        monkeypatch.setattr(RecordLandingService, "_copy_pending", copy)
        service.submit(_cmd("Start"), now_wall_ms=20_000)
        service.submit(
            _cmd("Comment", payload=_comment_payload("one", body="here", pressed=21_000)),
            now_wall_ms=22_000,
            capabilities=["join", "monitor", "comment"],
        )
        return copy(self, *args, **kwargs)

    monkeypatch.setattr(RecordLandingService, "_copy_pending", begin_a_take)
    assert _send(ws, session_id, guest)["clips"]
    assert ws.project.comments == []
    service.submit(_cmd("Stop"), now_wall_ms=23_000)
    _send(ws, session_id, HOST_PARTICIPANT_ID, take=1)
    [(_start, _end, at)] = _places(ws, record_source_id(session_id, 1, HOST_PARTICIPANT_ID, 0))
    [comment] = ws.project.comments
    assert comment.timeline_start == pytest.approx(at + 1.0)


def test_a_discarded_take_takes_only_its_own_chapters(room):
    ws, session_id, _guest = _three_takes(room)

    def change(project):
        held = copy_segment(project, 1.0, 2.0)  # Of the take that goes, to after the others.
        paste_segment(
            project,
            14.0,
            held["duration"],
            held["extracts"],
            mode=EditMode.RIPPLE,
            defaults=DEFAULTS,
        )
        times = {"One": 0.0, "Pause": 4.0, "Two": 5.0, "Three": 10.0, "Outro": 13.5}
        project.editorial.chapters = [
            ChapterMarker(time=at, title=title) for title, at in times.items()
        ]

    _edit(ws, change)
    _discard(ws, session_id, 0)
    assert [(c.title, round(c.time, 3)) for c in ws.project.editorial.chapters] == [
        ("Two", 0.0),
        ("Three", 5.0),
        ("Outro", 8.5),
    ]


def test_the_room_shows_a_take_where_it_will_land(room):
    ws, session_id, _guest = room()
    _send(ws, session_id, HOST_PARTICIPANT_ID)
    origin = _origin(ws, session_id)
    _put_in(ws, 0.0, 8.0)
    service = RecordSessionService(ws.project, session_id=session_id)
    service.submit(_cmd("Start"), now_wall_ms=20_000)
    assert service.snapshot()["timeline_start_sec"] == pytest.approx(origin + 13.0)
    _cut(ws, origin + 9.0, origin + 10.0)
    service = RecordSessionService(ws.project, session_id=session_id)
    shown = service.snapshot()["timeline_start_sec"]
    assert shown == pytest.approx(origin + 12.0)
    service.submit(_cmd("Stop"), now_wall_ms=23_000)
    _send(ws, session_id, HOST_PARTICIPANT_ID, take=1)
    assert _places(ws, record_source_id(session_id, 1, HOST_PARTICIPANT_ID, 0)) == [
        (0.0, 3.0, pytest.approx(shown))
    ]

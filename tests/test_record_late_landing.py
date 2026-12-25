"""A guest whose upload finishes after the host edited the session (#1449)."""

from __future__ import annotations

import pytest

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.edit_log import apply_restores, plan_restores
from podcast_mcp.edits.record_placement import ClipSpan, TakeSource, place_take_clips
from podcast_mcp.edits.ripple import ripple_insert_clips
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.record.landing import RecordLandingService, record_source_id
from podcast_mcp.services.record.landing_rollback import capture_prior, revert_registration
from podcast_mcp.services.record.state import HOST_PARTICIPANT_ID
from podcast_mcp.services.record.upload import (
    KEEPER_SAMPLE_RATE,
    RecordUploadService,
    sha256_hex,
)
from podcast_mcp.util.wav import pcm_wav_header
from test_late_recording import _range_cut
from test_record_landing import _ack_pcm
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


def test_a_take_nobody_has_on_the_timeline_lands_where_it_was_recorded(room):
    ws, session_id, guest = room(num_takes=2)
    _send(ws, session_id, HOST_PARTICIPANT_ID)
    origin = _origin(ws, session_id)
    _cut(ws, origin + 1.0, origin + 2.0)
    _send(ws, session_id, HOST_PARTICIPANT_ID, take=1)
    host = _places(ws, record_source_id(session_id, 1, HOST_PARTICIPANT_ID, 0))
    assert host == [(0.0, 3.0, pytest.approx(origin + 5.0))]
    _send(ws, session_id, guest, take=1)
    assert _places(ws, record_source_id(session_id, 1, guest, 0)) == host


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

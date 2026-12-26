"""#6739: audio a guest recorded past a pause (or Stop) stays off the timeline."""

from __future__ import annotations

from pathlib import Path

import pytest
from tests.test_record_landing import (
    _ack_pcm,
    _cmd,
    _consent_room,
    _isolate,
    _race_on_commit,
    _seed,
)

from podcast_mcp.edits.session_suggestions import accept_session_suggestion
from podcast_mcp.models import Clip, Track, TrackRole
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.record.landing import RecordLandingService
from podcast_mcp.services.record.landing_drift import measure_keeper_drifts, wav_pcm_info
from podcast_mcp.services.record.landing_math import (
    RecordedSpan,
    needs_align_fallback,
    on_record_spans,
)
from podcast_mcp.services.record.state import ConsentWindow, PauseEntry, TakeState
from podcast_mcp.services.record.upload import KEEPER_SAMPLE_RATE, RecordUploadService
from podcast_mcp.util.wav import pcm_wav_header


def _pcm_s(seconds: float) -> bytes:
    return b"\x01\x00" * int(seconds * KEEPER_SAMPLE_RATE)


class _Room:
    def __init__(self, minimal_project, sample_wav, target: str | dict | None = None):
        _isolate()
        self.ws = _seed(minimal_project, sample_wav)
        room = ShareService(self.ws).create_record_room(target=target)
        self.session_id = room["session_id"]
        self.svc, self.guest = _consent_room(self.ws, room)

    def cmd(self, name: str, at_ms: int) -> None:
        self.svc.submit(_cmd(name), now_wall_ms=at_ms)

    def forget_landed(self) -> None:
        store = RecordUploadService(self.ws.project)._store
        with store._lock:
            store._conn.execute(
                "UPDATE record_upload_files SET landed_ns = NULL WHERE session_id = ?",
                (self.session_id,),
            )

    def ack(self, segment: int, join_ms: int, seconds: float) -> None:
        _ack_pcm(
            RecordUploadService(self.ws.project),
            session_id=self.session_id,
            take=0,
            pid=self.guest,
            segment=segment,
            join_offset_ms=join_ms,
            pcm=_pcm_s(seconds),
        )

    def land(self):
        return RecordLandingService(self.ws).land(align=lambda _p: None)

    def placed(self) -> list[tuple[float, float, float]]:
        prefix = f"rec-{self.session_id}-0-{self.guest}-"
        return sorted(
            (round(c.timeline_start, 3), round(c.source_start, 3), round(c.source_end, 3))
            for c in self.ws.project.clips
            if (c.source_id or "").startswith(prefix)
        )

    def conflicts(self) -> dict[int, str]:
        rows = RecordUploadService(self.ws.project).status(session_id=self.session_id)
        return {
            int(r["segment_index"]): str(r["land_conflict_reason"])
            for r in rows["segments"]
            if r.get("land_failed")
        }


def _paused_take(minimal_project, sample_wav) -> _Room:
    room = _Room(minimal_project, sample_wav)
    room.cmd("Start", 0)
    room.cmd("Pause", 2_000)
    room.cmd("Resume", 5_000)
    room.cmd("Stop", 7_000)
    return room


RELOADED = [(0.0, 0.0, 2.0), (2.0, 0.0, 2.0)]


def test_overrun_past_pause_lands_after_the_resumed_segment(
    minimal_project, sample_wav, tmp_workspace
):
    room = _paused_take(minimal_project, sample_wav)
    room.ack(1, 2_000, 2.0)
    room.land()
    room.ack(0, 0, 3.0)
    room.land()
    assert room.conflicts() == {}
    assert room.placed() == RELOADED


def test_overrun_past_pause_landed_first_does_not_block_the_resumed_segment(
    minimal_project, sample_wav, tmp_workspace
):
    room = _paused_take(minimal_project, sample_wav)
    room.ack(0, 0, 3.0)
    room.land()
    room.ack(1, 2_000, 2.0)
    room.land()
    assert room.conflicts() == {}
    assert room.placed() == RELOADED


def test_overrun_and_resumed_segment_in_one_land_do_not_overlap(
    minimal_project, sample_wav, tmp_workspace
):
    room = _paused_take(minimal_project, sample_wav)
    room.ack(0, 0, 3.0)
    room.ack(1, 2_000, 2.0)
    result = room.land()
    assert room.placed() == RELOADED
    assert result["align_fallback"] is False
    raw = next(row for row in result["clips"] if row["segment_index"] == 0)["raw_path"]
    rate, _channels, samples = wav_pcm_info(Path(room.ws.project.workspace_dir) / raw)
    assert samples / rate == pytest.approx(3.0)
    room.land()
    assert room.conflicts() == {}
    assert room.placed() == RELOADED


def test_pause_and_resume_both_missed_leaves_the_pause_out(
    minimal_project, sample_wav, tmp_workspace
):
    room = _paused_take(minimal_project, sample_wav)
    room.ack(0, 0, 7.0)
    room.land()
    assert room.conflicts() == {}
    assert room.placed() == [(0.0, 0.0, 2.0), (2.0, 5.0, 7.0)]


def test_overrun_past_stop_stays_off_the_timeline(minimal_project, sample_wav, tmp_workspace):
    room = _Room(minimal_project, sample_wav)
    room.cmd("Start", 0)
    room.cmd("Stop", 2_000)
    room.ack(0, 0, 6.0)
    room.land()
    assert room.placed() == [(0.0, 0.0, 2.0)]


def test_overrun_past_pause_then_stop_stays_off_the_timeline(
    minimal_project, sample_wav, tmp_workspace
):
    room = _Room(minimal_project, sample_wav)
    room.cmd("Start", 0)
    room.cmd("Pause", 2_000)
    room.cmd("Stop", 5_000)
    room.ack(0, 0, 4.0)
    room.land()
    assert room.placed() == [(0.0, 0.0, 2.0)]


def test_staged_session_holds_only_the_audio_before_the_pause(
    minimal_project, sample_wav, tmp_workspace
):
    room = _Room(minimal_project, sample_wav, target={"kind": "insert", "at_sec": 0.0})
    room.cmd("Start", 0)
    room.cmd("Pause", 2_000)
    room.cmd("Resume", 5_000)
    room.cmd("Stop", 7_000)
    room.ack(0, 0, 3.0)
    room.ack(1, 2_000, 2.0)
    room.land()
    (suggestion,) = room.ws.project.editorial.session_suggestions
    rows = sorted((t.segment_index, t.offset_s, t.duration_s) for t in suggestion.takes)
    assert rows == [(0, 0.0, 2.0), (1, 2.0, 2.0)]


def test_control_segment_the_guest_already_trimmed_lands(
    minimal_project, sample_wav, tmp_workspace
):
    room = _paused_take(minimal_project, sample_wav)
    room.ack(0, 0, 2.0)
    room.ack(1, 2_000, 2.0)
    room.land()
    assert room.conflicts() == {}
    assert room.placed() == RELOADED


SPLIT = [(0.0, 0.0, 2.0), (2.0, 5.0, 7.0)]


def _take(*pauses: tuple[int, int | None], stopped_ms: int | None) -> TakeState:
    return TakeState(
        take_index=0,
        session_start_wall_ms=0,
        session_start_iso="1970-01-01T00:00:00Z",
        stopped_wall_ms=stopped_ms,
        consented_participant_ids=["p_host", "p_guest"],
        pauses=[
            PauseEntry(seq=i, pause_wall_ms=start, resume_wall_ms=end)
            for i, (start, end) in enumerate(pauses)
        ],
    )


@pytest.mark.parametrize(
    ("take", "join_ms", "seconds", "spans"),
    [
        (_take((2_000, 5_000), stopped_ms=7_000), 2_000, 2.0, [(0.0, 2.0, 2_000)]),
        (_take(stopped_ms=2_000), 0, 2.5, [(0.0, 2.5, 0)]),
        (_take(stopped_ms=2_000), 0, 2.6, [(0.0, 2.0, 0)]),
        (_take((2_000, None), stopped_ms=None), 0, 9.0, [(0.0, 2.0, 0)]),
        (_take((2_000, 5_000), stopped_ms=5_000), 0, 5.3, [(0.0, 2.0, 0)]),
        (
            _take((2_000, 3_000), (5_000, 7_000), stopped_ms=9_000),
            0,
            9.0,
            [(0.0, 2.0, 0), (3.0, 5.0, 2_000), (7.0, 9.0, 4_000)],
        ),
    ],
)
def test_on_record_spans(take, join_ms, seconds, spans):
    assert on_record_spans(take, join_ms, seconds) == [RecordedSpan(*row) for row in spans]


def test_drift_measures_the_on_record_length(tmp_path: Path):
    take = _take((2_000, 5_000), stopped_ms=7_000)
    files = {("p_host", 0): 2.0, ("p_host", 1): 2.0, ("p_guest", 0): 7.0}
    joins = {("p_host", 1): 2_000}
    for (pid, segment), seconds in files.items():
        pcm = _pcm_s(seconds)
        (tmp_path / f"{pid}-{segment}.wav").write_bytes(pcm_wav_header(len(pcm)) + pcm)
    drift_ms, details = measure_keeper_drifts(
        session_id="a" * 12,
        takes=[take],
        segments=[
            {
                "take_index": 0,
                "participant_id": pid,
                "segment_index": segment,
                "join_offset_ms": joins.get((pid, segment), 0),
                "file_ack": True,
            }
            for pid, segment in files
        ],
        acked_wav=lambda _s, _t, pid, segment: tmp_path / f"{pid}-{segment}.wav",
        tombstoned=set(),
    )
    assert drift_ms == pytest.approx(0.0, abs=1.0)
    assert {row["drift_ms"] for row in details} == {0.0}


@pytest.mark.parametrize("end", ["removal", "decline", "short"])
def test_drift_compares_a_cut_keeper_with_the_persons_own_end(tmp_path: Path, end: str):
    take = _take(stopped_ms=60_000)
    if end != "short":
        start = take.session_start_wall_ms
        take.consent_windows = {
            "p_guest": [ConsentWindow(start_wall_ms=start, end_wall_ms=start + 30_000)]
        }
    for pid, seconds in (("p_host", 60.0), ("p_guest", 30.0)):
        pcm = _pcm_s(seconds)
        (tmp_path / f"{pid}.wav").write_bytes(pcm_wav_header(len(pcm)) + pcm)
    _drift, details = measure_keeper_drifts(
        session_id="a" * 12,
        takes=[take],
        segments=[
            {"take_index": 0, "participant_id": pid, "segment_index": 0, "file_ack": True}
            for pid in ("p_host", "p_guest")
        ],
        acked_wav=lambda _s, _t, pid, _segment: tmp_path / f"{pid}.wav",
        tombstoned=set(),
    )
    errors = {row["participant_id"]: row["duration_error_ms"] for row in details}
    expected = -30_000.0 if end == "short" else 0.0
    assert errors["p_guest"] == pytest.approx(expected, abs=1.0)
    assert needs_align_fallback([take], drift_ms=errors["p_guest"]) is (end == "short")


def test_split_segment_re_land_is_a_no_op(minimal_project, sample_wav, tmp_workspace):
    room = _paused_take(minimal_project, sample_wav)
    room.ack(0, 0, 7.0)
    assert [row["duration_s"] for row in room.land()["clips"]] == [2.0, 2.0]
    ids = sorted(c.id for c in room.ws.project.clips)
    room.forget_landed()
    room.land()
    assert room.conflicts() == {}
    assert room.placed() == SPLIT
    assert sorted(c.id for c in room.ws.project.clips) == ids


@pytest.mark.parametrize("mode", ["replace", "add"])
def test_edited_split_segment_conflicts_until_the_host_chooses(
    minimal_project, sample_wav, tmp_workspace, mode
):
    room = _paused_take(minimal_project, sample_wav)
    room.ack(0, 0, 7.0)
    room.land()

    def trim_second(project):
        next(c for c in project.clips if c.source_start == 5.0).source_start = 5.5

    with write_grant(WriteGrantKind.DISPATCHER):
        room.ws.mutate("before trim", "after trim", trim_second)
    edited = [(0.0, 0.0, 2.0), (2.0, 5.5, 7.0)]
    room.forget_landed()
    room.land()
    assert room.conflicts() == {0: "partial_already_placed"}
    assert room.placed() == edited

    RecordLandingService(room.ws).land(align=lambda _p: None, conflict_mode=mode)
    assert room.conflicts() == {}
    if mode == "replace":
        assert room.placed() == SPLIT
        return
    recovered = [c for c in room.ws.project.clips if c.source_id.endswith("-recovered")]
    assert sorted((c.timeline_start, c.source_start, c.source_end) for c in recovered) == SPLIT
    assert {c.track_id.endswith("_recovered") for c in recovered} == {True}
    assert room.placed() == sorted(edited + SPLIT)


def test_start_session_opens_only_the_on_record_time(minimal_project, sample_wav, tmp_workspace):
    room = _Room(minimal_project, sample_wav, target={"kind": "start"})

    def add_episode(project):
        project.tracks.append(Track(id="episode", label="Episode", role=TrackRole.DIALOGUE))
        project.clips.append(
            Clip(id="old", track_id="episode", source_start=0.0, source_end=1.0, timeline_start=0.0)
        )

    with write_grant(WriteGrantKind.DISPATCHER):
        room.ws.mutate("before episode", "after episode", add_episode)
    room.cmd("Start", 0)
    room.cmd("Pause", 2_000)
    room.cmd("Resume", 5_000)
    room.cmd("Stop", 7_000)
    room.ack(0, 0, 7.0)
    room.land()
    assert room.placed() == SPLIT
    assert next(c for c in room.ws.project.clips if c.id == "old").timeline_start == 4.0


def test_stale_ack_rollback_removes_every_clip_of_a_split_segment(
    minimal_project, sample_wav, tmp_workspace, monkeypatch
):
    room = _paused_take(minimal_project, sample_wav)
    room.ack(0, 0, 7.0)
    store = RecordUploadService(room.ws.project)._store
    _race_on_commit(
        monkeypatch,
        when=lambda project: any((c.source_id or "").startswith("rec-") for c in project.clips),
        race=lambda: store.mark_file(
            session_id=room.session_id,
            take_index=0,
            participant_id=room.guest,
            segment_index=0,
            file_sha256="f" * 64,
            byte_length=480,
        ),
    )
    assert room.land()["clips"] == []
    assert room.placed() == []
    assert not any(s.id.startswith("rec-") for s in room.ws.project.sources)


def test_staged_split_segment_holds_its_first_part_and_keeps_the_file(
    minimal_project, sample_wav, tmp_workspace
):
    room = _Room(minimal_project, sample_wav, target={"kind": "insert", "at_sec": 0.0})
    room.cmd("Start", 0)
    room.cmd("Pause", 2_000)
    room.cmd("Resume", 5_000)
    room.cmd("Stop", 7_000)
    room.ack(0, 0, 7.0)
    room.land()
    (suggestion,) = room.ws.project.editorial.session_suggestions
    assert [(t.offset_s, t.duration_s) for t in suggestion.takes] == [(0.0, 2.0)]

    def accept(project):
        accept_session_suggestion(project, suggestion.id, defaults=room.ws.effective_config())

    with write_grant(WriteGrantKind.DISPATCHER):
        room.ws.mutate("before accept", "after accept", accept)
    assert room.placed() == [(0.0, 0.0, 2.0)]
    (track,) = [t for t in room.ws.project.tracks if t.id == room.ws.project.clips[-1].track_id]
    assert track.media is not None and track.media.duration_sec == pytest.approx(7.0)

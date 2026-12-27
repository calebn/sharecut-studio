"""A camera that recorded on through a pause its page never heard of (#6040).

The takes here are told in seconds on the wall. A page that missed a pause says that its files
start on a clock that ran on through it, and one that is back in the room has the true clock.
"""

from __future__ import annotations

import subprocess
from collections.abc import Iterator, Sequence
from pathlib import Path

import numpy as np
import pytest
from tests.test_record_host_video import command, project_of, rows, run_worker
from tests.test_record_video_sync_sound import ack, camera_file, in_pieces, record, syncs, voice
from tests.video_guest_fixtures import VideoRoom, consent, video_room

from podcast_mcp.engines.camera_frame import CameraFrame
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe
from podcast_mcp.models import EpisodeProject
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import HistoryService
from podcast_mcp.services.media import SocialClipRenderOptions, render_project_social_clip
from podcast_mcp.services.record import video_landing_land
from podcast_mcp.services.record.landing import RecordLandingService
from podcast_mcp.services.record.state import PauseEntry, TakeState
from podcast_mcp.services.record.take_wall import clock_sec, shown_length, starts_in_take
from podcast_mcp.services.record.upload import cached_record_upload_store
from podcast_mcp.services.remote_mcp.limits import reset_host_limiters_for_tests
from podcast_mcp.services.session_sync import sync_db_path
from podcast_mcp.util.workspace_admission import project_ref

#: From when to when on the wall, and where the page said that it starts.
Piece = tuple[float, float, float]


@pytest.fixture
def room(
    minimal_project: Path, sample_wav: Path, tmp_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[VideoRoom]:
    reset_host_limiters_for_tests()
    with video_room(minimal_project, sample_wav, monkeypatch, stop=False) as built:
        yield built


def run_take(room: VideoRoom, pauses: Sequence[tuple[float, float]], stop: float) -> None:
    for begin, end in pauses:
        command(room, "Pause", round(begin * 1000))
        command(room, "Resume", round(end * 1000))
    command(room, "Stop", round(stop * 1000))


def land(room: VideoRoom, microphone: Sequence[Piece]) -> None:
    for index, (begin, end, said) in enumerate(microphone):
        ack(room, voice(begin, end), said, segment=index)
    RecordLandingService(ProjectWorkspace.open(room.ws.path)).land(align=lambda _p: None)
    run_worker(room, later_s=21)
    assert [(row.state.value, row.reason) for row in rows(room)] == [("landed", None)] * len(
        rows(room)
    )


def record_cameras(room: VideoRoom, tmp_path: Path, cameras: Sequence[Piece]) -> None:
    for index, (begin, end, said) in enumerate(cameras):
        path = camera_file(tmp_path / f"{index}.mp4", voice(begin, end), codec="pcm_s16le")
        record(room, path.read_bytes(), at=said)


def recorded_clips(room: VideoRoom, project: EpisodeProject) -> list:
    own = (c for c in project.clips if (c.source_id or "").startswith(f"rec-{room.sid}"))
    return sorted(own, key=lambda clip: clip.timeline_start)


def seen_and_heard(
    room: VideoRoom, cameras: Sequence[float], microphone: Sequence[Piece]
) -> list[tuple[float, float | None]]:
    """For each half second of the take on the timeline: when on the wall was heard what is
    heard there, and when was seen what is seen there. *cameras* are the starts of the files."""
    project = project_of(room)
    [camera] = project.timeline.cameras
    timeline = SessionTimeline(project)
    began = dict(zip((row.media_id for row in rows(room)), cameras, strict=True))
    out: list[tuple[float, float | None]] = []
    for clip in recorded_clips(room, project):
        source_began = microphone[int(clip.source_id.rsplit("-", 1)[1])][0]
        for at in np.arange(0.25, clip.source_end - clip.source_start, 0.5):
            frame = timeline.camera_frame_at(camera.id, clip.timeline_start + at)
            seen = began[frame.media_id] + frame.pts_sec if isinstance(frame, CameraFrame) else None
            out.append((source_began + clip.source_start + at, seen))
    return out


def assert_in_step(pairs: list[tuple[float, float | None]], nothing: Sequence[float] = ()) -> None:
    """All is seen as it was heard, and nothing only at the seconds on the wall of *nothing*."""
    assert [heard for heard, seen in pairs if seen is None] == pytest.approx(list(nothing))
    shown = [(heard, seen) for heard, seen in pairs if seen is not None]
    assert [seen for _, seen in shown] == pytest.approx([heard for heard, _ in shown], abs=0.04)


@pytest.mark.parametrize(
    ("pauses", "cameras", "microphone", "nothing"),
    [
        pytest.param(
            [(4, 7), (12, 14)],
            [(0, 12, 0), (14, 20, 9)],
            [(0, 12, 0), (14, 20, 9)],
            [],
            id="a new recording after one missed pause",
        ),
        pytest.param(
            [(2, 4), (7, 9), (12, 14)],
            [(0, 12, 0), (14, 20, 8)],
            [(0, 12, 0), (14, 20, 8)],
            [],
            id="a new recording after two",
        ),
        pytest.param(
            [(4, 7)],
            [(0, 9, 0), (11, 16, 8)],
            [(0, 16, 0)],
            [9.25, 9.75, 10.25, 10.75],
            id="the camera off and on again, while the microphone went on",
        ),
        pytest.param(
            [(4, 8)],
            [(0, 12, 0), (17, 23, 13)],
            [(0, 23, 0)],
            [12.25 + half / 2 for half in range(10)],
            id="the camera off for a second longer than the missed pause",
        ),
        pytest.param(
            [(14, 15)],
            [(0.9, 10.9, 0.9), (10.9, 16, 10.0)],
            [(0, 16, 0)],
            [0.25, 0.75],
            id="another camera at once, whose start is read too early",
        ),
        pytest.param(
            [(4, 7)],
            [(0, 14, 0)],
            [(0, 3, 0), (3.5, 14, 3.5)],
            [0.25, 0.75, 1.25, 1.75, 2.25, 2.75],
            id="another microphone before the pause",
        ),
        pytest.param(
            [(4, 7)],
            [(0, 16, 0)],
            [(0, 7.5, 0), (8, 16, 5)],
            [0.25, 0.75, 1.25, 1.75, 2.25, 2.75, 3.25, 3.75, 7.25],
            id="another microphone after it",
        ),
    ],
)
def test_the_picture_stays_with_the_sound_after_a_missed_pause(
    room: VideoRoom,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pauses: list[tuple[float, float]],
    cameras: list[Piece],
    microphone: list[Piece],
    nothing: list[float],
) -> None:
    # By the clock alone: the sync sound must not have to mend it.
    monkeypatch.setattr(video_landing_land, "hear_segment", lambda *_a, **_kw: None)
    record_cameras(room, tmp_path, cameras)
    run_take(room, pauses, max(end for _, end, _ in cameras))
    land(room, microphone)
    pairs = seen_and_heard(room, [begin for begin, _, _ in cameras], microphone)
    assert not any(begin < heard < end for heard, _ in pairs for begin, end in pauses)
    assert_in_step(pairs, nothing)


@pytest.mark.parametrize(
    "pauses",
    [
        pytest.param([(5, 7)], id="in the second file"),
        pytest.param([(1, 3), (5, 7)], id="in the first two"),
        pytest.param([(0.5, 9)], id="over the whole second file and two cuts"),
    ],
)
def test_files_cut_from_a_recorder_that_missed_a_pause_show_all_of_the_take(
    room: VideoRoom,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pauses: list[tuple[float, float]],
) -> None:
    monkeypatch.setattr(video_landing_land, "hear_segment", lambda *_a, **_kw: None)
    path = camera_file(tmp_path / "cam.mp4", voice(0, 12), codec="pcm_s16le")
    for at, data in in_pieces(path, 3):
        record(room, data, at=at)
    run_take(room, pauses, 12)
    land(room, [(0, 12, 0)])
    # The files keep the times of their recorder.
    assert_in_step(seen_and_heard(room, [0, 0, 0], [(0, 12, 0)]))


def test_a_microphone_file_that_has_not_landed_still_places_the_next(
    room: VideoRoom, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(video_landing_land, "hear_segment", lambda *_a, **_kw: None)
    record_cameras(room, tmp_path, [(14, 23, 10)])
    run_take(room, [(4, 8)], 24)
    microphone = [(0, 12, 0), (12, 24, 12)]
    for index, (begin, end, said) in enumerate(microphone):
        ack(room, voice(begin, end), said, segment=index)
    RecordLandingService(ProjectWorkspace.open(room.ws.path)).land(align=lambda _p: None)
    project = project_of(room)
    store = cached_record_upload_store(sync_db_path(project), workspace_ref=project_ref(project))
    with store._lock:
        store._conn.execute(
            "UPDATE record_upload_files SET landed_ns = NULL WHERE segment_index = 0"
        )
        store._conn.commit()
    run_worker(room, later_s=21)
    pairs = seen_and_heard(room, [14], microphone)
    assert_in_step([pair for pair in pairs if pair[1] is not None])
    # The second file's clip ends at 20 s: audio lands where the page says (see the docs).
    assert sum(seen is not None for _, seen in pairs) == 12


def test_a_decline_is_measured_from_the_start_that_the_page_said(room: VideoRoom) -> None:
    consent(room.service(), room.guests[0], False, at_ms=20_000)
    command(room, "Stop", 30_000)
    # The second camera says a start from before the first one's end, and is put after it.
    for segment, (start, length) in enumerate([(0.9, 5.0), (5.0, 10.0), (15.0, 5.0)]):
        payload = f"video {segment}".encode()
        where = {"segment_index": segment, "start_session_sec": start, "duration_sec": length}
        assert room.presign(payload, **where).status_code == 200


def test_the_sync_sound_still_moves_a_recording_after_a_missed_pause(
    room: VideoRoom, tmp_path: Path
) -> None:
    late = 0.18
    record_cameras(room, tmp_path, [(0, 12, late), (14, 22, 9 + late)])
    run_take(room, [(4, 7), (12, 14)], 22)
    microphone = [(0, 12, 0), (14, 22, 9)]
    land(room, microphone)
    assert [row.method for row in syncs(room)] == ["audio", "audio"]
    assert_in_step(seen_and_heard(room, [0, 14], microphone))


def test_undo_redo_and_a_second_landing_keep_the_place(
    room: VideoRoom, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(video_landing_land, "hear_segment", lambda *_a, **_kw: None)
    record_cameras(room, tmp_path, [(0, 12, 0), (14, 20, 9)])
    run_take(room, [(4, 7), (12, 14)], 20)
    microphone = [(0, 12, 0), (14, 20, 9)]
    land(room, microphone)
    placed = project_of(room).timeline.cameras
    for move in ("undo", "redo"):
        with write_grant(WriteGrantKind.DISPATCHER):
            getattr(HistoryService(ProjectWorkspace.open(room.ws.path)), move)()
        assert bool(project_of(room).timeline.cameras) is (move == "redo")
    assert project_of(room).timeline.cameras == placed

    store = room.store()
    with store._lock:
        store._conn.execute("UPDATE record_video_segments SET state = 'staged'")
        store._conn.commit()
    run_worker(room, later_s=21)
    assert [row.state.value for row in rows(room)] == ["landed", "landed"]
    assert project_of(room).timeline.cameras == placed
    assert_in_step(seen_and_heard(room, [0, 14], microphone))


def test_an_export_shows_each_moment_as_it_was_recorded(
    room: VideoRoom, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine = FFmpegEngine()
    encoder = "libopenh264"
    probe = VideoEncoderProbe("openh264", encoder, "hw: none", (encoder,), (), "b" * 64)

    def run(argv: Sequence[str]) -> None:
        """Runs it as it is, but for the encoder, which not every computer has."""
        if encoder in argv:
            argv = [*argv[: argv.index(encoder)], "mpeg4", "-q:v", "2", argv[-1]]
        subprocess.run(argv, check=True, capture_output=True)

    monkeypatch.setattr(video_landing_land, "hear_segment", lambda *_a, **_kw: None)
    # Each second of the camera is a gray of its own, 10 levels lighter than the one before.
    gray = "color=black:s=64x48:r=30,geq=lum='{}+10*floor(T)':cb=128:cr=128"
    for name, begin, end, said in (("a", 0, 6, 0), ("b", 8, 14, 3)):
        path = tmp_path / f"{name}.mp4"
        camera_file(
            path, voice(begin, end), codec="pcm_s16le", picture=gray.format(40 + 10 * begin)
        )
        record(room, path.read_bytes(), at=said)
    run_take(room, [(2, 5), (6, 8)], 14)
    land(room, [(0, 6, 0), (8, 14, 3)])

    ws = ProjectWorkspace.open(room.ws.path)
    clips = recorded_clips(room, ws.project)
    assert [clip.source_start for clip in clips] == [0.0, 5.0, 0.0]
    began = clips[0].timeline_start
    made = render_project_social_clip(
        ws,
        clip_id="around_the_pauses",
        start_sec=began + 1,
        end_sec=began + 5,
        options=SocialClipRenderOptions(burn_captions=False, write_sidecar=False),
        probe=probe,
        runner=run,
    )
    argv = [engine.ffmpeg, "-v", "error", "-i", str(ws.path.parent / made.video_relpath)]
    argv += ["-vf", "fps=2,crop=iw/8:ih/8,scale=1:1,format=gray", "-f", "rawvideo", "-"]
    shown = np.frombuffer(subprocess.run(argv, check=True, capture_output=True).stdout, np.uint8)
    # The second on the wall that each half second of the export shows.
    seconds = [round((level * 219 / 255 + 16 - 40) / 10) for level in shown.astype(float)]
    assert seconds == [1, 1, 5, 5, 8, 8, 9, 9]


@pytest.mark.parametrize(
    ("declined", "length", "status"),
    [
        pytest.param(14, 12, 200, id="all of it was before the Decline"),
        pytest.param(11, 12, 403, id="it goes on after it"),
        pytest.param(5, 12, 403, id="the Decline was in the pause"),
    ],
)
def test_a_guest_who_missed_a_pause_can_send_what_came_before_a_decline(
    room: VideoRoom, declined: float, length: float, status: int
) -> None:
    command(room, "Pause", 4_000)
    command(room, "Resume", 10_000)
    consent(room.service(), room.guests[0], False, at_ms=round(declined * 1000))
    command(room, "Stop", 20_000)
    sent = room.presign(b"video", start_session_sec=0.0, duration_sec=length)
    assert sent.status_code == status, sent.text
    assert ("record_consent_required" in str(sent.headers) + sent.text) is (status == 403)


def test_a_guest_who_missed_a_pause_can_send_the_next_file_of_the_recorder(
    room: VideoRoom,
) -> None:
    command(room, "Pause", 4_000)
    command(room, "Resume", 10_000)
    consent(room.service(), room.guests[0], False, at_ms=16_000)
    command(room, "Stop", 20_000)

    def send(segment: int, start: float, length: float) -> int:
        payload = f"video {segment}".encode()
        where = {"segment_index": segment, "start_session_sec": start, "duration_sec": length}
        return room.presign(payload, **where).status_code

    assert send(0, 0.0, 11.0) == 200
    # From 11 s to 15 s on the wall, and from there on past the Decline at 16 s.
    assert send(1, 11.0, 4.0) == 200
    assert send(2, 15.0, 4.0) == 403
    # The page is back, and has started a recorder of its own at 11 s of the true clock.
    assert send(3, 11.0, 1.0) == 403


def _take(*pauses: tuple[float, float | None], stopped: float | None = None) -> TakeState:
    return TakeState(
        take_index=0,
        session_start_wall_ms=5_000,
        session_start_iso="2026-01-01T00:00:00Z",
        stopped_wall_ms=None if stopped is None else 5_000 + round(stopped * 1000),
        consented_participant_ids=[],
        pauses=[
            PauseEntry(
                seq=seq,
                pause_wall_ms=5_000 + round(begin * 1000),
                resume_wall_ms=None if end is None else 5_000 + round(end * 1000),
            )
            for seq, (begin, end) in enumerate(pauses)
        ],
    )


@pytest.mark.parametrize(
    ("take", "files", "starts"),
    [
        (_take(), [(0.18, 300.0), (300.18, 300.0)], [0.18, 300.18]),
        # Heard on time, or a little late: the next one has the true clock.
        (_take((10, 60)), [(0.0, 10.4), (10.4, 5.0)], [0.0, 60.4]),
        (_take((10, 60)), [(0.0, 12.0), (10.1, 5.0)], [0.0, 60.1]),
        # It reads a hair before the pause it began after.
        (_take((10, 60)), [(0.0, 10.0), (9.98, 5.0)], [0.0, 59.98]),
        # Missed, with a cut in the pause and one after it, and then a new recorder.
        (_take((10, 60)), [(0.0, 30.0), (30.0, 40.0), (70.0, 5.0)], [0.0, 30.0, 70.0]),
        (_take((10, 60)), [(0.0, 70.0), (21.0, 5.0)], [0.0, 71.0]),
        # The camera was off for as long as the pause it missed: the page was back by then.
        (_take((4, 8)), [(0.0, 12.0), (12.5, 5.0)], [0.0, 16.5]),
        # The same after a pause it did hear: that one isn't missed again.
        (_take((4, 6), (100, 130)), [(0.0, 4.0), (4.0, 300.0), (304.0, 9.0)], [0.0, 6.0, 306.0]),
        # Nothing tells of a file that didn't arrive.
        (_take((10, 60)), [(300.0, 5.0)], [350.0]),
    ],
)
def test_when_the_files_of_a_page_began(
    take: TakeState, files: list[tuple[float, float]], starts: list[float]
) -> None:
    assert starts_in_take(take, files) == pytest.approx(starts)


def test_a_camera_started_again_begins_no_earlier_than_its_last_file_ended() -> None:
    files = [(0.9, 10.0), (10.0, 300.0), (310.0, 5.0), (314.8, 5.0), (317.0, 5.0)]
    starts = starts_in_take(_take(), files, apart=True)
    # The fourth overlaps by a frame's guess, which landing takes, and the last by too much to mend.
    assert starts == pytest.approx([0.9, 10.9, 310.9, 315.9, 317.0])
    assert starts_in_take(_take(), files) == pytest.approx([start for start, _ in files])


@pytest.mark.parametrize(
    ("take", "start", "length", "shown"),
    [
        (_take(stopped=20), 5.0, 15.4, 15.4),
        (_take(stopped=20), 5.0, 18.0, 15.0),
        (_take((10, None), stopped=20), 5.0, 18.0, 5.0),
        (_take((10, 15), stopped=20), 5.0, 7.0, 5.0),
        (_take((10, 15), stopped=20), 5.0, 14.0, 14.0),
        # All of it is off the record, and no clip of the person plays there.
        (_take((10, 15), stopped=20), 11.0, 3.0, 3.0),
        (_take(stopped=20), 30.0, 3.0, 3.0),
        (None, 5.0, 3.0, 3.0),
    ],
)
def test_how_much_of_a_file_is_shown(
    take: TakeState | None, start: float, length: float, shown: float
) -> None:
    assert shown_length(take, start, length) == pytest.approx(shown)


def test_the_clock_stands_still_in_a_pause_that_ended() -> None:
    take = _take((10, 15), (18, None))
    assert [clock_sec(take, at) for at in (9, 12, 16, 20)] == [9, 10, 11, 15]

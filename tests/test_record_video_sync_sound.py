"""A recorded camera is lined up by the person's own sound inside its file (#6040)."""

from __future__ import annotations

import itertools
import subprocess
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from tests.test_camera_sound_sync import _wav
from tests.test_record_host_video import command, finish, grow, project_of, rows, run_worker, start
from tests.test_record_landing import _ack_pcm
from tests.test_video_sound_sync import RATE, speech
from tests.video_guest_fixtures import VideoRoom, video_room

from podcast_mcp.engines.camera_frame import CameraFrame, CameraSpan
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.ffmpeg.sound_pieces import SoundPiece
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.sync_sound_times import SyncSoundTimes, sound_blocks
from podcast_mcp.engines.video_segment_sound import SegmentPart, line_up
from podcast_mcp.engines.video_sync import (
    CameraSyncMeasurement,
    FloatArray,
    SyncStep,
    map_media_to_lead_sec,
)
from podcast_mcp.models.video import CameraSync
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import DownloadCancelled, video_segment_sound
from podcast_mcp.services.media.camera_sync import sync_row
from podcast_mcp.services.record import (
    HOST_PARTICIPANT_ID,
    RecordUploadService,
    VideoLandingWorker,
    video_landing_land,
)
from podcast_mcp.services.record.landing import RecordLandingService
from podcast_mcp.services.record.landing_errors import LandBusyError
from podcast_mcp.services.record.landing_lock import room_land_lock
from podcast_mcp.services.record.video_host_fragments import whole_fragments
from podcast_mcp.services.remote_mcp.limits import reset_host_limiters_for_tests

VOICE = speech(24.0, seed=11)


@pytest.fixture
def room(
    minimal_project: Path, sample_wav: Path, tmp_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[VideoRoom]:
    reset_host_limiters_for_tests()
    with video_room(minimal_project, sample_wav, monkeypatch, stop=False) as built:
        yield built


def voice(start_sec: float, end_sec: float) -> FloatArray:
    return VOICE[round(start_sec * RATE) : round(end_sec * RATE)]


def camera_file(
    path: Path, sound: FloatArray, *, codec: str = "aac", picture: str = "color=navy:s=64x48:r=30"
) -> Path:
    """A picture with the sync sound beside it, in fragments as a browser's recorder makes them."""
    seconds = sound.size / RATE
    argv = [FFmpegEngine().ffmpeg, "-v", "error", "-y"]
    argv += ["-i", str(_wav(path.with_suffix(".wav"), sound))]
    argv += ["-f", "lavfi", "-i", picture, "-t", str(seconds)]
    argv += ["-map", "0:a", "-map", "1:v", "-c:v", "prores_ks", "-c:a", codec]
    argv += ["-movflags", "+empty_moov+default_base_moof+delay_moov"]
    argv += ["-frag_duration", "2000000", "-f", "mov", str(path)]
    subprocess.run(argv, check=True)
    return path


def picture_later(path: Path, seconds: float) -> Path:
    """Let the picture start *seconds* after the sound: it is the second track of the file."""
    data = bytearray(path.read_bytes())
    scale = data.index(b"mdhd", data.index(b"mdhd") + 4) + 16
    ticks = round(seconds * int.from_bytes(data[scale : scale + 4], "big"))
    at = data.find(b"tfhd")
    while at >= 0:
        if int.from_bytes(data[at + 8 : at + 12], "big") == 2:
            time = data.index(b"tfdt", at) + 8
            size = 8 if data[time - 4] == 1 else 4
            later = int.from_bytes(data[time : time + size], "big") + ticks
            data[time : time + size] = later.to_bytes(size, "big")
        at = data.find(b"tfhd", at + 4)
    path.write_bytes(data)
    return path


def record(room: VideoRoom, data: bytes, at: float) -> None:
    segment = start(room, at=at).json()["segment_index"]
    assert grow(room, data, segment=segment).status_code == 200
    assert finish(room, len(data), segment=segment).status_code == 200


def ack(room: VideoRoom, wav: FloatArray, join_sec: float = 0.0, segment: int = 0) -> None:
    at = np.arange(wav.size * 3) / 3.0
    pcm = np.interp(at, np.arange(wav.size), wav) / float(np.max(np.abs(wav))) * 20_000.0
    _ack_pcm(
        RecordUploadService(project_of(room)),
        session_id=room.sid,
        take=0,
        pid=HOST_PARTICIPANT_ID,
        segment=segment,
        join_offset_ms=round(join_sec * 1000),
        pcm=pcm.astype("<i2").tobytes(),
    )


def land(room: VideoRoom, wav: FloatArray, join_sec: float = 0.0) -> None:
    command(room, "Stop", 60_000)
    ack(room, wav, join_sec)
    land_recorded(room)


def land_recorded(room: VideoRoom) -> None:
    RecordLandingService(ProjectWorkspace.open(room.ws.path)).land(align=lambda _p: None)
    run_worker(room, later_s=21)
    assert {row.state.value for row in rows(room)} == {"landed"}


def syncs(room: VideoRoom) -> list[CameraSync]:
    [camera] = project_of(room).timeline.cameras
    return [media.sync[0] for media in camera.media]


def first_picture(path: Path) -> float:
    """When the picture starts on the file's clock. An encoder's lead-in can come before it."""
    return FFmpegEngine().video_packet_extent(path)[0]


def picture_at(room: VideoRoom, wav_sec: float) -> float:
    """The second on the file's clock that shows when *wav_sec* of the recording is heard."""
    project = project_of(room)
    [camera] = project.timeline.cameras
    clip = next(c for c in project.clips if (c.source_id or "").startswith(f"rec-{room.sid}"))
    at = clip.timeline_start + wav_sec - clip.source_start
    frame = SessionTimeline(project).camera_frame_at(camera.id, at)
    assert isinstance(frame, CameraFrame)
    return frame.pts_sec


@pytest.mark.parametrize("codec", ["pcm_s16le", "aac"])
@pytest.mark.parametrize("off", [0.18, -0.4, 1.3])
def test_the_picture_goes_where_its_sound_is_in_the_recording(
    room: VideoRoom, tmp_path: Path, codec: str, off: float
) -> None:
    path = camera_file(tmp_path / "cam.mp4", voice(5.0, 13.0), codec=codec)
    # The recording starts at 1 s of the take, and the clock is wrong by *off*.
    record(room, path.read_bytes(), at=1.0 + 5.0 - off)
    land(room, voice(0.0, 20.0), join_sec=1.0)
    [row] = syncs(room)
    assert row.method == "audio" and row.usable
    assert picture_at(room, 9.0) - first_picture(path) == pytest.approx(4.0, abs=0.002)


@pytest.mark.parametrize(
    "sound",
    [
        pytest.param(np.zeros(8 * RATE), id="silence"),
        pytest.param(speech(8.0, seed=90), id="another sound"),
        pytest.param(voice(10.0, 18.0), id="too far from the clock's place"),
        pytest.param(voice(5.0, 6.0), id="one second"),
    ],
)
def test_the_clocks_place_stays_where_the_sound_cannot_tell(
    room: VideoRoom, tmp_path: Path, sound: FloatArray
) -> None:
    path = camera_file(tmp_path / "cam.mp4", sound)
    record(room, path.read_bytes(), at=5.0)
    land(room, voice(0.0, 20.0))
    [row] = syncs(room)
    assert row.method == "ledger" and row.usable
    assert picture_at(room, 5.5) - first_picture(path) == pytest.approx(0.5, abs=0.001)


def test_what_runs_past_a_pause_is_not_shown_and_the_next_one_still_lands(
    room: VideoRoom, tmp_path: Path
) -> None:
    # The page heard of the pause late, and its last fragment goes on for 1.8 s after it.
    late = camera_file(tmp_path / "late.mp4", voice(5.0, 13.8))
    record(room, late.read_bytes(), at=5.0)
    command(room, "Pause", 12_000)
    command(room, "Resume", 30_000)
    after = camera_file(tmp_path / "after.mp4", voice(14.0, 22.0))
    record(room, after.read_bytes(), at=12.0)
    command(room, "Stop", 45_000)
    ack(room, voice(0.0, 12.0))
    ack(room, voice(14.0, 24.0), 12.0, segment=1)
    land_recorded(room)

    project = project_of(room)
    [camera] = project.timeline.cameras
    shown = [project.source_by_id(media.source_id).video.duration_sec for media in camera.media]
    assert shown == pytest.approx([7.0, 8.0], abs=0.07)
    assert [row.method for row in syncs(room)] == ["audio", "audio"]


@pytest.mark.parametrize("fault", [KeyError("nobody expected this"), MemoryError()])
def test_an_error_while_listening_leaves_the_clocks_place(
    room: VideoRoom, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: BaseException
) -> None:
    def broken(*_args: Any, **_kw: Any) -> None:
        raise fault

    monkeypatch.setattr(video_landing_land, "hear_segment", broken)
    record(room, camera_file(tmp_path / "cam.mp4", voice(5.0, 13.0)).read_bytes(), at=5.0)
    land(room, voice(0.0, 20.0))
    assert [row.method for row in syncs(room)] == ["ledger"]


def test_a_cancelled_worker_lands_nothing_and_one_that_waited_listens_once(
    room: VideoRoom, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    record(room, camera_file(tmp_path / "cam.mp4", voice(5.0, 13.0)).read_bytes(), at=5.0)
    command(room, "Stop", 60_000)
    ack(room, voice(0.0, 20.0))
    RecordLandingService(ProjectWorkspace.open(room.ws.path)).land(align=lambda _p: None)
    calls: list[str] = []
    hear = video_landing_land.hear_segment
    locked = video_landing_land.room_land_lock

    def cancelled(*_args: Any, **_kw: Any) -> None:
        raise DownloadCancelled("The landing was cancelled.")

    monkeypatch.setattr(video_landing_land, "hear_segment", cancelled)
    run_worker(room, later_s=21)
    assert [row.state.value for row in rows(room)] == ["staged"]

    def counted(*args: Any, **kw: Any) -> CameraSyncMeasurement | None:
        calls.append("hear")
        return hear(*args, **kw)

    def busy_once(*args: Any) -> Any:
        calls.append("lock")
        if calls.count("lock") == 1:
            raise LandBusyError("busy")
        return locked(*args)

    monkeypatch.setattr(video_landing_land, "hear_segment", counted)
    monkeypatch.setattr(video_landing_land, "room_land_lock", busy_once)
    skip = [0]
    worker = VideoLandingWorker(
        lambda: room.ws.path,
        client_factory=lambda: None,
        clock=lambda: time.time_ns() + skip[0],
    )
    for _ in range(4):
        skip[0] += 60 * 10**9
        worker.process_once()
    assert calls == ["hear", "lock", "lock"]
    assert [row.method for row in syncs(room)] == ["audio"]


def browser_file(path: Path, sound: FloatArray, *, lead_in: int, how: str = "null") -> Path:
    """A file as Chromium makes it: Opus in pieces of 60 ms, whose header says how many samples a
    decoder has to leave out, and both tracks from zero. *how* changes the pieces."""
    argv = [FFmpegEngine().ffmpeg, "-v", "error", "-y"]
    argv += ["-i", str(_wav(path.with_suffix(".wav"), sound))]
    argv += ["-f", "lavfi", "-i", "color=navy:s=64x48:r=30", "-t", str(sound.size / RATE)]
    argv += ["-map", "0:a", "-map", "1:v", "-c:v", "mpeg4", "-c:a", "libopus", "-ar", "48000"]
    argv += ["-frame_duration", "60", "-bsf:a", how]
    argv += ["-movflags", "+empty_moov+default_base_moof", "-frag_duration", "2000000"]
    subprocess.run([*argv, "-f", "mp4", str(path)], check=True)
    data = bytearray(path.read_bytes())
    at = data.index(b"dOps") + 6
    data[at : at + 2] = lead_in.to_bytes(2, "big")
    path.write_bytes(data)
    return path


def hear(path: Path, lead: FloatArray, about: float) -> CameraSyncMeasurement:
    heard = video_segment_sound.hear_segment(
        path,
        _wav(path.with_name("lead.wav"), lead),
        lead_source_id="lead",
        offset_sec=about,
        first_pts_sec=0.0,
        length_sec=13.0,
    )
    assert heard is not None
    return heard


@pytest.mark.parametrize(
    ("lead_in", "how"),
    [
        pytest.param(312, "null", id="the encoder's own lead-in"),
        pytest.param(3840, "null", id="a longer one"),
        pytest.param(3840, "noise=drop='between(n,60,61)'", id="120 ms lost in the browser"),
        pytest.param(312, "setts=ts='TS+240*mod(N*7,3)-240*gt(N,0)'", id="uneven stamps"),
    ],
)
def test_the_picture_goes_by_the_times_in_a_browsers_file(
    tmp_path: Path, lead_in: int, how: str
) -> None:
    path = browser_file(tmp_path / "cam.mp4", voice(5, 18), lead_in=lead_in, how=how)
    heard = hear(path, VOICE, about=5.3)
    for at in (1.0, 6.0, 12.0):
        assert map_media_to_lead_sec(at, heard) - at == pytest.approx(5.0, abs=0.006)
    assert abs(heard.drift_ppm) < 5.0


def test_what_the_recording_lost_moves_the_picture_from_there(tmp_path: Path) -> None:
    path = browser_file(tmp_path / "cam.mp4", voice(5, 18), lead_in=3840)
    lost = np.concatenate([voice(0, 11), voice(11.012, 24)])
    heard = hear(path, lost, about=5.0)
    assert map_media_to_lead_sec(3.0, heard) == pytest.approx(8.0, abs=0.002)
    assert map_media_to_lead_sec(9.0, heard) == pytest.approx(13.988, abs=0.002)
    assert abs(heard.drift_ppm) < 5.0


@pytest.mark.parametrize(
    "later",
    [
        pytest.param(lambda at: 0.01 * np.floor(at / 28.0), id="ten losses of 10 ms"),
        pytest.param(lambda at: 0.06 * np.floor(at / 90.0), id="three of 60 ms"),
        pytest.param(lambda at: 200e-6 * at, id="stamps by a clock that runs fast"),
        pytest.param(lambda at: 0.05 * ((at > 60.0) & (at < 60.1)), id="late for a moment"),
    ],
)
def test_the_sound_is_laid_where_the_file_plays_it(later: Callable[[FloatArray], Any]) -> None:
    rate, length = 1000, 0.02
    decoded_at = np.arange(15_000) * length
    uneven = 0.004 * (np.arange(decoded_at.size) % 3 - 1)
    stamps = decoded_at + later(decoded_at) + uneven
    blocks = sound_blocks([SoundPiece(float(at), length) for at in stamps])
    # Each sample says when it is decoded, so that what is laid out tells how much later it plays.
    decoded = (np.arange(300 * rate) + 1.0) / rate
    laid = SyncSoundTimes(blocks, 300.0).lay(decoded, rate, 301.0)
    [heard_at] = np.nonzero(laid)
    is_later = (heard_at + 1.0) / rate - laid[heard_at]
    off = np.abs(is_later - later(laid[heard_at]))
    # Lips tell nothing of 45 ms, and where a file starts and ends its neighbours meet it.
    assert np.quantile(off, 0.95) < 0.006
    assert np.max(off[:rate]) < 0.006 and np.max(off[-rate:]) < 0.006


def in_pieces(path: Path, count: int) -> list[tuple[float, bytes]]:
    """*path* as the page cuts one recording into segments, with where each one starts."""
    data = path.read_bytes()
    fragments = whole_fragments(path)
    header = data[: fragments[0].offset]
    size = len(fragments) // count
    cuts = [fragments[k * size].offset for k in range(count)] + [fragments[-1].end]
    return [
        (fragments[k * size].start_sec - fragments[0].start_sec, header + data[a:b])
        for k, (a, b) in enumerate(itertools.pairwise(cuts))
    ]


@pytest.mark.parametrize("silent", [0, 1, 2])
def test_a_silent_segment_moves_with_the_others_of_its_recorder(
    room: VideoRoom, tmp_path: Path, silent: int
) -> None:
    sound = voice(4.0, 16.0).copy()
    sound[silent * 4 * RATE : (silent + 1) * 4 * RATE] = 0.0
    wav = voice(0.0, 20.0).copy()
    wav[4 * RATE : 16 * RATE] = sound
    path = picture_later(camera_file(tmp_path / "cam.mp4", sound), 0.08)
    pieces = in_pieces(path, 3)
    assert [at for at, _data in pieces] == pytest.approx([0.0, 4.0, 8.0])
    for at, data in pieces:
        record(room, data, at=4.08 - 0.18 + at)
    land(room, wav)

    assert [row.method for row in syncs(room)] == ["audio"] * 3
    for at in (5.0, 9.0, 13.0):
        assert picture_at(room, at) == pytest.approx(at - 4.0, abs=0.01)
    # No flash of an empty picture where one segment follows the other.
    project = project_of(room)
    [camera] = project.timeline.cameras
    clip = next(c for c in project.clips if (c.source_id or "").startswith(f"rec-{room.sid}"))
    spans = SessionTimeline(project).camera_spans(
        camera.id, clip.timeline_start + 4.1, clip.timeline_start + 15.9
    )
    assert all(isinstance(span, CameraSpan) for span in spans)


def test_whole_fragments_go_by_the_picture(tmp_path: Path) -> None:
    path = picture_later(camera_file(tmp_path / "cam.mp4", voice(0.0, 8.0)), 0.5)
    known = whole_fragments(path)
    assert known[0].start_sec == pytest.approx(0.5)
    assert known[-1].end_sec == pytest.approx(8.5, abs=0.04)
    assert [f.end_sec for f in known[:-1]] == pytest.approx([f.start_sec for f in known[1:]])

    # The second fragment, and then the last one too, hold only sound.
    data = bytearray(path.read_bytes())

    def drop_picture(fragment: int) -> None:
        at = data.index(b"tfhd", known[fragment].offset)
        at = data.index(b"tfhd", at + 4)
        assert data[at + 8 : at + 12] == (2).to_bytes(4, "big")
        data[at + 11] = 9
        path.write_bytes(data)

    drop_picture(1)
    assert [(f.offset, f.end) for f in whole_fragments(path)] == [
        (known[0].offset, known[0].end),
        (known[1].offset, known[2].end),
        *((f.offset, f.end) for f in known[3:]),
    ]
    drop_picture(-1)
    assert whole_fragments(path)[-1].end == known[-2].end


def test_the_sound_is_heard_before_the_land_lock_is_taken(
    room: VideoRoom, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    listened: list[float] = []
    hear = video_segment_sound.sync_from_sound

    def free(*args: Any, **kw: Any) -> CameraSyncMeasurement:
        with room_land_lock(project_of(room).workspace_path(), room.sid):
            listened.append(1.0)
        return hear(*args, **kw)

    monkeypatch.setattr(video_segment_sound, "sync_from_sound", free)
    data = camera_file(tmp_path / "cam.mp4", voice(5.0, 13.0)).read_bytes()
    record(room, data, at=5.0)
    land(room, voice(0.0, 20.0))
    assert listened == [1.0]


def part(name: str, start_sec: float, row: CameraSyncMeasurement | None = None) -> SegmentPart:
    return SegmentPart(
        name, "lead", 10.0 + start_sec, 300.0, start_sec, 10.0, row and sync_row(row, name)
    )


def moved(at: SegmentPart, shift: float) -> CameraSyncMeasurement:
    return at.moved(shift, shift, 9.0)


def test_segments_that_drift_apart_still_meet() -> None:
    first = part("a", 0.0)
    first = part("a", 0.0, moved(first, 0.100))
    second = part("b", 300.0)
    last = part("c", 600.0, moved(part("c", 600.0), 0.130))
    placed = line_up(second, moved(second, 0.115), [first, last])
    assert set(placed) == {"b"}
    now = part("b", 300.0, placed["b"])
    assert now.shift_at(300.0) == pytest.approx(0.100, abs=1e-6)
    assert now.shift_at(600.0) == pytest.approx(0.130, abs=1e-6)
    assert now.shift_at(450.0) == pytest.approx(0.115, abs=1e-6)


def test_segments_that_lost_sound_meet_and_only_their_ends_move() -> None:
    first = part("a", 0.0, moved(part("a", 0.0), 0.100))
    last = part("c", 600.0, moved(part("c", 600.0), 0.140))
    lost = replace(moved(part("b", 300.0), 0.120), steps=(SyncStep(450.0, 0.010),))
    now = part("b", 300.0, line_up(part("b", 300.0), lost, [first, last])["b"])
    assert now.shift_at(300.0) == pytest.approx(0.100, abs=1e-6)
    assert now.shift_at(302.0) == pytest.approx(0.120, abs=1e-6)
    assert now.shift_at(598.0) == pytest.approx(0.130, abs=1e-6)
    assert now.shift_at(599.9) == pytest.approx(0.140, abs=1e-6)


@pytest.mark.parametrize(
    ("second", "lead"),
    [
        pytest.param(0.30, "lead", id="more than drift explains"),
        pytest.param(0.12, "another", id="two recordings"),
    ],
)
def test_neighbours_that_drift_cannot_explain_keep_their_own_place(
    second: float, lead: str
) -> None:
    first = part("a", 0.0, moved(part("a", 0.0), 0.100))
    after = replace(part("b", 300.0), lead_source_id=lead)
    placed = line_up(after, moved(after, second), [first])
    now = part("b", 300.0, placed["b"])
    assert now.shift_at(300.0) == pytest.approx(second, abs=1e-6)
    assert now.shift_at(600.0) == pytest.approx(second, abs=1e-6)


def test_what_someone_placed_by_hand_and_other_recorders_stay() -> None:
    by_hand = CameraSyncMeasurement(
        "a", "lead", 10.5, method="manual", confidence=3.0, confirmed=True, status="synced"
    )
    clock = CameraSyncMeasurement("c", "lead", 10.0, method="ledger", confidence=10.0)
    other = SegmentPart("d", "lead", 950.0, 300.0, 0.0, 950.0, sync_row(clock, "d"))
    second = part("b", 300.0)
    others = [part("a", 0.0, by_hand), part("c", 600.0, clock), other]
    placed = line_up(second, moved(second, 0.2), others)
    assert set(placed) == {"b", "c"}
    assert placed["c"].offset_sec == pytest.approx(10.2)
    # Nothing heard anywhere: all stay on the clock.
    assert line_up(second, None, others) == {}

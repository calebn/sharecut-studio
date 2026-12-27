"""A camera file shows over every audio file of the person it was recorded beside (#6041).

The microphone begins a new file at other moments than the camera. As in
``test_record_video_missed_pause``, the takes are told in seconds on the wall.
"""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from tests.test_record_host_video import project_of, rows, run_worker
from tests.test_record_video_landing_worker import World, clip_of, frame_at, landed_world
from tests.test_record_video_landing_worker import world as world
from tests.test_record_video_missed_pause import (
    Piece,
    assert_in_step,
    land,
    record_cameras,
    recorded_clips,
    run_take,
    seen_and_heard,
)
from tests.test_record_video_missed_pause import room as room
from tests.test_record_video_sync_sound import (
    RATE,
    ack,
    camera_file,
    in_pieces,
    picture_later,
    record,
    voice,
)
from tests.video_guest_fixtures import VideoRoom

from podcast_mcp.edits.program_direct import direct_full
from podcast_mcp.engines.camera_frame import (
    CameraFrame,
    CameraSpan,
    camera_syncs,
    on_other_lead,
    row_lead_sec,
)
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe
from podcast_mcp.engines.video_segment_leads import LeadFile, rows_beside
from podcast_mcp.engines.video_segment_sound import SegmentPart, line_up
from podcast_mcp.engines.video_sync import CameraSyncMeasurement, map_media_to_lead_sec
from podcast_mcp.models import CameraMedia, CameraSync, EpisodeProject
from podcast_mcp.models.video import SyncStep
from podcast_mcp.project.invariants import project_invariant_violations
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import HistoryService
from podcast_mcp.services.media import (
    SocialClipRenderOptions,
    list_cameras,
    place_camera,
    render_project_social_clip,
    sync_cameras_from_sound,
)
from podcast_mcp.services.media._video_export_handoff import build_handoff_spec
from podcast_mcp.services.media.camera_sync import sync_row
from podcast_mcp.services.media.camera_timeline import camera_places, camera_timelines
from podcast_mcp.services.record import video_landing_land
from podcast_mcp.services.record.landing import RecordLandingService
from podcast_mcp.services.record.landing_rollback import capture_prior
from podcast_mcp.services.record.upload import cached_record_upload_store
from podcast_mcp.services.session_sync import sync_db_path
from podcast_mcp.util.workspace_admission import project_ref

TWO_CAMERAS: list[Piece] = [(0, 10, 0), (10, 20, 10)]
TWO_FILES: list[Piece] = [(0, 13, 0), (13, 20, 13)]


@pytest.fixture
def by_the_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(video_landing_land, "hear_segment", lambda *_a, **_kw: None)


def land_audio(room: VideoRoom, **how: Any) -> None:
    RecordLandingService(ProjectWorkspace.open(room.ws.path)).land(align=lambda _p: None, **how)


def hear(monkeypatch: pytest.MonkeyPatch, *shifts: float | None) -> None:
    """Let the sound put each file later than the clock by its one of *shifts*. None is silent."""
    left = list(shifts)

    def heard(*_paths: Path, lead_source_id: str, offset_sec: float, **_: Any) -> Any:
        shift = left.pop(0)
        if shift is None:
            return None
        return CameraSyncMeasurement(
            "", lead_source_id, offset_sec + shift, method="audio", confidence=9, status="synced"
        )

    monkeypatch.setattr(video_landing_land, "hear_segment", heard)


def seams(room: VideoRoom, project: EpisodeProject) -> list[float]:
    [camera] = project.timeline.cameras
    clips = recorded_clips(room, project)
    spans = SessionTimeline(project).camera_spans(
        camera.id, clips[0].timeline_start, clips[-1].timeline_end
    )
    return [span.seam_at for span in spans if isinstance(span, CameraSpan) and span.seam_at]


def step(room: VideoRoom, move: str) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        getattr(HistoryService(ProjectWorkspace.open(room.ws.path)), move)()


def leads(project: EpisodeProject) -> list[list[int]]:
    """For each camera file, the audio files it has a sync row for."""
    [camera] = project.timeline.cameras
    return [
        [int(row.lead_source_id.rsplit("-", 1)[1]) for row in media.sync] for media in camera.media
    ]


@pytest.mark.parametrize(
    ("pauses", "cameras", "microphone"),
    [
        pytest.param([], TWO_CAMERAS, TWO_FILES, id="the second camera file spans two"),
        pytest.param([], [(0, 20, 0)], [(0, 5, 0), (5, 12, 5), (12, 20, 12)], id="three"),
        pytest.param([], [(0, 16, 0)], [(0, 7, 0), (8.2, 16, 8.2)], id="another microphone"),
        pytest.param([(6, 9)], [(0, 16, 0)], [(0, 6, 0), (9, 16, 6)], id="a pause between them"),
    ],
)
@pytest.mark.usefixtures("by_the_clock")
def test_a_camera_shows_over_each_audio_file_it_was_recorded_beside(
    room: VideoRoom,
    tmp_path: Path,
    pauses: list[tuple[float, float]],
    cameras: list[Piece],
    microphone: list[Piece],
) -> None:
    record_cameras(room, tmp_path, cameras)
    run_take(room, pauses, max(end for _, end, _ in cameras))
    land(room, microphone)
    assert_in_step(seen_and_heard(room, [begin for begin, _, _ in cameras], microphone))


@pytest.mark.usefixtures("by_the_clock")
def test_the_studio_and_a_hand_off_have_the_camera_over_the_join(
    room: VideoRoom, tmp_path: Path
) -> None:
    record_cameras(room, tmp_path, TWO_CAMERAS)
    run_take(room, [], 20)
    land(room, TWO_FILES)
    project = project_of(room)
    clips = project.timeline.clips = recorded_clips(room, project)
    began, ended = clips[0].timeline_start, clips[-1].timeline_end

    [camera] = camera_timelines(project)
    spans = [(start, end) for start, end, *_ in camera.spans]
    assert (spans[0][0], spans[-1][1]) == pytest.approx((began, ended), abs=0.05)
    assert [end for _, end in spans[:-1]] == pytest.approx([start for start, _ in spans[1:]])
    for at in (5.0, 12.0, 15.0):
        place = camera_places(project, began + at)[camera.files[at >= 10]]
        assert (place.sec, place.away_sec) == pytest.approx((at % 10, 0.0), abs=0.005)

    handed = build_handoff_spec(project, room.ws.path.parent, None).video_clips
    assert sum(clip.duration_sec for clip in handed) == pytest.approx(ended - began, abs=0.1)


@pytest.mark.usefixtures("by_the_clock")
def test_the_picture_rolls_on_while_the_microphone_is_changed(
    room: VideoRoom, tmp_path: Path
) -> None:
    record_cameras(room, tmp_path, [(0, 16, 0)])
    run_take(room, [], 16)
    land(room, [(0, 7, 0), (8.2, 16, 8.2)])
    project = project_of(room)
    [camera] = project.timeline.cameras
    began = recorded_clips(room, project)[0].timeline_start
    spans = SessionTimeline(project).camera_spans(camera.id, began, began + 16)
    assert all(isinstance(span, CameraSpan) and span.seam_at is None for span in spans)
    for at in (6.9, 7.1, 7.6, 8.1, 8.3):
        frame = SessionTimeline(project).camera_frame_at(camera.id, began + at)
        assert isinstance(frame, CameraFrame) and frame.pts_sec == pytest.approx(at, abs=0.005)


@pytest.mark.usefixtures("by_the_clock")
def test_an_audio_file_that_lands_later_shows_the_camera_too(
    room: VideoRoom, tmp_path: Path
) -> None:
    record_cameras(room, tmp_path, [(0, 20, 0)])
    run_take(room, [], 20)
    land(room, TWO_FILES[:1])
    before = project_of(room).timeline.cameras
    assert leads(project_of(room)) == [[0]]

    begin, end, said = TWO_FILES[1]
    ack(room, voice(begin, end), said, segment=1)
    land_audio(room)
    after = project_of(room).timeline.cameras
    assert leads(project_of(room)) == [[0, 1]]
    assert_in_step(seen_and_heard(room, [0], TWO_FILES))

    # It is part of that landing, for Undo and Redo as well.
    step(room, "undo")
    assert project_of(room).timeline.cameras == before
    step(room, "redo")
    assert project_of(room).timeline.cameras == after


@pytest.mark.usefixtures("by_the_clock")
def test_undo_redo_and_a_second_landing_add_no_row_twice(room: VideoRoom, tmp_path: Path) -> None:
    record_cameras(room, tmp_path, TWO_CAMERAS)
    run_take(room, [], 20)
    land(room, TWO_FILES)
    placed = project_of(room).timeline.cameras
    assert [sorted(own) for own in leads(project_of(room))] == [[0], [0, 1]]
    step(room, "undo")
    assert project_of(room).timeline.cameras == []
    step(room, "redo")
    assert project_of(room).timeline.cameras == placed

    store = room.store()
    with store._lock:
        store._conn.execute("UPDATE record_video_segments SET state = 'staged'")
        store._conn.commit()
    run_worker(room, later_s=21)
    land_audio(room)
    assert [row.state.value for row in rows(room)] == ["landed", "landed"]
    assert project_of(room).timeline.cameras == placed


def test_the_sync_sound_moves_the_camera_over_both_audio_files(
    room: VideoRoom, tmp_path: Path
) -> None:
    late = 0.3
    microphone: list[Piece] = [(0, 11, 0), (11, 24, 11)]
    record_cameras(room, tmp_path, [(0, 9, late), (9, 24, 9 + late)])
    run_take(room, [], 24)
    land(room, microphone)
    [camera] = project_of(room).timeline.cameras
    assert [[row.method for row in media.sync] for media in camera.media] == [
        ["audio"],
        ["audio", "audio"],
    ]
    assert_in_step(seen_and_heard(room, [0, 9], microphone))


def test_a_silent_file_over_two_moves_with_the_next_of_its_recorder(
    room: VideoRoom, tmp_path: Path
) -> None:
    sound = voice(0, 24).copy()
    sound[: 12 * RATE] = 0.0
    late = 0.3
    path = picture_later(camera_file(tmp_path / "cam.mp4", sound), 0.08)
    for at, data in in_pieces(path, 2):
        record(room, data, at=late + 0.08 + at)
    run_take(room, [], 24)
    microphone: list[Piece] = [(0, 5, 0), (5, 24, 5)]
    # A second of it that the camera's file doesn't have.
    sound[RATE : 2 * RATE] = voice(1, 2)
    for index, (begin, end, said) in enumerate(microphone):
        ack(room, sound[round(begin * RATE) : round(end * RATE)], said, segment=index)
    land_audio(room)
    run_worker(room, later_s=21)
    assert sorted(leads(project_of(room))[0]) == [0, 1]
    assert_in_step(seen_and_heard(room, [0, 0], microphone))


@pytest.mark.usefixtures("by_the_clock")
def test_a_typed_offset_moves_the_camera_over_both_audio_files(
    room: VideoRoom, tmp_path: Path
) -> None:
    record_cameras(room, tmp_path, [(0, 20, 0)])
    run_take(room, [], 20)
    land(room, TWO_FILES)
    [camera] = project_of(room).timeline.cameras
    ws = ProjectWorkspace.open(room.ws.path)
    first = recorded_clips(room, ws.project)[0]
    # The camera follows the track's first recording, which is the take's here.
    ws.project.timeline.clips.sort(key=lambda clip: clip.source_id != first.source_id)
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.save()
    place_camera(ProjectWorkspace.open(room.ws.path), camera_id=camera.id, offset_sec=0.5)
    pairs = seen_and_heard(room, [0], TWO_FILES)
    assert [heard - seen for heard, seen in pairs if seen is not None] == pytest.approx(
        [0.5] * (len(pairs) - 1), abs=0.005
    )


@pytest.mark.usefixtures("by_the_clock")
def test_the_automatic_cut_stays_on_the_speaker_where_the_microphone_begins_a_file(
    room: VideoRoom, tmp_path: Path
) -> None:
    record_cameras(room, tmp_path, [(0, 20, 0)])
    run_take(room, [], 20)
    land(room, TWO_FILES)
    project = project_of(room)
    clips = recorded_clips(room, project)
    [speaker] = project.timeline.cameras
    [media] = speaker.media
    source = project.source_by_id(media.source_id)
    assert source is not None
    project.sources.append(source.model_copy(update={"id": "wide"}))
    wide = media.model_copy(update={"id": "wide", "source_id": "wide"}, deep=True)
    project.timeline.cameras.append(
        speaker.model_copy(update={"id": "wide", "wide": True, "media": [wide]})
    )
    project.timeline.clips = clips
    project.timeline.program.director.max_shot_sec = 60.0

    direct_full(project)
    assert [shot.cam for shot in project.timeline.program.shots] == [speaker.id]

    # A second cut out there is a jump, and another angle hides it.
    clips[1].source_start += 1.0
    direct_full(project)
    assert "wide" in [shot.cam for shot in project.timeline.program.shots]


@pytest.mark.usefixtures("by_the_clock")
def test_an_export_shows_the_camera_on_both_sides_of_the_join(
    room: VideoRoom, tmp_path: Path
) -> None:
    engine = FFmpegEngine()
    encoder = "libopenh264"
    probe = VideoEncoderProbe("openh264", encoder, "hw: none", (encoder,), (), "b" * 64)

    def run(argv: Sequence[str]) -> None:
        if encoder in argv:
            argv = [*argv[: argv.index(encoder)], "mpeg4", "-q:v", "2", argv[-1]]
        subprocess.run(argv, check=True, capture_output=True)

    # Each second of the camera is a gray of its own, 10 levels lighter than the one before.
    gray = "color=black:s=64x48:r=30,geq=lum='{}+10*floor(T)':cb=128:cr=128"
    for name, begin, end in (("a", 0, 6), ("b", 6, 14)):
        path = tmp_path / f"{name}.mp4"
        camera_file(
            path, voice(begin, end), codec="pcm_s16le", picture=gray.format(40 + 10 * begin)
        )
        record(room, path.read_bytes(), at=begin)
    run_take(room, [], 14)
    land(room, [(0, 8, 0), (8, 14, 8)])
    ws = ProjectWorkspace.open(room.ws.path)
    began = recorded_clips(room, ws.project)[0].timeline_start
    made = render_project_social_clip(
        ws,
        clip_id="around_the_join",
        start_sec=began + 5,
        end_sec=began + 10,
        options=SocialClipRenderOptions(burn_captions=False, write_sidecar=False),
        probe=probe,
        runner=run,
    )
    argv = [engine.ffmpeg, "-v", "error", "-i", str(ws.path.parent / made.video_relpath)]
    argv += ["-vf", "fps=2,crop=iw/8:ih/8,scale=1:1,format=gray", "-f", "rawvideo", "-"]
    shown = np.frombuffer(subprocess.run(argv, check=True, capture_output=True).stdout, np.uint8)
    seconds = [round((level * 219 / 255 + 16 - 40) / 10) for level in shown.astype(float)]
    assert seconds == [5, 5, 6, 6, 7, 7, 8, 8, 9, 9]


def test_replace_leaves_each_camera_file_where_its_sound_put_it(
    room: VideoRoom, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    late = 0.3
    hear(monkeypatch, -late, -late, None)
    path = camera_file(tmp_path / "cam.mp4", voice(0, 24), codec="pcm_s16le")
    *early, (last_at, last) = in_pieces(path, 3)
    for at, data in early:
        record(room, data, at=late + at)
    run_take(room, [], 24)
    microphone: list[Piece] = [(0, 10, 0), (2, 24, 2)]
    land(room, microphone[:1])
    ack(room, voice(2, 24), 2, segment=1)
    land_audio(room, conflict_mode="replace")
    assert leads(project_of(room)) == [[1], [1]]

    # A silent file still takes its place from the one before it, which follows another audio file.
    record(room, last, at=late + last_at)
    run_worker(room, later_s=4000)
    assert [row.state.value for row in rows(room)] == ["landed"] * 3
    assert_in_step(seen_and_heard(room, [0, 0, 0], microphone))
    [camera] = project_of(room).timeline.cameras
    assert [media.sync[0].id for media in camera.media] == [f"sync_{m.id}" for m in camera.media]


def test_a_small_shift_of_the_next_file_moves_all_rows_of_a_silent_one(
    room: VideoRoom, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hear(monkeypatch, None, 0.08)
    path = camera_file(tmp_path / "cam.mp4", voice(0, 24), codec="pcm_s16le")
    for at, data in in_pieces(path, 2):
        record(room, data, at=at)
    run_take(room, [], 24)
    land(room, [(0, 5, 0), (5, 24, 5)])
    [camera] = project_of(room).timeline.cameras
    starts = {row.lead_source_id[-1]: -row.offset_sec for row in camera.media[0].sync}
    assert starts == pytest.approx({"0": 0.08, "1": -4.92}, abs=0.005)


def roll_back(room: VideoRoom, segment: int) -> None:
    """Take back an audio file that landed as another came for it, as a later landing does."""
    ws = ProjectWorkspace.open(room.ws.path)
    clip = next(c for c in ws.project.clips if (c.source_id or "").endswith(f"-0-p_host-{segment}"))
    source = ws.project.source_by_id(clip.source_id)
    assert source is not None
    new = capture_prior(
        ws.project, track_id=clip.track_id, source_id="new", rel=source.path, room_tone=False
    )
    item = {"participant_id": "p_host", "take_index": 0, "segment_index": segment}
    stale = {**item, "prior": replace(new, source_id=source.id)}
    RecordLandingService(ws)._rollback_stale([stale])
    assert project_invariant_violations(project_of(room)) == []


@pytest.mark.usefixtures("by_the_clock")
def test_a_camera_is_back_once_the_recording_that_was_taken_back_lands_again(
    room: VideoRoom, tmp_path: Path
) -> None:
    record_cameras(room, tmp_path, TWO_CAMERAS)
    run_take(room, [], 24)
    microphone: list[Piece] = [(0, 13, 0), (13, 24, 13)]
    land(room, microphone)
    roll_back(room, 0)
    assert leads(project_of(room)) == [[], [1]]

    # The camera goes on landing while one of its files follows nothing.
    path = camera_file(tmp_path / "last.mp4", voice(20, 24), codec="pcm_s16le")
    record(room, path.read_bytes(), at=20)
    run_worker(room, later_s=4000)
    assert [row.state.value for row in rows(room)] == ["landed"] * 3

    project = project_of(room)
    store = cached_record_upload_store(sync_db_path(project), workspace_ref=project_ref(project))
    with store._lock:
        store._conn.execute(
            "UPDATE record_upload_files SET landed_ns = NULL WHERE segment_index = 0"
        )
        store._conn.commit()
    land_audio(room)
    assert_in_step(seen_and_heard(room, [0, 10, 20], microphone))
    [camera] = project_of(room).timeline.cameras
    assert all(media.landed_row_id in {row.id for row in media.sync} for media in camera.media)


@pytest.mark.usefixtures("by_the_clock")
def test_an_audio_file_that_comes_last_shows_the_camera_beside_it(
    room: VideoRoom, tmp_path: Path
) -> None:
    record_cameras(room, tmp_path, [(0, 16, 0)])
    run_take(room, [(4, 7)], 20)
    microphone: list[Piece] = [(0, 9, 0), (9, 12, 9), (12, 20, 12)]
    for index in (0, 2):
        begin, end, said = microphone[index]
        ack(room, voice(begin, end), said, segment=index)
    land_audio(room)
    run_worker(room, later_s=21)
    assert {row.state.value for row in rows(room)} == {"landed"}
    ack(room, voice(9, 12), 9, segment=1)
    land_audio(room)
    # Only now does anything say that the page's clock ran on through the pause (see the docs for
    # what is seen beside the third file).
    pairs = seen_and_heard(room, [0], microphone)
    assert_in_step([(heard, seen) for heard, seen in pairs if heard < 12])


def test_new_rows_come_from_the_earliest_and_move_none() -> None:
    clock = CameraSync(
        id="sync_c", lead_source_id="take", offset_sec=-3.0, method="ledger", confidence=10.0
    )
    media = CameraMedia(id="c", source_id="c")
    there = {"a0", "a1", "a2"}

    def at(**starts: float) -> list[CameraSync]:
        files = [LeadFile(name, start, 60.0) for name, start in starts.items()]
        return rows_beside(media, (0.0, 90.0), clock, files, there)

    media.sync = at(a0=0.0, a2=63.0)
    assert [(row.id, row.offset_sec) for row in media.sync] == [
        ("sync_c", -3.0),
        ("sync_c_1", 60.0),
    ]
    # Landing heard the sound against the later one.
    media.sync = [
        row.model_copy(update={"id": row_id})
        for row, row_id in zip(media.sync, ("sync_c_1", "sync_c"), strict=True)
    ]
    late = at(a0=0.0, a1=30.0, a2=60.0)
    assert late[:2] == media.sync
    assert (late[2].lead_source_id, late[2].offset_sec) == ("a1", 27.0)


def test_a_guests_camera_follows_the_guests_own_audio_files(world: World) -> None:
    landed_world(world, audio=((0, 0, 5.0),))
    key = world.row(0, 0, world.mp4(8.0), duration=8.0)
    world.drain(world.worker())
    row = world.get(key)
    assert row is not None and row.state.value == "landed"
    assert leads(world.project()) == [[0]]
    world.ack_audio(0, ((1, 5000, 3.0),))
    world.land_audio()
    assert leads(world.project()) == [[0, 1]]
    seen = frame_at(world, clip_of(world, 0, 1).timeline_start + 1.0)
    assert isinstance(seen, CameraFrame) and seen.pts_sec == pytest.approx(6.0, abs=0.05)


def cut_by_itself(room: VideoRoom) -> None:
    ws = ProjectWorkspace.open(room.ws.path)
    ws.project.timeline.program.director.enabled = True
    ws.project.timeline.clips.clear()
    with write_grant(WriteGrantKind.DISPATCHER):
        ws.save()


def shown(room: VideoRoom) -> list[tuple[float, float]]:
    """Where the show has the camera, joined."""
    project = project_of(room)
    began = min(clip.timeline_start for clip in recorded_clips(room, project))
    out: list[tuple[float, float]] = []
    for shot in project.timeline.program.shots:
        start, end = shot.start - began, shot.end - began
        out = (
            [*out[:-1], (out[-1][0], end)] if out and out[-1][1] == start else [*out, (start, end)]
        )
    return out


@pytest.mark.usefixtures("by_the_clock")
def test_the_automatic_cut_goes_with_audio_files_that_come_and_go(
    room: VideoRoom, tmp_path: Path
) -> None:
    cut_by_itself(room)
    record_cameras(room, tmp_path, [(0, 20, 0)])
    run_take(room, [], 20)
    land(room, TWO_FILES[:1])
    assert shown(room) == [pytest.approx((0, 13), abs=0.05)]
    ack(room, voice(13, 20), 13, segment=1)
    land_audio(room)
    assert shown(room) == [pytest.approx((0, 20), abs=0.05)]
    roll_back(room, 1)
    assert shown(room) == [pytest.approx((0, 13), abs=0.05)]


@pytest.mark.usefixtures("by_the_clock")
def test_the_automatic_cut_drops_a_camera_file_that_lost_its_recording(
    room: VideoRoom, tmp_path: Path
) -> None:
    cut_by_itself(room)
    record_cameras(room, tmp_path, [(0, 5, 0), (14, 20, 14)])
    run_take(room, [], 20)
    land(room, TWO_FILES)
    assert shown(room) == [pytest.approx(span, abs=0.05) for span in ((0, 5), (14, 20))]
    roll_back(room, 0)
    # The recording begins with the second audio file now, at 13 s.
    assert shown(room) == [pytest.approx((1, 7), abs=0.05)]


@pytest.mark.usefixtures("by_the_clock")
def test_the_automatic_cut_leaves_what_a_replaced_audio_file_showed(
    room: VideoRoom, tmp_path: Path
) -> None:
    cut_by_itself(room)
    record_cameras(room, tmp_path, [(0, 20, 0)])
    run_take(room, [], 20)
    land(room, [(0, 15, 0)])
    began = recorded_clips(room, project_of(room))[0].timeline_start
    ack(room, voice(12, 20), 12, segment=1)
    land_audio(room, conflict_mode="replace")
    [shot] = project_of(room).timeline.program.shots
    assert (shot.start - began, shot.end - began) == pytest.approx((12, 20), abs=0.05)


@pytest.mark.parametrize(("cut_out", "jumps"), [(0.03, False), (0.1, True)])
@pytest.mark.usefixtures("by_the_clock")
def test_a_jump_shorter_than_a_frame_is_no_cut(
    room: VideoRoom, tmp_path: Path, cut_out: float, jumps: bool
) -> None:
    record_cameras(room, tmp_path, [(0, 20, 0)])
    run_take(room, [], 20)
    land(room, TWO_FILES)
    project = project_of(room)
    recorded_clips(room, project)[1].source_start += cut_out
    assert bool(seams(room, project)) is jumps


@pytest.mark.usefixtures("by_the_clock")
def test_the_picture_rolls_on_where_camera_and_microphone_begin_a_file_together(
    room: VideoRoom, tmp_path: Path
) -> None:
    record_cameras(room, tmp_path, TWO_CAMERAS)
    run_take(room, [], 20)
    land(room, [(0, 10, 0), (10, 20, 10)])
    assert seams(room, project_of(room)) == []


def test_drift_between_two_audio_files_leaves_no_flash_of_no_picture(
    room: VideoRoom, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    hear(monkeypatch, 0.0, 0.02)
    path = camera_file(tmp_path / "cam.mp4", voice(0, 24), codec="pcm_s16le")
    for at, data in in_pieces(path, 2):
        record(room, data, at=at)
    run_take(room, [], 24)
    land(room, [(0, 13.5, 0), (13.5, 24, 13.5)])
    project = project_of(room)
    [camera] = project.timeline.cameras
    began = recorded_clips(room, project)[0].timeline_start
    spans = SessionTimeline(project).camera_spans(camera.id, began + 1, began + 23)
    assert [span for span in spans if not isinstance(span, CameraSpan)] == []


@pytest.mark.usefixtures("by_the_clock")
def test_the_start_that_is_shown_is_the_one_that_is_typed(room: VideoRoom, tmp_path: Path) -> None:
    cameras: list[Piece] = [(0, 9, 0), (9, 14, 9), (14, 24, 14)]
    microphone: list[Piece] = [(0, 12, 0), (12, 24, 12)]
    record_cameras(room, tmp_path, cameras)
    run_take(room, [], 24)
    land(room, microphone)
    assert leads(project_of(room))[2] == [1]  # not beside the track's first recording

    def told() -> list[tuple[str, float]]:
        [camera] = list_cameras(project_of(room), room.ws.path.parent)
        return [(file.media_id, file.starts_at_sec or 0.0) for file in camera.files]

    def moved(index: int, by: float) -> None:
        [camera] = project_of(room).timeline.cameras
        media_id, at = told()[index]
        ws = ProjectWorkspace.open(room.ws.path)
        place_camera(ws, camera_id=camera.id, media_id=media_id, offset_sec=at + by)

    assert [at for _, at in told()] == pytest.approx([0, 9, 2])
    # Each is in sync, so there is nothing to listen to.
    assert not any(sync_cameras_from_sound(room.ws.path).to_dict().values())
    rows_before = leads(project_of(room))
    begins = [begin for begin, _, _ in cameras]
    for index in range(3):
        moved(index, 0.0)
    assert [at for _, at in told()] == pytest.approx([0, 9, 2])
    assert_in_step(seen_and_heard(room, begins, microphone))
    for index in range(3):
        moved(index, 0.2)
    assert [at for _, at in told()] == pytest.approx([0.2, 9.2, 2.2])
    assert leads(project_of(room)) == rows_before
    pairs = seen_and_heard(room, begins, microphone)
    assert [heard - seen for heard, seen in pairs if seen is not None] == pytest.approx(
        [0.2] * len(pairs), abs=0.005
    )


@pytest.mark.usefixtures("by_the_clock")
def test_one_clip_on_another_track_is_not_another_camera(room: VideoRoom, tmp_path: Path) -> None:
    record_cameras(room, tmp_path, [(0, 10, 0), (14, 24, 14)])
    run_take(room, [], 24)
    land(room, [(0, 6, 0), (6, 12, 6), (12, 24, 12)])
    assert leads(project_of(room)) == [[0, 1], [2]]
    project = project_of(room)
    [camera] = project.timeline.cameras
    first, second, third = recorded_clips(room, project)
    project.timeline.clips = [first, second]
    project.tracks.append(project.tracks[0].model_copy(update={"id": "elsewhere"}))
    second.track_id = "elsewhere"
    assert list(camera_syncs(project, camera)) == [media.id for media in camera.media]
    # With all of the take there, the camera follows someone else now.
    first.track_id = "elsewhere"
    heard = project.source_by_id(third.source_id)
    assert heard is not None
    project.sources.append(heard.model_copy(update={"id": "new"}))
    project.timeline.clips.append(third.model_copy(update={"source_id": "new"}))
    assert camera_syncs(project, camera) == {}


def test_drift_leaves_no_flash_between_files_that_share_one_of_two_audio_files() -> None:
    before = CameraSyncMeasurement("c0", "a0", 0.2, method="audio", confidence=9, status="synced")
    after = CameraSyncMeasurement("c1", "a1", -99.76, method="audio", confidence=9, status="synced")
    left = SegmentPart("c0", "a0", 0.0, 300.0, 0.0, 0.0, row=sync_row(before, "sync_c0"))
    right = SegmentPart("c1", "a1", 300.0, 300.0, 300.0, -100.0)
    apart = line_up(right, after, [left])["c1"]
    assert apart.offset_sec == pytest.approx(-99.76)
    beside = SegmentPart("c1", "a1", 300.0, 300.0, 300.0, -100.0, None, frozenset({"a0"}))
    closed = line_up(beside, after, [left])["c1"]
    assert map_media_to_lead_sec(300.0, closed) == pytest.approx(200.2)


def test_the_row_for_another_recording_shows_the_same_picture() -> None:
    row = CameraSync(
        id="one",
        lead_source_id="a",
        offset_sec=0.4,
        drift_ppm=200.0,
        steps=[SyncStep(at_sec=10.0, delta_sec=-2.0), SyncStep(at_sec=50.0, delta_sec=0.5)],
        lip_offset_ms=30.0,
        method="audio",
        confidence=9.0,
    )
    for later in (-100.0, -30.0, 25.0):
        other = on_other_lead(row, "b", later, "two")
        assert row_lead_sec(other, 90.0) == pytest.approx(row_lead_sec(row, 90.0) + later)
        assert [step.at_sec > 0 for step in other.steps] == [True] * len(other.steps)

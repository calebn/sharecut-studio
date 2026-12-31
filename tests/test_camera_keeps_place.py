"""A camera keeps its place in the show when its recording is another file, or lands again, and
when the show goes back to an older version (#6033, #6041)."""

from __future__ import annotations

import random
import wave
from collections.abc import Callable, Iterator
from itertools import pairwise
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from tests.hold_support import hold, host_reply
from tests.pause_policy_public_helpers import RATE, write_wav
from tests.pause_policy_public_helpers import room as room_sound
from tests.test_atomic_media_import import _stage_http
from tests.test_record_host_video import project_of, run_worker
from tests.test_record_video_beside_audio import by_the_clock as by_the_clock
from tests.test_record_video_beside_audio import land_audio, roll_back
from tests.test_record_video_missed_pause import land, record_cameras, run_take
from tests.test_record_video_missed_pause import room as room
from tests.test_record_video_sync_sound import ack, voice
from tests.video_guest_fixtures import VideoRoom

from podcast_mcp.edits.camera_places import places_to_keep
from podcast_mcp.engines.camera_frame import CameraFrame
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.track_media import record_audio
from podcast_mcp.engines.video_identity import compute_quick_fp
from podcast_mcp.engines.video_segment_leads import LeadFile, rows_beside
from podcast_mcp.engines.video_sync import CameraSyncMeasurement, FloatArray
from podcast_mcp.gui.server import create_app
from podcast_mcp.ingest.consolidate import AlignmentResult, ConsolidateResult, SpeakerAlignment
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    CameraSync,
    Clip,
    EpisodeProject,
    MediaAsset,
    Shot,
    SourceRecording,
    Track,
    save_project,
)
from podcast_mcp.models.video import MediaStorage, VideoStreamInfo
from podcast_mcp.project.invariants import project_invariant_violations
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EpisodeService, HistoryService
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.services.document_sync.handlers.history import restore_history
from podcast_mcp.services.document_sync.host_submit import submit_host_command_result
from podcast_mcp.services.media import IngestService, copy_sound, list_cameras, place_camera
from podcast_mcp.services.media.camera_sync import SyncEvidence, sync_camera_to_track
from podcast_mcp.services.record.upload import cached_record_upload_store
from podcast_mcp.services.session_sync import sync_db_path
from podcast_mcp.util import process
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress.task import CancelledProgress
from podcast_mcp.util.project_state import project_or_render_lock_held, render_cancel_scope
from podcast_mcp.util.workspace_admission import project_ref

pytestmark = pytest.mark.agent_review_required

Edit = Callable[[EpisodeProject], None]
WAYS = ("sound", "timecode", "hand")


@pytest.fixture(autouse=True)
def writes() -> Iterator[None]:
    with write_grant(WriteGrantKind.DISPATCHER):
        yield


def edit(path: Path, change: Edit, label: str = "edit") -> None:
    ProjectWorkspace.open(path).mutate(f"before {label}", f"after {label}", change)


def add_camera(path: Path, camera_id: str, track_id: str, seconds: float) -> None:
    """An imported camera with one file, which isn't in sync yet."""
    video = VideoStreamInfo(
        codec="h264", width=64, height=48, fps_num=30, fps_den=1, duration_sec=seconds
    )
    source = SourceRecording(
        id=f"{camera_id}_video", path=f"/card/{camera_id}.mp4", duration_sec=seconds, video=video
    )
    media = CameraMedia(id=f"{camera_id}_file", source_id=source.id)

    def add(project: EpisodeProject) -> None:
        project.sources.append(source)
        project.timeline.cameras.append(
            Camera(id=camera_id, label=camera_id, follows_track_id=track_id, media=[media])
        )

    edit(path, add, f"add {camera_id}")


def put(path: Path, camera_id: str, media_id: str, way: str, begins: float) -> None:
    """Place a camera file so that it begins *begins* seconds into its recording."""
    if way == "hand":
        ws = ProjectWorkspace.open(path)
        place_camera(ws, camera_id=camera_id, media_id=media_id, offset_sec=begins)
        return
    method = "audio" if way == "sound" else "timecode"
    [lead] = {
        row.lead_source_id or ""
        for camera in list_cameras(ProjectWorkspace.open(path).project, path.parent)
        for row in camera.files
        if row.media_id == media_id
    } - {""} or {lead_of(ProjectWorkspace.open(path).project, camera_id)}
    measured = CameraSyncMeasurement(
        media_id, lead, begins, method=method, confidence=9, confirmed=True, status="synced"
    )
    evidence = SyncEvidence(**{"sound" if way == "sound" else "timecode": measured})
    sync_camera_to_track(
        ProjectWorkspace.open(path), camera_id=camera_id, media_id=media_id, evidence=evidence
    )


def lead_of(project: EpisodeProject, camera_id: str) -> str:
    camera = next(c for c in project.timeline.cameras if c.id == camera_id)
    return next(
        c.source_id for c in project.clips if c.track_id == camera.follows_track_id and c.source_id
    )


def go_back(path: Path, entry_id: str) -> None:
    ws = ProjectWorkspace.open(path)
    head = ws.project.history.head_id()
    restore_history(ws, {"target": {"entry_id": entry_id}, "expected_head_id": head})


def step(path: Path, move: str) -> None:
    getattr(HistoryService(ProjectWorkspace.open(path)), move)()


def head(path: Path) -> str:
    return ProjectWorkspace.open(path).project.history.head_id()


def media_of(path: Path, camera_id: str) -> CameraMedia:
    cameras = ProjectWorkspace.open(path).project.timeline.cameras
    return next(c for c in cameras if c.id == camera_id).media[0]


# --- An imported camera beside a track's own file -------------------------------------------


@pytest.fixture
def show(tmp_path: Path) -> Path:
    """A show of 12 s with a cut, and a camera that isn't in sync yet."""
    root = tmp_path / "ep"
    write_wav(root / "raw" / "host.wav", room_sound(12.0, seed=1))
    project = EpisodeProject.create("Ep", str(root))
    media = MediaAsset(path="raw/host.wav", duration_sec=12.0, sample_rate=RATE, channels=1)
    attached = compute_quick_fp(root / "raw" / "host.wav").digest
    project.sources = [
        SourceRecording(
            id="host_src",
            path="raw/host.wav",
            duration_sec=12.0,
            storage=MediaStorage(mode="copy", quick_fp=attached),
        )
    ]
    project.timeline.tracks = [Track(id="host", label="Host", speaker="Host", media=media)]
    project.timeline.clips = [
        Clip(
            id=f"c{start:.0f}",
            track_id="host",
            source_id="host_src",
            source_start=start,
            source_end=end,
            timeline_start=at,
        )
        for start, end, at in ((0.0, 5.0, 0.0), (7.0, 12.0, 5.0))
    ]
    path = save_project(project)
    add_camera(path, "wide", "host", 30.0)
    return path


def pictures(path: Path, camera_id: str = "wide") -> list[float | None]:
    project = ProjectWorkspace.open(path).project
    timeline = SessionTimeline(project)
    frames = (timeline.camera_frame_at(camera_id, at + 0.5) for at in range(10))
    return [round(f.pts_sec, 4) if isinstance(f, CameraFrame) else None for f in frames]


def file_of(tmp_path: Path, seconds: float, seed: int = 1) -> str:
    path = tmp_path / "outside" / f"host-{seconds}-{seed}.wav"
    write_wav(path, room_sound(seconds, seed=seed))
    return str(path)


def sound_of(path: Path) -> FloatArray:
    with wave.open(str(path)) as file:
        return np.frombuffer(file.readframes(file.getnframes()), dtype="<i2") / 32767.0


def convert(old: Path, new: Path, *how: str) -> None:
    process.run([FFmpegEngine().ffmpeg, "-v", "error", "-i", str(old), *how, str(new)], check=True)


def played(path: Path) -> list[tuple[float, float]]:
    """At each second of the show, the second of the camera's file beside that of the sound."""
    project = ProjectWorkspace.open(path).project
    out = []
    for clip in project.clips:
        for at in range(1, int(clip.source_end - clip.source_start)):
            frame = SessionTimeline(project).camera_frame_at("wide", clip.timeline_start + at)
            if isinstance(frame, CameraFrame):
                out.append((clip.source_start + at, round(frame.pts_sec, 3)))
    return out


def swap(path: Path, new: Path, how: str) -> list[str]:
    """Replace the host's audio in one of the ways there are. The cameras to sync again."""
    if how == "tool":
        now = EpisodeService(ProjectWorkspace.open(path)).set_track_media("host", str(new))
        return now.cameras_to_sync
    if how in ("file in the folder", "approved"):
        (path.parent / "raw" / new.name).write_bytes(new.read_bytes())
        payload: dict[str, object] = {"track_id": "host", "rel_path": f"raw/{new.name}"}
        if how == "approved":
            waiting = hold(DocumentSyncService.open(path), "SetTrackMedia", **payload)
            host_reply(DocumentSyncService.open(path), "ApproveEdits", ids=[waiting])
            [camera] = list_cameras(ProjectWorkspace.open(path).project, path.parent)
            return [] if camera.files[0].synced else ["wide"]
        return list(submit_host_command_result(path, "SetTrackMedia", payload)["cameras_to_sync"])
    client = TestClient(create_app(served_project=None))
    batch = "aa11bb22cc330001"
    staged = _stage_http(client, path, batch_id=batch, filename=new.name, data=new.read_bytes())
    item = {"stage_id": staged["stage_id"], "track_id": "host", "replace_existing": True}
    [track] = submit_host_command_result(
        path, "ImportMediaBatch", {"batch_id": batch, "items": [item]}
    )["tracks"]
    return list(track["cameras_to_sync"])


@pytest.mark.parametrize("how", ["tool", "file in the folder", "dropped", "approved"])
@pytest.mark.parametrize("cut", [0.3, -0.6])
def test_a_copy_that_begins_elsewhere_keeps_the_picture_with_the_sound(
    show: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cut: float, how: str
) -> None:
    put(show, "wide", "wide_file", "sound", -3.0)
    measure, held = copy_sound.copy_distance, []

    def off_the_lock(*args: Any) -> float | None:
        held.append(project_or_render_lock_held(ProjectWorkspace.open(show).project))
        return measure(*args)

    monkeypatch.setattr(copy_sound, "copy_distance", off_the_lock)
    sound = sound_of(show.parent / "raw" / "host.wav")
    frames = round(abs(cut) * RATE)
    copy = tmp_path / "outside" / "copy.wav"
    write_wav(copy, sound[frames:] if cut > 0 else np.concatenate([np.zeros(frames), sound]))
    assert (swap(show, copy, how), held) == ([], [False])
    now = played(show)
    assert len(now) >= 7
    assert [pts for _, pts in now] == pytest.approx([at + cut + 3.0 for at, _ in now], abs=0.002)
    assert project_invariant_violations(ProjectWorkspace.open(show).project) == []


def test_a_copy_by_an_encoder_is_heard_as_one(show: Path, tmp_path: Path) -> None:
    write_wav(show.parent / "raw" / "host.wav", 200 * room_sound(12.0, seed=1))
    edit(show, lambda project: record_audio(project, "raw/host.wav"))
    put(show, "wide", "wide_file", "sound", -3.0)
    copy = tmp_path / "host.mp3"
    convert(show.parent / "raw" / "host.wav", copy)
    assert swap(show, copy, "tool") == []
    assert [pts - at for at, pts in played(show)] == pytest.approx([3.0] * 8, abs=0.03)


@pytest.mark.parametrize("how", ["tool", "file in the folder", "dropped"])
def test_another_sound_of_the_same_length_is_no_copy(show: Path, tmp_path: Path, how: str) -> None:
    put(show, "wide", "wide_file", "sound", -3.0)
    before = pictures(show)
    assert swap(show, Path(file_of(tmp_path, 12.0, seed=99)), how) == ["wide"]
    assert pictures(show) == [None] * 10
    # The track still keeps its cut, as with any file of that length.
    assert len(ProjectWorkspace.open(show).project.clips) == 2
    step(show, "undo")
    assert pictures(show) == before


@pytest.mark.parametrize("stop", [CancelledProgress(), TimeoutError(), RuntimeError("damaged")])
def test_a_comparison_that_ends_early_leaves_the_camera_to_be_synced(
    show: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, stop: Exception
) -> None:
    put(show, "wide", "wide_file", "sound", -3.0)

    def ends(*_: Any) -> None:
        raise stop

    monkeypatch.setattr(copy_sound, "copy_distance", ends)
    copy = Path(file_of(tmp_path, 12.0))
    assert swap(show, copy, "tool") == ["wide"]
    assert ProjectWorkspace.open(show).project.track_by_id("host").media.path != "raw/host.wav"


def test_a_cancel_stops_the_comparison_and_not_the_new_audio(show: Path, tmp_path: Path) -> None:
    put(show, "wide", "wide_file", "sound", -3.0)
    with render_cancel_scope(lambda: True):
        assert swap(show, Path(file_of(tmp_path, 12.0)), "tool") == ["wide"]


@pytest.mark.parametrize("how", ["tool", "file in the folder", "dropped"])
@pytest.mark.parametrize("seconds", [11.2, 12.0, 20.0])
def test_a_recording_overwritten_in_place_leaves_the_camera_to_be_synced(
    show: Path, how: str, seconds: float
) -> None:
    put(show, "wide", "wide_file", "sound", -3.0)
    before = pictures(show)
    own = show.parent / "raw" / "host.wav"
    if seconds == 11.2:
        write_wav(own, sound_of(own)[round(0.8 * RATE) :])
    else:
        write_wav(own, room_sound(seconds, seed=99))
    assert swap(show, own, how) == ["wide"]
    [camera] = list_cameras(ProjectWorkspace.open(show).project, show.parent)
    assert not camera.files[0].synced
    step(show, "undo")
    assert pictures(show) == before


def take_on_another_track(path: Path, file: str, how: str) -> None:
    if how == "new track":
        EpisodeService(ProjectWorkspace.open(path)).add_track("other", file)
    else:
        edit(path, lambda project: project.tracks.append(Track(id="other", label="Other")))
        EpisodeService(ProjectWorkspace.open(path)).set_track_media("other", file)


@pytest.mark.parametrize("recorded", [True, False])
@pytest.mark.parametrize("how", ["new track", "empty track"])
def test_an_overwritten_recording_that_another_track_takes_leaves_the_camera_to_be_synced(
    show: Path, how: str, recorded: bool
) -> None:
    put(show, "wide", "wide_file", "sound", -3.0)
    if not recorded:
        edit(show, lambda project: setattr(project.sources[0], "storage", None))
    own = show.parent / "raw" / "host.wav"
    write_wav(own, room_sound(12.0, seed=99))
    take_on_another_track(show, str(own), how)
    assert media_of(show, "wide").sync == []
    assert swap(show, own, "tool") == []
    assert pictures(show) == [None] * 10


@pytest.mark.parametrize("how", ["new track", "empty track"])
def test_another_file_on_another_track_keeps_a_camera_whose_recording_has_no_record(
    show: Path, tmp_path: Path, how: str
) -> None:
    put(show, "wide", "wide_file", "sound", -3.0)
    edit(show, lambda project: setattr(project.sources[0], "storage", None))
    before = pictures(show)
    take_on_another_track(show, file_of(tmp_path, 12.0, seed=99), how)
    assert pictures(show) == before


def test_an_overwritten_recording_attached_after_a_copy_does_not_bring_back_the_old_place(
    show: Path, tmp_path: Path
) -> None:
    put(show, "wide", "wide_file", "sound", -3.0)
    own = show.parent / "raw" / "host.wav"
    write_wav(own, room_sound(12.0, seed=99))
    copy = tmp_path / "outside" / "new.wav"
    write_wav(copy, room_sound(12.0, seed=99))
    assert swap(show, copy, "tool") == ["wide"]
    swap(show, own, "tool")
    assert media_of(show, "wide").sync == []


@pytest.mark.parametrize("how", ["tool", "file in the folder"])
def test_the_same_file_attached_again_leaves_the_camera_where_it_is(show: Path, how: str) -> None:
    put(show, "wide", "wide_file", "sound", -3.0)
    before = pictures(show)
    assert swap(show, show.parent / "raw" / "host.wav", how) == []
    assert pictures(show) == before


def test_a_recording_with_nothing_recorded_of_it_is_not_taken_for_the_one_the_camera_had(
    show: Path,
) -> None:
    put(show, "wide", "wide_file", "sound", -3.0)
    edit(show, lambda project: setattr(project.sources[0], "storage", None))
    own = show.parent / "raw" / "host.wav"
    assert swap(show, own, "tool") == ["wide"]
    put(show, "wide", "wide_file", "hand", -3.0)
    assert swap(show, own, "tool") == []


def test_new_audio_is_recorded_so_that_a_change_to_it_is_told(show: Path, tmp_path: Path) -> None:
    first = Path(file_of(tmp_path, 20.0, seed=99))
    swap(show, first, "tool")
    own = show.parent / ProjectWorkspace.open(show).project.track_by_id("host").media.path
    put(show, "wide", "wide_file", "hand", -3.0)
    assert swap(show, own, "tool") == []
    write_wav(own, room_sound(20.0, seed=5))
    assert swap(show, own, "tool") == ["wide"]


def test_a_recording_that_is_gone_leaves_the_camera_to_be_synced(
    show: Path, tmp_path: Path
) -> None:
    put(show, "wide", "wide_file", "sound", -3.0)
    (show.parent / "raw" / "host.wav").unlink()
    assert swap(show, Path(file_of(tmp_path, 12.0)), "tool") == ["wide"]


@pytest.mark.parametrize("cameras", [False, True])
def test_audio_that_no_camera_follows_is_not_read_for_it(
    show: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cameras: bool
) -> None:
    if not cameras:
        edit(show, lambda project: setattr(project.timeline, "cameras", []))

    def reads(*_: Any) -> None:
        raise AssertionError("read")

    monkeypatch.setattr(copy_sound, "compute_quick_fp", reads)
    monkeypatch.setattr(copy_sound, "copy_distance", reads)
    assert swap(show, Path(file_of(tmp_path, 12.0)), "file in the folder") == []


def test_the_automatic_cut_goes_with_a_copy_that_begins_elsewhere(
    show: Path, tmp_path: Path
) -> None:
    edit(show, lambda project: setattr(project.timeline.program.director, "enabled", True))
    put(show, "wide", "wide_file", "sound", 1.0)
    [shot] = ProjectWorkspace.open(show).project.timeline.program.shots
    assert shot.start == pytest.approx(1.0, abs=0.05)
    copy = tmp_path / "outside" / "copy.wav"
    write_wav(copy, sound_of(show.parent / "raw" / "host.wav")[round(0.8 * RATE) :])
    assert swap(show, copy, "tool") == []
    [shot] = ProjectWorkspace.open(show).project.timeline.program.shots
    assert shot.start == pytest.approx(0.2, abs=0.05)


@pytest.mark.parametrize("way", WAYS)
def test_a_cleaned_copy_leaves_the_camera_where_it_is(show: Path, tmp_path: Path, way: str) -> None:
    put(show, "wide", "wide_file", way, -3.0)
    before = pictures(show)
    assert before[0] == 3.5 and None not in before
    now = EpisodeService(ProjectWorkspace.open(show)).set_track_media(
        "host", file_of(tmp_path, 12.3)
    )
    assert now.cameras_to_sync == []
    assert pictures(show) == before
    [camera] = list_cameras(ProjectWorkspace.open(show).project, show.parent)
    method = {"sound": "audio", "hand": "manual"}.get(way, way)
    assert (camera.files[0].synced, camera.files[0].sync_method) == (True, method)
    assert camera.files[0].starts_at_sec == pytest.approx(-3.0)
    step(show, "undo")
    assert pictures(show) == before
    step(show, "redo")
    assert pictures(show) == before
    # A second copy, and an offset typed against it.
    EpisodeService(ProjectWorkspace.open(show)).set_track_media("host", file_of(tmp_path, 12.1))
    assert pictures(show) == before
    put(show, "wide", "wide_file", "hand", -3.2)
    assert pictures(show) == pytest.approx([(at or 0) + 0.2 for at in before])
    assert project_invariant_violations(ProjectWorkspace.open(show).project) == []


def test_another_recording_leaves_the_camera_to_be_synced(show: Path, tmp_path: Path) -> None:
    put(show, "wide", "wide_file", "sound", -3.0)
    before = pictures(show)
    now = EpisodeService(ProjectWorkspace.open(show)).set_track_media(
        "host", file_of(tmp_path, 20.0)
    )
    assert now.cameras_to_sync == ["wide"]
    [camera] = list_cameras(ProjectWorkspace.open(show).project, show.parent)
    assert not camera.files[0].synced and camera.files[0].starts_at_sec is None
    assert pictures(show) == [None] * 10
    # It is told once: the camera isn't in sync with this one either.
    again = EpisodeService(ProjectWorkspace.open(show)).set_track_media(
        "host", file_of(tmp_path, 28.0)
    )
    assert again.cameras_to_sync == []
    step(show, "undo")
    step(show, "undo")
    assert pictures(show) == before


def test_the_automatic_cut_leaves_a_camera_that_lost_its_recording(
    show: Path, tmp_path: Path
) -> None:
    add_camera(show, "other", "host", 30.0)

    def cut_by_itself(project: EpisodeProject) -> None:
        project.timeline.program.director.enabled = True
        project.timeline.program.shots = [Shot(id="s1", cam="wide", start=0.0, end=10.0)]

    edit(show, cut_by_itself)
    put(show, "wide", "wide_file", "sound", -3.0)
    EpisodeService(ProjectWorkspace.open(show)).set_track_media("host", file_of(tmp_path, 20.0))
    assert [s.cam for s in ProjectWorkspace.open(show).project.timeline.program.shots] == []


@pytest.mark.parametrize("way", WAYS)
def test_an_older_version_keeps_the_place_that_a_camera_got_since(show: Path, way: str) -> None:
    then = head(show)
    put(show, "wide", "wide_file", way, -3.0)
    before = pictures(show)
    edit(show, lambda project: project.timeline.clips.pop())
    cut = pictures(show)
    preview = HistoryService(ProjectWorkspace.open(show)).preview(entry_id=then, snapshot_id=None)
    assert (preview.camera_places_kept, preview.already_here) == (1, False)

    go_back(show, then)
    assert pictures(show) == before
    here = HistoryService(ProjectWorkspace.open(show)).preview(entry_id=then, snapshot_id=None)
    reason = (
        "Nothing else changed since this point, and wide keeps its newer place. "
        "If that's off, sync it again or set its offset in Video, Cameras."
    )
    assert (here.already_here, here.already_here_reason) == (True, reason)
    with pytest.raises(CodedValueError) as refused:
        go_back(show, then)
    assert (str(refused.value), refused.value.code) == (reason, "history_already_here")
    step(show, "undo")
    assert pictures(show) == cut
    step(show, "redo")
    assert pictures(show) == before


def test_an_older_version_brings_back_its_own_better_place(show: Path) -> None:
    put(show, "wide", "wide_file", "sound", -3.0)
    then, before = head(show), pictures(show)
    put(show, "wide", "wide_file", "hand", -6.0)
    go_back(show, then)
    assert pictures(show) == before


def test_an_older_version_with_another_camera_file_takes_no_place(show: Path) -> None:
    then = head(show)

    def another_file(project: EpisodeProject) -> None:
        source = project.source_by_id("wide_video")
        assert source is not None
        source.path = "/card/another.mp4"

    edit(show, another_file)
    put(show, "wide", "wide_file", "sound", -3.0)
    go_back(show, then)
    assert media_of(show, "wide").sync == []


def test_an_older_version_follows_another_track_as_it_did(show: Path) -> None:
    def another_track(project: EpisodeProject) -> None:
        project.tracks.append(Track(id="guest", label="Guest"))
        project.timeline.cameras[0].follows_track_id = "guest"

    edit(show, another_track)
    then = head(show)
    edit(show, lambda p: setattr(p.timeline.cameras[0], "follows_track_id", "host"))
    put(show, "wide", "wide_file", "sound", -3.0)
    go_back(show, then)
    assert media_of(show, "wide").sync == []


def test_what_sound_and_people_say_goes_with_the_recording_when_the_first_one_is_late() -> None:
    """A place typed against a recording that was taken back holds for the one that lands first."""
    typed = CameraSync(
        id="sync_c_1", lead_source_id="a0", offset_sec=-2.5, method="manual", confidence=0.0
    )
    clock = typed.model_copy(
        update={"id": "sync_c", "lead_source_id": "take", "offset_sec": -3.0, "method": "ledger"}
    )
    clock = clock.model_copy(update={"confidence": 10.0})
    media = CameraMedia(id="c", source_id="c", kind="segment", left_sync=[typed])
    files = [LeadFile("a0", 0.0, 60.0), LeadFile("a1", 60.0, 60.0)]
    [row] = rows_beside(media, (0.0, 90.0), clock, files, {"a1"})
    assert (row.id, row.method, row.offset_sec) == ("sync_c", "manual", 57.5)

    # Without a word on where that one began, the clock's place serves until it is back.
    [late] = rows_beside(media, (0.0, 90.0), clock, files[1:], {"a1"})
    assert (late.method, late.offset_sec) == ("ledger", 57.0)
    media.sync = [late]
    both = rows_beside(media, (0.0, 90.0), clock, files, {"a0", "a1"})
    assert [(r.lead_source_id, r.method, r.offset_sec) for r in both] == [
        ("a0", "manual", -2.5),
        ("a1", "manual", 57.5),
    ]


def test_the_automatic_cut_of_an_older_version_uses_the_kept_place(show: Path) -> None:
    def cut_by_itself(project: EpisodeProject) -> None:
        project.timeline.program.director.enabled = True

    edit(show, cut_by_itself)
    then = head(show)
    put(show, "wide", "wide_file", "sound", -3.0)
    edit(show, lambda project: project.timeline.program.shots.clear())
    go_back(show, then)
    [shot] = ProjectWorkspace.open(show).project.timeline.program.shots
    assert (shot.cam, shot.start, shot.end) == ("wide", 0.0, pytest.approx(10.0, abs=0.1))
    # The same cut made again is no change.
    here = HistoryService(ProjectWorkspace.open(show)).preview(entry_id=then, snapshot_id=None)
    assert (here.already_here, here.camera_places_kept) == (True, 1)


@pytest.mark.parametrize("seed", range(6))
def test_a_place_stays_through_copies_cuts_and_older_versions(
    show: Path, tmp_path: Path, seed: int
) -> None:
    rng = random.Random(seed)
    versions = [head(show)]
    put(show, "wide", "wide_file", rng.choice(WAYS), -float(rng.randint(1, 15)))
    first = pictures(show)[0] or 0.0
    for _ in range(4):
        move = rng.choice(("copy", "cut", "go back"))
        if move == "copy":
            length = 12.0 + rng.choice((-0.5, 0.0, 0.4))
            EpisodeService(ProjectWorkspace.open(show)).set_track_media(
                "host", file_of(tmp_path, length)
            )
        elif move == "cut":
            edit(show, lambda project: setattr(project.clips[-1], "timeline_start", 5.0))
            edit(show, lambda project: setattr(project.clips[-1], "source_start", 7.5))
        else:
            try:
                go_back(show, rng.choice(versions))
            except CodedValueError:
                continue
        versions.append(head(show))
        now = pictures(show)
        assert now[:5] == [first + at for at in range(5)], move
        assert now[6] in (first + 8.0, first + 8.5), move
        step(show, "undo")
        assert pictures(show)[0] == first
        step(show, "redo")
        assert pictures(show) == now


# --- Cameras of a record room ---------------------------------------------------------------


def lands_again(room: VideoRoom, segment: int) -> None:
    project = project_of(room)
    store = cached_record_upload_store(sync_db_path(project), workspace_ref=project_ref(project))
    with store._lock:
        store._conn.execute(
            "UPDATE record_upload_files SET landed_ns = NULL WHERE segment_index = ?", (segment,)
        )
        store._conn.commit()
    land_audio(room)


Seen = dict[tuple[str, float], float]


def heard_seconds(room: VideoRoom, begins: dict[int, float]) -> dict[float, float]:
    """The half seconds of the take that are heard, with where on the timeline. *begins* is when
    each audio file does, by its number."""
    out: dict[float, float] = {}
    for clip in project_of(room).clips:
        if not (clip.source_id or "").startswith(f"rec-{room.sid}"):
            continue
        began = begins[int((clip.source_id or "").rsplit("-", 1)[1])] + clip.source_start
        for half in range(1, int(2 * (clip.source_end - clip.source_start))):
            out[began + half / 2] = clip.timeline_start + half / 2
    return out


def seen_by_second(room: VideoRoom, begins: dict[int, float]) -> Seen:
    """What each camera shows at each of those."""
    project = project_of(room)
    timeline, out = SessionTimeline(project), {}
    for second, at in heard_seconds(room, begins).items():
        for camera in project.timeline.cameras:
            frame = timeline.camera_frame_at(camera.id, at)
            if isinstance(frame, CameraFrame):
                out[camera.id, second] = round(frame.pts_sec, 3)
    return out


def assert_same_picture(now: Seen, before: Seen, cameras: int, seconds: float) -> None:
    assert now == {at: pytest.approx(pts, abs=0.002) for at, pts in before.items() if at in now}
    assert len({camera for camera, _ in now}) == cameras
    assert len(now) >= cameras * (2 * seconds - 4)


def two_cameras(room: VideoRoom, tmp_path: Path, way: str) -> str:
    """The room's camera and an imported one, both placed in one of the ways beside 16 s."""
    record_cameras(room, tmp_path, [(0, 16, 0)])
    run_take(room, [], 16)
    land(room, [(0, 16, 0)])
    path = room.ws.path
    [own] = project_of(room).timeline.cameras
    then = head(path)
    add_camera(path, "wide", own.follows_track_id, 40.0)
    put(path, "wide", "wide_file", way, -5.0)
    put(path, own.id, own.media[0].id, way, 0.4)
    return then


@pytest.mark.parametrize("way", WAYS)
@pytest.mark.usefixtures("by_the_clock")
def test_a_place_waits_for_a_recording_that_was_taken_back(
    room: VideoRoom, tmp_path: Path, way: str
) -> None:
    two_cameras(room, tmp_path, way)
    before = seen_by_second(room, {0: 0.0})
    assert before["wide", 1.0] == 6.0
    roll_back(room, 0)
    cameras = project_of(room).timeline.cameras
    assert [media.sync for camera in cameras for media in camera.media] == [[], []]
    assert not any(
        file.synced for camera in list_cameras(project_of(room), tmp_path) for file in camera.files
    )
    lands_again(room, 0)
    assert_same_picture(seen_by_second(room, {0: 0.0}), before, 2, 16)
    assert [m.left_sync for c in project_of(room).timeline.cameras for m in c.media] == [[], []]
    assert project_invariant_violations(project_of(room)) == []


def plays_another_file(room: VideoRoom) -> None:
    """Let the person's track play a backup, long after the take."""
    [track_id] = {
        c.follows_track_id for c in project_of(room).timeline.cameras if c.id.startswith("cam_rec")
    }

    def add(project: EpisodeProject) -> None:
        if project.source_by_id("backup") is None:
            path = "raw/backup.wav"
            project.sources.append(SourceRecording(id="backup", path=path, duration_sec=16.0))
        project.timeline.clips.append(
            Clip(
                id="backup",
                track_id=track_id,
                source_id="backup",
                source_start=0.0,
                source_end=16.0,
                timeline_start=1000.0,
            )
        )

    edit(room.ws.path, add)


@pytest.mark.usefixtures("by_the_clock")
def test_an_offset_typed_against_another_file_leaves_the_held_place(
    room: VideoRoom, tmp_path: Path
) -> None:
    two_cameras(room, tmp_path, "sound")
    before = seen_by_second(room, {0: 0.0})
    roll_back(room, 0)
    plays_another_file(room)
    path = room.ws.path
    for camera in project_of(room).timeline.cameras:
        for begins in (-8.0, -8.5):
            put(path, camera.id, camera.media[0].id, "hand", begins)
    lands_again(room, 0)
    assert_same_picture(seen_by_second(room, {0: 0.0}), before, 2, 16)
    rows = [row for c in project_of(room).timeline.cameras for row in c.media[0].sync]
    assert {(row.lead_source_id, row.offset_sec) for row in rows if row.method == "manual"} == {
        ("backup", 8.5)
    }
    assert len({row.id for row in rows}) == len(rows) == 4


def test_a_place_of_its_own_never_takes_the_id_of_a_held_one() -> None:
    held = CameraSync(
        id="c_sync+1", lead_source_id="a0", offset_sec=1.0, method="manual", confidence=0.0
    )
    media = CameraMedia(id="c", source_id="c", left_sync=[held])
    assert media.new_row_id("c_sync") == "c_sync_1"
    # Nor does one made from another place, for a file that lands while that one is held.
    placed = held.model_copy(update={"id": "c_sync", "lead_source_id": "a1"})
    media.sync = [placed]
    files = [LeadFile(f"a{n}", 60.0 * n, 60.0) for n in range(3)]
    rows = rows_beside(media, (0.0, 90.0), None, files, {"a1", "a2"})
    assert [(row.lead_source_id, row.id) for row in rows] == [("a1", "c_sync"), ("a2", "c_sync+2")]


def test_a_kept_place_stays_apart_from_one_that_had_its_id(show: Path) -> None:
    """An older version has the camera beside a recording that left, whose id was given anew."""
    guest = CameraSync(
        id="wide_file_sync",
        lead_source_id="guest_src",
        offset_sec=1.0,
        method="manual",
        confidence=0,
    )
    host = guest.model_copy(update={"lead_source_id": "host_src", "offset_sec": 3.0})
    now = ProjectWorkspace.open(show).project
    then = now.model_copy(deep=True)
    then.sources.append(SourceRecording(id="guest_src", path="raw/guest.wav", duration_sec=12.0))
    then.timeline.cameras[0].media[0].sync = [guest]
    now.timeline.cameras[0].media[0].sync = [host]
    kept = places_to_keep(then, now.timeline.cameras, now.sources)["wide_file"]
    assert kept.sync == [guest, host.model_copy(update={"id": "wide_file_sync_1"})]


@pytest.mark.usefixtures("by_the_clock")
def test_an_older_version_takes_no_place_by_a_recording_that_begins_elsewhere(
    room: VideoRoom, tmp_path: Path
) -> None:
    record_cameras(room, tmp_path, [(0, 16, 0)])
    run_take(room, [], 16)
    land(room, [(0, 16, 0)])
    path, [own] = room.ws.path, project_of(room).timeline.cameras
    add_camera(path, "wide", own.follows_track_id, 40.0)
    then = head(path)
    roll_back(room, 0)
    project = project_of(room)
    store = cached_record_upload_store(sync_db_path(project), workspace_ref=project_ref(project))
    store.delete_segment(
        session_id=room.sid, take_index=0, participant_id="p_host", segment_index=0
    )
    ack(room, voice(2, 16), 2, segment=0)
    land_audio(room)
    put(path, "wide", "wide_file", "sound", -7.0)
    seen = seen_by_second(room, {0: 2.0})
    assert seen["wide", 5.0] == 10.0
    go_back(path, then)
    now = seen_by_second(room, {0: 0.0})
    assert not any(camera == "wide" for camera, _ in now) and now[own.id, 5.0] == 5.0
    assert media_of(path, "wide").sync == []


@pytest.mark.usefixtures("by_the_clock")
def test_an_imported_camera_goes_on_over_the_files_that_replace_its_recording(
    room: VideoRoom, tmp_path: Path
) -> None:
    two_cameras(room, tmp_path, "sound")
    begins = {0: 0.0, 1: 0.0, 2: 9.0}
    before = seen_by_second(room, begins)
    ack(room, voice(0, 9), 0, segment=1)
    ack(room, voice(9, 16), 9, segment=2)
    land_audio(room, conflict_mode="replace")
    assert {s.id[-1] for s in project_of(room).sources if s.id.startswith("rec-")} == {"1", "2"}
    assert_same_picture(seen_by_second(room, begins), before, 2, 15)

    # An offset typed against the first file moves the picture over the second too.
    put(room.ws.path, "wide", "wide_file", "hand", -5.25)
    now = seen_by_second(room, begins)
    assert (now["wide", 2.0], now["wide", 12.0]) == (7.25, 17.25)
    [first, second] = media_of(room.ws.path, "wide").sync
    assert {first.lead_source_id[-1], second.lead_source_id[-1]} == {"1", "2"}


@pytest.mark.parametrize("way", [None, *WAYS])
@pytest.mark.usefixtures("by_the_clock")
def test_a_cleaned_copy_of_a_recorded_track_leaves_its_cameras_where_they_are(
    room: VideoRoom, tmp_path: Path, way: str | None
) -> None:
    record_cameras(room, tmp_path, [(0, 9, 0), (9, 16, 9)])
    run_take(room, [], 16)
    land(room, [(0, 16, 0)])
    path = room.ws.path
    [camera] = project_of(room).timeline.cameras
    if way is not None:
        put(path, camera.id, camera.media[1].id, way, 9.3)

    def only_the_take(project: EpisodeProject) -> None:
        project.timeline.clips = [c for c in project.clips if c.source_id.startswith("rec-")]
        [clip] = project.timeline.clips
        track = project.track_by_id(clip.track_id)
        source = project.source_by_id(clip.source_id)
        track.media = MediaAsset(path=source.path, duration_sec=16.0)

    edit(path, only_the_take)

    def seen() -> list[tuple[str, float]]:
        project = project_of(room)
        [clip] = project.clips
        frames = (
            SessionTimeline(project).camera_frame_at(camera.id, clip.timeline_start + at + 0.5)
            for at in range(16)
        )
        return [(f.media_id, round(f.pts_sec, 3)) for f in frames if isinstance(f, CameraFrame)]

    before = seen()
    assert len(before) == 16
    source = project_of(room).source_by_id(project_of(room).clips[0].source_id)
    assert source is not None
    quieter = tmp_path / "quieter.wav"
    convert(path.parent / source.path, quieter, "-af", "volume=0.5")
    now = EpisodeService(ProjectWorkspace.open(path)).set_track_media(
        camera.follows_track_id, str(quieter)
    )
    assert (seen(), now.cameras_to_sync) == (before, [])
    now = EpisodeService(ProjectWorkspace.open(path)).set_track_media(
        camera.follows_track_id, file_of(tmp_path, 9.0)
    )
    # Another recording: nothing says that the camera is in sync with it.
    [row] = list_cameras(project_of(room), tmp_path)
    assert (seen(), len(now.cameras_to_sync)) == ([], 1)
    assert [file.synced for file in row.files] == [False, False]
    step(path, "undo")
    assert seen() == before


@pytest.mark.usefixtures("by_the_clock")
def test_a_discarded_take_leaves_no_place_behind(room: VideoRoom, tmp_path: Path) -> None:
    from podcast_mcp.services.record.landing_video import drop_take_media

    two_cameras(room, tmp_path, "hand")
    roll_back(room, 0)
    project = project_of(room)
    drop_take_media(project, room.sid, 0, f"rec-{room.sid}-0-")
    wide = next(c for c in project.timeline.cameras if c.id == "wide")
    assert (wide.media[0].sync, wide.media[0].left_sync) == ([], [])


@pytest.mark.parametrize("seed", range(4))
@pytest.mark.usefixtures("by_the_clock")
def test_cameras_stay_in_step_through_anything_that_happens_to_the_show(
    room: VideoRoom, tmp_path: Path, seed: int
) -> None:
    walk(room, tmp_path, random.Random(seed), 5)


def walk(room: VideoRoom, tmp_path: Path, rng: random.Random, moves: int) -> None:
    """A take in several files with cameras placed in several ways, and things that happen to it."""
    path, length = room.ws.path, 16
    joins = sorted(rng.sample(range(4, length - 3), rng.randint(0, 2)))
    edges = [0, *(j for i, j in enumerate(joins) if i == 0 or j - joins[i - 1] > 3), length]
    files = list(pairwise(edges))
    begins = {n: float(begin) for n, (begin, _) in enumerate(files)}
    half = rng.randint(5, 11)
    parts = [(0, length, 0)] if rng.random() < 0.5 else [(0, half, 0), (half, length, half)]
    record_cameras(room, tmp_path, parts)
    run_take(room, [], length)
    land(room, [(begin, end, begin) for begin, end in files])
    [own] = project_of(room).timeline.cameras
    versions = [head(path)]
    for name in ("wide", "side")[: rng.randint(1, 2)]:
        add_camera(path, name, own.follows_track_id, 40.0)
        versions.append(head(path))
        put(path, name, f"{name}_file", rng.choice(WAYS), -float(rng.randint(1, 20)))
    for media in own.media:
        if (way := rng.choice(("clock", *WAYS))) != "clock":
            [at] = [
                f.starts_at_sec
                for c in list_cameras(project_of(room), path.parent)
                for f in c.files
                if f.media_id == media.id
            ]
            put(path, own.id, media.id, way, (at or 0.0) + rng.choice((0.3, -0.2)))
    before = seen_by_second(room, begins)
    first_seen = set(before)
    # An imported camera beside several files is placed by the first of them.
    before |= {
        (name, second): pts
        for name in ("wide", "side")
        for (camera, at), first in list(before.items())
        if camera == name
        for second, pts in ((s / 2, first + s / 2 - at) for s in range(2 * length))
    }

    def check() -> None:
        now = seen_by_second(room, begins)
        assert now == {at: pytest.approx(before[at], abs=0.002) for at in now}
        heard = heard_seconds(room, begins)
        assert {(camera, at) for camera, at in first_seen if at in heard} <= set(now)
        assert project_invariant_violations(project_of(room)) == []

    for _ in range(moves):
        move = rng.choice(("roll back", "replace", "go back", "edit", "another file"))
        if move == "roll back":
            segment = rng.choice(sorted(landed(room)))
            roll_back(room, segment)
            check()
            lands_again(room, segment)
        elif move == "another file":
            away = sorted(landed(room))
            for segment in away:
                roll_back(room, segment)
            plays_another_file(room)
            for camera in project_of(room).timeline.cameras:
                for typed in (-8.0, -8.5):
                    put(path, camera.id, camera.media[0].id, "hand", typed)
            for segment in away:
                lands_again(room, segment)
            edit(path, lambda p: setattr(p.timeline, "clips", [*filter(from_a_room, p.clips)]))
        elif move == "replace":
            begin = begins[old := rng.choice(sorted(landed(room)))]
            source = next(s for s in project_of(room).sources if s.id.endswith(f"-p_host-{old}"))
            end = begin + (source.duration_sec or 0.0)
            new = max(begins) + 1
            cut = begin + (end - begin) / 2
            for n, (lo, hi) in enumerate(
                ((begin, cut), (cut, end)) if end - begin > 6 else ((begin, end),)
            ):
                ack(room, voice(lo, hi), lo, segment=new + n)
                begins[new + n] = lo
            land_audio(room, conflict_mode="replace")
            run_worker(room, later_s=21)
        elif move == "go back":
            try:
                go_back(path, rng.choice(versions[-1:]))
            except CodedValueError as exc:
                assert exc.code == "history_already_here"
                continue
        else:
            edit(path, lambda p: setattr(p.meta, "name", p.meta.name + "x"))
        check()
        cameras = project_of(room).timeline.cameras
        step(path, "undo")
        check()
        step(path, "redo")
        assert project_of(room).timeline.cameras == cameras


def from_a_room(clip: Clip) -> bool:
    return clip.source_id != "backup"


def landed(room: VideoRoom) -> set[int]:
    playing = {clip.source_id for clip in project_of(room).clips if clip.source_id}
    return {int(s.rsplit("-", 1)[1]) for s in playing if s.startswith(f"rec-{room.sid}")}


# --- Tracks made anew from a folder of recordings --------------------------------------------


def consolidate(path: Path, name: str, *, trimmed: bool = False) -> list[str]:
    """Make the track of Host from the file *name* in ``raw``, as ``ingest consolidate`` does."""
    wav = path.parent / "raw" / name
    made = AlignmentResult(reference=wav, source=wav, offset_sec=0.0, correlation_peak=1.0)
    result = ConsolidateResult(
        speaker_tracks={"Host": wav},
        alignments=[SpeakerAlignment(name="Host", reference=wav, sources=[made])],
        cross_speaker_offsets={},
        session_trimmed=trimmed,
    )
    return IngestService(ProjectWorkspace.open(path)).apply_consolidated_tracks(result).warnings


def test_tracks_made_anew_are_compared_by_their_sound(show: Path) -> None:
    raw = show.parent / "raw"
    assert consolidate(show, "host.wav") == []
    put(show, "wide", "wide_file", "sound", -3.0)
    sound = sound_of(raw / "host.wav")
    write_wav(raw / "host_2.wav", np.concatenate([np.zeros(2 * RATE), sound[: -2 * RATE]]))
    assert consolidate(show, "host_2.wav") == []
    now = played(show)
    assert len(now) >= 8 and [pts for _, pts in now] == pytest.approx([a + 1.0 for a, _ in now])
    write_wav(raw / "host_3.wav", room_sound(12.0, seed=77))
    told = ["wide is not in sync any more. Sync it in Video, Cameras."]
    assert consolidate(show, "host_3.wav") == told
    assert media_of(show, "wide").sync == []


def test_tracks_made_anew_leave_a_camera_with_the_recording_it_followed(show: Path) -> None:
    raw = show.parent / "raw"
    for name, seconds in (("host_2.wav", 12.0), ("longer.wav", 14.0)):
        write_wav(raw / name, room_sound(seconds, seed=1))
    assert consolidate(show, "host.wav") == []
    put(show, "wide", "wide_file", "sound", -3.0)
    before = pictures(show)
    assert before[0] == 3.5
    # The same recording, extracted to the same file and to another.
    for name in ("host.wav", "host_2.wav"):
        assert consolidate(show, name) == []
        assert pictures(show) == before
        project = ProjectWorkspace.open(show).project
        assert project_invariant_violations(project) == []
    # A longer one, and a part of it: nothing says where they begin.
    told = ["wide is not in sync any more. Sync it in Video, Cameras."]
    assert consolidate(show, "longer.wav") == told
    assert media_of(show, "wide").sync == []
    step(show, "undo")
    assert pictures(show) == before
    assert consolidate(show, "host_2.wav", trimmed=True) == told
    assert project_invariant_violations(ProjectWorkspace.open(show).project) == []


def test_tracks_made_anew_over_an_overwritten_file_leave_the_camera_to_be_synced(
    show: Path,
) -> None:
    assert consolidate(show, "host.wav") == []
    put(show, "wide", "wide_file", "sound", -3.0)
    write_wav(show.parent / "raw" / "host.wav", room_sound(12.0, seed=99))
    told = ["wide is not in sync any more. Sync it in Video, Cameras."]
    assert consolidate(show, "host.wav") == told
    assert media_of(show, "wide").sync == []

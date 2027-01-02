from __future__ import annotations

import hashlib
import json
import logging
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.fake_s3_server import FakeS3Server, put_url
from tests.test_record_landing import (
    _ack_pcm,
    _cmd,
    _consent_room,
    _isolate,
    _noise_pcm,
    _seed,
)
from tests.video_segment_fixtures import h264_mp4, make_mp4, shift_fragment_clock
from typer.testing import CliRunner

from podcast_mcp.cli.record import record_app
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.video_cache import ensure_cache_entry
from podcast_mcp.gui.routes import record_held_video
from podcast_mcp.gui.server import create_app
from podcast_mcp.mcp.tools.record import record_video_add_tool, record_video_delete_tool
from podcast_mcp.models import (
    Camera,
    Clip,
    MediaStorage,
    SourceRecording,
    record_artifacts_dir,
)
from podcast_mcp.models.actor import HostAgent, acting_as
from podcast_mcp.project.invariants import project_invariant_violations
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.document import EpisodeService, HistoryService, TimelineService
from podcast_mcp.services.document_sync import submit_system_mutation
from podcast_mcp.services.media import VideoProxyService, remove_camera
from podcast_mcp.services.record import (
    VideoLandingWorker,
    add_unused_video,
    delete_unused_video,
    video_landing_worker,
    video_unused_actions,
)
from podcast_mcp.services.record.landing import RecordLandingService
from podcast_mcp.services.record.landing_lock import room_land_lock
from podcast_mcp.services.record.removed_refusal import refuse_removed_audio
from podcast_mcp.services.record.service import apply_record_ws_message
from podcast_mcp.services.record.sessions import saved_session_snapshot
from podcast_mcp.services.record.sessions_video import SessionVideo, session_videos
from podcast_mcp.services.record.state import (
    REMOVED_SEND_MS,
    ConsentWindow,
    PauseEntry,
    TakeState,
    find_participant,
)
from podcast_mcp.services.record.upload import RecordUploadService
from podcast_mcp.services.record.upload_direct import (
    plan_video_multipart,
    video_segment_object_key,
    video_segment_relpath,
)
from podcast_mcp.services.record.video_guest_upload import guest_video_status
from podcast_mcp.services.record.video_landing_authority import outside_consent
from podcast_mcp.services.record.video_landing_cycle import VideoLandingCycle
from podcast_mcp.services.record.video_landing_lead import AudioSpan, choose_lead, pick_camera
from podcast_mcp.services.record.video_segment_probe import (
    ProbeToolMissingError,
    ProbeUnavailableError,
    probe_staged_video,
)
from podcast_mcp.services.record.video_segment_store import (
    VideoSegmentKey,
    VideoSegmentReason,
    VideoSegmentState,
    VideoSegmentStore,
    cached_video_segment_store,
)
from podcast_mcp.services.record.video_upload_caps import (
    TakeSpan,
    VideoQuotaExceededError,
    VideoStoreUnavailableError,
)
from podcast_mcp.services.record.video_upload_multipart import video_staging_path
from podcast_mcp.services.session_sync import sync_db_path
from podcast_mcp.util.coded_error import CodedPermissionError, CodedValueError
from podcast_mcp.util.file_locks import exclusive_file_lock
from podcast_mcp.util.object_store import (
    MultipartIncompleteError,
    MultipartPartSizeError,
    RangeReadError,
    part_checksum_b64,
    upload_part_headers,
)
from podcast_mcp.util.progress import RecordingProgress, bind_progress
from podcast_mcp.util.workspace_admission import project_ref

pytestmark = pytest.mark.agent_review_required

_S = VideoSegmentState
_R = VideoSegmentReason


class Clock:
    def __init__(self) -> None:
        self.now = time.time_ns()

    def __call__(self) -> int:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += int(seconds * 10**9)


class Slot:
    def __init__(self, client: Any, sid: str, pid: str, take: int, seg: int, payload: bytes):
        self.payload = payload
        self.sha = hashlib.sha256(payload).hexdigest()
        planned = plan_video_multipart(client, sid, pid, take, seg, len(payload), self.sha)
        self.object_key = planned.object_key
        self.upload_id = planned.upload_id
        self.checksum = planned.checksum
        self.part_bytes = planned.part_bytes
        self.target = planned.target if hasattr(planned, "target") else None

    def upload(self, client: Any) -> None:
        pieces = [
            self.payload[i : i + self.part_bytes]
            for i in range(0, len(self.payload), self.part_bytes)
        ]
        from podcast_mcp.services.record import presign_video_multipart_parts
        from podcast_mcp.services.record.video_upload_multipart import (
            VideoMultipartSegmentTarget,
        )

        for number, piece in enumerate(pieces, start=1):
            digest = part_checksum_b64(self.checksum, piece)
            target = VideoMultipartSegmentTarget(*self._ident, self.sha, len(self.payload))
            presigned = presign_video_multipart_parts(
                client,
                target=target,
                object_key=self.object_key,
                upload_id=self.upload_id,
                part_numbers=[number],
                part_digests_b64={number: digest},
                checksum=self.checksum,
            )
            headers = (
                upload_part_headers(checksum_sha256_b64=digest)
                if self.checksum == "sha256"
                else upload_part_headers(content_md5_b64=digest)
            )
            assert put_url(presigned.presigned_parts[0].url, piece, headers) == 200

    _ident: tuple[str, str, int, int] = ("", "", 0, 0)


class World:
    def __init__(self, ws: ProjectWorkspace, room: dict[str, Any], svc: Any, guest: str) -> None:
        self.ws = ws
        self.sid = room["session_id"]
        self.svc = svc
        self.guest = guest
        self.server: FakeS3Server | None = None
        self.client: Any = None
        self.clock = Clock()
        self.wall = 0
        self.mp4_cache: dict[tuple[float, bool, int, float, str], bytes] = {}
        self.tmp = Path(ws.project.workspace_dir).parent
        self.slots: dict[VideoSegmentKey, Slot] = {}

    @property
    def path(self) -> Path:
        return self.ws.path

    def project(self):
        return ProjectWorkspace.open(self.path).project

    def store(self) -> VideoSegmentStore:
        project = self.project()
        return cached_video_segment_store(sync_db_path(project), workspace_ref=project_ref(project))

    def start_take(self) -> None:
        self.svc.submit(_cmd("Start"), now_wall_ms=self.wall)

    def stop_take(self) -> None:
        self.svc.submit(_cmd("Stop"), now_wall_ms=self.wall + 20_000)
        self.wall += 30_000

    def ack_audio(self, index: int, audio) -> None:
        uploader = RecordUploadService(self.project())
        for seg, join_ms, seconds in audio:
            _ack_pcm(
                uploader,
                session_id=self.sid,
                take=index,
                pid=self.guest,
                segment=seg,
                join_offset_ms=join_ms,
                pcm=_noise_pcm(duration_s=seconds),
            )

    def take(self, index: int, *, audio=((0, 0, 4.0),), stop: bool = True) -> None:
        self.start_take()
        self.ack_audio(index, audio)
        if stop:
            self.stop_take()

    def consent(self, accepted: bool) -> None:
        self.seq = getattr(self, "seq", 100) + 1
        apply_record_ws_message(
            self.svc,
            {
                "type": "Record",
                "command_type": "Consent",
                "payload": {"accepted": accepted},
                "client_seq": self.seq,
            },
            client_id="rec-guest",
            role="guest",
            participant_id=self.guest,
            seq=self.seq,
            capabilities=["join", "monitor"],
            connection_id="c1",
        )

    def land_audio(self) -> None:
        RecordLandingService(ProjectWorkspace.open(self.path)).land(align=lambda _p: None)

    def mp4(
        self,
        seconds: float = 2.0,
        *,
        fragmented: bool = False,
        clock: int = 0,
        offset: float = 0.0,
        size: str = "320x240",
    ) -> bytes:
        key = (seconds, fragmented, clock, offset, size)
        if key not in self.mp4_cache:
            path = self.tmp / f"fx-{len(self.mp4_cache)}.mp4"
            if fragmented:
                h264_mp4(path, f"fragmented_{seconds:g}s.mp4")
            else:
                make_mp4(path, seconds=seconds, ts_offset=offset, size=size)
            if clock:
                shift_fragment_clock(path, clock)
            self.mp4_cache[key] = path.read_bytes()
        return self.mp4_cache[key]

    def row(
        self,
        take: int,
        seg: int,
        payload: bytes,
        *,
        start: float = 0.0,
        duration: float = 2.0,
        state: VideoSegmentState = _S.UPLOADED,
        upload: bool = True,
        age_s: float = 0.0,
        rung: str = "720p",
    ) -> VideoSegmentKey:
        assert self.client is not None
        slot = Slot(self.client, self.sid, self.guest, take, seg, payload)
        slot._ident = (self.sid, self.guest, take, seg)
        key = VideoSegmentKey(self.sid, take, self.guest, seg)
        self.slots[key] = slot
        store = self.store()
        held = store.get(key)
        store.reserve(
            key,
            aborted_upload_id=None if held is None else held.upload_id,
            sha256=slot.sha,
            declared_bytes=len(payload),
            object_key=slot.object_key,
            start_session_sec=start,
            duration_sec=duration,
            rung_id=rung,
            now_ns=self.clock() - int(age_s * 10**9),
            take_span=TakeSpan(86_400.0, live=False),
        )
        store.set_upload_id(key, slot.sha, slot.upload_id)
        if upload:
            slot.upload(self.client)
        order = [_S.COMPLETING, _S.UPLOADED]
        if state is not _S.OPEN:
            previous = _S.OPEN
            for target in order:
                store.transition(key, slot.sha, previous, target, now_ns=self.clock())
                previous = target
                if target is state:
                    break
        if state is _S.UPLOADED:
            from podcast_mcp.services.record.video_upload_multipart import (
                VideoMultipartSegmentTarget,
                complete_video_multipart,
            )

            complete_video_multipart(
                self.client,
                target=VideoMultipartSegmentTarget(
                    self.sid, self.guest, take, seg, slot.sha, len(payload)
                ),
                object_key=slot.object_key,
                upload_id=slot.upload_id,
            )
        return key

    def get(self, key: VideoSegmentKey):
        return self.store().get(key)

    def worker(self, **kw: Any) -> VideoLandingWorker:
        kw.setdefault("client_factory", lambda: self.client)
        return VideoLandingWorker(lambda: self.path, clock=self.clock, **kw)

    def drain(self, worker: VideoLandingWorker, limit: int = 30) -> int:
        count = 0
        while count < limit and worker.process_once():
            count += 1
        return count

    def cameras(self):
        return self.project().timeline.cameras

    def media(self) -> list[tuple[str, str]]:
        return [(cam.id, item.id) for cam in self.cameras() for item in cam.media]


@pytest.fixture
def world(minimal_project, sample_wav, tmp_workspace, monkeypatch):
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    _isolate()
    ws = _seed(minimal_project, sample_wav)
    room = ShareService(ws).create_record_room()
    svc, guest = _consent_room(ws, room)
    built = World(ws, room, svc, guest)
    with FakeS3Server("s3") as server:
        built.server = server
        built.client = server.client()
        yield built


def src(world: World, take: int, seg: int) -> str:
    return f"rec-{world.sid}-{take}-{world.guest}-{seg}"


def clip_of(world: World, take: int, seg: int) -> Clip:
    source = src(world, take, seg)
    return next(c for c in world.project().clips if c.source_id == source)


def frame_at(world: World, t: float) -> Any:
    from podcast_mcp.engines.session_timeline import SessionTimeline

    project = world.project()
    cam = project.timeline.cameras[0].id
    return SessionTimeline(project).camera_frame_at(cam, t)


def landed_world(world: World, *, audio=((0, 0, 4.0),), take: int = 0) -> World:
    world.take(take, audio=audio)
    world.land_audio()
    return world


def test_a_stopped_take_lands_video_on_the_speakers_track(world: World) -> None:
    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    world.drain(world.worker())
    row = world.get(key)
    assert row.state is _S.LANDED
    assert next(m[0] for m in world.media()).startswith("cam_rec_")
    project = world.project()
    assert project_invariant_violations(project) == []
    assert world.client.head_object(row.object_key) is None
    assert (Path(project.workspace_dir) / row.relpath).is_file()
    clip = clip_of(world, 0, 0)
    seen = frame_at(world, clip.timeline_start + 0.5)
    assert seen.lead_source_id == src(world, 0, 0)


def test_a_take_whose_quality_drops_mid_take_lands_and_plays_across_the_change(
    world: World,
) -> None:
    from podcast_mcp.services.media import audit_camera_segment_continuity

    landed_world(world, audio=((0, 0, 6.0),))
    high = world.row(0, 0, world.mp4(3.0, size="640x360"), duration=3.0, rung="4k30")
    low = world.row(0, 1, world.mp4(3.0, size="320x180"), start=3.0, duration=3.0, rung="1080p30")
    world.drain(world.worker())
    assert world.get(high).state is _S.LANDED
    assert world.get(low).state is _S.LANDED
    project = world.project()
    assert project_invariant_violations(project) == []
    (cam,) = project.timeline.cameras
    start = clip_of(world, 0, 0).timeline_start
    before = frame_at(world, start + 1.5)
    after = frame_at(world, start + 4.5)
    assert before.media_id != after.media_id
    assert before.how == after.how == "mapped"
    last_high, first_low = frame_at(world, start + 2.95), frame_at(world, start + 3.05)
    assert (last_high.media_id, last_high.how) == (before.media_id, "mapped")
    assert (first_low.media_id, first_low.how) == (after.media_id, "mapped")
    assert {before.media_id, after.media_id} == {m.id for m in cam.media}
    audit = audit_camera_segment_continuity(
        ProjectWorkspace.open(world.path), camera_id=cam.id, verify_disk=True
    )
    assert [(span.width, span.height) for span in audit.spans] == [(640, 360), (320, 180)]
    assert audit.rung_sequence == ("4k30", "1080p30")
    assert audit.rung_transition_count == 1
    assert not audit.has_gaps
    assert audit.missing_segment_indices == ()
    assert audit.total_playable_duration_sec == pytest.approx(6.0, abs=0.1)


def test_text_bytes_never_stage_and_leave_no_copy(world: World) -> None:
    landed_world(world)
    key = world.row(0, 0, b"not a video at all " * 200)
    object_key = world.get(key).object_key
    world.drain(world.worker())
    row = world.get(key)
    assert (row.state, row.reason) == (_S.FAILED, "not_video")
    assert row.relpath is None and row.acked_ns is None
    assert world.client.head_object(object_key) is None
    final = Path(world.project().workspace_dir) / video_segment_relpath(
        world.sid, world.guest, 0, 0, row.sha256
    )
    assert not final.exists()


def test_video_waits_for_its_audio_then_uses_the_right_source(world: World) -> None:
    landed_world(world)
    world.take(1)
    key = world.row(1, 0, world.mp4(2.0))
    worker = world.worker()
    world.drain(worker)
    row = world.get(key)
    assert (row.state, row.reason) == (_S.STAGED, "waiting_audio")
    world.land_audio()
    world.clock.advance(3600)
    world.drain(worker)
    assert world.get(key).state is _S.LANDED
    media = world.project().timeline.cameras[0].media[0]
    assert media.sync[0].lead_source_id == src(world, 1, 0)


def test_resumed_video_that_starts_before_the_next_audio_uses_that_audio(world: World) -> None:
    landed_world(world, audio=((0, 0, 4.0), (1, 10_000, 4.0)))
    key = world.row(0, 0, world.mp4(6.0), start=9.98, duration=6.0)
    world.drain(world.worker())
    assert world.get(key).state is _S.LANDED
    clip = clip_of(world, 0, 1)
    for offset in (0.01, 1.0, 3.5):
        seen = frame_at(world, clip.timeline_start + offset)
        assert seen.lead_source_id == src(world, 0, 1)


def test_join_offset_and_first_pts_place_the_picture(world: World) -> None:
    landed_world(world, audio=((0, 3_000, 5.0),))
    payload = world.mp4(2.0, offset=0.5)
    key = world.row(0, 0, payload, start=3.5, duration=2.0)
    world.drain(world.worker())
    assert world.get(key).state is _S.LANDED
    clip = clip_of(world, 0, 0)
    seen = frame_at(world, clip.timeline_start + 0.5)
    assert seen.pts_sec == pytest.approx(0.5, abs=0.07)


def test_choose_lead_table() -> None:
    a0 = AudioSpan(0, 0.0, 10.0, True)
    a1 = AudioSpan(1, 10.0, 10.0, True)
    assert choose_lead(start_sec=9.98, length_sec=20.0, spans=[a0, a1], owed=2).segment_index == 1
    assert choose_lead(start_sec=1.0, length_sec=4.0, spans=[a0, a1], owed=2).segment_index == 0
    tie = [AudioSpan(0, 0.0, 10.0, True), AudioSpan(1, 4.0, 10.0, True)]
    assert choose_lead(start_sec=4.0, length_sec=4.0, spans=tie, owed=2).segment_index == 1
    far = AudioSpan(0, 0.0, 2.0, True)
    assert choose_lead(start_sec=30.0, length_sec=4.0, spans=[far], owed=1).segment_index == 0
    near = [AudioSpan(0, 0.0, 2.0, True), AudioSpan(1, 20.0, 2.0, True)]
    assert choose_lead(start_sec=30.0, length_sec=4.0, spans=near, owed=2).segment_index == 1
    assert choose_lead(start_sec=-0.5, length_sec=2.0, spans=[a0], owed=1).segment_index == 0
    assert choose_lead(start_sec=1.0, length_sec=4.0, spans=[a0], owed=3) is not None
    assert choose_lead(start_sec=15.0, length_sec=4.0, spans=[a0], owed=3) is None
    assert (
        choose_lead(
            start_sec=15.0, length_sec=4.0, spans=[a0, AudioSpan(1, 10.0, None, False)], owed=2
        )
        is None
    )
    assert choose_lead(start_sec=0.0, length_sec=4.0, spans=[], owed=0) is None


def test_pick_camera_follows_the_right_track(world: World) -> None:
    landed_world(world)
    project = world.project()
    track = project.clips[-1].track_id
    take_id = f"{world.sid}/0/{world.guest}"
    assert pick_camera(project, track_id=track, take_id=take_id) == (f"cam_rec_{track}", False)

    def add(p) -> None:
        from podcast_mcp.models import Track

        p.timeline.tracks.append(Track(id="other", label="Other"))
        p.timeline.cameras.append(
            Camera(id=f"cam_rec_{track}", label="x", follows_track_id="other")
        )

    submit_system_mutation(ProjectWorkspace.open(world.path), "cam", add, client_id="t")
    assert pick_camera(world.project(), track_id=track, take_id=take_id) == (
        f"cam_rec_{track}_2",
        False,
    )


def test_a_camera_that_follows_another_track_is_left_alone(world: World) -> None:
    landed_world(world, audio=((0, 0, 8.0),))
    track = clip_of(world, 0, 0).track_id

    def add(p) -> None:
        p.timeline.cameras.append(
            Camera(id=f"cam_rec_{track}", label="x", follows_track_id="other")
        )
        from podcast_mcp.models import Track

        p.timeline.tracks.append(Track(id="other", label="Other"))

    submit_system_mutation(ProjectWorkspace.open(world.path), "cam", add, client_id="t")
    first = world.row(0, 0, world.mp4(2.0), start=0.0)
    second = world.row(0, 1, world.mp4(3.0), start=2.0, duration=3.0)
    world.drain(world.worker())
    assert world.get(first).state is _S.LANDED
    assert world.get(second).state is _S.LANDED
    cams = {c.id: c for c in world.cameras()}
    assert cams[f"cam_rec_{track}"].media == []
    assert cams[f"cam_rec_{track}_2"].follows_track_id == track
    assert len(cams[f"cam_rec_{track}_2"].media) == 2


@pytest.mark.parametrize("clock", [300, 950])
def test_fragments_on_a_late_clock_land_without_overlapping_neighbours(
    world: World, clock: int
) -> None:
    landed_world(world, audio=((0, 0, 14.0),))
    first = world.row(0, 0, world.mp4(6.0, fragmented=True, clock=clock), start=0.0, duration=6.0)
    second = world.row(
        0, 1, world.mp4(6.0, fragmented=True, clock=clock + 7), start=6.0, duration=6.0
    )
    world.drain(world.worker())
    assert world.get(first).state is _S.LANDED
    assert world.get(second).state is _S.LANDED
    media = world.project().timeline.cameras[0].media
    spans = sorted(
        (m.id, world.project().source_by_id(m.source_id).video.duration_sec) for m in media
    )
    assert all(length == pytest.approx(6.0, abs=0.1) for _id, length in spans)


class Counting:
    def __init__(self, client: Any) -> None:
        self.client = client
        self.calls: list[str] = []

    def __getattr__(self, name: str) -> Any:
        target = getattr(self.client, name)
        if not callable(target):
            return target

        def call(*args: Any, **kwargs: Any) -> Any:
            self.calls.append(name)
            return target(*args, **kwargs)

        return call


@pytest.mark.parametrize(
    "failure", [ProbeUnavailableError(), ProbeToolMissingError()], ids=["unreadable", "no_tool"]
)
def test_a_probe_that_cannot_run_keeps_both_copies_and_the_next_pass_needs_no_download(
    world: World, failure: Exception
) -> None:
    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    broken = {"on": True}

    def probe(path: Path, *, cancel: Callable[[], bool] | None = None) -> Any:
        if broken["on"]:
            raise failure
        return probe_staged_video(path, cancel=cancel)

    counting = Counting(world.client)
    world.client = counting
    worker = world.worker(probe=probe)
    world.drain(worker)
    row = world.get(key)
    expected = (
        "probe_unreadable" if isinstance(failure, ProbeUnavailableError) else "probe_tool_missing"
    )
    assert (row.state, row.reason) == (_S.UPLOADED, expected)
    final = Path(world.project().workspace_dir) / video_segment_relpath(
        world.sid, world.guest, 0, 0, row.sha256
    )
    assert final.is_file()
    assert Counting(world.client).client.client.head_object(row.object_key) is not None
    broken["on"] = False
    counting.calls.clear()
    world.clock.advance(3600)
    world.drain(worker)
    assert world.get(key).state is _S.LANDED
    assert "get_range" not in counting.calls and "head_object" not in counting.calls


def _measured(world: World, seconds: float) -> Callable[..., Any]:
    from dataclasses import replace

    def probe(path: Path, *, cancel: Callable[[], bool] | None = None) -> Any:
        return replace(probe_staged_video(path, cancel=cancel), duration_sec=seconds)

    return probe


def test_a_length_a_little_over_the_declared_one_uses_the_declared_length(world: World) -> None:
    landed_world(world, audio=((0, 0, 8.0),))
    first = world.row(0, 0, world.mp4(2.0), start=0.0, duration=2.0)
    second = world.row(0, 1, world.mp4(3.0), start=2.0, duration=3.0)
    world.drain(world.worker(probe=_measured(world, 2.03)))
    assert world.get(first).state is _S.LANDED
    assert world.get(second).state is _S.LANDED


def test_a_segment_whose_first_frame_comes_a_little_early_still_lands(world: World) -> None:
    landed_world(world, audio=((0, 0, 8.0),))
    # Chrome's fragments don't meet exactly, so the first runs 10 ms into the second.
    keys = [
        world.row(0, 0, world.mp4(2.0), start=0.0, duration=2.0),
        world.row(0, 1, world.mp4(3.0), start=1.99, duration=3.0),
        world.row(0, 2, world.mp4(1.0), start=4.99, duration=1.0),
    ]
    world.drain(world.worker())
    assert [world.get(key).state for key in keys] == [_S.LANDED] * 3
    project = world.project()
    [camera] = project.timeline.cameras
    lead = clip_of(world, 0, 0).timeline_start
    spans = SessionTimeline(project).camera_spans(camera, lead, lead + 5.9)
    assert [getattr(span, "media_id", None) for span in spans] == [m.id for m in camera.media]


def test_a_length_two_seconds_over_overlaps_the_next_segment(world: World) -> None:
    landed_world(world, audio=((0, 0, 8.0),))
    first = world.row(0, 0, world.mp4(2.0), start=0.0, duration=2.0)
    second = world.row(0, 1, world.mp4(3.0), start=2.0, duration=3.0)
    calls = {"n": 0}

    def probe(path: Path, *, cancel: Callable[[], bool] | None = None) -> Any:
        from dataclasses import replace

        calls["n"] += 1
        facts = probe_staged_video(path, cancel=cancel)
        return replace(facts, duration_sec=4.0) if calls["n"] == 1 else facts

    world.drain(world.worker(probe=probe))
    assert world.get(first).state is _S.LANDED
    row = world.get(second)
    assert (row.state, row.reason) == (_S.LAND_FAILED, "segment_overlap")


def test_an_old_open_row_with_every_part_stored_is_completed_and_landed(world: World) -> None:
    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0), state=_S.OPEN, age_s=4 * 86400)
    world.drain(world.worker())
    assert world.get(key).state is _S.LANDED


def test_an_old_open_row_with_a_part_missing_expires_and_is_purged(world: World) -> None:
    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0), state=_S.OPEN, upload=False, age_s=4 * 86400)
    object_key = world.get(key).object_key
    world.drain(world.worker())
    row = world.get(key)
    assert row.state is _S.EXPIRED and row.purge_owed is False
    assert world.client.list_multipart_uploads(object_key) == []


def test_an_open_row_whose_store_is_down_is_left_alone(world: World) -> None:
    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0), state=_S.OPEN, upload=False, age_s=4 * 86400)
    before = world.get(key)

    def down(*_a: Any, **_k: Any) -> Any:
        raise OSError("store down")

    world.client.list_parts = down
    world.drain(world.worker())
    assert world.get(key) == before


def test_a_young_open_row_with_parts_missing_is_left_open(world: World) -> None:
    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0), state=_S.OPEN, upload=False)
    world.drain(world.worker())
    assert world.get(key).state is _S.OPEN


def test_a_guest_removed_after_stop_lands_when_every_part_is_stored(world: World) -> None:
    landed_world(world)
    world.svc.submit(
        _cmd("RemoveParticipant", payload={"participant_id": world.guest}), now_wall_ms=world.wall
    )
    full = world.row(0, 0, world.mp4(2.0), state=_S.OPEN)
    world.drain(world.worker())
    assert world.get(full).state is _S.LANDED


def test_a_guest_removed_after_stop_is_refused_when_parts_are_missing(world: World) -> None:
    landed_world(world)
    world.svc.submit(
        _cmd("RemoveParticipant", payload={"participant_id": world.guest}), now_wall_ms=world.wall
    )
    key = world.row(0, 0, world.mp4(2.0), state=_S.OPEN, upload=False)
    world.drain(world.worker())
    row = world.get(key)
    assert (row.state, row.reason) == (_S.REFUSED, "person_removed")


_BEFORE_REMOVAL, _AFTER_REMOVAL = 120, 0


def _removed_after_stop(world: World, *, audio=((0, 0, 4.0),), declined: bool = False) -> None:
    """A take that stopped a minute ago and a removal after it, so their send is open."""
    world.wall = world.clock() // 1_000_000 - 90_000
    if declined:
        world.start_take()
        world.ack_audio(0, audio)
        world.consent(False)
        world.stop_take()
        world.land_audio()
    else:
        landed_world(world, audio=audio)
    world.svc.submit(
        _cmd("RemoveParticipant", payload={"participant_id": world.guest}), now_wall_ms=world.wall
    )


def test_a_removed_guests_unfinished_video_waits_and_lands_once_sent(world: World) -> None:
    _removed_after_stop(world)
    payload = world.mp4(2.0)
    key = world.row(0, 0, payload, state=_S.OPEN, upload=False)
    worker = world.worker()
    world.drain(worker)
    assert world.get(key).state is _S.OPEN
    world.slots[key].upload(world.client)
    world.clock.advance(3600)
    world.drain(worker)
    assert world.get(key).state is _S.LANDED


def test_a_removed_guests_unfinished_video_is_refused_a_day_after_removal(world: World) -> None:
    _removed_after_stop(world)
    key = world.row(0, 0, world.mp4(2.0), state=_S.OPEN, upload=False)
    worker = world.worker()
    world.drain(worker)
    assert world.get(key).state is _S.OPEN
    world.clock.advance(REMOVED_SEND_MS / 1000)
    world.drain(worker)
    row = world.get(key)
    assert (row.state, row.reason) == (_S.REFUSED, "person_removed")


def test_unfinished_video_of_a_take_with_no_limit_is_refused_at_once(world: World) -> None:
    _removed_after_stop(world, declined=True)
    key = world.row(
        0, 0, world.mp4(2.0), duration=0.001, state=_S.OPEN, upload=False, age_s=_BEFORE_REMOVAL
    )
    world.drain(world.worker())
    row = world.get(key)
    assert (row.state, row.reason) == (_S.REFUSED, "person_removed")


@pytest.mark.parametrize(("stored", "state"), [(True, _S.LANDED), (False, _S.REFUSED)])
def test_a_refused_guest_keeps_only_the_video_already_stored(
    world: World, stored: bool, state: VideoSegmentState
) -> None:
    _removed_after_stop(world)
    key = world.row(0, 0, world.mp4(2.0), state=_S.OPEN, upload=stored)

    refuse_removed_audio(world.project(), world.sid, world.guest)
    before = _video(world)
    world.drain(world.worker())

    assert (before["arriving_sec"], before["unfinished_sec"]) == (0.0, 2.0)
    assert world.get(key).state is state
    assert (_video(world)["saved_sec"] > 0) is stored


def _video(world: World) -> SessionVideo:
    video = session_videos(
        world.project(),
        world.sid,
        None,
        ended=False,
        tombstoned=set(),
        refused={world.guest},
    )
    return video.by_person[world.guest]


@pytest.mark.parametrize(
    ("start", "measured", "state"), [(18.5, 2.0, _S.LANDED), (19.0, 3.0, _S.REFUSED)]
)
def test_the_probed_length_bounds_a_removed_guests_video(
    world: World, start: float, measured: float, state: VideoSegmentState
) -> None:
    _removed_after_stop(world)
    key = world.row(0, 0, world.mp4(measured), start=start, duration=1.0)
    object_key = world.get(key).object_key
    world.drain(world.worker(probe=_measured(world, measured)))
    row = world.get(key)
    assert row.state is state
    if state is _S.REFUSED:
        assert row.reason == "consent_withdrawn"
        assert world.client.head_object(object_key) is None


def test_a_failing_part_listing_waits_for_a_removed_guest(world: World) -> None:
    landed_world(world)
    world.svc.submit(
        _cmd("RemoveParticipant", payload={"participant_id": world.guest}), now_wall_ms=world.wall
    )
    key = world.row(0, 0, world.mp4(2.0), state=_S.OPEN, upload=False)

    def down(*_a: Any, **_k: Any) -> Any:
        raise OSError("down")

    world.client.list_parts = down
    world.drain(world.worker())
    assert world.get(key).state is _S.OPEN


@pytest.mark.parametrize("sent", [_S.UPLOADED, _S.OPEN], ids=["uploaded", "parts_stored"])
@pytest.mark.parametrize(
    ("age_s", "state"), [(_BEFORE_REMOVAL, _S.LANDED), (_AFTER_REMOVAL, _S.REFUSED)]
)
def test_video_reserved_before_the_removal_may_pass_the_takes_limit(
    world: World, sent: VideoSegmentState, age_s: int, state: VideoSegmentState
) -> None:
    _removed_after_stop(world)
    key = world.row(0, 0, world.mp4(3.0), start=18.0, duration=3.0, state=sent, age_s=age_s)
    world.drain(world.worker())
    row = world.get(key)
    assert row.state is state
    if state is _S.REFUSED:
        assert row.reason == "consent_withdrawn"


@pytest.mark.parametrize(
    ("age_s", "state"), [(_BEFORE_REMOVAL, _S.LANDED), (_AFTER_REMOVAL, _S.REFUSED)]
)
def test_a_new_room_keeps_the_removal_limit_for_the_ended_session(
    world: World, age_s: int, state: VideoSegmentState
) -> None:
    _removed_after_stop(world)
    key = world.row(0, 0, world.mp4(3.0), start=19.0, duration=1.0, age_s=age_s)
    ShareService(world.ws).create_record_room()
    world.drain(world.worker())
    row = world.get(key)
    assert row.state is state
    if state is _S.REFUSED:
        assert row.reason == "consent_withdrawn"


def test_a_saved_session_summary_keeps_the_removal_time(world: World) -> None:
    _removed_after_stop(world)

    def saved_guest() -> Any:
        snap = saved_session_snapshot(world.project(), world.sid)
        assert snap is not None
        return find_participant(snap, world.guest)

    assert saved_guest().removed_wall_ms == world.wall

    path = world.project().workspace_path() / "artifacts" / "record_session_summaries.json"
    saved = json.loads(path.read_text())
    for person in saved[world.sid]["participants"]:
        person.pop("removed_wall_ms", None)
    path.write_text(json.dumps(saved))
    older = saved_guest()
    assert (older.removed, older.removed_wall_ms) == (True, None)


@pytest.mark.parametrize(
    ("age_s", "state"), [(_BEFORE_REMOVAL, _S.LANDED), (_AFTER_REMOVAL, _S.REFUSED)]
)
def test_video_from_before_a_decline_lands_after_a_removal_only_if_already_reserved(
    world: World, age_s: int, state: VideoSegmentState
) -> None:
    world.wall = world.clock() // 1_000_000 - 90_000
    world.start_take()
    world.ack_audio(0, ((0, 0, 4.0),))
    _consent_at(world, False, 4_000)
    world.stop_take()
    world.land_audio()
    world.svc.submit(
        _cmd("RemoveParticipant", payload={"participant_id": world.guest}), now_wall_ms=world.wall
    )
    key = world.row(0, 0, world.mp4(2.0), age_s=age_s)
    world.drain(world.worker())
    assert world.get(key).state is state


def test_a_removal_with_no_time_keeps_video_already_sent(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.record import video_landing_authority as authority

    _removed_after_stop(world)
    real = authority._roster

    def untimed(project: Any, session_id: str) -> Any:
        snap = real(project, session_id)
        assert snap is not None
        for person in snap.participants:
            person.removed_wall_ms = None
        return snap

    monkeypatch.setattr(authority, "_roster", untimed)
    key = world.row(0, 0, world.mp4(2.0))
    world.drain(world.worker())
    assert world.get(key).state is _S.LANDED


@pytest.mark.parametrize("start", ["open", "completing", "uploaded", "staged", "land_failed"])
def test_a_new_worker_resumes_a_row_left_in_each_state(world: World, start: str) -> None:
    if start in {"staged", "land_failed"}:
        world.take(0)
        key = world.row(0, 0, world.mp4(2.0))
        worker = world.worker()
        world.drain(worker)
        assert world.get(key).state is _S.STAGED
        if start == "land_failed":
            row = world.get(key)
            for _ in range(2):
                world.store().transition(
                    key, row.sha256, _S.STAGED, _S.LAND_FAILED, reason=_R.PROJECT_REFUSED
                )
                if _ == 0:
                    world.store().transition(key, row.sha256, _S.LAND_FAILED, _S.STAGED)
            assert world.get(key).state is _S.LAND_FAILED
        world.land_audio()
    else:
        landed_world(world)
        state = {"open": _S.OPEN, "completing": _S.COMPLETING, "uploaded": _S.UPLOADED}[start]
        key = world.row(0, 0, world.mp4(2.0), state=state)
    world.clock.advance(3600)
    world.drain(world.worker())
    assert world.get(key).state is _S.LANDED


def test_land_failed_returns_to_staged_only_at_start_and_only_under_three_tries(
    world: World,
) -> None:
    world.take(0)
    first = world.row(0, 0, world.mp4(2.0))
    second = world.row(0, 1, world.mp4(2.5), start=2.0)
    worker = world.worker()
    world.drain(worker)
    store = world.store()
    for key in (first, second):
        sha = world.get(key).sha256
        tries = 1 if key == first else 3
        for _ in range(tries):
            store.transition(key, sha, _S.STAGED, _S.LAND_FAILED, reason=_R.PROJECT_REFUSED)
            if _ < tries - 1:
                store.transition(key, sha, _S.LAND_FAILED, _S.STAGED)
    world.land_audio()
    world.drain(worker)
    assert world.get(first).state is _S.LAND_FAILED
    fresh = world.worker()
    world.drain(fresh)
    assert world.get(first).state is _S.LANDED
    assert world.get(second).state is _S.LAND_FAILED


class Forbidden:
    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"bucket call {name}")


def test_a_decline_as_the_take_starts_is_refused_and_purged(world: World) -> None:
    world.start_take()
    _consent_at(world, False, 0)
    world.ack_audio(0, ((0, 0, 4.0),))
    world.stop_take()
    key = world.row(0, 0, world.mp4(2.0))
    object_key = world.get(key).object_key
    world.drain(world.worker())
    row = world.get(key)
    assert (row.state, row.reason) == (_S.REFUSED, "consent_withdrawn")
    assert row.purge_owed is False
    assert world.client.head_object(object_key) is None


def _consent_at(world: World, accepted: bool, at_ms: int) -> None:
    world.svc.submit(
        _cmd("Consent", pid=world.guest, payload={"accepted": accepted}),
        now_wall_ms=world.wall + at_ms,
    )


def _declined_take(world: World) -> None:
    world.start_take()
    _consent_at(world, False, 4_000)
    _consent_at(world, True, 8_000)
    world.ack_audio(0, ((0, 0, 14.0),))
    world.stop_take()
    world.land_audio()


def _assert_refused_and_purged(world: World, key: VideoSegmentKey, *, landed: int = 0) -> None:
    row = world.get(key)
    assert (row.state, row.reason, row.purge_owed) == (_S.REFUSED, "consent_withdrawn", False)
    final = Path(world.project().workspace_dir) / video_segment_relpath(
        world.sid, world.guest, key.take_index, key.segment_index, row.sha256
    )
    assert not final.exists()
    assert world.client.head_object(row.object_key) is None
    assert len(world.media()) == landed


def test_video_before_a_decline_and_after_the_next_accept_lands(world: World) -> None:
    _declined_take(world)
    before = world.row(0, 0, world.mp4(2.0), start=2.0)
    after = world.row(0, 1, world.mp4(3.0), start=8.0, duration=3.0)
    world.drain(world.worker())
    assert world.get(before).state is _S.LANDED
    assert world.get(after).state is _S.LANDED


def _left_take(world: World, how: str) -> None:
    world.start_take()
    world.ack_audio(0, ((0, 0, 14.0),))
    if how == "decline":
        _consent_at(world, False, 4_000)
    else:
        world.svc.submit(
            _cmd("RemoveParticipant", payload={"participant_id": world.guest}),
            now_wall_ms=world.wall + 4_000,
        )
    world.stop_take()
    world.land_audio()


@pytest.mark.parametrize("how", ["decline", "remove"])
def test_a_guest_who_leaves_mid_take_keeps_the_video_from_before(world: World, how: str) -> None:
    _left_take(world, how)
    before = world.row(0, 0, world.mp4(2.0), start=1.0)
    straddles = world.row(0, 1, world.mp4(2.0), start=3.0)
    after = world.row(0, 2, world.mp4(2.0), start=6.0)
    past_the_take = world.row(0, 3, world.mp4(2.0), start=600.0)
    world.drain(world.worker())
    assert world.get(before).state is _S.LANDED
    for refused in (straddles, after, past_the_take):
        _assert_refused_and_purged(world, refused, landed=1)


def test_a_take_without_consent_windows_refuses_a_guest_still_declined_at_stop(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.record import video_landing_authority as authority

    _left_take(world, "decline")
    key = world.row(0, 0, world.mp4(2.0), start=1.0)
    real = authority._roster

    def windowless(project: Any, session_id: str) -> Any:
        snap = real(project, session_id)
        takes = [t.model_copy(update={"consent_windows": {}}) for t in snap.takes]
        return snap.model_copy(update={"takes": takes})

    monkeypatch.setattr(authority, "_roster", windowless)
    world.drain(world.worker())
    _assert_refused_and_purged(world, key)


def test_a_guest_with_no_consent_window_in_the_take_is_refused(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.record import video_landing_authority as authority

    _declined_take(world)
    key = world.row(0, 0, world.mp4(2.0), start=1.0)
    real = authority._roster

    def without_guest(project: Any, session_id: str) -> Any:
        snap = real(project, session_id)
        takes = [
            t.model_copy(
                update={
                    "consent_windows": {
                        pid: spans for pid, spans in t.consent_windows.items() if pid != world.guest
                    }
                    # A non-empty dict keeps the take out of the windowless (roster) branch.
                    or {"someone-else": []}
                }
            )
            for t in snap.takes
        ]
        return snap.model_copy(update={"takes": takes})

    monkeypatch.setattr(authority, "_roster", without_guest)
    world.drain(world.worker())
    _assert_refused_and_purged(world, key)


@pytest.mark.parametrize("state", [_S.OPEN, _S.UPLOADED], ids=["open", "uploaded"])
def test_video_that_starts_in_a_declined_span_is_refused_without_a_download(
    world: World, state: VideoSegmentState
) -> None:
    _declined_take(world)
    key = world.row(0, 0, world.mp4(2.0), start=5.0, state=state)
    counting = Counting(world.client)
    world.client = counting
    world.drain(world.worker())
    assert "get_range" not in counting.calls
    _assert_refused_and_purged(world, key)


@pytest.mark.parametrize(
    ("start", "seconds"),
    [(2.0, 3.0), (3.0, 7.0), (7.0, 3.0)],
    ids=["straddles_decline", "covers_span", "straddles_accept"],
)
def test_video_that_overlaps_a_declined_span_is_refused_and_purged(
    world: World, start: float, seconds: float
) -> None:
    _declined_take(world)
    key = world.row(0, 0, world.mp4(seconds), start=start, duration=seconds)
    world.drain(world.worker())
    _assert_refused_and_purged(world, key)


def test_a_declared_length_that_overruns_a_decline_lands_when_the_file_ends_first(
    world: World,
) -> None:
    _declined_take(world)
    key = world.row(0, 0, world.mp4(2.0), start=2.0, duration=4.0)
    world.drain(world.worker())
    assert world.get(key).state is _S.LANDED


def test_a_measured_length_a_little_over_the_declared_one_still_counts_against_a_decline(
    world: World,
) -> None:
    _declined_take(world)
    key = world.row(0, 0, world.mp4(2.0), start=2.0, duration=2.0)
    world.drain(world.worker(probe=_measured(world, 2.3)))
    _assert_refused_and_purged(world, key)


@pytest.mark.parametrize(("start", "lands"), [(2.0, False), (4.0, True)])
def test_video_from_before_the_first_accept_is_refused(
    world: World, start: float, lands: bool
) -> None:
    world.svc.submit(_cmd("Join", payload={"display_name": "Host"}), now_wall_ms=world.wall)
    world.consent(False)
    world.start_take()
    _consent_at(world, True, 4_000)
    world.ack_audio(0, ((0, 4_000, 8.0),))
    world.stop_take()
    world.land_audio()
    key = world.row(0, 0, world.mp4(2.0), start=start)
    world.drain(world.worker())
    if lands:
        assert world.get(key).state is _S.LANDED
    else:
        _assert_refused_and_purged(world, key)


@pytest.mark.parametrize(("start", "lands"), [(2.0, True), (4.5, False)])
def test_a_declined_span_is_read_on_the_clock_that_skips_pauses(
    world: World, start: float, lands: bool
) -> None:
    world.start_take()
    world.svc.submit(_cmd("Pause"), now_wall_ms=world.wall + 1_000)
    world.svc.submit(_cmd("Resume"), now_wall_ms=world.wall + 5_000)
    _consent_at(world, False, 8_000)
    _consent_at(world, True, 12_000)
    world.ack_audio(0, ((0, 0, 14.0),))
    world.stop_take()
    world.land_audio()
    key = world.row(0, 0, world.mp4(2.0), start=start)
    world.drain(world.worker())
    if lands:
        assert world.get(key).state is _S.LANDED
    else:
        _assert_refused_and_purged(world, key)


@pytest.mark.parametrize("how", ["decline", "remove"])
def test_a_guest_who_missed_a_pause_keeps_the_video_from_before_they_left(
    world: World, how: str
) -> None:
    # Their page was offline from 3 s to 12 s on the wall, and recorded on in one go.
    world.start_take()
    world.svc.submit(_cmd("Pause"), now_wall_ms=world.wall + 4_000)
    world.svc.submit(_cmd("Resume"), now_wall_ms=world.wall + 10_000)
    if how == "decline":
        _consent_at(world, False, 14_000)
    else:
        world.svc.submit(
            _cmd("RemoveParticipant", payload={"participant_id": world.guest}),
            now_wall_ms=world.wall + 14_000,
        )
    world.ack_audio(0, ((0, 0, 14.0),))
    world.stop_take()
    world.land_audio()
    # By the clock of the room they left at 8 s.
    kept = [
        world.row(0, 0, world.mp4(9.0), start=0.0, duration=9.0),
        world.row(0, 1, world.mp4(4.0), start=9.0, duration=4.0),
    ]
    after = world.row(0, 2, world.mp4(3.0), start=13.0, duration=3.0)
    world.drain(world.worker())
    assert [world.get(key).state for key in kept] == [_S.LANDED, _S.LANDED]
    _assert_refused_and_purged(world, after, landed=2)


@pytest.mark.parametrize("how", ["decline", "remove"])
def test_video_that_runs_past_a_guests_leaving_in_a_pause_they_missed_is_refused(
    world: World, how: str
) -> None:
    world.start_take()
    world.svc.submit(_cmd("Pause"), now_wall_ms=world.wall + 4_000)
    if how == "decline":
        _consent_at(world, False, 6_000)
    else:
        world.svc.submit(
            _cmd("RemoveParticipant", payload={"participant_id": world.guest}),
            now_wall_ms=world.wall + 6_000,
        )
    world.svc.submit(_cmd("Resume"), now_wall_ms=world.wall + 10_000)
    world.ack_audio(0, ((0, 0, 4.0),))
    world.stop_take()
    world.land_audio()
    # Neither has a second after 4 s on the room's clock. One stops before they left.
    before = world.row(0, 0, world.mp4(5.5), start=0.0, duration=5.5)
    past = world.row(0, 1, world.mp4(3.5), start=5.5, duration=3.5)
    world.drain(world.worker())
    assert world.get(before).state is _S.LANDED
    _assert_refused_and_purged(world, past, landed=1)


def test_the_consent_rule_allows_an_overrun_only_past_the_end_of_a_stopped_take() -> None:
    def refused(stopped: int | None, start: float, seconds: float) -> bool:
        take = TakeState(
            take_index=0,
            session_start_wall_ms=0,
            session_start_iso="2026-01-01T00:00:00Z",
            stopped_wall_ms=stopped,
            consented_participant_ids=[],
            consent_windows={"p1": [ConsentWindow(start_wall_ms=0, end_wall_ms=6_000)]},
            pauses=[PauseEntry(seq=1, pause_wall_ms=4_000)],
        )
        return outside_consent(take, "p1", start, seconds)

    assert not refused(9_000, 2.0, 2.4)
    assert refused(9_000, 2.0, 2.6)
    assert refused(9_000, 4.0, 0.2)
    assert not refused(None, 2.0, 2.0)
    assert refused(None, 2.0, 2.1)


@pytest.mark.parametrize(("start", "lands"), [(2.2, True), (2.8, False), (4.0, False)])
def test_a_decline_in_the_final_pause_keeps_a_segment_that_runs_a_little_over(
    world: World, start: float, lands: bool
) -> None:
    world.start_take()
    world.svc.submit(_cmd("Pause"), now_wall_ms=world.wall + 4_000)
    _consent_at(world, False, 6_000)
    world.ack_audio(0, ((0, 0, 4.0),))
    world.stop_take()
    world.land_audio()
    key = world.row(0, 0, world.mp4(2.0), start=start)
    world.drain(world.worker())
    if lands:
        assert world.get(key).state is _S.LANDED
    else:
        _assert_refused_and_purged(world, key)


def test_a_take_without_consent_windows_lands_as_before(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.record import video_landing_authority as authority

    _declined_take(world)
    key = world.row(0, 0, world.mp4(2.0), start=5.0)
    real = authority._roster

    def windowless(project: Any, session_id: str) -> Any:
        snap = real(project, session_id)
        takes = [t.model_copy(update={"consent_windows": {}}) for t in snap.takes]
        return snap.model_copy(update={"takes": takes})

    monkeypatch.setattr(authority, "_roster", windowless)
    world.drain(world.worker())
    assert world.get(key).state is _S.LANDED


def test_a_declined_span_is_still_refused_after_a_new_room_is_minted(world: World) -> None:
    _declined_take(world)
    key = world.row(0, 0, world.mp4(3.0), start=3.0, duration=3.0)
    ShareService(world.ws).create_record_room()
    world.drain(world.worker())
    _assert_refused_and_purged(world, key)


def test_an_unreadable_roster_or_missing_person_waits_and_purges_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.record import video_landing_authority as authority

    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    object_key = world.get(key).object_key

    def broken(*_a: Any, **_k: Any) -> Any:
        raise OSError("unreadable")

    monkeypatch.setattr(authority, "_roster", broken)
    world.drain(world.worker())
    assert world.get(key).state is _S.UPLOADED
    assert world.client.head_object(object_key) is not None
    monkeypatch.setattr(authority, "_roster", lambda *_a: None)
    world.drain(world.worker())
    assert world.get(key).state is _S.UPLOADED


@pytest.mark.parametrize("gap", ["take_absent", "take_without_stop", "person_absent"])
def test_a_roster_that_lacks_the_take_its_stop_or_the_person_waits_and_purges_nothing(
    world: World, monkeypatch: pytest.MonkeyPatch, gap: str
) -> None:
    from podcast_mcp.services.record import video_landing_authority as authority

    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    before = world.get(key)
    real = authority._roster

    def lacking(project: Any, session_id: str) -> Any:
        snap = real(project, session_id)
        if gap == "take_absent":
            return snap.model_copy(update={"takes": []})
        if gap == "take_without_stop":
            takes = [t.model_copy(update={"stopped_wall_ms": None}) for t in snap.takes]
            return snap.model_copy(update={"takes": takes})
        return snap.model_copy(update={"participants": []})

    monkeypatch.setattr(authority, "_roster", lacking)
    world.drain(world.worker())
    row = world.get(key)
    assert (row.state, row.purge_owed, row.relpath) == (before.state, False, None)
    assert world.client.head_object(row.object_key) is not None


def test_a_new_room_minted_after_stop_still_lands(world: World) -> None:
    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    ShareService(world.ws).create_record_room()
    world.drain(world.worker())
    assert world.get(key).state is _S.LANDED


def test_a_row_discarded_during_the_download_is_purged_and_marked(world: World) -> None:
    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))

    def probe(path: Path, *, cancel: Callable[[], bool] | None = None) -> Any:
        world.store().mark_take_discarded(world.sid, 0)
        return probe_staged_video(path, cancel=cancel)

    worker = world.worker(probe=probe)
    world.drain(worker)
    row = world.get(key)
    assert row.state is _S.DISCARDED and row.purge_owed is False
    final = Path(world.project().workspace_dir) / video_segment_relpath(
        world.sid, world.guest, 0, 0, row.sha256
    )
    assert not final.exists()
    assert world.client.head_object(row.object_key) is None


def _crash_after_landing(monkeypatch: pytest.MonkeyPatch) -> None:
    from podcast_mcp.services.record import video_landing_land as land_mod

    real = land_mod._mark_landed
    state = {"left": 1}

    def flaky(cycle: Any, row: Any, media_id: str) -> bool:
        if state["left"]:
            state["left"] -= 1
            raise RuntimeError("process died")
        return real(cycle, row, media_id)

    monkeypatch.setattr(land_mod, "_mark_landed", flaky)


def test_a_crash_after_the_landing_commit_marks_landed_once(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    _crash_after_landing(monkeypatch)
    worker = world.worker()
    world.drain(worker)
    assert world.get(key).state is _S.STAGED
    assert len(world.media()) == 1
    world.clock.advance(3600)
    world.drain(world.worker())
    assert world.get(key).state is _S.LANDED
    assert len(world.media()) == 1


def test_a_clip_moved_to_another_track_before_the_retry_keeps_one_media_and_camera(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.models import Track

    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    _crash_after_landing(monkeypatch)
    world.drain(world.worker())

    def move(p: Any) -> None:
        p.timeline.tracks.append(Track(id="moved", label="Moved"))
        for clip in p.timeline.clips:
            if clip.source_id and clip.source_id.startswith(f"rec-{world.sid}"):
                clip.track_id = "moved"

    submit_system_mutation(ProjectWorkspace.open(world.path), "move", move, client_id="t")
    world.clock.advance(3600)
    world.drain(world.worker())
    assert world.get(key).state is _S.LANDED
    assert len(world.media()) == 1 and len(world.cameras()) == 1


def test_a_missing_file_fails_the_row_and_the_slot_can_be_presigned_again(world: World) -> None:
    world.take(0)
    key = world.row(0, 0, world.mp4(2.0))
    worker = world.worker()
    world.drain(worker)
    row = world.get(key)
    assert row.state is _S.STAGED
    (Path(world.project().workspace_dir) / row.relpath).unlink()
    world.land_audio()
    world.clock.advance(3600)
    world.drain(worker)
    failed = world.get(key)
    assert (failed.state, failed.reason) == (_S.FAILED, "file_missing")
    assert failed.relpath is None and failed.acked_ns is None and failed.file_ack is False
    again = world.store().reserve(
        key,
        aborted_upload_id=row.upload_id,
        sha256=row.sha256,
        declared_bytes=row.declared_bytes,
        object_key=row.object_key,
        start_session_sec=0.0,
        duration_sec=2.0,
        rung_id="720p",
        take_span=TakeSpan(86_400.0, live=False),
    )
    assert again.created is True


def test_a_missing_media_folder_waits_instead_of_failing(world: World) -> None:
    import shutil

    world.take(0)
    key = world.row(0, 0, world.mp4(2.0))
    worker = world.worker()
    world.drain(worker)
    media = Path(world.project().workspace_dir) / "media"
    aside = media.with_name("media-away")
    media.rename(aside)
    world.land_audio()
    world.clock.advance(3600)
    world.drain(worker)
    assert world.get(key).state is _S.STAGED
    shutil.move(str(aside), str(media))
    world.clock.advance(3600)
    world.drain(worker)
    assert world.get(key).state is _S.LANDED


def _count_hash_reads(monkeypatch: pytest.MonkeyPatch, *, first_wrong: bool = False) -> list[bool]:
    from podcast_mcp.services.record import video_landing_land as land_mod

    seen: list[bool] = []
    real = land_mod._hash_ok

    def counted(path: Path, expected: str) -> bool:
        ok = real(path, expected) and not (first_wrong and not seen)
        seen.append(ok)
        return ok

    monkeypatch.setattr(land_mod, "_hash_ok", counted)
    return seen


def test_a_saved_file_is_checked_once(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    key = _staged_waiting(world)
    path = _held_file(world, world.get(key).relpath)
    stat = path.stat()
    assert world.get(key).file_stamp == f"{stat.st_size}:{stat.st_mtime_ns}"
    reads = _count_hash_reads(monkeypatch)
    world.land_audio()
    world.clock.advance(3600)
    world.drain(world.worker())
    assert world.get(key).state is _S.LANDED
    assert reads == []


def test_a_saved_file_with_a_new_time_is_hashed_again(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = _staged_waiting(world)
    path = _held_file(world, world.get(key).relpath)
    _forget_stamp(path)
    reads = _count_hash_reads(monkeypatch)
    world.land_audio()
    world.clock.advance(3600)
    world.drain(world.worker())
    assert world.get(key).state is _S.LANDED
    assert reads == [True]


def test_a_file_that_reads_back_wrong_is_not_saved_and_is_fetched_again(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.record import video_upload_multipart as multipart

    real = multipart.install_staged

    def damaging(staged: Path, final: Path, sha256: str) -> bool:
        installed = real(staged, final, sha256)
        final.write_bytes(b"not what was sent")
        return installed

    monkeypatch.setattr(multipart, "install_staged", damaging)
    world.take(0)
    key = world.row(0, 0, world.mp4(2.0))
    worker = world.worker()
    world.drain(worker)
    row = world.get(key)
    final = _held_file(world, video_segment_relpath(world.sid, world.guest, 0, 0, row.sha256))
    assert (row.state, row.reason, row.relpath) == (_S.UPLOADED, "probe_unreadable", None)
    assert not final.exists()
    assert world.client.head_object(row.object_key) is not None
    monkeypatch.setattr(multipart, "install_staged", real)
    world.clock.advance(3600)
    world.drain(worker)
    assert world.get(key).state is _S.STAGED


def test_a_video_file_is_synced_before_it_counts_as_saved(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.record import video_upload_multipart as multipart

    synced: list[str] = []
    monkeypatch.setattr(multipart, "sync_to_disk", lambda path: synced.append(path.name))
    key = _staged_waiting(world)
    assert synced == [Path(world.get(key).relpath).name]


def _forget_stamp(path: Path) -> None:
    """A new time on the file: its stored ``file_stamp`` no longer matches, so it is hashed."""
    os.utime(path, ns=(1, 1))


def test_bytes_that_no_longer_match_twice_are_set_aside_and_the_slot_stages_again(
    world: World,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    world.take(0)
    key = world.row(0, 0, world.mp4(2.0))
    worker = world.worker()
    world.drain(worker)
    row = world.get(key)
    final = Path(world.project().workspace_dir) / row.relpath
    good = final.read_bytes()
    final.write_bytes(good[:-1] + b"X")
    world.land_audio()
    world.clock.advance(3600)
    reads = _count_hash_reads(monkeypatch)
    world.drain(worker)
    assert reads == [False, False]
    failed = world.get(key)
    assert (failed.state, failed.reason) == (_S.FAILED, "sha256_mismatch")
    assert not final.exists()
    assert final.with_name(final.name + ".mismatch").is_file()
    again = world.row(0, 0, good)
    assert world.get(again).state is _S.UPLOADED
    world.clock.advance(3600)
    world.drain(worker)
    assert world.get(again).state is _S.LANDED


def test_a_full_disk_on_download_or_install_defers_and_keeps_the_object(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    import errno
    import os

    from podcast_mcp.services.media import DownloadPaused
    from podcast_mcp.services.record import video_upload_multipart as multipart

    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    object_key = world.get(key).object_key
    real = multipart.download_object_to_file

    def paused(*_a: Any, **_k: Any) -> Any:
        raise DownloadPaused("full", need_bytes=1, free_bytes=0)

    monkeypatch.setattr(multipart, "download_object_to_file", paused)
    worker = world.worker()
    world.drain(worker)
    assert (world.get(key).state, world.get(key).reason) == (_S.UPLOADED, "disk_full")
    monkeypatch.setattr(multipart, "download_object_to_file", real)

    def full(*_a: Any, **_k: Any) -> Any:
        raise OSError(errno.ENOSPC, "full")

    monkeypatch.setattr(os, "link", full)
    world.clock.advance(3600)
    world.drain(worker)
    assert (world.get(key).state, world.get(key).reason) == (_S.UPLOADED, "disk_full")
    assert world.client.head_object(object_key) is not None


def test_purge_keeps_the_flag_until_the_object_is_gone_and_spares_a_used_file(
    world: World,
) -> None:
    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    row = world.get(key)
    world.store().transition(key, row.sha256, _S.UPLOADED, _S.REFUSED, reason=_R.PROJECT_REFUSED)
    fails = {"left": 1}
    real_delete = world.client.delete_object

    def flaky(object_key: str) -> None:
        if fails["left"]:
            fails["left"] -= 1
            raise OSError("down")
        real_delete(object_key)

    world.client.delete_object = flaky
    worker = world.worker()
    world.drain(worker)
    assert world.get(key).purge_owed is True
    world.clock.advance(15)
    world.drain(worker)
    assert world.get(key).purge_owed is False
    assert world.client.head_object(row.object_key) is None


def test_a_presign_cannot_reopen_a_row_while_its_purge_is_owed(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0), state=_S.OPEN, upload=False, age_s=10**7)
    row = world.get(key)
    store = world.store()
    assert store.expire_open(now_ns=world.clock(), key=key)
    assert world.get(key).state is _S.EXPIRED and world.get(key).purge_owed is True
    counting = Counting(world.client)
    cycle = VideoLandingCycle(
        project_file=world.path,
        memory=world.worker()._memory,
        client_factory=lambda: counting,
        clock=world.clock,
        probe=probe_staged_video,
        cancel=lambda: False,
    )
    owed_rows = cycle.store().rows_owing_purge
    assert [item.key for item in owed_rows()] == [key]

    def reserve_again() -> Any:
        return store.reserve(
            key,
            sha256=row.sha256,
            declared_bytes=row.declared_bytes,
            object_key=row.object_key,
            start_session_sec=0.0,
            duration_sec=2.0,
            rung_id="720p",
            now_ns=world.clock(),
            take_span=TakeSpan(86_400.0, live=False),
        )

    def owed_then_reserved() -> Any:
        owed = owed_rows()
        with pytest.raises(VideoStoreUnavailableError):
            reserve_again()
        return owed

    monkeypatch.setattr(cycle.store(), "rows_owing_purge", owed_then_reserved)
    assert cycle._purge() is True
    purged = world.get(key)
    assert (purged.state, purged.purge_owed) == (_S.EXPIRED, False)
    reopened = reserve_again()
    assert reopened.row.state is _S.OPEN


def test_a_final_file_that_a_project_source_uses_is_not_purged(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    _crash_after_landing(monkeypatch)
    world.drain(world.worker())
    row = world.get(key)
    assert row.state is _S.STAGED
    final = Path(world.project().workspace_dir) / row.relpath
    assert final.is_file()
    assert any(src.path == row.relpath for src in world.project().sources)
    assert world.store().mark_take_discarded(world.sid, 0) == 1
    owed = world.get(key)
    assert owed.state is _S.DISCARDED and owed.purge_owed is True
    world.drain(world.worker())
    after = world.get(key)
    assert after.state is _S.DISCARDED and after.purge_owed is False
    assert final.is_file()


def test_a_tombstone_without_the_mark_is_healed_and_purged(world: World) -> None:
    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    RecordUploadService(world.project()).tombstone_take(world.sid, 0)
    world.drain(world.worker())
    row = world.get(key)
    assert row.state is _S.DISCARDED and row.purge_owed is False
    assert world.client.head_object(row.object_key) is None


def test_two_workers_on_one_project_land_once(world: World) -> None:
    from filelock import FileLock

    from podcast_mcp.models import record_artifacts_dir

    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    lock = FileLock(
        str(record_artifacts_dir(Path(world.project().workspace_dir)) / "video-landing.lock")
    )
    lock.acquire()
    try:
        assert world.drain(world.worker()) == 0
        assert world.get(key).state is _S.UPLOADED
    finally:
        lock.release()
    world.drain(world.worker())
    world.drain(world.worker())
    assert world.get(key).state is _S.LANDED
    assert len(world.media()) == 1


def test_no_sync_database_means_nothing_is_created(tmp_path: Path, monkeypatch) -> None:
    from podcast_mcp.project.store import WriteGrantKind, write_grant

    monkeypatch.setenv("PODCAST_VIDEO", "1")
    with write_grant(WriteGrantKind.DISPATCHER):
        ws = ProjectWorkspace.create(tmp_path / "ep", name="empty")
    worker = VideoLandingWorker(lambda: ws.path, client_factory=lambda: Forbidden())
    assert worker.process_once() is False
    assert not (ws.path.parent / "artifacts" / "session" / "sync.db").exists()
    assert VideoLandingWorker(lambda: None).process_once() is False


def test_the_worker_waits_for_the_land_lock_and_a_busy_project_defers(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.record import video_landing_land as land_mod
    from podcast_mcp.services.record.landing import RecordLandingError

    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    entered = threading.Event()
    real = land_mod.room_land_lock

    def watching(workspace: Path, session_id: str):
        entered.set()
        return real(workspace, session_id)

    monkeypatch.setattr(land_mod, "room_land_lock", watching)
    outcome: list[bool] = []
    worker = world.worker()
    project = world.project()
    with room_land_lock(project.workspace_path(), world.sid):
        thread = threading.Thread(target=lambda: outcome.append(world.drain(worker) > 0))
        thread.start()
        assert entered.wait(30)
    thread.join(60)
    assert not thread.is_alive()
    assert world.get(key).state is _S.LANDED

    def busy(workspace: Path, session_id: str):
        raise RecordLandingError("land in progress")

    second = world.row(0, 1, world.mp4(2.0), start=2.0)
    monkeypatch.setattr(land_mod, "room_land_lock", busy)
    world.clock.advance(3600)
    world.drain(worker)
    row = world.get(second)
    assert (row.state, row.reason) == (_S.STAGED, "project_busy")


def test_a_row_that_always_raises_does_not_stop_the_next_and_backoff_holds(
    world: World,
) -> None:
    landed_world(world, audio=((0, 0, 8.0),))
    bad = world.row(0, 0, world.mp4(2.0), start=0.0)
    good = world.row(0, 1, world.mp4(3.0), start=2.0, duration=3.0)
    bad_sha = world.get(bad).sha256
    calls = {"bad": 0}

    def probe(path: Path, *, cancel: Callable[[], bool] | None = None) -> Any:
        if hashlib.sha256(path.read_bytes()).hexdigest() == bad_sha:
            calls["bad"] += 1
            raise RuntimeError("always")
        return probe_staged_video(path, cancel=cancel)

    worker = world.worker(probe=probe)
    world.drain(worker)
    assert world.get(good).state is _S.LANDED
    row = world.get(bad)
    assert (row.state, row.reason) == (_S.UPLOADED, "store_unreachable")
    assert row.retry_after_ns > world.clock()
    tries = calls["bad"]
    world.drain(worker)
    assert calls["bad"] == tries
    world.clock.advance(3600)
    world.drain(worker)
    assert calls["bad"] == tries + 1


def test_a_row_last_touched_before_this_worker_started_is_due_at_once(world: World) -> None:
    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    row = world.get(key)
    world.store().defer(
        key,
        row.sha256,
        _S.UPLOADED,
        reason=_R.DISK_FULL,
        retry_after_ns=world.clock() + 10**13,
        now_ns=world.clock() - 10**9,
    )
    world.drain(world.worker())
    assert world.get(key).state is _S.LANDED


def test_the_flag_off_makes_the_worker_fully_idle(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    world.store().transition(
        key, world.get(key).sha256, _S.UPLOADED, _S.REFUSED, reason=_R.PROJECT_REFUSED
    )
    monkeypatch.setenv("PODCAST_VIDEO", "0")
    world.client = Forbidden()
    worker = world.worker()
    assert worker.process_once() is False
    assert world.get(key).purge_owed is True

    async def enter() -> bool:
        async with worker.running():
            return worker.thread_started()

    assert asyncio.run(enter()) is False


def test_the_thread_starts_with_the_flag_and_stops_on_exit(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    worker = world.worker(poll_seconds=0.01)

    async def run() -> bool:
        async with worker.running():
            started = worker.thread_started()
            worker.wake()
            done = threading.Event()
            for _ in range(2000):
                if world.get(key).state is _S.LANDED:
                    done.set()
                    break
                await asyncio.to_thread(done.wait, 0.01)
        return started and done.is_set()

    assert asyncio.run(run()) is True
    assert worker.thread_started() is False


def test_cancel_during_a_download_keeps_an_empty_partial_and_the_row_unchanged(
    world: World,
) -> None:
    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    before = world.get(key)
    worker = world.worker()
    assert worker.process_once(cancel=lambda: True) is False
    after = world.get(key)
    assert after.state is _S.UPLOADED and after.relpath is None
    staging = video_staging_path(
        Path(world.project().workspace_dir),
        session_id=world.sid,
        participant_id=world.guest,
        take_index=0,
        segment_index=0,
        sha256=before.sha256,
    )
    assert not staging.exists()
    assert staging.with_name(staging.name + ".partial").stat().st_size == 0


def test_undoing_a_landing_does_not_land_it_again(world: World) -> None:
    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    worker = world.worker()
    world.drain(worker)
    assert world.get(key).state is _S.LANDED
    ws = ProjectWorkspace.open(world.path)
    with write_grant(WriteGrantKind.DISPATCHER):
        HistoryService(ws).undo()
    ws.reload()
    assert world.media() == []
    assert world.cameras() == [], "one Undo takes back the camera with its first segment"
    world.clock.advance(3600)
    world.drain(worker)
    world.drain(world.worker())
    assert world.media() == []
    assert world.get(key).state is _S.LANDED


def test_adding_an_undone_take_again_brings_its_camera(world: World) -> None:
    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    world.drain(world.worker())
    with write_grant(WriteGrantKind.DISPATCHER):
        while any(s.id.startswith("rec-") for s in world.project().sources):
            HistoryService(ProjectWorkspace.open(world.path)).undo()
        ProjectWorkspace.open(world.path).mutate(
            "b", "a", lambda p: setattr(p.meta, "name", "x"), operation="rename_project"
        )
        RecordLandingService(ProjectWorkspace.open(world.path), session_id=world.sid).land_session()
        assert world.get(key).state is _S.STAGED
        # The host takes out only the camera: more sound of the session doesn't bring it back.
        world.drain(world.worker())
        assert len(world.media()) == 1
        assert world.get(key).state is _S.LANDED
        HistoryService(ProjectWorkspace.open(world.path)).undo()
        assert world.media() == []
        RecordLandingService(ProjectWorkspace.open(world.path), session_id=world.sid).land_session()
    assert world.get(key).state is _S.LANDED


def test_adding_an_undone_take_again_leaves_out_a_camera_the_host_deleted(
    world: World,
) -> None:
    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    world.drain(world.worker())
    with write_grant(WriteGrantKind.DISPATCHER):
        while any(s.id.startswith("rec-") for s in world.project().sources):
            HistoryService(ProjectWorkspace.open(world.path)).undo()
        delete_unused_video(ProjectWorkspace.open(world.path), world.sid, key.participant_id)
        RecordLandingService(ProjectWorkspace.open(world.path), session_id=world.sid).land_session()
    assert world.get(key).state is _S.LANDED


def test_a_take_starting_during_the_probe_does_not_let_video_count_as_saved(
    world: World,
) -> None:
    _declined_take(world)
    key = world.row(0, 0, world.mp4(2.0), start=2.0, duration=2.0)
    measured = _measured(world, 2.3)
    started: list[int] = []

    def probe(path: Path, *, cancel: Callable[[], bool] | None = None) -> Any:
        facts = measured(path, cancel=cancel)
        if not started:
            started.append(1)
            world.start_take()
        return facts

    worker = world.worker(probe=probe)
    world.drain(worker)
    assert world.get(key).state is _S.UPLOADED
    world.stop_take()
    world.clock.advance(3600)
    world.drain(worker)
    row = world.get(key)
    assert (row.state, row.relpath) == (_S.REFUSED, None)


def test_an_unreadable_check_after_the_probe_does_not_count_video_as_saved(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.record import video_landing_cycle as cycle
    from podcast_mcp.services.record.video_landing_authority import Verdict, VerdictKind

    _declined_take(world)
    key = world.row(0, 0, world.mp4(2.0), start=2.0, duration=2.0)
    real = cycle.may_land
    calls: list[int] = []

    def flaky(project: Any, row: Any) -> Verdict:
        calls.append(1)
        return Verdict(VerdictKind.WAIT) if len(calls) == 2 else real(project, row)

    monkeypatch.setattr(cycle, "may_land", flaky)
    worker = world.worker(probe=_measured(world, 2.3))
    world.drain(worker)
    world.clock.advance(3600)
    world.drain(worker)
    row = world.get(key)
    assert (row.state, row.relpath) == (_S.REFUSED, None)


def test_video_over_a_decline_is_refused_before_it_counts_as_saved(world: World) -> None:
    _declined_take(world)
    key = world.row(0, 0, world.mp4(3.5), start=2.0, duration=2.0)
    worker = world.worker()
    while world.get(key).state is _S.UPLOADED:
        worker.process_once()
    assert world.get(key).state is _S.REFUSED  # Never staged, so a discard can't keep it.
    world.drain(worker)
    _assert_refused_and_purged(world, key)


def test_a_change_of_nothing_keeps_redo_after_a_deleted_file_was_left_out(world: World) -> None:
    _landed_one(world)
    with write_grant(WriteGrantKind.DISPATCHER):
        TimelineService(ProjectWorkspace.open(world.path)).add_chapter(1.5, "Mine")
    _history(world, "undo")
    _history(world, "undo")
    _delete(world)
    _history(world, "redo")
    ws = ProjectWorkspace.open(world.path)
    track = ws.project.tracks[0]
    with write_grant(WriteGrantKind.DISPATCHER):
        EpisodeService(ws).set_track_mute(track.id, track.muted)
    assert HistoryService(ProjectWorkspace.open(world.path)).status().can_redo


@pytest.mark.parametrize("gone", [0, 1])
def test_one_undo_still_takes_back_the_take_after_one_of_its_files_was_deleted(
    world: World, gone: int
) -> None:
    landed_world(world, audio=((0, 0, 8.0),))
    world.row(0, 0, world.mp4(2.0), start=0.0)
    world.drain(world.worker())
    world.row(0, 1, world.mp4(2.0), start=2.0)
    world.drain(world.worker())
    _history(world, "undo")
    _delete(world, segments=[(0, gone)])
    _history(world, "redo")
    _history(world, "undo")
    assert world.media() == []


def test_removing_a_camera_whose_file_is_missing_is_still_a_step(world: World) -> None:
    _landed_one(world)
    ((_camera_id, media_id),) = world.media()
    source_id = next(m.source_id for c in world.cameras() for m in c.media if m.id == media_id)
    source = next(s for s in world.project().sources if s.id == source_id)
    (Path(world.project().workspace_dir) / source.path).unlink()
    (camera,) = world.project().timeline.cameras
    with write_grant(WriteGrantKind.DISPATCHER):
        TimelineService(ProjectWorkspace.open(world.path)).add_chapter(1.5, "Mine")
        remove_camera(ProjectWorkspace.open(world.path), camera_id=camera.id)
    _history(world, "undo")  # Takes back the removal, not the edit before it.
    assert [c.title for c in world.project().chapters] == ["Mine"]


def test_one_wrong_read_of_a_good_file_still_lands_it_and_sets_nothing_aside(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.take(0)
    key = world.row(0, 0, world.mp4(2.0))
    worker = world.worker()
    world.drain(worker)
    row = world.get(key)
    final = Path(world.project().workspace_dir) / row.relpath
    world.land_audio()
    world.clock.advance(3600)
    reads = _count_hash_reads(monkeypatch, first_wrong=True)
    _forget_stamp(final)
    world.drain(worker)
    assert reads == [False, True]
    assert world.get(key).state is _S.LANDED
    assert final.is_file() and not final.with_name(final.name + ".mismatch").exists()


def _history(world: World, move: str) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        getattr(HistoryService(ProjectWorkspace.open(world.path)), move)()


def test_one_undo_takes_back_every_segment_of_a_take(world: World) -> None:
    landed_world(world, audio=((0, 0, 8.0),))
    world.row(0, 0, world.mp4(2.0), start=0.0)
    world.drain(world.worker())
    world.row(0, 1, world.mp4(2.0), start=2.0)
    world.drain(world.worker())
    landed = world.media()
    assert len(landed) == 2
    step = world.project().history.entries[-1]
    assert (step.operation, step.asked) == (
        "land_video_segment",
        {"session_id": world.sid, "take_index": 0},
    )
    _history(world, "undo")
    assert world.media() == [] and world.cameras() == []
    assert world.project().clips, "the take's audio is another step and stays"
    _history(world, "redo")
    assert world.media() == landed


def test_two_takes_that_land_back_to_back_undo_one_at_a_time(world: World) -> None:
    world.take(0)
    world.take(1)
    world.land_audio()
    world.row(0, 0, world.mp4(2.0))
    world.row(1, 0, world.mp4(2.0))
    world.drain(world.worker())
    assert len(world.media()) == 2
    _history(world, "undo")
    assert len(world.media()) == 1
    _history(world, "undo")
    assert world.media() == []


def test_a_job_that_started_on_a_landing_still_saves_after_the_next_one(world: World) -> None:
    landed_world(world, audio=((0, 0, 8.0),))
    world.row(0, 0, world.mp4(2.0), start=0.0)
    world.drain(world.worker())
    job = ProjectWorkspace.open(world.path)
    job.checkpoint()
    job.project.meta.name = "Renamed by the job"
    world.row(0, 1, world.mp4(2.0), start=2.0)
    world.drain(world.worker())
    with write_grant(WriteGrantKind.DISPATCHER):
        job.save_merged()
    assert world.project().meta.name == "Renamed by the job"
    assert len(world.media()) == 2


def test_an_edit_between_two_segments_keeps_them_in_two_undo_steps(world: World) -> None:
    landed_world(world, audio=((0, 0, 8.0),))
    world.row(0, 0, world.mp4(2.0), start=0.0)
    world.drain(world.worker())
    first = world.media()

    def rename(project: Any) -> None:
        project.timeline.tracks[0].label = "Renamed"

    submit_system_mutation(ProjectWorkspace.open(world.path), "rename", rename, client_id="t")
    world.row(0, 1, world.mp4(2.0), start=2.0)
    world.drain(world.worker())
    assert len(world.media()) == 2
    _history(world, "undo")
    assert world.media() == first
    assert world.project().timeline.tracks[0].label == "Renamed"


def test_the_file_is_not_read_whole_while_the_land_lock_is_held(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.media import video_segment_landing as media_mod

    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    monkeypatch.setattr(media_mod, "sha256_file", lambda _p: pytest.fail("hashed under the lock"))
    reads = _count_hash_reads(monkeypatch)
    world.drain(world.worker())
    assert reads == []
    assert world.get(key).state is _S.LANDED


def _before_the_locked_part_once(monkeypatch: pytest.MonkeyPatch, step: Callable[[], None]) -> None:
    from podcast_mcp.services.record import video_landing_land as land_mod

    real = land_mod._land_locked
    left = {"n": 1}

    def late(*args: Any) -> bool:
        if left["n"]:
            left["n"] -= 1
            step()
        return real(*args)

    monkeypatch.setattr(land_mod, "_land_locked", late)


def _staged_then_audio(world: World) -> tuple[VideoSegmentKey, VideoLandingWorker, Path]:
    """A staged segment that is due to land, its worker, and its file."""
    world.take(0)
    key = world.row(0, 0, world.mp4(2.0))
    worker = world.worker()
    world.drain(worker)
    final = Path(world.project().workspace_dir) / world.get(key).relpath
    world.land_audio()
    world.clock.advance(3600)
    return key, worker, final


@pytest.mark.parametrize("tail", [b"X", b"", b"more"], ids=["same_size", "shorter", "longer"])
def test_a_file_changed_after_its_hash_waits_and_is_hashed_again(
    world: World, monkeypatch: pytest.MonkeyPatch, tail: bytes
) -> None:
    key, worker, final = _staged_then_audio(world)
    good = final.read_bytes()
    _before_the_locked_part_once(monkeypatch, lambda: final.write_bytes(good[:-1] + tail))
    world.drain(worker)
    row = world.get(key)
    assert (row.state, row.reason) == (_S.STAGED, "project_busy")
    assert world.media() == [] and world.cameras() == []
    world.clock.advance(3600)
    world.drain(worker)
    row = world.get(key)
    assert (row.state, row.reason) == (_S.FAILED, "sha256_mismatch")


def test_a_file_changed_while_it_is_hashed_does_not_land(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.record import video_landing_land as land_mod

    key, worker, final = _staged_then_audio(world)
    good = final.read_bytes()
    real = land_mod._hash_ok

    def changed_behind_the_read(path: Path, expected: str) -> bool:
        ok = real(path, expected)
        final.write_bytes(good[:-1] + b"X")
        return ok

    monkeypatch.setattr(land_mod, "_hash_ok", changed_behind_the_read)
    _forget_stamp(final)
    world.drain(worker)
    row = world.get(key)
    assert (row.state, row.reason) == (_S.STAGED, "project_busy")
    assert world.media() == []


def test_a_landing_undone_just_before_the_lock_is_hashed_on_the_next_pass(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    _crash_after_landing(monkeypatch)
    world.drain(world.worker())
    assert world.get(key).state is _S.STAGED and len(world.media()) == 1

    def undo() -> None:
        with write_grant(WriteGrantKind.DISPATCHER):
            HistoryService(ProjectWorkspace.open(world.path)).undo()

    _before_the_locked_part_once(monkeypatch, undo)
    reads = _count_hash_reads(monkeypatch)
    _forget_stamp(_held_file(world, world.get(key).relpath))
    world.clock.advance(3600)
    world.drain(world.worker())
    assert reads == [True]
    assert world.get(key).state is _S.LANDED and len(world.media()) == 1


def test_a_landed_source_keeps_its_file_when_the_retry_reads_bad_bytes(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    _crash_after_landing(monkeypatch)
    world.drain(world.worker())
    row = world.get(key)
    assert row.state is _S.STAGED and len(world.media()) == 1
    final = Path(world.project().workspace_dir) / row.relpath
    good = final.read_bytes()
    final.write_bytes(good[:-1] + b"X")
    world.clock.advance(3600)
    world.drain(world.worker())
    assert world.get(key).state is _S.LANDED
    assert final.is_file() and not final.with_name(final.name + ".mismatch").exists()
    assert len(world.media()) == 1


def _fail_landing_once(monkeypatch: pytest.MonkeyPatch, failure: Exception) -> None:
    from podcast_mcp.services.record import video_landing_land as land_mod

    real = land_mod.land_video_segment
    left = {"n": 1}

    def flaky(*args: Any, **kwargs: Any) -> Any:
        if left["n"]:
            left["n"] -= 1
            raise failure
        return real(*args, **kwargs)

    monkeypatch.setattr(land_mod, "land_video_segment", flaky)


def _passing_faults() -> list[Any]:
    import errno
    import sqlite3

    from podcast_mcp.util.project_state import ProjectBusyError
    from podcast_mcp.util.workspace_admission import WorkspaceBusyError
    from podcast_mcp.util.write_failure import ProjectWriteFailedError

    return [
        pytest.param(ProjectBusyError("x"), "project_busy", id="project_busy"),
        pytest.param(WorkspaceBusyError(), "project_busy", id="workspace_busy"),
        pytest.param(sqlite3.OperationalError("database is locked"), "project_busy", id="locked"),
        pytest.param(OSError(errno.ENOSPC, "full"), "disk_full", id="enospc"),
        pytest.param(ProjectWriteFailedError("full", status=507), "disk_full", id="wrapped_507"),
    ]


@pytest.mark.parametrize(("failure", "reason"), _passing_faults())
def test_a_passing_fault_while_landing_defers_and_lands_later(
    world: World, monkeypatch: pytest.MonkeyPatch, failure: Exception, reason: str
) -> None:
    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    _fail_landing_once(monkeypatch, failure)
    worker = world.worker()
    world.drain(worker)
    row = world.get(key)
    assert (row.state, row.reason, row.land_attempts) == (_S.STAGED, reason, 0)
    world.clock.advance(3600)
    world.drain(worker)
    assert world.get(key).state is _S.LANDED
    assert len(world.media()) == 1 and len(world.cameras()) == 1


def test_a_project_invariant_failure_while_landing_is_refused(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.project.invariants import ProjectInvariantError

    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    _fail_landing_once(monkeypatch, ProjectInvariantError("broken"))
    world.drain(world.worker())
    row = world.get(key)
    assert (row.state, row.reason) == (_S.LAND_FAILED, "project_refused")


def test_a_camera_taken_between_the_read_and_the_add_defers(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from podcast_mcp.services.record import video_landing_land as land_mod

    landed_world(world)
    track = clip_of(world, 0, 0).track_id

    def add(p: Any) -> None:
        p.timeline.cameras.append(Camera(id="cam_taken", label="x", follows_track_id=track))

    submit_system_mutation(ProjectWorkspace.open(world.path), "cam", add, client_id="t")
    key = world.row(0, 0, world.mp4(2.0))
    real = land_mod.pick_camera
    left = {"n": 1}

    def stale(project: Any, **kwargs: Any) -> Any:
        if left["n"]:
            left["n"] -= 1
            return "cam_taken", False
        return real(project, **kwargs)

    monkeypatch.setattr(land_mod, "pick_camera", stale)
    worker = world.worker()
    world.drain(worker)
    row = world.get(key)
    assert (row.state, row.reason) == (_S.STAGED, "project_busy")
    world.clock.advance(3600)
    world.drain(worker)
    assert world.get(key).state is _S.LANDED
    assert len(world.media()) == 1


def test_a_refused_overlap_keeps_its_reason_when_the_next_take_starts(world: World) -> None:
    landed_world(world, audio=((0, 0, 8.0),))
    first = world.row(0, 0, world.mp4(2.0), start=0.0, duration=2.0)
    second = world.row(0, 1, world.mp4(3.0), start=2.0, duration=3.0)
    calls = {"n": 0}

    def probe(path: Path, *, cancel: Callable[[], bool] | None = None) -> Any:
        from dataclasses import replace

        calls["n"] += 1
        facts = probe_staged_video(path, cancel=cancel)
        return replace(facts, duration_sec=4.0) if calls["n"] == 1 else facts

    worker = world.worker(probe=probe)
    world.drain(worker)
    assert world.get(first).state is _S.LANDED
    assert (world.get(second).state, world.get(second).reason) == (
        _S.LAND_FAILED,
        "segment_overlap",
    )
    world.start_take()
    world.clock.advance(3600)
    world.drain(worker)
    row = world.get(second)
    assert (row.state, row.reason) == (_S.LAND_FAILED, "segment_overlap")


def test_leaving_while_a_download_is_blocked_ends_the_thread_and_keeps_its_partial(
    world: World, monkeypatch: pytest.MonkeyPatch, small_ranges: None
) -> None:
    import asyncio

    from podcast_mcp.services.media import streamed_download
    from podcast_mcp.services.record import video_landing_worker as worker_mod

    class Blocking:
        """Holds every range after the first, then drops it: none can finish the file."""

        def __init__(self, client: Any) -> None:
            self.client = client
            self.entered = threading.Event()
            self.release = threading.Event()

        def get_range(self, object_key: str, start: int, end: int, **kwargs: Any) -> Any:
            if start < RANGE:
                return self.client.get_range(object_key, start, end, **kwargs)
            self.entered.set()
            assert self.release.wait(60)
            raise RangeReadError("dropped")

        def __getattr__(self, name: str) -> Any:
            return getattr(self.client, name)

    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    assert world.get(key).declared_bytes > 2 * RANGE
    partial = _part_of(world, key)
    bucket = world.client
    blocking = Blocking(bucket)
    world.client = blocking
    wrote_first_range = threading.Event()
    real_write_all = streamed_download._write_all

    def write_all_and_signal(fd: int, data: memoryview) -> None:
        real_write_all(fd, data)
        if os.fstat(fd).st_size >= RANGE:
            wrote_first_range.set()

    monkeypatch.setattr(streamed_download, "_write_all", write_all_and_signal)
    monkeypatch.setattr(worker_mod, "JOIN_SECONDS", 0.05)
    worker = world.worker(poll_seconds=0.01)
    seen: list[threading.Thread] = []

    def first_range_written() -> None:
        assert blocking.entered.wait(60)
        assert wrote_first_range.wait(60)

    async def run() -> None:
        async with worker.running():
            seen.extend(t for t in threading.enumerate() if t.name == "video-landing-worker")
            worker.wake()
            await asyncio.to_thread(first_range_written)

    asyncio.run(run())
    assert seen and seen[0].is_alive()
    blocking.release.set()
    seen[0].join(60)
    assert not seen[0].is_alive()
    row = world.get(key)
    assert (row.state, row.relpath) == (_S.UPLOADED, None)
    assert partial.stat().st_size == RANGE
    assert sorted(p.name for p in partial.parent.iterdir()) == [
        partial.name,
        f"{partial.name}.meta",
    ]

    line = Line(bucket)
    line.down = False
    world.client = line
    world.drain(world.worker())
    assert world.get(key).state is _S.LANDED
    assert min(line.starts) == RANGE
    assert list(partial.parent.iterdir()) == []


def test_data_that_arrives_after_leaving_is_not_staged(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    from podcast_mcp.services.record import video_landing_worker as worker_mod

    class Late:
        """Holds the whole file until the worker has been left, then gives it."""

        def __init__(self, client: Any) -> None:
            self.client = client
            self.entered = threading.Event()
            self.release = threading.Event()

        def get_range(self, *args: Any, **kwargs: Any) -> Any:
            self.entered.set()
            assert self.release.wait(60)
            return self.client.get_range(*args, **kwargs)

        def __getattr__(self, name: str) -> Any:
            return getattr(self.client, name)

    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    late = Late(world.client)
    world.client = late
    monkeypatch.setattr(worker_mod, "JOIN_SECONDS", 0.05)
    worker = world.worker(poll_seconds=0.01)
    seen: list[threading.Thread] = []

    async def run() -> None:
        async with worker.running():
            seen.extend(t for t in threading.enumerate() if t.name == "video-landing-worker")
            worker.wake()
            assert await asyncio.to_thread(late.entered.wait, 60)

    asyncio.run(run())
    assert seen and seen[0].is_alive()
    late.release.set()
    seen[0].join(60)
    assert not seen[0].is_alive()
    assert world.get(key).state is _S.UPLOADED


def test_video_waiting_for_its_audio_is_not_hashed(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    world.take(0)
    key = world.row(0, 0, world.mp4(2.0))
    reads = _count_hash_reads(monkeypatch)
    worker = world.worker()
    for _ in range(3):
        world.drain(worker)
        world.clock.advance(3600)
    row = world.get(key)
    assert (row.state, row.reason) == (_S.STAGED, "waiting_audio")
    assert reads == []


def _hide_the_take(monkeypatch: pytest.MonkeyPatch, *, unreadable: bool = False) -> None:
    from podcast_mcp.services.record import video_landing_authority as authority

    real = authority._roster

    def lacking(project: Any, session_id: str) -> Any:
        if unreadable:
            return None
        return real(project, session_id).model_copy(update={"takes": []})

    monkeypatch.setattr(authority, "_roster", lacking)


@pytest.mark.parametrize("unreadable", [False, True], ids=["take_absent", "unreadable"])
def test_an_idle_partial_upload_of_an_unknown_take_expires(
    world: World, monkeypatch: pytest.MonkeyPatch, unreadable: bool
) -> None:
    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0), state=_S.OPEN, upload=False, age_s=4 * 86400)
    object_key = world.get(key).object_key
    _hide_the_take(monkeypatch, unreadable=unreadable)
    world.drain(world.worker())
    row = world.get(key)
    assert (row.state, row.purge_owed) == (_S.EXPIRED, False)
    assert world.client.list_multipart_uploads(object_key) == []


@pytest.mark.parametrize("why", ["delivered", "no_client", "store_down", "young"])
def test_an_open_row_of_an_unknown_take_keeps_its_bytes(
    world: World, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    landed_world(world)
    key = world.row(
        0,
        0,
        world.mp4(2.0),
        state=_S.OPEN,
        upload=why == "delivered",
        age_s=0 if why == "young" else 4 * 86400,
    )
    before = world.get(key)
    _hide_the_take(monkeypatch)
    if why == "no_client":
        world.client = None
    if why == "store_down":

        def down(*_a: Any, **_k: Any) -> Any:
            raise OSError("down")

        world.client.list_parts = down
    worker = world.worker()
    assert world.drain(worker) == 0
    assert world.get(key) == before


def test_parts_listed_but_missing_at_complete_back_off(world: World) -> None:
    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0), state=_S.OPEN)
    completes: list[int] = []

    def missing(*_a: Any, **_k: Any) -> Any:
        completes.append(1)
        raise MultipartIncompleteError("missing")

    world.client.complete = missing
    worker = world.worker()
    for _ in range(10):
        worker.process_once()
    assert len(completes) == 1
    assert world.get(key).state is _S.OPEN
    world.clock.advance(20)
    for _ in range(10):
        worker.process_once()
    assert len(completes) == 2


def _owe_one_purge(world: World) -> VideoSegmentKey:
    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    row = world.get(key)
    world.store().transition(key, row.sha256, _S.UPLOADED, _S.REFUSED, reason=_R.PROJECT_REFUSED)
    return key


def test_a_failing_purge_backs_off_up_to_two_minutes(world: World) -> None:
    key = _owe_one_purge(world)
    calls: list[int] = []
    real_delete = world.client.delete_object

    def down(_key: str) -> None:
        calls.append(1)
        raise OSError("down")

    world.client.delete_object = down
    worker = world.worker()
    world.drain(worker)
    world.drain(worker)
    assert len(calls) == 1
    for wait in (15, 30, 60, 120, 120):
        world.clock.advance(wait - 1)
        world.drain(worker)
        tries = len(calls)
        world.clock.advance(1)
        world.drain(worker)
        assert len(calls) == tries + 1
    world.client.delete_object = real_delete
    world.clock.advance(120)
    world.drain(worker)
    assert world.get(key).purge_owed is False
    assert worker._memory.purges == {}


def test_a_purge_with_no_client_counts_as_a_failure(world: World) -> None:
    key = _owe_one_purge(world)
    client, world.client = world.client, None
    worker = world.worker()
    world.drain(worker)
    world.client = client
    world.drain(worker)
    assert world.get(key).purge_owed is True
    world.clock.advance(15)
    world.drain(worker)
    assert world.get(key).purge_owed is False


def test_a_cancelled_worker_starts_no_purge(world: World) -> None:
    key = _owe_one_purge(world)
    counting = Counting(world.client)
    world.client = counting
    world.worker().process_once(lambda: True)
    assert "delete_object" not in counting.calls and "abort" not in counting.calls
    assert world.get(key).purge_owed is True


@pytest.mark.parametrize("broken", [None, "abort", "delete_object"])
def test_a_rejected_object_leaves_no_multipart_upload(world: World, broken: str | None) -> None:
    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0), state=_S.COMPLETING)
    object_key = world.get(key).object_key

    def reject(*_a: Any, **_k: Any) -> Any:
        raise MultipartPartSizeError("sizes")

    world.client.complete = reject
    if broken:

        def down(*_a: Any, **_k: Any) -> Any:
            raise OSError("down")

        setattr(world.client, broken, down)
    world.drain(world.worker())
    row = world.get(key)
    if broken:
        assert (row.state, row.reason) == (_S.COMPLETING, "store_unreachable")
    else:
        assert (row.state, row.reason) == (_S.FAILED, "object_rejected")
        assert world.client.list_multipart_uploads(object_key) == []


def test_an_idle_worker_opens_no_project(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    landed_world(world)
    world.store()
    worker = world.worker()
    opened: list[Path] = []
    real = ProjectWorkspace.open

    def counted(path: Any, *args: Any, **kwargs: Any) -> Any:
        opened.append(Path(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(ProjectWorkspace, "open", counted)
    assert worker.process_once() is False
    assert worker.process_once() is False
    assert opened == []


def _listed(world: World, tombstoned: set[int] | None = None) -> SessionVideo:
    videos = session_videos(
        world.project(), world.sid, None, ended=True, tombstoned=tombstoned or set()
    )
    return videos.by_person[world.guest]


def _landed_one(world: World) -> VideoSegmentKey:
    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    world.drain(world.worker())
    return key


def _held_file(world: World, relative: str) -> Path:
    return Path(world.project().workspace_dir) / relative


def test_video_on_the_timeline_is_not_listed(world: World) -> None:
    _landed_one(world)
    video = _listed(world)
    assert (video["saved_sec"], video["unused"]) == (2.0, [])


def test_an_undone_landing_is_listed_and_no_longer_counted_as_saved(world: World) -> None:
    key = _landed_one(world)
    _history(world, "undo")
    video = _listed(world)
    (one,) = video["unused"]
    assert (one["kind"], one["take_index"], one["segment_index"], one["sec"]) == (
        "not_added",
        0,
        0,
        2.0,
    )
    assert one["size_bytes"] == _held_file(world, one["file"]).stat().st_size
    assert one["file"] == world.get(key).relpath
    assert video["saved_sec"] == 0.0
    _history(world, "redo")
    assert _listed(world)["unused"] == []


def test_a_missing_file_is_not_listed(world: World) -> None:
    key = _landed_one(world)
    _history(world, "undo")
    _held_file(world, world.get(key).relpath).unlink()
    videos = session_videos(world.project(), world.sid, None, ended=True, tombstoned=set())
    assert world.guest not in videos.by_person


def test_an_unmounted_media_folder_keeps_the_sums(world: World) -> None:
    _undone(world)
    root = Path(world.project().workspace_dir)
    (root / "media").rename(root / "media-away")
    video = _listed(world)
    assert (video["saved_sec"], video["unused"]) == (2.0, [])


def test_a_discarded_takes_file_is_listed_though_its_sums_are_not(world: World) -> None:
    _landed_one(world)
    RecordLandingService(ProjectWorkspace.open(world.path)).delete_take(0)
    world.drain(world.worker())
    video = _listed(world, {0})
    (one,) = video["unused"]
    assert one["kind"] == "discarded"
    assert _held_file(world, one["file"]).is_file()
    assert (video["saved_sec"], video["failed_sec"]) == (0.0, 0.0)


def test_a_file_that_no_longer_matches_is_listed_as_damaged(world: World) -> None:
    world.take(0)
    key = world.row(0, 0, world.mp4(2.0))
    worker = world.worker()
    world.drain(worker)
    _held_file(world, world.get(key).relpath).write_bytes(b"other bytes")
    world.land_audio()
    world.clock.advance(3600)
    world.drain(worker)
    video = _listed(world)
    (one,) = video["unused"]
    assert (one["kind"], one["size_bytes"]) == ("damaged", len(b"other bytes"))
    assert one["file"].endswith(".mp4.mismatch")
    assert video["failed_sec"] == 0.0


def test_video_still_waiting_to_land_is_not_listed(world: World) -> None:
    world.take(0)
    world.row(0, 0, world.mp4(2.0))
    world.drain(world.worker())
    video = _listed(world)
    assert (video["held"], video["unused"]) == ([{"reason": "waiting_audio", "sec": 2.0}], [])


def _undone(world: World) -> VideoSegmentKey:
    key = _landed_one(world)
    _history(world, "undo")
    return key


def _add(world: World, **kw: Any) -> list[tuple[str, str | None]]:
    done = add_unused_video(ProjectWorkspace.open(world.path), world.sid, world.guest, **kw)
    return [(one["result"], one["reason"]) for one in done["segments"]]


def _delete(world: World, **kw: Any) -> list[bool]:
    done = delete_unused_video(ProjectWorkspace.open(world.path), world.sid, world.guest, **kw)
    return [one["deleted"] for one in done["segments"]]


def test_an_undone_landing_can_be_added_back_and_undone_again(world: World) -> None:
    key = _undone(world)
    assert _add(world) == [("added", None)]
    assert world.get(key).state is _S.LANDED
    assert len(world.media()) == 1
    assert _listed(world)["unused"] == []
    _history(world, "undo")
    assert len(_listed(world)["unused"]) == 1


def test_a_failed_landing_can_be_added_again(world: World) -> None:
    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0), state=_S.UPLOADED)
    worker = world.worker()
    world.drain(worker)
    _history(world, "undo")
    row = world.get(key)
    world.store().transition(key, row.sha256, _S.LANDED, _S.STAGED)
    world.store().transition(key, row.sha256, _S.STAGED, _S.LAND_FAILED, reason=_R.PROJECT_REFUSED)
    assert [one["kind"] for one in _listed(world)["unused"]] == ["not_added"]
    assert _add(world) == [("added", None)]


def test_adding_video_whose_audio_is_gone_changes_nothing(world: World) -> None:
    key = _undone(world)
    before = world.project()

    def drop_audio(project) -> None:
        project.clips = []
        project.sources = [s for s in project.sources if not s.id.startswith("rec-")]

    def restore_audio(project) -> None:
        project.clips = before.clips
        project.sources = before.sources

    submit_system_mutation(ProjectWorkspace.open(world.path), "drop", drop_audio, client_id="t")
    assert _add(world) == [("failed", "waiting_audio")]
    assert world.get(key).state is _S.LANDED
    assert [one["kind"] for one in _listed(world)["unused"]] == ["not_added"]
    submit_system_mutation(
        ProjectWorkspace.open(world.path), "restore", restore_audio, client_id="t"
    )
    assert _add(world) == [("added", None)]


def test_video_is_left_for_a_worker_that_holds_the_lock(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = _undone(world)
    monkeypatch.setattr(video_landing_worker, "LAND_NOW_WAIT_SECONDS", 0.0)
    held = exclusive_file_lock(
        record_artifacts_dir(Path(world.project().workspace_dir)) / video_landing_worker.LOCK_NAME
    )
    with held:
        assert _add(world) == [("waiting", None)]
    world.drain(world.worker())
    assert world.get(key).state is _S.LANDED


def test_nothing_is_added_while_a_take_records(world: World) -> None:
    key = _undone(world)
    world.start_take()
    with pytest.raises(CodedValueError) as refused:
        _add(world)
    assert refused.value.code == "record_take_open"
    assert world.get(key).state is _S.LANDED


def test_delete_removes_the_file_and_the_host_is_not_offered_it_again(world: World) -> None:
    key = _undone(world)
    path = _held_file(world, world.get(key).relpath)
    assert _delete(world) == [True]
    row = world.get(key)
    assert (row.state, row.reason, row.relpath, row.purge_owed) == (
        _S.LANDED,
        "deleted_by_host",
        None,
        True,
    )
    assert not path.exists()
    videos = session_videos(world.project(), world.sid, None, ended=True, tombstoned=set())
    assert world.guest not in videos.by_person
    world.drain(world.worker())
    assert world.get(key).purge_owed is False


def test_redo_after_delete_does_not_bring_the_deleted_video_back(world: World) -> None:
    _undone(world)
    assert _delete(world) == [True]
    _history(world, "redo")
    assert world.media() == [] and world.cameras() == []
    project = world.project()
    assert not [s for s in project.sources if s.path.startswith("media/video_segments/")]
    assert project_invariant_violations(project) == []
    assert project.clips, "the take's audio stays"
    _history(world, "undo")
    _history(world, "redo")
    assert world.media() == []


def test_redo_after_delete_brings_back_the_takes_other_video(world: World) -> None:
    landed_world(world, audio=((0, 0, 8.0),))
    kept = world.row(0, 0, world.mp4(2.0), start=0.0)
    world.drain(world.worker())
    gone = world.row(0, 1, world.mp4(2.0), start=2.0)
    world.drain(world.worker())
    _history(world, "undo")
    assert _delete(world, segments=[(0, 1)]) == [True]
    _history(world, "redo")
    project = world.project()
    assert [s.path for s in project.sources if s.path.startswith("media/video_segments/")] == [
        world.get(kept).relpath
    ]
    assert len(world.media()) == 1 and len(world.cameras()) == 1
    assert project_invariant_violations(project) == []
    assert (world.get(gone).relpath, world.get(gone).reason) == (None, "deleted_by_host")


def test_undoing_a_camera_removal_does_not_bring_back_deleted_video(world: World) -> None:
    _landed_one(world)
    (camera,) = world.project().timeline.cameras
    with write_grant(WriteGrantKind.DISPATCHER):
        remove_camera(ProjectWorkspace.open(world.path), camera_id=camera.id)
    assert _delete(world) == [True]
    _history(world, "undo")
    assert world.media() == []
    assert project_invariant_violations(world.project()) == []


def test_add_and_delete_report_their_phases_and_each_segment(world: World) -> None:
    _undone(world)
    for act, phases in ((_add, ["check", "add"]), (_delete, ["delete"])):
        seen = RecordingProgress()
        with bind_progress(seen):
            act(world)
        assert [e.phase for e in seen.events if e.kind == "message"] == phases
        assert [e.current for e in seen.events if e.kind == "update"][-1] == 1
        if act is _add:
            _history(world, "undo")


def test_delete_never_touches_video_the_project_uses(world: World) -> None:
    key = _landed_one(world)
    for segments in (None, [(0, 0)]):
        with pytest.raises(CodedValueError) as refused:
            _delete(world, segments=segments)
        assert refused.value.code == "unused_video_changed"
    assert _held_file(world, world.get(key).relpath).is_file()


def test_a_discarded_takes_video_can_be_deleted_but_not_added(world: World) -> None:
    key = _landed_one(world)
    RecordLandingService(ProjectWorkspace.open(world.path)).delete_take(0)
    world.drain(world.worker())
    with pytest.raises(CodedValueError) as refused:
        _add(world)
    assert refused.value.code == "unused_video_not_addable"
    path = _held_file(world, world.get(key).relpath)
    assert _delete(world, take_index=0) == [True]
    assert not path.exists()


def test_deleting_a_damaged_file_leaves_the_segment_free_to_be_sent_again(world: World) -> None:
    world.take(0)
    key = world.row(0, 0, world.mp4(2.0))
    worker = world.worker()
    world.drain(worker)
    _held_file(world, world.get(key).relpath).write_bytes(b"other bytes")
    world.land_audio()
    world.clock.advance(3600)
    world.drain(worker)
    (one,) = _listed(world)["unused"]
    assert _delete(world) == [True]
    assert not _held_file(world, one["file"]).exists()
    assert world.get(key).state is _S.FAILED


def test_a_file_that_cannot_be_deleted_stays_listed(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    key = _undone(world)

    def refuse(self: Path, missing_ok: bool = False) -> None:
        raise PermissionError("open elsewhere")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", refuse)
        assert _delete(world) == [False]
    assert world.get(key).state is _S.LANDED
    assert len(_listed(world)["unused"]) == 1


def test_cli_and_mcp_add_and_delete(world: World) -> None:
    key = _undone(world)
    ids = ["--session-id", world.sid, "--participant-id", world.guest]
    path = str(world.path)
    shown = CliRunner().invoke(record_app, ["video-add", "--project", path, *ids])
    assert shown.exit_code == 0, shown.output
    assert [one["result"] for one in json.loads(shown.output)["segments"]] == ["added"]
    _history(world, "undo")
    added = json.loads(record_video_add_tool(path, world.sid, world.guest, 0, 0))
    assert added["segments"][0]["result"] == "added"
    _history(world, "undo")
    gone = json.loads(record_video_delete_tool(path, world.sid, world.guest))
    assert gone["segments"] == [{"take_index": 0, "segment_index": 0, "deleted": True}]
    again = CliRunner().invoke(record_app, ["video-delete", "--project", path, *ids])
    assert again.exit_code == 1 and "no longer in the list" in again.output
    row = world.get(key)
    assert (row.state, row.relpath, row.reason) == (_S.LANDED, None, "deleted_by_host")


def test_the_host_routes_add_show_and_delete(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    key = _undone(world)
    shown: list[Path] = []
    monkeypatch.setattr(
        record_held_video, "reveal_in_file_manager", lambda path: shown.append(path) or True
    )
    app = create_app()
    here = TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 1))
    base = f"/api/record/sessions/{world.sid}/video"
    body = {"path": str(world.path), "participant_id": world.guest}
    ref = {"take_index": 0, "segment_index": 0}

    revealed = here.post(f"{base}/reveal", json=body | ref)
    assert revealed.status_code == 200, revealed.text
    assert shown == [_held_file(world, world.get(key).relpath)]
    away = TestClient(app, base_url="http://127.0.0.1", client=("192.168.1.9", 1))
    assert away.post(f"{base}/reveal", json=body | ref).status_code in (401, 403)
    assert len(shown) == 1

    added = here.post(f"{base}/add", json=body | {"segments": [ref]})
    assert added.status_code == 200, added.text
    assert added.json()["segments"][0]["result"] == "added"
    stale = here.post(f"{base}/delete", json=body | {"segments": [ref]})
    assert stale.status_code == 409
    assert "no longer in the list" in stale.text

    _history(world, "undo")
    gone = here.post(f"{base}/delete", json=body | {"segments": [ref]})
    assert gone.json() == {"segments": [ref | {"deleted": True}]}
    assert not shown[0].exists()


def _missing_sources(world: World) -> list[str]:
    return [
        source.path
        for source in world.project().sources
        if source.path.startswith("media/video_segments/")
        and not _held_file(world, source.path).is_file()
    ]


@pytest.mark.parametrize("move", ["redo", "add"])
def test_delete_skips_video_that_came_back_after_it_was_listed(
    world: World, monkeypatch: pytest.MonkeyPatch, move: str
) -> None:
    key = _undone(world)
    path = _held_file(world, world.get(key).relpath)
    real = video_unused_actions._delete

    def late(*args: Any) -> Any:
        if move == "redo":
            _history(world, "redo")
        else:
            assert _add(world) == [("added", None)]
        return real(*args)

    monkeypatch.setattr(video_unused_actions, "_delete", late)
    assert _delete(world) == [False]
    assert path.is_file()
    assert _missing_sources(world) == []
    assert world.get(key).relpath is not None


def test_a_removal_that_fails_leaves_the_row_and_a_lost_change_removes_nothing(
    world: World,
) -> None:
    key = _undone(world)
    row = world.get(key)
    removed: list[bool] = []

    def refuse() -> None:
        raise PermissionError("open elsewhere")

    with pytest.raises(PermissionError):
        world.store().delete_held(key, row.sha256, row.state, remove=refuse)
    assert world.get(key) == row
    assert len(_listed(world)["unused"]) == 1
    lost = world.store().delete_held(
        key, row.sha256, _S.LAND_FAILED, remove=lambda: removed.append(True)
    )
    assert (lost.applied, removed) == (False, [])


def test_deleted_video_no_longer_counts_toward_the_take_length(world: World) -> None:
    key = _undone(world)

    def reserve_more() -> None:
        sha = "b" * 64
        world.store().reserve(
            key._replace(segment_index=7),
            sha256=sha,
            declared_bytes=1024,
            object_key=video_segment_object_key(
                key.session_id, key.participant_id, key.take_index, 7, sha
            ),
            start_session_sec=0.0,
            duration_sec=900.0,
            rung_id="720p30",
            take_span=TakeSpan(0.0, live=False),
        )

    with pytest.raises(VideoQuotaExceededError):
        reserve_more()
    assert _delete(world) == [True]
    reserve_more()
    assert world.get(key).state is _S.LANDED


def _staged_waiting(world: World) -> VideoSegmentKey:
    world.take(0)
    key = world.row(0, 0, world.mp4(2.0))
    world.drain(world.worker())
    assert (world.get(key).state, world.get(key).reason) == (_S.STAGED, "waiting_audio")
    return key


def _land_failed(world: World) -> VideoSegmentKey:
    key = _undone(world)
    row = world.get(key)
    world.store().transition(key, row.sha256, _S.LANDED, _S.STAGED)
    world.store().transition(key, row.sha256, _S.STAGED, _S.LAND_FAILED, reason=_R.PROJECT_REFUSED)
    return key


@pytest.mark.parametrize("bucket", ["reachable", "unreachable"])
@pytest.mark.parametrize("held", [_staged_waiting, _land_failed])
def test_discarding_a_take_keeps_the_video_that_was_saved_here(
    world: World, held: Callable[[World], VideoSegmentKey], bucket: str
) -> None:
    key = held(world)
    path = _held_file(world, world.get(key).relpath)
    client = world.client if bucket == "reachable" else None
    RecordLandingService(ProjectWorkspace.open(world.path)).delete_take(0)
    world.drain(world.worker(client_factory=lambda: client))
    assert path.is_file()
    (one,) = _listed(world, {0})["unused"]
    assert one["kind"] == "discarded"
    assert _delete(world) == [True]
    assert not path.exists()
    world.drain(world.worker())
    assert not path.exists()
    videos = session_videos(world.project(), world.sid, None, ended=True, tombstoned={0})
    assert world.guest not in videos.by_person


def test_a_file_saved_but_never_checked_is_still_purged_on_refusal(world: World) -> None:
    def unreadable(path: Path, *, cancel: Callable[[], bool] | None = None) -> Any:
        raise ProbeUnavailableError("no")

    world.take(0)
    key = world.row(0, 0, world.mp4(2.0))
    world.drain(world.worker(probe=unreadable))
    row = world.get(key)
    path = _held_file(world, video_segment_relpath(world.sid, world.guest, 0, 0, row.sha256))
    assert (row.state, row.relpath, path.is_file()) == (_S.UPLOADED, None, True)
    world.store().transition(key, row.sha256, _S.UPLOADED, _S.REFUSED, reason=_R.CONSENT_WITHDRAWN)
    world.drain(world.worker())
    assert not path.exists()


def _as_producer(monkeypatch: pytest.MonkeyPatch, world: World) -> None:
    """The guest reconnected in a role that is not recorded."""
    from podcast_mcp.services.record import video_landing_authority as authority

    real = authority._roster

    def demoted(project: Any, session_id: str) -> Any:
        snap = real(project, session_id)
        people = [
            p.model_copy(update={"role": "producer"}) if p.participant_id == world.guest else p
            for p in snap.participants
        ]
        return snap.model_copy(update={"participants": people})

    monkeypatch.setattr(authority, "_roster", demoted)


def test_a_late_no_keeps_the_saved_file_and_lists_it(
    world: World, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    key = _staged_waiting(world)
    path = _held_file(world, world.get(key).relpath)
    _as_producer(monkeypatch, world)
    world.land_audio()
    world.clock.advance(3600)
    world.drain(world.worker())
    row = world.get(key)
    assert (row.state, row.reason, row.purge_owed) == (_S.LAND_FAILED, "not_recorded_role", False)
    assert path.is_file()
    assert [r.levelno for r in caplog.records if "not allowed after it was saved" in r.message] == [
        logging.ERROR
    ]
    (one,) = _listed(world)["unused"]
    assert one["kind"] == "not_added"


def test_a_purge_never_removes_a_held_file_or_what_was_set_aside_beside_it(world: World) -> None:
    key = _staged_waiting(world)
    path = _held_file(world, world.get(key).relpath)
    aside = path.with_name(path.name + ".mismatch")
    aside.write_bytes(b"an earlier damaged copy")
    assert world.store().mark_take_discarded(world.sid, 0) == 1
    world.drain(world.worker())
    assert world.get(key).purge_owed is False
    assert (path.is_file(), aside.is_file()) == (True, True)


def _damaged(world: World) -> Path:
    """A saved file that changed before it could land, set aside by the worker."""
    key = _staged_waiting(world)
    path = _held_file(world, world.get(key).relpath)
    path.write_bytes(b"other bytes")
    world.land_audio()
    world.clock.advance(3600)
    world.drain(world.worker())
    aside = path.with_name(path.name + ".mismatch")
    assert world.get(key).state is _S.FAILED and aside.is_file()
    return aside


def _discard(world: World) -> None:
    RecordLandingService(ProjectWorkspace.open(world.path)).delete_take(0)
    world.drain(world.worker())


def test_discarding_a_take_keeps_a_damaged_file_listed_until_deleted(world: World) -> None:
    aside = _damaged(world)
    _discard(world)
    assert aside.is_file()
    video = _listed(world, {0})
    (one,) = video["unused"]
    assert (one["kind"], _held_file(world, one["file"])) == ("damaged", aside)
    assert (video["saved_sec"], video["failed_sec"]) == (0.0, 0.0)
    assert _delete(world) == [True]
    world.drain(world.worker())
    assert not aside.exists()
    videos = session_videos(world.project(), world.sid, None, ended=True, tombstoned={0})
    assert world.guest not in videos.by_person


def test_a_damaged_copy_stays_listed_whatever_becomes_of_its_segment(world: World) -> None:
    good = world.mp4(2.0)
    aside = _damaged(world)
    again = world.row(0, 0, good)
    video = _listed(world)
    # While the good copy is on its way, its time is not taken for the damaged one's.
    assert ([one["kind"] for one in video["unused"]], video["arriving_sec"]) == (["damaged"], 2.0)
    world.clock.advance(3600)
    world.drain(world.worker())
    assert world.get(again).state is _S.LANDED
    video = _listed(world)
    assert [one["kind"] for one in video["unused"]] == ["damaged"]
    assert (video["saved_sec"], video["failed_sec"]) == (2.0, 0.0)
    assert _delete(world) == [True]
    assert not aside.exists()
    assert world.get(again).relpath is not None
    assert _listed(world)["unused"] == []


def test_a_damaged_copy_stays_listed_when_its_resend_expires(world: World) -> None:
    good = world.mp4(2.0)
    aside = _damaged(world)
    again = world.row(0, 0, good, state=_S.OPEN, upload=False)
    world.clock.advance(4 * 24 * 3600)
    world.drain(world.worker())
    assert world.get(again).state is _S.EXPIRED
    assert aside.is_file()
    assert [one["kind"] for one in _listed(world)["unused"]] == ["damaged"]


def test_only_delete_removes_video_this_computer_holds(world: World) -> None:
    key = _landed_one(world)
    path = _held_file(world, world.get(key).relpath)
    held = path.read_bytes()

    def still_there() -> None:
        world.clock.advance(3600)
        # A new worker sweeps and retries what a crash or a restart left.
        world.drain(world.worker())
        assert path.read_bytes() == held

    _history(world, "undo")
    still_there()
    row = world.get(key)
    world.store().transition(key, row.sha256, _S.LANDED, _S.STAGED)
    world.store().transition(key, row.sha256, _S.STAGED, _S.LAND_FAILED, reason=_R.PROJECT_REFUSED)
    still_there()
    _history(world, "undo")

    def rename(p) -> None:
        p.timeline.tracks[0].label = "Renamed"

    # A new edit after an undo: nothing can redo the landing.
    submit_system_mutation(ProjectWorkspace.open(world.path), "label", rename, client_id="t")
    with pytest.raises(CodedValueError):
        _history(world, "redo")
    still_there()
    _discard(world)
    still_there()
    assert world.get(key).state is _S.DISCARDED
    assert [one["kind"] for one in _listed(world, {0})["unused"]] == ["discarded"]
    assert _delete(world) == [True]
    assert not path.exists()


@pytest.mark.parametrize("held", [_undone, _land_failed])
def test_the_guest_is_not_told_that_the_host_deleted_their_video(
    world: World, held: Callable[[World], VideoSegmentKey]
) -> None:
    key = held(world)
    state = world.get(key).state
    assert _delete(world) == [True]
    (told,) = guest_video_status(
        ProjectWorkspace.open(world.path), session_id=world.sid, participant_id=world.guest
    )
    assert (told.state, told.reason, told.kept) == (state.value, None, False)


def test_discarding_after_delete_does_not_list_the_video_again(world: World) -> None:
    _undone(world)
    assert _delete(world) == [True]
    RecordLandingService(ProjectWorkspace.open(world.path)).delete_take(0)
    world.drain(world.worker())
    videos = session_videos(world.project(), world.sid, None, ended=True, tombstoned={0})
    assert world.guest not in videos.by_person


def test_a_held_assistant_cannot_add_video_the_host_undid(world: World) -> None:
    key = _undone(world)
    before = world.path.read_bytes()
    with acting_as(HostAgent("assistant", "t")), pytest.raises(CodedPermissionError) as refused:
        record_video_add_tool(str(world.path), world.sid, world.guest)
    assert refused.value.code == "actor_not_permitted"
    assert world.path.read_bytes() == before
    assert world.get(key).state is _S.LANDED

    def let_go(project) -> None:
        project.meta.agent_review = "off"

    submit_system_mutation(ProjectWorkspace.open(world.path), "review off", let_go, client_id="t")
    with acting_as(HostAgent("assistant", "t")):
        done = json.loads(record_video_add_tool(str(world.path), world.sid, world.guest))
    assert done["segments"][0]["result"] == "added"


def _cached_preview(world: World) -> tuple[VideoSegmentKey, Path]:
    key = _landed_one(world)
    fp = next(
        source.storage.quick_fp
        for source in world.project().sources
        if source.path == world.get(key).relpath
    )
    _history(world, "undo")
    cache = VideoProxyService(world.path.parent).cache_location().cache_root
    preview = ensure_cache_entry(cache, fp) / "stills" / "one.jpg"
    preview.parent.mkdir(parents=True, exist_ok=True)
    preview.write_bytes(b"frame")
    return key, preview


def test_delete_also_removes_the_previews(world: World) -> None:
    _, preview = _cached_preview(world)
    assert _delete(world) == [True]
    assert not preview.exists()


def test_previews_that_another_source_shares_are_kept(world: World) -> None:
    _, preview = _cached_preview(world)
    fp = preview.parents[1].name

    def twin(project) -> None:
        project.sources.append(
            SourceRecording(
                id="twin", path="raw/twin.mp4", storage=MediaStorage(mode="reference", quick_fp=fp)
            )
        )

    submit_system_mutation(ProjectWorkspace.open(world.path), "twin", twin, client_id="t")
    assert _delete(world) == [True]
    assert preview.exists()


def test_previews_that_cannot_be_removed_do_not_undo_the_delete(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    key, _ = _cached_preview(world)

    def refuse(self: VideoProxyService, quick_fp: str) -> None:
        raise PermissionError("open elsewhere")

    monkeypatch.setattr(VideoProxyService, "drop_previews", refuse)
    assert _delete(world) == [True]
    assert world.get(key).relpath is None


RANGE = 4096


def _staging(world: World, key: VideoSegmentKey) -> Path:
    return video_staging_path(
        Path(world.project().workspace_dir),
        session_id=key.session_id,
        participant_id=key.participant_id,
        take_index=key.take_index,
        segment_index=key.segment_index,
        sha256=world.get(key).sha256,
    )


def _part_of(world: World, key: VideoSegmentKey) -> Path:
    staging = _staging(world, key)
    return staging.with_name(staging.name + ".partial")


@pytest.fixture
def small_ranges(monkeypatch: pytest.MonkeyPatch) -> None:
    from podcast_mcp.services.media import streamed_download

    monkeypatch.setattr(streamed_download, "RANGE_BYTES", RANGE)
    monkeypatch.setattr(streamed_download, "RANGE_BACKOFF_S", 0.0)


class Line:
    """The bucket over a connection that can drop after the first range."""

    def __init__(self, client: Any) -> None:
        self.client = client
        self.down = True
        self.starts: list[int] = []

    def get_range(self, object_key: str, start: int, end: int, **kwargs: Any) -> Any:
        if self.down and start >= RANGE:
            raise RangeReadError("dropped")
        self.starts.append(start)
        return self.client.get_range(object_key, start, end, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self.client, name)


def _dropped(world: World) -> tuple[VideoSegmentKey, Line, VideoLandingWorker]:
    """A segment whose download stopped after its first range."""
    landed_world(world)
    key = world.row(0, 0, world.mp4(2.0))
    assert world.get(key).declared_bytes > 2 * RANGE
    line = Line(world.client)
    world.client = line
    worker = world.worker()
    world.drain(worker)
    assert _part_of(world, key).stat().st_size == RANGE
    line.down = False
    line.starts.clear()
    return key, line, worker


def test_a_dropped_download_goes_on_after_a_restart_and_is_no_video_meanwhile(
    world: World, small_ranges: None
) -> None:
    key, line, _ = _dropped(world)
    row = world.get(key)
    assert (row.state, row.reason, row.relpath) == (_S.UPLOADED, "store_unreachable", None)
    assert not [s for s in world.project().sources if "video" in s.path]
    assert world.cameras() == []
    assert _listed(world)["unused"] == []
    world.clock.advance(3600)
    restarted = world.worker()
    world.drain(restarted)
    assert world.get(key).state is _S.LANDED
    assert min(line.starts) == RANGE
    assert list(_staging(world, key).parent.iterdir()) == []


def test_a_damaged_partial_never_costs_the_bucket_object(world: World, small_ranges: None) -> None:
    key, line, worker = _dropped(world)
    partial = _part_of(world, key)
    partial.write_bytes(bytes(RANGE))
    world.clock.advance(3600)
    world.drain(worker)
    assert world.get(key).state is _S.LANDED
    assert 0 in line.starts


def test_a_restart_keeps_only_the_partials_a_waiting_upload_owns(
    world: World, small_ranges: None
) -> None:
    key, line, _ = _dropped(world)
    line.down = True
    partial = _part_of(world, key)
    held = partial.read_bytes()
    folder = partial.parent
    for name in ("old.stage.partial", "old.stage.partial.meta", f"{partial.name}.lock", "a.stage"):
        (folder / name).write_bytes(b"orphan")
    outside = folder.parent / "outside"
    outside.write_bytes(b"keep")
    if os.name == "posix":
        (folder / "link.stage.partial").symlink_to(outside)
    world.clock.advance(-3600)
    world.worker().process_once(cancel=lambda: True)
    assert sorted(p.name for p in folder.iterdir()) == [partial.name, f"{partial.name}.meta"]
    assert partial.read_bytes() == held
    assert outside.read_bytes() == b"keep"


@pytest.mark.parametrize("gone", ["discarded", "refused"])
def test_a_segment_that_is_no_longer_wanted_loses_its_partial(
    world: World, small_ranges: None, gone: str
) -> None:
    key, _, worker = _dropped(world)
    folder = _part_of(world, key).parent
    if gone == "discarded":
        RecordLandingService(ProjectWorkspace.open(world.path)).delete_take(0)
    else:
        sha = world.get(key).sha256
        world.store().transition(key, sha, _S.UPLOADED, _S.REFUSED, reason=_R.CONSENT_WITHDRAWN)
    world.drain(worker)
    assert world.get(key).purge_owed is False
    assert list(folder.iterdir()) == []


@pytest.mark.parametrize("gone", ["expired", "deleted"])
def test_expiry_and_delete_remove_a_partial_left_beside_the_segment(
    world: World, gone: str
) -> None:
    if gone == "expired":
        landed_world(world)
        key = world.row(0, 0, world.mp4(2.0), state=_S.OPEN, upload=False)
    else:
        key = _undone(world)
    worker = world.worker()
    # Past its first pass, so that what goes now is the purge's doing, not the startup sweep's.
    world.drain(worker)
    partial = _part_of(world, key)
    partial.parent.mkdir(parents=True, exist_ok=True)
    for path in (partial, partial.with_name(f"{partial.name}.meta")):
        path.write_bytes(b"left")
    if gone == "deleted":
        assert _delete(world) == [True]
    else:
        world.clock.advance(4 * 86400)
    world.drain(worker)
    assert world.get(key).purge_owed is False
    assert list(partial.parent.iterdir()) == []


def test_an_object_of_another_size_fails_the_row_and_drops_the_partial(
    world: World, small_ranges: None
) -> None:
    key, _, worker = _dropped(world)
    row = world.get(key)
    assert world.server is not None
    world.server.add_generated_object(row.object_key, row.declared_bytes + 1, "other")
    world.clock.advance(3600)
    world.drain(worker)
    assert (world.get(key).state, world.get(key).reason) == (_S.FAILED, "object_rejected")
    assert list(_staging(world, key).parent.iterdir()) == []


def test_a_second_worker_leaves_the_partial_of_the_first_alone(
    world: World, small_ranges: None
) -> None:
    key, line, _ = _dropped(world)
    partial = _part_of(world, key)
    held = partial.read_bytes()
    world.clock.advance(3600)
    lock = exclusive_file_lock(
        record_artifacts_dir(Path(world.project().workspace_dir)) / "video-landing.lock"
    )
    with lock:
        assert world.worker().process_once() is False
    assert partial.read_bytes() == held
    assert line.starts == []

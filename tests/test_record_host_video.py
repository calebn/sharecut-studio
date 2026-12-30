"""The host's own camera, written into the project by the host's page as it records (#6042)."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from tests.test_record_landing import _ack_pcm, _cmd, _noise_pcm
from tests.video_guest_fixtures import VideoRoom, video_room
from tests.video_segment_fixtures import make_mp4, shift_fragment_clock

from podcast_mcp.edits.program_direct import direct_full
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import record_artifacts_dir
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.document import HistoryService
from podcast_mcp.services.media import DISK_RESERVE_BYTES
from podcast_mcp.services.record import (
    HOST_PARTICIPANT_ID,
    RecordUploadService,
    VideoLandingWorker,
    add_unused_video,
    delete_unused_video,
    video_host_collect,
    video_host_files,
    video_upload_caps,
)
from podcast_mcp.services.record.landing import RecordLandingService
from podcast_mcp.services.record.sessions_video import session_videos
from podcast_mcp.services.record.video_host_fragments import (
    Fragment,
    fitting,
    length_sec,
    whole_fragments,
)
from podcast_mcp.services.record.video_landing_cycle import VideoLandingCycle
from podcast_mcp.services.record.video_segment_probe import (
    ProbeToolMissingError,
    ProbeUnavailableError,
    probe_staged_video,
)
from podcast_mcp.services.record.video_segment_store import (
    VideoSegmentRow,
    VideoSegmentState,
    cached_video_segment_store,
)
from podcast_mcp.services.remote_mcp.limits import reset_host_limiters_for_tests
from podcast_mcp.services.session_sync import sync_db_path
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.workspace_admission import project_ref

_S = VideoSegmentState
NS = 10**9


@pytest.fixture
def room(
    minimal_project: Path, sample_wav: Path, tmp_workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[VideoRoom]:
    """A room whose take is running."""
    reset_host_limiters_for_tests()
    with video_room(minimal_project, sample_wav, monkeypatch, stop=False) as built:
        yield built


@pytest.fixture(scope="module")
def clip(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    """Four seconds of fragmented MP4, as a browser's recorder makes it."""
    path = tmp_path_factory.mktemp("clip") / "camera.mp4"
    return make_mp4(path, seconds=4.0, fragmented=True).read_bytes()


def call(room: VideoRoom, method: str = "GET", tail: str = "", **request: Any) -> Any:
    params = {"path": str(room.ws.path), **request.pop("params", {})}
    url = f"/api/record/sessions/{room.sid}/host-video{tail}"
    return room.http.request(method, url, params=params, **request)


def start(room: VideoRoom, take: int = 0, at: float = 0.0) -> Any:
    body = {"take_index": take, "start_session_sec": at, "rung_id": "1080p30"}
    return call(room, "POST", json=body)


def grow(room: VideoRoom, data: bytes, offset: int = 0, take: int = 0, segment: int = 0) -> Any:
    return call(room, "PUT", f"/{take}/{segment}", params={"offset": offset}, content=data)


def finish(room: VideoRoom, size: int, take: int = 0, segment: int = 0) -> Any:
    return call(room, "POST", f"/{take}/{segment}/finish", json={"byte_length": size})


def record(room: VideoRoom, clip: bytes, take: int = 0, at: float = 0.0) -> None:
    segment = start(room, take, at).json()["segment_index"]
    half = len(clip) // 2
    assert grow(room, clip[:half], 0, take, segment).json() == {"size": half}
    assert grow(room, clip[half:], half, take, segment).json() == {"size": len(clip)}
    assert finish(room, len(clip), take=take, segment=segment).status_code == 200


def command(room: VideoRoom, name: str, at_ms: int, **payload: Any) -> None:
    room.service().submit(_cmd(name, payload=payload or None), now_wall_ms=at_ms)


def project_of(room: VideoRoom) -> Any:
    return ProjectWorkspace.open(room.ws.path).project


def land_audio(room: VideoRoom, *takes: int) -> None:
    for take in takes:
        _ack_pcm(
            RecordUploadService(project_of(room)),
            session_id=room.sid,
            take=take,
            pid=HOST_PARTICIPANT_ID,
            segment=0,
            join_offset_ms=0,
            pcm=_noise_pcm(duration_s=6.0),
        )
    RecordLandingService(ProjectWorkspace.open(room.ws.path)).land(align=lambda _p: None)


def run_worker(room: VideoRoom, *, later_s: float = 0.0, **over: Any) -> None:
    """The landing worker, *later_s* seconds after it started."""
    skip = [0]
    worker = VideoLandingWorker(
        lambda: room.ws.path,
        client_factory=lambda: None,
        clock=lambda: time.time_ns() + skip[0],
        **over,
    )
    skip[0] = int(later_s * NS)
    while worker.process_once():
        pass


def rows(room: VideoRoom) -> list[VideoSegmentRow]:
    return room.store().rows_for_participant(room.sid, HOST_PARTICIPANT_ID)


def files(room: VideoRoom) -> list[str]:
    root = record_artifacts_dir(room.ws.project.workspace_path()) / "video_host"
    return sorted(path.name for path in root.rglob("*.mp4"))


def status(room: VideoRoom) -> dict[str, Any]:
    answer = call(room).json()
    assert answer.pop("free_bytes") > 0
    assert answer.pop("reserve_bytes") == DISK_RESERVE_BYTES
    return dict(answer)


def assert_code(response: Any, http_status: int, code: str) -> None:
    assert (response.status_code, response.headers["x-sharecut-error-code"]) == (http_status, code)
    assert response.headers["cache-control"] == "no-store"


def test_both_takes_of_the_host_land_as_a_camera_on_their_own_track(
    room: VideoRoom, clip: bytes
) -> None:
    record(room, clip, at=0.5)
    # Nothing is hashed, read or moved while the take runs.
    run_worker(room, later_s=60)
    assert rows(room) == []
    assert status(room) == {"waiting": 1, "on_timeline": 0, "failed": 0, "takes": [0]}
    command(room, "Stop", 20_000)
    command(room, "Start", 30_000)
    record(room, clip, take=1)
    command(room, "Stop", 50_000)
    land_audio(room, 0, 1)
    run_worker(room)

    assert [(row.take_index, row.state, row.start_session_sec) for row in rows(room)] == [
        (0, _S.LANDED, 0.5),
        (1, _S.LANDED, 0.0),
    ]
    assert status(room) == {"waiting": 0, "on_timeline": 2, "failed": 0, "takes": [0, 1]}
    assert files(room) == []
    project = project_of(room)
    [track] = {
        item.track_id
        for item in project.clips
        if (item.source_id or "").startswith(f"rec-{room.sid}")
    }
    [camera] = project.timeline.cameras
    assert (camera.id, camera.follows_track_id) == (f"cam_rec_{track}", track)
    assert (project.track_by_id(track).label, camera.label) == ("Host", "Host camera")
    assert len(camera.media) == 2
    # The automatic cuts take it like any camera of a person's track.
    direct_full(project)
    assert camera.id in {shot.cam for shot in project.timeline.program.shots}


def test_the_hosts_own_video_is_held_to_no_byte_rate(
    room: VideoRoom, clip: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(video_upload_caps, "VIDEO_MAX_BYTES_PER_SEC", 0)
    monkeypatch.setattr(video_upload_caps, "VIDEO_SEGMENT_OVERHEAD_BYTES", 0)
    record(room, clip)
    command(room, "Stop", 20_000)
    land_audio(room, 0)
    run_worker(room)
    assert [row.state for row in rows(room)] == [_S.LANDED]


def test_what_nobody_finished_keeps_its_whole_fragments(room: VideoRoom, clip: bytes) -> None:
    cut = clip.rindex(b"moof") + 2
    start(room, at=0.25)
    # Studio restarts in the middle: the page goes on with the same segment.
    assert grow(room, clip[:1000]).status_code == 200
    room.http.app = create_app()
    assert grow(room, clip[1000:cut], 1000).json() == {"size": cut}
    command(room, "Stop", 20_000)
    land_audio(room, 0)

    # The page may still be sending the end of it, also after Studio was away for long.
    root = record_artifacts_dir(room.ws.project.workspace_path()) / "video_host"
    [path] = root.rglob("*.mp4")
    os.utime(path, (0, 0))
    run_worker(room, later_s=19)
    assert rows(room) == []
    run_worker(room, later_s=21)
    [row] = rows(room)
    whole = clip.rindex(b"moof") - 4
    assert (row.state, row.declared_bytes, row.start_session_sec) == (_S.LANDED, whole, 0.25)
    assert 3.5 < row.duration_sec < 4.0
    assert list(root.iterdir()) == []


def test_a_segment_without_a_whole_fragment_is_dropped(room: VideoRoom, clip: bytes) -> None:
    start(room)
    start(room)
    grow(room, clip[: clip.index(b"moof") + 20], segment=1)
    command(room, "Stop", 20_000)
    run_worker(room, later_s=21)
    assert (files(room), rows(room)) == ([], [])


def test_a_segment_waits_for_the_tool_that_reads_it(room: VideoRoom, clip: bytes) -> None:
    start(room)
    grow(room, clip)
    command(room, "Stop", 20_000)

    def missing(_path: Path, **_kw: Any) -> Any:
        raise ProbeToolMissingError

    run_worker(room, later_s=21, probe=missing)
    assert [(row.state, row.reason) for row in rows(room)] == [(_S.UPLOADED, "probe_tool_missing")]
    run_worker(room, later_s=60)
    assert [row.state for row in rows(room)] == [_S.STAGED]


@pytest.fixture(scope="module")
def slept(clip: bytes, tmp_path_factory: pytest.TempPathFactory) -> bytes:
    """The same four seconds, with an hour's sleep of the computer after two of them."""
    later = tmp_path_factory.mktemp("slept") / "later.mp4"
    later.write_bytes(clip)
    shift_fragment_clock(later, 3600.0)
    fragments = whole_fragments(later)
    middle = fragments[len(fragments) // 2].offset
    return clip[:middle] + later.read_bytes()[middle:]


@pytest.mark.parametrize("finished", [True, False])
def test_what_comes_after_a_jump_in_the_times_lands_too(
    room: VideoRoom, slept: bytes, finished: bool
) -> None:
    start(room, at=0.25)
    assert grow(room, slept).status_code == 200
    if finished:
        assert finish(room, len(slept)).status_code == 200
    command(room, "Stop", 20_000)
    run_worker(room, later_s=21)

    first, later = rows(room)
    assert (first.state, later.state) == (_S.STAGED, _S.STAGED)
    assert (first.start_session_sec, first.duration_sec) == (0.25, pytest.approx(2.0))
    assert later.start_session_sec == pytest.approx(3602.25)
    assert later.duration_sec == pytest.approx(2.0)
    assert files(room) == []


def test_the_video_after_a_jump_lands_before_the_next_segment(
    room: VideoRoom, slept: bytes, clip: bytes
) -> None:
    for at in (0.0, 3608.0):
        body = slept if at == 0.0 else clip
        segment = start(room, at=at).json()["segment_index"]
        assert grow(room, body, segment=segment).status_code == 200
        assert finish(room, len(body), segment=segment).status_code == 200
    command(room, "Stop", 3_612_000)
    land_audio(room, 0)
    run_worker(room, later_s=21)
    assert [(row.segment_index, row.start_session_sec) for row in rows(room)] == [
        (0, 0.0),
        (1, pytest.approx(3602.0)),
        (8, 3608.0),
    ]
    assert status(room) == {"waiting": 0, "on_timeline": 3, "failed": 0, "takes": [0]}


def test_a_crash_while_a_jump_is_cut_out_leaves_one_of_each(
    room: VideoRoom, slept: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    start(room)
    grow(room, slept)
    command(room, "Stop", 20_000)

    def crash(*_args: Any) -> None:
        raise KeyboardInterrupt

    for where, name in ((os, "truncate"), (video_host_files.HostVideoFiles, "number_rest")):
        with monkeypatch.context() as patched:
            patched.setattr(where, name, crash)
            with pytest.raises(KeyboardInterrupt):
                run_worker(room, later_s=21)
    run_worker(room, later_s=21)
    assert [(row.segment_index, row.state) for row in rows(room)] == [
        (0, _S.STAGED),
        (1, _S.STAGED),
    ]


@pytest.mark.parametrize("finished", [True, False])
def test_fragments_that_cannot_be_used_stay_and_are_counted(
    room: VideoRoom, clip: bytes, finished: bool
) -> None:
    start(room)
    broken = clip.replace(b"moov", b"free")
    grow(room, broken)
    if finished:
        finish(room, len(broken))
    command(room, "Stop", 20_000)
    run_worker(room, later_s=21)
    [row] = rows(room)
    assert (row.state, row.reason) == (_S.FAILED, "not_video")
    assert status(room) == {"waiting": 0, "on_timeline": 0, "failed": 1, "takes": [0]}
    root = room.ws.project.workspace_path()
    [kept] = (root / "media" / "video_segments").rglob("*.mp4")
    assert kept.stat().st_size == row.declared_bytes


def test_a_segment_is_found_again_after_a_crash_on_a_disk_without_hard_links(
    room: VideoRoom, clip: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    record(room, clip)
    command(room, "Stop", 20_000)
    land_audio(room, 0)

    def no_links(*_args: Any) -> None:
        raise PermissionError(1, "Operation not permitted")

    def crash(*_args: Any, **_kw: Any) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "link", no_links)
    with monkeypatch.context() as patched:
        patched.setattr(video_host_collect, "_uploaded", crash)
        with pytest.raises(KeyboardInterrupt):
            run_worker(room)
    assert (files(room), [row.state for row in rows(room)]) == ([], [_S.OPEN])
    run_worker(room)
    assert [row.state for row in rows(room)] == [_S.LANDED]


def test_a_fragment_that_comes_while_the_segment_is_closed_waits_and_is_told(
    room: VideoRoom, clip: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    cut = clip.rindex(b"moof") + 2
    start(room)
    grow(room, clip[:cut])
    command(room, "Stop", 20_000)
    answers: list[Any] = []
    truncate = os.truncate

    def late(path: Path, size: int) -> None:
        truncate(path, size)
        sender = threading.Thread(target=lambda: answers.append(grow(room, clip[cut:], cut)))
        sender.start()
        sender.join(0.5)
        assert answers == []
        senders.append(sender)

    senders: list[threading.Thread] = []
    monkeypatch.setattr(os, "truncate", late)
    run_worker(room, later_s=21, probe=probe_staged_video)
    [sender] = senders
    sender.join()
    assert_code(answers[0], 409, "video_upload_gone")
    assert [row.state for row in rows(room)] == [_S.STAGED]


def test_the_times_of_whole_fragments(tmp_path: Path, clip: bytes) -> None:
    path = tmp_path / "part.mp4"

    def times(data: bytes) -> list[tuple[float, float]]:
        path.write_bytes(data)
        return [(item.start_sec, item.end_sec) for item in whole_fragments(path)]

    known = times(clip)
    assert known[0][0] == 0.0
    assert known[-1][1] == pytest.approx(4.0)
    assert [end for _start, end in known[:-1]] == pytest.approx([s for s, _end in known[1:]])
    # Without them each counts for what the page puts in one.
    assert times(clip.replace(b"tfdt", b"free"))[:2] == [(0.0, 2.0), (2.0, 4.0)]
    assert times(clip.replace(b"moov", b"free"))[:2] == [(0.0, 2.0), (2.0, 4.0)]


def test_how_much_fits_into_one_segment() -> None:
    def at(*times: tuple[float, float]) -> list[Fragment]:
        return [Fragment(0, 0, start, end) for start, end in times]

    assert (fitting(at((5, 7))), length_sec(at((5, 7)))) == (1, 2)
    # A short sleep stays inside: the picture stands still for as long.
    short = at((5, 7), (607, 609))
    assert (fitting(short), length_sec(short)) == (2, 604)
    assert fitting(at((0, 2), (2, 3602), (3602, 3604))) == 1
    # The computer slept within the fragment: it is on its own, and too long to land.
    asleep = at((2, 3602), (3602, 3604))
    assert (fitting(asleep), length_sec(asleep[:1])) == (1, 2.0)
    assert length_sec([]) == 2.0


def test_the_end_of_whole_fragments(tmp_path: Path, clip: bytes) -> None:
    def end_of(data: bytes) -> int:
        path = tmp_path / "part.mp4"
        path.write_bytes(data)
        return max((item.end for item in whole_fragments(path)), default=0)

    index = clip.index(b"mfra") - 4
    assert end_of(clip) == index
    last = clip.rindex(b"moof") - 4
    assert end_of(clip[: index - 1]) == last
    assert end_of(clip[:last]) == last
    assert end_of(clip[: clip.index(b"moof") - 4]) == 0
    assert end_of(b"") == 0
    assert end_of(b"\0\0\0\2free" * 3) == 0
    large = (1).to_bytes(4, "big") + b"mdat" + (20).to_bytes(8, "big") + b"abcd"
    assert end_of((8).to_bytes(4, "big") + b"moof" + large) == 28


def test_a_fragment_may_come_twice_but_never_leaves_a_gap(room: VideoRoom) -> None:
    start(room)
    assert grow(room, b"abcd").json() == {"size": 4}
    assert grow(room, b"abcd").json() == {"size": 4}
    # The answer to a longer piece got lost half way.
    assert grow(room, b"cdef", 2).json() == {"size": 6}
    gap = grow(room, b"x", 9)
    assert_code(gap, 409, "video_gap")
    assert "6 bytes" in gap.json()["detail"]
    assert_code(finish(room, 7), 409, "video_gap")
    assert finish(room, 6).json() == {"size": 6}
    assert finish(room, 6).json() == {"size": 6}
    assert grow(room, b"cdef", 2).json() == {"size": 6}
    assert_code(grow(room, b"g", 6), 409, "video_upload_gone")
    assert_code(grow(room, b"g", segment=5), 409, "video_upload_gone")


def test_the_page_takes_back_what_it_sent_before_it_heard_of_a_pause(
    room: VideoRoom, clip: bytes, tmp_path: Path
) -> None:
    path = tmp_path / "clip.mp4"
    path.write_bytes(clip)
    kept = whole_fragments(path)[0].end
    assert kept < len(clip)
    for size in (kept, 0):
        segment = start(room).json()["segment_index"]
        assert grow(room, clip, segment=segment).status_code == 200
        assert finish(room, size, segment=segment).json() == {"size": size}
        root = record_artifacts_dir(room.ws.project.workspace_path()) / "video_host"
        assert [path.read_bytes() for path in root.rglob("*.mp4")] == [clip[:kept]]


def test_a_segment_number_is_never_given_twice(room: VideoRoom, clip: bytes) -> None:
    record(room, clip)
    assert start(room, at=5).json() == {"segment_index": 8}
    command(room, "Stop", 20_000)
    land_audio(room, 0)
    run_worker(room, later_s=21)
    assert files(room) == []
    # The page asks again after the take, as when Studio was away: past the ledger's too.
    assert start(room, at=6).json() == {"segment_index": 8}


def test_a_full_disk_is_said_and_asked_again(
    room: VideoRoom, clip: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    free = [DISK_RESERVE_BYTES + 1000]
    monkeypatch.setattr(video_host_files, "free_disk_bytes", lambda _path: free[0])
    start(room)
    whole = clip.rindex(b"moof") - 4
    free[0] = DISK_RESERVE_BYTES + whole
    assert grow(room, clip[:whole]).status_code == 200
    assert_code(grow(room, clip[whole:] + b"x" * whole, whole), 507, "disk_full")
    free[0] = DISK_RESERVE_BYTES - 1
    assert_code(start(room, at=9), 507, "disk_full")
    free[0] = DISK_RESERVE_BYTES
    assert start(room, at=9).status_code == 200
    # What fitted is kept.
    command(room, "Stop", 20_000)
    land_audio(room, 0)
    run_worker(room, later_s=21)
    assert [(row.state, row.declared_bytes) for row in rows(room)] == [(_S.LANDED, whole)]


def test_a_refused_segment_leaves_nothing_behind(
    room: VideoRoom, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = record_artifacts_dir(room.ws.project.workspace_path()) / "video_host"
    with monkeypatch.context() as patched:
        patched.setattr(video_host_files, "free_disk_bytes", lambda _path: DISK_RESERVE_BYTES - 1)
        assert_code(start(room), 507, "disk_full")

    def full(_path: Path, **_kw: Any) -> None:
        raise OSError(28, "No space left on device")

    with monkeypatch.context() as patched:
        patched.setattr(Path, "touch", full)
        assert_code(start(room), 507, "disk_full")
    assert list(root.rglob("*")) == []

    # A folder that a crash left empty isn't a reason to open the project again and again.
    (root / room.sid / "0").mkdir(parents=True)
    opened: list[Path] = []
    monkeypatch.setattr(VideoLandingCycle, "workspace", lambda self: opened.append(self.path))
    run_worker(room)
    assert opened == []


def test_a_write_that_fails_on_a_full_disk_is_said_too(
    room: VideoRoom, monkeypatch: pytest.MonkeyPatch
) -> None:
    start(room)

    def full(_fd: int) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(video_host_files, "SYNC_BYTES", 4)
    monkeypatch.setattr(os, "fsync", full)
    assert grow(room, b"abc").status_code == 200
    assert_code(grow(room, b"def", 3), 507, "disk_full")


def _discard(room: VideoRoom) -> None:
    RecordUploadService(project_of(room)).tombstone_take(room.sid, 0)


def _discarded_listing(room: VideoRoom) -> list[dict[str, Any]]:
    videos = session_videos(project_of(room), room.sid, None, ended=True, tombstoned={0})
    video = videos.by_person.get(HOST_PARTICIPANT_ID)
    return [] if video is None else list(video["unused"])


def _delete_listed(room: VideoRoom) -> None:
    delete_unused_video(ProjectWorkspace.open(room.ws.path), room.sid, HOST_PARTICIPANT_ID)


def _assert_kept_then_deleted(room: VideoRoom, data: bytes) -> None:
    (one,) = _discarded_listing(room)
    path = room.ws.project.workspace_path() / one["file"]
    assert (one["kind"], path.read_bytes()) == ("discarded", data)
    assert status(room) == {"waiting": 0, "on_timeline": 0, "failed": 0, "takes": []}
    _delete_listed(room)
    run_worker(room)
    assert not path.exists()
    assert _discarded_listing(room) == []


def test_a_discarded_take_keeps_the_hosts_video(room: VideoRoom, clip: bytes) -> None:
    record(room, clip)
    command(room, "Stop", 20_000)
    _discard(room)
    assert status(room) == {"waiting": 0, "on_timeline": 0, "failed": 0, "takes": []}
    assert_code(start(room), 409, "take_discarded")
    run_worker(room)
    assert files(room) == []
    assert_code(grow(room, b"x"), 409, "take_discarded")
    _assert_kept_then_deleted(room, clip)


@pytest.mark.parametrize("stopped_after", ["reserve", "install"])
def test_a_discard_while_the_hosts_video_is_taken_up_keeps_it(
    room: VideoRoom, clip: bytes, monkeypatch: pytest.MonkeyPatch, stopped_after: str
) -> None:
    record(room, clip)
    command(room, "Stop", 20_000)
    real = video_host_collect.install_staged

    def discard_now() -> None:
        _discard(room)
        store = cached_video_segment_store(
            sync_db_path(project_of(room)), workspace_ref=project_ref(project_of(room))
        )
        store.mark_take_discarded(room.sid, 0)

    def interrupted(staged: Path, final: Path, sha256: str) -> bool:
        if stopped_after == "reserve":
            discard_now()
        installed = real(staged, final, sha256)
        if stopped_after == "install":
            discard_now()
        return installed

    monkeypatch.setattr(video_host_collect, "install_staged", interrupted)
    run_worker(room)
    _assert_kept_then_deleted(room, clip)


def test_a_discarded_take_keeps_the_hosts_video_that_was_not_checked_yet(
    room: VideoRoom, clip: bytes
) -> None:
    def unreadable(path: Path, *, cancel: Any = None) -> Any:
        raise ProbeUnavailableError("no")

    record(room, clip)
    command(room, "Stop", 20_000)
    run_worker(room, probe=unreadable)
    assert [row.state for row in rows(room)] == ["uploaded"]
    _discard(room)
    run_worker(room)
    _assert_kept_then_deleted(room, clip)


def test_a_discarded_take_keeps_the_hosts_unreadable_video(room: VideoRoom, clip: bytes) -> None:
    broken = clip.replace(b"moov", b"free")
    start(room)
    grow(room, broken)
    command(room, "Stop", 20_000)
    run_worker(room, later_s=21)
    [kept] = (room.ws.project.workspace_path() / "media" / "video_segments").rglob("*.mp4")
    _discard(room)
    run_worker(room)
    assert kept.is_file()
    _assert_kept_then_deleted(room, kept.read_bytes())


def test_a_host_who_declined_their_own_recording_records_no_video(room: VideoRoom) -> None:
    command(room, "Stop", 20_000)
    command(room, "Consent", 25_000, accepted=False)
    command(room, "Start", 30_000)
    assert_code(start(room, take=1), 403, "record_consent_required")
    assert_code(start(room, take=7), 403, "record_consent_required")
    assert files(room) == []


def test_the_end_of_the_take_comes_after_the_room_ended(room: VideoRoom, clip: bytes) -> None:
    start(room)
    command(room, "Stop", 20_000)
    land_audio(room, 0)
    ShareService(ProjectWorkspace.open(room.ws.path)).revoke_room(room.sid)
    ShareService(ProjectWorkspace.open(room.ws.path)).create_record_room(with_video=True)
    assert grow(room, clip).status_code == 200
    assert finish(room, len(clip)).status_code == 200
    assert room.wakes.count == 1
    run_worker(room)
    assert status(room)["on_timeline"] == 1


def test_only_the_host_reaches_these_routes(room: VideoRoom) -> None:
    body = {"take_index": 0, "start_session_sec": 0, "rung_id": "1080p30"}
    done = {"byte_length": 1}
    for headers in ({"X-ShareCut-Relayed": "1"}, room.guests[0].headers):
        for refused in (
            call(room, headers=headers),
            call(room, "POST", json=body, headers=headers),
            call(room, "PUT", "/0/0", params={"offset": 0}, content=b"x", headers=headers),
            call(room, "POST", "/0/0/finish", json=done, headers=headers),
        ):
            assert refused.status_code in {401, 403}
    assert files(room) == []


def test_refusals_have_codes(room: VideoRoom, monkeypatch: pytest.MonkeyPatch) -> None:
    start(room)
    monkeypatch.setattr(video_host_files, "VIDEO_SEGMENT_MAX_BYTES", 3)
    assert_code(grow(room, b"abcd"), 413, "video_segment_too_large")
    known, room.room["session_id"] = room.sid, "rec-unknown"
    assert_code(call(room), 404, "record_session_not_found")
    assert_code(start(room), 404, "record_session_not_found")
    room.room["session_id"] = known
    monkeypatch.setenv("PODCAST_VIDEO", "0")
    assert_code(call(room), 403, "video_disabled")
    assert_code(grow(room, b"a"), 403, "video_disabled")


def _undo(room: VideoRoom) -> None:
    with write_grant(WriteGrantKind.DISPATCHER):
        HistoryService(ProjectWorkspace.open(room.ws.path)).undo()


def _unused(room: VideoRoom) -> list[str]:
    videos = session_videos(project_of(room), room.sid, None, ended=True, tombstoned=set())
    video = videos.by_person.get(HOST_PARTICIPANT_ID)
    return [] if video is None else [one["kind"] for one in video["unused"]]


def test_the_hosts_own_undone_video_is_listed_added_and_deleted(
    room: VideoRoom, clip: bytes
) -> None:
    record(room, clip)
    command(room, "Stop", 20_000)
    land_audio(room, 0)
    run_worker(room)
    assert (status(room)["on_timeline"], _unused(room)) == (1, [])
    _undo(room)
    assert (status(room)["on_timeline"], _unused(room)) == (0, ["not_added"])
    added = add_unused_video(ProjectWorkspace.open(room.ws.path), room.sid, HOST_PARTICIPANT_ID)
    assert [one["result"] for one in added["segments"]] == ["added"]
    assert (status(room)["on_timeline"], _unused(room)) == (1, [])
    _undo(room)
    delete_unused_video(ProjectWorkspace.open(room.ws.path), room.sid, HOST_PARTICIPANT_ID)
    assert status(room) == {"waiting": 0, "on_timeline": 0, "failed": 0, "takes": [0]}
    assert _unused(room) == []


def test_the_hosts_unreadable_video_is_listed_and_can_be_deleted(
    room: VideoRoom, clip: bytes
) -> None:
    start(room)
    grow(room, clip.replace(b"moov", b"free"))
    command(room, "Stop", 20_000)
    run_worker(room, later_s=21)
    root = room.ws.project.workspace_path()
    [kept] = (root / "media" / "video_segments").rglob("*.mp4")
    video = session_videos(project_of(room), room.sid, None, ended=True, tombstoned=set())
    mine = video.by_person[HOST_PARTICIPANT_ID]
    assert ([one["kind"] for one in mine["unused"]], mine["failed_sec"]) == (["unreadable"], 0.0)
    with pytest.raises(CodedValueError) as refused:
        add_unused_video(
            ProjectWorkspace.open(room.ws.path),
            room.sid,
            HOST_PARTICIPANT_ID,
            segments=[(0, 0)],
        )
    assert refused.value.code == "unused_video_not_addable"
    delete_unused_video(ProjectWorkspace.open(room.ws.path), room.sid, HOST_PARTICIPANT_ID)
    assert not kept.exists()
    assert _unused(room) == []

from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from tests.test_review_picture_routes import FP_A, _dist, _seed_camera_episode
from tests.video_fixtures import follow_whole_lane

from podcast_mcp.engines.video_cache import ensure_cache_entry
from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import Shot, load_project, save_project
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.media import VideoProxyService, played_asset, video_proxies
from podcast_mcp.services.media.played_footage import played_spans, segment_spans, still_played
from podcast_mcp.services.media.review_picture_plan import PicturePiece, PicturePlan, PlanFile
from podcast_mcp.services.remote_mcp.limits import reset_host_limiters_for_tests
from podcast_mcp.util import process

pytestmark = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")

SECONDS = 40
CUT_FROM, CUT_TO = 13, 33
FPS = 10
PLAYED = set(range(CUT_FROM)) | set(range(CUT_TO, SECONDS))
HW = VideoEncoderProbe(
    "hw", "h264_videotoolbox", "ok", ("h264_videotoolbox",), ("h264_videotoolbox",), "a" * 64
)
ROLES = ("viewer", "commenter", "editor")


def _mpeg4_stands_in(argv: Sequence[str]) -> None:
    out = list(argv)
    out[out.index("h264_videotoolbox")] = "mpeg4"
    if "-profile:v" in out:
        at = out.index("-profile:v")
        del out[at : at + 2]
    process.run(out, check=True, capture_output=True)


def _ffmpeg(*args: str) -> bytes:
    return subprocess.run(
        ["ffmpeg", "-loglevel", "error", *args], check=True, capture_output=True
    ).stdout


def _paint(target: Path, first_second: int) -> None:
    graph = (
        f"color=black:s=64x36:r={FPS}:d=10,format=yuv420p,"
        f"geq=lum='30+5*({first_second}+floor(T))':cb=128:cr=128"
    )
    _ffmpeg("-f", "lavfi", "-i", graph, "-c:v", "mpeg4", "-q:v", "2", str(target))


def _seconds(media: bytes, tmp_path: Path) -> list[int]:
    clip = tmp_path / "got"
    clip.write_bytes(media)
    raw = _ffmpeg(
        "-i", str(clip), "-vf", "scale=8:8:out_range=tv,format=yuv420p", "-f", "rawvideo", "-"
    )
    frames = (raw[i : i + 64] for i in range(0, len(raw), 96))
    return [round((sum(frame) / 64 - 30) / 5) for frame in frames]


def _cut(project: Path, *, restore: bool = False) -> None:
    proj = load_project(project)
    clip = proj.timeline.clips[0]
    start = clip.source_start
    if restore:
        proj.timeline.clips = [clip.model_copy(update={"source_end": start + SECONDS})]
    else:
        head = clip.model_copy(update={"source_end": start + CUT_FROM})
        tail = clip.model_copy(
            update={"id": "tail", "source_start": start + CUT_TO, "timeline_start": CUT_FROM}
        )
        proj.timeline.clips = [head, tail]
    save_project(proj, project)


@pytest.fixture
def shared(
    minimal_project: Path,
    sample_wav: Path,
    tmp_workspace: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    request: pytest.FixtureRequest,
) -> tuple[ProjectWorkspace, Path, TestClient, dict[str, str]]:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    request.addfinalizer(reset_host_limiters_for_tests)
    reset_host_limiters_for_tests()
    monkeypatch.setattr(VideoProxyService, "_probe", lambda self: HW)
    monkeypatch.setattr(video_proxies, "_default_runner", _mpeg4_stands_in)
    ws = _seed_camera_episode(minimal_project, sample_wav)
    proj = ws.project
    source = next(s for s in proj.sources if s.id == "src_cam_a")
    source.duration_sec = float(SECONDS)
    assert source.video is not None
    source.video = source.video.model_copy(update={"duration_sec": float(SECONDS)})
    follow_whole_lane(proj, offsets={"cm_a": 0.0})
    proj.timeline.program.shots = [Shot(id="sh_1", start=0.0, end=float(SECONDS), cam="cam_a")]
    save_project(proj, minimal_project)
    ws = ProjectWorkspace.open(minimal_project)
    root = VideoProxyService(ws.path.parent).cache_location().cache_root
    entry = ensure_cache_entry(root, FP_A)
    for index in range(SECONDS // 10):
        _paint(entry / "proxies" / "360p" / f"seg_{index:05d}.mp4", index * 10)
    for second in (5, 15, 35):
        still = entry / "stills" / f"still_{second * 1000:010d}.jpg"
        still.write_bytes(b"\xff\xd8" + str(second).encode())
    shares = ShareService(ws)
    version = ReviewService(ws).publish(label="v1")["id"]
    tokens = {
        role: shares.create(
            review_version_id=version,
            capabilities=capabilities_for_role(role),
            follow_latest=True,
        )["token"]
        for role in ROLES
    }
    client = TestClient(create_app(static_dir=_dist(tmp_path)))
    return ws, entry, client, tokens


def _entries(client: TestClient, token: str) -> list[dict[str, Any]]:
    res = client.get(f"/api/review/{token}/project")
    assert res.status_code == 200
    return res.json()["review_picture"]["manifest"]["entries"]


def _segment(client: TestClient, token: str, index: int) -> Any:
    return client.get(f"/api/review/{token}/picture/{FP_A}/proxies/360p/seg_{index:05d}.mp4")


@pytest.mark.parametrize("role", ROLES)
def test_a_link_receives_only_the_footage_that_plays(
    shared: tuple[ProjectWorkspace, Path, TestClient, dict[str, str]],
    tmp_path: Path,
    role: str,
) -> None:
    ws, entry, client, tokens = shared
    token = tokens[role]
    _cut(ws.path)

    sent: set[int] = set()
    for index in range(SECONDS // 10):
        res = _segment(client, token, index)
        if res.status_code == 200:
            frames = _seconds(res.content, tmp_path)
            assert len(frames) == 10 * FPS
            sent |= set(frames)
            head = client.head(
                f"/api/review/{token}/picture/{FP_A}/proxies/360p/seg_{index:05d}.mp4"
            )
            assert int(head.headers["content-length"]) == len(res.content)
    assert sent == PLAYED
    assert _segment(client, token, 2).status_code == 404
    whole = entry / "proxies" / "360p" / "seg_00000.mp4"
    assert _segment(client, token, 0).content == whole.read_bytes()
    partial = _seconds(_segment(client, token, 1).content, tmp_path)
    assert partial == [s for s in (10, 11, 12) for _ in range(FPS)] + [12] * (7 * FPS)
    late = _seconds(_segment(client, token, 3).content, tmp_path)
    assert late == [33] * (4 * FPS) + [s for s in range(34, 40) for _ in range(FPS)]

    for listed in _entries(client, token):
        res = client.get(listed["uri"])
        assert res.status_code == 200, listed
        if listed["tier"] == "full_res_still":
            assert res.content[2:] in (b"5", b"35")
    for second, status in ((5, 200), (15, 404), (35, 200)):
        url = f"/api/review/{token}/picture/{FP_A}/stills/still_{second * 1000:010d}.jpg"
        assert client.get(url).status_code == status, second

    for at_sec, second in ((12.95, 12), (13.0, 33), (19.0, 39)):
        frame = client.get(f"/api/review/{token}/frame", params={"at_sec": at_sec})
        assert frame.status_code == 200
        assert _seconds(frame.content, tmp_path) == [second]


def test_restoring_a_cut_gives_the_footage_back_under_a_new_address(
    shared: tuple[ProjectWorkspace, Path, TestClient, dict[str, str]],
    tmp_path: Path,
) -> None:
    ws, entry, client, tokens = shared
    token = tokens["viewer"]
    original = (entry / "proxies" / "360p" / "seg_00001.mp4").read_bytes()

    def address(index: int) -> tuple[str, str]:
        found = next(
            e
            for e in _entries(client, token)
            if e["tier"] == "proxy_360p" and e["uri"].split("?")[0].endswith(f"_{index:05d}.mp4")
        )
        return found["uri"], found["segmentHash"]

    before = address(1)
    _cut(ws.path)
    cut = address(1)
    assert cut[0] != before[0]
    assert cut[1] != before[1]
    assert client.get(cut[0]).content != original

    _cut(ws.path, restore=True)
    assert address(1) == before
    assert client.get(before[0]).content == original
    assert _segment(client, token, 2).status_code == 200


def test_the_host_keeps_every_preview_whole(
    shared: tuple[ProjectWorkspace, Path, TestClient, dict[str, str]],
) -> None:
    ws, entry, client, tokens = shared
    original = {p.name: p.read_bytes() for p in (entry / "proxies" / "360p").glob("*.mp4")}
    _cut(ws.path)
    for index in range(SECONDS // 10):
        _segment(client, tokens["viewer"], index)
    assert {p.name: p.read_bytes() for p in (entry / "proxies" / "360p").glob("*.mp4")} == original


def _keep(project: Path, *ranges: tuple[int, int]) -> None:
    proj = load_project(project)
    clip = proj.timeline.clips[0]
    start = clip.source_start
    at = 0
    clips = []
    for number, (first, stop) in enumerate(ranges):
        clips.append(
            clip.model_copy(
                update={
                    "id": f"keep{number}",
                    "source_start": start + first,
                    "source_end": start + stop,
                    "timeline_start": at,
                }
            )
        )
        at += stop - first
    proj.timeline.clips = clips
    save_project(proj, project)


def _copies(entry: Path) -> Path:
    folder = entry / "proxies" / "360p" / "played"
    folder.mkdir(exist_ok=True)
    return folder


def _renders(monkeypatch: pytest.MonkeyPatch, runner: Any) -> list[Sequence[str]]:
    seen: list[Sequence[str]] = []

    def record(argv: Sequence[str]) -> None:
        seen.append(argv)
        runner(argv)

    monkeypatch.setattr(video_proxies, "_default_runner", record)
    return seen


def _breaks(argv: Sequence[str]) -> None:
    raise process.CalledProcessError(1, list(argv))


Shared = tuple[ProjectWorkspace, Path, TestClient, dict[str, str]]


def test_a_copy_another_request_holds_open_does_not_fail_the_guest(
    shared: Shared, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws, entry, client, tokens = shared
    _cut(ws.path)
    held = [_copies(entry) / f"seg_00001-old{n}.mp4" for n in range(10)]
    for path in held:
        path.write_bytes(b"old")
    unlink = Path.unlink

    def refuse(path: Path, missing_ok: bool = False) -> None:
        if path in held:
            raise PermissionError(13, "in use", str(path))
        unlink(path, missing_ok=missing_ok)

    monkeypatch.setattr(Path, "unlink", refuse)
    assert _segment(client, tokens["viewer"], 1).status_code == 200


def test_a_copy_evicted_while_pruning_does_not_fail_the_guest(shared: Shared) -> None:
    ws, entry, client, tokens = shared
    _cut(ws.path)
    (_copies(entry) / "seg_00001-gone.mp4").symlink_to(entry / "nowhere")
    assert _segment(client, tokens["viewer"], 1).status_code == 200


def test_a_new_copy_evicted_before_it_is_sent_is_not_found(
    shared: Shared, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws, _entry, client, tokens = shared
    _cut(ws.path)
    publish = video_proxies.publish_completed_file

    def evicted(temp: Path, dest: Path) -> Path:
        publish(temp, dest)
        dest.unlink()
        return dest

    monkeypatch.setattr(played_asset, "_run_and_publish", _publishing(evicted))
    assert _segment(client, tokens["viewer"], 1).status_code == 404


def _publishing(publish: Any) -> Any:
    real = played_asset._run_and_publish

    def run(runner: Any, argv: Any, temp: Path, dest: Path, cap: int | None) -> Any:
        return real(runner, argv, temp, dest, cap, publish_fn=publish)

    return run


@pytest.mark.parametrize("broken", ["encoder_missing", "encode_fails", "probe_fails"])
def test_footage_that_cannot_be_cut_is_never_sent_whole(
    shared: Shared, monkeypatch: pytest.MonkeyPatch, broken: str
) -> None:
    ws, entry, client, tokens = shared
    _cut(ws.path)
    if broken == "encoder_missing":
        none = VideoEncoderProbe("none", None, "missing", (), (), "b" * 64)
        monkeypatch.setattr(VideoProxyService, "_probe", lambda self: none)
    elif broken == "encode_fails":
        monkeypatch.setattr(video_proxies, "_default_runner", _breaks)
    else:
        (entry / "proxies" / "360p" / "seg_00001.mp4").write_bytes(b"not a video")
    res = _segment(client, tokens["viewer"], 1)
    assert res.status_code == 404
    assert res.content != (entry / "proxies" / "360p" / "seg_00001.mp4").read_bytes()


def test_a_failed_cut_waits_before_it_is_tried_again(
    shared: Shared, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws, _entry, client, tokens = shared
    _cut(ws.path)
    seen = _renders(monkeypatch, _breaks)
    for _ in range(3):
        assert _segment(client, tokens["viewer"], 1).status_code == 404
    assert len(seen) == 1
    later = time.monotonic() + 3600
    monkeypatch.setattr(time, "monotonic", lambda: later)
    assert _segment(client, tokens["viewer"], 1).status_code == 404
    assert len(seen) == 2


@pytest.mark.parametrize(("indexes", "renders"), [((1, 1, 1, 1), 1), ((0, 1, 2, 3), 4)])
def test_cuts_render_once_each_and_only_a_few_at_a_time(
    shared: Shared,
    monkeypatch: pytest.MonkeyPatch,
    indexes: tuple[int, ...],
    renders: int,
) -> None:
    ws, _entry, client, tokens = shared
    _keep(ws.path, (2, 8), (12, 18), (22, 28), (32, 38))
    guard = threading.Condition()
    running: list[int] = [0]
    peak: list[int] = [0]

    def slow(argv: Sequence[str]) -> None:
        with guard:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
            guard.notify_all()
            guard.wait_for(lambda: running[0] > 2, timeout=1)
        try:
            _mpeg4_stands_in(argv)
        finally:
            with guard:
                running[0] -= 1

    seen = _renders(monkeypatch, slow)
    with ThreadPoolExecutor(4) as pool:
        found = list(pool.map(lambda i: _segment(client, tokens["viewer"], i), indexes))
    assert [res.status_code for res in found] == [200] * 4
    assert len(seen) == renders
    assert peak[0] == min(2, renders)


def test_what_a_killed_render_left_is_removed(shared: Shared) -> None:
    ws, entry, client, tokens = shared
    _cut(ws.path)
    stale = _copies(entry) / "part-seg_00003-dead-1-1.mp4"
    live = _copies(entry) / "part-seg_00003-live-2-2.mp4"
    for path in (stale, live):
        path.write_bytes(b"half")
    old = time.time() - 2 * 60 * 60
    os.utime(stale, (old, old))
    assert _segment(client, tokens["viewer"], 1).status_code == 200
    assert not stale.exists()
    assert live.exists()


def test_only_the_newest_cuts_of_a_segment_are_kept(shared: Shared) -> None:
    ws, entry, client, tokens = shared
    for kept in range(11, 20):
        _keep(ws.path, (0, kept), (30, SECONDS))
        assert _segment(client, tokens["viewer"], 1).status_code == 200
    assert len(list(_copies(entry).glob("seg_00001-*.mp4"))) == 8


def test_two_different_cuts_get_different_addresses_and_footage(
    shared: Shared, tmp_path: Path
) -> None:
    ws, _entry, client, tokens = shared
    found = []
    for kept in (13, 16):
        _keep(ws.path, (0, kept), (33, SECONDS))
        uri = next(
            e["uri"]
            for e in _entries(client, tokens["viewer"])
            if e["tier"] == "proxy_360p" and "_00001." in e["uri"]
        )
        found.append((uri, _seconds(client.get(uri).content, tmp_path)))
    assert found[0][0] != found[1][0]
    assert max(found[0][1]) == 12
    assert max(found[1][1]) == 15


def test_one_camera_file_does_not_show_what_another_plays() -> None:
    plan = PicturePlan(
        files={"a": PlanFile("fp_a", 40.0), "b": PlanFile("fp_b", 40.0)},
        shape="16:9",
        pieces=(
            PicturePiece(0.0, 5.0, "cam", "a", 0.0, 1.0),
            PicturePiece(5.0, 10.0, "cam", "b", 20.0, 1.0),
        ),
    )
    assert played_spans(plan, "fp_a") == ((0.0, 5.0),)
    assert played_spans(plan, "fp_b") == ((20.0, 25.0),)


def test_a_frame_held_on_a_segment_boundary_is_served() -> None:
    plan = PicturePlan(
        files={"a": PlanFile("fp_a", 40.0)},
        shape="16:9",
        pieces=(PicturePiece(0.0, 5.0, "cam", "a", 8.0, 0.0),),
    )
    spans = played_spans(plan, "fp_a")
    assert still_played(spans, 8.0)
    assert segment_spans(spans, 8.0, 12.0)
    assert not segment_spans(spans, 4.0, 8.0)


def test_a_still_on_a_cut_edge_follows_the_side_that_plays(shared: Shared) -> None:
    ws, entry, client, tokens = shared
    for second in (CUT_FROM, CUT_TO):
        (entry / "stills" / f"still_{second * 1000:010d}.jpg").write_bytes(b"\xff\xd8x")
    _cut(ws.path)
    for second, status in ((CUT_FROM, 404), (CUT_TO, 200)):
        url = f"/api/review/{tokens['viewer']}/picture/{FP_A}/stills/still_{second * 1000:010d}.jpg"
        assert client.get(url).status_code == status, second


@pytest.mark.parametrize("linked", ["folder", "copy"])
def test_a_link_planted_among_the_copies_is_refused(
    shared: Shared, tmp_path: Path, linked: str
) -> None:
    ws, entry, client, tokens = shared
    _cut(ws.path)
    whole = entry / "proxies" / "360p" / "seg_00001.mp4"
    outside = tmp_path / "outside"
    outside.mkdir()
    if linked == "folder":
        (entry / "proxies" / "360p" / "played").symlink_to(outside)
    else:
        assert _segment(client, tokens["viewer"], 1).status_code == 200
        copy = next(_copies(entry).glob("seg_00001-*.mp4"))
        copy.unlink()
        copy.symlink_to(whole)
    res = _segment(client, tokens["viewer"], 1)
    assert 400 <= res.status_code < 500
    assert res.content != whole.read_bytes()
    assert list(outside.iterdir()) == []

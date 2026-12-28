"""What lies over the cameras of a review link: b-roll, stills, name titles and captions (#6044)."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor, as_completed
from itertools import islice
from pathlib import Path
from queue import Queue
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from tests.test_guest_played_footage import HW, _mpeg4_stands_in
from tests.test_review_picture_routes import _dist
from tests.test_shown_frame import _colour, _paint
from tests.test_video_grid_gaps import _BLUE, _LENGTH, _RED, _WHOLE, _episode, _write_color
from tests.test_video_overlay_pictures import _pixels
from tests.text_ffmpeg import needs_text_ffmpeg

from podcast_mcp.gui.routes import review_picture
from podcast_mcp.gui.server import create_app
from podcast_mcp.models import (
    ClipMuteRegion,
    FrameBox,
    Overlay,
    Shot,
    SourceRecording,
    Transcript,
    TranscriptWord,
    VideoStreamInfo,
    save_project,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.collaboration.review import ReviewService
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_pause import set_share_paused
from podcast_mcp.services.collaboration.tunnel_http import relayed_headers
from podcast_mcp.services.media import (
    PicturePlan,
    VideoProxyService,
    draw_shown_frame,
    plan_review_picture,
    played_asset,
    review_picture_drawn,
    review_picture_kept,
    video_proxies,
)
from podcast_mcp.services.media._video_file_check import file_quick_fp
from podcast_mcp.services.media.review_picture_plan import moment_shown_at
from podcast_mcp.services.remote_mcp.limits import (
    get_host_limiters,
    reset_host_limiters_for_tests,
)

_SECRETS = ("cutword", "mutedword", "struckword", "clip-from-anna", "logo", "raw/")


@pytest.fixture
def ws(tmp_path: Path, tmp_workspace: Any, monkeypatch: pytest.MonkeyPatch) -> ProjectWorkspace:
    """Six seconds of one camera, with b-roll, a logo and a title, and captions on."""
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        pytest.skip("needs ffmpeg")
    root = tmp_path / "ep"
    ws = _episode(root, _WHOLE, [Shot(id="s1", start=0.0, end=_LENGTH, cam="a")])
    _write_color(ffmpeg, root / "raw" / "clip-from-anna.mp4", _BLUE, 12.0)
    _write_color(ffmpeg, root / "raw" / "never.mp4", _RED, 3.0)
    logo = root / "raw" / "logo.png"
    _write_color(ffmpeg, root / "raw" / "logo.mp4", _RED, 0.1)
    VideoProxyService(root).encoding_tools()[2](
        [ffmpeg, "-v", "error", "-i", str(root / "raw" / "logo.mp4"), "-frames:v", "1", str(logo)]
    )
    project = ws.project
    stream = {"codec": "mpeg4", "width": 320, "height": 180, "fps_num": 30, "fps_den": 1}
    project.sources += [
        SourceRecording(
            id="cutaway",
            label="clip-from-anna",
            path="raw/clip-from-anna.mp4",
            duration_sec=12.0,
            video=VideoStreamInfo(**stream, duration_sec=12.0),
        ),
        SourceRecording(id="logo", path="raw/logo.png"),
        SourceRecording(id="never", path="raw/never.mp4", duration_sec=3.0),
    ]
    crop = {"16:9": FrameBox(aspect="16:9", cx=0.25, zoom=2.0)}
    project.timeline.program.overlays = [
        Overlay(id="title", kind="lower_third", start=0.0, end=2.0, ref="host", name="Alice"),
        Overlay(id="logo", kind="still", start=1.0, end=60.0, ref="logo", z=1),
        Overlay(
            id="cutaway",
            kind="broll",
            start=3.0,
            end=5.0,
            ref="cutaway",
            source_start=9.0,
            framing=crop,
        ),
        Overlay(id="late", kind="still", start=30.0, end=40.0, ref="logo"),
    ]
    project.timeline.program.captions.enabled = True
    (clip,) = project.timeline.clips
    clip.source_end = 5.5
    clip.mute_regions = [ClipMuteRegion(start_s=3.0, end_s=3.6)]
    clip2 = clip.model_copy(update={"id": "c2", "source_start": 5.9, "source_end": 6.0})
    clip2 = clip2.model_copy(update={"timeline_start": 5.5, "mute_regions": []})
    project.timeline.clips = [clip, clip2]
    project.timeline.duration_sec = 5.6
    project.transcript_data.per_track = [
        Transcript(
            track_id="host",
            source_id="lead",
            words=[
                TranscriptWord(text="Hello", start=0.2, end=0.6),
                TranscriptWord(text="struckword", start=1.0, end=1.4, ignored=True),
                TranscriptWord(text="there", start=1.6, end=2.0),
                TranscriptWord(text="mutedword", start=3.1, end=3.5),
                TranscriptWord(text="cutword", start=5.55, end=5.85),
            ],
        )
    ]
    save_project(project, ws.path)
    return ProjectWorkspace.open(ws.path)


def _links(ws: ProjectWorkspace) -> dict[str, str]:
    premix = ws.path.parent / "artifacts" / "premix.wav"
    premix.parent.mkdir(exist_ok=True)
    shutil.copy(ws.path.parent / "raw" / "lead.wav", premix)
    version = ReviewService(ws).publish(label="Cut 1")["id"]
    shares = ShareService(ws)
    links = {
        name: str(shares.create(review_version_id=version, follow_latest=live)["token"])
        for name, live in (("live", True), ("published", False), ("paused", True))
    }
    set_share_paused(ws, links["paused"], paused=True)
    return links


@pytest.fixture
def encoder(monkeypatch: pytest.MonkeyPatch) -> None:
    """Previews are cut here too on a computer that has no encoder for them."""
    monkeypatch.setattr(VideoProxyService, "_probe", lambda self: HW)
    monkeypatch.setattr(video_proxies, "_default_runner", _mpeg4_stands_in)


def _previews(ws: ProjectWorkspace) -> str:
    """The camera's preview and both files of the b-roll, of which the show plays 9 to 11 s."""
    root = VideoProxyService(ws.path.parent).cache_location().cache_root
    fp = file_quick_fp(ws.path.parent / "raw" / "clip-from-anna.mp4")
    camera = ws.project.source_by_id("a0")
    assert camera is not None and camera.storage is not None and camera.storage.quick_fp
    for name, segments in ((fp, 2), (camera.storage.quick_fp, 1)):
        folder = root / name / "proxies" / "360p"
        folder.mkdir(parents=True)
        for index in range(segments):
            (folder / f"seg_{index:05d}.mp4").write_bytes(f"whole {index}".encode())
    return fp


def _manifest(client: TestClient, token: str) -> dict[str, Any]:
    answer = client.get(f"/api/review/{token}/project")
    assert answer.status_code == 200
    picture = json.dumps(answer.json()["review_picture"])
    assert not [secret for secret in _SECRETS if secret in picture]
    manifest: dict[str, Any] = answer.json()["review_picture"]["manifest"]
    return manifest


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    return TestClient(create_app(static_dir=_dist(tmp_path)))


def test_a_link_lists_only_what_the_show_plays_over_the_cameras(
    ws: ProjectWorkspace, client: TestClient
) -> None:
    fp = _previews(ws)
    for token in _links(ws).values():
        manifest = _manifest(client, token)
        title, logo, broll = manifest["layers"]
        assert (title["kind"], title["name"], title["startSec"], title["endSec"]) == (
            "lower_third",
            "Alice",
            0.0,
            2.0,
        )
        # The show is 5.6 s long: the logo ends with it, and the one after it is not there.
        assert (logo["kind"], logo["row"], logo["endSec"]) == ("still", 1, 5.6)
        assert (broll["kind"], broll["startSec"], broll["endSec"]) == ("broll", 3.0, 5.0)
        assert {k: broll["clip"][k] for k in ("width", "height", "cx", "zoom")} == {
            "width": 320,
            "height": 180,
            "cx": 0.25,
            "zoom": 2.0,
        }
        files = [e for e in manifest["entries"] if e["cameraId"] == broll["key"]]
        assert [(e["startSec"], e["endSec"], e.get("mediaStartSec", 0.0)) for e in files] == [
            (3.0, 4.0, 9.0),
            (4.0, 5.0, 0.0),
        ]
        assert all(f"/picture/{fp}/" in e["uri"] for e in files)
        assert manifest["frames"][0]["tiles"][0]["cameraId"] == "a"


def test_captions_hold_only_words_that_the_show_plays_and_the_guest_may_read(
    ws: ProjectWorkspace, client: TestClient
) -> None:
    _previews(ws)
    links = _links(ws)
    for token in links.values():
        captions = _manifest(client, token)["captions"]
        assert " ".join(line for cue in captions for line in cue["lines"]) == "Hello there"

    # A link without the words has no picture either.
    silent = ShareService(ws).create(
        review_version_id=ReviewService(ws).list_versions()[0]["id"], capabilities=["play"]
    )["token"]
    assert client.get(f"/api/review/{silent}/project").json()["review_picture"] is None
    key = captions[0]["key"]
    assert client.get(f"/api/review/{silent}/caption/{key}").status_code == 403

    # The live link follows a cut. The published and the paused one keep what they had.
    project = ws.project
    project.transcript_data.per_track[0].words[0].ignored = True
    save_project(project, ws.path)
    words = {
        name: [line for cue in _manifest(client, token)["captions"] for line in cue["lines"]]
        for name, token in links.items()
    }
    both = ["Hello", "there"]
    assert words == {"live": ["there"], "published": both, "paused": both}
    assert client.get(f"/api/review/{links['live']}/caption/{key}").status_code == 404

    project.timeline.program.captions.enabled = False
    save_project(project, ws.path)
    assert "captions" not in _manifest(client, links["live"])


@needs_text_ffmpeg
def test_a_guest_gets_each_picture_as_an_export_draws_it(
    ws: ProjectWorkspace, client: TestClient
) -> None:
    _previews(ws)
    links = _links(ws)
    manifest = _manifest(client, links["published"])
    title, logo, broll = manifest["layers"]
    caption = manifest["captions"][0]

    # The edit loses them all. The published version still has its own.
    project = ws.project
    project.timeline.program.overlays = []
    project.timeline.program.captions.enabled = False
    save_project(project, ws.path)
    assert "layers" not in _manifest(client, links["live"])

    def picture(link: str, path: str, **params: float) -> np.ndarray | int:
        answer = client.get(f"/api/review/{links[link]}/{path}", params=params)
        if answer.status_code != 200:
            assert str(ws.path.parent) not in answer.text and "anna" not in answer.text
            return answer.status_code
        assert answer.headers["content-type"] == "image/png"
        assert answer.headers["cache-control"] == "private, max-age=300"
        return _pixels(answer.content)

    # Another file under the same name is not what was published.
    raw = ws.path.parent / "raw"
    drawn = (raw / "logo.png").read_bytes()
    shutil.copy(raw / "never.mp4", raw / "logo.png")
    assert picture("published", f"over/{logo['key']}") == 404
    (raw / "logo.png").write_bytes(drawn)

    for link in ("published", "paused"):
        name = picture(link, f"over/{title['key']}")
        words = picture(link, f"caption/{caption['key']}")
        assert not isinstance(name, int) and not isinstance(words, int)
        # Only their own place is drawn on, and the rest is see-through.
        assert name[:, :, 3].any() and not name[:600, :, 3].any()
        assert words[:, :, 3].any() and not words[:600, :, 3].any()
        still = picture(link, f"over/{logo['key']}")
        assert not isinstance(still, int) and still[540, 960, 0] > 200
    for layer in (title, logo, broll):
        assert picture("live", f"over/{layer['key']}") == 404
    for path in ("over/late", "over/logo", "over/..", f"caption/{title['key']}"):
        assert picture("published", path) == 404

    # Drawn once, it is what was published whatever becomes of the file.
    (raw / "logo.png").unlink()
    assert not isinstance(picture("published", f"over/{logo['key']}"), int)


def test_a_guest_gets_broll_only_as_far_as_the_show_plays_it(
    ws: ProjectWorkspace, client: TestClient
) -> None:
    fp = _previews(ws)
    links = _links(ws)
    raw = ws.path.parent / "raw"
    for token in links.values():
        for index in (0, 1):
            url = f"/api/review/{token}/picture/{fp}/proxies/360p/seg_{index:05d}.mp4"
            # It has to be cut first, and what is no video can't be: it is never sent whole.
            answer = client.get(url)
            assert answer.status_code == 404 and b"whole" not in answer.content
        unshown = file_quick_fp(raw / "never.mp4")
        url = f"/api/review/{token}/picture/{unshown}/proxies/360p/seg_00000.mp4"
        assert client.get(url).status_code == 404

    # Its previews stay for the published link once the show has it no more.
    project = ws.project
    project.timeline.program.overlays = []
    save_project(project, ws.path)
    assert fp in ReviewService(ProjectWorkspace.open(ws.path)).shared_picture_files()


def test_the_picture_beside_a_comment_shows_the_broll_on_screen(
    ws: ProjectWorkspace, client: TestClient, encoder: None
) -> None:
    fp = _previews(ws)
    cache = VideoProxyService(ws.path.parent).cache_location().cache_root
    ffmpeg = shutil.which("ffmpeg")
    assert ffmpeg is not None
    for segment in cache.glob("*/proxies/360p/seg_*.mp4"):
        _write_color(ffmpeg, segment, _BLUE if fp in segment.parts else _RED, 10.0)
    links = _links(ws)
    whole_show = plan_review_picture(ws.project)
    for at_sec, channel in ((2.0, 0), (3.5, 2), (4.5, 2), (5.2, 0)):
        pictures = [draw_shown_frame(ws.project, ws.path.parent, at_sec)]
        pictures += [draw_shown_frame(whole_show, ws.path.parent, at_sec)]
        for token in links.values():
            answer = client.get(f"/api/review/{token}/frame", params={"at_sec": at_sec})
            assert answer.status_code == 200
            pictures.append(answer.content)
        for picture in pictures:
            assert _colour(picture) == channel, at_sec


def test_a_link_has_no_overlays_without_video_or_for_listening(
    ws: ProjectWorkspace, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _previews(ws)
    token = _links(ws)["live"]
    key = _manifest(client, token)["layers"][0]["key"]
    listen = ShareService(ws).create(
        review_version_id=ReviewService(ws).list_versions()[0]["id"], capabilities=["play"]
    )["token"]
    assert client.get(f"/api/review/{listen}/over/{key}").status_code == 403
    assert client.get(f"/api/review/nope/over/{key}").status_code == 404
    monkeypatch.setenv("PODCAST_VIDEO", "0")
    assert client.get(f"/api/review/{token}/over/{key}").status_code == 403


def test_a_stored_plan_keeps_what_lies_over_the_show(ws: ProjectWorkspace) -> None:
    plan = plan_review_picture(ws.project, captions=True)
    stored = json.loads(json.dumps(plan.to_json()))
    read = PicturePlan.from_json(stored)
    assert plan.over is not None and read.over is not None
    assert read.over.layers("16:9") == plan.over.layers("16:9")
    assert (read.over.cues, read.over.stills) == (plan.over.cues, plan.over.stills)
    assert read.pieces == plan.pieces
    # A version published before this shows its cameras alone.
    del stored["over"]
    assert PicturePlan.from_json(stored).over is None


@pytest.fixture
def limits(request: pytest.FixtureRequest) -> None:
    request.addfinalizer(reset_host_limiters_for_tests)
    reset_host_limiters_for_tests()


def _broll_preview(ws: ProjectWorkspace) -> str:
    """B-roll in two previews. The show plays 9 to 11 s of it: red, blue from 10 s, then green."""
    fp = _previews(ws)
    folder = VideoProxyService(ws.path.parent).cache_location().cache_root / fp / "proxies/360p"
    size = "s=640x360:r=30"
    halves = f"color=blue:{size}:d=1[a];color=lime:{size}:d=1[b];[a][b]concat"
    _repaint(folder / "seg_00000.mp4", f"color=red:{size}:d=10")
    _repaint(folder / "seg_00001.mp4", halves)
    return fp


def _repaint(segment: Path, scenes: str) -> None:
    segment.unlink()
    _paint(segment, scenes)


def _broll_url(client: TestClient, token: str) -> str:
    (key,) = [row["key"] for row in _manifest(client, token)["layers"] if row["kind"] == "broll"]
    return f"/api/review/{token}/over/{key}"


def _counted(
    monkeypatch: pytest.MonkeyPatch, name: str, *, first: Callable[[], object] = lambda: None
) -> list[threading.Thread]:
    """One entry for each time that the host draws with *name*, which waits for *first*."""
    calls: list[threading.Thread] = []
    draw: Callable[..., bytes] = getattr(review_picture_drawn, name)

    def counted(*args: Any, **kwargs: Any) -> bytes:
        calls.append(threading.current_thread())
        first()
        return draw(*args, **kwargs)

    monkeypatch.setattr(review_picture_drawn, name, counted)
    return calls


def test_a_frame_of_broll_comes_from_its_preview_as_a_small_jpeg(
    ws: ProjectWorkspace, client: TestClient
) -> None:
    _broll_preview(ws)
    links = _links(ws)
    urls = {name: _broll_url(client, token) for name, token in links.items()}
    # The original isn't read. A published link shows what it was published with.
    (ws.path.parent / "raw" / "clip-from-anna.mp4").unlink()
    red, green, blue = 0, 1, 2
    for name in ("published", "paused"):
        for at_sec, colour in ((0.0, red), (0.5, red), (1.5, blue), (2.0, blue), (500.0, blue)):
            answer = client.get(urls[name], params={"at_sec": at_sec})
            assert (answer.status_code, answer.headers["content-type"]) == (200, "image/jpeg")
            assert len(answer.content) < 100_000
            # The next frame of the file is green, and the show never plays it.
            assert _colour(answer.content) == colour != green, at_sec
            size = ["-show_entries", "stream=width,height", "-of", "csv=p=0", "-"]
            probe = subprocess.run(
                ["ffprobe", "-v", "error", *size], input=answer.content, capture_output=True
            )
            assert probe.stdout.decode().strip().strip(",") == "960,540"


def test_one_drawing_serves_everybody_who_asks(
    ws: ProjectWorkspace, client: TestClient, monkeypatch: pytest.MonkeyPatch, limits: None
) -> None:
    fp = _broll_preview(ws)
    links = _links(ws)
    urls = [_broll_url(client, token) for token in links.values()]
    asked = threading.Semaphore(0)
    look_up = review_picture_kept._kept_at

    def looked_up(*args: Any) -> Path | None:
        asked.release()
        return look_up(*args)

    def once_all_have_asked() -> None:
        for _ in range(6):
            assert asked.acquire(timeout=20)

    monkeypatch.setattr(review_picture_kept, "_kept_at", looked_up)
    drawn = _counted(monkeypatch, "draw_tiles", first=once_all_have_asked)
    with ThreadPoolExecutor(6) as guests:
        answers = list(guests.map(client.get, urls * 2))
    assert [answer.status_code for answer in answers] == [200] * 6
    assert len(drawn) == 1
    asked.release(6)
    assert client.get(urls[0], params={"at_sec": 1.5}).status_code == 200
    assert len(drawn) == 2

    # It lies beside a file of the link, so it stays while the link needs that and goes with it.
    previews = VideoProxyService(ws.path.parent)
    root = previews.cache_location().cache_root
    linked = ReviewService(ws).shared_picture_files()
    kept = {path.relative_to(root).parts[0] for path in root.glob("*/stills/over/*")}
    assert len(kept) == 1 and kept <= linked and fp in linked
    previews.evict_video_cache(target_bytes=0, active_quick_fps=linked)
    assert client.get(urls[1]).status_code == 200 and len(drawn) == 2
    previews.evict_video_cache(target_bytes=0)
    assert not list(root.glob("*/stills/over/*"))


def test_the_oldest_drawings_make_room_for_new_ones(
    ws: ProjectWorkspace, client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    _broll_preview(ws)
    url = _broll_url(client, _links(ws)["published"])
    first = client.get(url).content
    monkeypatch.setattr(review_picture_kept, "_KEPT_BYTES", int(len(first) * 2.5))
    for at_sec in (0.2, 0.4, 0.6):
        assert client.get(url, params={"at_sec": at_sec}).status_code == 200
        assert client.get(url).content == first
    root = VideoProxyService(ws.path.parent).cache_location().cache_root
    kept = list(root.glob("*/stills/over/*"))
    # The one that is asked for all the time stays.
    assert len(kept) == 2 and first in [path.read_bytes() for path in kept]


def test_past_its_traffic_a_link_gets_one_frame_of_broll_and_none_is_drawn_for_a_playhead(
    ws: ProjectWorkspace, client: TestClient, monkeypatch: pytest.MonkeyPatch, limits: None
) -> None:
    _broll_preview(ws)
    links = _links(ws)
    drawn = _counted(monkeypatch, "draw_tiles")
    month = relayed_headers({}, video_spent=True)
    get_host_limiters().review_picture_bytes.charge(links["published"], 6e9)
    for name, headers, bucket in (
        ("published", {}, "review_picture_bytes"),
        ("live", month, "relay_video_month"),
    ):
        url = _broll_url(client, links[name])
        before = len(drawn)
        refused = client.get(url, params={"at_sec": 1.5}, headers=headers)
        assert (refused.status_code, refused.json()["detail"]["bucket"]) == (429, bucket)
        assert int(refused.headers["retry-after"]) >= 1
        assert len(drawn) == before
        assert client.get(url, headers=headers).status_code == 200
    assert client.get(url, params={"at_sec": 1.5}).status_code == 200, "straight from here"


def _overlays(ws: ProjectWorkspace, *overlays: Overlay) -> PicturePlan:
    ws.project.timeline.program.overlays = list(overlays)
    return plan_review_picture(ws.project)


def _shown(plan: PicturePlan, camera_id: str) -> list[tuple[float, float, float]]:
    return [
        (round(piece.start, 3), round(piece.end, 3), round(piece.file_start, 3))
        for piece in plan.pieces
        if piece.camera_id == camera_id
    ]


def _over(name: str, start: float, end: float, **more: Any) -> Overlay:
    ref = {"broll": "cutaway", "still": "logo"}[more.setdefault("kind", "broll")]
    return Overlay(id=name, start=start, end=end, ref=ref, **more)


def test_what_broll_hides_is_not_in_the_picture_of_a_link(ws: ProjectWorkspace) -> None:
    whole_frame = {"16:9": FrameBox(aspect="16:9", whole=True)}
    title = Overlay(id="t", kind="lower_third", start=1.0, end=3.0, ref="host", name="A")
    for overlay in (_over("cut", 1.0, 3.0), _over("cut", 1.0, 3.0, framing=whole_frame)):
        plan = _overlays(ws, overlay, title)
        assert _shown(plan, "a") == [(0.0, 1.0, 0.0), (3.0, 5.5, 3.0), (5.5, 5.6, 5.9)]
        assert plan.over is not None and len(plan.over.layers("16:9")) == 2, "titles lie over all"
    # A still can be a logo, and no still has a preview, so the camera stays under it.
    assert _shown(_overlays(ws, _over("logo", 1.0, 3.0, kind="still")), "a")[0] == (0.0, 5.5, 0.0)
    # So can b-roll that was made to be seen through.
    clip = ws.project.source_by_id("cutaway")
    assert clip is not None and clip.video is not None
    clip.video.pix_fmt = "yuva444p12le"
    assert _shown(_overlays(ws, _over("cut", 1.0, 3.0)), "a")[0] == (0.0, 5.5, 0.0)
    clip.video.pix_fmt = "yuv420p"

    # The upper b-roll hides the lower one and stills between them, whichever starts first.
    low, high = _over("low", 1.0, 3.0), _over("high", 2.0, 4.0, z=2, source_start=6.0)
    plan = _overlays(ws, high, low, _over("logo", 2.0, 3.0, kind="still", z=1))
    assert plan.over is not None
    keys = {layer.overlay.id: layer.key for layer in plan.over.layers("16:9")}
    assert set(keys) == {"high", "low"}
    assert _shown(plan, keys["low"]) == [(1.0, 2.0, 0.0)]
    assert _shown(plan, keys["high"]) == [(2.0, 4.0, 6.0)]
    assert _shown(plan, "a")[:2] == [(0.0, 1.0, 0.0), (4.0, 5.5, 4.0)]
    upside_down = [low.model_copy(update={"z": 3}), high]
    plan = _overlays(ws, *upside_down)
    assert _shown(plan, keys["low"]) == [(1.0, 3.0, 0.0)]
    assert _shown(plan, keys["high"]) == [(3.0, 4.0, 7.0)]


def test_a_guest_cannot_get_a_camera_that_broll_hides(
    ws: ProjectWorkspace, client: TestClient
) -> None:
    clip = _broll_preview(ws)
    camera = ws.project.source_by_id("a0")
    assert camera is not None and camera.storage is not None
    url = f"picture/{camera.storage.quick_fp}/proxies/360p/seg_00000.mp4"
    _overlays(ws, _over("cut", 0.0, 60.0))
    save_project(ws.project, ws.path)
    for token in _links(ws).values():
        manifest = _manifest(client, token)
        assert {entry["cameraId"] for entry in manifest["entries"]} == {
            manifest["layers"][0]["key"]
        }
        assert client.get(f"/api/review/{token}/{url}").status_code == 404
    assert ReviewService(ws).shared_picture_files() == {clip}


def test_no_picture_shows_the_camera_under_broll_that_cannot_be_read(
    ws: ProjectWorkspace, client: TestClient, encoder: None
) -> None:
    fp = _broll_preview(ws)
    camera = ws.project.source_by_id("a0")
    assert camera is not None and camera.storage is not None and camera.storage.quick_fp
    root = VideoProxyService(ws.path.parent).cache_location().cache_root
    _repaint(root / camera.storage.quick_fp / "proxies/360p/seg_00000.mp4", "color=lime:d=6")
    token = _links(ws)["live"]
    frame = f"/api/review/{token}/frame"
    assert client.get(frame, params={"at_sec": 2.9}).status_code == 200
    shutil.rmtree(root / fp)
    for at_sec in (3.0, 4.0, 4.99):
        assert client.get(frame, params={"at_sec": at_sec}).status_code == 404

    # Without its file it still says that it hides the camera, and has no picture.
    (ws.path.parent / "raw" / "clip-from-anna.mp4").unlink()
    broll = _manifest(client, token)["layers"][2]
    assert (broll["kind"], "clip" in broll) == ("broll", False)
    assert client.get(f"/api/review/{token}/over/{broll['key']}").status_code == 404
    assert _shown(plan_review_picture(ws.project), "a")[:2] == [(0.0, 3.0, 0.0), (5.0, 5.5, 5.0)]
    moment = moment_shown_at(ws.project, 3.0)
    assert moment.clip is not None and moment.clip.file is None
    assert all(tile.file is None for tile in moment.tiles)


def _see_through_broll(ws: ProjectWorkspace) -> Path:
    """B-roll whose left half shows red, and blue from 10 s on, over a green camera."""
    _broll_preview(ws)
    camera = ws.project.source_by_id("a0")
    assert camera is not None and camera.storage is not None and camera.storage.quick_fp
    root = VideoProxyService(ws.path.parent).cache_location().cache_root
    _repaint(root / camera.storage.quick_fp / "proxies/360p/seg_00000.mp4", "color=lime:d=6")
    clip = ws.path.parent / "raw" / "clip-from-anna.mov"
    halves = "color=red:s=160x180:r=30:d=10[a];color=blue:s=160x180:r=30:d=2[b]"
    halves += ";[a][b]concat,format=rgba,pad=320:180:0:0:black@0"
    argv = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", halves, "-c:v", "qtrle", str(clip)]
    subprocess.run(argv, check=True)
    source = ws.project.source_by_id("cutaway")
    assert source is not None and source.video is not None
    source.path, source.video.codec, source.video.pix_fmt = (
        "raw/clip-from-anna.mov",
        "qtrle",
        "argb",
    )
    cutaway = next(o for o in ws.project.timeline.program.overlays if o.id == "cutaway")
    _overlays(ws, cutaway.model_copy(update={"framing": None}))
    save_project(ws.project, ws.path)
    return clip


def test_broll_that_can_be_seen_through_is_a_picture_that_lets_the_show_through(
    ws: ProjectWorkspace, client: TestClient
) -> None:
    clip = _see_through_broll(ws)
    links = _links(ws)
    red, blue = 0, 2
    for token in links.values():
        manifest = _manifest(client, token)
        (layer,) = manifest["layers"]
        # Its preview can't be seen through, so the page gets no video of it.
        assert layer["seeThrough"] is True and "clip" not in layer
        assert {entry["cameraId"] for entry in manifest["entries"]} == {"a"}
        assert [entry["endSec"] for entry in manifest["entries"]][-1] == 5.6
        for at_sec, colour in ((0.0, red), (0.5, red), (1.5, blue), (500.0, blue)):
            answer = client.get(_broll_url(client, token), params={"at_sec": at_sec})
            assert (answer.status_code, answer.headers["content-type"]) == (200, "image/png")
            picture = _pixels(answer.content, 960, 540)
            assert picture[270, 200].argmax() == colour and picture[270, 200, 3] == 255, at_sec
            assert not picture[:, 490:, 3].any()

    # Kept, so nothing has to read the file again. Another file in its place is never shown.
    kept = clip.read_bytes()
    clip.write_bytes(kept + b"more")
    url = _broll_url(client, links["published"])
    assert client.get(url, params={"at_sec": 0.5}).status_code == 200
    assert client.get(url, params={"at_sec": 0.7}).status_code == 404
    clip.unlink()
    assert client.get(url, params={"at_sec": 0.7}).status_code == 404
    # It hides nothing, so without its file the live link does without it.
    assert "layers" not in _manifest(client, links["live"])


def test_the_picture_beside_a_comment_shows_the_camera_through_broll(
    ws: ProjectWorkspace, client: TestClient, encoder: None
) -> None:
    clip = _see_through_broll(ws)
    links = _links(ws)

    def halves(token: str, at_sec: float) -> tuple[int, int]:
        answer = client.get(f"/api/review/{token}/frame", params={"at_sec": at_sec})
        picture = _pixels(answer.content, 320, 180)
        return int(picture[90, 40, :3].argmax()), int(picture[90, 280, :3].argmax())

    red, green, blue = 0, 1, 2
    for at_sec, left in ((2.0, green), (3.5, red), (4.5, blue), (5.2, green)):
        for token in links.values():
            assert halves(token, at_sec) == (left, green), at_sec
        host = _pixels(draw_shown_frame(ws.project, ws.path.parent, at_sec), 320, 180)
        assert (host[90, 40, :3].argmax(), host[90, 280, :3].argmax()) == (left, green)
    clip.unlink()
    assert halves(links["published"], 3.7) == (green, green)


def test_broll_that_hides_the_camera_shows_through_other_broll_or_hides_it_too(
    ws: ProjectWorkspace,
) -> None:
    clear = ws.project.source_by_id("cutaway")
    assert clear is not None and clear.video is not None
    ws.project.sources.append(clear.model_copy(update={"id": "plain"}, deep=True))
    clear.video.pix_fmt = "yuva444p12le"
    low, high = (
        _over("clear", 1.0, 3.0),
        _over("plain", 2.0, 4.0).model_copy(update={"ref": "plain"}),
    )

    def shown(at_sec: float, *overlays: Overlay) -> tuple[bool, list[str]]:
        moment = moment_shown_at(_overlays(ws, *overlays), at_sec)
        return moment.clip is not None, [layer.overlay.id for layer in moment.over]

    assert shown(1.5, low, high) == (False, ["clear"])
    assert shown(2.5, low, high) == (True, [])
    assert shown(2.5, low.model_copy(update={"z": 2}), high) == (True, ["clear"])


def _held_cuts(monkeypatch: pytest.MonkeyPatch, go_on: threading.Event) -> Queue[str]:
    """Gets the name of each preview when its cut starts, which ends with *go_on*."""
    cuts: Queue[str] = Queue()

    def cut(_previews: object, source: Path, dest: Path, *_more: object) -> None:
        cuts.put(source.stem)
        go_on.wait(30)
        dest.write_bytes(b"cut")

    monkeypatch.setattr(played_asset, "_render_once", cut)
    return cuts


def test_what_is_ready_does_not_wait_for_what_has_to_be_cut(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limits: None
) -> None:
    fp = _previews(ws)
    root = VideoProxyService(ws.path.parent).cache_location().cache_root
    shutil.copytree(root / fp / "proxies/360p", root / fp / "proxies/540p", dirs_exist_ok=True)
    camera = ws.project.source_by_id("a0")
    assert camera is not None and camera.storage is not None and camera.storage.quick_fp
    still = root / camera.storage.quick_fp / "stills/still_0000001000.jpg"
    still.parent.mkdir(exist_ok=True)
    still.write_bytes(b"\xff\xd8still")
    url = f"/api/review/{_links(ws)['live']}/picture"
    go_on = threading.Event()
    go_on.set()
    cuts = _held_cuts(monkeypatch, go_on)
    ready = {
        f"{url}/{camera.storage.quick_fp}/proxies/360p/seg_00000.mp4": b"cut",
        f"{url}/{camera.storage.quick_fp}/stills/{still.name}": still.read_bytes(),
    }
    with (
        TestClient(create_app(static_dir=_dist(tmp_path))) as client,
        ThreadPoolExecutor(6) as guests,
    ):
        for address, sent in ready.items():
            assert client.get(address).content == sent
        assert cuts.get(timeout=20) == "seg_00000"
        go_on.clear()
        try:
            # As many as a link may have cut at once.
            waiting = [
                guests.submit(client.get, f"{url}/{fp}/proxies/{size}/seg_0000{index}.mp4")
                for size in ("360p", "540p")
                for index in (0, 1)
            ]
            assert len({cuts.get(timeout=20) for _ in waiting}) == 2
            for address, sent in ready.items():
                assert guests.submit(client.get, address).result(timeout=20).content == sent
            assert not any(asked.done() for asked in waiting)
        finally:
            go_on.set()
        assert [asked.result().status_code for asked in waiting] == [200] * 4


def test_a_flood_for_previews_to_be_cut_leaves_the_other_links_their_threads(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, limits: None
) -> None:
    fp = _previews(ws)
    links = _links(ws)
    gate = get_host_limiters().review_picture_concurrent
    go_on = threading.Event()
    cuts = _held_cuts(monkeypatch, go_on)
    cutting: list[str] = []
    resolve = review_picture.resolve_review_picture_target

    def counted(row: dict[str, Any], *asked: Any, cut: bool) -> tuple[Path, str]:
        if cut:
            cutting.append(str(row["token"]))
        return resolve(row, *asked, cut=cut)

    monkeypatch.setattr(review_picture, "resolve_review_picture_target", counted)
    asset = f"picture/{fp}/proxies/360p"
    flood = f"/api/review/{links['live']}/{asset}/seg_00000.mp4"
    with (
        TestClient(create_app(static_dir=_dist(tmp_path))) as client,
        ThreadPoolExecutor(gate.limit + 8) as guests,
    ):
        try:
            waiting = [guests.submit(client.get, flood) for _ in range(gate.limit + 6)]
            # A link that is full is told so at once, before anything is cut for it.
            answers = islice(as_completed(waiting, timeout=20), 6)
            assert [asked.result().status_code for asked in answers] == [429] * 6
            other = guests.submit(client.get, f"/api/review/{links['published']}/project")
            assert other.result(timeout=20).status_code == 200
            guests.submit(client.get, f"/api/review/{links['paused']}/{asset}/seg_00001.mp4")
            assert {cuts.get(timeout=20), cuts.get(timeout=20)} == {"seg_00000", "seg_00001"}
            assert cutting.count(links["live"]) <= 4
        finally:
            go_on.set()
        assert [asked.result().status_code for asked in waiting].count(200) == gate.limit
        assert gate.try_enter(links["live"]).allowed, "every place is given back"

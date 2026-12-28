"""What lies over the cameras of a review link: b-roll, stills, name titles and captions (#6044)."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from fastapi.testclient import TestClient
from tests.test_review_picture_routes import _dist
from tests.test_shown_frame import _colour
from tests.test_video_grid_gaps import _BLUE, _LENGTH, _RED, _WHOLE, _episode, _write_color
from tests.test_video_overlay_pictures import _pixels
from tests.text_ffmpeg import needs_text_ffmpeg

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
from podcast_mcp.services.media import (
    PicturePlan,
    VideoProxyService,
    draw_shown_frame,
    plan_review_picture,
)
from podcast_mcp.services.media._video_file_check import file_quick_fp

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

    for link in ("published", "paused"):
        name = picture(link, f"over/{title['key']}")
        words = picture(link, f"caption/{caption['key']}")
        assert not isinstance(name, int) and not isinstance(words, int)
        # Only their own place is drawn on, and the rest is see-through.
        assert name[:, :, 3].any() and not name[:600, :, 3].any()
        assert words[:, :, 3].any() and not words[:600, :, 3].any()
        still = picture(link, f"over/{logo['key']}")
        clip = picture(link, f"over/{broll['key']}", at_sec=500.0)
        assert not isinstance(still, int) and not isinstance(clip, int)
        assert still[540, 960, 0] > 200 and clip[540, 960, 2] > 200
    for layer in (title, logo, broll):
        assert picture("live", f"over/{layer['key']}") == 404
    for path in ("over/late", "over/logo", "over/..", f"caption/{title['key']}"):
        assert picture("published", path) == 404

    # Another file under the same name is not what was published.
    raw = ws.path.parent / "raw"
    shutil.copy(raw / "never.mp4", raw / "clip-from-anna.mp4")
    shutil.copy(raw / "never.mp4", raw / "logo.png")
    assert picture("published", f"over/{broll['key']}") == 404
    assert picture("published", f"over/{logo['key']}") == 404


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
    ws: ProjectWorkspace, client: TestClient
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

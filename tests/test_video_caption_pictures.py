"""Captions in the episode video and in the app's picture (#6037)."""

from __future__ import annotations

import asyncio
import os
import re
import subprocess
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from tests.polling import wait_for
from tests.test_video_reframe_routes import _make_client, _save_project_fixture
from tests.test_video_render_fallback import _HW_WITH_SW_PROBE
from tests.test_video_render_service import _HW_PROBE, _setup_video_ws
from tests.text_ffmpeg import needs_text_ffmpeg
from tests.video_master_fixtures import trust_planted_master

from podcast_mcp.engines.ffmpeg._video_args_common import ass_filter
from podcast_mcp.engines.video_caption_looks import with_caption_font
from podcast_mcp.engines.video_captions import (
    CaptionChunkConfig,
    CaptionCue,
    CaptionLine,
    CaptionWord,
    KeepClear,
    build_caption_cues,
    default_caption_style,
    raised_margins,
    render_ass,
)
from podcast_mcp.engines.video_fonts import VIDEO_FONTS
from podcast_mcp.gui.routes import video_reframe
from podcast_mcp.models import EpisodeProject, Overlay, TranscriptWord, load_project, save_project
from podcast_mcp.models.video import VideoFont
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import _video_render_captions as captions
from podcast_mcp.services.media import (
    check_video_export_readiness,
    draw_caption_picture,
    program_caption_timing,
    video_render,
)
from podcast_mcp.services.media.video_reframe import render_project_captions
from podcast_mcp.util import process
from podcast_mcp.util.coded_error import CodedValueError

CUES = "/api/video/captions/cues"
PICTURE = "/api/video/captions/picture"


@pytest.fixture(autouse=True)
def _planted_master(monkeypatch: pytest.MonkeyPatch) -> None:
    trust_planted_master(monkeypatch)


@pytest.fixture
def project_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    return _save_project_fixture(tmp_path / "ep", with_video=True)


def _with_captions(path: Path, *, on: bool = True) -> EpisodeProject:
    project = load_project(path)
    project.timeline.program.captions.enabled = on
    save_project(project, path)
    return project


def _client(path: Path) -> TestClient:
    return _make_client(served_project=path)


def test_captions_off_shows_none(project_path: Path) -> None:
    project = _with_captions(project_path, on=False)
    assert program_caption_timing(project, "16:9") == ()
    assert _client(project_path).get(CUES).json() == {"cues": []}


def test_the_cues_match_the_script_an_export_burns_in(project_path: Path) -> None:
    _with_captions(project_path)
    body = _client(project_path).get(CUES, params={"aspect": "9:16"}).json()
    ass = render_project_captions(ProjectWorkspace.open(project_path), aspect="9:16").text
    shown = [line.split(",", 9) for line in ass.splitlines() if line.startswith("Dialogue:")]
    assert [
        (cue["start_sec"], cue["end_sec"], "\\N".join(cue["lines"])) for cue in body["cues"]
    ] == [
        (captions.parse_ass_timestamp(row[1]), captions.parse_ass_timestamp(row[2]), row[9])
        for row in shown
    ]
    assert [cue["lines"] for cue in body["cues"]] == [["Hello"], ["world"]]


class _SlowCues:
    """Stands in for the caption timing: each read waits until it is let on."""

    def __init__(self, patch: pytest.MonkeyPatch) -> None:
        self.heads: list[str | None] = []
        self.began = asyncio.Event()
        self.go = threading.Event()
        self._loop = asyncio.get_running_loop()
        patch.setattr(video_reframe, "program_caption_timing", self._read)

    def _read(self, project: EpisodeProject, *_args: object, **_kwargs: object) -> tuple[()]:
        self.heads.append(project.meta.name)
        self._loop.call_soon_threadsafe(self.began.set)
        assert self.go.wait(10)
        if project.meta.name == "refused":
            raise CodedValueError("No words.", code="no_caption_words")
        return ()


def _rename(path: Path, name: str) -> None:
    project = load_project(path)
    project.meta.name = name
    save_project(project, path)


async def _until_waiting(asked: Sequence[asyncio.Task[httpx.Response]]) -> None:
    """Long enough for requests to be read, while the host has nothing to answer them with."""
    await asyncio.wait(asked, timeout=0.3)
    assert not any(task.done() for task in asked)


def test_quick_edits_leave_the_host_free_for_other_requests(
    project_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _client(project_path).app
    states: list[str] = []
    revision = video_reframe.file_revision
    monkeypatch.setattr(
        video_reframe, "file_revision", lambda path: states.append(revision(path)) or states[-1]
    )

    async def run() -> None:
        slow = _SlowCues(monkeypatch)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            _rename(project_path, "first")
            asked = [asyncio.create_task(client.get(CUES))]
            await asyncio.wait_for(slow.began.wait(), 10)
            asked.append(asyncio.create_task(client.get(CUES)))
            # More than the threads that the other routes have, each after an edit.
            for edit in range(60):
                _rename(project_path, f"edit {edit}")
                asked.append(asyncio.create_task(client.get(CUES)))
                await asyncio.to_thread(wait_for, lambda: len(states) >= len(asked))
            assert len(set(states)) == 61
            await _until_waiting(asked)
            # The web app drops its request at the next edit. That takes nothing from the rest.
            asked.pop(1).cancel()
            asked.pop(5).cancel()
            other = await asyncio.wait_for(client.get("/api/video/timeline"), 10)
            assert other.status_code == 200, other.text
            slow.go.set()
            answers = await asyncio.wait_for(asyncio.gather(*asked), 10)
        assert {(a.status_code, a.text) for a in answers} == {(200, '{"cues":[]}')}
        assert slow.heads == ["first", "edit 59"]

    asyncio.run(run())


def test_everyone_who_waits_is_told_why_there_are_no_cues(
    project_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    app = _client(project_path).app
    _rename(project_path, "refused")

    async def run() -> None:
        slow = _SlowCues(monkeypatch)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            asked = [asyncio.create_task(client.get(CUES)) for _ in range(3)]
            await asyncio.wait_for(slow.began.wait(), 10)
            await _until_waiting(asked)
            slow.go.set()
            answers = await asyncio.wait_for(asyncio.gather(*asked), 10)
        assert [(a.status_code, a.json()["detail"]) for a in answers] == [(409, "No words.")] * 3

    asyncio.run(run())


@needs_text_ffmpeg
def test_the_picture_is_see_through_but_for_the_words(project_path: Path) -> None:
    _with_captions(project_path)
    answer = _client(project_path).post(PICTURE, json={"lines": ["Hello {world}", "a\\Nb"]})
    assert answer.status_code == 200, answer.text
    assert answer.headers["content-type"] == "image/png"
    raw = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-i", "-", "-pix_fmt", "rgba", "-f", "rawvideo", "-"],
        input=answer.content,
        capture_output=True,
        check=True,
    ).stdout
    alpha = np.frombuffer(raw, np.uint8).reshape(1080, 1920, 4)[:, :, 3]
    drawn = np.flatnonzero(alpha.any(axis=1))
    # Two lines at the foot of the frame, nothing elsewhere.
    assert drawn.min() > 800
    assert drawn.max() < 1080 - 80
    assert alpha.max() == 255


@needs_text_ffmpeg
def test_the_picture_in_the_app_matches_what_an_export_burns_in(tmp_path: Path) -> None:
    ws = _setup_video_ws(tmp_path / "ep")
    script = tmp_path / "burn.ass"
    script.write_text(
        captions.shift_ass_text(render_project_captions(ws).text, start_sec=0.2, end_sec=0.3),
        encoding="utf-8",
    )
    drawn = tmp_path / "drawn.png"
    drawn.write_bytes(draw_caption_picture(ws.project, "16:9", ["Hello"]))
    around_text = "format=yuv444p,crop=600:200:660:860"
    graph = (
        f"[0]split[a][b];[a]{ass_filter(script)},{around_text}[burned];"
        f"[b][1]overlay=format=yuv444,{around_text}[shown];[burned][shown]ssim"
    )
    report = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=1920x1080:d=0.04,format=yuv444p",
            "-i",
            str(drawn),
            "-filter_complex",
            graph,
            "-frames:v",
            "1",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        check=True,
        text=True,
    ).stderr
    match = re.search(r"All:([0-9.]+)", report)
    assert match is not None and float(match.group(1)) >= 0.97


def _fonts_used(script: Path) -> str:
    """What libass says of the fonts of *script* on a computer without a single font."""
    argv = ["ffmpeg", "-f", "lavfi", "-i", "color=s=1920x1080:d=1", "-vf", ass_filter(script)]
    config = script.with_name("fonts.conf")
    config.write_text("<fontconfig></fontconfig>")
    return subprocess.run(
        [*argv, "-ss", "0.3", "-frames:v", "1", "-f", "null", "-"],
        env={**os.environ, "FONTCONFIG_FILE": str(config)},
        capture_output=True,
        check=True,
        text=True,
    ).stderr


@needs_text_ffmpeg
@pytest.mark.parametrize(
    ("font", "found"),
    [
        ("inter", "(Inter, 700, 0) -> Inter-Bold"),
        ("nunito", "(Nunito, 700, 0) -> Nunito-Bold"),
        ("source_serif", "(Source Serif 4, 700, 0) -> SourceSerif4-Bold"),
        ("bebas_neue", "(Bebas Neue, 400, 0) -> BebasNeue-Regular"),
    ],
)
def test_captions_use_the_fonts_that_come_with_the_app(
    project_path: Path, tmp_path: Path, font: VideoFont, found: str
) -> None:
    ws = ProjectWorkspace.open(project_path)
    ws.project.timeline.program.font = font
    script = tmp_path / "a.ass"
    script.write_text(render_project_captions(ws).text)
    assert found in _fonts_used(script)


def _script_of(tmp_path: Path, font: VideoFont, *lines: str) -> Path:
    said = tuple(CaptionLine((CaptionWord(line, 0.0, 1.0),)) for line in lines)
    script = tmp_path / "a.ass"
    style = with_caption_font(default_caption_style("16:9"), font)
    script.write_text(render_ass((CaptionCue(1, 0.0, 1.0, said),), style), encoding="utf-8")
    return script


@needs_text_ffmpeg
@pytest.mark.parametrize("font", ["nunito", "source_serif", "bebas_neue"])
def test_a_font_has_every_letter_that_it_says_it_draws(tmp_path: Path, font: VideoFont) -> None:
    face = VIDEO_FONTS[font]
    letters = [chr(code) for code in range(0x21, 0x2123) if chr(code).isprintable()]
    drawn = "".join(letter for letter in letters if face.for_line(letter) is face)
    log = _fonts_used(_script_of(tmp_path, font, drawn))
    assert f"({face.family}," in log
    assert "not found" not in log


@needs_text_ffmpeg
def test_a_line_with_a_letter_that_the_font_lacks_is_in_inter(tmp_path: Path) -> None:
    script = _script_of(tmp_path, "bebas_neue", "Директор", "Director")
    log = _fonts_used(script)
    assert "(Inter, 700, 0) -> Inter-Bold" in log
    assert "(Bebas Neue, 400, 0) -> BebasNeue-Regular" in log
    assert "not found" not in log
    script.write_text(script.read_text(encoding="utf-8").replace("Inter", "Bebas Neue"))
    assert "not found" in _fonts_used(script)


def test_a_picture_outside_the_frame_is_refused(project_path: Path) -> None:
    _with_captions(project_path)
    body = {"lines": ["Hello"], "margin_v": 1080}
    assert _client(project_path).post(PICTURE, json=body).status_code == 400


def test_a_picture_that_cannot_be_drawn_says_so(
    project_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    project = _with_captions(project_path)

    def _fail(*_args: object, **_kwargs: object) -> None:
        raise process.TimeoutExpired("ffmpeg", 15)

    monkeypatch.setattr(process, "run", _fail)
    with pytest.raises(CodedValueError) as refused:
        draw_caption_picture(project, "16:9", ["Hello"], ffmpeg_bin="ffmpeg")
    assert refused.value.code == "picture_failed"


@pytest.mark.parametrize("lines", [[], [""], ["x"] * 9, ["x" * 401], ["   "]])
def test_a_picture_of_nothing_or_too_much_is_refused(project_path: Path, lines: list[str]) -> None:
    _with_captions(project_path)
    assert _client(project_path).post(PICTURE, json={"lines": lines}).status_code in (400, 422)


def _script_reader(scripts: list[str]) -> video_render.Runner:
    """A runner that writes a file and keeps the caption script it was given."""

    def _run(argv: Sequence[str]) -> None:
        for arg in argv:
            if "ass=filename=" in arg:
                name = arg.split("ass=filename=", 1)[1].split(":fontsdir=", 1)[0]
                scripts.append(Path(name.replace("\\", "")).read_text(encoding="utf-8"))
        Path(argv[-1]).write_bytes(b"rendered")

    return _run


def test_the_episode_video_has_the_captions_while_they_are_on(tmp_path: Path) -> None:
    ws = _setup_video_ws(tmp_path / "ep", duration_sec=90.0)
    scripts: list[str] = []

    _runner = _script_reader(scripts)

    def _render() -> video_render.VideoRenderResult:
        return video_render.render_project_video(
            ws, probe=_HW_PROBE, runner=_runner, ffmpeg_bin="ffmpeg"
        )

    plain = _render()
    assert (plain.chunks_rendered, scripts) == (2, [])

    ws.project.timeline.program.captions.enabled = True
    save_project(ws.project, ws.path)
    # Only the first minute has words, so the other piece is not made again.
    captioned = _render()
    assert (captioned.chunks_rendered, captioned.cache_hits) == (1, 1)
    assert len(scripts) == 1
    assert "Hello" in scripts[0]
    assert _render().cache_hits == 2

    ws.project.timeline.program.captions.enabled = False
    save_project(ws.project, ws.path)
    assert _render().cache_hits == 2


def _dialogue(script: str, style: str) -> list[list[str]]:
    rows = [line.split(",", 9) for line in script.splitlines() if line.startswith("Dialogue:")]
    return [row for row in rows if row[3] == style]


def test_a_caption_over_two_pieces_is_in_both(tmp_path: Path) -> None:
    ws = _setup_video_ws(tmp_path / "ep", duration_sec=90.0)
    ws.project.transcript_data.per_track[0].words = [
        TranscriptWord(text="Across", start=59.0, end=61.0)
    ]
    ws.project.timeline.program.captions.enabled = True
    save_project(ws.project, ws.path)
    scripts: list[str] = []
    video_render.render_project_video(
        ws, probe=_HW_PROBE, runner=_script_reader(scripts), ffmpeg_bin="ffmpeg"
    )
    assert [_dialogue(script, "Default")[0][1:3] for script in scripts] == [
        ["0:00:59.00", "0:01:00.00"],
        ["0:00:00.00", "0:00:01.00"],
    ]


def test_captions_make_room_for_a_name_title(tmp_path: Path) -> None:
    ws = _setup_video_ws(tmp_path / "ep", duration_sec=10.0)
    ws.project.transcript_data.per_track[0].words = [
        TranscriptWord(text="Under", start=1.0, end=2.0),
        TranscriptWord(text="Alone", start=6.0, end=7.0),
    ]
    program = ws.project.timeline.program
    program.captions.enabled = True
    program.overlays = [Overlay(id="title", kind="lower_third", start=0.5, end=3.0, ref="t1")]
    save_project(ws.project, ws.path)
    scripts: list[str] = []
    video_render.render_project_video(
        ws, probe=_HW_PROBE, runner=_script_reader(scripts), ffmpeg_bin="ffmpeg"
    )
    under, alone = _dialogue(scripts[0], "Default")
    title = captions.lower_thirds_on_canvas(ws.project, (1920, 1080, "16:9"))[0]
    assert 1080 - int(under[7]) < title.rect.y
    assert alone[7] == "0"
    # The app draws them at the same places.
    shown = program_caption_timing(ws.project, "16:9")
    assert [cue.margin_v for cue in shown] == [int(under[7]), 0]
    # A tall frame has room for both.
    assert [cue.margin_v for cue in program_caption_timing(ws.project, "9:16")] == [0, 0]


def test_captions_make_room_for_two_name_titles_at_once(tmp_path: Path) -> None:
    ws = _setup_video_ws(tmp_path / "ep", duration_sec=10.0)
    ws.project.transcript_data.per_track[0].words = [
        TranscriptWord(text="Under", start=1.0, end=2.0)
    ]
    program = ws.project.timeline.program
    program.captions.enabled = True
    program.overlays = [
        Overlay(id=name, kind="lower_third", start=0.5, end=3.0, ref="t1", z=z)
        for z, name in enumerate(("first", "second"))
    ]
    canvas = (1920, 1080, "16:9")
    first, second = captions.lower_thirds_on_canvas(ws.project, canvas)
    assert second.keep_clear.bottom < first.keep_clear.bottom
    [cue] = program_caption_timing(ws.project, "16:9")
    assert 1080 - cue.margin_v < second.keep_clear.top
    # A piece of an export that holds only the later title draws it at the same place.
    program.overlays[1].start, program.overlays[1].end = 2.0, 5.0
    [late] = captions.lower_thirds_on_canvas(ws.project, canvas, window=(3.5, 4.0))
    assert late.overlay_id == "second" and late.margin_v == second.margin_v


def test_captions_of_one_and_two_lines_stay_at_one_height_over_a_title() -> None:
    style = default_caption_style("4:5")
    long = [CaptionWord(f"word{i}", 4.0 + i * 0.2, 4.2 + i * 0.2) for i in range(6)]
    cues = build_caption_cues(
        [CaptionWord("Short", 1.0, 2.0), *long], config=CaptionChunkConfig(max_chars_per_line=20)
    )
    assert [len(cue.lines) for cue in cues] == [1, 2]
    title = KeepClear(0.0, 6.0, 970, 1106)
    assert len(set(raised_margins(cues, style, [title]))) == 1


def test_a_caption_is_not_lifted_out_of_the_frame() -> None:
    style = default_caption_style("16:9")
    words = [CaptionWord("Hello", 1.0, 2.0)]
    cues = build_caption_cues(words)
    assert raised_margins(cues, style, [KeepClear(0.0, 3.0, 20, 1080)]) == (0,)
    assert raised_margins(cues, style, [KeepClear(5.0, 6.0, 850, 970)]) == (0,)
    # Lifted over the lower one it would meet the upper one, so it clears both.
    both = [KeepClear(0.0, 3.0, 700, 800), KeepClear(0.0, 3.0, 850, 970)]
    assert 1080 - raised_margins(cues, style, both)[0] < 700


def test_an_ffmpeg_that_cannot_draw_text_is_refused_before_the_render(tmp_path: Path) -> None:
    ws = _setup_video_ws(tmp_path / "ep", duration_sec=2.0)
    probe = replace(_HW_PROBE, draws_text=False)
    assert check_video_export_readiness(ws, probe=probe).status != "blocked"

    ws.project.timeline.program.captions.enabled = True
    save_project(ws.project, ws.path)
    ready = check_video_export_readiness(ws, probe=probe)
    assert ready.status == "blocked"
    assert ready.blockers[-1].endswith("To export, turn off captions in Reframe.")
    assert ready.episode_blockers == ready.blockers[-1:]
    calls: list[str] = []
    service = {"probe": probe, "runner": _script_reader(calls), "ffmpeg_bin": "ffmpeg"}
    with pytest.raises(CodedValueError) as episode:
        video_render.render_project_video(ws, **service)
    assert episode.value.code == "no_text_drawing"
    # A clip has its own switch.
    clip = {"clip_id": "c", "start_sec": 0.0, "end_sec": 1.0}
    video_render.render_project_social_clip(ws, **clip, **service)
    burn = video_render.SocialClipRenderOptions(burn_captions=True)
    with pytest.raises(CodedValueError) as social:
        video_render.render_project_social_clip(ws, **clip, options=burn, **service)
    assert social.value.code == "no_text_drawing"
    assert "turn off Burn captions" in str(social.value)

    # A name title counts where it shows.
    title = Overlay(id="title", kind="lower_third", start=1.5, end=1.9, ref="t1")
    ws.project.timeline.program.overlays = [title]
    save_project(ws.project, ws.path)
    video_render.render_project_social_clip(ws, **clip, **service)
    with pytest.raises(CodedValueError, match="remove the lower thirds"):
        video_render.render_project_social_clip(ws, **{**clip, "end_sec": 1.7}, **service)
    assert calls == []


def test_a_title_that_mixing_brings_into_a_clip_is_refused_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _setup_video_ws(tmp_path / "ep", duration_sec=2.0)

    @contextmanager
    def _mixed(held: ProjectWorkspace, *_args: object, **_kwargs: object) -> Iterator[None]:
        title = Overlay(id="title", kind="lower_third", start=0.2, end=0.8, ref="t1")
        held.project.timeline.program.overlays = [title]
        yield None

    monkeypatch.setattr(video_render, "held_master", _mixed)
    calls: list[str] = []
    with pytest.raises(CodedValueError, match="remove the lower thirds"):
        video_render.render_project_social_clip(
            ws,
            clip_id="c",
            start_sec=0.0,
            end_sec=1.0,
            probe=replace(_HW_PROBE, draws_text=False),
            runner=_script_reader(calls),
            ffmpeg_bin="ffmpeg",
        )
    assert calls == []


def test_a_fallback_encoder_keeps_the_captions(tmp_path: Path) -> None:
    ws = _setup_video_ws(tmp_path / "ep")
    ws.project.timeline.program.captions.enabled = True
    save_project(ws.project, ws.path)
    burned: list[bool] = []

    def _runner(argv: Sequence[str]) -> None:
        if "-filter_complex" in argv:
            burned.append("ass=filename=" in argv[argv.index("-filter_complex") + 1])
            if len(burned) == 1:
                raise process.CalledProcessError(1, list(argv))
        Path(argv[-1]).write_bytes(b"rendered")

    video_render.render_project_video(
        ws, probe=_HW_WITH_SW_PROBE, runner=_runner, ffmpeg_bin="ffmpeg"
    )
    assert burned == [True, True]

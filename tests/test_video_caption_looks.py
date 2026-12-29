"""The caption looks change what an export burns in, and the app shows them before a save (#6037)."""

from __future__ import annotations

import subprocess
from dataclasses import replace
from pathlib import Path
from typing import get_args

import numpy as np
import pytest
from tests.test_video_reframe_routes import _make_client
from tests.test_video_render_service import _HW_PROBE, _setup_video_ws
from tests.text_ffmpeg import needs_text_ffmpeg

from podcast_mcp.engines.video_caption_looks import with_caption_colors, with_caption_look
from podcast_mcp.engines.video_caption_text import marked_line, text_width
from podcast_mcp.engines.video_captions import (
    CaptionCue,
    CaptionLine,
    CaptionWord,
    KeepClear,
    build_caption_cues,
    default_caption_style,
    raised_margins,
    render_ass,
    render_srt,
)
from podcast_mcp.engines.video_fonts import VIDEO_FONTS
from podcast_mcp.engines.video_reframe import AspectRatio
from podcast_mcp.models import CaptionSettings, load_project, save_project
from podcast_mcp.models.video import VideoColors, VideoFont
from podcast_mcp.services.media._drawn_picture import draw_script
from podcast_mcp.services.media.video_caption_pictures import draw_caption_picture
from podcast_mcp.services.media.video_export import plan_project_video_export
from podcast_mcp.services.media.video_reframe import render_project_captions


def _cue(*lines: str) -> CaptionCue:
    return CaptionCue(
        1, 0.0, 1.0, tuple(CaptionLine((CaptionWord(line, 0.0, 1.0),)) for line in lines)
    )


def _rgba(png: bytes) -> np.ndarray:
    raw = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-i", "-", "-pix_fmt", "rgba", "-f", "rawvideo", "-"],
        input=png,
        capture_output=True,
        check=True,
    ).stdout
    return np.frombuffer(raw, np.uint8).reshape(1920, 1080, 4)


def test_bold_is_in_capitals_only_in_the_picture() -> None:
    style = with_caption_look(default_caption_style("16:9"), "bold")
    assert "HELLO THERE" in render_ass((_cue("Hello there"),), style)
    assert "Hello there" in render_srt((_cue("Hello there"),))


@pytest.mark.parametrize("name", [None, "default", "PodcastBold"])
def test_another_name_looks_like_the_default(name: str | None) -> None:
    style = default_caption_style("1:1")
    assert with_caption_look(style, name) == style


@pytest.mark.parametrize("look", ["default", "bold", "clean"])
@needs_text_ffmpeg
def test_a_long_word_stays_inside_the_margins(tmp_path: Path, look: str) -> None:
    ws = _setup_video_ws(tmp_path / "ep")
    png = draw_caption_picture(
        ws.project,
        "9:16",
        ["We put it on", "www.example.com/internationalization"],
        settings=CaptionSettings(enabled=True, style_id=look),
    )
    alpha = _rgba(png)[..., 3]
    across = np.flatnonzero(alpha.any(axis=0))
    assert 108 <= across.min() < across.max() < 1080 - 108
    # Clean has a see-through box over the whole width, the others only have letters.
    box = np.count_nonzero((alpha > 100) & (alpha < 200))
    assert (box > 20_000) == (look == "clean")


@pytest.mark.parametrize("look", ["default", "bold", "clean"])
@pytest.mark.parametrize(
    ("said", "smaller"),
    [
        ("Сегодня мы расскажем вам как записывать подкасты", False),
        ("Σήμερα θα μιλήσουμε μαζί πώς ηχογραφούμε", False),
        ("यह आज का कार्यक्रम है और हम बात करेंगे", False),
        ("今日は番組の録音方法についてゆっくり話していきたいと思います今日は番組の録音", False),
        ("www.example.com/internationalization-of-podcasts", True),
    ],
)
def test_only_a_line_that_would_pass_the_margins_is_smaller(
    look: str, said: str, smaller: bool
) -> None:
    style = with_caption_look(default_caption_style("9:16"), look)
    words = [CaptionWord(word, at, at + 0.4) for at, word in enumerate(said.split())]
    cues = build_caption_cues(
        words, max_chars_per_line=style.max_chars_per_line, max_lines=style.max_lines
    )
    assert (r"\fs" in render_ass(cues, style)) == smaller


@pytest.mark.parametrize("aspect", ["16:9", "9:16"])
def test_the_clean_box_is_lifted_clear_of_a_title(aspect: AspectRatio) -> None:
    style = with_caption_look(default_caption_style(aspect), "clean")
    foot = style.play_res_y - style.margin_v
    # The title begins just under the letters, where only the box reaches.
    title = KeepClear(0.0, 1.0, foot + 2, style.play_res_y)
    (margin,) = raised_margins((_cue("Hello"),), style, [title])
    assert style.play_res_y - margin + style.shadow_px < title.top


def test_the_app_shows_other_settings_before_they_are_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1")
    ws = _setup_video_ws(tmp_path / "ep")
    project = load_project(ws.path)
    project.timeline.program.captions.enabled = False
    save_project(project, ws.path)
    client = _make_client(served_project=ws.path)
    cues = "/api/video/captions/cues"
    assert client.get(cues).json()["cues"] == []
    tried = client.get(cues, params={"style_id": "bold", "max_lines": 1}).json()["cues"]
    assert [cue["lines"] for cue in tried]
    assert client.get(cues, params={"style_id": "gold"}).status_code == 422
    assert load_project(ws.path).timeline.program.captions.enabled is False


def test_the_caption_file_ends_with_the_show(tmp_path: Path) -> None:
    ws = _setup_video_ws(tmp_path / "ep")
    file = render_project_captions(ws, fmt="srt").text
    ends = [line.split(" --> ")[1] for line in file.splitlines() if " --> " in line]
    assert ends and max(ends) <= "00:00:01,000"


def test_an_export_burns_the_saved_look_in(tmp_path: Path) -> None:
    ws = _setup_video_ws(tmp_path / "ep")
    ws.project.timeline.program.captions = CaptionSettings(enabled=True, style_id="bold")
    script = render_project_captions(ws).text
    words = script.partition("[Events]")[2].splitlines()[2:]
    assert words
    assert all(line.split(",", 9)[9].isupper() for line in words)


@pytest.mark.parametrize("said", ["שלום, לכולם וברוכים הבאים.", "مرحبا بكم في البرنامج"])
@needs_text_ffmpeg
def test_marking_a_word_moves_none_that_reads_from_the_right(said: str) -> None:
    words = tuple(CaptionWord(word, at, at + 1) for at, word in enumerate(said.split()))
    cue = CaptionCue(1, 0.0, 4.0, (CaptionLine(words),))
    pictures = [
        _rgba(draw_script(render_ass((cue,), style), width=1080, height=1920))
        for style in (
            default_caption_style("9:16", highlight_active_word=on) for on in (False, True)
        )
    ]
    plain, marked = (picture[..., 3].astype(int) for picture in pictures)
    assert np.abs(plain - marked).max() < 128, "only the edges of letters may differ"
    yellow = (pictures[1][..., 3] > 200) & (pictures[1][..., 0] > 200) & (pictures[1][..., 2] < 60)
    letters = np.flatnonzero((plain > 200).any(axis=0))
    marked_at = np.flatnonzero(yellow.any(axis=0))
    assert marked_at.max() > letters.max() - 10, "the first word is the rightmost one"
    assert marked_at.min() > letters.mean()


@pytest.mark.parametrize(
    ("line", "from_the_right"),
    [
        ("\u05d0\u05e0\u05d9 \u05d0\u05d5\u05d4\u05d1 Python.", True),
        ("Python \u05d4\u05d9\u05d0 \u05e9\u05e4\u05d4.", True),
        ("London \u0623\u062d\u0628", True),
        ("We say \u05e9\u05dc\u05d5\u05dd here.", False),
    ],
)
@pytest.mark.parametrize("said", [None, 1])
def test_a_line_in_two_scripts_reads_the_way_most_of_its_words_do(line, from_the_right, said):
    expected = f"\u202b{line}\u202c" if from_the_right else line
    assert marked_line(line.split(), said, "<", ">") == expected


@needs_text_ffmpeg
def test_every_look_is_drawn_in_its_size_and_color(tmp_path: Path) -> None:
    ws = _setup_video_ws(tmp_path / "ep")
    ws.project.timeline.program.colors = VideoColors(text="#FF0000", box="#0000FF")
    high, drawn = {}, {}
    for look in (None, "default", "bold", "clean"):
        cfg = CaptionSettings(enabled=True, style_id=look)
        drawn[look] = draw_caption_picture(ws.project, "9:16", ["HELLO"], settings=cfg)
        px = _rgba(drawn[look]).astype(int)
        red = (px[..., 3] > 200) & (px[..., 0] > 200) & (px[..., 1] < 60) & (px[..., 2] < 60)
        rows = np.flatnonzero(red.any(axis=1))
        high[look] = rows.max() - rows.min()
    assert drawn[None] == drawn["default"]
    assert high["clean"] < high["default"] < high["bold"]


@needs_text_ffmpeg
def test_letters_look_as_large_in_every_font_and_lines_fit_the_estimate(tmp_path: Path) -> None:
    ws = _setup_video_ws(tmp_path / "ep")
    style = default_caption_style("9:16")
    line = "Hundun is little"
    high = {}
    for font in get_args(VideoFont):
        ws.project.timeline.program.font = font
        alpha = _rgba(draw_caption_picture(ws.project, "9:16", [line]))[..., 3]
        rows, columns = (np.flatnonzero(alpha.any(axis=axis)) for axis in (1, 0))
        high[font] = rows.max() - rows.min()
        wide = columns.max() - columns.min() - 2 * style.outline_px
        assert wide <= text_width(line) * style.font_size, font
    for font, tall in high.items():
        assert tall == pytest.approx(high["inter"], rel=0.15), font


@pytest.mark.parametrize("name", ["Jose\u0301", "Zoé\u202fÅström", "Nguyễn"])
def test_a_name_keeps_the_font_however_its_accents_are_typed(name: str) -> None:
    face = VIDEO_FONTS["nunito"]
    assert face.for_line(name) is face


def test_the_font_makes_every_piece_with_captions_again(tmp_path: Path) -> None:
    ws = _setup_video_ws(tmp_path / "ep")
    program = ws.project.timeline.program

    def digests(*, captions: bool, font: VideoFont) -> list[str]:
        program.captions = CaptionSettings(enabled=captions)
        program.font = font
        plan = plan_project_video_export(ws, probe=_HW_PROBE)
        return [chunk.captions_digest for chunk in plan.chunks]

    assert digests(captions=True, font="nunito") != digests(captions=True, font="inter")
    assert digests(captions=False, font="nunito") == digests(captions=False, font="inter")


@pytest.mark.parametrize("look", ["default", "bold", "clean"])
def test_captions_use_the_colors_of_the_show(tmp_path: Path, look: str) -> None:
    ws = _setup_video_ws(tmp_path / "ep")
    program = ws.project.timeline.program
    program.captions = CaptionSettings(enabled=True, style_id=look)
    program.colors = VideoColors(text="#102030", box="#FFEEDD", highlight="#00FF00")
    plain = render_project_captions(ws).text
    # Dark letters get a light outline.
    assert "&H00302010,&H00302010,&H00FFFFFF" in plain
    assert ("&H59DDEEFF" in plain) == (look == "clean")
    marked = render_project_captions(ws, highlight_active_word=True).text
    # A light word gets a dark outline among the dark ones, which have a light one.
    assert "{\\1c&H00FF00&\\3c&H000000&}" in marked
    assert "{\\1c&H302010&\\3c&HFFFFFF&}" in marked


def test_only_a_color_that_its_captions_show_makes_a_piece_again(tmp_path: Path) -> None:
    ws = _setup_video_ws(tmp_path / "ep")
    program = ws.project.timeline.program

    def digests(look: str, **colors: str) -> list[str]:
        program.captions = CaptionSettings(enabled=True, style_id=look)
        program.colors = VideoColors(**colors)
        plan = plan_project_video_export(ws, probe=_HW_PROBE)
        return [chunk.captions_digest for chunk in plan.chunks]

    for look in ("default", "bold", "clean"):
        usual = digests(look)
        assert any(usual)
        assert digests(look, highlight="#00FF00") == usual
        assert digests(look, text="#FFEE00") != usual
        assert (digests(look, box="#FF0000") != usual) == (look == "clean")


def test_a_show_without_its_own_colors_looks_as_before() -> None:
    usual = VideoColors()
    style = default_caption_style("16:9")
    colored = with_caption_colors(style, text=usual.text, box=usual.box, highlight=usual.highlight)
    assert replace(colored, secondary_color=style.secondary_color) == style

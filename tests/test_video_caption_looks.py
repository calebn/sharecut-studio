"""The caption looks change what an export burns in, and the app shows them before a save (#6037)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np
import pytest
from tests.test_video_reframe_routes import _make_client
from tests.test_video_render_service import _setup_video_ws
from tests.text_ffmpeg import needs_text_ffmpeg

from podcast_mcp.engines.video_caption_looks import with_caption_look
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
from podcast_mcp.engines.video_reframe import AspectRatio
from podcast_mcp.models import CaptionSettings, load_project, save_project
from podcast_mcp.services.media.video_caption_pictures import draw_caption_picture
from podcast_mcp.services.media.video_reframe import render_project_captions


def _cue(*lines: str) -> CaptionCue:
    return CaptionCue(
        1, 0.0, 1.0, tuple(CaptionLine((CaptionWord(line, 0.0, 1.0),)) for line in lines)
    )


def _alpha(png: bytes) -> np.ndarray:
    raw = subprocess.run(
        ["ffmpeg", "-loglevel", "error", "-i", "-", "-pix_fmt", "rgba", "-f", "rawvideo", "-"],
        input=png,
        capture_output=True,
        check=True,
    ).stdout
    return np.frombuffer(raw, np.uint8).reshape(1920, 1080, 4)[:, :, 3]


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
    alpha = _alpha(png)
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
        ("今日は番組の録音方法についてゆっくり話していきたいと思います今日は番組の録音", True),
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


def test_an_export_burns_the_saved_look_in(tmp_path: Path) -> None:
    ws = _setup_video_ws(tmp_path / "ep")
    ws.project.timeline.program.captions = CaptionSettings(enabled=True, style_id="bold")
    script = render_project_captions(ws).text
    words = script.partition("[Events]")[2].splitlines()[2:]
    assert words
    assert all(line.split(",", 9)[9].isupper() for line in words)

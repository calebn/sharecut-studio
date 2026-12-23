"""Validation and wrapping edge cases for the captions engine (VID-10)."""

from __future__ import annotations

from typing import Any

import pytest

from podcast_mcp.engines.video_captions import (
    CaptionChunkConfig,
    CaptionCue,
    CaptionLine,
    CaptionStyle,
    CaptionWord,
    build_caption_cues,
)
from podcast_mcp.util.coded_error import CodedValueError


def _word(text: str, start: float, end: float) -> CaptionWord:
    return CaptionWord(text=text, start_sec=start, end_sec=end, speaker_id="host")


def _refusal(factory: Any) -> CodedValueError:
    with pytest.raises(CodedValueError) as exc:
        factory()
    assert exc.value.code == "invalid_arguments"
    return exc.value


class TestCaptionWordValidation:
    def test_rejects_non_string_text(self) -> None:
        err = _refusal(lambda: CaptionWord(text=5, start_sec=0.0, end_sec=1.0))  # type: ignore[arg-type]
        assert "CaptionWord.text must be a string" in str(err)

    def test_rejects_non_string_speaker_id(self) -> None:
        err = _refusal(
            lambda: CaptionWord(text="hi", start_sec=0.0, end_sec=1.0, speaker_id=7)  # type: ignore[arg-type]
        )
        assert "speaker_id must be a string or None" in str(err)

    def test_rejects_non_bool_ignored(self) -> None:
        err = _refusal(
            lambda: CaptionWord(text="hi", start_sec=0.0, end_sec=1.0, ignored="yes")  # type: ignore[arg-type]
        )
        assert "ignored must be a bool" in str(err)

    def test_rejects_end_before_start(self) -> None:
        err = _refusal(lambda: CaptionWord(text="hi", start_sec=2.0, end_sec=1.0))
        assert "must be >= start_sec" in str(err)


class TestCaptionCueValidation:
    def test_rejects_cue_without_lines(self) -> None:
        err = _refusal(lambda: CaptionCue(index=1, start_sec=0.0, end_sec=1.0, lines=()))
        assert "at least one line" in str(err)

    def test_rejects_zero_index(self) -> None:
        line = CaptionLine((_word("hi", 0.0, 0.5),))
        err = _refusal(lambda: CaptionCue(index=0, start_sec=0.0, end_sec=1.0, lines=(line,)))
        assert "CaptionCue.index must be an integer >= 1" in str(err)


class TestChunkConfigValidation:
    def test_rejects_non_bool_split_on_speaker_change(self) -> None:
        err = _refusal(
            lambda: CaptionChunkConfig(split_on_speaker_change="yes")  # type: ignore[arg-type]
        )
        assert "split_on_speaker_change must be a bool" in str(err)


class TestCaptionStyleValidation:
    def test_rejects_non_string_field_token(self) -> None:
        err = _refusal(lambda: CaptionStyle(name=5))  # type: ignore[arg-type]
        assert "CaptionStyle.name must be a string" in str(err)

    def test_rejects_zero_font_size(self) -> None:
        err = _refusal(lambda: CaptionStyle(font_size=0))
        assert "CaptionStyle.font_size must be an integer >= 1" in str(err)

    def test_rejects_alignment_above_nine(self) -> None:
        err = _refusal(lambda: CaptionStyle(alignment=10))
        assert "alignment must be in 1..9, got 10" in str(err)

    def test_rejects_horizontal_margins_filling_the_frame(self) -> None:
        err = _refusal(lambda: CaptionStyle(play_res_x=300, margin_l=150, margin_r=150))
        assert "horizontal margins must be smaller than play_res_x" in str(err)

    @pytest.mark.parametrize("field", ["margin_v", "margin_top"])
    def test_rejects_vertical_margin_filling_the_frame(self, field: str) -> None:
        err = _refusal(lambda: CaptionStyle(play_res_y=100, **{field: 100}))
        assert "vertical margins must be smaller than play_res_y" in str(err)

    @pytest.mark.parametrize("field", ["bold", "highlight_active_word", "uppercase", "boxed"])
    def test_rejects_non_bool_flags(self, field: str) -> None:
        err = _refusal(lambda: CaptionStyle(**{field: 1}))
        assert f"CaptionStyle.{field} must be bool" in str(err)


class TestWrapPacking:
    def test_words_that_cannot_fit_two_lines_start_a_new_cue(self) -> None:
        words = [_word("abcde", 0.0, 0.3), _word("fghij", 0.3, 0.6), _word("klmno", 0.6, 0.9)]
        cues = build_caption_cues(words, max_chars_per_line=5, max_lines=2)
        assert [cue.text for cue in cues] == ["abcde\nfghij", "klmno"]

    def test_three_line_limit_packs_greedily(self) -> None:
        words = [
            _word("aa", 0.0, 0.2),
            _word("bb", 0.2, 0.4),
            _word("cc", 0.4, 0.6),
            _word("dd", 0.6, 0.8),
            _word("ee", 0.8, 1.0),
        ]
        cues = build_caption_cues(words, max_chars_per_line=5, max_lines=3)
        assert len(cues) == 1
        assert [line.text for line in cues[0].lines] == ["aa bb", "cc dd", "ee"]

    def test_three_line_limit_splits_cue_when_lines_overflow(self) -> None:
        words = [_word(t, i * 0.2, i * 0.2 + 0.2) for i, t in enumerate(["aa", "bb", "cc", "dd"])]
        cues = build_caption_cues(words, max_chars_per_line=2, max_lines=3)
        assert [cue.text for cue in cues] == ["aa\nbb\ncc", "dd"]

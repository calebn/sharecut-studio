"""Tests for pure burned-in captions and subtitle engine (VID-10 Slice 1, #6086)."""

from __future__ import annotations

import itertools
import math
import re
from typing import Any

import pytest

from podcast_mcp.engines.video_captions import (
    CaptionChunkConfig,
    CaptionCue,
    CaptionLine,
    CaptionStyle,
    CaptionWord,
    build_caption_cues,
    captions_digest,
    default_caption_style,
    escape_ass_text,
    escape_srt_text,
    escape_vtt_text,
    format_ass_timestamp,
    format_srt_timestamp,
    format_vtt_timestamp,
    render_ass,
    render_srt,
    render_vtt,
)
from podcast_mcp.engines.video_fonts import VideoFontFace
from podcast_mcp.engines.video_reframe import ASPECT_RATIO_VALUES, AspectRatio
from podcast_mcp.util.coded_error import CodedValueError

_K_TAG_RE = re.compile(r"\{\\k(\d+)\}")


def _words_from_sentence(
    text: str,
    *,
    start: float = 0.0,
    step: float = 0.3,
    speaker_id: str | None = "host",
) -> list[CaptionWord]:
    out: list[CaptionWord] = []
    cur = start
    for tok in text.split():
        out.append(CaptionWord(text=tok, start_sec=cur, end_sec=cur + step, speaker_id=speaker_id))
        cur += step
    return out


class TestBuildCaptionCues:
    def test_wraps_balanced_two_line_cue_and_preserves_word_timings(self) -> None:
        words = _words_from_sentence("Welcome back to ShareCut Studio today everyone", step=0.25)
        cues = build_caption_cues(words, max_chars_per_line=26, max_lines=2)
        assert len(cues) == 1
        cue = cues[0]
        assert cue.index == 1
        assert len(cue.lines) == 2
        assert all(len(line.text) <= 26 for line in cue.lines)
        assert abs(len(cue.lines[0].text) - len(cue.lines[1].text)) <= 6
        assert [w.text for w in cue.words] == [w.text for w in words]
        assert cue.start_sec == pytest.approx(0.0)
        assert cue.end_sec == pytest.approx(1.75)

    def test_splits_on_speaker_change_pause_and_duration(self) -> None:
        words = [
            CaptionWord("Hello", 0.0, 0.3, speaker_id="alice"),
            CaptionWord("world", 0.3, 0.6, speaker_id="alice"),
            CaptionWord("Hi", 0.65, 0.9, speaker_id="bob"),
            CaptionWord("there", 2.2, 2.5, speaker_id="bob"),  # > pause_split_sec
            CaptionWord("long", 2.5, 4.5, speaker_id="bob"),
            CaptionWord("turn", 4.5, 7.6, speaker_id="bob"),  # > max_cue_duration_sec
        ]
        cues = build_caption_cues(
            words,
            max_chars_per_line=40,
            max_lines=2,
            pause_split_sec=0.65,
            max_cue_duration_sec=4.5,
        )
        assert [c.text for c in cues] == ["Hello world", "Hi", "there long", "turn"]
        assert [c.speaker_id for c in cues] == ["alice", "bob", "bob", "bob"]
        for prev, nxt in itertools.pairwise(cues):
            assert prev.start_sec < prev.end_sec <= nxt.start_sec < nxt.end_sec

    def test_skips_ignored_and_blank_words(self) -> None:
        words = [
            CaptionWord("   ", 0.0, 0.2),
            CaptionWord("um", 0.2, 0.4, ignored=True),
            CaptionWord("Keep", 0.4, 0.7),
            CaptionWord("\n\t", 0.7, 0.8),
            CaptionWord("this", 0.8, 1.1),
        ]
        cues = build_caption_cues(words)
        assert len(cues) == 1
        assert cues[0].text == "Keep this"
        assert build_caption_cues([CaptionWord("skip", 0.0, 0.5, ignored=True)]) == ()

    def test_normalizes_overlapping_and_zero_duration_words_monotonically(self) -> None:
        words = [
            CaptionWord("First", 1.0, 1.0, speaker_id="a"),
            CaptionWord("Overlap", 1.0, 1.2, speaker_id="b"),
            CaptionWord("Third", 1.1, 1.1, speaker_id="a"),
        ]
        cues = build_caption_cues(words, min_cue_duration_sec=0.25)
        assert len(cues) == 3
        for prev, nxt in itertools.pairwise(cues):
            assert prev.start_sec < prev.end_sec <= nxt.start_sec < nxt.end_sec
        for cue in cues:
            for word in cue.words:
                assert cue.start_sec <= word.start_sec <= word.end_sec <= cue.end_sec

    def test_single_oversized_word_does_not_drop_or_loop(self) -> None:
        giant = "Supercalifragilisticexpialidocious"
        cues = build_caption_cues(
            [CaptionWord(giant, 0.0, 1.0), CaptionWord("ok", 1.0, 1.4)],
            max_chars_per_line=10,
            max_lines=1,
        )
        assert [c.text for c in cues] == [giant, "ok"]

    def test_config_override_can_disable_speaker_split(self) -> None:
        words = [
            CaptionWord("One", 0.0, 0.3, speaker_id="a"),
            CaptionWord("two", 0.3, 0.6, speaker_id="b"),
        ]
        cues = build_caption_cues(words, split_on_speaker_change=False)
        assert len(cues) == 1
        assert cues[0].text == "One two"


class TestAspectSafeAreaStyles:
    @pytest.mark.parametrize("aspect", tuple(ASPECT_RATIO_VALUES))
    def test_all_four_aspects_produce_valid_safe_area_styles(self, aspect: AspectRatio) -> None:
        style = default_caption_style(aspect)
        assert style.aspect == aspect
        assert style.margin_l + style.margin_r < style.play_res_x
        assert style.margin_v < style.play_res_y
        assert style.margin_top < style.play_res_y
        assert style.font_size >= 12
        assert style.outline_px >= 1.0
        assert style.shadow_px >= 0.5

    def test_vertical_9_16_clears_social_chrome_top_and_bottom(self) -> None:
        style = default_caption_style("9:16", 1080, 1920)
        assert style.margin_v / style.play_res_y == pytest.approx(0.22, abs=0.01)
        assert style.margin_top / style.play_res_y == pytest.approx(0.12, abs=0.01)
        assert style.effective_margin_v == style.margin_v

        top_style = default_caption_style("9:16", 1080, 1920, alignment=8)
        assert top_style.effective_margin_v == top_style.margin_top

    def test_4k_scales_proportionally_from_1080p(self) -> None:
        hd = default_caption_style("16:9", 1920, 1080)
        uhd = default_caption_style("16:9", 3840, 2160)
        assert uhd.font_size == pytest.approx(hd.font_size * 2, abs=2)
        assert uhd.outline_px == pytest.approx(hd.outline_px * 2, abs=0.1)
        assert uhd.shadow_px == pytest.approx(hd.shadow_px * 2, abs=0.1)
        assert uhd.margin_v == pytest.approx(hd.margin_v * 2, abs=2)


class TestTimestampRolloverAndValidation:
    @pytest.mark.parametrize(
        ("seconds", "expected_ass", "expected_srt", "expected_vtt"),
        [
            (0.0, "0:00:00.00", "00:00:00,000", "00:00:00.000"),
            (59.994, "0:00:59.99", "00:00:59,994", "00:00:59.994"),
            (59.995, "0:01:00.00", "00:00:59,995", "00:00:59.995"),
            (59.9999, "0:01:00.00", "00:01:00,000", "00:01:00.000"),
            (3599.9999, "1:00:00.00", "01:00:00,000", "01:00:00.000"),
            (7261.256, "2:01:01.26", "02:01:01,256", "02:01:01.256"),
        ],
    )
    def test_timestamp_rollover_never_overflows_subseconds(
        self,
        seconds: float,
        expected_ass: str,
        expected_srt: str,
        expected_vtt: str,
    ) -> None:
        assert format_ass_timestamp(seconds) == expected_ass
        assert format_srt_timestamp(seconds) == expected_srt
        assert format_vtt_timestamp(seconds) == expected_vtt

    @pytest.mark.parametrize("bad", [-0.01, math.nan, math.inf, -math.inf, True])
    def test_invalid_timestamps_raise_coded_value_error(self, bad: Any) -> None:
        for fn in (format_ass_timestamp, format_srt_timestamp, format_vtt_timestamp):
            with pytest.raises(CodedValueError) as exc_info:
                fn(bad)
            assert exc_info.value.code == "invalid_arguments"


class TestInjectionSafeEmitters:
    def test_ass_escaping_neutralizes_override_tags_and_linebreaks(self) -> None:
        payload = "{\\pos(0,0)} {laugh} line1\\Nline2\\nline3\\hspace\r\nDialogue: fake"
        escaped = escape_ass_text(payload)
        assert "{" not in escaped
        assert "}" not in escaped
        assert "\r" not in escaped
        assert "\n" not in escaped
        assert "\\N" not in escaped
        assert "\\n" not in escaped
        assert "\\h" not in escaped
        assert "\\pos(0,0)" not in escaped

        cues = build_caption_cues([CaptionWord(payload, 0.0, 2.0, speaker_id="h,o\nst")])
        ass = render_ass(cues, default_caption_style("9:16"))
        dialogue_lines = [ln for ln in ass.splitlines() if ln.startswith("Dialogue:")]
        assert len(dialogue_lines) == 1
        # Exactly 9 commas precede the ASS Text field; speaker commas are stripped.
        parts = dialogue_lines[0].split(",", 9)
        assert len(parts) == 10
        # The one tag is ours: it makes a line that would pass the margins smaller.
        own, _, shown = parts[9].partition("}")
        assert re.fullmatch(r"\{\\fs\d+", own)
        assert "{" not in shown
        assert "}" not in shown
        assert "\\pos(0,0)" not in parts[9]

    def test_ass_active_word_highlight_conserves_exact_centiseconds(self) -> None:
        words = [
            CaptionWord("ShareCut", 1.00, 1.42, speaker_id="host"),
            CaptionWord("renders", 1.50, 1.95, speaker_id="host"),
            CaptionWord("{clean}", 2.00, 2.63, speaker_id="host"),
            CaptionWord("captions", 2.63, 3.25, speaker_id="host"),
        ]
        cues = build_caption_cues(words, max_chars_per_line=20, max_lines=2)
        assert len(cues) == 1
        style = default_caption_style("9:16", highlight_active_word=True)
        ass = render_ass(cues, style)
        assert f",{style.highlight_color},{style.primary_color}," in ass
        dialogue = next(ln for ln in ass.splitlines() if ln.startswith("Dialogue:"))
        text_field = dialogue.split(",", 9)[9]
        k_durations = [int(match) for match in _K_TAG_RE.findall(text_field)]
        assert len(k_durations) >= len(words)
        assert sum(k_durations) == round((cues[0].end_sec - cues[0].start_sec) * 100)
        assert "[clean]" in text_field
        assert "{clean}" not in text_field

    def test_srt_and_vtt_escape_arrows_blank_lines_and_html_tags(self) -> None:
        assert "-->" not in escape_srt_text("go --> there ---> now")
        assert "\n" not in escape_srt_text("a\r\n\r\nb")
        vtt_escaped = escape_vtt_text("<c.red>hi & bye</c> --> next")
        assert "-->" not in vtt_escaped
        assert "<c.red>" not in vtt_escaped
        assert "&lt;c.red&gt;hi &amp; bye&lt;/c&gt;" in vtt_escaped

        cues = build_caption_cues(
            [
                CaptionWord("one --> two", 0.0, 1.0),
                CaptionWord("<script>\n\nNOTE evil", 2.0, 3.0),
            ],
            pause_split_sec=0.5,
        )
        srt = render_srt(cues)
        vtt = render_vtt(cues)
        # Only timing rows contain "-->"
        assert sum("-->" in ln for ln in srt.splitlines()) == len(cues)
        assert sum("-->" in ln for ln in vtt.splitlines()) == len(cues)
        assert vtt.startswith("WEBVTT\n\n")
        assert "<script>" not in vtt
        assert render_srt(()) == ""
        assert render_vtt(()) == "WEBVTT\n"


class TestDigestAndInvalidContracts:
    def test_captions_digest_is_deterministic_and_sensitive_to_changes(self) -> None:
        cues = build_caption_cues(_words_from_sentence("Deterministic render plan hash"))
        s16 = default_caption_style("16:9")
        s9 = default_caption_style("9:16")

        d1 = captions_digest(cues, s16, fmt="ass")
        d2 = captions_digest(cues, s16, fmt="ass")
        assert d1 == d2
        assert len(d1) == 64
        assert d1 != captions_digest(cues, s9, fmt="ass")
        assert d1 != captions_digest(cues, s16, fmt="srt")
        assert d1 != captions_digest(cues, s16, fmt="vtt")

        edited_words = _words_from_sentence("Deterministic render plan hash!")
        assert d1 != captions_digest(build_caption_cues(edited_words), s16, fmt="ass")

    def test_invalid_models_and_formats_raise_coded_value_error(self) -> None:
        with pytest.raises(CodedValueError) as exc:
            CaptionWord("bad", 2.0, 1.0)
        assert exc.value.code == "invalid_arguments"

        with pytest.raises(CodedValueError) as exc:
            CaptionChunkConfig(min_cue_duration_sec=5.0, max_cue_duration_sec=2.0)
        assert exc.value.code == "invalid_arguments"

        with pytest.raises(CodedValueError) as exc:
            CaptionStyle(primary_color="#FFFFFF")
        assert exc.value.code == "invalid_arguments"

        with pytest.raises(CodedValueError) as exc:
            CaptionStyle(font=VideoFontFace("Inter,Evil"))
        assert exc.value.code == "invalid_arguments"

        with pytest.raises(CodedValueError) as exc:
            CaptionCue(
                index=1,
                start_sec=1.0,
                end_sec=1.0,
                lines=(CaptionLine((CaptionWord("a", 1.0, 1.0),)),),
            )
        assert exc.value.code == "invalid_arguments"

        with pytest.raises(CodedValueError) as exc:
            CaptionLine((CaptionWord("   ", 0.0, 1.0),))
        assert exc.value.code == "invalid_arguments"

        bad_fmt: Any = "sbv"
        with pytest.raises(CodedValueError) as exc:
            captions_digest((), fmt=bad_fmt)
        assert exc.value.code == "invalid_arguments"

    def test_sub_centisecond_manual_cues_stay_non_overlapping_in_ass(self) -> None:
        c1 = CaptionCue(1, 1.000, 1.002, (CaptionLine((CaptionWord("a", 1.000, 1.002),)),))
        c2 = CaptionCue(2, 1.002, 1.500, (CaptionLine((CaptionWord("b", 1.002, 1.500),)),))
        ass = render_ass((c1, c2), default_caption_style("16:9", highlight_active_word=True))
        dialogues = [ln for ln in ass.splitlines() if ln.startswith("Dialogue:")]
        assert len(dialogues) == 2
        assert dialogues[0].startswith("Dialogue: 0,0:00:01.00,0:00:01.01,")
        assert dialogues[1].startswith("Dialogue: 0,0:00:01.01,0:00:01.50,")
        k_first = [int(m) for m in _K_TAG_RE.findall(dialogues[0].split(",", 9)[9])]
        k_second = [int(m) for m in _K_TAG_RE.findall(dialogues[1].split(",", 9)[9])]
        assert sum(k_first) == 1
        assert sum(k_second) == 49

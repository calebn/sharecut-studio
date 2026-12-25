"""Tests for pure burned-in captions and subtitle engine (VID-10 Slice 1, #6086)."""

from __future__ import annotations

import itertools
import math
import re
from itertools import pairwise
from typing import Any

import pytest

from podcast_mcp.engines.video_caption_text import (
    escape_ass_text,
    escape_srt_text,
    escape_vtt_text,
    spaced,
)
from podcast_mcp.engines.video_captions import (
    CaptionChunkConfig,
    CaptionCue,
    CaptionLine,
    CaptionStyle,
    CaptionWord,
    build_caption_cues,
    captions_digest,
    default_caption_style,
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
            CaptionWord("First", 1.0, 1.5, speaker_id="a"),
            CaptionWord("Overlap", 1.1, 2.0, speaker_id="b"),
            CaptionWord("Third", 2.2, 2.2, speaker_id="a"),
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

    def test_two_people_at_once_get_one_caption_after_the_other(self) -> None:
        words = [
            *_words_from_sentence("so what I wanted to say is this", start=2.0, speaker_id="a"),
            *_words_from_sentence("no wait let me finish", start=2.7, speaker_id="b"),
            *_words_from_sentence("go on", start=9.0, speaker_id="a"),
        ]
        cues = build_caption_cues(words)
        assert [cue.text for cue in cues] == [
            "so what I wanted to say is this",
            "no wait let me finish",
            "go on",
        ]
        assert cues[0].end_sec == pytest.approx(words[7].end_sec)
        assert cues[1].start_sec == cues[0].end_sec

    def test_a_listener_does_not_split_the_speakers_caption(self) -> None:
        words = _words_from_sentence("the thing that nobody tells you", speaker_id="a")
        words.append(CaptionWord("Yeah", 0.6, 0.9, speaker_id="b"))
        assert [cue.text for cue in build_caption_cues(words)] == [
            "the thing that nobody tells you"
        ]

    def test_an_answer_in_a_pause_gets_its_caption_between_the_two_parts(self) -> None:
        words = [
            *_words_from_sentence("do you agree with that plan", speaker_id="a"),
            CaptionWord("No.", 1.85, 2.2, speaker_id="b"),
            *_words_from_sentence("really tell me why then", start=2.35, speaker_id="a"),
        ]
        assert [cue.text for cue in build_caption_cues(words)] == [
            "do you agree with that plan",
            "No.",
            "really tell me why then",
        ]

    def test_who_begins_and_is_talked_over_keeps_the_caption(self) -> None:
        words = [
            CaptionWord("But", 1.0, 1.5, speaker_id="a"),
            *_words_from_sentence("no wait let me finish", start=1.1, speaker_id="b"),
        ]
        assert [cue.text for cue in build_caption_cues(words)] == ["But", "no wait let me finish"]

    def test_a_long_caption_makes_the_next_two_seconds_late_at_most(self) -> None:
        words = [
            *_words_from_sentence("so what I wanted to say is this one thing", step=0.4),
            *_words_from_sentence("no wait let me finish", start=0.5, speaker_id="b"),
            CaptionWord("Later", 9.0, 9.4),
        ]
        cues = build_caption_cues(words)
        assert [cue.start_sec for cue in cues] == [0.0, 2.5, 9.0]

    @pytest.mark.parametrize(("room", "lines"), [(36, 2), (10, 1)])
    def test_captions_keep_up_with_four_people_who_never_stop(self, room: int, lines: int) -> None:
        words = [
            CaptionWord(f"{who}{n}", at + n * 0.3, at + n * 0.3 + 0.3, speaker_id=who)
            for at, who in enumerate("abcd")
            for n in range(1000)
        ]
        cues = build_caption_cues(words, max_chars_per_line=room, max_lines=lines)
        assert sorted(w.text for cue in cues for w in cue.words) == sorted(w.text for w in words)
        begun = {word.text: word.start_sec for word in words}
        assert max(cue.start_sec - begun[cue.words[0].text] for cue in cues) < 2.05
        assert all(before.end_sec <= after.start_sec for before, after in pairwise(cues))

    def test_who_talks_at_the_same_time_at_the_end_is_captioned_before_it(self) -> None:
        words = [
            *_words_from_sentence("and that is why we should all go home now", start=20.0),
            *_words_from_sentence("no let me finish this", start=21.5, speaker_id="b"),
        ]
        cues = build_caption_cues(words)
        assert cues[1].start_sec == pytest.approx(max(word.end_sec for word in words) - 1.0)

    def test_a_late_caption_stays_for_a_second(self) -> None:
        words = [
            CaptionWord("Wonderful", 0.0, 2.0, speaker_id="a"),
            CaptionWord("yes", 1.0, 2.1, speaker_id="b"),
            CaptionWord("no", 2.2, 2.4, speaker_id="c"),
            CaptionWord("Later", 9.0, 9.4, speaker_id="a"),
        ]
        spans = [(cue.start_sec, cue.end_sec) for cue in build_caption_cues(words)]
        assert spans[:3] == [(0.0, 2.0), (2.0, 3.0), (3.0, 4.0)]

    def test_a_long_caption_said_quickly_stays_up_over_the_start_of_the_next(self) -> None:
        words = [
            CaptionWord("the Institute of Technology in Lausanne", 0.0, 0.4, speaker_id="a"),
            *_words_from_sentence("yes that is where it began", start=0.5, speaker_id="b"),
            CaptionWord("Later", 9.0, 9.4),
        ]
        assert build_caption_cues(words)[0].end_sec == 1.0

    def test_captions_catch_up_after_two_people_talked_at_once(self) -> None:
        talk = "one two three four five six seven eight nine ten " * 12
        words = [
            *_words_from_sentence(talk, step=0.3, speaker_id="a"),
            *_words_from_sentence(talk[:200], start=1.0, step=0.3, speaker_id="b"),
        ]
        cues = build_caption_cues(words)
        assert sum(len(cue.words) for cue in cues) == len(words)
        assert cues[-1].end_sec == pytest.approx(words[119].end_sec, abs=0.5)

    def test_a_short_caption_stays_up_but_not_over_the_next(self) -> None:
        words = [
            CaptionWord("Exactly.", 1.0, 1.2),
            CaptionWord("Right.", 5.0, 5.2, speaker_id="a"),
            CaptionWord("So", 5.6, 7.0, speaker_id="b"),
        ]
        spans = [(cue.start_sec, cue.end_sec) for cue in build_caption_cues(words)]
        assert spans == [(1.0, 2.0), (5.0, 5.6), (5.6, 7.0)]

    def test_a_word_corrected_to_several_wraps_and_shares_its_time(self) -> None:
        corrected = CaptionWord("the Institute of Technology", 1.0, 3.4)
        (cue,) = build_caption_cues([corrected], max_chars_per_line=14)
        assert cue.text == "the Institute\nof Technology"
        starts = [word.start_sec for word in cue.words]
        assert starts == pytest.approx([1.0, 1.3, 2.2, 2.4])

    @pytest.mark.parametrize(
        ("said", "then", "shown"),
        [("New York City", "is", "New York City is"), ("今天我们", "来谈谈", "今天我们来谈谈")],
    )
    def test_the_parts_of_a_word_stay_before_a_next_one_that_overlaps(
        self, said: str, then: str, shown: str
    ) -> None:
        words = [CaptionWord(said, 1.0, 2.0), CaptionWord(then, 1.4, 2.1)]
        (cue,) = build_caption_cues(words)
        assert cue.text == shown
        lines = build_caption_cues(words, max_chars_per_line=4, max_lines=1)
        assert spaced([cue.text for cue in lines]) == shown

    @pytest.mark.parametrize("apart", [False, True])
    def test_no_line_starts_with_a_small_kana_or_closing_punctuation(self, apart: bool) -> None:
        said = "スーパーマーケットへ行った。とても「安い」です。"
        words = _words_from_sentence(" ".join(said) if apart else said)
        for room in range(6, 20):
            cues = build_caption_cues(words, max_chars_per_line=room)
            lines = [line.text for cue in cues for line in cue.lines]
            assert "".join(lines) == said
            assert not [line for line in lines if line[0] in "ーッっ。」" or line[-1] == "「"]

    def test_punctuation_is_marked_with_the_letter_beside_it(self) -> None:
        (cue,) = build_caption_cues([CaptionWord("「安い」です。", 0.0, 2.0)])
        assert [word.text for word in cue.words] == ["「安", "い」", "で", "す。"]

    @pytest.mark.parametrize(
        ("said", "shown"),
        [
            ("今天 我们 来 谈谈", "今天我们\n来谈谈"),
            ("今天我们来谈谈", "今天我们\n来谈谈"),
            ("これは「番組」です", "これは\n「番組」\nです"),
            ("오늘 우리 는", "오늘 우리\n는"),
        ],
    )
    def test_only_korean_has_spaces_between_wide_letters(self, said: str, shown: str) -> None:
        words = _words_from_sentence(said)
        (cue,) = build_caption_cues(words, max_chars_per_line=9, max_lines=3)
        assert cue.text == shown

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

        line = CaptionLine((CaptionWord(payload, 0.0, 2.0),))
        cues = [CaptionCue(1, 0.0, 2.0, (line,), speaker_id="h,o\nst")]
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

    def test_ass_marks_only_the_word_being_said_until_the_next_one(self) -> None:
        words = [
            CaptionWord("ShareCut", 1.00, 1.42, speaker_id="host"),
            CaptionWord("renders", 1.50, 1.95, speaker_id="host"),
            CaptionWord("{clean}", 2.00, 2.63, speaker_id="host"),
            CaptionWord("captions", 2.63, 3.25, speaker_id="host"),
        ]
        cues = build_caption_cues(words, max_chars_per_line=20, max_lines=2)
        assert len(cues) == 1
        style = default_caption_style("9:16", highlight_active_word=True)
        dialogues = [
            line.split(",", 9)
            for line in render_ass(cues, style).splitlines()
            if line.startswith("Dialogue:")
        ]
        end = format_ass_timestamp(cues[0].end_sec)
        turns = ["0:00:01.00", "0:00:01.50", "0:00:02.00", "0:00:02.63", end]
        assert [(d[1], d[2]) for d in dialogues] == list(pairwise(turns))
        on, off = "{\\1c&H00D4FF&\\3c&H000000&}", "{\\1c&HFFFFFF&\\3c&H000000&}"
        shown = ["ShareCut", "renders", "[clean]", "captions"]
        for dialogue, word in zip(dialogues, shown, strict=True):
            assert f"{on}{word}{off}" in dialogue[9]
            assert re.sub(r"\{[^}]*\}", "", dialogue[9]).replace("\\N", " ").split() == shown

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

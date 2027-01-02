"""Chinese, Japanese and Thai have no spaces between words, and marks of their own (#1449)."""

from __future__ import annotations

import pytest

from podcast_mcp.clips.social import propose_social_clips
from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.transcript_replace import (
    apply_transcript_replacement,
    plan_transcript_replacement,
)
from podcast_mcp.edits.transcript_search import (
    combined_transcript_dict,
    phrase_matches,
    search_transcript,
)
from podcast_mcp.engines.transcript_sync import rebuild_combined
from podcast_mcp.engines.utterance_runs import build_track_word_summary, row_word_ordinals
from podcast_mcp.engines.video_caption_text import columns
from podcast_mcp.export.readable_transcript import ReadableEntry, readable_turns
from podcast_mcp.export.transcript import CaptionLimits, render_transcript_formats
from podcast_mcp.models import CombinedTranscript, CombinedUtterance, EpisodeProject
from podcast_mcp.services.collaboration.guest_transcript_rows import guest_transcript
from podcast_mcp.services.document_sync.projection_mapper import (
    map_transcript_utterances_to_timeline,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.sentences import ends_sentence
from podcast_mcp.util.word_spacing import spaced, word_count
from test_phrase_edits import _talk

STOP, COMMA, ASKS = "\u3002", "\uff0c", "\uff1f"
CHINESE = [*"我们今天聊播客", f"剪辑{STOP}"]
THAI = ["วันนี้", "เรา", "คุย", "กัน"]


def _speaking(words: list[str]) -> EpisodeProject:
    project = _talk(words)
    rebuild_combined(project, defaults=load_defaults())
    return project


@pytest.mark.parametrize(
    ("texts", "line"),
    [
        (CHINESE, f"我们今天聊播客剪辑{STOP}"),
        (["用", "AI", "剪辑"], "用 AI 剪辑"),
        (THAI, "วันนี้เราคุยกัน"),
        (["안녕", "하세요"], "안녕 하세요"),
        (["two", "words"], "two words"),
        ([], ""),
    ],
)
def test_words_are_joined_as_they_are_read(texts, line):
    assert spaced(texts) == line


@pytest.mark.parametrize(
    ("words", "line"), [(CHINESE, f"我们今天聊播客剪辑{STOP}"), (THAI, "วันนี้เราคุยกัน")]
)
def test_the_script_and_every_export_have_no_spaces_there(words, line):
    project = _speaking(words)
    assert [turn.text for turn in project.combined_transcript.utterances] == [line]
    files = render_transcript_formats(
        project, load_defaults(), ["txt", "md", "srt", "vtt", "readable.txt"]
    )
    assert [name for name, text in files.items() if line not in text] == []


def test_a_thai_vowel_mark_takes_no_room_in_a_caption():
    assert columns("ที่") == 1


def test_a_caption_ends_at_a_chinese_sentence():
    first = [*"这是第一句话我们说得很长", f"的{STOP}"]
    second = [*"然后第二句也很长而且还没有说", f"完{ASKS}"]
    text = render_transcript_formats(
        _speaking([*first, *second]),
        load_defaults(),
        ["srt"],
        CaptionLimits(max_duration_sec=8, max_chars_per_line=20, max_lines=2),
    )["srt"]
    cues = [block.splitlines()[2:] for block in text.split("\n\n") if block]
    assert "".join(cues[0]) == "".join(first)


def test_a_long_chinese_text_gets_paragraphs():
    sentence = "我们说" * 30 + STOP
    [turn] = readable_turns([ReadableEntry("Ana", 0.0, sentence * 6)])
    assert "".join(turn.paragraphs) == sentence * 6
    assert len(turn.paragraphs) > 1
    assert all(paragraph.endswith(STOP) for paragraph in turn.paragraphs)


@pytest.mark.parametrize("query", ["播客", "播 客", "播客剪辑", f"聊播客{COMMA}剪辑"])
def test_an_assistant_finds_a_phrase_however_it_is_typed(query):
    project = _speaking(CHINESE)
    found = search_transcript(project, query, defaults=load_defaults())
    places = [(m.word_start_index, m.word_end_index) for m in found if m.word_end_index is not None]
    assert places == [
        (m.word_start_index, m.word_end_index) for m in phrase_matches(project, query)
    ]
    assert len(places) == 1
    assert found[0].text == f"我们今天聊播客剪辑{STOP}"


def test_search_says_when_a_chinese_phrase_is_not_there():
    assert search_transcript(_speaking(CHINESE), "音乐", defaults=load_defaults()) == []


def test_replace_finds_whole_words_only_and_keeps_their_marks():
    project = _talk(["播", f"客{COMMA}", "播客", "剪辑"])
    plan = plan_transcript_replacement(project, "播客", "博客")
    assert [(m.before, m.after) for m in plan.preview().matches] == [
        (f"播客{COMMA}", f"博客{COMMA}"),
        ("播客", "博客"),
    ]
    assert plan_transcript_replacement(project, "客剪", "x").matches == ()
    assert apply_transcript_replacement(project, plan) == 2
    words = project.transcripts[0].words
    assert [word.text for word in words] == [f"博客{COMMA}", "博客", "剪辑"]
    assert (words[0].start, words[0].end) == (0.1, 1.0)
    assert (words[1].start, words[1].end) == (1.1, 1.5)


def test_replace_takes_a_phrase_with_a_mark_inside_it():
    project = _talk(["你", f"好{COMMA}", "世", "界"])
    [match] = plan_transcript_replacement(project, f"你好{COMMA}世界", "大家好").preview().matches
    assert (match.start_word_index, match.end_word_index) == (0, 3)
    with pytest.raises(CodedValueError):
        plan_transcript_replacement(project, COMMA, "x")


def test_a_muted_word_parts_a_chinese_phrase():
    project = _talk(["播", "嗯", "客"])
    project.transcripts[0].words[1].ignored = True
    assert plan_transcript_replacement(project, "播客", "博客").matches == ()


@pytest.mark.parametrize(
    "word", [f"吗{ASKS}", f"了{STOP}\u300d", "नमस्ते\u0964", "ماذا\u061f", "សួស្តី\u17d4", "ကောင်း\u104b"]
)
def test_a_sentence_ends_at_the_marks_of_its_language(word):
    assert ends_sentence(word)
    assert not ends_sentence(f"了{COMMA}")


@pytest.mark.parametrize(
    "text",
    [
        "我们为什么要重新开始做播客" * 3 + STOP,
        "เราจะคุยกันเรื่องพอดแคสต์" * 4,
        "हम पॉडकास्ट बनाने के बारे में बात करेंगे और बहुत कुछ\u0964",
        "كيف نبدأ بودكاست جديد من البيت من غير ميزانية كبيرة أو خبرة\u061f",
    ],
    ids=["zh", "th", "hi", "ar"],
)
def test_clips_are_suggested_in_every_language(text):
    project = EpisodeProject.create("t", "/tmp/ws")
    project.combined_transcript = CombinedTranscript(
        utterances=[
            CombinedUtterance(track_id="host", speaker="Host", start=100.0, end=120.0, text=text)
        ]
    )
    [clip] = propose_social_clips(project, load_defaults())
    assert "complete_thought" in clip.reasons
    assert "good_length" in clip.reasons


def test_letters_stand_for_words_where_there_are_no_spaces():
    assert word_count("three short words") == 3
    assert word_count("我们今天要聊一聊播客剪辑") in range(5, 10)


def test_a_row_of_an_older_project_is_still_matched_to_its_words():
    words = _talk(["我", "们", "好"]).transcripts[0].words
    words[2].start = words[2].end = words[1].end
    end = words[1].end
    rows = [
        row_word_ordinals(
            words, build_track_word_summary(words).raw_intervals, words[0].start, end, text, [2]
        )
        for text in ("我 们 好", "我们好")
    ]
    assert rows == [[0, 1, 2]] * 2


def test_two_titles_keep_their_space_unless_the_language_has_none():
    assert spaced(["《기생충》", "《올드보이》"]) == "《기생충》 《올드보이》"
    assert spaced(["《活着》", "《霸王别姬》"]) == "《活着》《霸王别姬》"


def test_a_korean_name_in_quote_marks_is_not_found_across_words():
    project = _speaking(["개나", "리를", "봤다"])
    assert search_transcript(project, "「나리」", defaults=load_defaults()) == []
    assert phrase_matches(project, "「나리」") == []


def test_a_long_chinese_quote_is_found_past_a_cut_word_only_when_asked():
    project = _speaking([*"我们今天聊播客剪辑的事情"] * 3)
    project.transcripts[0].words[14].suppressed = True
    quote = "我们今天聊播客剪辑的事情" * 2

    def words(**asked):
        found = search_transcript(project, quote, defaults=load_defaults(), **asked)
        return [m.word_start_index for m in found if m.word_start_index is not None]

    assert words() == []
    assert words(include_suppressed=True) == [0]


@pytest.mark.parametrize("include_words", [False, True])
def test_a_row_says_when_its_words_are_split_otherwise(include_words):
    def row(words: list[str]) -> dict:
        project = _speaking(words)
        view = map_transcript_utterances_to_timeline(
            project, combined_transcript_dict(project), include_words=include_words
        )
        return view["utterances"][0]

    apart, joined, moved = row(["中国", "人"]), row(["中国人"]), row(["中", "国人"])
    assert apart["text"] == joined["text"] == moved["text"]
    assert len({apart["word_split"], joined["word_split"], moved["word_split"]}) == 3
    assert "word_split" not in row(["two", "words"])
    [guest] = guest_transcript({"utterances": [apart]})["utterances"]
    assert guest["word_split"] == apart["word_split"]


def _lift(project: EpisodeProject, start: float, end: float) -> None:
    """Leave a silence there, so the transcript keeps a word that nobody hears."""
    clip, *others = project.clips
    later = clip.timeline_start + end - clip.source_start
    after = {"id": "after", "source_start": end, "timeline_start": later}
    project.clips = [
        clip.model_copy(update={"source_end": start}),
        clip.model_copy(update=after),
        *others,
    ]


@pytest.mark.parametrize("hide", ["ignored", "suppressed", "cut"])
@pytest.mark.parametrize(
    ("shown", "text"), [(("今天", "我们"), "今天我们"), (("Hello", "there"), "Hello there")]
)
@pytest.mark.parametrize("cut_words", [False, True])
def test_a_guest_cannot_tell_how_long_a_hidden_word_is(hide, cut_words, shown, text):
    def split(hidden: str) -> int | None:
        project = _speaking([shown[0], hidden, shown[1]])
        word = project.transcripts[0].words[1]
        if hide == "cut":
            _lift(project, word.start, word.end)
        else:
            setattr(word, hide, True)
        view = map_transcript_utterances_to_timeline(project, combined_transcript_dict(project))
        [row] = guest_transcript(view, cut_words=cut_words)["utterances"]
        if hide == "cut" and cut_words:
            return None  # an Editor reads what was cut
        assert row["text"] == text
        return row.get("word_split")

    assert split("张三") == split("保密的公司名字")
    assert (split("张三") is None) == (" " in text or (hide == "cut" and cut_words))

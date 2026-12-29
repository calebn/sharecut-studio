"""Names, notes and suggestions of a show that isn't in English (#1449)."""

from __future__ import annotations

import unicodedata
from pathlib import Path

import pytest

from podcast_mcp.edits.tighten.repeats import _collect_repetition_candidates
from podcast_mcp.export.transcript import TimelineUtterance
from podcast_mcp.feed.grounded_copy import check_bullet_grounding, clean_plain_copy
from podcast_mcp.models import TranscriptWord
from podcast_mcp.services.app import project_file_download_name
from podcast_mcp.util.file_stem import clip_stem, is_clip_stem
from podcast_mcp.util.text import cut_at_word, lexicon_form, truncate_at_word


def _issues(said: str, note: str) -> list[str]:
    spoken = [TimelineUtterance("Ana", said, 0.0, 20.0)]
    return [issue.kind for issue in check_bullet_grounding(note, 5.0, spoken)]


@pytest.mark.parametrize(
    ("said", "true_note", "made_up"),
    [
        ("我们今天聊播客剪辑的技巧", "播客剪辑的技巧", "如何在家里种植番茄"),
        ("ポッドキャストの編集について話します", "編集について", "トマトの育て方について話します"),
        ("วันนี้เราคุยกันเรื่องการตัดต่อพอดแคสต์", "การตัดต่อพอดแคสต์", "วิธีปลูกมะเขือเทศที่บ้าน"),
        (
            "Сегодня мы обсуждаем монтаж подкастов дома",
            "Обсудили монтаж подкаста дома",
            "Выращивание помидоров зимой",
        ),
        ("Сегодня пришла Анна Петрова", "Разговор про Анну Петрову", "Выращивание помидоров зимой"),
        ("오늘은 김민수와 이야기합니다", "김민수의 이야기", "집에서 토마토를 재배하는 방법"),
        ("نتحدث عن البودكاست", "بودكاست", "زراعة الطماطم في الشتاء"),
        (
            "आज हम पॉडकास्ट संपादन के बारे में बात करेंगे",
            "पॉडकास्ट संपादन",
            "घर पर टमाटर उगाना",
        ),
        ("José García habla de edición", "¿Edición con José García?", "Cultivar tomates"),
    ],
    ids=["zh", "ja", "th", "ru", "ru-name", "ko", "ar", "hi", "es"],
)
def test_a_note_is_checked_in_the_language_of_the_show(said, true_note, made_up):
    assert _issues(said, true_note) == []
    assert "unsupported_claim" in _issues(said, made_up)


def test_a_name_with_an_accent_is_checked_whole():
    assert _issues("we talk to José about tape", "We talk to José") == []
    assert "unsupported_name" in _issues("we talk to José about tape", "We talk to Élodie")


def _doubled(text: str, language: str) -> int:
    words = [
        TranscriptWord(text=word, start=at / 2, end=at / 2 + 0.4)
        for at, word in enumerate(text.split())
    ]
    found = _collect_repetition_candidates(words, "host", {"filler_words": []}, language=language)
    return len(found)


@pytest.mark.parametrize(
    ("text", "language", "found"),
    [
        ("我 的 妈 妈 说", "zh", 0),
        ("我 我 想 说", "zh", 1),
        ("今天 今天 我", "zh", 1),
        ("今日 は は", "ja", 1),
        ("nous nous parlons", "fr", 0),
        ("le le chat", "fr", 1),
        ("nous nous", "en", 1),
    ],
)
def test_a_word_that_is_correct_twice_is_no_repeat(text, language, found):
    assert _doubled(text, language) == found


def test_a_long_text_without_spaces_keeps_most_of_itself():
    text = "你好 " + "我们今天聊播客剪辑的技巧" * 20
    assert len(truncate_at_word(text, 72)) == 72
    assert len(clean_plain_copy(text, max_chars=72)) == 72
    assert truncate_at_word("one two three", 9) == "one two…"
    thai = "ที่" * 10
    assert unicodedata.category(cut_at_word(thai, 4)[-1]) != "Lo"
    assert cut_at_word(thai, 4) == "ที่"


def test_an_accent_is_the_same_however_it_is_spelled():
    assert lexicon_form(unicodedata.normalize("NFD", "Café,")) == "café"


@pytest.mark.parametrize(
    ("name", "fits"),
    [
        ("最好的片段", True),
        ("हिन्दी-क्लिप", True),
        ("Best_hook-2", True),
        ("x" * 80, True),
        ("x" * 81, False),
        ("好" * 54, False),
        ("a.b", False),
        ("a b", False),
        ("-a", False),
        ("../a", False),
        ("", False),
        ("1\ufe0f\u20e3", False),
        (unicodedata.normalize("NFD", "é"), False),
    ],
)
def test_a_clip_can_have_a_name_in_any_language(name, fits):
    assert is_clip_stem(name) is fits


@pytest.mark.parametrize(
    ("name", "stem"),  # the same as in ``videoExportDraft.test.ts``
    [
        (unicodedata.normalize("NFD", "Café, day 2"), "Café-day-2"),
        ("हिन्दी क्लिप 1\ufe0f\u20e3", "हिन्दी-क्लिप-1"),
        ("\U0001f389!", ""),
        ("v1.2 - hook", "v1-2---hook"),
        ("好" * 99, "好" * 53),
        ("x" * 99, "x" * 80),
    ],
)
def test_all_clips_get_the_names_that_the_browser_gives_one(name, stem):
    assert clip_stem(name) == stem


def test_a_downloaded_project_is_named_after_its_folder():
    name = project_file_download_name(Path("/shows/播客 第一集/episode.sharecut"), 0.0)
    assert name.startswith("播客-第一集-")

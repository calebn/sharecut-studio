from __future__ import annotations

import json
import sys
import unicodedata
from pathlib import Path
from typing import Any

import pytest

from podcast_mcp.edits.chapter_rules import chapter_edit_refusal, chapter_name, chapter_title
from podcast_mcp.models import ChapterMarker

GOLDEN: dict[str, Any] = json.loads(
    (Path(__file__).parent / "fixtures" / "feed" / "chapter_rules.json").read_text(encoding="utf-8")
)
CHAPTERS = [ChapterMarker(time=row["at"], title=row["title"]) for row in GOLDEN["chapters"]]
INDEX = {row["id"]: index for index, row in enumerate(GOLDEN["chapters"])}


@pytest.mark.parametrize("case", GOLDEN["cases"], ids=lambda case: case["name"])
def test_chapter_rules_golden(case: dict[str, Any]) -> None:
    index = None if case["id"] is None else INDEX[case["id"]]
    refusal = chapter_edit_refusal(CHAPTERS, float(case["at"]), case["title"], index=index)
    if case["refused"] is None:
        assert refusal is None
    else:
        assert refusal is not None
        assert refusal.code == case["refused"]["code"]
        assert str(refusal) == case["refused"]["message"]


def test_chapter_name_of_a_blank_title_is_a_chapter() -> None:
    assert chapter_name(ChapterMarker(time=1.0, title="  ")) == "A chapter"
    assert chapter_name(ChapterMarker(time=1.0, title=" Intro ")) == "Intro"


def test_chapter_title_trims_exactly_the_set_the_gui_trims() -> None:
    expected = {
        chr(point)
        for point in range(sys.maxunicode + 1)
        if not 0xD800 <= point <= 0xDFFF
        and (
            chr(point).isspace()
            or unicodedata.category(chr(point)) in ("Cc", "Cf")
            or 0x13439 <= point <= 0x1343F
        )
    }
    trimmed = {
        chr(point)
        for point in range(sys.maxunicode + 1)
        if not 0xD800 <= point <= 0xDFFF and chapter_title(f"{chr(point)}x{chr(point)}") == "x"
    }
    assert trimmed == expected
    assert chapter_title("\x1fA \x85 B\ufeff") == "A \x85 B"
    assert chapter_title("A\n") == "A"
    for blank in ("\u200b", "\u2060", "\u00ad", "\u180e", "\u200c", "\u200d", "\U00013439"):
        assert chapter_title(blank) == ""
        assert chapter_title(f"{blank}Intro{blank}") == "Intro"
    # Interior ZWJ/ZWNJ and trailing variation selectors are preserved.
    assert chapter_title("\U0001f468\u200d\U0001f469\u200d\U0001f467") == (
        "\U0001f468\u200d\U0001f469\u200d\U0001f467"
    )
    assert chapter_title("\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645") == (
        "\u0645\u06cc\u200c\u062e\u0648\u0627\u0647\u0645"
    )
    assert chapter_title("\u2764\ufe0f") == "\u2764\ufe0f"

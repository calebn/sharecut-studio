from __future__ import annotations

import json
import sys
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


TRIMMED = (
    "\t\n\x0b\x0c\r\x1c\x1d\x1e\x1f \x85\xa0\u1680"
    "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000\ufeff"
)


def test_chapter_title_trims_exactly_the_set_the_gui_trims() -> None:
    trimmed = {
        chr(point)
        for point in range(sys.maxunicode + 1)
        if not 0xD800 <= point <= 0xDFFF and chapter_title(f"{chr(point)}x{chr(point)}") == "x"
    }
    assert trimmed == set(TRIMMED)
    assert chapter_title("\x1fA \x85 B\ufeff") == "A \x85 B"
    assert chapter_title("A\n") == "A"

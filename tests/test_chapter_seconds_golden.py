from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from podcast_mcp.feed.notes import clock
from podcast_mcp.util.chapter_clock import chapter_clock, chapter_second

CASES: list[dict[str, Any]] = json.loads(
    (Path(__file__).parent / "fixtures" / "feed" / "chapter_seconds.json").read_text(
        encoding="utf-8"
    )
)["cases"]


@pytest.mark.parametrize("case", CASES, ids=lambda case: str(case["at"]))
def test_chapter_second_matches_notes_clock(case: dict[str, Any]) -> None:
    at = float(case["at"])
    assert chapter_second(at) == case["second"]
    assert chapter_clock(at) == case["clock"]
    assert clock(at) == case["clock"]

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from feed_helpers import inputs, make_project
from podcast_mcp.edits.chapter_rules import collapse_shared_seconds
from podcast_mcp.edits.comment_remap import chapter_fates_for_cut, remap_chapters_for_cut
from podcast_mcp.feed.chapter_checks import CHAPTER_CHECKS
from podcast_mcp.feed.fields import Found
from podcast_mcp.feed.model import Derived, FeedChapter
from podcast_mcp.feed.notes import clean_text
from podcast_mcp.feed.resolve import resolve
from podcast_mcp.models import ChapterMarker

GOLDEN: dict[str, Any] = json.loads(
    (Path(__file__).parent / "fixtures" / "feed" / "chapter_checks.json").read_text(
        encoding="utf-8"
    )
)
CASES = {case["name"]: case for case in GOLDEN["cases"]}


def _found(case: dict[str, Any]) -> Found:
    chapters = [
        FeedChapter(at=row["at"], title=clean_text(row["title"])) for row in case["chapters"]
    ]
    return Found(chapters, Derived(rule="test"))


def _run(case: dict[str, Any]) -> list[tuple[str, str]]:
    found = _found(case)
    return [
        (finding.severity, finding.message)
        for check in CHAPTER_CHECKS
        for finding in check(None, found)  # type: ignore[arg-type]
    ]


@pytest.mark.parametrize("case", GOLDEN["cases"], ids=lambda case: case["name"])
def test_chapter_checks_golden(case: dict[str, Any]) -> None:
    expected = [(row["severity"], row["message"]) for row in case["findings"]]
    assert _run(case) == expected


def test_findings_are_unique_per_message() -> None:
    for case in GOLDEN["cases"]:
        messages = [message for _, message in _run(case)]
        assert len(messages) == len(set(messages))


def test_resolve_reports_chapter_trouble_on_item_chapters(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    case = CASES["two blanks"]
    project.chapters = [
        ChapterMarker(time=row["at"], title=row["title"]) for row in case["chapters"]
    ]

    view = resolve(inputs(project), {})

    mine = [f for f in view.findings if f.key == "item.chapters"]
    assert [(f.severity, f.message, f.platform, f.fix) for f in mine] == [
        (row["severity"], row["message"], None, None) for row in case["findings"]
    ]


def test_a_cut_shift_that_lands_two_chapters_in_one_second_is_kept_and_named(
    tmp_path: Path,
) -> None:
    case = CASES["shifted pair"]
    before = [
        ChapterMarker(time=at, title=f"Chapter {i}") for i, at in enumerate(case["shiftedFrom"])
    ]

    fates = chapter_fates_for_cut(before, 10.0, 10.3, collapse=False)
    assert collapse_shared_seconds(before, fates) == set()
    after = remap_chapters_for_cut(before, 10.0, 10.3)
    assert len(after) == 2

    project = make_project(tmp_path)
    project.chapters = after
    view = resolve(inputs(project), {})

    assert "2 chapters start at 0:10" in [f.message for f in view.findings]

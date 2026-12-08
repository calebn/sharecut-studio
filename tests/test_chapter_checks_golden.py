from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from feed_helpers import inputs, make_project
from podcast_mcp.cli.feed import _show_text
from podcast_mcp.edits.chapter_rules import collapse_shared_seconds
from podcast_mcp.edits.comment_remap import chapter_fates_for_cut, remap_review_anchors_for_cuts
from podcast_mcp.feed.chapter_checks import CHAPTER_CHECKS
from podcast_mcp.feed.fields import Found
from podcast_mcp.feed.model import Derived, FeedChapter
from podcast_mcp.feed.notes import clean_text
from podcast_mcp.feed.resolve import resolve
from podcast_mcp.models import ChapterMarker
from podcast_mcp.util.chapter_clock import chapter_clock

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


def _run(case: dict[str, Any]) -> list[tuple[str, str | None, str]]:
    found = _found(case)
    return [
        (finding.severity, finding.platform, finding.message)
        for check in CHAPTER_CHECKS
        for finding in check(None, found)  # type: ignore[arg-type]
    ]


@pytest.mark.parametrize("case", GOLDEN["cases"], ids=lambda case: case["name"])
def test_chapter_checks_golden(case: dict[str, Any]) -> None:
    expected = [(row["severity"], row["platform"], row["message"]) for row in case["findings"]]
    assert _run(case) == expected


@pytest.mark.parametrize("case", GOLDEN["cases"], ids=lambda case: case["name"])
def test_every_finding_names_a_chapter_clock(case: dict[str, Any]) -> None:
    starts = [chapter["at"] for chapter in case["chapters"]]
    for row in case["findings"]:
        assert row["at"] in starts
        if row["severity"] == "warn":
            assert chapter_clock(row["at"]) in row["message"]


def test_findings_are_unique_per_message() -> None:
    for case in GOLDEN["cases"]:
        messages = [message for _, _, message in _run(case)]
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
        (row["severity"], row["message"], row["platform"], None) for row in case["findings"]
    ]


def test_a_cut_shift_that_lands_two_chapters_in_one_second_is_kept_and_named(
    tmp_path: Path,
) -> None:
    case = CASES["shifted pair"]
    project = make_project(tmp_path)
    project.chapters = [
        ChapterMarker(time=at, title=f"Chapter {i}") for i, at in enumerate(case["shiftedFrom"])
    ]
    before = list(project.chapters)
    assert (
        collapse_shared_seconds(before, chapter_fates_for_cut(before, 10.0, 10.3, collapse=False))
        == set()
    )

    remap_review_anchors_for_cuts(project, [(10.0, 10.3)])

    assert [round(chapter.time, 6) for chapter in project.chapters] == [10.2, 10.9]
    view = resolve(inputs(project), {})
    assert "2 chapters start at 0:10" in [f.message for f in view.findings]


def test_the_cli_names_the_chapter_tools_for_a_chapter_finding(tmp_path: Path) -> None:
    project = make_project(tmp_path)
    case = CASES["two blanks"]
    project.chapters = [
        ChapterMarker(time=row["at"], title=row["title"]) for row in case["chapters"]
    ]

    wire = json.loads(json.dumps(resolve(inputs(project), {}).wire()))
    lines = [
        line
        for line in _show_text(wire).splitlines()
        if line.startswith("warn") and "chapters" in line
    ]

    assert len(lines) == 2
    hint = "podcast edit list-chapters --project <dir>, then podcast edit update-chapter --project <dir> --title '<title>' --at-time <seconds> and --new-title '<title>' or --new-time <seconds>"
    assert all(line.endswith(f"({hint})") for line in lines)

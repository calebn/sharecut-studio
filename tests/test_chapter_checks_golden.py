from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from feed_helpers import inputs, make_project
from podcast_mcp.edits.chapter_rules import collapse_shared_seconds
from podcast_mcp.edits.comment_remap import chapter_fates_for_cut, remap_review_anchors_for_cuts
from podcast_mcp.feed.chapter_checks import CHAPTER_CHECKS
from podcast_mcp.feed.fields import Found, Resolution
from podcast_mcp.feed.model import Derived, FeedChapter
from podcast_mcp.feed.notes import clean_text
from podcast_mcp.feed.resolve import resolve
from podcast_mcp.models import ChapterMarker
from podcast_mcp.services.document import format_feed_report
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
    text = format_feed_report(wire)
    lines = [line for line in text.splitlines() if line.startswith("warn") and "chapters" in line]

    assert lines == ["warn: 2 chapters at 0:07 have no title", "warn: 2 chapters start at 0:07"]
    assert text.count("podcast edit list-chapters") == 1
    assert text.count("podcast edit update-chapter") == 1
    assert "--title ''" in text


@pytest.mark.parametrize(
    ("chapters", "expected"),
    [
        ([(0.0, "")], [("A chapter at 0:00 has no title", 0.0)]),
        (
            [(7.4, ""), (7.8, "Named")],
            [("A chapter at 0:07 has no title", 7.4), ("2 chapters start at 0:07", None)],
        ),
        ([(59.96, "")], [("A chapter at 1:00 has no title", 59.96)]),
        (
            [(7.4, ""), (7.4, "Named")],
            [("A chapter at 0:07 has no title", None), ("2 chapters start at 0:07", None)],
        ),
        (
            [(7.1, ""), (7.2, "")],
            [("2 chapters at 0:07 have no title", None), ("2 chapters start at 0:07", None)],
        ),
        ([(1.0, "x" * 45)], [("Apple suggests chapter titles under 45 characters.", None)]),
    ],
)
def test_resolver_wire_chapter_target_requires_unique_raw_singleton(
    tmp_path: Path, chapters: list[tuple[float, str]], expected: list[tuple[str, float | None]]
) -> None:
    project = make_project(tmp_path)
    project.chapters = [ChapterMarker(time=at, title=title) for at, title in chapters]
    wire = resolve(inputs(project), {}).wire()
    findings = [f for f in wire["findings"] if f["key"] == "item.chapters"]
    assert [(f["message"], f.get("chapterAt")) for f in findings] == expected
    assert all(
        ("chapterAt" in f) == (target is not None)
        for f, (_, target) in zip(findings, expected, strict=True)
    )
    assert all(f["fix"] is None for f in findings)
    assert all("platform" in f and "fix" in f for f in wire["findings"])


@pytest.mark.parametrize("at", [float("nan"), float("inf"), float("-inf")])
def test_nonfinite_blank_has_no_target(at: float, tmp_path: Path) -> None:
    found = Found([FeedChapter(at=at, title="")], Derived(rule="test"))
    findings = list(CHAPTER_CHECKS[0](Resolution(inputs(make_project(tmp_path)), {}), found))
    assert findings[0].chapter_at is None

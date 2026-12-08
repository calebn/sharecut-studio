from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from typing import TYPE_CHECKING

from podcast_mcp.edits.chapter_rules import chapter_title
from podcast_mcp.feed.model import Finding
from podcast_mcp.util.chapter_clock import chapter_clock, chapter_second

if TYPE_CHECKING:
    from podcast_mcp.feed.fields import Found, Resolution


def untitled_chapters(_: Resolution, found: Found) -> Iterable[Finding]:
    blank = Counter(chapter_second(c.at) for c in found.value if not chapter_title(c.title))
    for second, count in sorted(blank.items()):
        clock = chapter_clock(second)
        yield Finding(
            key="item.chapters",
            severity="warn",
            platform=None,
            message=(
                f"A chapter at {clock} has no title"
                if count == 1
                else f"{count} chapters at {clock} have no title"
            ),
            fix=None,
        )


def shared_seconds(_: Resolution, found: Found) -> Iterable[Finding]:
    shared = Counter(chapter_second(c.at) for c in found.value)
    for second, count in sorted(shared.items()):
        if count >= 2:
            yield Finding(
                key="item.chapters",
                severity="warn",
                platform=None,
                message=f"{count} chapters start at {chapter_clock(second)}",
                fix=None,
            )


def long_chapter_titles(_: Resolution, found: Found) -> Iterable[Finding]:
    if any(len(c.title) >= 45 for c in found.value):
        yield Finding(
            key="item.chapters",
            severity="info",
            platform="Apple",
            message="Apple suggests chapter titles under 45 characters.",
            fix=None,
        )


CHAPTER_CHECKS = (untitled_chapters, shared_seconds, long_chapter_titles)

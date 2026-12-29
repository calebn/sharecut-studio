from __future__ import annotations

import json
import math
from collections.abc import Sequence
from typing import NotRequired

from typing_extensions import TypedDict

from podcast_mcp.engines.timeline_render import heard_duration_sec
from podcast_mcp.models import ChapterMarker, EpisodeProject

CHAPTERS_JSON_VERSION = "1.2.0"
START_TIME_DECIMALS = 3


class ChapterEntry(TypedDict):
    startTime: float
    title: str
    img: NotRequired[str]


class ChaptersDocument(TypedDict):
    """Podcasting 2.0 JSON chapters v1.2 (``application/json+chapters``)."""

    version: str
    chapters: list[ChapterEntry]


_END_SLACK_SEC = 0.01


def chapters_in_show(project: EpisodeProject) -> list[ChapterMarker]:
    """The chapters that something plays after; one at the end or past it is in no export."""
    ends = heard_duration_sec(project)
    return [c for c in project.chapters if ends <= 0 or c.time < ends - _END_SLACK_SEC]


def _start_time(seconds: float) -> int | float:
    rounded = round(max(seconds, 0.0), START_TIME_DECIMALS)
    return int(rounded) if rounded.is_integer() else rounded


def chapters_document(chapters: Sequence[ChapterMarker]) -> ChaptersDocument:
    """Marker times are timeline seconds, the clock the exported audio plays on."""
    entries: list[ChapterEntry] = []
    for marker in sorted((c for c in chapters if math.isfinite(c.time)), key=lambda c: c.time):
        entry: ChapterEntry = {"startTime": _start_time(marker.time), "title": marker.title}
        if marker.image_url:
            entry["img"] = marker.image_url
        entries.append(entry)
    return {"version": CHAPTERS_JSON_VERSION, "chapters": entries}


def render_chapters_json(chapters: Sequence[ChapterMarker]) -> str:
    return (
        json.dumps(chapters_document(chapters), indent=2, ensure_ascii=False, allow_nan=False)
        + "\n"
    )


CARRY_IN_GRACE_SEC = 0.5


def window_chapters(
    chapters: Sequence[ChapterMarker], start: float, end: float
) -> list[ChapterMarker]:
    """The chapters of a Part ``[start, end)``, on a clock that starts at 0.

    A chapter at or after *end* is dropped. The chapter in progress at *start* opens the Part at
    0:00 under its own title, unless another chapter begins within ``CARRY_IN_GRACE_SEC`` after
    *start*, which then opens it. Nothing in range gives an empty list.
    """
    ordered = sorted((c for c in chapters if math.isfinite(c.time)), key=lambda c: c.time)
    inside = [c for c in ordered if start <= c.time < end]
    earlier = [c for c in ordered if c.time < start]
    out = [c.model_copy(update={"time": c.time - start}) for c in inside]
    opens_at_start = bool(inside) and inside[0].time - start <= CARRY_IN_GRACE_SEC
    if earlier and not opens_at_start:
        out.insert(0, earlier[-1].model_copy(update={"time": 0.0}))
    return out

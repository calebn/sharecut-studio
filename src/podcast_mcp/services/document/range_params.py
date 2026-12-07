"""What a range edit records beside its history entry: where it was and what was said there."""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from typing import TypedDict

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.speech_energy_guard import guard_min_overlap_sec, speech_words_in
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.episode import ExactRangeTarget

log = logging.getLogger(__name__)

EXCERPT_MAX_CHARS = 40


class RangeHistoryParams(TypedDict, total=False):
    action_id: str
    action: str
    timeline_start: float
    timeline_end: float
    interval_count: int
    excerpt: str
    propose: bool


def shorten_excerpt(text: str) -> str:
    """At most ``EXCERPT_MAX_CHARS`` characters, cut at a word boundary, with an ellipsis."""
    text = re.sub(r"\s+", " ", text).strip().replace('"', "\u201d")
    if len(text) <= EXCERPT_MAX_CHARS:
        return text
    cut = text[:EXCERPT_MAX_CHARS]
    if text[EXCERPT_MAX_CHARS] != " " and " " in cut:
        cut = cut.rsplit(" ", 1)[0]
    return cut.rstrip(" ,;:.-") + "\u2026"


def range_excerpt(
    project: EpisodeProject, targets: Sequence[ExactRangeTarget], defaults: EffectiveConfig
) -> str | None:
    """The words spoken in a one-interval range, or None; a failure here never fails the edit."""
    try:
        for target in targets:
            parts = [(span.start, span.end) for span in target.intervals]
            for track_id in target.track_ids:
                words = speech_words_in(
                    project,
                    track_id,
                    parts,
                    guard_min_overlap_sec(defaults),
                    voiced=False,
                    defaults=defaults,
                )
                text = " ".join(w.text for w in words).strip()
                if text:
                    return shorten_excerpt(text)
    except Exception:
        log.warning("range edit history: could not read the cut's words", exc_info=True)
    return None


def _distinct_spans(targets: Sequence[ExactRangeTarget]) -> list[tuple[float, float]]:
    seen: dict[tuple[float, float], None] = {}
    for target in targets:
        for span in target.intervals:
            seen[(span.start, span.end)] = None
    return list(seen)


def range_edit_params(
    targets: Sequence[ExactRangeTarget], action: str, action_id: str, propose: bool = False
) -> RangeHistoryParams:
    """Where the edit was: its times for one interval, else how many intervals it had."""
    params = RangeHistoryParams(action_id=action_id, action=action)
    if propose:
        params["propose"] = True
    spans = _distinct_spans(targets)
    if len(spans) == 1:
        params["timeline_start"], params["timeline_end"] = spans[0]
    elif spans:
        params["interval_count"] = len(spans)
    return params


def add_range_excerpt(
    params: RangeHistoryParams,
    project: EpisodeProject,
    targets: Sequence[ExactRangeTarget],
    defaults: EffectiveConfig,
) -> None:
    """Add what was said, for a one-interval edit, from ``project`` as it is now."""
    if "interval_count" in params or params.get("propose"):
        return
    excerpt = range_excerpt(project, targets, defaults)
    if excerpt:
        params["excerpt"] = excerpt

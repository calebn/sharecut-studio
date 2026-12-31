from __future__ import annotations

import logging
import re
from collections.abc import Callable, Sequence
from typing import NamedTuple

from typing_extensions import TypedDict

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.range_edits import RangeAction, RangeEditResult
from podcast_mcp.edits.speech_energy_guard import guard_min_overlap_sec, speech_words_in
from podcast_mcp.models import CutIntent, EditMode, EpisodeProject
from podcast_mcp.models.editorial import ExactRangeTarget
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.util.text import cut_at_word
from podcast_mcp.util.word_spacing import spaced

log = logging.getLogger(__name__)

EXCERPT_MAX_CHARS = 40


class RangeHistoryParams(TypedDict, total=False):
    action_id: str
    action: str
    timeline_start: float
    timeline_end: float
    interval_count: int
    mode: str
    excerpt: str
    propose: bool


def shorten_excerpt(text: str) -> str:
    text = re.sub(r"\s+", " ", text).strip().replace('"', "\u201d")
    if len(text) <= EXCERPT_MAX_CHARS:
        return text
    ends_there = text[EXCERPT_MAX_CHARS] == " "
    cut = text[:EXCERPT_MAX_CHARS] if ends_there else cut_at_word(text, EXCERPT_MAX_CHARS)
    return cut.rstrip(" ,;:.-") + "\u2026"


def range_excerpt(
    project: EpisodeProject, targets: Sequence[ExactRangeTarget], defaults: EffectiveConfig
) -> str | None:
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
                text = spaced([w.text for w in words]).strip()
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
    targets: Sequence[ExactRangeTarget],
    action: str,
    action_id: str,
    propose: bool = False,
    mode: EditMode = EditMode.GAP,
) -> RangeHistoryParams:
    params = RangeHistoryParams(action_id=action_id, action=action, mode=mode.value)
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
    if "interval_count" in params or params.get("propose"):
        return
    excerpt = range_excerpt(project, targets, defaults)
    if excerpt:
        params["excerpt"] = excerpt


class RangeEditPlan(NamedTuple):
    params: RangeHistoryParams
    mutator: Callable[[EpisodeProject], RangeEditResult]


def plan_range_edit(
    ws: ProjectWorkspace,
    targets: Sequence[ExactRangeTarget],
    action: RangeAction,
    *,
    mode: EditMode,
    propose: bool,
    reason: str,
    action_id: str,
    author: str | None,
    boundary_intent: CutIntent,
) -> RangeEditPlan:
    from podcast_mcp.edits.range_edits import edit_selected_range

    named = "cut" if action == "cut" else "mute"
    params = range_edit_params(targets, named, action_id, propose, mode)

    def mutate(p: EpisodeProject) -> RangeEditResult:
        add_range_excerpt(params, p, targets, ws.effective_config())
        return edit_selected_range(
            p,
            targets,
            action,
            mode=mode,
            propose=propose,
            reason=reason,
            action_id=action_id,
            author=author,
            boundary_intent=boundary_intent,
            defaults=ws.effective_config(),
        )

    return RangeEditPlan(params, mutate)

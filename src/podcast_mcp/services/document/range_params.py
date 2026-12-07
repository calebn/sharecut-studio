"""What a range edit records beside its history entry: where it was and what was said there."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.speech_energy_guard import guard_min_overlap_sec, speech_words_in
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.episode import ExactRangeTarget

EXCERPT_MAX_CHARS = 40


def range_excerpt(
    project: EpisodeProject, targets: Sequence[ExactRangeTarget], defaults: EffectiveConfig
) -> str | None:
    """The words spoken in the range, shortened to ``EXCERPT_MAX_CHARS`` plus an ellipsis, or None."""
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
                if len(text) <= EXCERPT_MAX_CHARS:
                    return text
                return text[:EXCERPT_MAX_CHARS].rstrip() + "…"
    return None


def range_edit_params(
    project: EpisodeProject,
    targets: Sequence[ExactRangeTarget],
    action: str,
    action_id: str,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """History params for a range edit, read before the mutation changes the timeline."""
    params: dict[str, Any] = {"action_id": action_id, "action": action}
    spans = [span for target in targets for span in target.intervals]
    if spans:
        params["timeline_start"] = min(span.start for span in spans)
        params["timeline_end"] = max(span.end for span in spans)
    excerpt = range_excerpt(project, targets, defaults)
    if excerpt:
        params["excerpt"] = excerpt
    return params

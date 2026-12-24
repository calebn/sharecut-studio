"""Room-tone pads cut from a recording's own quiet, known by the edits that placed them."""

from __future__ import annotations

import math
from collections.abc import Sequence

from podcast_mcp.models import Clip, EpisodeProject

PadSpan = tuple[str | None, float, float]


def logged_pad_spans(project: EpisodeProject, track_id: str) -> tuple[PadSpan, ...]:
    """Source spans recorded in ``edit_log`` as inserted room-tone pad tiles for ``track_id``."""
    spans: list[PadSpan] = []
    for record in project.editorial.edit_log:
        samples = record.params.get("pad_samples")
        if not isinstance(samples, (list, tuple)):
            continue
        for sample in samples:
            if not isinstance(sample, dict) or sample.get("track_id") != track_id:
                continue
            lo, hi = sample.get("source_start"), sample.get("source_end")
            if (
                isinstance(lo, (int, float))
                and isinstance(hi, (int, float))
                and not (isinstance(lo, bool) or isinstance(hi, bool))
                and math.isfinite(lo)
                and math.isfinite(hi)
                and hi > lo
            ):
                sid = sample.get("source_id")
                if sid is None or isinstance(sid, str):
                    spans.append((sid, float(lo), float(hi)))
    return tuple(spans)


def plays_logged_pad(clip: Clip, pad_spans: Sequence[PadSpan]) -> bool:
    """Whether ``clip`` plays only source seconds that an edit placed as a pad."""
    lo, hi = float(clip.source_start), float(clip.source_end)
    return any(
        sid == clip.source_id and lo >= start - 1e-4 and hi <= end + 1e-4
        for sid, start, end in pad_spans
    )

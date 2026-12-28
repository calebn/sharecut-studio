from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace

from podcast_mcp.edits.chapter_audio import chapter_anchors
from podcast_mcp.edits.chapter_rules import collapse_shared_seconds
from podcast_mcp.edits.comment_remap import chapter_fates_for_cut
from podcast_mcp.edits.interval_remap import start_after_insert
from podcast_mcp.edits.reinsert import PadEdges
from podcast_mcp.edits.timeline_ops import RippledSpan
from podcast_mcp.models import EpisodeProject


def settle_padded_cut(
    project: EpisodeProject, spans: Sequence[RippledSpan], pad: PadEdges
) -> list[RippledSpan]:
    return [_settle(project, spans[0], pad), *spans[1:]]


def _settle(project: EpisodeProject, span: RippledSpan, pad: PadEdges) -> RippledSpan:
    pad_start = span.start + pad.pad.offset_from_seam
    cut = chapter_fates_for_cut(span.chapters_before, span.start, span.end, collapse=False)
    landed = [None if t is None else start_after_insert(t, pad_start, pad.pad.sec) for t in cut]
    drop = collapse_shared_seconds(span.chapters_before, landed)
    survivors = (i for i, t in enumerate(cut) if t is not None)
    project.editorial.chapters = [
        c for i, c in zip(survivors, project.editorial.chapters, strict=True) if i not in drop
    ]
    if span.inverse is None:
        return replace(span, inverse=None)
    fates = [None if i in drop else t for i, t in enumerate(cut)]
    return replace(
        span,
        inverse=span.inverse.model_copy(
            update={
                "pad": pad.pad,
                # The seam's edges come last: they are from before the cut, so Restore ends on them.
                "edges": [*pad.edges, *span.inverse.edges],
                "anchors": [
                    *(a for a in span.inverse.anchors if a.kind != "chapter"),
                    *chapter_anchors(
                        project,
                        span.chapters_before,
                        span.start,
                        span.end,
                        fates,
                        landed,
                        pad=pad.pad,
                    ),
                ],
            }
        ),
    )

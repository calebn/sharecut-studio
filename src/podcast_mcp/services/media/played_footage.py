from __future__ import annotations

import math
from collections.abc import Sequence
from typing import TYPE_CHECKING

from podcast_mcp.engines.heard_audio import Span, merge_spans
from podcast_mcp.util.hashing import short_digest

if TYPE_CHECKING:
    from podcast_mcp.services.media.review_picture_plan import PicturePlan

_HELD_SEC = 0.002
_EDGE_SEC = 0.001
_WHOLE_SEC = 0.02


def played_spans(plan: PicturePlan, quick_fp: str) -> tuple[Span, ...]:
    return merge_spans(
        (piece.file_start, max(piece.file_at(piece.end), piece.file_start + _HELD_SEC))
        for piece in plan.pieces
        if plan.files[piece.media_id].fp == quick_fp
    )


def still_played(spans: Sequence[Span], at_sec: float) -> bool:
    return any(start - _EDGE_SEC <= at_sec < end - _EDGE_SEC for start, end in spans)


def segment_spans(spans: Sequence[Span], lo: float, hi: float) -> tuple[Span, ...]:
    return tuple(
        (max(start, lo) - lo, min(end, hi) - lo)
        for start, end in spans
        if end - _EDGE_SEC > lo and start < hi - _EDGE_SEC
    )


def is_whole(local: Sequence[Span], length: float) -> bool:
    return len(local) == 1 and local[0][0] <= _WHOLE_SEC and local[0][1] >= length - _WHOLE_SEC


def played_digest(revision: str, local: Sequence[Span]) -> str:
    cut = ",".join(f"{start:.3f}-{end:.3f}" for start, end in local)
    return short_digest(f"{revision}:{cut}")


def kept_frames(local: Sequence[Span], fps: float, frames: int) -> tuple[tuple[int, int], ...]:
    out: list[tuple[int, int]] = []
    for start, end in local:
        first = min(frames - 1, math.floor((start + _EDGE_SEC) * fps))
        stop = min(frames, max(first + 1, math.ceil((end - _EDGE_SEC) * fps)))
        if out and first <= out[-1][1]:
            out[-1] = out[-1][0], max(out[-1][1], stop)
        else:
            out.append((first, stop))
    return tuple(out)

from __future__ import annotations

from collections.abc import Callable

from podcast_mcp.models import EpisodeProject

Span = tuple[float, float]
Spans = dict[str, Span]
OVERLAY_EPS = 1e-6


def overlay_spans(project: EpisodeProject) -> Spans:
    return {o.id: (o.start, o.end) for o in project.timeline.program.overlays}


def after_cut(span: Span, lo: float, hi: float) -> Span | None:
    start, end = span
    removed = hi - lo
    if end <= lo:
        return span
    if start >= hi:
        return start - removed, end - removed
    new_start = min(start, lo)
    new_end = lo if end <= hi else end - removed
    return (new_start, new_end) if new_end > new_start + OVERLAY_EPS else None


def after_insert(span: Span, at: float, length: float) -> Span:
    start, end = span
    if start >= at:
        return start + length, end + length
    return (start, end + length) if end > at else span


def after_replace(span: Span, lo: float, hi: float, new: float) -> Span | None:
    start, end = span
    delta = new - (hi - lo)
    if end <= lo:
        return span
    if start >= hi:
        return start + delta, end + delta
    if start < lo:
        return start, (end + delta if end >= hi else lo)
    if end <= hi:
        return None
    return lo + new, end + delta


def remapped(before: Spans, move: Callable[[Span], Span | None]) -> Spans:
    out: Spans = {}
    for key, span in before.items():
        moved = move(span)
        if moved is not None:
            out[key] = moved
    return out


def assert_spans(actual: Spans, expected: Spans, label: object) -> None:
    assert actual.keys() == expected.keys(), (label, actual, expected)
    for key, (start, end) in expected.items():
        got = actual[key]
        assert abs(got[0] - start) <= OVERLAY_EPS, (label, key, got, (start, end))
        assert abs(got[1] - end) <= OVERLAY_EPS, (label, key, got, (start, end))

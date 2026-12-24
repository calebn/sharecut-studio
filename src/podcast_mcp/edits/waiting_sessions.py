"""Recorded sessions that wait for Accept: where they wait, and a cut's record of it for Restore."""

from __future__ import annotations

from collections.abc import Sequence

from podcast_mcp.models import AnchorBefore, EpisodeProject, SessionSuggestion

_EPS = 1e-6


def pickup_times(row: SessionSuggestion) -> tuple[float | None, float | None]:
    """Where a recorded session waits to go: its insert point, or both ends of its range."""
    return (row.at_sec, None) if row.kind == "insert" else (row.from_sec, row.to_sec)


def placed_pickup(row: SessionSuggestion, start: float, end: float | None) -> SessionSuggestion:
    start = max(start, 0.0)
    anchor = row.anchor and row.anchor.model_copy(update={"at_sec": start})
    if row.kind == "insert":
        return row.model_copy(update={"at_sec": start, "anchor": anchor})
    end = start if end is None else max(end, start)
    end_anchor = row.end_anchor and row.end_anchor.model_copy(update={"at_sec": end})
    times = {"from_sec": start, "to_sec": end}
    return row.model_copy(update={**times, "anchor": anchor, "end_anchor": end_anchor})


def captured_sessions(
    project: EpisodeProject, sessions: Sequence[SessionSuggestion], start: float, end: float
) -> list[AnchorBefore]:
    """Recorded sessions waiting for a place that the cut took or cut into."""
    out: list[AnchorBefore] = []
    now = {row.id: pickup_times(row) for row in project.editorial.session_suggestions}
    for index, row in enumerate(sessions):
        s, e = pickup_times(row)
        left, left_end = now.get(row.id, (None, None))
        if row.status != "pending" or s is None or left is None:
            continue
        if (e if e is not None else s) < start - _EPS or s > end + _EPS:
            continue
        out.append(
            AnchorBefore(
                kind="session",
                id=row.id,
                index=index,
                start=s - start,
                end=None if e is None else e - start,
                post_start=left - start,
                post_end=None if left_end is None else left_end - start,
            )
        )
    return out


def _left_at(row: SessionSuggestion, anchor: AnchorBefore, at: float) -> bool:
    """Whether a waiting session still sits where the cut left it."""
    if row.status != "pending":
        return False
    left = (anchor.post_start, anchor.post_end)
    return all(
        now is None if post is None else now is not None and abs(now - at - post) <= _EPS
        for now, post in zip(pickup_times(row), left, strict=True)
    )


def sessions_left_at(
    project: EpisodeProject, anchors: Sequence[AnchorBefore], at: float
) -> list[AnchorBefore]:
    """The recorded sessions that nothing moved since the cut, whose seam is ``at`` now."""
    rows = {row.id: row for row in project.editorial.session_suggestions}
    return [
        anchor
        for anchor in anchors
        if anchor.kind == "session"
        and (row := rows.get(anchor.id or "")) is not None
        and _left_at(row, anchor, at)
    ]


def sessions_back_home(project: EpisodeProject, anchors: Sequence[AnchorBefore], at: float) -> None:
    """Put them back where they were, now that their audio is back at ``at``."""
    home = {anchor.id: anchor for anchor in anchors}
    project.editorial.session_suggestions = [
        placed_pickup(row, at + anchor.start, None if anchor.end is None else at + anchor.end)
        if (anchor := home.get(row.id)) is not None
        else row
        for row in project.editorial.session_suggestions
    ]

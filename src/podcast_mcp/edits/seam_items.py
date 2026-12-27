"""Things with a start and an end that a cut took or cut into: its record of them, for Restore."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Literal, NamedTuple

from podcast_mcp.models import AnchorBefore, Overlay, Shot, SocialClipCandidate

_EPS = 1e-6

ItemKind = Literal["social_clip", "shot", "overlay"]
_Items = Sequence[SocialClipCandidate | Shot | Overlay]


def captured_items(
    kind: ItemKind, before: _Items, after: _Items, start: float, end: float
) -> list[AnchorBefore]:
    """What of *before* the cut took away or shortened, as it was before it."""
    out: list[AnchorBefore] = []
    now = {item.id: item for item in after}
    for index, item in enumerate(before):
        if item.end < start - _EPS or item.start > end + _EPS:
            continue
        left = now.get(item.id)
        if left is not None and (left.start, left.end) == (item.start, item.end):
            continue  # a cut of some tracks only leaves the social clips
        s, e = item.start - start, item.end - start
        anchor = AnchorBefore(
            kind=kind,
            id=item.id,
            index=index,
            start=s,
            end=e,
            post_start=None if left is None else left.start - start,
            post_end=None if left is None else left.end - start,
        )
        if left is None:
            setattr(anchor, kind, item.model_copy(update={"start": max(s, 0.0), "end": e}))
        out.append(anchor)
    return out


class ItemLeft(NamedTuple):
    """What the cut changed, and which of its ends still sit where the cut left them."""

    anchor: AnchorBefore
    start: bool
    end: bool

    def home(self, at: float) -> dict[str, float]:
        """The ends to put back, for the cut at ``at``."""
        place: dict[str, float] = {}
        if self.start:
            place["start"] = max(at + self.anchor.start, 0.0)
        if self.end:
            place["end"] = at + (self.anchor.end or 0.0)
        return place


def items_left_at(
    kind: ItemKind, items: _Items, anchors: Sequence[AnchorBefore], at: float
) -> list[ItemLeft]:
    """What the cut whose seam is ``at`` now did to *items*, each end judged alone.

    A later cut may have moved one end, and the other still goes home.
    """
    now = {item.id: item for item in items}

    def sits(edge: float, post: float | None) -> bool:
        return post is not None and abs(edge - at - post) <= _EPS

    left: list[ItemLeft] = []
    for anchor in anchors:
        if anchor.kind != kind:
            continue
        if getattr(anchor, kind) is not None:
            left.append(ItemLeft(anchor, True, True))
        elif (item := now.get(anchor.id or "")) is not None:
            ends = sits(item.start, anchor.post_start), sits(item.end, anchor.post_end)
            left.append(ItemLeft(anchor, *ends))
    return left

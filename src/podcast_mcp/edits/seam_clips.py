"""Saved social clips that a cut took or cut into: its record of them, for Restore."""

from __future__ import annotations

from collections.abc import Sequence
from typing import NamedTuple

from podcast_mcp.models import AnchorBefore, EpisodeProject, SocialClipCandidate

_EPS = 1e-6


def captured_clips(
    project: EpisodeProject, clips: Sequence[SocialClipCandidate], start: float, end: float
) -> list[AnchorBefore]:
    """The saved clips that the cut took away or shortened, as they were before it."""
    out: list[AnchorBefore] = []
    now = {clip.id: clip for clip in project.social.clip_candidates}
    for index, clip in enumerate(clips):
        if clip.end < start - _EPS or clip.start > end + _EPS:
            continue
        left = now.get(clip.id)
        if left is not None and (left.start, left.end) == (clip.start, clip.end):
            continue  # a cut of some tracks only leaves the clips
        s, e = clip.start - start, clip.end - start
        out.append(
            AnchorBefore(
                kind="social_clip",
                id=clip.id,
                index=index,
                start=s,
                end=e,
                post_start=None if left is None else left.start - start,
                post_end=None if left is None else left.end - start,
                social_clip=clip.model_copy(update={"start": s, "end": e})
                if left is None
                else None,
            )
        )
    return out


class ClipLeft(NamedTuple):
    """A clip that the cut changed, and which of its ends still sit where the cut left them."""

    anchor: AnchorBefore
    start: bool
    end: bool


def clips_left_at(
    project: EpisodeProject, anchors: Sequence[AnchorBefore], at: float
) -> list[ClipLeft]:
    """What the cut whose seam is ``at`` now did to clips, each end judged alone.

    A later cut may have moved one end, and the other still goes home.
    """
    now = {clip.id: clip for clip in project.social.clip_candidates}

    def sits(edge: float, post: float | None) -> bool:
        return post is not None and abs(edge - at - post) <= _EPS

    left: list[ClipLeft] = []
    for anchor in anchors:
        if anchor.kind != "social_clip":
            continue
        clip = now.get(anchor.id or "")
        if clip is None and anchor.social_clip is not None:
            left.append(ClipLeft(anchor, True, True))
        elif clip is not None:
            ends = sits(clip.start, anchor.post_start), sits(clip.end, anchor.post_end)
            left.append(ClipLeft(anchor, *ends))
    return left


def clips_back_home(project: EpisodeProject, left: Sequence[ClipLeft], at: float) -> None:
    """Put them back where they were, now that their audio is back at ``at``."""
    if not left:
        return
    clips = list(project.social.clip_candidates)
    for anchor, start, end in sorted(left, key=lambda row: row.anchor.index):
        place: dict[str, float] = {}
        if start:
            place["start"] = max(at + anchor.start, 0.0)
        if end:
            place["end"] = at + (anchor.end or 0.0)
        if anchor.social_clip is not None:
            clips.insert(min(anchor.index, len(clips)), anchor.social_clip.model_copy(update=place))
            continue
        clips = [c.model_copy(update=place) if c.id == anchor.id else c for c in clips]
    # A cut's working copy shares this section with the project, so it is replaced whole.
    project.social = project.social.model_copy(update={"clip_candidates": clips})

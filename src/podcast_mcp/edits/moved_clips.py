"""What goes with clips that are dragged: comments on them and the social clips made from them."""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from typing import Any

from podcast_mcp.edits.comment_lanes import comments_follow_moves
from podcast_mcp.models import Clip, EpisodeProject, SocialClipCandidate

_EPS = 1e-3


@contextmanager
def places_follow_moves(
    project: EpisodeProject, moves: Sequence[Mapping[str, Any]]
) -> Iterator[None]:
    """Drag clips with what is written on them."""
    named = {str(move["clip_id"]) for move in moves}
    was = {clip.id: clip.model_copy() for clip in project.clips if clip.id in named}
    with comments_follow_moves(project, moves):
        yield
    if project.social.clip_candidates:
        dragged = [(was[clip.id], clip) for clip in project.clips if clip.id in was]
        stays = [clip for clip in project.clips if clip.id not in was]
        moved = [_followed(c, dragged, stays) for c in project.social.clip_candidates]
        # A working copy shares this section with the project, so it is replaced whole.
        project.social = project.social.model_copy(update={"clip_candidates": moved})


def _plays_in(candidate: SocialClipCandidate, clip: Clip) -> bool:
    return (
        clip.track_id == candidate.track_id
        and clip.timeline_start < candidate.end - _EPS
        and clip.timeline_end > candidate.start + _EPS
    )


def _followed(
    candidate: SocialClipCandidate,
    dragged: Sequence[tuple[Clip, Clip]],
    stays: Sequence[Clip],
) -> SocialClipCandidate:
    """A social clip goes along when all that its speaker says in it was dragged, as one."""
    held = [(was, now) for was, now in dragged if _plays_in(candidate, was)]
    if not held or any(_plays_in(candidate, clip) for clip in stays):
        return candidate
    by = held[0][1].timeline_start - held[0][0].timeline_start
    lane = held[0][1].track_id
    together = all(
        abs(now.timeline_start - was.timeline_start - by) <= _EPS and now.track_id == lane
        for was, now in held
    )
    if not together or (abs(by) <= _EPS and lane == candidate.track_id):
        return candidate
    # The exported file may hold others who spoke in the old place.
    update = {"start": max(0.0, candidate.start + by), "end": candidate.end + by}
    return candidate.model_copy(update={**update, "track_id": lane, "exported_path": None})

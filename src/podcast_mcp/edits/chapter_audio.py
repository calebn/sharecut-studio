"""The audio that a chapter is on, kept with a cut that takes the chapter so that both come back."""

from __future__ import annotations

from collections.abc import Sequence

from podcast_mcp.edits.seam_lanes import pad_shifts
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.models import (
    AnchorBefore,
    ChapterMarker,
    Clip,
    EpisodeProject,
    ReinsertPad,
    SourceEdge,
)
from podcast_mcp.util.tracks import dialogue_track_ids

_ANCHOR_EPS = 1e-6


def chapter_anchors(
    project: EpisodeProject,
    chapters: Sequence[ChapterMarker],
    start: float,
    end: float,
    fates: Sequence[float | None],
    places: Sequence[float | None],
    *,
    pad: ReinsertPad | None = None,
) -> list[AnchorBefore]:
    out: list[AnchorBefore] = []
    for index, (chapter, fate, place) in enumerate(zip(chapters, fates, places, strict=True)):
        inside = start - _ANCHOR_EPS <= chapter.time <= end + _ANCHOR_EPS
        if not inside and fate is not None:
            continue
        held = (
            None
            if inside or place is None
            else audio_at(
                project,
                place,
                seam=start,
                before_seam=chapter.time < start - _ANCHOR_EPS,
                pad=pad,
            )
        )
        out.append(
            AnchorBefore(
                kind="chapter",
                id=None if held is None else f"play:{held[2]}",
                index=index,
                start=chapter.time - start,
                post_start=None if fate is None else fate - start,
                chapter=chapter.model_copy(update={"time": chapter.time - start}),
                track_id=None if held is None else held[0],
                source=None if held is None else held[1],
            )
        )
    return out


def source_on_timeline(clip: Clip, source_s: float) -> float | None:
    """Half-open ``source_to_timeline``: matches ``[src_a, src_b)``, not exclusive ``source_end``."""
    for src_a, src_b, tl_a in clip.virtual_pieces():
        if src_a <= source_s < src_b:
            return tl_a + (source_s - src_a)
    return None


def audio_at(
    project: EpisodeProject,
    time: float,
    *,
    seam: float,
    before_seam: bool,
    pad: ReinsertPad | None = None,
) -> tuple[str, SourceEdge, int] | None:
    """The dialogue track and the second of its recording that play at ``time``.

    With how many times that second plays before, on the same side of ``seam``.
    """
    pad_ids = set(pad.clip_ids) if pad is not None else set()
    shift_left, shift_right = pad_shifts(pad)
    seam_edge = seam + (shift_left if before_seam else shift_right)
    for tid in dialogue_track_ids(project):
        clips = [c for c in clips_for_track(project, tid) if c.id not in pad_ids]
        for clip in clips:
            sec = clip.timeline_to_source(time)
            if sec is None:
                continue
            play_index = sum(
                1
                for other in clips
                if other.source_id == clip.source_id
                and (t := source_on_timeline(other, sec)) is not None
                and t < time - _ANCHOR_EPS
                and (t <= seam_edge + _ANCHOR_EPS if before_seam else t >= seam_edge - _ANCHOR_EPS)
            )
            return tid, SourceEdge(source_id=clip.source_id, sec=sec), play_index
    return None

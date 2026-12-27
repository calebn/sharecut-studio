from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from podcast_mcp.engines.session_timeline import clip_media_key, hard_mutes_on_timeline
from podcast_mcp.models import Clip, EpisodeProject
from podcast_mcp.util.intervals import HalfOpenIntervalIndex, subtract_intervals
from podcast_mcp.util.tracks import dialogue_track_ids

SAME_SOURCE_OVERLAP_TOLERANCE_SEC = 0.05
_EPS = 1e-9


@dataclass(frozen=True)
class SourceStack:
    """Two overlapping clips that read the same media file."""

    track_ids: tuple[str, str]
    media: str
    clip_ids: tuple[str, str]
    overlap_sec: float


def _audible_overlap_sec(a: Clip, b: Clip, lo: float, hi: float) -> float:
    """Seconds of ``[lo, hi)`` where neither clip mutes its audio."""
    if not (a.mute_regions or b.mute_regions):
        return hi - lo
    muted = [*hard_mutes_on_timeline(a), *hard_mutes_on_timeline(b)]
    return sum(end - start for start, end in subtract_intervals([(lo, hi)], muted))


def same_source_timeline_overlaps(
    project: EpisodeProject,
    *,
    clips: Iterable[Clip] | None = None,
    tolerance_sec: float = SAME_SOURCE_OVERLAP_TOLERANCE_SEC,
) -> list[SourceStack]:
    """Clip pairs reading the same media whose timeline spans overlap.

    Flags stacked whole-file copies of a split track (see #520): two clips that would
    play the same audio at the same time. Cross-lane pairs require two dialogue tracks.
    Time either clip mutes does not count, so speaker-split lanes (#1095) flag only
    where two lanes play at once, as ``both`` crosstalk does.
    Stored Restore windows count as potentially audible through automatic mutes.
    This geometric report does not hash recording content, so inactive choices may
    conservatively flag a stack. Full ordinary mutes still exclude their spans.
    Checks ``clips`` (default: every project clip); empty clips are ignored.
    """
    groups: dict[str, list[Clip]] = {}
    clip_order: dict[tuple[str, str], tuple[float, str, str]] = {}
    dialogue_ids = set(dialogue_track_ids(project))
    for clip in project.clips if clips is None else clips:
        if clip.timeline_end <= clip.timeline_start + _EPS:
            continue
        clip_order[(clip.track_id, clip.id)] = (clip.timeline_start, clip.track_id, clip.id)
        groups.setdefault(clip_media_key(project, clip), []).append(clip)

    stacks: list[SourceStack] = []
    for media, members in groups.items():
        ordered = sorted(members, key=lambda c: (c.timeline_start, c.track_id, c.id))
        index = HalfOpenIntervalIndex.build((c.timeline_start, c.timeline_end) for c in ordered)
        for i, a in enumerate(ordered):
            for j in index.overlapping_ordinals(a.timeline_start, a.timeline_end):
                if j <= i:
                    continue
                b = ordered[j]
                if a.track_id != b.track_id and not (
                    a.track_id in dialogue_ids and b.track_id in dialogue_ids
                ):
                    continue
                overlap = _audible_overlap_sec(
                    a, b, b.timeline_start, min(a.timeline_end, b.timeline_end)
                )
                if overlap > tolerance_sec + _EPS:
                    stacks.append(
                        SourceStack(
                            (a.track_id, b.track_id), media, (a.id, b.id), round(overlap, 3)
                        )
                    )
    return sorted(
        stacks,
        key=lambda s: (
            clip_order[(s.track_ids[0], s.clip_ids[0])],
            clip_order[(s.track_ids[1], s.clip_ids[1])],
        ),
    )

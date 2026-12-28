"""What someone should know about an exported picture: black parts and a changed encoder (#6038)."""

from __future__ import annotations

from collections.abc import Iterable

from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.video_export_orchestrator import EncoderCandidate
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.media._video_shown_camera import unsynced_files
from podcast_mcp.util.intervals import merge_intervals, subtract_intervals
from podcast_mcp.util.text import size_text
from podcast_mcp.util.timebase import clock_label

_NAMED = 3
#: Up to here a part's two times can read the same, and a camera that stops a few frames before
#: the sound is nothing to act on.
_SHORT_SEC = 0.1


def black_parts(project: EpisodeProject, start: float, end: float) -> list[tuple[float, float]]:
    """Where from *start* to *end* no camera has a picture and no b-roll or still covers it."""
    gaps = SessionTimeline(project, frozen=True).no_camera_spans(start, end)
    covers = [
        (ov.start, ov.end)
        for ov in project.timeline.program.overlays
        if ov.kind in ("broll", "still")
    ]
    return [(a, b) for a, b in subtract_intervals(gaps, covers) if b - a > _SHORT_SEC]


def pieces_warning(needed: int, free: int) -> str | None:
    """For a synced project on another disk than this computer's own cache, which takes the pieces."""
    if free >= needed:
        return None
    return (
        "Little free disk space on the disk with your home folder: this may need "
        f"{size_text(needed)} there, and {size_text(free)} is free."
    )


def black_warning(project: EpisodeProject, start: float, end: float) -> str | None:
    """Name the parts of the episode where an export of this range is black."""
    return black_clips_warning(project, [(start, end)])


def black_clips_warning(
    project: EpisodeProject, spans: Iterable[tuple[float, float]]
) -> str | None:
    """The same in one line for exports of several ranges, which can overlap."""
    parts = merge_intervals(part for span in spans for part in black_parts(project, *span))
    if not parts:
        return None
    named = [f"{clock_label(a)} to {clock_label(b)}" for a, b in parts[:_NAMED]]
    if len(parts) > _NAMED:
        named.append(f"{len(parts) - _NAMED} more")
    where = named[0] if len(named) == 1 else f"{', '.join(named[:-1])} and {named[-1]}"
    it = "it" if len(parts) == 1 else "them"
    fix = f"Cut {it}, or cover {it} with b-roll or a still in Overlays."
    if any(unsynced_files(project, camera) for camera in project.timeline.cameras):
        fix = f"{fix} Not every camera file is synced, so also look in Cameras for one that filmed {it}."
    return (
        f"The picture is black from {where} of the episode, because no camera has a picture there. "
        f"{fix}"
    )


def encoder_change(
    planned: EncoderCandidate, used: str, made: str = "the whole file"
) -> str | None:
    """Say that the encoder this computer started with failed and another one made the file."""
    if used == planned.encoder_name:
        return None
    return (
        f"The video encoder {planned.encoder_name} failed during this export, so {used} made "
        f"{made}."
    )

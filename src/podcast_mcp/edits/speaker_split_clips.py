"""Give a suggested social clip to the lane whose speaker says it, after a split by speaker."""

from __future__ import annotations

from collections.abc import Collection

from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject, SpeakerSplit
from podcast_mcp.util.timebase import SourceSec


def share_social_clips(
    project: EpisodeProject, split: SpeakerSplit, lanes: Collection[str]
) -> None:
    """Move each clip suggested from the words of one of *lanes* to who says most of it."""
    clips = [
        clip
        for clip in project.social_clip_candidates
        if clip.track_id in lanes and clip.transcript_excerpt is not None
    ]
    if not clips:
        return
    timeline = SessionTimeline(project, frozen=True)
    said: dict[str, list[tuple[float, float]]] = {}
    for lane in split.lanes:
        transcript = project.transcript_for_source(lane, None)
        if transcript is None or project.track_by_id(lane) is None:
            continue
        words = [
            (SourceSec(word.start), SourceSec(word.end))
            for word in transcript.words
            if not (word.ignored or word.suppressed)
        ]
        heard = timeline.map_source_spans(lane, words)
        said[lane] = [(float(start), float(end)) for spans in heard for start, end in spans]
    for clip in clips:
        sec = {
            lane: sum(max(0.0, min(end, clip.end) - max(start, clip.start)) for start, end in spans)
            for lane, spans in said.items()
        }
        who = max(sec, key=lambda lane: (sec[lane], lane == clip.track_id), default=None)
        track = project.track_by_id(who) if who is not None else None
        if who is not None and track is not None and sec[who] > 0:
            clip.track_id = who
            clip.speaker = track.speaker or clip.speaker

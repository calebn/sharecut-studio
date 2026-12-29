"""Whose social clip it is, once its track was split by speaker or left the episode."""

from __future__ import annotations

from collections.abc import Collection, Iterable, Sequence

from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.utterance_runs import recording_span_mapper
from podcast_mcp.models import EpisodeProject, SocialClipCandidate, SpeakerSplit, TrackRole
from podcast_mcp.util.timebase import SourceSec

_Spans = Sequence[tuple[float, float]]


def share_social_clips(
    project: EpisodeProject, split: SpeakerSplit, lanes: Collection[str]
) -> None:
    """Move each clip suggested from the words of one of *lanes* to who says most of it."""
    clips = [
        clip
        for clip in project.social_clip_candidates
        if clip.track_id in lanes and clip.transcript_excerpt is not None
    ]
    if clips:
        said = {lane: _said_on(project, lane) for lane in split.lanes if project.track_by_id(lane)}
        for clip in clips:
            _give(project, clip, _who_says_most(clip, said))


def settle_social_clips(project: EpisodeProject, removed: str) -> None:
    """Give each clip of the *removed* track to who else speaks in it, and drop the silent ones."""
    clips = [clip for clip in project.social_clip_candidates if clip.track_id == removed]
    if not clips:
        return
    said = {
        track.id: _said_on(project, track.id)
        for track in project.tracks
        if track.id != removed and track.role is TrackRole.DIALOGUE and not track.muted
    }
    for clip in clips:
        # Its file still has the voice that left, and nobody approved it without that voice.
        clip.exported_path, clip.approved = None, False
    silent = {clip.id for clip in clips if not _give(project, clip, _who_says_most(clip, said))}
    project.social_clip_candidates = [
        clip for clip in project.social_clip_candidates if clip.id not in silent
    ]


def _said_on(project: EpisodeProject, lane: str) -> _Spans:
    """Where the words of *lane* play, or its clips where it was not transcribed."""
    transcripts = [tr for tr in project.transcripts if tr.track_id == lane]
    if not transcripts:
        return [(c.timeline_start, c.timeline_end) for c in project.clips if c.track_id == lane]
    timeline = SessionTimeline(project, frozen=True)
    spans: list[tuple[float, float]] = []
    for transcript in transcripts:
        heard = recording_span_mapper(timeline, lane, transcript.source_id)
        for word in transcript.words:
            if not (word.ignored or word.suppressed):
                played = heard(SourceSec(word.start), SourceSec(word.end))
                spans.extend((float(start), float(end)) for start, end in played)
    return spans


def _who_says_most(clip: SocialClipCandidate, said: dict[str, _Spans]) -> str | None:
    sec = {lane: _overlap(spans, clip.start, clip.end) for lane, spans in said.items()}
    who = max(sec, key=lambda lane: (sec[lane], lane == clip.track_id), default=None)
    return who if who is not None and sec[who] > 0 else None


def _overlap(spans: Iterable[tuple[float, float]], start: float, end: float) -> float:
    return sum(max(0.0, min(b, end) - max(a, start)) for a, b in spans)


def _give(project: EpisodeProject, clip: SocialClipCandidate, who: str | None) -> bool:
    track = project.track_by_id(who) if who is not None else None
    if track is None:
        return False
    clip.track_id = track.id
    clip.speaker = track.speaker or track.label or clip.speaker
    return True

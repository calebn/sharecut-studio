"""Transcription of a recording that a speaker split shares between its lanes.

Every lane plays the whole file, so speech recognition hears everybody on each of them. The
file is read once, and each lane gets the words of its own speaker, as at the split.
"""

from __future__ import annotations

from collections.abc import Iterable

from podcast_mcp.engines.split_lanes import plays_split_recording, split_for_track, word_owner
from podcast_mcp.engines.transcribe import TranscribeJob
from podcast_mcp.models import EpisodeProject, Transcript, TranscriptKey
from podcast_mcp.models.words_revision import set_words
from podcast_mcp.util.workspace_paths import resolve_under_workspace


def _lanes_playing(project: EpisodeProject, job: TranscribeJob) -> list[str]:
    """The lanes of a split that play ``job``'s file, first lane first.

    Empty for a recording of its own, also one that a split lane was given later. A lane alone
    with a cleaned copy of the split recording still gets only its own speaker's words.
    """
    split = split_for_track(project, job.track_id) if job.source_id is None else None
    if split is None:
        return []
    lanes = [
        lane.id
        for name in [*split.lanes, split.crosstalk_lane]
        if name is not None
        and (lane := project.track_by_id(name)) is not None
        and lane.media is not None
        and resolve_under_workspace(project, lane.media.path) == job.audio
    ]
    if len(lanes) > 1:
        return lanes
    own = project.track_by_id(job.track_id)
    return lanes if own is not None and plays_split_recording(project, split, own) else []


def recording_job(project: EpisodeProject, job: TranscribeJob) -> TranscribeJob:
    """``job``, or for a split lane the job of the first lane that plays the same file.

    One name for the recording, so its speech recognition is stored once for all lanes.
    """
    lanes = _lanes_playing(project, job)
    return TranscribeJob(lanes[0], None, job.audio) if lanes else job


def recording_jobs(project: EpisodeProject, jobs: Iterable[TranscribeJob]) -> list[TranscribeJob]:
    """One job for each recording that ``jobs`` name, in their order."""
    return list({(lead := recording_job(project, job)).key: lead for job in jobs}.values())


def lane_transcripts(
    project: EpisodeProject, jobs: Iterable[TranscribeJob], heard: Iterable[Transcript]
) -> list[Transcript]:
    """What :func:`recording_jobs` ``heard``, as a transcript for each split lane in ``jobs``."""
    lanes: dict[TranscriptKey, list[TranscribeJob]] = {}
    for job in jobs:
        if _lanes_playing(project, job):
            lanes.setdefault(recording_job(project, job).key, []).append(job)
    transcripts: list[Transcript] = []
    for transcript in heard:
        split = split_for_track(project, transcript.track_id)
        if split is None or transcript.key not in lanes:
            transcripts.append(transcript)
            continue
        owner = word_owner(project, split)
        owners = [owner((word.start + word.end) / 2) for word in transcript.words]
        for job in lanes[transcript.key]:
            # The silence flags were read for the whole file; the next check reads the lane's.
            own = transcript.model_copy(
                update={
                    "track_id": job.track_id,
                    "silence_filter_fingerprint": None,
                    "archived_words": [],
                }
            )
            words = zip(transcript.words, owners, strict=True)
            set_words(own, [w.model_copy(deep=True) for w, lane in words if lane == job.track_id])
            transcripts.append(own)
    return transcripts

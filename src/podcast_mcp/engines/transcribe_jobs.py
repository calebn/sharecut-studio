"""Job identity and discovery for multitrack dialogue transcription."""

from __future__ import annotations

import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TypeVar

from podcast_mcp.models import EpisodeProject, TrackRole, Transcript, TranscriptKey
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.hashing import short_digest
from podcast_mcp.util.progress import (
    ProgressReporter,
    raise_if_cancel_requested,
    resolve_progress_task,
)
from podcast_mcp.util.project_state import current_cancel_check
from podcast_mcp.util.workspace_paths import resolve_under_workspace

_EngineT = TypeVar("_EngineT")
TRANSCRIBE_CANCELLED = "Transcription cancelled"


def cache_id_part(raw: str) -> str:
    if re.fullmatch(r"[A-Za-z0-9_-]+", raw):
        return raw
    return short_digest(raw)


@dataclass(frozen=True)
class TranscribeJob:
    track_id: str
    source_id: str | None
    audio: Path

    @property
    def key(self) -> TranscriptKey:
        return (self.track_id, self.source_id)

    @property
    def cache_id(self) -> str:
        if self.source_id is None:
            return self.track_id
        return f"{self.track_id}__{self.source_id}"

    @property
    def progress_task_id(self) -> str:
        """Distinct per job: tracks transcribed side by side must not share a progress row."""
        return f"transcribe_audio:{self.cache_id}"

    @property
    def align_progress_task_id(self) -> str:
        return f"forced_alignment:{self.cache_id}"

    @property
    def label(self) -> str:
        if self.source_id is None:
            return f"Track {self.track_id}"
        return f"Track {self.track_id} source {self.source_id}"


def dialogue_transcribe_jobs(project: EpisodeProject) -> list[TranscribeJob]:
    """Primary track media first, then extra whole-file clip sources, deduplicated.

    A synthesised room-tone source is noise, not speech: it is never transcribed. A clip dragged
    here from another dialogue track is read with that track, not twice.
    """
    from podcast_mcp.engines.room_tone_synth import SYNTH_ID_PREFIX

    dialogue = [t for t in project.tracks if t.role == TrackRole.DIALOGUE and t.media]
    primary_jobs: list[TranscribeJob] = []
    extra_jobs: list[TranscribeJob] = []
    recorded = {resolve_under_workspace(project, t.media.path) for t in dialogue if t.media}
    for track in dialogue:
        media = track.media
        if media is None:
            continue
        primary = resolve_under_workspace(project, media.path)
        primary_jobs.append(TranscribeJob(track.id, None, primary))
        for clip in project.clips:
            source_id = clip.source_id
            if clip.track_id != track.id or not source_id or source_id.startswith(SYNTH_ID_PREFIX):
                continue
            src = project.source_by_id(source_id)
            if src is None:
                continue
            path = resolve_under_workspace(project, src.path)
            if path not in recorded and path.is_file():
                extra_jobs.append(TranscribeJob(track.id, source_id, path))
    seen: set[TranscriptKey] = set()
    jobs: list[TranscribeJob] = []
    for job in [*primary_jobs, *extra_jobs]:
        if job.key not in seen:
            seen.add(job.key)
            jobs.append(job)
    return jobs


def track_transcribe_job(project: EpisodeProject, track_id: str) -> TranscribeJob:
    """The primary-media job for one track (any role)."""
    track = project.track_by_id(track_id)
    if not track or not track.media:
        raise CodedValueError(
            f"track {track_id} not found or has no media. Pick a track that has media.",
            code="track_not_found",
        )
    return TranscribeJob(track_id, None, resolve_under_workspace(project, track.media.path))


def run_dialogue_jobs(
    engine: _EngineT,
    jobs: list[TranscribeJob],
    workers: int,
    run_one: Callable[[_EngineT, TranscribeJob], Transcript],
    *,
    progress: ProgressReporter | None,
    run_concurrently: Callable[
        [_EngineT, list[TranscribeJob], int, Callable[[_EngineT, TranscribeJob], Transcript]],
        list[Transcript],
    ],
) -> list[Transcript]:
    """Run ``jobs`` sequentially or across ``workers`` lanes under one progress task."""
    total = max(len(jobs), 1)
    with resolve_progress_task(
        "transcribe",
        "Transcribing tracks",
        total=total,
        prefer_parent=True,
        progress=progress,
    ) as task:
        progress_lock = threading.Lock()

        def run(lane_engine: _EngineT, job: TranscribeJob) -> Transcript:
            raise_if_cancel_requested(current_cancel_check(), TRANSCRIBE_CANCELLED)
            with progress_lock:
                task.set_phase("track" if job.source_id is None else "source", job.label)
            transcript = run_one(lane_engine, job)
            with progress_lock:
                task.advance(1, message=job.label, total=total)
            return transcript

        if workers > 1:
            return run_concurrently(engine, jobs, workers, run)
        return [run(engine, job) for job in jobs]

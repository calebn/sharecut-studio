"""Where a person's audio files are beside their camera files in a take (#6041)."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace

from podcast_mcp.edits.program_direct import redirect_after_media, spans_by_file
from podcast_mcp.engines.video_segment_leads import LeadFile, drop_lost_leads
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.media import follow_leads, segment_media_take_id
from podcast_mcp.services.record.landing_math import (
    duration_s,
    record_source_id,
    take_source_prefix,
)
from podcast_mcp.services.record.landing_video import video_take_id
from podcast_mcp.services.record.state import TakeState
from podcast_mcp.services.record.take_wall import starts_in_take
from podcast_mcp.services.record.upload import RecordUploadService
from podcast_mcp.services.record.video_landing_lead import AudioSpan
from podcast_mcp.util.wav import WAV_HEADER_BYTES


def audio_spans(
    project: EpisodeProject,
    uploads: RecordUploadService,
    session_id: str,
    participant_id: str,
    take: TakeState,
) -> list[AudioSpan]:
    """The person's audio files of *take* that arrived, in order."""
    status = uploads.status(session_id=session_id, participant_id=participant_id)
    acked = sorted(
        (
            seg
            for seg in status["segments"]
            if int(seg["take_index"]) == take.take_index and seg.get("file_ack")
        ),
        key=lambda seg: int(seg["segment_index"]),
    )
    files: list[tuple[float, float]] = []
    spans: list[AudioSpan] = []
    for seg in acked:
        index = int(seg["segment_index"])
        source = project.source_by_id(
            record_source_id(session_id, take.take_index, participant_id, index)
        )
        landed = source.duration_sec if seg.get("landed") and source is not None else None
        # Where the files after it begin also hangs on one that is still on its way to the project.
        samples = max(0, int(seg.get("byte_length") or 0) - WAV_HEADER_BYTES) // 2
        length = duration_s(samples) if landed is None else landed
        files.append((int(seg.get("join_offset_ms") or 0) / 1000.0, length))
        spans.append(AudioSpan(index, 0.0, length or None, landed is not None))
    starts = starts_in_take(take, files)
    return [replace(span, start_sec=start) for span, start in zip(spans, starts, strict=True)]


def lead_files(
    project: EpisodeProject,
    uploads: RecordUploadService,
    session_id: str,
    participant_id: str,
    take: TakeState,
) -> list[LeadFile]:
    """The same files by their recording's id, also one that isn't in the project."""
    return [
        LeadFile(
            record_source_id(session_id, take.take_index, participant_id, span.segment_index),
            span.start_sec,
            span.length_sec or 0.0,
        )
        for span in audio_spans(project, uploads, session_id, participant_id, take)
    ]


@dataclass(frozen=True)
class ShownFiles:
    """Where camera files show in the program, by the file's id."""

    spans: Mapping[str, Sequence[tuple[float, float]]] = field(default_factory=dict)


def shown_in_auto(project: EpisodeProject) -> ShownFiles:
    """Where each camera file shows, where the automatic cut hangs on it."""
    cameras = project.timeline.cameras
    if not cameras or not project.timeline.program.director.enabled:
        return ShownFiles()
    return ShownFiles(
        spans_by_file(project, {media.id for camera in cameras for media in camera.media})
    )


def settle_cameras(
    project: EpisodeProject,
    before: ShownFiles,
    changed: Collection[str] = (),
) -> None:
    """Forget recordings that left the project, and in auto cut again where a camera file that
    lost one, or one of *changed*, shows now or did *before*. The place of a file that lost its
    only one is held until the recording lands again."""
    files = drop_lost_leads(project, may_return=True) | set(changed)
    if files:
        was = [span for media_id in files for span in before.spans.get(media_id, ())]
        redirect_after_media(project, files, was)


def follow_landed_audio(
    project: EpisodeProject,
    uploads: RecordUploadService,
    session_id: str,
    takes: Sequence[TakeState],
) -> set[str]:
    """Let camera files of a take, and imported ones in sync with a recording of it, follow the
    audio files that landed now. The files' ids."""
    changed: set[str] = set()
    for take in takes:
        for person in _seen_in(project, session_id, take.take_index):
            leads = lead_files(project, uploads, session_id, person, take)
            take_id = video_take_id(session_id, take.take_index, person)
            changed |= follow_leads(project, take_id, leads)
    return changed


def _seen_in(project: EpisodeProject, session_id: str, take_index: int) -> list[str]:
    """The people of a take with a camera file of it, or one that is in sync with them."""
    of_room, of_sound = (
        video_take_id(session_id, take_index, ""),
        take_source_prefix(session_id, take_index),
    )
    seen: set[str] = set()
    for media in (media for camera in project.timeline.cameras for media in camera.media):
        take_id = segment_media_take_id(media)
        if take_id is not None and take_id.startswith(of_room):
            seen.add(take_id.removeprefix(of_room))
        for row in () if media.kind == "segment" else (*media.sync, *media.left_sync):
            if row.lead_source_id.startswith(of_sound):
                seen.add(row.lead_source_id.removeprefix(of_sound).rpartition("-")[0])
    return sorted(seen - {""})


__all__ = [
    "ShownFiles",
    "audio_spans",
    "follow_landed_audio",
    "lead_files",
    "settle_cameras",
    "shown_in_auto",
]

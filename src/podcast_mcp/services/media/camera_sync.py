"""How a camera file sits against the sound it follows: find the two recordings, and save the sync.

One waterfall (``engines/video_sync``) decides between what the evidence says. A camera with no
usable evidence is saved as an honest ``unsynced`` row; confidence is never invented.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from typing import Any, Literal, TypeVar

from podcast_mcp.edits.program_direct import camera_media_spans, redirect_after_media
from podcast_mcp.engines.camera_frame import PAD_SOURCE_PREFIXES, file_start_sec, steps_later
from podcast_mcp.engines.camera_frame import camera_syncs as camera_syncs
from podcast_mcp.engines.video_segment_leads import rows_moved
from podcast_mcp.engines.video_sync import (
    CameraSyncMeasurement,
    ClapFlashEvidence,
    LedgerAnchor,
    measure_camera_sync,
)
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    CameraSync,
    EpisodeProject,
    MediaAsset,
    SourceRecording,
    Track,
)
from podcast_mcp.models.timeline import TrackRole
from podcast_mcp.models.video import MAX_DRIFT_PPM, MAX_SYNC_STEPS, SyncStep, camera_name
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.util.coded_error import CodedValueError

_T = TypeVar("_T")

#: A typed offset this close to the one found corrects it.
NUDGE_MAX_SEC = 1.0


@dataclass(frozen=True)
class SyncEvidence:
    """What the sync waterfall may use for one camera file against its lead recording."""

    ledger_anchors: Sequence[LedgerAnchor] | None = None
    #: What the two sounds say, measured beforehand (``sync_from_sound``).
    sound: CameraSyncMeasurement | None = None
    clap: ClapFlashEvidence | None = None
    #: What its timecode says (``camera_timecode_sync``), which counts once a person took it.
    timecode: CameraSyncMeasurement | None = None
    #: Typed: the second of the recording at which the file starts.
    manual_offset_sec: float | None = None
    lip_offset_ms: float = 0.0


@dataclass(frozen=True)
class SyncCameraResult:
    camera_id: str
    media_id: str
    lead_source_id: str
    method: str
    confidence: float
    offset_sec: float
    synced: bool
    detail: str

    def to_dict(self) -> Mapping[str, Any]:
        return asdict(self)


def _refuse(message: str, code: str = "invalid_arguments") -> CodedValueError:
    return CodedValueError(message, code=code)


def next_id(prefix: str, taken: set[str]) -> str:
    index = 1
    while f"{prefix}{index}" in taken:
        index += 1
    return f"{prefix}{index}"


def dialogue_track(project: EpisodeProject, track_id: str) -> Track:
    track = project.track_by_id(track_id)
    if track is None or track.role != TrackRole.DIALOGUE:
        raise _refuse(f"{track_id!r} is not a dialogue track of this project.")
    return track


def _find_lead_source(project: EpisodeProject, track: Track) -> SourceRecording | None:
    """Locate an existing audio recording that ``track`` plays against."""
    for clip in project.timeline.clips:
        if not clip.source_id or clip.track_id != track.id:
            continue
        if clip.source_id.startswith(PAD_SOURCE_PREFIXES):
            continue
        source = project.source_by_id(clip.source_id)
        if source is not None and source.video is None:
            return source
    media_path = track.media.path if track.media is not None else None
    if media_path:
        match = next((s for s in project.sources if s.video is None and s.path == media_path), None)
        if match is not None:
            return match
    if track.speaker is not None:
        return next(
            (s for s in project.sources if s.video is None and s.speaker == track.speaker), None
        )
    return None


def new_recording(project: EpisodeProject, track: Track, media: MediaAsset) -> SourceRecording:
    """What an audio file of *track* is as a recording, for the sources of *project*."""
    return SourceRecording(
        id=next_id(f"{track.id}_src", {s.id for s in project.sources}),
        path=media.path,
        label=track.label or track.id,
        speaker=track.speaker,
        duration_sec=media.duration_sec,
        sample_rate=media.sample_rate,
        channels=media.channels,
    )


def lead_source(project: EpisodeProject, track: Track, *, create: bool = False) -> SourceRecording:
    """Return (or materialize from ``track.media``) the audio recording for ``track``."""
    if (existing := _find_lead_source(project, track)) is not None:
        return existing
    if (
        track.media is not None
        and track.media.path
        and not any(s.path == track.media.path for s in project.sources)
    ):
        source = new_recording(project, track, track.media)
        if create:
            project.sources.append(source)
        return source
    raise _refuse(f"Track {track.id!r} has no audio recording to sync a camera against.")


def file_lead(
    project: EpisodeProject, camera: Camera, media: CameraMedia, *, create: bool = False
) -> SourceRecording:
    """The recording that an offset of *media* counts in, shown, typed or heard.

    A long take has several, so it is the first on the track that the file is in sync with. For
    a file without a sync it is the track's first.
    """
    track = dialogue_track(project, camera.follows_track_id)
    synced = {row.lead_source_id for row in media.sync if row.usable}
    own = (c.source_id for c in project.timeline.clips if c.track_id == track.id)
    source = project.source_by_id(next((lead for lead in own if lead in synced), None) or "")
    return source or lead_source(project, track, create=create)


def by_file_clock(evidence: SyncEvidence | None, starts_at: float) -> SyncEvidence | None:
    """*evidence* for a file whose own clock reads *starts_at* where the file starts."""
    if evidence is None or evidence.manual_offset_sec is None:
        return evidence
    return replace(evidence, manual_offset_sec=evidence.manual_offset_sec - starts_at)


def measure_sync(
    evidence: SyncEvidence | None, lead: SourceRecording, media_id: str
) -> CameraSyncMeasurement:
    ev = evidence or SyncEvidence()
    return measure_camera_sync(
        media_id=media_id,
        lead_source_id=lead.id,
        ledger_anchors=ev.ledger_anchors,
        sound=ev.sound,
        clap_evidence=ev.clap,
        timecode=ev.timecode,
        manual_offset_sec=ev.manual_offset_sec,
        lip_offset_ms=ev.lip_offset_ms,
    )


def sync_row(measurement: CameraSyncMeasurement, row_id: str) -> CameraSync:
    alpha = 1.0 + measurement.drift_ppm * 1e-6
    if alpha <= 0.0:
        raise _refuse("Sync clock drift must keep time moving forward.")
    drift_ppm = max(-MAX_DRIFT_PPM, min(MAX_DRIFT_PPM, (1.0 / alpha - 1.0) * 1e6))
    row_scale = 1.0 + drift_ppm * 1e-6
    offset_sec = -measurement.offset_sec * row_scale
    cum_delta = 0.0
    steps: list[SyncStep] = []
    for step in sorted(measurement.steps, key=lambda s: s.at_sec):
        cum_delta += step.delta_sec
        lead_at = step.at_sec * alpha + measurement.offset_sec + cum_delta
        if lead_at <= 0.0:
            offset_sec -= step.delta_sec * row_scale
        elif steps and lead_at <= steps[-1].at_sec:
            steps[-1] = SyncStep(
                at_sec=steps[-1].at_sec,
                delta_sec=steps[-1].delta_sec - step.delta_sec,
            )
        else:
            steps.append(SyncStep(at_sec=lead_at, delta_sec=-step.delta_sec))
    if len(steps) > MAX_SYNC_STEPS:
        raise _refuse(f"Sync requires {len(steps)} steps (limit is {MAX_SYNC_STEPS}).")
    return CameraSync(
        id=row_id,
        lead_source_id=measurement.lead_source_id,
        offset_sec=offset_sec,
        drift_ppm=drift_ppm,
        steps=steps,
        lip_offset_ms=measurement.lip_offset_ms,
        method=measurement.method,
        confidence=measurement.confidence,
        confirmed=measurement.confirmed,
    )


def submit_camera_mutation(
    ws: ProjectWorkspace,
    label_before: str,
    label_after: str,
    fn: Callable[[EpisodeProject], _T],
    *,
    operation: str,
) -> _T:
    from podcast_mcp.services.document_sync import SystemHistorySpec, submit_system_mutation

    return submit_system_mutation(
        ws,
        label_after,
        fn,
        mode="mutate",
        client_id="system:video_ingest",
        projection="full",
        history=SystemHistorySpec(before=label_before, after=label_after, operation=operation),
    )


def locate_camera_media(
    project: EpisodeProject, camera_id: str, media_id: str
) -> tuple[Camera, CameraMedia, SourceRecording]:
    if not isinstance(camera_id, str) or not isinstance(media_id, str):
        raise _refuse("camera_id and media_id must be strings.")
    camera = next((c for c in project.timeline.cameras if c.id == camera_id), None)
    media = next((m for m in camera.media if m.id == media_id), None) if camera else None
    source = project.source_by_id(media.source_id) if media else None
    if camera is None or media is None or source is None:
        raise _refuse(f"Camera {camera_id!r} has no media {media_id!r} in this project.")
    return camera, media, source


def locate_same_media(
    project: EpisodeProject, camera_id: str, media_id: str, before: SourceRecording
) -> tuple[CameraMedia, SourceRecording]:
    """The camera file as it is in the show now, after its file on disk was read for minutes.

    Refused unless it is still *before*: someone can have edited the show meanwhile, and a camera
    that is removed leaves its id to the next one.
    """
    try:
        _, media, now = locate_camera_media(project, camera_id, media_id)
    except CodedValueError:
        now = None
    if now is None or _identity(now) != _identity(before):
        raise _refuse("This camera file changed in the show meanwhile. Try again.")
    return media, now


def _identity(source: SourceRecording) -> tuple[str | None, ...]:
    """Without its copy in a bucket, which can be made while the file is read."""
    stored = source.storage
    return source.path, *((stored.quick_fp, stored.sha256) if stored is not None else ())


def put_sync_row(
    project: EpisodeProject, evidence: SyncEvidence | None, camera_id: str, media_id: str
) -> tuple[CameraSync, str]:
    camera, media, source = locate_camera_media(project, camera_id, media_id)
    lead = file_lead(project, camera, media, create=True)
    video = source.video
    clock = video.start_pts_sec if video is not None else 0.0
    measured = measure_sync(by_file_clock(evidence, clock), lead, media.id)
    row = sync_row(measured, f"{media.id}_sync")
    slot = next((i for i, r in enumerate(media.sync) if r.lead_source_id == lead.id), None)
    if slot is None:
        taken = {r.id for r in media.sync}  # one for another track that it followed
        row_id = next_id(f"{row.id}_", taken) if row.id in taken else row.id
        media.sync.append(row.model_copy(update={"id": row_id}))
    else:
        found = media.sync[slot]
        if row.method == "manual" and found.usable:
            row = _nudged(found, row)
        row = row.model_copy(update={"id": found.id})
        end = clock + (video.duration_sec if video is not None else 0.0)
        media.sync = rows_moved(media, row, end)
    return row, measured.detail


def _nudged(found: CameraSync, typed: CameraSync) -> CameraSync:
    """*typed* with the pauses and the clock drift that were found, where it corrects the offset.

    A pause stays at its place in the camera's file. One typed far from the offset found says
    that the sound was matched wrongly, pauses and all.
    """
    later = typed.offset_sec - found.offset_sec
    if abs(later) > NUDGE_MAX_SEC:
        return typed
    added, steps = steps_later(found, -later)
    offset = typed.offset_sec + added
    return typed.model_copy(
        update={"offset_sec": offset, "drift_ppm": found.drift_ppm, "steps": steps}
    )


def sync_camera_to_track(
    ws: ProjectWorkspace, *, camera_id: str, media_id: str, evidence: SyncEvidence | None = None
) -> SyncCameraResult:
    """Run the sync waterfall for one camera file against its followed track (undoable)."""
    camera, _, _ = locate_camera_media(ws.project, camera_id, media_id)
    lead_source(ws.project, dialogue_track(ws.project, camera.follows_track_id))

    def apply(project: EpisodeProject) -> tuple[CameraSync, str]:
        before = camera_media_spans(project, {media_id})
        saved = put_sync_row(project, evidence, camera_id, media_id)
        redirect_after_media(project, {media_id}, before)
        return saved

    row, detail = submit_camera_mutation(
        ws,
        f"sync {media_id}",
        f"synced {media_id}",
        apply,
        operation="sync_camera_to_track",
    )
    return SyncCameraResult(
        camera_id,
        media_id,
        row.lead_source_id,
        row.method,
        row.confidence,
        row.offset_sec,
        row.usable,
        detail,
    )


def place_camera(
    ws: ProjectWorkspace,
    *,
    camera_id: str,
    offset_sec: float,
    media_id: str | None = None,
    lip_offset_ms: float = 0.0,
) -> SyncCameraResult:
    """Start one camera file *offset_sec* into its recording (``file_lead``), the one that
    ``list_cameras`` tells its start in. *media_id* picks one of several."""
    camera = next((c for c in ws.project.timeline.cameras if c.id == camera_id), None)
    if camera is None:
        raise _refuse(f"Unknown camera {camera_id!r} in this project.")
    if media_id is None and len(camera.media) != 1:
        # Its files started at different moments, so one offset is wrong for all but one.
        raise _refuse("An offset fits one file. Pick a file of the camera.")
    return sync_camera_to_track(
        ws,
        camera_id=camera_id,
        media_id=media_id if media_id is not None else camera.media[0].id,
        evidence=SyncEvidence(manual_offset_sec=offset_sec, lip_offset_ms=lip_offset_ms),
    )


def camera_file_name(camera: Camera, media: CameraMedia) -> str:
    """What to call a file of *camera*. The label of a recorded take's segment is data."""
    if media.kind == "segment":
        return f"Part {camera.media.index(media) + 1}"
    return (media.label or "").strip() or media.id


def camera_file_title(project: EpisodeProject, camera: Camera, media: CameraMedia) -> str:
    """The camera's name in a message about *media*, with the file's where it has several."""
    name = camera_name(camera, project.timeline.cameras)
    return f"{camera_file_name(camera, media)} of {name}" if len(camera.media) > 1 else name


def followed_recording(
    project: EpisodeProject, camera: Camera, media: CameraMedia
) -> SourceRecording | None:
    """The recording that *media* of *camera* follows, or None once its track has none."""
    try:
        return file_lead(project, camera, media)
    except CodedValueError:
        return None


def proposed_sync(project: EpisodeProject, camera: Camera, media: CameraMedia) -> CameraSync | None:
    """The place that only its timecode gives *media*, which the show doesn't use before a person
    takes it. None for a file in place, and for a recorded take, which the room's clock places."""
    if media.kind == "segment" or not any(
        row.method == "timecode" and row.unsynced for row in media.sync
    ):
        return None
    lead = followed_recording(project, camera, media)
    row = media.sync_for(lead.id) if lead is not None else None
    if row is None or row.usable or row.method != "timecode":
        return None
    return None if media.id in camera_syncs(project, camera) else row


def proposed_starts(project: EpisodeProject, camera: Camera) -> Mapping[str, float]:
    """By file of *camera*, where the ones with a proposal would start."""
    return {
        media.id: file_start_sec(row, project.source_by_id(media.source_id))
        for media in camera.media
        if (row := proposed_sync(project, camera, media)) is not None
    }


@dataclass(frozen=True)
class ListenedFile:
    """A camera file as it was when ShareCut began to listen to it."""

    camera_id: str
    media_id: str
    #: The recording that was heard. An id can be that of another file by now.
    source: SourceRecording
    #: The recording that the camera followed, if it had one.
    lead_id: str | None
    #: Its sync to that recording.
    before: CameraSync | None


@dataclass(frozen=True)
class HeardFile:
    """What the sound of one camera file said."""

    file: ListenedFile
    measured: CameraSyncMeasurement


@dataclass(frozen=True)
class SavedSyncs:
    """The ids of the files that :func:`save_sound_syncs` saved, and of those it left alone."""

    saved: frozenset[str] = frozenset()
    #: Someone changed their sync, or whom their camera follows, while they were listened to.
    changed: frozenset[str] = frozenset()
    #: Those that had a place proposed by their timecode, which no longer holds.
    dropped: frozenset[str] = frozenset()


def _same_file(now: SourceRecording | None, heard: SourceRecording) -> bool:
    if now is None:
        return False
    if now.storage is not None and heard.storage is not None and heard.storage.quick_fp:
        return now.storage.quick_fp == heard.storage.quick_fp
    return now.path == heard.path


def state_since(project: EpisodeProject, file: ListenedFile) -> Literal["same", "changed", "gone"]:
    """What became of *file* in *project* meanwhile.

    Changed is one that someone lined up, or that follows another recording now.
    """
    camera = next((c for c in project.timeline.cameras if c.id == file.camera_id), None)
    media = next((m for m in camera.media if m.id == file.media_id), None) if camera else None
    if camera is None or media is None:
        return "gone"
    if not _same_file(project.source_by_id(media.source_id), file.source):
        return "gone"
    lead = followed_recording(project, camera, media)
    if lead is None or lead.id != file.lead_id:
        return "changed"
    row = media.sync_for(lead.id)
    return "changed" if row is not None and row.usable and row != file.before else "same"


def save_sound_syncs(
    ws: ProjectWorkspace,
    found: Sequence[HeardFile],
    propose: Callable[[EpisodeProject], frozenset[str]],
) -> SavedSyncs:
    """Save what the sounds said in one undo step, with what the timecodes propose after that.

    The project can have changed while the sounds were compared: a file that is gone is left out,
    and so is one that someone lined up meanwhile, or that now follows another recording.
    *propose* works the proposals out anew and says which are gone.
    """

    def apply(project: EpisodeProject) -> SavedSyncs:
        saved: set[str] = set()
        changed: set[str] = set()
        before = camera_media_spans(project, {heard.file.media_id for heard in found})
        for heard in found:
            file = heard.file
            state = state_since(project, file)
            if state == "changed":
                changed.add(file.media_id)
            elif state == "same":
                evidence = SyncEvidence(sound=heard.measured)
                put_sync_row(project, evidence, file.camera_id, file.media_id)
                saved.add(file.media_id)
        if saved:
            redirect_after_media(project, saved, before)
        return SavedSyncs(frozenset(saved), frozenset(changed), propose(project))

    return submit_camera_mutation(
        ws, "sync cameras", "synced cameras", apply, operation="sync_cameras_from_sound"
    )

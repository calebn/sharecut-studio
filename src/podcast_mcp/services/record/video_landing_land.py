from __future__ import annotations

import logging
import time
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from podcast_mcp.engines.video_sync import CameraSyncMeasurement
from podcast_mcp.models import Camera, EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import (
    DownloadCancelled,
    SegmentLedgerAnchor,
    VideoSegmentSpec,
    find_landed_segment,
    hear_segment,
    land_video_segment,
)
from podcast_mcp.services.record.landing_errors import RecordLandingError
from podcast_mcp.services.record.landing_lock import room_land_lock
from podcast_mcp.services.record.landing_math import duration_s, record_source_id
from podcast_mcp.services.record.landing_video import video_take_id
from podcast_mcp.services.record.state import TakeState, owed_segments
from podcast_mcp.services.record.take_wall import shown_length, starts_in_take
from podcast_mcp.services.record.upload import RecordUploadService
from podcast_mcp.services.record.upload_direct import video_segment_relpath
from podcast_mcp.services.record.video_landing_authority import (
    OVERRUN_TOLERANCE_SEC,
    Verdict,
    VerdictKind,
    decide,
)
from podcast_mcp.services.record.video_landing_lead import (
    AudioSpan,
    Lead,
    choose_lead,
    pick_camera,
)
from podcast_mcp.services.record.video_segment_probe import VideoSegmentFacts
from podcast_mcp.services.record.video_segment_store import (
    VideoSegmentReason,
    VideoSegmentRow,
    VideoSegmentState,
)
from podcast_mcp.services.record.video_upload_multipart import MISMATCH_SUFFIX
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.fingerprint import FileStamp, file_stamp
from podcast_mcp.util.hashing import sha256_file
from podcast_mcp.util.wav import WAV_HEADER_BYTES
from podcast_mcp.util.workspace_admission import operation, project_ref
from podcast_mcp.util.workspace_paths import resolve_under_workspace
from podcast_mcp.util.write_failure import ProjectWriteFailedError, is_disk_full

if TYPE_CHECKING:
    from podcast_mcp.services.record.video_landing_cycle import VideoLandingCycle

log = logging.getLogger(__name__)

_S = VideoSegmentState
_R = VideoSegmentReason
HASH_READS = 2
DISK_FULL_STATUS = 507


def _length(row: VideoSegmentRow, verdict: Verdict, facts: VideoSegmentFacts) -> float:
    """How much of the file is shown: no more than up to a pause or Stop that it ran past."""
    length, declared = facts.duration_sec, row.duration_sec
    if declared < length <= declared + OVERRUN_TOLERANCE_SEC:
        length = declared
    return shown_length(verdict.take, verdict.start_sec, length)


def _hash_ok(path: Path, expected: str) -> bool:
    return sha256_file(path).lower() == expected.lower()


def _waits_for_audio(project: EpisodeProject, row: VideoSegmentRow, verdict: Verdict) -> bool:
    if not row.probe_json:
        return False
    try:
        facts = VideoSegmentFacts.from_json(row.probe_json)
    except (ValueError, KeyError, TypeError):
        return False
    return _find_lead(project, row, verdict, _length(row, verdict, facts)) is None


def _prelock(
    cycle: VideoLandingCycle,
    project: EpisodeProject,
    row: VideoSegmentRow,
    verdict: Verdict,
    rel: str,
) -> FileStamp | bool:
    """Hash the file before the land lock. Returns the stamp it had before the read that
    matched, or, when the row cannot land now, whether the pass made progress."""
    store = cycle.store()
    path = cycle.root / rel
    if not path.is_file():
        if (cycle.root / "media").is_dir():
            store.transition(
                row.key,
                row.sha256,
                row.state,
                _S.FAILED,
                reason=_R.FILE_MISSING,
                now_ns=cycle.now(),
            )
            return True
        cycle.defer(row, _R.PROJECT_BUSY)
        return False
    if _waits_for_audio(project, row, verdict):
        cycle.defer(row, _R.WAITING_AUDIO)
        return False
    for _ in range(HASH_READS):
        stamp = file_stamp(path)
        if _hash_ok(path, row.sha256):
            return stamp
    aside = path.with_name(path.name + MISMATCH_SUFFIX)
    path.replace(aside)
    store.transition(
        row.key, row.sha256, row.state, _S.FAILED, reason=_R.SHA256_MISMATCH, now_ns=cycle.now()
    )
    return True


def _spans(
    project: EpisodeProject, uploads: RecordUploadService, row: VideoSegmentRow, take: TakeState
) -> tuple[list[AudioSpan], int]:
    status = uploads.status(session_id=row.session_id, participant_id=row.participant_id)
    acked = sorted(
        (
            seg
            for seg in status["segments"]
            if int(seg["take_index"]) == row.take_index and seg.get("file_ack")
        ),
        key=lambda seg: int(seg["segment_index"]),
    )
    files: list[tuple[float, float]] = []
    spans: list[AudioSpan] = []
    for seg in acked:
        index = int(seg["segment_index"])
        source = project.source_by_id(
            record_source_id(row.session_id, row.take_index, row.participant_id, index)
        )
        landed = source.duration_sec if seg.get("landed") and source is not None else None
        # Where the files after it begin also hangs on one that is still on its way to the project.
        samples = max(0, int(seg.get("byte_length") or 0) - WAV_HEADER_BYTES) // 2
        length = duration_s(samples) if landed is None else landed
        files.append((int(seg.get("join_offset_ms") or 0) / 1000.0, length))
        spans.append(AudioSpan(index, 0.0, landed or None, landed is not None))
    starts = starts_in_take(take, files)
    placed = [replace(span, start_sec=start) for span, start in zip(spans, starts, strict=True)]
    return placed, max((span.segment_index for span in spans), default=-1)


def _find_lead(
    project: EpisodeProject, row: VideoSegmentRow, verdict: Verdict, length: float
) -> tuple[Lead, str] | None:
    assert verdict.take is not None and verdict.person is not None
    spans, have_max = _spans(project, RecordUploadService(project), row, verdict.take)
    owed = owed_segments(verdict.take, verdict.person, have_max)
    lead = choose_lead(start_sec=verdict.start_sec, length_sec=length, spans=spans, owed=owed)
    if lead is None:
        return None
    track_id = _lead_track(project, row, lead, verdict.start_sec - lead.start_sec, length)
    return None if track_id is None else (lead, track_id)


def _track_for(project: EpisodeProject, source_id: str, start: float, length: float) -> str | None:
    best: tuple[float, str] | None = None
    for clip in project.clips:
        if clip.source_id != source_id:
            continue
        overlap = max(0.0, min(start + length, clip.source_end) - max(start, clip.source_start))
        if best is None or overlap > best[0]:
            best = (overlap, clip.track_id)
    return None if best is None else best[1]


def _facts(cycle: VideoLandingCycle, row: VideoSegmentRow, rel: str) -> VideoSegmentFacts:
    if row.probe_json:
        try:
            return VideoSegmentFacts.from_json(row.probe_json)
        except (ValueError, KeyError, TypeError):
            pass
    return cycle.probe(cycle.root / rel)


def _mark_landed(cycle: VideoLandingCycle, row: VideoSegmentRow, media_id: str) -> bool:
    done = cycle.store().transition(
        row.key, row.sha256, _S.STAGED, _S.LANDED, media_id=media_id, now_ns=cycle.now()
    )
    return done.applied


def _refuse(cycle: VideoLandingCycle, row: VideoSegmentRow, reason: _R) -> bool:
    cycle.store().transition(
        row.key, row.sha256, _S.STAGED, _S.LAND_FAILED, reason=reason, now_ns=cycle.now()
    )
    return True


def _land_error(cycle: VideoLandingCycle, row: VideoSegmentRow, exc: Exception) -> bool:
    fresh = ProjectWorkspace.open(cycle.path).project
    found = find_landed_segment(
        fresh,
        take_id=video_take_id(row.session_id, row.take_index, row.participant_id),
        segment_index=row.segment_index,
        sha256=row.sha256,
    )
    if found is not None:
        return _mark_landed(cycle, row, found)
    if isinstance(exc, CodedValueError):
        if exc.code == "conflict":
            overlap = "overlaps" in str(exc)
            return _refuse(cycle, row, _R.SEGMENT_OVERLAP if overlap else _R.SEGMENT_CONFLICT)
        if exc.code not in {"missing_media", "sha256_mismatch"}:
            return _refuse(cycle, row, _R.PROJECT_REFUSED)
    full = is_disk_full(exc) or (
        isinstance(exc, ProjectWriteFailedError) and exc.status == DISK_FULL_STATUS
    )
    cycle.defer(row, _R.DISK_FULL if full else _R.PROJECT_BUSY)
    return False


def land_staged_row(cycle: VideoLandingCycle, row: VideoSegmentRow) -> bool:
    verdict = cycle.verdict(row)
    if verdict is None:
        return False
    rel = video_segment_relpath(
        row.session_id, row.participant_id, row.take_index, row.segment_index, row.sha256
    )
    outer = ProjectWorkspace.open(cycle.path)
    already = find_landed_segment(
        outer.project,
        take_id=video_take_id(row.session_id, row.take_index, row.participant_id),
        segment_index=row.segment_index,
        sha256=row.sha256,
    )
    verified = heard = None
    if already is None:
        checked = _prelock(cycle, outer.project, row, verdict, rel)
        if isinstance(checked, bool):
            return checked
        verified = checked
        try:
            heard = _hear(cycle, outer.project, row, verdict, rel)
        except DownloadCancelled:
            raise
        except Exception:
            log.warning("a camera segment stays where the clock puts it", exc_info=True)
    held = time.monotonic()
    try:
        with (
            operation(project_ref(outer.project)),
            room_land_lock(outer.project.workspace_path(), row.session_id),
        ):
            return _land_locked(cycle, row, rel, verified, heard)
    except RecordLandingError:
        cycle.defer(row, _R.PROJECT_BUSY)
        return False
    finally:
        log.info("video landing hold seconds=%.2f", time.monotonic() - held)


def _land_locked(
    cycle: VideoLandingCycle,
    row: VideoSegmentRow,
    rel: str,
    verified: FileStamp | None,
    heard: CameraSyncMeasurement | None,
) -> bool:
    store = cycle.store()
    current = store.get(row.key)
    if current is None or current.sha256 != row.sha256 or current.state is not _S.STAGED:
        return False
    ws = ProjectWorkspace.open(cycle.path)
    project = ws.project
    verdict = decide(project, current)
    if verdict.kind is not VerdictKind.GO:
        cycle.apply_verdict(current, verdict)
        return verdict.kind is not VerdictKind.WAIT and verdict.kind is not VerdictKind.LIVE
    take_id = video_take_id(row.session_id, row.take_index, row.participant_id)
    found = find_landed_segment(
        project, take_id=take_id, segment_index=row.segment_index, sha256=row.sha256
    )
    if found is not None:
        return _mark_landed(cycle, row, found)
    if verified is None:
        # Undone since the read above, so the file was not hashed. The next pass does it.
        return True
    try:
        facts = _facts(cycle, row, rel)
        length = _length(row, verdict, facts)
        found_lead = _find_lead(project, row, verdict, length)
        if found_lead is None:
            cycle.defer(row, _R.WAITING_AUDIO)
            return False
        lead, track_id = found_lead
        camera_id, exists = pick_camera(project, track_id=track_id, take_id=take_id)
        new_camera = None
        if not exists:
            track = project.track_by_id(track_id)
            assert track is not None
            new_camera = Camera(
                id=camera_id, label=f"{track.label} camera", follows_track_id=track_id
            )
        lead_id = record_source_id(
            row.session_id, row.take_index, row.participant_id, lead.segment_index
        )
        offset = verdict.start_sec - lead.start_sec
        anchor = SegmentLedgerAnchor(
            max(facts.start_pts_sec, 0.0), offset - min(facts.start_pts_sec, 0.0)
        )
        spec = VideoSegmentSpec(
            take_id=take_id,
            participant_id=row.participant_id,
            camera_id=camera_id,
            segment_index=row.segment_index,
            rung_id=row.rung_id,
            width=facts.width,
            height=facts.height,
            fps=facts.fps,
            start_session_sec=verdict.start_sec,
            duration_sec=length,
            sha256=row.sha256,
            codec=facts.codec,
            lead_source_id=lead_id,
            ledger_anchors=(anchor,),
            expected_bytes=row.declared_bytes,
        )
        result = land_video_segment(
            ws,
            segment=spec,
            segment_path=rel,
            new_camera=new_camera,
            verified=verified,
            # Everyone's video of the take undoes together, as its audio does.
            undo_group={"session_id": row.session_id, "take_index": row.take_index},
            heard=heard,
        )
    except Exception as exc:
        log.warning("video landing failed (%s)", type(exc).__name__, exc_info=True)
        return _land_error(cycle, row, exc)
    return _mark_landed(cycle, row, result.media_id)


def _hear(
    cycle: VideoLandingCycle,
    project: EpisodeProject,
    row: VideoSegmentRow,
    verdict: Verdict,
    rel: str,
) -> CameraSyncMeasurement | None:
    """Where the file's sync sound puts it in the person's recording; None when it can't tell.

    It reads both for some seconds, so it runs before the land lock, like the hash, and once for
    a file while the worker lives, also when the project is busy after it.
    """

    def check(_share: float) -> None:
        if cycle.stopping():
            raise DownloadCancelled("The landing was cancelled.")

    facts = _facts(cycle, row, rel)
    length = _length(row, verdict, facts)
    found = _find_lead(project, row, verdict, length)
    if found is None:
        return None
    lead, _track = found
    lead_id = record_source_id(
        row.session_id, row.take_index, row.participant_id, lead.segment_index
    )
    source = project.source_by_id(lead_id)
    assert source is not None
    try:
        lead_path = resolve_under_workspace(project, source.path)
    except ValueError:
        return None
    if not lead_path.is_file():
        return None
    key = (row.sha256, lead_id)
    if key not in cycle.heard:
        cycle.heard[key] = hear_segment(
            cycle.root / rel,
            lead_path,
            lead_source_id=lead_id,
            offset_sec=verdict.start_sec - lead.start_sec - facts.start_pts_sec,
            first_pts_sec=facts.start_pts_sec,
            length_sec=length,
            on_progress=check,
        )
    return cycle.heard[key]


def _lead_track(
    project: EpisodeProject, row: VideoSegmentRow, lead: Lead, start: float, length: float
) -> str | None:
    source_id = record_source_id(
        row.session_id, row.take_index, row.participant_id, lead.segment_index
    )
    return _track_for(project, source_id, start, length)


__all__ = ["land_staged_row"]

"""Video segment landing and continuity auditing service (VID-14)."""

from __future__ import annotations

import hmac
import json
import logging
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, fields, replace
from fractions import Fraction
from pathlib import Path
from typing import Any, Literal

from podcast_mcp.edits.program_direct import camera_media_spans, redirect_after_media
from podcast_mcp.engines import video_segment_landing as _eng
from podcast_mcp.engines import video_sync as _sync_eng
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.video_identity import compute_quick_fp
from podcast_mcp.engines.video_probe_parser import (
    parse_video_probe_payload,
    video_stream_info_from_probe,
)
from podcast_mcp.engines.video_segment_landing import SegmentLedgerAnchor as SegmentLedgerAnchor
from podcast_mcp.engines.video_segment_leads import (
    LeadFile,
    move_rows,
    rows_beside,
)
from podcast_mcp.engines.video_segment_sound import SegmentPart, is_near_clock, line_up
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    CameraSync,
    EpisodeProject,
    MediaStorage,
    SourceRecording,
    VideoStreamInfo,
)
from podcast_mcp.models.video import MAX_FPS, MAX_FPS_DEN, MAX_SYNC_STEPS, SyncMethod
from podcast_mcp.project.invariants import project_invariant_violations
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import SystemHistorySpec, submit_system_mutation
from podcast_mcp.services.media.camera_sync import sync_row
from podcast_mcp.services.media.video_export import _resolve_contained_path
from podcast_mcp.util import process
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.fingerprint import FileStamp, file_stamp
from podcast_mcp.util.hashing import sha256_file

logger = logging.getLogger(__name__)

_CLIENT_ID = "system:video_segment_landing"
_SEGMENT_META_VERSION = 1
_NO_LEAD = "none"
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SHA256_HEX_RE = re.compile(r"\A[0-9a-fA-F]{64}\Z")


class _DictResult:
    def to_dict(self: Any) -> Mapping[str, Any]:
        def p(v: Any) -> Any:
            if hasattr(v, "to_dict"):
                return v.to_dict()
            return [p(x) for x in v] if isinstance(v, tuple) else v

        return {f.name: p(getattr(self, f.name)) for f in fields(self)}


@dataclass(frozen=True)
class VideoSegmentSpec:
    """Validated metadata describing one video recording segment to land into a project."""

    take_id: str
    participant_id: str
    camera_id: str
    segment_index: int
    rung_id: str
    width: int
    height: int
    fps: float
    start_session_sec: float
    duration_sec: float
    sha256: str
    quick_fp: str | None = None
    codec: str = "h264"
    lead_source_id: str | None = None
    ledger_anchors: tuple[SegmentLedgerAnchor, ...] = ()
    expected_bytes: int | None = None


@dataclass(frozen=True)
class SegmentContinuitySpanResult(_DictResult):
    """Serialized continuity span view for one landed segment."""

    segment_index: int
    media_id: str
    rung_id: str
    width: int
    height: int
    fps: float
    timeline_start_sec: float
    timeline_end_sec: float
    is_rung_transition: bool
    gap_before_sec: float


@dataclass(frozen=True)
class CameraContinuityAuditResult(_DictResult):
    """Take-level continuity report across a camera's persisted landed video segments."""

    take_id: str
    camera_id: str
    spans: tuple[SegmentContinuitySpanResult, ...]
    rung_sequence: tuple[str, ...]
    rung_transition_count: int
    missing_segment_indices: tuple[int, ...]
    has_gaps: bool
    total_playable_duration_sec: float
    remux_required: bool = False


@dataclass(frozen=True)
class LandVideoSegmentResult(_DictResult):
    """Outcome of verifying, persisting, and continuity-checking one landed video segment."""

    media_id: str
    source_id: str
    camera_id: str
    take_id: str
    segment_index: int
    rung_id: str
    relpath: str
    sha256: str
    quick_fp: str
    durable_bytes: int
    deduplicated: bool
    sync_method: SyncMethod
    sync_confidence: float
    synced: bool
    missing_segment_indices: tuple[int, ...]
    continuity: CameraContinuityAuditResult


@dataclass(frozen=True)
class _SegmentMeta:
    take_id: str
    participant_id: str
    segment_index: int
    rung_id: str
    sync_method: Literal["ledger", "session_clock"]
    start_session_sec: float
    sync_offset_sec: float
    sync_confidence: float
    anchors: tuple[SegmentLedgerAnchor, ...]


class SegmentCameraTakenError(Exception):
    """The camera a landing meant to add cannot be added any more; read the project again."""


def _err(msg: str, code: str = "invalid_arguments") -> CodedValueError:
    return CodedValueError(msg, code=code)


def _clean_str(value: object, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise _err(f"{name} must be a clean non-empty string.")
    return value.strip()


def _require_camera(project: EpisodeProject, camera_id: str) -> Camera:
    if not project.timeline.cameras:
        raise _err("This project has no video.", "no_video")
    cid = _clean_str(camera_id, "camera_id")
    cam = next((c for c in project.timeline.cameras if c.id == cid), None)
    if cam is None:
        raise _err(f"Unknown camera {camera_id!r} in this project.")
    return cam


def _resolve_lead_source_id(project: EpisodeProject, cam: Camera, requested: str | None) -> str:
    if requested is not None:
        if not isinstance(requested, str) or not requested.strip():
            raise _err("lead_source_id must be a non-empty string or None.")
        sid = requested.strip()
        if project.source_by_id(sid) is None:
            raise _err(f"Unknown lead_source_id {sid!r} in project sources.")
        return sid
    if (trk := project.track_by_id(cam.follows_track_id)) is not None:
        for clip in project.timeline.clips:
            if clip.track_id == trk.id and clip.source_id is not None:
                src = project.source_by_id(clip.source_id)
                if src is not None and src.video is None:
                    return src.id
        if trk.media is not None and (
            by_path := next(
                (s for s in project.sources if s.video is None and s.path == trk.media.path), None
            )
        ):
            return by_path.id
    if (fallback := next((s for s in project.sources if s.video is None), None)) is not None:
        return fallback.id
    raise _err("Project has no audio lead source for segment sync.")


def _encode_segment_meta(plan: _eng.SegmentLandingPlan) -> str:
    m, sy = plan.media, plan.sync
    payload = {
        "v": _SEGMENT_META_VERSION,
        "take_id": m.take_id,
        "participant_id": m.participant_id,
        "segment_index": m.segment_index,
        "rung_id": m.rung_id,
        "start_session_sec": m.start_session_sec,
        "sync_method": sy.method,
        "sync_offset_sec": sy.offset_sec,
        "sync_confidence": sy.confidence,
        "anchors": [[a.media_pts_sec, a.lead_sec] for a in sy.anchors],
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"))


def _finite_float(value: object, name: str, media_id: str, *, non_neg: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise _err(f"Segment media {media_id!r} has invalid {name} metadata.")
    out = float(value)
    if not math.isfinite(out) or (non_neg and out < 0.0):
        raise _err(f"Segment media {media_id!r} has out-of-range {name} metadata.")
    return out


def _decode_segment_meta(raw: str | None, media_id: str) -> _SegmentMeta:
    if not isinstance(raw, str) or not raw.strip():
        raise _err(f"Segment media {media_id!r} is missing landing metadata.")
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise _err(f"Segment media {media_id!r} has malformed landing metadata.") from exc
    if not isinstance(data, Mapping) or data.get("v") != _SEGMENT_META_VERSION:
        raise _err(f"Segment media {media_id!r} has unsupported landing metadata version.")
    seg_idx = data.get("segment_index")
    if isinstance(seg_idx, bool) or not isinstance(seg_idx, int) or seg_idx < 0:
        raise _err(f"Segment media {media_id!r} has invalid segment_index metadata.")
    vals: dict[str, str] = {}
    for key in ("take_id", "participant_id", "rung_id"):
        val = data.get(key)
        if not isinstance(val, str) or not val.strip():
            raise _err(f"Segment media {media_id!r} has invalid {key} metadata.")
        vals[key] = val.strip()
    sm = data.get("sync_method")
    if sm not in ("ledger", "session_clock"):
        raise _err(f"Segment media {media_id!r} has invalid sync_method metadata.")
    raw_anchors = data.get("anchors", [])
    if not isinstance(raw_anchors, Sequence) or isinstance(raw_anchors, str | bytes):
        raise _err(f"Segment media {media_id!r} has invalid anchors metadata.")
    anchors: list[SegmentLedgerAnchor] = []
    for pair in raw_anchors:
        if not isinstance(pair, Sequence) or isinstance(pair, str | bytes) or len(pair) != 2:
            raise _err(f"Segment media {media_id!r} has malformed anchor pair.")
        a_pts = _finite_float(pair[0], "anchor.media_pts_sec", media_id, non_neg=True)
        a_lead = _finite_float(pair[1], "anchor.lead_sec", media_id)
        anchors.append(SegmentLedgerAnchor(a_pts, a_lead))
    sm_lit: Literal["ledger", "session_clock"] = "ledger" if sm == "ledger" else "session_clock"
    fkeys = ("start_session_sec", "sync_offset_sec", "sync_confidence")
    fvals = [
        _finite_float(data.get(k), k, media_id, non_neg=(k != "sync_offset_sec")) for k in fkeys
    ]
    t_id, p_id, r_id = vals["take_id"], vals["participant_id"], vals["rung_id"]
    a0, a1, a2 = fvals
    return _SegmentMeta(t_id, p_id, seg_idx, r_id, sm_lit, a0, a1, a2, tuple(anchors))


def _sync_steps_from_anchors(
    anchors: Sequence[SegmentLedgerAnchor], base_offset_sec: float
) -> tuple[_sync_eng.SyncStep, ...]:
    steps: list[_sync_eng.SyncStep] = []
    cum, last_pts = base_offset_sec, -1.0
    for anchor in sorted(anchors, key=lambda a: a.media_pts_sec):
        pts = float(anchor.media_pts_sec)
        if pts <= last_pts:
            continue
        delta = (float(anchor.lead_sec) - pts) - cum
        if abs(delta) > 1e-9:
            steps.append(_sync_eng.SyncStep(at_sec=pts, delta_sec=delta))
            cum += delta
        last_pts = pts
        if len(steps) >= MAX_SYNC_STEPS:
            break
    return tuple(steps)


def _picture_sec(meta: _SegmentMeta, video: VideoStreamInfo) -> float:
    """How long the picture is. The file's seconds also count the sync sound before it."""
    first = min((anchor.media_pts_sec for anchor in meta.anchors), default=0.0)
    return float(video.duration_sec) - max(0.0, first - video.start_pts_sec)


def _landed_parts(
    project: EpisodeProject, cam: Camera, take_id: str, leads: Sequence[LeadFile]
) -> list[SegmentPart]:
    """The take's segments that are on *cam*, by the clock and where they are now."""
    starts = {lead.source_id: lead.start_sec for lead in leads}
    parts: list[SegmentPart] = []
    for media in cam.media:
        if media.kind != "segment" or _segment_take_id(media.label) != take_id:
            continue
        meta = _decode_segment_meta(media.label, media.id)
        src = project.source_by_id(media.source_id)
        row = next((row for row in media.sync if row.id == media.landed_row_id), None)
        if src is None or src.video is None or not meta.anchors or row is None:
            continue
        first, lead_start = meta.anchors[0].media_pts_sec, starts.get(row.lead_source_id)
        parts.append(
            SegmentPart(
                media.id,
                row.lead_source_id,
                meta.start_session_sec,
                _picture_sec(meta, src.video),
                first,
                # Its lead can be another one by now than the one it landed with.
                meta.sync_offset_sec
                if lead_start is None
                else meta.start_session_sec - lead_start - first,
                row,
                frozenset(other.lead_source_id for other in media.sync),
            )
        )
    return parts


def _picture_pts(meta: _SegmentMeta, video: VideoStreamInfo) -> tuple[float, float]:
    first = min((anchor.media_pts_sec for anchor in meta.anchors), default=0.0)
    return first, first + _picture_sec(meta, video)


def _on_the_clock(
    media: CameraMedia, video: VideoStreamInfo, take_id: str
) -> tuple[tuple[float, float], CameraSync | None]:
    """Where the picture of *media* is in its file, and the row that the take's clock gives it,
    which only a camera of the room has."""
    if media.kind != "segment":
        return (video.start_pts_sec, video.start_pts_sec + video.duration_sec), None
    meta = _decode_segment_meta(media.label, media.id)
    pts = _picture_pts(meta, video)
    return pts, CameraSync(
        id=media.landed_row_id,
        lead_source_id=take_id,
        offset_sec=pts[0] - meta.start_session_sec,
        method="ledger",
        confidence=meta.sync_confidence,
    )


def follow_leads(project: EpisodeProject, take_id: str, leads: Sequence[LeadFile]) -> set[str]:
    """Give the camera files of a take a sync row for each audio file they were recorded beside,
    and say which files changed. An imported file is one once it is in sync with one of them.

    *leads* are the person's audio files of the take, also those that just left the project:
    their rows still tell where the camera is."""
    there = {source.id for source in project.sources}
    names = {lead.source_id for lead in leads}
    changed: set[str] = set()
    for media in (media for camera in project.timeline.cameras for media in camera.media):
        source = project.source_by_id(media.source_id)
        if source is None or source.video is None:
            continue
        if media.kind == "segment":
            if segment_media_take_id(media) != take_id:
                continue
        elif names.isdisjoint(row.lead_source_id for row in (*media.sync, *media.left_sync)):
            continue
        pts, clock = _on_the_clock(media, source.video, take_id)
        rows = rows_beside(media, pts, clock, leads, there)
        back = {row.lead_source_id for row in rows}
        media.left_sync = [row for row in media.left_sync if row.lead_source_id not in back]
        if rows != media.sync:
            media.sync = rows
            changed.add(media.id)
    return changed


def _plan_from_project_media(
    project: EpisodeProject, cam: Camera, media: CameraMedia
) -> _eng.SegmentLandingPlan:
    meta = _decode_segment_meta(media.label, media.id)
    src = project.source_by_id(media.source_id)
    if src is None or src.video is None or src.storage is None:
        raise _err(f"Segment media {media.id!r} is missing video source or storage metadata.")
    v, st = src.video, src.storage
    if not st.sha256 or not st.quick_fp or not st.size_bytes:
        raise _err(f"Segment media {media.id!r} is missing sha256/quick_fp/size metadata.")
    head = (media.id, meta.take_id, meta.participant_id, cam.id, meta.segment_index, meta.rung_id)
    tail = (v.width, v.height, float(v.fps_num) / float(v.fps_den), meta.start_session_sec)
    seconds = _picture_sec(meta, v)
    desc = _eng.CameraMediaDescriptor(
        *head, *tail, seconds, int(st.size_bytes), st.sha256, st.quick_fp, False
    )
    # None once the audio file it was recorded beside is taken back, until one lands again.
    row = next(iter(media.sync), None)
    stat: Literal["synced", "unsynced"] = "synced" if row and row.usable else "unsynced"
    sargs = (
        media.id,
        row.lead_source_id if row else _NO_LEAD,
        meta.sync_offset_sec,
        meta.sync_method,
    )
    sync_row = _eng.CameraSyncRow(*sargs, meta.sync_confidence, stat, meta.anchors)
    return _eng.SegmentLandingPlan(media=desc, sync=sync_row, remux_required=False)


def _segment_take_id(raw: str | None) -> str | None:
    """The take a segment's landing metadata names, or None when it is unreadable.

    Looser than ``segment_media_take_id`` on purpose: a segment with any other
    bad field still names its take, so it fails only that take (#6533).
    """
    try:
        data = json.loads(raw) if isinstance(raw, str) else None
    except json.JSONDecodeError:
        return None
    take = data.get("take_id") if isinstance(data, Mapping) else None
    return take.strip() if isinstance(take, str) and take.strip() else None


def _camera_segment_plans(
    project: EpisodeProject, cam: Camera, take_id: str | None
) -> tuple[str, list[_eng.SegmentLandingPlan]]:
    segments = [m for m in cam.media if m.kind == "segment"]
    if take_id is not None:
        tid = _clean_str(take_id, "take_id")
        # Keep only this take's segments before decoding them, so one bad
        # segment fails its own take, not every take on the camera (#6533).
        # A segment whose take cannot be read stays in and still fails closed.
        own = [m for m in segments if _segment_take_id(m.label) in (tid, None)]
        return tid, [_plan_from_project_media(project, cam, m) for m in own]
    plans = [_plan_from_project_media(project, cam, m) for m in segments]
    takes = sorted({p.media.take_id for p in plans})
    if len(takes) > 1:
        raise _err("Camera has segments from multiple takes; pass take_id explicitly.")
    if not takes:
        raise _err(f"Camera {cam.id!r} has no landed segments.")
    return takes[0], plans


def _to_continuity_result(plan: _eng.TakeContinuityPlan) -> CameraContinuityAuditResult:
    spans = tuple(SegmentContinuitySpanResult(**asdict(s)) for s in plan.spans)
    head = (plan.take_id, plan.camera_id, spans, plan.rung_sequence, plan.rung_transition_count)
    tail = (plan.missing_segment_indices, plan.has_gaps, plan.total_playable_duration_sec)
    return CameraContinuityAuditResult(*head, *tail, plan.remux_required)


def _fps_fraction(fps: float) -> Fraction:
    if isinstance(fps, bool) or not isinstance(fps, int | float) or not math.isfinite(fps):
        raise _err("fps must be a finite positive number.")
    frac = Fraction(str(float(fps))).limit_denominator(MAX_FPS_DEN)
    if frac.numerator <= 0 or frac.denominator <= 0 or frac.numerator > MAX_FPS * frac.denominator:
        raise _err(f"fps {fps!r} must be > 0 and <= {MAX_FPS}.")
    return frac


def _verify_segment_file(
    ws_root: Path, segment_path: Path | str, spec: VideoSegmentSpec, verified: FileStamp | None
) -> tuple[Path, str, int, str, str]:
    resolved = _resolve_contained_path(ws_root, segment_path, label="segment_path")
    if not resolved.is_file():
        raise _err("Segment media file is absent on disk.", "missing_media")
    if verified is not None and file_stamp(resolved) != verified:
        raise _err("Segment media file changed after it was checked.", "sha256_mismatch")
    actual_bytes = resolved.stat().st_size
    if actual_bytes <= 0:
        raise _err("Segment media file is empty (0 bytes).")
    if spec.expected_bytes is not None:
        if isinstance(spec.expected_bytes, bool) or not isinstance(spec.expected_bytes, int):
            raise _err("expected_bytes must be an integer >= 1 or None.")
        if actual_bytes != spec.expected_bytes:
            raise _err(f"Size mismatch: expected {spec.expected_bytes}, got {actual_bytes}.")
    if not isinstance(spec.sha256, str) or _SHA256_HEX_RE.fullmatch(spec.sha256) is None:
        raise _err("sha256 must be a 64-char hex SHA-256")
    actual_sha = spec.sha256.lower()
    if verified is None and not hmac.compare_digest(sha256_file(resolved).lower(), actual_sha):
        raise _err("Segment SHA-256 digest verification failed.", "sha256_mismatch")
    qfp = spec.quick_fp if spec.quick_fp is not None else compute_quick_fp(resolved).digest
    rel = resolved.relative_to(ws_root.expanduser().resolve()).as_posix()
    return resolved, rel, actual_bytes, actual_sha, qfp


def _extract_probe_frame_count(payload: Mapping[str, Any], video_stream_index: int) -> int | None:
    streams = payload.get("streams")
    if not isinstance(streams, Sequence) or isinstance(streams, str | bytes):
        return None
    for pos, stream in enumerate(streams):
        if not isinstance(stream, Mapping):
            continue
        idx = stream.get("index")
        if (pos if idx is None else idx) != video_stream_index:
            continue
        raw = stream.get("nb_frames")
        if isinstance(raw, bool):
            return None
        if isinstance(raw, int) and raw >= 0:
            return raw
        if isinstance(raw, str):
            stripped = raw.strip()
            if stripped.isascii() and stripped.isdigit():
                return int(stripped)
        return None
    return None


def _probe_segment_video_info(segment_file: Path, *, fallback: VideoStreamInfo) -> VideoStreamInfo:
    try:
        payload = FFmpegEngine().probe_video_json(segment_file)
        meta = parse_video_probe_payload(payload)
        probed = video_stream_info_from_probe(meta)
    except (
        FFmpegPairResolutionError,
        CodedValueError,
        process.SubprocessError,
        OSError,
        ValueError,
    ) as exc:
        logger.debug("Falling back to declared segment video metadata (%s)", type(exc).__name__)
        return fallback
    frame_count = (
        probed.frame_count
        if probed.frame_count is not None
        else _extract_probe_frame_count(payload, meta.video_stream_index)
    )
    duration_sec = probed.duration_sec
    if fallback.duration_sec > 0.0:
        # That is the picture's own length. The file's seconds also count the sound before it.
        sound_before = (meta.start_time_sec or 0.0) - meta.container_start_sec
        duration_sec = fallback.duration_sec + max(0.0, sound_before)
    return probed.model_copy(update={"duration_sec": duration_sec, "frame_count": frame_count})


def _persist_landed_segment(
    ws: ProjectWorkspace,
    *,
    cam_id: str,
    plan: _eng.SegmentLandingPlan,
    rel: str,
    vinfo: VideoStreamInfo,
    new_camera: Camera | None,
    undo_group: Mapping[str, Any] | None,
    heard: _sync_eng.CameraSyncMeasurement | None,
    leads: Sequence[LeadFile],
) -> CameraSync:
    m, sy = plan.media, plan.sync
    meta_str = _encode_segment_meta(plan)
    method: SyncMethod = "ledger" if sy.method == "ledger" else "timecode"
    steps = _sync_steps_from_anchors(sy.anchors, sy.offset_sec)
    meas = _sync_eng.CameraSyncMeasurement(
        m.media_id, sy.lead_source_id, sy.offset_sec, 0.0, steps, 0.0, method, sy.confidence, False
    )
    first = sy.anchors[0].media_pts_sec
    beside = (m.start_session_sec, m.start_session_sec + m.duration_sec)
    part = SegmentPart(
        m.media_id,
        sy.lead_source_id,
        m.start_session_sec,
        m.duration_sec,
        first,
        sy.offset_sec,
        other_leads=frozenset(lead.source_id for lead in leads if lead.is_beside(*beside)),
    )
    if heard is not None and (
        heard.lead_source_id != sy.lead_source_id or not is_near_clock(part, heard)
    ):
        heard = None

    def apply(project: EpisodeProject) -> CameraSync:
        if new_camera is not None:
            taken = any(c.id == cam_id for c in project.timeline.cameras)
            if taken or project.track_by_id(new_camera.follows_track_id) is None:
                raise SegmentCameraTakenError(cam_id)
            project.timeline.cameras.append(new_camera.model_copy(deep=True))
        cam = _require_camera(project, cam_id)
        parts = _landed_parts(project, cam, m.take_id, leads)
        placed = line_up(part, heard, parts)
        cmedia = CameraMedia(id=m.media_id, source_id=m.media_id, kind="segment", label=meta_str)
        row = sync_row(placed.pop(m.media_id, meas), cmedia.landed_row_id)
        cmedia.sync = [row]
        ends = {other.media_id: other.last_pts_sec for other in parts}
        before = camera_media_spans(project, set(placed)) if placed else []
        for media in cam.media:
            if media.id in placed:
                moved = sync_row(placed[media.id], media.landed_row_id)
                move_rows(media, moved, ends[media.id])
        store = MediaStorage(
            mode="copy", quick_fp=m.quick_fp, sha256=m.sha256, size_bytes=m.durable_bytes
        )
        src = SourceRecording(
            id=m.media_id,
            path=rel,
            label=f"{m.take_id} #{m.segment_index}",
            duration_sec=vinfo.duration_sec,
            video=vinfo,
            storage=store,
        )
        project.sources.append(src)
        cam.media.append(cmedia)
        followed = follow_leads(project, m.take_id, leads)
        redirect_after_media(project, {m.media_id, *placed, *followed}, before)
        if violations := project_invariant_violations(project):
            raise _err(f"Segment landing violated project invariants: {violations[0]}")
        return row

    msg = f"land segment {m.take_id}#{m.segment_index} on {cam_id}"
    spec = SystemHistorySpec(
        before=f"before {msg}",
        after=msg,
        operation="land_video_segment",
        params=dict(undo_group or {"take_id": m.take_id}),
    )
    return submit_system_mutation(
        ws, msg, apply, mode="mutate", client_id=_CLIENT_ID, projection="full", history=spec
    )


def land_video_segment(
    ws: ProjectWorkspace,
    *,
    segment: VideoSegmentSpec,
    segment_path: Path | str,
    expected_segment_count: int | None = None,
    new_camera: Camera | None = None,
    verified: FileStamp | None = None,
    undo_group: Mapping[str, Any] | None = None,
    heard: _sync_eng.CameraSyncMeasurement | None = None,
    leads: Sequence[LeadFile] = (),
) -> LandVideoSegmentResult:
    """Verify, continuity-check, and atomically record one landed recording segment.

    ``new_camera`` is added in the same undo step as its first segment. ``verified`` is the
    file's stamp from before the caller hashed it to ``segment.sha256``: an unchanged stamp
    stands in for a second read of the whole file, which can take half a minute. Segments that
    land one after another with the same ``undo_group`` (by default their take) undo together.
    ``heard`` is where the file's own sound puts it (``hear_segment``, which reads the files for
    seconds, so before any lock). Without it the clock's place stays, unless the sound of another
    segment of the same recorder was heard. ``leads`` are the person's audio files of the take:
    the segment follows each one it was recorded beside.
    """
    if not isinstance(segment, VideoSegmentSpec):
        raise _err("segment must be a VideoSegmentSpec.")
    if (
        not isinstance(segment.codec, str)
        or _CTRL_RE.search(segment.codec)
        or not segment.codec.strip()
    ):
        raise _err("codec must be a clean non-empty string.")
    codec, fps_frac = segment.codec.strip(), _fps_fraction(segment.fps)
    if new_camera is not None and new_camera.id != segment.camera_id:
        raise _err("new_camera must be the segment's camera.")
    cam = new_camera or _require_camera(ws.project, segment.camera_id)
    lead_id = _resolve_lead_source_id(ws.project, cam, segment.lead_source_id)
    resolved_file, rel, nbytes, actual_sha, qfp = _verify_segment_file(
        ws.path.parent, segment_path, segment, verified
    )
    args = (segment.take_id, segment.participant_id, cam.id, segment.segment_index, segment.rung_id)
    dims = (segment.width, segment.height, float(segment.fps), segment.start_session_sec)
    landing_in = _eng.SegmentLandingInput(
        *args, *dims, segment.duration_sec, nbytes, actual_sha, qfp, lead_id, segment.ledger_anchors
    )
    _, existing_plans = _camera_segment_plans(ws.project, cam, landing_in.take_id.strip())
    reconciled = _eng.reconcile_landed_segments(
        existing_plans, [landing_in], expected_segment_count=expected_segment_count
    )
    lands = list(reconciled.landed_by_segment.values())
    dedup = bool(reconciled.deduplicated_media_ids)
    plan = reconciled.landed_by_segment[landing_in.segment_index]
    method: SyncMethod = "ledger" if plan.sync.method == "ledger" else "timecode"
    m = plan.media
    out_src_id, out_rel, out_qfp, out_bytes = m.media_id, rel, qfp, nbytes
    vinfo_to_persist: VideoStreamInfo | None = None
    if dedup:
        existing_m = next(x for x in cam.media if x.id == m.media_id)
        out_src_id = existing_m.source_id
        if (src := ws.project.source_by_id(out_src_id)) is not None:
            out_rel = src.path
        out_qfp, out_bytes = m.quick_fp, m.durable_bytes
    else:
        fallback_vinfo = VideoStreamInfo(
            codec=codec,
            width=m.width,
            height=m.height,
            fps_num=fps_frac.numerator,
            fps_den=fps_frac.denominator,
            duration_sec=m.duration_sec,
            start_pts_sec=0.0,
        )
        vinfo = _probe_segment_video_info(resolved_file, fallback=fallback_vinfo)
        probed_fps = float(vinfo.fps_num) / float(vinfo.fps_den)
        plan = replace(
            plan,
            media=replace(
                m,
                width=vinfo.width,
                height=vinfo.height,
                fps=probed_fps,
                duration_sec=m.duration_sec if m.duration_sec > 0.0 else vinfo.duration_sec,
            ),
        )
        lands = [
            plan if entry.media.segment_index == landing_in.segment_index else entry
            for entry in lands
        ]
        vinfo_to_persist = vinfo
    cont_plan = _eng.build_take_continuity_plan(
        lands, expected_segment_count=expected_segment_count
    )
    confidence = plan.sync.confidence
    if vinfo_to_persist is not None:
        saved = _persist_landed_segment(
            ws,
            cam_id=cam.id,
            plan=plan,
            rel=rel,
            vinfo=vinfo_to_persist,
            new_camera=new_camera,
            undo_group=undo_group,
            heard=heard,
            leads=leads,
        )
        method, confidence = saved.method, saved.confidence
    head = (m.media_id, out_src_id, cam.id, m.take_id, m.segment_index, m.rung_id, out_rel)
    sync_out = (method, confidence, plan.sync.status == "synced")
    missing, cont = reconciled.missing_segment_indices, _to_continuity_result(cont_plan)
    return LandVideoSegmentResult(
        *head, actual_sha, out_qfp, out_bytes, dedup, *sync_out, missing, cont
    )


def audit_camera_segment_continuity(
    ws: ProjectWorkspace,
    *,
    camera_id: str,
    take_id: str | None = None,
    expected_segment_count: int | None = None,
    gap_epsilon_sec: float = _eng.CONTINUITY_GAP_EPSILON_SEC,
    verify_disk: bool = False,
) -> CameraContinuityAuditResult:
    """Audit continuity, gaps, and multi-rung transitions across a camera's landed segments."""
    if not isinstance(verify_disk, bool):
        raise _err("verify_disk must be a bool.")
    cam = _require_camera(ws.project, camera_id)
    tid, plans = _camera_segment_plans(ws.project, cam, take_id)
    if not plans:
        raise _err(f"Camera {cam.id!r} has no landed segments for take {tid!r}.")
    if verify_disk:
        by_id = {m.id: m for m in cam.media}
        for plan in plans:
            src = ws.project.source_by_id(by_id[plan.media.media_id].source_id)
            assert src is not None
            res = _resolve_contained_path(ws.path.parent, src.path, label="segment_path")
            if not res.is_file():
                raise _err(f"Segment {plan.media.media_id!r} absent on disk.", "missing_media")
            if not hmac.compare_digest(sha256_file(res).lower(), plan.media.sha256):
                raise _err(f"Segment {plan.media.media_id!r} SHA-256 mismatch.", "sha256_mismatch")
    cont = _eng.build_take_continuity_plan(
        plans, expected_segment_count=expected_segment_count, gap_epsilon_sec=gap_epsilon_sec
    )
    return _to_continuity_result(cont)


def segment_media_take_id(media: CameraMedia) -> str | None:
    if media.kind != "segment":
        return None
    try:
        return _decode_segment_meta(media.label, media.id).take_id
    except CodedValueError:
        return None


def find_landed_segment(
    project: EpisodeProject, *, take_id: str, segment_index: int, sha256: str
) -> str | None:
    digest = sha256.strip().lower() if isinstance(sha256, str) else ""
    for cam in project.timeline.cameras:
        for item in cam.media:
            if item.kind != "segment":
                continue
            try:
                meta = _decode_segment_meta(item.label, item.id)
            except CodedValueError:
                continue
            if meta.take_id != take_id or meta.segment_index != segment_index:
                continue
            src = project.source_by_id(item.source_id)
            stored = src.storage.sha256 if src is not None and src.storage is not None else None
            if stored is not None and hmac.compare_digest(stored.lower(), digest):
                return item.id
    return None

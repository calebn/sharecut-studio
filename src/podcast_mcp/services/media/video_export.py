"""Video export readiness, NLE hand-off, chunk planning, and social clip planning (VID-11)."""

from __future__ import annotations

import hashlib
import json
import math
import re
import shutil
from collections.abc import Callable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass, fields
from fractions import Fraction
from pathlib import Path
from typing import Any, Literal

from podcast_mcp.engines import video_encoder_tier as _vt
from podcast_mcp.engines import video_export_orchestrator as _vo
from podcast_mcp.engines import video_export_presets as _vp
from podcast_mcp.engines import video_handoff as _vh
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.export.names import is_device_name
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._video_clip_range import range_in_episode
from podcast_mcp.services.media._video_export_handoff import build_handoff_spec
from podcast_mcp.services.media._video_export_notes import black_warning, pieces_warning
from podcast_mcp.services.media._video_export_paths import (
    _episode_duration_sec,
    _framing_key,
    _invalid,
    _resolve_contained_path,
    normalize_shot_cameras,
)
from podcast_mcp.services.media._video_export_paths import (
    resolve_frame_box as resolve_frame_box,
)
from podcast_mcp.services.media._video_export_pieces import (
    CaptionWords,
    partition_export_pieces,
    shot_source_or_gap_windows,
)
from podcast_mcp.services.media._video_export_rate import camera_frame_rate, frame_rate_warning
from podcast_mcp.services.media._video_master import (
    current_master,
    has_audible_track,
    planned_master,
)
from podcast_mcp.services.media._video_piece_cache import (
    PIECE_DIR_REL,
    crashed_export_bytes,
    other_piece_disk,
    piece_bytes,
    piece_root,
)
from podcast_mcp.services.media._video_shown_camera import (
    find_camera_files,
    sync_refusal,
    unsynced_cameras,
)
from podcast_mcp.util.atomic_json import write_text_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.hashing import sha256_file
from podcast_mcp.util.progress import raise_if_cancel_requested
from podcast_mcp.util.project_state import current_cancel_check

_CLIP_ID_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_-]{0,79}\Z")
_EMPTY_SHA256 = hashlib.sha256(b"").hexdigest()

probe_video_encoder_tier = _vt.probe_video_encoder_tier
EncoderProbeInput = _vt.VideoEncoderProbe | Callable[[], _vt.VideoEncoderProbe] | None
DiskUsageFn = Callable[[Path], Any]
CachedChunkHashes = Mapping[str, str] | Sequence[str] | AbstractSet[str] | None


class _DictResult:
    def to_dict(self: Any) -> Mapping[str, Any]:
        def p(v: Any) -> Any:
            if hasattr(v, "to_dict"):
                return v.to_dict()
            return [p(x) for x in v] if isinstance(v, tuple) else v

        return {f.name: p(getattr(self, f.name)) for f in fields(self)}


@dataclass(frozen=True)
class VideoExportReadinessResult(_DictResult):
    preset_id: _vp.PresetId
    status: _vo.DeliverReadinessStatus
    blockers: tuple[str, ...]
    warnings: tuple[str, ...]
    master_audio_present: bool
    unsynced_cameras: int
    missing_media_count: int
    estimated_output_bytes: int
    required_disk_bytes: int
    available_disk_bytes: int
    encoder_tier: _vt.EncoderTier
    encoder_name: str | None
    duration_sec: float
    fps: _vp.FrameRate
    camera_fps: _vp.FrameRate | None
    #: Those of *blockers* that a clip may not have: its own camera files, syncs and text count.
    episode_blockers: tuple[str, ...] = ()


@dataclass(frozen=True)
class VideoHandoffExportResult(_DictResult):
    format: _vh.HandoffFormat
    output_path: str
    output_relpath: str
    handoff_digest: str
    bytes_written: int
    video_clip_count: int
    audio_clip_count: int
    marker_count: int
    duration_sec: float


@dataclass(frozen=True)
class ProjectChunkExportPlanResult(_DictResult):
    preset_id: _vp.PresetId
    width: int
    height: int
    fps: _vp.FrameRate
    duration_sec: float
    encoder_ladder: tuple[_vo.EncoderCandidate, ...]
    active_encoder: _vo.EncoderCandidate
    chunks: tuple[_vo.ExportChunkSpec, ...]
    render_plan: _vo.IncrementalRenderPlan
    total_chunks: int
    cached_chunks: int
    chunks_to_render: int


@dataclass(frozen=True)
class SocialVideoClipPlanResult(_DictResult):
    clip_id: str
    preset_id: _vp.PresetId
    start_sec: float
    end_sec: float
    duration_sec: float
    video_relpath: str
    sidecar_relpath: str
    plan: _vo.SocialClipExportPlan


def _require_video(ws: ProjectWorkspace) -> EpisodeProject:
    if not ws.project.timeline.cameras:
        raise CodedValueError("This project has no video.", code="no_video")
    return ws.project


def _resolve_preset(preset_id: str) -> _vp.VideoExportPreset:
    if not isinstance(preset_id, str):
        raise _invalid(f"unknown video export preset {preset_id!r}", "unknown_export_preset")
    return _vp.get_export_preset(preset_id)


def _resolve_probe(probe: EncoderProbeInput) -> _vt.VideoEncoderProbe:
    if probe is None:
        return probe_video_encoder_tier()
    if isinstance(probe, _vt.VideoEncoderProbe):
        return probe
    if callable(probe) and isinstance((res := probe()), _vt.VideoEncoderProbe):
        return res
    raise _invalid("probe must be a VideoEncoderProbe, callable returning one, or None.")


def text_blocker(
    project: EpisodeProject,
    probe: _vt.VideoEncoderProbe,
    *,
    captions: str | None,
    span: tuple[float, float],
) -> str | None:
    """Why this computer can't render *span* of the show, for the text in it, or ``None``.

    *captions* names the switch to turn off when captions go into the video.
    """
    if probe.draws_text:
        return None
    titled = any(
        ov.kind == "lower_third" and ov.start < span[1] and ov.end > span[0]
        for ov in project.timeline.program.overlays
    )
    fixes = [f"turn off {captions}"] if captions is not None else []
    fixes += ["remove the lower thirds in Video overlays"] if titled else []
    if not fixes:
        return None
    return (
        "The FFmpeg that ShareCut uses on this computer can't write text into a video. "
        f"To export, {' and '.join(fixes)}."
    )


def check_video_export_readiness(
    ws: ProjectWorkspace,
    *,
    preset_id: _vp.PresetId | str = "youtube_1080p",
    probe: EncoderProbeInput = None,
    disk_usage: DiskUsageFn = shutil.disk_usage,
    master_audio_path: Path | str | None = None,
) -> VideoExportReadinessResult:
    """Evaluate audio, camera sync, media files, encoder tier, and disk headroom for export."""
    project, preset, p = _require_video(ws), _resolve_preset(preset_id), _resolve_probe(probe)
    ws_root = ws.path.parent
    has_a = (
        has_audible_track(ws)
        if master_audio_path is None
        else (planned_master(ws, master_audio_path) is not None)
    )
    dur = _episode_duration_sec(project)
    unsynced = unsynced_cameras(project)
    files = find_camera_files(project, ws_root, 0.0, dur)
    picture = math.ceil(dur * preset.video_bitrate_kbps * 1000 / 8) if dur > 0.0 else 0
    sound = math.ceil(dur * preset.audio_bitrate_kbps * 1000 / 8) if dur > 0.0 else 0
    # The picture is written twice: as pieces, which stay for the next export, and in the file.
    # How many of them this edit can use again isn't known here, so they only ever warn.
    pieces = max(0, picture - piece_bytes(piece_root(ws_root) / PIECE_DIR_REL))
    other_disk = other_piece_disk(ws_root)
    r = _vo.evaluate_video_deliver_readiness(
        master_audio_present=has_a,
        encoder_probe=p,
        available_disk_bytes=int(disk_usage(ws_root).free) + crashed_export_bytes(ws_root),
        estimated_output_bytes=picture + sound,
        estimated_cache_bytes=pieces if other_disk is None else 0,
    )
    av = _vp.resolve_preset_availability(preset, p)
    bl, st = r.blockers, r.status
    if not av.available and av.unavailable_reason and p.tier != "none":
        bl, st = (*bl, av.unavailable_reason), "blocked"
    captions = "captions in Reframe" if project.timeline.program.captions.enabled else None
    text = (
        text_blocker(project, p, captions=captions, span=(0.0, dur)) if p.tier != "none" else None
    )
    of_episode = tuple(filter(None, (files.refusal, sync_refusal(project, unsynced), text)))
    if of_episode:
        bl, st = (*bl, *of_episode), "blocked"
    warnings, fps, camera_fps = (
        r.warnings,
        _program_fps(project, preset),
        camera_frame_rate(project),
    )
    # An unsynced camera has no picture either, and the refusal above already names it.
    black = None if unsynced else black_warning(project, 0.0, dur)
    room = None
    if other_disk is not None:
        # A mix can't be linked onto another disk, so the render copies it there.
        mix = None if master_audio_path else planned_master(ws, None)
        needed = pieces + (mix.stat().st_size if mix else 0)
        room = pieces_warning(needed, int(disk_usage(other_disk).free))
    if told := tuple(filter(None, (room, black, frame_rate_warning(camera_fps, fps)))):
        warnings, st = (*warnings, *told), "warning" if st == "ready" else st
    missing = len(files.missing) or int(not files.found)
    args = (preset.id, st, bl, warnings, has_a, len(unsynced), missing, r.estimated_output_bytes)
    tail = (
        r.required_disk_bytes,
        r.available_disk_bytes,
        r.encoder_tier,
        p.encoder,
        dur,
        fps,
        camera_fps,
        of_episode,
    )
    return VideoExportReadinessResult(*args, *tail)


def export_video_handoff(
    ws: ProjectWorkspace,
    *,
    fmt: _vh.HandoffFormat | str = "otio",
    output_path: Path | str | None = None,
    master_audio_path: Path | str | None = None,
) -> VideoHandoffExportResult:
    """Export an OTIO (.otio) or FCPXML v1.11 (.fcpxml) hand-off atomically under ``export/``."""
    _require_video(ws)
    if not isinstance(fmt, str) or fmt not in ("otio", "fcpxml"):
        raise _invalid(f"Unsupported hand-off format: {fmt!r}")
    hfmt: _vh.HandoffFormat = "otio" if fmt == "otio" else "fcpxml"
    ws_root = ws.path.parent
    target: Path | str = f"handoff.{hfmt}" if output_path is None else output_path
    out = _resolve_contained_path(ws_root, target, sub_rel=Path("export"), label="output_path")
    mfile = current_master(ws, master_audio_path)
    spec = build_handoff_spec(_require_video(ws), ws_root, mfile)
    payload = _vh.render_otio(spec) if hfmt == "otio" else _vh.render_fcpxml(spec)
    raw = payload.encode("utf-8")
    write_text_atomic(out, payload)
    rel = out.relative_to(ws_root.expanduser().resolve()).as_posix()
    dig = hashlib.sha256(raw).hexdigest()
    counts = (len(raw), len(spec.video_clips), len(spec.audio_clips), len(spec.markers))
    return VideoHandoffExportResult(hfmt, str(out), rel, dig, *counts, spec.duration_sec)


def _program_fps(project: EpisodeProject, preset: _vp.VideoExportPreset) -> _vp.FrameRate:
    """The show's rate for *preset*. The show keeps none for 4:5, which takes 9:16's."""
    aspect = "9:16" if preset.aspect == "4:5" else preset.aspect
    for out in project.timeline.program.outputs:
        if out.preset == preset.id or out.aspect == aspect:
            return _vp.FrameRate(out.fps_num, out.fps_den)
    return _vp.FrameRate(preset.default_fps, 1)


def _caption_words(project: EpisodeProject, timeline: SessionTimeline) -> CaptionWords | None:
    captions = project.timeline.program.captions
    return CaptionWords(timeline, project) if captions.enabled else None


def _build_window_chunk(
    project: EpisodeProject,
    bounds: tuple[int, float, float, int],
    preset: _vp.VideoExportPreset,
    fps: _vp.FrameRate,
    *,
    timeline: SessionTimeline,
    caption_words: CaptionWords | None,
) -> _vo.ExportChunkSpec:
    idx, s0, s1, nframes = bounds
    tl = timeline
    cams, first = {c.id: c for c in project.timeline.cameras}, project.timeline.cameras[0]
    spans: list[_vo.ChunkShotSpan] = []
    for sh in sorted(project.timeline.program.shots, key=lambda s: (s.start, s.end, s.id)):
        if sh.end <= s0 + 1e-9 or sh.start >= s1 - 1e-9:
            continue
        cam = cams.get(sh.cam)
        if cam is None:
            raise _invalid(f"Shot {sh.id!r} references unknown camera {sh.cam!r}.")
        sid = cam.media[0].source_id if cam.media else cam.id
        fk = _framing_key(sh.framing, preset.aspect, cam)
        ordered = normalize_shot_cameras(cam.id, sh.also)
        if len(ordered) > 1:
            lay = "split:" + ",".join(ordered[1:])
            co_parts = []
            for cid in ordered[1:]:
                co_cam = cams.get(cid)
                co_fk = "slate" if co_cam is None else _framing_key(None, preset.aspect, co_cam)
                co_parts.append(f"{cid}={co_fk}")
            crop_key = f"{fk};" + ";".join(co_parts)
        else:
            lay = "single"
            crop_key = fk
        tl_a, tl_b = max(s0, sh.start), min(s1, sh.end)
        for src_a, src_b, is_gap in shot_source_or_gap_windows(project, tl, cam.id, tl_a, tl_b, s0):
            eff_crop = f"{crop_key}|gap" if is_gap else crop_key
            spans.append(_vo.ChunkShotSpan(sid, src_a, src_b, cam.id, lay, eff_crop))
    if not spans:
        sid = first.media[0].source_id if first.media else first.id
        fk = _framing_key(None, preset.aspect, first)
        for src_a, src_b, is_gap in shot_source_or_gap_windows(project, tl, first.id, s0, s1, s0):
            eff_crop = f"{fk}|gap" if is_gap else fk
            spans.append(_vo.ChunkShotSpan(sid, src_a, src_b, first.id, "single", eff_crop))
    ovs = []
    colors, font = project.timeline.program.colors, project.timeline.program.font
    for ov in sorted(project.timeline.program.overlays, key=lambda o: (o.z, o.start, o.id)):
        if ov.end <= s0 + 1e-9 or ov.start >= s1 - 1e-9:
            continue
        fk = _framing_key(ov.framing, preset.aspect)
        look = (ov.id, ov.kind, ov.ref, ov.z, fk, ov.source_start, ov.name, ov.subtitle, ov.align)
        own = (colors.text, colors.box, font) if ov.kind == "lower_third" else ()
        od = hashlib.sha256("\0".join(map(str, (*look, *own))).encode()).hexdigest()
        ovs.append(
            _vo.ChunkOverlaySpec(
                ov.id, ov.kind, max(0.0, ov.start - s0), min(s1 - s0, ov.end - s0), od
            )
        )
    cap, cdig = project.timeline.program.captions, ""
    # A piece without words looks the same with captions on, so its key stays the same too.
    if caption_words is not None and (words := caption_words.in_piece(s0, s1)):
        pl = {
            "style_id": cap.style_id,
            "max_lines": cap.max_lines,
            # Only this look draws the box, and an episode marks no word.
            "colors": (colors.text, colors.box) if cap.style_id == "clean" else colors.text,
            "font": font,
            "words": words,
        }
        raw_cap = json.dumps(pl, sort_keys=True, separators=(",", ":")).encode()
        cdig = hashlib.sha256(raw_cap).hexdigest()
    tail = (cdig, preset.id, preset.width, preset.height, fps)
    return _vo.ExportChunkSpec(idx, s0, s1, nframes, tuple(spans), tuple(ovs), *tail)


def _normalize_cached_hashes(cached: CachedChunkHashes) -> Mapping[str, str]:
    if cached is None:
        return {}
    if isinstance(cached, Mapping):
        return cached
    if isinstance(cached, str | bytes | bytearray) or not isinstance(
        cached, Sequence | AbstractSet
    ):
        raise _invalid("cached_chunk_hashes must be a mapping, sequence, set, or None.")
    out: dict[str, str] = {}
    for entry in cached:
        if not isinstance(entry, str):
            raise _invalid("cached_chunk_hashes entries must be SHA-256 hex strings.")
        out[entry] = f"{PIECE_DIR_REL}/{entry}.mp4"
    return out


def _resolve_encoder_ladder(
    probe: _vt.VideoEncoderProbe,
    preset: _vp.VideoExportPreset,
    *,
    allow_hevc_hardware: bool = False,
) -> tuple[_vo.EncoderCandidate, ...]:
    if not isinstance(allow_hevc_hardware, bool):
        raise _invalid("allow_hevc_hardware must be a bool.")
    hevc = (
        allow_hevc_hardware
        and probe.tier == "hw"
        and probe.encoder is not None
        and probe.encoder.startswith("h264_")
    )
    ladder = _vo.build_legal_encoder_ladder(
        probe,
        preferred_codec="hevc" if hevc else preset.codec,
        allow_hevc_hardware=allow_hevc_hardware,
        hevc_legal_cleared=allow_hevc_hardware,
        width=preset.width,
        height=preset.height,
    )
    if not ladder:
        raise _invalid(
            "No compatible legal video encoder is available for this preset.", "no_encoder"
        )
    return ladder


def plan_project_video_export(
    ws: ProjectWorkspace,
    *,
    preset_id: _vp.PresetId | str = "youtube_1080p",
    probe: EncoderProbeInput = None,
    cached_chunk_hashes: CachedChunkHashes = None,
    allow_hevc_hardware: bool = False,
) -> ProjectChunkExportPlanResult:
    """Build 60 s IDR-aligned export chunks, resolve legal encoders, and plan incremental renders."""
    project, preset = _require_video(ws), _resolve_preset(preset_id)
    p = _resolve_probe(probe)
    ladder = _resolve_encoder_ladder(p, preset, allow_hevc_hardware=allow_hevc_hardware)
    dur = _episode_duration_sec(project)
    if dur <= 0.0:
        raise _invalid("Episode duration must be positive for video export.")
    fps = _program_fps(project, preset)
    cancel = current_cancel_check()
    tl = SessionTimeline(project, frozen=True)
    piece_bounds = partition_export_pieces(
        project, dur, fps, chunk_duration_sec=_vp.DEFAULT_CHUNK_DURATION_SEC
    )
    words = _caption_words(project, tl)
    chunks: list[_vo.ExportChunkSpec] = []
    for bounds in piece_bounds:
        raise_if_cancel_requested(cancel, "Video render cancelled")
        chunks.append(
            _build_window_chunk(project, bounds, preset, fps, timeline=tl, caption_words=words)
        )
    cmap = _normalize_cached_hashes(cached_chunk_hashes)
    plan = _vo.plan_incremental_chunk_render(chunks, ladder[0], cached_artifacts=cmap)
    head = (preset.id, preset.width, preset.height, fps, dur, ladder, ladder[0])
    counts = (len(plan.entries), len(plan.cache_hits), len(plan.chunks_to_render))
    return ProjectChunkExportPlanResult(*head, tuple(chunks), plan, *counts)


def plan_project_social_clip(
    ws: ProjectWorkspace,
    *,
    clip_id: str,
    start_sec: float,
    end_sec: float,
    preset_id: _vp.PresetId | str = "social_vertical",
    probe: EncoderProbeInput = None,
    allow_hevc_hardware: bool = False,
    master_audio_path: Path | str | None = None,
    name_master: bool = True,
) -> SocialVideoClipPlanResult:
    """Plan a social video clip export.

    Without ``name_master`` the sidecar has no digest of the mix, whose gigabytes take long to read.
    """
    project, preset = _require_video(ws), _resolve_preset(preset_id)
    if not isinstance(clip_id, str) or not _CLIP_ID_RE.fullmatch(clip_id):
        raise _invalid(f"Invalid social clip_id: {clip_id!r}")
    if is_device_name(clip_id):
        raise _invalid(
            f'Windows can\'t use "{clip_id}" as a file name. Choose another name for the clip.'
        )
    nums = (start_sec, end_sec)
    if any(isinstance(v, bool) or not isinstance(v, int | float) for v in nums):
        raise _invalid("Clip start_sec and end_sec must be finite numbers.")
    s0, s1 = range_in_episode(float(start_sec), float(end_sec), _episode_duration_sec(project))
    p = _resolve_probe(probe)
    enc = _resolve_encoder_ladder(p, preset, allow_hevc_hardware=allow_hevc_hardware)[0]
    fps, cdur = _program_fps(project, preset), s1 - s0
    nf = max(1, round(Fraction(str(cdur)) * fps.fraction))
    tl = SessionTimeline(project, frozen=True)
    chunk = _build_window_chunk(
        project,
        (0, s0, s1, nf),
        preset,
        fps,
        timeline=tl,
        caption_words=_caption_words(project, tl),
    )
    mfile = planned_master(ws, master_audio_path) if name_master else None
    cfmt: Literal["none", "burned_in"] = (
        "burned_in" if project.timeline.program.captions.enabled else "none"
    )
    plan = _vo.plan_social_clip_export(
        clip_id=clip_id,
        preset_id=preset.id,
        duration_sec=cdur,
        master_audio_sha256=sha256_file(mfile) if mfile is not None else _EMPTY_SHA256,
        subplan_hash=_vo.compute_chunk_subplan_hash(chunk, enc),
        encoder=enc,
        captions_format=cfmt,
    )
    head = (clip_id, preset.id, s0, s1, cdur, plan.video_relpath, plan.sidecar_relpath)
    return SocialVideoClipPlanResult(*head, plan)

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
from urllib.parse import unquote, urlsplit

from podcast_mcp.engines import video_encoder_tier as _vt
from podcast_mcp.engines import video_export_orchestrator as _vo
from podcast_mcp.engines import video_export_presets as _vp
from podcast_mcp.engines import video_handoff as _vh
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.video import Aspect, Camera, FrameBox, Shot
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.util.atomic_json import write_json_atomic, write_text_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.hashing import sha256_file
from podcast_mcp.util.workspace_paths import resolve_within

_DEFAULT_MASTER_AUDIO_REL = "export/mastered.wav"
_DEFAULT_CACHE_DIR_REL = "cache/video_chunks"
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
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
    sidecar_written: bool
    sidecar_path: str | None
    plan: _vo.SocialClipExportPlan


def _invalid(msg: str, code: str = "invalid_arguments") -> CodedValueError:
    return CodedValueError(msg, code=code)


def _require_video(ws: ProjectWorkspace) -> EpisodeProject:
    if not ws.project.timeline.cameras:
        raise CodedValueError("This project has no video.", code="no_video")
    return ws.project


def _resolve_preset(preset_id: str) -> _vp.VideoExportPreset:
    if not isinstance(preset_id, str):
        raise _invalid(f"unknown video export preset {preset_id!r}", "unknown_export_preset")
    return _vp.get_export_preset(preset_id)


def _unwrap_file_uri(raw: str, label: str) -> str:
    if _CTRL_RE.search(raw) or not (cleaned := raw.strip()):
        raise _invalid(f"{label} must be a non-empty path without control chars.", "invalid_path")
    parsed = urlsplit(cleaned)
    if parsed.scheme and len(parsed.scheme) > 1:
        if parsed.scheme.lower() != "file":
            raise _invalid(f"{label} uses an unsupported URI scheme.", "invalid_path")
        bad = (
            not cleaned.lower().startswith("file://")
            or parsed.netloc not in ("", "localhost")
            or not parsed.path.startswith("/")
            or bool(parsed.query)
            or bool(parsed.fragment)
        )
        if bad:
            raise _invalid(f"{label} rejects opaque or relative file: URI.", "invalid_path")
        return unquote(parsed.path)
    return cleaned


def _no_symlinks(base: Path, parts: tuple[str, ...], label: str) -> None:
    cur = base
    for part in parts:
        cur = cur / part
        if cur.is_symlink():
            raise _invalid(f"{label} must not traverse a symbolic link.", "invalid_path")


def _resolve_contained_path(
    ws_root: Path, candidate: Path | str, *, sub_rel: Path | None = None, label: str = "path"
) -> Path:
    if not isinstance(candidate, str | Path):
        raise _invalid(f"{label} must be a path.", "invalid_path")
    raw_path = Path(_unwrap_file_uri(str(candidate), label)).expanduser()
    if ".." in raw_path.parts:
        raise _invalid(f"{label} must not contain '..' segments.", "invalid_path")
    ws_res, ws_raw = ws_root.expanduser().resolve(), ws_root.expanduser()
    if sub_rel is not None:
        _no_symlinks(ws_res, sub_rel.parts, label)
        allowed, raw_allowed = ws_res / sub_rel, ws_raw / sub_rel
    else:
        allowed, raw_allowed = ws_res, ws_raw
    try:
        resolved = resolve_within(allowed, str(raw_path))
    except ValueError as exc:
        raise _invalid(f"{label} escapes its allowed folder.", "invalid_path") from exc
    if resolved == allowed or resolved.is_dir():
        raise _invalid(f"{label} must point to a file inside its allowed folder.", "invalid_path")
    if not raw_path.is_absolute():
        _no_symlinks(allowed, raw_path.parts, label)
    else:
        for base in (allowed, raw_allowed):
            try:
                rel = raw_path.relative_to(base)
            except ValueError:
                continue
            _no_symlinks(allowed, rel.parts, label)
            break
        else:
            raise _invalid(f"{label} must not traverse a symbolic link.", "invalid_path")
    return resolved


def _resolve_probe(probe: EncoderProbeInput) -> _vt.VideoEncoderProbe:
    if probe is None:
        return probe_video_encoder_tier()
    if isinstance(probe, _vt.VideoEncoderProbe):
        return probe
    if callable(probe) and isinstance((res := probe()), _vt.VideoEncoderProbe):
        return res
    raise _invalid("probe must be a VideoEncoderProbe, callable returning one, or None.")


def _episode_duration_sec(project: EpisodeProject) -> float:
    declared = project.timeline.duration_sec
    if declared is not None and math.isfinite(declared) and declared > 0.0:
        return float(declared)
    if project.timeline.program.shots:
        return float(max(s.end for s in project.timeline.program.shots))
    if project.timeline.clips:
        return float(max(c.timeline_end for c in project.timeline.clips))
    durs = [
        float(d)
        for cam in project.timeline.cameras
        for m in cam.media
        if (s := project.source_by_id(m.source_id)) is not None
        and (d := s.duration_sec or (s.video.duration_sec if s.video else None)) is not None
        and d > 0.0
    ]
    return max(durs) if durs else 0.0


def _count_camera_issues(project: EpisodeProject, ws_root: Path) -> tuple[int, int]:
    shots = project.timeline.program.shots
    active_ids = {s.cam for s in shots} | {c for s in shots for c in s.also}
    active = tuple(c for c in project.timeline.cameras if not shots or c.id in active_ids)
    unsynced, missing, seen = 0, 0, set[str]()
    for cam in active:
        ok = bool(cam.media) and all(any(r.usable for r in m.sync) for m in cam.media)
        unsynced += int(not ok)
        for m in cam.media:
            if m.source_id in seen:
                continue
            seen.add(m.source_id)
            src = project.source_by_id(m.source_id)
            if src is None:
                missing += 1
                continue
            try:
                p = _resolve_contained_path(ws_root, src.path, label=f"camera {cam.id}")
            except CodedValueError:
                missing += 1
                continue
            missing += int(not p.is_file())
    return unsynced, missing


def _master_audio_file(
    project: EpisodeProject, ws_root: Path, master: Path | str | None, *, strict: bool = False
) -> Path | None:
    if master is not None or (strict and project.render.artifacts.mastered):
        raw: Path | str = (
            master if master is not None else (project.render.artifacts.mastered or "")
        )
        p = _resolve_contained_path(ws_root, raw, label="master_audio_path")
        if p.is_file():
            return p
        if strict:
            raise _invalid("Master audio file is absent on disk.", "missing_media")
        return None
    try:
        raw_rel = project.render.artifacts.mastered or _DEFAULT_MASTER_AUDIO_REL
        p = _resolve_contained_path(ws_root, raw_rel, label="master_audio_path")
    except CodedValueError:
        return None
    return p if p.is_file() else None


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
    has_a = _master_audio_file(project, ws_root, master_audio_path) is not None
    unsynced, missing = _count_camera_issues(project, ws_root)
    dur = _episode_duration_sec(project)
    kbps = preset.video_bitrate_kbps + preset.audio_bitrate_kbps
    est = math.ceil(dur * kbps * 1000 / 8) if dur > 0.0 else 0
    r = _vo.evaluate_video_deliver_readiness(
        master_audio_present=has_a,
        encoder_probe=p,
        unsynced_cameras=unsynced,
        missing_media_count=missing,
        available_disk_bytes=int(disk_usage(ws_root).free),
        estimated_output_bytes=est,
    )
    av = _vp.resolve_preset_availability(preset, p)
    bl, st = r.blockers, r.status
    if not av.available and av.unavailable_reason and p.tier != "none":
        bl, st = (*bl, av.unavailable_reason), "blocked"
    args = (preset.id, st, bl, r.warnings, has_a, unsynced, missing, r.estimated_output_bytes)
    tail = (r.required_disk_bytes, r.available_disk_bytes, r.encoder_tier, p.encoder, dur)
    return VideoExportReadinessResult(*args, *tail)


def _camera_asset(
    project: EpisodeProject, ws_root: Path, cam: Camera, defaults: tuple[Fraction, int, int, float]
) -> _vh.HandoffMediaAsset:
    if not cam.media:
        raise _invalid(f"Camera {cam.id!r} has no media for hand-off export.")
    src = project.source_by_id(cam.media[0].source_id)
    if src is None:
        raise _invalid(f"Camera {cam.id!r} media source {cam.media[0].source_id!r} is absent.")
    res = _resolve_contained_path(ws_root, src.path, label=f"camera {cam.id}")
    if not res.is_file():
        raise _invalid(f"Camera {cam.id!r} media file is absent on disk.", "missing_media")
    rate, w, h, dur = defaults
    if src.video is not None:
        v = src.video
        rate, w, h = Fraction(v.fps_num, v.fps_den), v.width, v.height
    adur = float(src.duration_sec or (src.video.duration_sec if src.video else dur))
    has_a = bool(src.channels and src.sample_rate)
    ch, sr = (src.channels or 0, src.sample_rate or 0) if has_a else (0, 0)
    fp = src.storage.quick_fp if src.storage else None
    head = (src.id, src.label or res.name, res.as_uri(), adur, rate, w, h)
    return _vh.HandoffMediaAsset(*head, True, has_a, ch, sr, 0.0, fp)


def _handoff_video_parts(
    project: EpisodeProject, ws_root: Path, defaults: tuple[Fraction, int, int, float]
) -> tuple[dict[str, _vh.HandoffMediaAsset], list[_vh.HandoffClip]]:
    cams = {c.id: c for c in project.timeline.cameras}
    shots = sorted(project.timeline.program.shots, key=lambda s: (s.start, s.end, s.id)) or [
        Shot(id="fallback_shot_1", start=0.0, end=defaults[3], cam=project.timeline.cameras[0].id)
    ]
    assets: dict[str, _vh.HandoffMediaAsset] = {}
    clips: list[_vh.HandoffClip] = []
    for s in shots:
        cam = cams.get(s.cam)
        if cam is None:
            raise _invalid(f"Shot {s.id!r} references unknown camera {s.cam!r}.")
        a = _camera_asset(project, ws_root, cam, defaults)
        assets.setdefault(a.asset_id, a)
        dur = s.end - s.start
        off = cam.media[0].sync[0].offset_sec if cam.media[0].sync else 0.0
        sh = s.start + off
        src_s = sh if off != 0.0 and 0.0 <= sh <= a.duration_sec - dur else s.start
        trk = project.track_by_id(cam.follows_track_id)
        head = (s.id, cam.label or cam.id, a.asset_id, s.start, dur, src_s)
        lay, spk = ("split" if s.also else "single"), (trk.speaker if trk else None)
        clips.append(_vh.HandoffClip(*head, "video", cam.id, lay, spk))
    return assets, clips


def _build_handoff_spec(
    project: EpisodeProject, ws_root: Path, master: Path | str | None
) -> _vh.HandoffTimelineSpec:
    dur = _episode_duration_sec(project)
    if dur <= 0.0:
        raise _invalid("Episode duration must be positive for hand-off export.")
    fv = next(
        (
            s.video
            for c in project.timeline.cameras
            for m in c.media
            if (s := project.source_by_id(m.source_id)) and s.video
        ),
        None,
    )
    rate = Fraction(fv.fps_num, fv.fps_den) if fv else Fraction(30, 1)
    w, h = (fv.width, fv.height) if fv else (1920, 1080)
    amap, vclips = _handoff_video_parts(project, ws_root, (rate, w, h, dur))
    assets, aclips = list(amap.values()), list[_vh.HandoffClip]()
    mfile = _master_audio_file(project, ws_root, master, strict=True)
    if mfile is not None:
        aid = "master_audio" if "master_audio" not in amap else "__master_audio__"
        ah = (aid, mfile.name, mfile.as_uri(), dur, rate, 0, 0, False, True, 2, 48000)
        assets.append(_vh.HandoffMediaAsset(*ah))
        aclips.append(_vh.HandoffClip("master_audio_clip", mfile.name, aid, 0.0, dur, 0.0, "audio"))
    markers = tuple(
        _vh.HandoffMarker(name=ch.title.strip() or "Chapter", timeline_start_sec=ch.time)
        for ch in project.editorial.chapters
        if 0.0 <= ch.time <= dur
    )
    title = project.meta.name.strip() or "Episode"
    tracks = (tuple(assets), tuple(vclips), tuple(aclips), markers)
    return _vh.HandoffTimelineSpec(title, rate, w, h, dur, *tracks)


def export_video_handoff(
    ws: ProjectWorkspace,
    *,
    fmt: _vh.HandoffFormat | str = "otio",
    output_path: Path | str | None = None,
    master_audio_path: Path | str | None = None,
) -> VideoHandoffExportResult:
    """Export an OTIO (.otio) or FCPXML v1.11 (.fcpxml) hand-off atomically under ``export/``."""
    project = _require_video(ws)
    if not isinstance(fmt, str) or fmt not in ("otio", "fcpxml"):
        raise _invalid(f"Unsupported hand-off format: {fmt!r}")
    hfmt: _vh.HandoffFormat = "otio" if fmt == "otio" else "fcpxml"
    ws_root = ws.path.parent
    target: Path | str = f"handoff.{hfmt}" if output_path is None else output_path
    out = _resolve_contained_path(ws_root, target, sub_rel=Path("export"), label="output_path")
    spec = _build_handoff_spec(project, ws_root, master_audio_path)
    payload = _vh.render_otio(spec) if hfmt == "otio" else _vh.render_fcpxml(spec)
    raw = payload.encode("utf-8")
    write_text_atomic(out, payload)
    rel = out.relative_to(ws_root.expanduser().resolve()).as_posix()
    dig = hashlib.sha256(raw).hexdigest()
    counts = (len(raw), len(spec.video_clips), len(spec.audio_clips), len(spec.markers))
    return VideoHandoffExportResult(hfmt, str(out), rel, dig, *counts, spec.duration_sec)


def resolve_frame_box(
    framing: Mapping[Aspect, FrameBox] | None,
    aspect: str,
    fallback: FrameBox | None = None,
) -> FrameBox | None:
    """Resolve active ``FrameBox`` for *aspect* (mapping portrait ``4:5`` to ``9:16``/``1:1``)."""
    if framing:
        targets = (aspect, "9:16", "1:1") if aspect == "4:5" else (aspect,)
        for target in targets:
            box = next((b for k, b in framing.items() if k == target), None)
            if box is not None:
                return box
    return fallback


def _framing_key(
    framing: Mapping[Aspect, FrameBox] | None, aspect: str, fb: FrameBox | None = None
) -> str:
    c = resolve_frame_box(framing, aspect, fb)
    return "" if c is None else f"{c.aspect}:{c.cx:.4f}:{c.cy:.4f}:{c.zoom:.4f}"


def _program_fps(project: EpisodeProject, preset: _vp.VideoExportPreset) -> _vp.FrameRate:
    for out in project.timeline.program.outputs:
        if out.preset == preset.id or out.aspect == preset.aspect:
            return _vp.FrameRate(out.fps_num, out.fps_den)
    return _vp.FrameRate(preset.default_fps, 1)


def normalize_shot_cameras(
    cam_id: str, also: Sequence[str], *, max_cameras: int = 4
) -> tuple[str, ...]:
    """Return ordered unique non-blank camera IDs for a shot, capped at ``max_cameras``."""
    ordered: list[str] = [cam_id]
    for cid in also:
        if isinstance(cid, str) and (clean := cid.strip()) and clean not in ordered:
            ordered.append(clean)
            if len(ordered) == max_cameras:
                break
    return tuple(ordered)


def _build_window_chunk(
    project: EpisodeProject,
    bounds: tuple[int, float, float, int],
    preset: _vp.VideoExportPreset,
    fps: _vp.FrameRate,
) -> _vo.ExportChunkSpec:
    idx, s0, s1, nframes = bounds
    cams, first = {c.id: c for c in project.timeline.cameras}, project.timeline.cameras[0]
    spans: list[_vo.ChunkShotSpan] = []
    for sh in sorted(project.timeline.program.shots, key=lambda s: (s.start, s.end, s.id)):
        if sh.end <= s0 + 1e-9 or sh.start >= s1 - 1e-9:
            continue
        cam = cams.get(sh.cam)
        if cam is None:
            raise _invalid(f"Shot {sh.id!r} references unknown camera {sh.cam!r}.")
        sid = cam.media[0].source_id if cam.media else cam.id
        fk = _framing_key(sh.framing, preset.aspect, cam.framing_default)
        ordered = normalize_shot_cameras(cam.id, sh.also)
        if len(ordered) > 1:
            lay = "split:" + ",".join(ordered[1:])
            co_parts = []
            for cid in ordered[1:]:
                co_cam = cams.get(cid)
                co_fk = (
                    "slate"
                    if co_cam is None
                    else _framing_key(None, preset.aspect, co_cam.framing_default)
                )
                co_parts.append(f"{cid}={co_fk}")
            crop_key = f"{fk};" + ";".join(co_parts)
        else:
            lay = "single"
            crop_key = fk
        spans.append(
            _vo.ChunkShotSpan(sid, max(s0, sh.start), min(s1, sh.end), cam.id, lay, crop_key)
        )
    if not spans:
        sid = first.media[0].source_id if first.media else first.id
        fk = _framing_key(None, preset.aspect, first.framing_default)
        spans.append(_vo.ChunkShotSpan(sid, s0, s1, first.id, "single", fk))
    ovs = []
    for ov in sorted(project.timeline.program.overlays, key=lambda o: (o.z, o.start, o.id)):
        if ov.end <= s0 + 1e-9 or ov.start >= s1 - 1e-9:
            continue
        fk = _framing_key(ov.framing, preset.aspect)
        od = hashlib.sha256(f"{ov.id}\0{ov.kind}\0{ov.ref}\0{ov.z}\0{fk}".encode()).hexdigest()
        ovs.append(
            _vo.ChunkOverlaySpec(
                ov.id, ov.kind, max(0.0, ov.start - s0), min(s1 - s0, ov.end - s0), od
            )
        )
    cap, cdig = project.timeline.program.captions, ""
    if cap.enabled:
        words = sorted(
            (t.track_id, w.start, w.end, w.text)
            for t in project.transcript_data.per_track
            for w in t.words
            if not w.suppressed and not w.ignored and w.end > s0 and w.start < s1
        )
        pl = {"style_id": cap.style_id, "max_lines": cap.max_lines, "words": words}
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
        out[entry] = f"{_DEFAULT_CACHE_DIR_REL}/{entry}.mp4"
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
    part = _vp.plan_export_chunks(dur, fps, chunk_duration_sec=_vp.DEFAULT_CHUNK_DURATION_SEC)
    chunks = tuple(
        _build_window_chunk(project, (c.index, c.start_sec, c.end_sec, c.frame_count), preset, fps)
        for c in part.chunks
    )
    cmap = _normalize_cached_hashes(cached_chunk_hashes)
    plan = _vo.plan_incremental_chunk_render(chunks, ladder[0], cached_artifacts=cmap)
    head = (preset.id, preset.width, preset.height, fps, dur, ladder, ladder[0])
    counts = (len(plan.entries), len(plan.cache_hits), len(plan.chunks_to_render))
    return ProjectChunkExportPlanResult(*head, chunks, plan, *counts)


def plan_project_social_clip(
    ws: ProjectWorkspace,
    *,
    clip_id: str,
    start_sec: float,
    end_sec: float,
    preset_id: _vp.PresetId | str = "social_vertical",
    write_sidecar: bool = False,
    probe: EncoderProbeInput = None,
    allow_hevc_hardware: bool = False,
    master_audio_path: Path | str | None = None,
) -> SocialVideoClipPlanResult:
    """Plan a social video clip export and optionally publish its JSON sidecar atomically."""
    project, preset = _require_video(ws), _resolve_preset(preset_id)
    if not isinstance(clip_id, str) or not _CLIP_ID_RE.fullmatch(clip_id):
        raise _invalid(f"Invalid social clip_id: {clip_id!r}")
    if not isinstance(write_sidecar, bool):
        raise _invalid("write_sidecar must be a bool.")
    nums = (start_sec, end_sec)
    if any(isinstance(v, bool) or not isinstance(v, int | float) for v in nums):
        raise _invalid("Clip start_sec and end_sec must be finite numbers.")
    s0, s1, dur_ep = float(start_sec), float(end_sec), _episode_duration_sec(project)
    bad_win = (
        not (math.isfinite(s0) and math.isfinite(s1))
        or s0 < 0.0
        or s1 <= s0
        or dur_ep <= 0.0
        or s1 > dur_ep + 1e-6
    )
    if bad_win:
        raise _invalid(f"Clip range [{s0}, {s1}) is outside episode duration {dur_ep}.")
    p = _resolve_probe(probe)
    enc = _resolve_encoder_ladder(p, preset, allow_hevc_hardware=allow_hevc_hardware)[0]
    fps, cdur = _program_fps(project, preset), s1 - s0
    nf = max(1, round(Fraction(str(cdur)) * fps.fraction))
    chunk = _build_window_chunk(project, (0, s0, s1, nf), preset, fps)
    ws_root = ws.path.parent
    mfile = _master_audio_file(project, ws_root, master_audio_path)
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
    sc_str: str | None = None
    if write_sidecar:
        sub = Path("export") / "clips"
        sc_path = _resolve_contained_path(
            ws_root, f"{clip_id}.json", sub_rel=sub, label="sidecar_path"
        )
        write_json_atomic(sc_path, plan.sidecar)
        sc_str = str(sc_path)
    head = (clip_id, preset.id, s0, s1, cdur, plan.video_relpath, plan.sidecar_relpath)
    return SocialVideoClipPlanResult(*head, write_sidecar, sc_str, plan)

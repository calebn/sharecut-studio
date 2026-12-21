"""NLE hand-off spec assembly for multi-cam Shot.also, overlays, and framing."""

from __future__ import annotations

import math
from collections.abc import Mapping
from fractions import Fraction
from pathlib import Path
from typing import Any

from podcast_mcp.engines import video_handoff as _vh
from podcast_mcp.engines.video_image_probe import probe_image_file
from podcast_mcp.engines.video_plan_layers import layout_for
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.video import Aspect, Camera, FrameBox, Overlay, Shot
from podcast_mcp.services.media._video_export_paths import (
    _episode_duration_sec,
    _invalid,
    _master_audio_file,
    _resolve_contained_path,
    normalize_shot_cameras,
    resolve_frame_box,
)

_HANDOFF_EPS = 1e-9


def _to_frames(sec: float, rate: Fraction) -> int:
    return round(Fraction(str(sec)) * rate)


def _frames_to_sec(frames: int, rate: Fraction) -> float:
    return float(Fraction(frames, 1) / rate)


def _canvas_aspect(width: int, height: int) -> Aspect:
    if height > width:
        return "9:16"
    if width == height:
        return "1:1"
    return "16:9"


def _framing_meta(box: FrameBox | None) -> Mapping[str, Any] | None:
    if box is None:
        return None
    return {
        "framing_aspect": box.aspect,
        "framing_cx": box.cx,
        "framing_cy": box.cy,
        "framing_zoom": box.zoom,
    }


def _resolve_speaker_name(project: EpisodeProject, ref: str) -> str:
    for trk in project.timeline.tracks:
        cand = (trk.speaker or trk.label or "").strip()
        if trk.id == ref and cand:
            return cand
    for trk in project.timeline.tracks:
        cand = (trk.speaker or trk.label or "").strip()
        if trk.speaker == ref and cand:
            return cand
    return ref.strip() or "Speaker"


def _shot_source_start(
    cam: Camera, asset: _vh.HandoffMediaAsset, shot_start: float, shot_dur: float
) -> float:
    off = cam.media[0].sync[0].offset_sec if cam.media[0].sync else 0.0
    sh = shot_start + off
    return sh if off != 0.0 and 0.0 <= sh <= asset.duration_sec - shot_dur else shot_start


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
) -> tuple[dict[str, _vh.HandoffMediaAsset], list[_vh.HandoffClip], list[_vh.HandoffVideoTrack]]:
    cams = {c.id: c for c in project.timeline.cameras}
    shots = sorted(project.timeline.program.shots, key=lambda s: (s.start, s.end, s.id)) or [
        Shot(id="fallback_shot_1", start=0.0, end=defaults[3], cam=project.timeline.cameras[0].id)
    ]
    aspect = _canvas_aspect(defaults[1], defaults[2])
    assets: dict[str, _vh.HandoffMediaAsset] = {}
    clips: list[_vh.HandoffClip] = []
    sec_buckets: dict[int, list[_vh.HandoffClip]] = {}

    for s in shots:
        cam = cams.get(s.cam)
        if cam is None:
            raise _invalid(f"Shot {s.id!r} references unknown camera {s.cam!r}.")
        cam_a = _camera_asset(project, ws_root, cam, defaults)
        a = assets.setdefault(cam_a.asset_id, cam_a)
        known_cams = [
            cid for cid in normalize_shot_cameras(s.cam, s.also) if cid == s.cam or cid in cams
        ]
        layout = layout_for(len(known_cams))
        dur = s.end - s.start
        src_s = _shot_source_start(cam, a, s.start, dur)
        trk = project.track_by_id(cam.follows_track_id)
        box = resolve_frame_box(s.framing, aspect, cam.framing_default)
        meta = _framing_meta(box)
        head = (s.id, cam.label or cam.id, a.asset_id, s.start, dur, src_s)
        clips.append(
            _vh.HandoffClip(*head, "video", cam.id, layout, trk.speaker if trk else None, meta)
        )

        for lane_idx, sec_id in enumerate(known_cams[1:], start=1):
            sec_cam = cams[sec_id]
            sec_a = _camera_asset(project, ws_root, sec_cam, defaults)
            assets.setdefault(sec_a.asset_id, sec_a)
            sec_src_s = _shot_source_start(sec_cam, sec_a, s.start, dur)
            sec_trk = project.track_by_id(sec_cam.follows_track_id)
            sec_box = resolve_frame_box(None, aspect, sec_cam.framing_default)
            sec_meta = _framing_meta(sec_box)
            sec_clip = _vh.HandoffClip(
                f"{s.id}__also_{sec_id}",
                sec_cam.label or sec_cam.id,
                sec_a.asset_id,
                s.start,
                dur,
                sec_src_s,
                "video",
                sec_cam.id,
                layout,
                sec_trk.speaker if sec_trk else None,
                sec_meta,
            )
            sec_buckets.setdefault(lane_idx, []).append(sec_clip)

    sec_tracks = [
        _vh.HandoffVideoTrack(name=f"V{lane + 1}", clips=tuple(lclips), lane=lane)
        for lane, lclips in sorted(sec_buckets.items())
    ]
    return assets, clips, sec_tracks


def _allocate_overlay_asset(
    project: EpisodeProject,
    ws_root: Path,
    ov: Overlay,
    defaults: tuple[Fraction, int, int, float],
    assets: dict[str, _vh.HandoffMediaAsset],
) -> tuple[str, float] | None:
    src = project.source_by_id(ov.ref)
    if src is None:
        return None
    res = _resolve_contained_path(ws_root, src.path, label=f"overlay {ov.id}")
    if not res.is_file():
        return None
    rate, w, h, dur = defaults
    if src.video is not None:
        v = src.video
        o_rate, ow, oh = Fraction(v.fps_num, v.fps_den), v.width, v.height
    else:
        info = probe_image_file(res) if ov.kind == "still" else None
        o_rate = rate
        ow, oh = (info.width, info.height) if info is not None else (w, h)
    if ov.kind == "still":
        adur = max(dur, float(src.duration_sec or 0.0), ov.end)
        has_a, ch, sr = False, 0, 0
    else:
        raw_dur = float(src.duration_sec or (src.video.duration_sec if src.video else 0.0))
        adur = raw_dur if raw_dur > 0.0 else dur
        has_a = bool(src.channels and src.sample_rate)
        ch, sr = (src.channels or 0, src.sample_rate or 0) if has_a else (0, 0)
    aid = src.id
    existing = assets.get(aid)
    if existing is not None and (existing.media_uri != res.as_uri() or not existing.has_video):
        aid = f"ov_{ov.id}_{src.id}"
    if aid not in assets:
        fp = src.storage.quick_fp if src.storage else None
        assets[aid] = _vh.HandoffMediaAsset(
            aid,
            src.label or res.name,
            res.as_uri(),
            adur,
            o_rate,
            ow,
            oh,
            True,
            has_a,
            ch,
            sr,
            0.0,
            fp,
        )
    return aid, assets[aid].duration_sec


def _collect_overlays(
    project: EpisodeProject,
    ws_root: Path,
    defaults: tuple[Fraction, int, int, float],
    assets: dict[str, _vh.HandoffMediaAsset],
    base_lane: int,
) -> tuple[list[_vh.HandoffVideoTrack], list[_vh.HandoffMarker]]:
    rate, w, h, dur = defaults
    aspect = _canvas_aspect(w, h)
    total_frames = _to_frames(dur, rate)
    lt_markers: list[_vh.HandoffMarker] = []
    media_candidates: list[tuple[int, int, int, str, float, float, Overlay]] = []

    for ov in sorted(project.timeline.program.overlays, key=lambda o: (o.z, o.start, o.end, o.id)):
        s0, s1 = max(0.0, ov.start), min(dur, ov.end)
        if s1 <= s0 + _HANDOFF_EPS:
            continue
        if ov.kind == "lower_third":
            m_start_f = _to_frames(s0, rate)
            m_end_f = min(_to_frames(s1, rate), total_frames)
            m_dur_f = m_end_f - m_start_f
            if m_dur_f <= 0:
                continue
            speaker = _resolve_speaker_name(project, ov.ref)
            box = resolve_frame_box(ov.framing, aspect, None)
            lt_meta = {
                "overlay_id": ov.id,
                "overlay_kind": "lower_third",
                "overlay_z": ov.z,
                "speaker_ref": ov.ref,
                "speaker": speaker,
                **(_framing_meta(box) or {}),
            }
            comment = f"{speaker} ({ov.ref})" if ov.ref != speaker else speaker
            lt_markers.append(
                _vh.HandoffMarker(
                    name=f"Lower Third: {speaker}",
                    timeline_start_sec=_frames_to_sec(m_start_f, rate),
                    duration_sec=_frames_to_sec(m_dur_f, rate),
                    color="CYAN",
                    comment=comment,
                    metadata=lt_meta,
                )
            )
            continue
        if ov.kind in ("broll", "still"):
            s0_f = _to_frames(s0, rate)
            s1_f = min(_to_frames(s1, rate), total_frames)
            if s1_f > s0_f:
                media_candidates.append((s0_f, ov.z, s1_f, ov.id, s0, s1, ov))

    lanes: list[tuple[int, list[_vh.HandoffClip]]] = []
    for s0_f, _, s1_f, _, s0, _, ov in sorted(media_candidates, key=lambda item: item[:4]):
        allocated = _allocate_overlay_asset(project, ws_root, ov, defaults, assets)
        if allocated is None:
            continue
        aid, adur = allocated
        asset = assets[aid]
        src_s = max(0.0, s0 - ov.start) if ov.kind == "broll" else 0.0
        a_rate = asset.frame_rate
        avail_f = _to_frames(adur, a_rate)
        src_start_f = _to_frames(src_s, a_rate)
        max_asset_tl_f = math.floor(Fraction(max(0, avail_f - src_start_f), 1) * rate / a_rate)
        clip_dur_f = min(s1_f - s0_f, max_asset_tl_f)
        if clip_dur_f <= 0:
            continue
        clip_end_f = s0_f + clip_dur_f
        box = resolve_frame_box(ov.framing, aspect, None)
        ov_meta = {
            "overlay_id": ov.id,
            "overlay_kind": ov.kind,
            "overlay_z": ov.z,
            **(_framing_meta(box) or {}),
        }
        clip = _vh.HandoffClip(
            f"ov_{ov.id}",
            ov.id,
            aid,
            _frames_to_sec(s0_f, rate),
            _frames_to_sec(clip_dur_f, rate),
            src_s,
            "video",
            metadata=ov_meta,
        )
        placed = False
        for idx, (last_end_f, lclips) in enumerate(lanes):
            if last_end_f <= s0_f:
                lclips.append(clip)
                lanes[idx] = (clip_end_f, lclips)
                placed = True
                break
        if not placed:
            lanes.append((clip_end_f, [clip]))

    overlay_tracks = [
        _vh.HandoffVideoTrack(name=f"Overlay {idx + 1}", clips=tuple(lclips), lane=base_lane + idx)
        for idx, (_, lclips) in enumerate(lanes)
    ]
    return overlay_tracks, lt_markers


def build_handoff_spec(
    project: EpisodeProject, ws_root: Path, master: Path | str | None
) -> _vh.HandoffTimelineSpec:
    """Assemble primary/secondary camera tracks, overlay lanes, master audio, and markers."""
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
    defaults = (rate, w, h, dur)
    amap, vclips, extra_tracks = _handoff_video_parts(project, ws_root, defaults)
    base_ov_lane = max((t.lane for t in extra_tracks), default=0) + 1
    ov_tracks, lt_markers = _collect_overlays(project, ws_root, defaults, amap, base_ov_lane)
    extra_tracks.extend(ov_tracks)

    assets, aclips = list(amap.values()), list[_vh.HandoffClip]()
    mfile = _master_audio_file(project, ws_root, master, strict=True)
    if mfile is not None:
        aid = "master_audio" if "master_audio" not in amap else "__master_audio__"
        ah = (aid, mfile.name, mfile.as_uri(), dur, rate, 0, 0, False, True, 2, 48000)
        assets.append(_vh.HandoffMediaAsset(*ah))
        aclips.append(_vh.HandoffClip("master_audio_clip", mfile.name, aid, 0.0, dur, 0.0, "audio"))

    chapters = [
        _vh.HandoffMarker(name=ch.title.strip() or "Chapter", timeline_start_sec=ch.time)
        for ch in project.editorial.chapters
        if 0.0 <= ch.time <= dur
    ]
    markers = tuple(chapters) + tuple(lt_markers)
    title = project.meta.name.strip() or "Episode"
    return _vh.HandoffTimelineSpec(
        title,
        rate,
        w,
        h,
        dur,
        tuple(assets),
        tuple(vclips),
        tuple(aclips),
        markers,
        extra_video_tracks=tuple(extra_tracks),
    )

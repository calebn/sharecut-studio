"""NLE hand-off spec assembly for multi-cam Shot.also, overlays, and framing."""

from __future__ import annotations

import math
from collections.abc import Mapping
from fractions import Fraction
from pathlib import Path
from typing import Any

from podcast_mcp.engines import video_handoff as _vh
from podcast_mcp.engines.camera_frame import CameraSpan
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.video_image_probe import probe_image_file
from podcast_mcp.engines.video_plan_layers import layout_for
from podcast_mcp.engines.video_probe_parser import effective_display_dimensions
from podcast_mcp.models import Clip, EpisodeProject, SourceRecording, Track
from podcast_mcp.models.video import Aspect, Camera, CameraMedia, FrameBox, Overlay, Shot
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


def _clamp_source_start(
    raw_src_s: float, asset: _vh.HandoffMediaAsset, tl_dur_f: int, tl_rate: Fraction
) -> tuple[float, int]:
    a_rate = asset.frame_rate
    avail_f = _to_frames(asset.duration_sec, a_rate)
    eff_dur_f = min(tl_dur_f, math.floor(Fraction(avail_f, 1) * tl_rate / a_rate))
    if eff_dur_f <= 0:
        return 0.0, 0
    needed_a = Fraction(eff_dur_f, 1) * a_rate / tl_rate
    max_src_f = max(0, avail_f - math.ceil(needed_a))
    max_src_s = _frames_to_sec(max_src_f, a_rate)
    raw_clamped = max(0.0, min(raw_src_s, max_src_s))
    if Fraction(_to_frames(raw_clamped, a_rate), 1) + needed_a > Fraction(avail_f, 1):
        raw_clamped = max_src_s
    return raw_clamped, eff_dur_f


def _handoff_timeline(project: EpisodeProject, ep_dur: float) -> tuple[SessionTimeline, float]:
    """Build a SessionTimeline with lead clips bound to each synced camera's ``follows_track_id``."""
    clips = list(project.timeline.clips)
    tracks = list(project.timeline.tracks)
    sources = list(project.sources)
    clipped_tracks = {c.track_id for c in clips}
    empty_tracks = {t.id for t in tracks if t.timeline_empty}
    clips_by_src: dict[str, list[Clip]] = {}
    for c in clips:
        if c.source_id:
            clips_by_src.setdefault(c.source_id, []).append(c)

    max_shot_end = max((s.end for s in project.timeline.program.shots), default=0.0)
    max_src_dur = max((float(s.duration_sec or 0.0) for s in sources), default=0.0)
    probe_end = max(ep_dur, max_shot_end, max_src_dur, 1.0) + 86400.0
    known_tracks = {t.id for t in tracks}
    added = False

    for cam in project.timeline.cameras:
        tid = cam.follows_track_id
        if tid in clipped_tracks or tid in empty_tracks:
            continue
        lead_ids = list(dict.fromkeys(row.lead_source_id for m in cam.media for row in m.sync))
        if not lead_ids:
            continue
        if tid not in known_tracks:
            tracks.append(Track(id=tid, label=cam.label or tid))
            known_tracks.add(tid)
        chosen_lid = next((lid for lid in lead_ids if lid in clips_by_src), lead_ids[0])
        if chosen_lid in clips_by_src:
            for idx, orig in enumerate(clips_by_src[chosen_lid]):
                clips.append(
                    orig.model_copy(update={"id": f"__handoff_{tid}_{idx}", "track_id": tid})
                )
        else:
            if project.source_by_id(chosen_lid) is None and all(
                s.id != chosen_lid for s in sources
            ):
                sources.append(
                    SourceRecording(
                        id=chosen_lid,
                        path=f"raw/_handoff_{len(sources)}.wav",
                        duration_sec=probe_end,
                    )
                )
            clips.append(
                Clip(
                    id=f"__handoff_lead_{tid}",
                    track_id=tid,
                    source_id=chosen_lid,
                    source_start=0.0,
                    source_end=probe_end,
                    timeline_start=0.0,
                )
            )
        clipped_tracks.add(tid)
        added = True

    if not added:
        return SessionTimeline(project), probe_end
    shadow = project.model_copy(
        update={
            "sources": sources,
            "timeline": project.timeline.model_copy(update={"tracks": tracks, "clips": clips}),
        }
    )
    return SessionTimeline(shadow), probe_end


def _media_asset(
    project: EpisodeProject,
    ws_root: Path,
    cam: Camera,
    media: CameraMedia,
    defaults: tuple[Fraction, int, int, float],
    assets: dict[str, _vh.HandoffMediaAsset],
) -> tuple[_vh.HandoffMediaAsset, float]:
    src = project.source_by_id(media.source_id)
    if src is None:
        raise _invalid(f"Camera {cam.id!r} media source {media.source_id!r} is absent.")
    res = _resolve_contained_path(ws_root, src.path, label=f"camera {cam.id}")
    if not res.is_file():
        raise _invalid(f"Camera {cam.id!r} media file is absent on disk.", "missing_media")
    rate, w, h, dur = defaults
    base_pts = 0.0
    if src.video is not None:
        v = src.video
        rate = Fraction(v.fps_num, v.fps_den)
        w, h = effective_display_dimensions(v.width, v.height, v.rotation)
        base_pts = float(v.start_pts_sec)
    existing = assets.get(src.id)
    if existing is not None:
        return existing, base_pts
    adur = float(src.duration_sec or (src.video.duration_sec if src.video else dur))
    has_a = bool(src.channels and src.sample_rate)
    ch, sr = (src.channels or 0, src.sample_rate or 0) if has_a else (0, 0)
    fp = src.storage.quick_fp if src.storage else None
    head = (src.id, src.label or res.name, res.as_uri(), adur, rate, w, h)
    asset = _vh.HandoffMediaAsset(*head, True, has_a, ch, sr, 0.0, fp)
    assets[src.id] = asset
    return asset, base_pts


def _resolve_synced_outside_media(
    *,
    project: EpisodeProject,
    timeline: SessionTimeline,
    cam: Camera,
    resolved_media: list[tuple[CameraMedia, _vh.HandoffMediaAsset, float]],
    shot_bounds: tuple[float, float],
    rate: Fraction,
    probe_end: float,
) -> list[tuple[_vh.HandoffMediaAsset, float, float, float]]:
    shot_start, shot_end = shot_bounds
    s0_f, s1_f = _to_frames(shot_start, rate), _to_frames(shot_end, rate)
    dur_f = s1_f - s0_f
    if dur_f <= 0:
        return []
    tl_s0 = _frames_to_sec(s0_f, rate)
    by_id = {m.id: (asset, base_pts) for m, asset, base_pts in resolved_media}
    full_spans = [
        sp for sp in timeline.camera_spans(cam.id, 0.0, probe_end) if isinstance(sp, CameraSpan)
    ]
    if full_spans:
        if shot_end <= full_spans[0].timeline_start:
            chosen = full_spans[0]
            raw_src = 0.0
        else:
            chosen = full_spans[-1]
            asset_tmp, base_tmp = by_id.get(
                chosen.media_id, (resolved_media[-1][1], resolved_media[-1][2])
            )
            del asset_tmp
            raw_src = max(0.0, float(chosen.pts_at(tl_s0)) - base_tmp)
        asset, _base_pts = by_id.get(chosen.media_id, (resolved_media[0][1], resolved_media[0][2]))
    else:
        usable = next(
            (
                (asset, base_pts)
                for m, asset, base_pts in resolved_media
                if any(r.usable for r in m.sync)
            ),
            (resolved_media[0][1], resolved_media[0][2]),
        )
        asset, _base_pts = usable
        raw_src = tl_s0
    src_s, eff_dur_f = _clamp_source_start(raw_src, asset, dur_f, rate)
    if eff_dur_f <= 0:
        return []
    return [(asset, tl_s0, _frames_to_sec(eff_dur_f, rate), src_s)]


def _resolve_camera_shot_segments(
    project: EpisodeProject,
    timeline: SessionTimeline,
    cam: Camera,
    ws_root: Path,
    defaults: tuple[Fraction, int, int, float],
    assets: dict[str, _vh.HandoffMediaAsset],
    shot_bounds: tuple[float, float],
    *,
    probe_end: float,
) -> list[tuple[_vh.HandoffMediaAsset, float, float, float]]:
    if not cam.media:
        raise _invalid(f"Camera {cam.id!r} has no media for hand-off export.")
    media_by_id = {m.id: m for m in cam.media}
    resolved_media = [
        (m, *_media_asset(project, ws_root, cam, m, defaults, assets)) for m in cam.media
    ]
    rate = defaults[0]
    shot_start, shot_end = shot_bounds
    spans = timeline.camera_spans(cam.id, shot_start, shot_end)
    cam_spans = [sp for sp in spans if isinstance(sp, CameraSpan)]
    segments: list[tuple[_vh.HandoffMediaAsset, float, float, float]] = []

    if cam_spans:
        for sp in cam_spans:
            seg_s0_f = _to_frames(sp.timeline_start, rate)
            seg_s1_f = _to_frames(sp.timeline_end, rate)
            seg_dur_f = seg_s1_f - seg_s0_f
            if seg_dur_f <= 0:
                continue
            media = media_by_id.get(sp.media_id, cam.media[0])
            asset, base_pts = _media_asset(project, ws_root, cam, media, defaults, assets)
            tl_s0 = _frames_to_sec(seg_s0_f, rate)
            sample_t = min(sp.timeline_end, max(tl_s0, sp.timeline_start))
            raw_src = max(0.0, float(sp.pts_at(sample_t)) - base_pts)
            src_s, eff_dur_f = _clamp_source_start(raw_src, asset, seg_dur_f, rate)
            if eff_dur_f > 0:
                segments.append((asset, tl_s0, _frames_to_sec(eff_dur_f, rate), src_s))
        if segments:
            return segments

    has_usable_sync = any(row.usable for m in cam.media for row in m.sync) and any(
        (s := project.source_by_id(m.source_id)) is not None and s.video is not None
        for m in cam.media
    )
    if has_usable_sync:
        return _resolve_synced_outside_media(
            project=project,
            timeline=timeline,
            cam=cam,
            resolved_media=resolved_media,
            shot_bounds=shot_bounds,
            rate=rate,
            probe_end=probe_end,
        )

    if len(resolved_media) > 1:
        cursor = 0.0
        for _media, asset, _base_pts in resolved_media:
            seg_end_bound = cursor + asset.duration_sec
            ov0 = max(shot_start, cursor)
            ov1 = min(shot_end, seg_end_bound)
            cursor = seg_end_bound
            if ov1 <= ov0 + _HANDOFF_EPS:
                continue
            ov0_f, ov1_f = _to_frames(ov0, rate), _to_frames(ov1, rate)
            dur_f = ov1_f - ov0_f
            if dur_f <= 0:
                continue
            tl_s0 = _frames_to_sec(ov0_f, rate)
            src_s, eff_dur_f = _clamp_source_start(
                max(0.0, tl_s0 - (seg_end_bound - asset.duration_sec)), asset, dur_f, rate
            )
            if eff_dur_f > 0:
                segments.append((asset, tl_s0, _frames_to_sec(eff_dur_f, rate), src_s))
        if segments:
            return segments

    fb_asset = resolved_media[0][1]
    s0_f, s1_f = _to_frames(shot_start, rate), _to_frames(shot_end, rate)
    dur_f = s1_f - s0_f
    if dur_f <= 0:
        return []
    tl_s0 = _frames_to_sec(s0_f, rate)
    src_s, eff_dur_f = _clamp_source_start(tl_s0, fb_asset, dur_f, rate)
    if eff_dur_f <= 0:
        return []
    return [(fb_asset, tl_s0, _frames_to_sec(eff_dur_f, rate), src_s)]


def _build_camera_shot_clips(
    *,
    base_clip_id: str,
    cam: Camera,
    segments: list[tuple[_vh.HandoffMediaAsset, float, float, float]],
    layout: str,
    speaker: str | None,
    meta: Mapping[str, Any] | None,
) -> list[_vh.HandoffClip]:
    clips: list[_vh.HandoffClip] = []
    cam_name = cam.label or cam.id
    for part_idx, (asset, tl_s0, tl_dur, src_s) in enumerate(segments):
        cid = base_clip_id if part_idx == 0 else f"{base_clip_id}__part{part_idx + 1}"
        clips.append(
            _vh.HandoffClip(
                cid,
                cam_name,
                asset.asset_id,
                tl_s0,
                tl_dur,
                src_s,
                "video",
                cam.id,
                layout,
                speaker,
                meta,
            )
        )
    return clips


def _handoff_video_parts(
    project: EpisodeProject, ws_root: Path, defaults: tuple[Fraction, int, int, float]
) -> tuple[dict[str, _vh.HandoffMediaAsset], list[_vh.HandoffClip], list[_vh.HandoffVideoTrack]]:
    cams = {c.id: c for c in project.timeline.cameras}
    shots = sorted(project.timeline.program.shots, key=lambda s: (s.start, s.end, s.id)) or [
        Shot(id="fallback_shot_1", start=0.0, end=defaults[3], cam=project.timeline.cameras[0].id)
    ]
    timeline, probe_end = _handoff_timeline(project, defaults[3])
    aspect = _canvas_aspect(defaults[1], defaults[2])
    assets: dict[str, _vh.HandoffMediaAsset] = {}
    clips: list[_vh.HandoffClip] = []
    sec_buckets: dict[int, list[_vh.HandoffClip]] = {}

    for s in shots:
        cam = cams.get(s.cam)
        if cam is None:
            raise _invalid(f"Shot {s.id!r} references unknown camera {s.cam!r}.")
        known_cams = [
            cid for cid in normalize_shot_cameras(s.cam, s.also) if cid == s.cam or cid in cams
        ]
        layout = layout_for(len(known_cams))
        pri_segments = _resolve_camera_shot_segments(
            project, timeline, cam, ws_root, defaults, assets, (s.start, s.end), probe_end=probe_end
        )
        trk = project.track_by_id(cam.follows_track_id)
        meta = _framing_meta(resolve_frame_box(s.framing, aspect, cam.framing_default))
        clips.extend(
            _build_camera_shot_clips(
                base_clip_id=s.id,
                cam=cam,
                segments=pri_segments,
                layout=layout,
                speaker=trk.speaker if trk else None,
                meta=meta,
            )
        )

        for lane_idx, sec_id in enumerate(known_cams[1:], start=1):
            sec_cam = cams[sec_id]
            sec_segments = _resolve_camera_shot_segments(
                project,
                timeline,
                sec_cam,
                ws_root,
                defaults,
                assets,
                (s.start, s.end),
                probe_end=probe_end,
            )
            sec_trk = project.track_by_id(sec_cam.follows_track_id)
            sec_meta = _framing_meta(resolve_frame_box(None, aspect, sec_cam.framing_default))
            sec_buckets.setdefault(lane_idx, []).extend(
                _build_camera_shot_clips(
                    base_clip_id=f"{s.id}__also_{sec_id}",
                    cam=sec_cam,
                    segments=sec_segments,
                    layout=layout,
                    speaker=sec_trk.speaker if sec_trk else None,
                    meta=sec_meta,
                )
            )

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
        o_rate = Fraction(v.fps_num, v.fps_den)
        ow, oh = effective_display_dimensions(v.width, v.height, v.rotation)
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
    w, h = effective_display_dimensions(fv.width, fv.height, fv.rotation) if fv else (1920, 1080)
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

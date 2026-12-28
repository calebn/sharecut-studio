"""NLE hand-off spec assembly for multi-cam Shot.also, overlays, and framing."""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping
from fractions import Fraction
from pathlib import Path
from typing import Any

from podcast_mcp.engines import video_handoff as _vh
from podcast_mcp.engines.camera_frame import HOLD_LAST_FRAME_MAX_SEC, CameraSpan, camera_syncs
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.video_image_probe import probe_image_file
from podcast_mcp.engines.video_plan_layers import layout_for
from podcast_mcp.engines.video_sync import parse_smpte_timecode
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.video import Aspect, Camera, CameraMedia, FrameBox, Overlay, VideoStreamInfo
from podcast_mcp.services.media._lower_third_name import lower_third_name
from podcast_mcp.services.media._video_export_paths import (
    _episode_duration_sec,
    _invalid,
    _resolve_contained_path,
    camera_source_path,
    normalize_shot_cameras,
    resolve_frame_box,
)
from podcast_mcp.services.media._video_export_rate import camera_frame_rate, footage_frame_rate
from podcast_mcp.services.media._video_shown_camera import (
    active_shot,
    shot_framing,
    shown_windows,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.text import plain_name

_HANDOFF_EPS = 1e-9
#: So many are no jump to see.
_NO_JUMP_FRAMES = 2
#: A gap of so many is a black flash.
_FLASH_FRAMES = 3


def _to_frames(sec: float, rate: Fraction) -> int:
    return round(Fraction(str(sec)) * rate)


def _frames_to_sec(frames: int, rate: Fraction) -> float:
    return float(Fraction(frames, 1) / rate)


def _footage_rate(video: VideoStreamInfo) -> Fraction:
    """A phone's rate drifts, and editors know the usual ones, not its average of 29.7."""
    usual = footage_frame_rate(video)
    return usual.fraction if usual is not None else Fraction(video.fps_num, video.fps_den)


def _file_start_sec(video: VideoStreamInfo | None) -> float:
    """The timecode a camera wrote at the start of its file, 0 without one an editor can read.

    Editors count a file's own time from there, so a clip that counts from 0 lies outside it.
    """
    if video is None or video.timecode is None:
        return 0.0
    try:
        return parse_smpte_timecode(video.timecode, float(_footage_rate(video)))
    except CodedValueError:
        return 0.0


def _canvas_aspect(width: int, height: int) -> Aspect:
    if height > width:
        return "9:16"
    if width == height:
        return "1:1"
    return "16:9"


def _framing_meta(box: FrameBox | None) -> Mapping[str, Any] | None:
    if box is None:
        return None
    if box.whole:
        return {"framing_aspect": box.aspect, "framing_whole": True}
    return {
        "framing_aspect": box.aspect,
        "framing_cx": box.cx,
        "framing_cy": box.cy,
        "framing_zoom": box.zoom,
    }


def _clamp_source_start(
    raw_src_s: float, asset: _vh.HandoffMediaAsset, tl_dur_f: int, tl_rate: Fraction
) -> tuple[float, int]:
    """Where a clip begins in its file, and how many frames of the timeline it lasts.

    Past the end of the file there is no picture, so the clip ends with it. The export holds the
    last frame there, but not every editor reads a freeze frame from these files, and one that
    doesn't would play something else.
    """
    a_rate = asset.frame_rate
    step = a_rate / tl_rate
    avail_f = _to_frames(asset.duration_sec, a_rate)
    over = _to_frames(raw_src_s, a_rate) + tl_dur_f * step - avail_f
    if over <= 0:
        return raw_src_s, tl_dur_f
    if over > step + 1:
        return raw_src_s, max(0, tl_dur_f - math.ceil(over / step))
    # Only the rounding to frames took it past the end.
    eff_dur_f = min(tl_dur_f, math.floor(avail_f / step))
    # A whole file that lasts a part of a frame more than its clip still starts at its start.
    last_start = _frames_to_sec(math.floor(avail_f - eff_dur_f * step), a_rate)
    return min(raw_src_s, last_start), eff_dur_f


def _plays_on(timeline: SessionTimeline, held: CameraSpan, rate: Fraction) -> float | None:
    """How far the file has gone on over a held frame where *held* begins, or None if it can't.

    It goes on where that leads right to the picture that comes after. Elsewhere it would show
    something twice or something that was cut. For a few frames that is no harm, and a gap would
    be a black flash.
    """
    start, reach = held.timeline_start, HOLD_LAST_FRAME_MAX_SEC + 0.1
    around = [
        span
        for span in timeline.camera_spans(held.camera_id, max(0.0, start - reach), start + reach)
        if isinstance(span, CameraSpan)
    ]
    # A shot can begin while the frame is held already.
    whole = next(
        (s for s in around if s.how == "hold" and s.timeline_start <= start < s.timeline_end), held
    )
    gone_on = start - whole.timeline_start
    flash, no_jump = (float(n / rate) + _HANDOFF_EPS for n in (_FLASH_FRAMES, _NO_JUMP_FRAMES))
    if whole.timeline_end - whole.timeline_start <= flash:
        return gone_on
    after = next((s for s in around if s.timeline_start > start and s.how != "hold"), None)
    if after is None or after.media_id != held.media_id:
        return None
    on = whole.pts_start + after.timeline_start - whole.timeline_start
    return gone_on if abs(after.pts_start - on) <= no_jump else None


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
    res = camera_source_path(ws_root, src, cam.id)
    rate, w, h, dur = defaults
    base_pts = 0.0
    oblong = None
    if src.video is not None:
        v = src.video
        rate = _footage_rate(v)
        w, h = v.shown_size
        if v.square_pixel_size is not None:
            shape = Fraction(v.sar_num, v.sar_den)
            turned = v.rotation in (90, 270)
            oblong = (v.height, v.width, 1 / shape) if turned else (v.width, v.height, shape)
        base_pts = float(v.start_pts_sec)
    existing = assets.get(src.id)
    if existing is not None:
        return existing, base_pts
    adur = float(src.duration_sec or (src.video.duration_sec if src.video else dur))
    has_a = bool(src.channels and src.sample_rate)
    ch, sr = (src.channels or 0, src.sample_rate or 0) if has_a else (0, 0)
    fp = src.storage.quick_fp if src.storage else None
    head = (src.id, src.label or res.name, res.as_uri(), adur, rate, w, h)
    start = _file_start_sec(src.video)
    asset = _vh.HandoffMediaAsset(*head, True, has_a, ch, sr, start, fp, oblong)
    assets[src.id] = asset
    return asset, base_pts


def _in_step_frames(span: CameraSpan, rate: Fraction) -> Iterator[tuple[int, int]]:
    """The first frame and length of the parts of ``span`` that play at normal speed in step.

    Neither format carries a clip's speed here, so a camera whose clock drifts starts again
    from the right place each time it would be a frame out.
    """
    start, end = _to_frames(span.timeline_start, rate), _to_frames(span.timeline_end, rate)
    drift = abs(span.scale - 1)
    longest = max(round(rate), math.floor(1 / drift)) if drift > 1e-9 else end - start
    for first in range(start, end, max(1, longest)):
        yield first, min(longest, end - first)


def _resolve_camera_shot_segments(
    project: EpisodeProject,
    timeline: SessionTimeline,
    cam: Camera,
    ws_root: Path,
    defaults: tuple[Fraction, int, int, float],
    assets: dict[str, _vh.HandoffMediaAsset],
    shot_bounds: tuple[float, float],
) -> list[tuple[_vh.HandoffMediaAsset, float, float, float]]:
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
            gone_on = _plays_on(timeline, sp, rate) if sp.how == "hold" else 0.0
            if gone_on is None:
                continue
            media = media_by_id.get(sp.media_id, cam.media[0])
            asset, base_pts = _media_asset(project, ws_root, cam, media, defaults, assets)
            for seg_s0_f, seg_dur_f in _in_step_frames(sp, rate):
                tl_s0 = _frames_to_sec(seg_s0_f, rate)
                sample_t = min(sp.timeline_end, max(tl_s0, sp.timeline_start))
                raw_src = max(0.0, float(sp.pts_at(sample_t)) + gone_on - base_pts)
                src_s, eff_dur_f = _clamp_source_start(raw_src, asset, seg_dur_f, rate)
                if eff_dur_f > 0:
                    segments.append((asset, tl_s0, _frames_to_sec(eff_dur_f, rate), src_s))
        if segments:
            return segments

    has_usable_sync = bool(camera_syncs(project, cam)) and any(
        (s := project.source_by_id(m.source_id)) is not None and s.video is not None
        for m in cam.media
    )
    if has_usable_sync:
        return []

    # Without any sync the file goes at its own time, for the person to line up in their editor.
    cursor = 0.0
    for _media, asset, _base_pts in resolved_media:
        file_start, cursor = cursor, cursor + asset.duration_sec
        lo, hi = max(shot_start, file_start), min(shot_end, cursor)
        if hi <= lo + _HANDOFF_EPS:
            continue
        lo_f = _to_frames(lo, rate)
        tl_s0 = _frames_to_sec(lo_f, rate)
        src_s, eff_dur_f = _clamp_source_start(
            max(0.0, tl_s0 - file_start), asset, _to_frames(hi, rate) - lo_f, rate
        )
        if eff_dur_f > 0:
            segments.append((asset, tl_s0, _frames_to_sec(eff_dur_f, rate), src_s))
    return segments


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
    cam_name = plain_name(cam.label) or cam.id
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
    shots = project.timeline.program.shots
    for cut in shots:
        if cut.cam not in cams:
            raise _invalid(f"Shot {cut.id!r} references unknown camera {cut.cam!r}.")
    planned = {cid for cut in shots for cid in (cut.cam, *cut.also)} or {next(iter(cams))}
    for cam_id in sorted(planned & cams.keys()):
        if not cams[cam_id].media:
            raise _invalid(f"Camera {cam_id!r} has no media for hand-off export.")
    timeline = SessionTimeline(project, frozen=True)
    aspect = _canvas_aspect(defaults[1], defaults[2])
    assets: dict[str, _vh.HandoffMediaAsset] = {}
    lanes: dict[int, list[_vh.HandoffClip]] = {0: []}
    used_ids: set[str] = set()
    unsynced = {cam_id for cam_id, cam in cams.items() if not camera_syncs(project, cam)}

    for n, (shown, _sid, start, end) in enumerate(shown_windows(project, timeline, defaults[3])):
        shot = active_shot(project, start, end)
        own = shot is not None and shown[0] in (shot.cam, *shot.also)
        base_id = shot.id if shot and own and shot.id not in used_ids else f"angle_{n}"
        used_ids.add(base_id)
        # No picture says when an unsynced camera of a grid was away, so the editor gets it whole.
        grid = (shot.cam, *shot.also) if shot and shot.also else ()
        to_line_up = [cam_id for cam_id in grid if cam_id in unsynced]
        on_screen = normalize_shot_cameras(shown[0], (*shown[1:], *to_line_up))
        for lane, cam_id in enumerate(on_screen):
            cam = cams[cam_id]
            track = project.track_by_id(cam.follows_track_id)
            framing = shot_framing(shot, cam_id)
            lanes.setdefault(lane, []).extend(
                _build_camera_shot_clips(
                    base_clip_id=base_id if lane == 0 else f"{base_id}__also_{cam_id}",
                    cam=cam,
                    segments=_resolve_camera_shot_segments(
                        project, timeline, cam, ws_root, defaults, assets, (start, end)
                    ),
                    layout=layout_for(len(on_screen)),
                    speaker=track.speaker if track else None,
                    meta=_framing_meta(resolve_frame_box(framing, aspect, cam)),
                )
            )

    clips = lanes.pop(0)
    sec_tracks = [
        _vh.HandoffVideoTrack(name=f"V{lane + 1}", clips=tuple(lclips), lane=lane)
        for lane, lclips in sorted(lanes.items())
    ]
    return assets, clips, sec_tracks


def _allocate_overlay_asset(
    project: EpisodeProject,
    ws_root: Path,
    ov: Overlay,
    defaults: tuple[Fraction, int, int, float],
    assets: dict[str, _vh.HandoffMediaAsset],
) -> tuple[str, float]:
    src = project.source_by_id(ov.ref)
    if src is None:
        raise _invalid(f"Overlay {ov.id!r} media source {ov.ref!r} is missing.", "missing_media")
    res = _resolve_contained_path(ws_root, src.path, label=f"overlay {ov.id}")
    if not res.is_file():
        raise _invalid(f"Overlay {ov.id!r} media file is absent on disk.", "missing_media")
    rate, w, h, dur = defaults
    if src.video is not None:
        v = src.video
        o_rate = _footage_rate(v)
        ow, oh = v.shown_size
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
            _file_start_sec(src.video),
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
            speaker = lower_third_name(project, ov)
            box = resolve_frame_box(ov.framing, aspect, None)
            lt_meta = {
                "overlay_id": ov.id,
                "overlay_kind": "lower_third",
                "overlay_z": ov.z,
                "speaker_ref": ov.ref,
                "speaker": speaker,
                "align": ov.align,
                **(_framing_meta(box) or {}),
            }
            comment = f"{speaker} ({ov.ref})" if ov.ref != speaker else speaker
            if ov.subtitle:
                lt_meta["subtitle"] = ov.subtitle
                comment += f"\n{ov.subtitle}"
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

    # A higher row covers a lower one, so its tracks come after all of those of the lower rows.
    rows: dict[int, list[tuple[int, list[_vh.HandoffClip]]]] = {}
    for s0_f, _, s1_f, _, s0, _, ov in sorted(media_candidates, key=lambda item: item[:4]):
        aid, adur = _allocate_overlay_asset(project, ws_root, ov, defaults, assets)
        asset = assets[aid]
        src_s = ov.source_start + max(0.0, s0 - ov.start) if ov.kind == "broll" else 0.0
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
        lanes = rows.setdefault(ov.z, [])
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
        for idx, (_, lclips) in enumerate(lane for z in sorted(rows) for lane in rows[z])
    ]
    return overlay_tracks, lt_markers


def build_handoff_spec(
    project: EpisodeProject, ws_root: Path, mfile: Path | None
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
    usual = camera_frame_rate(project)
    rate = usual.fraction if usual is not None else Fraction(30, 1)
    w, h = fv.shown_size if fv else (1920, 1080)
    defaults = (rate, w, h, dur)
    amap, vclips, extra_tracks = _handoff_video_parts(project, ws_root, defaults)
    base_ov_lane = max((t.lane for t in extra_tracks), default=0) + 1
    ov_tracks, lt_markers = _collect_overlays(project, ws_root, defaults, amap, base_ov_lane)
    extra_tracks.extend(ov_tracks)

    assets, aclips = list(amap.values()), list[_vh.HandoffClip]()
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

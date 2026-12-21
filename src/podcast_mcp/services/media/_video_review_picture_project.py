"""Project cache assembly for Guest Review with Picture payloads (VID-17 Slice 7)."""

from __future__ import annotations

import hashlib
import math
import re
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import quote

from podcast_mcp.engines.video_cache import VideoCacheLocation, validate_quick_fp
from podcast_mcp.engines.video_probe_parser import effective_display_dimensions
from podcast_mcp.engines.video_proxy_plan import PROXY_TIER_SPECS, ProxyTier
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.models.video import Camera, VideoStreamInfo
from podcast_mcp.services.media.video_review_picture import (
    _LISTEN_ONLY_MODES,
    REVIEW_PICTURE_ASPECT_RATIOS,
    REVIEW_SEGMENT_DURATION_SEC,
    GuestReviewPictureRequest,
    PinnedReviewPictureVersion,
    ReviewPictureAspectRatio,
    ReviewPictureManifestEntry,
    ReviewSegmentDescriptor,
    VersionedReviewPictureManifest,
    build_guest_review_picture_payload,
    build_pinned_review_version,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.hashing import sha256_file

_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_GUEST_PROXY_TIERS: tuple[ProxyTier, ...] = ("proxy_360p", "proxy_540p")
_CANONICAL_ASPECT_TARGETS: tuple[tuple[ReviewPictureAspectRatio, float], ...] = (
    ("16:9", 16.0 / 9.0),
    ("9:16", 9.0 / 16.0),
    ("1:1", 1.0),
    ("4:5", 4.0 / 5.0),
)


def _derive_camera_aspect_ratio(
    cam: Camera, video: VideoStreamInfo | None
) -> ReviewPictureAspectRatio | None:
    if cam.framing_default is not None:
        aspect = cam.framing_default.aspect
        for candidate in REVIEW_PICTURE_ASPECT_RATIOS:
            if aspect == candidate:
                return candidate
    if video is None:
        return None
    disp_w, disp_h = effective_display_dimensions(video.width, video.height, video.rotation)
    ratio = disp_w / disp_h
    return min(_CANONICAL_ASPECT_TARGETS, key=lambda item: abs(math.log(ratio / item[1])))[0]


def _clean_opt_id(raw: str | None) -> str | None:
    if not isinstance(raw, str):
        return None
    cleaned = raw.strip()
    if not cleaned or _CTRL_RE.search(cleaned):
        return None
    return cleaned


def _picture_uri(token: str, quick_fp: str, asset_key: str) -> str:
    return f"/api/review/{quote(token, safe='')}/picture/{quote(quick_fp, safe='')}/{asset_key}"


def _contiguous_segments(segs: Sequence[ReviewSegmentDescriptor]) -> bool:
    return all(seg.index == idx for idx, seg in enumerate(segs))


def _scan_camera_assets(
    project: EpisodeProject,
    cache_loc: VideoCacheLocation,
    token: str,
) -> (
    tuple[
        str,
        ReviewPictureAspectRatio | None,
        list[ReviewPictureManifestEntry],
        dict[str, list[ReviewSegmentDescriptor]],
    ]
    | None
):
    from podcast_mcp.services.media.video_proxies import (
        _STILL_RE,
        _asset_key,
        _bucket_dir,
        _scan_bucket,
        _tier_published,
    )

    src_by_id = {src.id: src for src in project.sources}
    for cam in project.timeline.cameras:
        entries: list[ReviewPictureManifestEntry] = []
        tier_segs: dict[str, list[ReviewSegmentDescriptor]] = {"proxy_540p": [], "proxy_360p": []}
        seen_fps: set[str] = set()
        still_idx = 0
        time_offset = 0.0
        seg_offsets: dict[ProxyTier, int] = {"proxy_540p": 0, "proxy_360p": 0}
        primary_video: VideoStreamInfo | None = None
        for media in cam.media:
            src = src_by_id.get(media.source_id)
            raw_fp = src.storage.quick_fp if src is not None and src.storage is not None else None
            if not raw_fp:
                continue
            try:
                fp = validate_quick_fp(raw_fp)
            except CodedValueError:
                continue
            if fp in seen_fps:
                continue
            seen_fps.add(fp)
            v = src.video if src is not None else None
            duration = (
                (src.duration_sec if src.duration_sec is not None else v.duration_sec)
                if src is not None and v is not None
                else 0.0
            )
            if v is None or not math.isfinite(duration) or duration <= 0.0:
                continue
            if primary_video is None:
                primary_video = v
            for tier in _GUEST_PROXY_TIERS:
                spec = PROXY_TIER_SPECS[tier]
                if not spec.local_only:
                    tier_offset = seg_offsets[tier]
                    for item in _tier_published(cache_loc, fp, spec):
                        start = item.index * spec.segment_duration_sec
                        if start >= duration:
                            continue
                        end = min(duration, start + spec.segment_duration_sec)
                        abs_idx = tier_offset + item.index
                        abs_start = time_offset + start
                        abs_end = time_offset + end
                        key = _asset_key(spec.cache_bucket, item.name)
                        digest = sha256_file(item.path)
                        entries.append(
                            ReviewPictureManifestEntry(
                                tier=tier,
                                uri=_picture_uri(token, fp, key),
                                segment_index=abs_idx,
                                segment_hash=digest,
                                bytes=item.size,
                                start_sec=abs_start,
                                end_sec=abs_end,
                            )
                        )
                        tier_segs[tier].append(
                            ReviewSegmentDescriptor(
                                index=abs_idx,
                                hash=digest,
                                bytes=item.size,
                                start_sec=abs_start,
                                end_sec=abs_end,
                            )
                        )
                seg_offsets[tier] += max(1, math.ceil(duration / spec.segment_duration_sec))
            for item in _scan_bucket(_bucket_dir(cache_loc, fp, "stills"), _STILL_RE):
                pts_sec = item.index / 1000.0
                if pts_sec > duration:
                    continue
                bucket_start = (
                    float(int(pts_sec // REVIEW_SEGMENT_DURATION_SEC)) * REVIEW_SEGMENT_DURATION_SEC
                )
                local_start = min(duration, bucket_start)
                local_end = max(
                    local_start, min(duration, local_start + REVIEW_SEGMENT_DURATION_SEC)
                )
                key = _asset_key("stills", item.name)
                digest = sha256_file(item.path)
                entries.append(
                    ReviewPictureManifestEntry(
                        tier="full_res_still",
                        uri=_picture_uri(token, fp, key),
                        segment_index=still_idx,
                        segment_hash=digest,
                        bytes=item.size,
                        start_sec=time_offset + local_start,
                        end_sec=time_offset + local_end,
                    )
                )
                still_idx += 1
            time_offset += duration
        if entries:
            return cam.id, _derive_camera_aspect_ratio(cam, primary_video), entries, tier_segs
    return None


def _manifest_version(
    camera_id: str,
    entries: Sequence[ReviewPictureManifestEntry],
    *,
    frozen_review: bool,
    review_version_id: str | None,
) -> str:
    h = hashlib.sha256()
    h.update(
        f"cam:{camera_id}|frozen:{int(frozen_review)}|vid:{review_version_id or ''}\n".encode()
    )
    for entry in entries:
        h.update(
            f"{entry.tier}|{entry.segment_index}|{entry.segment_hash}|{entry.bytes}|{entry.uri}\n".encode()
        )
    return f"mv-{h.hexdigest()[:16]}"


def _pick_canonical_segments(
    tier_segs: Mapping[str, list[ReviewSegmentDescriptor]],
) -> tuple[tuple[ReviewSegmentDescriptor, ...] | None, bool]:
    """Return ``(contiguous_segments, has_any_proxy_segments)``."""
    any_proxies = bool(tier_segs["proxy_540p"] or tier_segs["proxy_360p"])
    for tier in ("proxy_540p", "proxy_360p"):
        segs = sorted(tier_segs[tier], key=lambda s: s.index)
        if segs and _contiguous_segments(segs):
            return tuple(segs), any_proxies
    if not any_proxies:
        return (), False
    return None, True


def build_project_guest_review_picture(
    project: EpisodeProject,
    cache_loc: VideoCacheLocation,
    token: str,
    video_enabled: bool,
    deliver_listen: bool,
    capabilities: Sequence[str] | None,
    guest_mode: str | None,
    frozen_review: bool,
    review_version_id: str | None = None,
    review_version_label: str | None = None,
) -> Mapping[str, Any] | None:
    """Assemble a sanitized guest Review Picture payload from cached 360p/540p/stills."""
    if not video_enabled or deliver_listen or not project.timeline.cameras:
        return None
    clean_token = _clean_opt_id(token)
    if clean_token is None:
        return None
    if guest_mode is not None and guest_mode.strip().lower() in _LISTEN_ONLY_MODES:
        return None
    if not capabilities or "view" not in {str(cap).strip() for cap in capabilities}:
        return None
    clean_vid = _clean_opt_id(review_version_id)
    if frozen_review and clean_vid is None:
        return None
    clean_label = _clean_opt_id(review_version_label)

    scanned = _scan_camera_assets(project, cache_loc, clean_token)
    if scanned is None:
        return None
    camera_id, aspect_ratio, entries, tier_segs = scanned
    manifest_ver = _manifest_version(
        camera_id,
        entries,
        frozen_review=frozen_review,
        review_version_id=clean_vid,
    )
    canonical_segs, has_proxy_segs = _pick_canonical_segments(tier_segs)
    if frozen_review and canonical_segs is None and has_proxy_segs:
        return None

    frozen_manifest: VersionedReviewPictureManifest | None = None
    pinned_version: PinnedReviewPictureVersion | None = None
    live_manifest: VersionedReviewPictureManifest | None = None
    if frozen_review:
        assert clean_vid is not None and canonical_segs is not None
        frozen_manifest = VersionedReviewPictureManifest(
            manifest_version=manifest_ver,
            segments=canonical_segs,
            version_id=clean_vid,
        )
        pinned_version = build_pinned_review_version(
            version_id=clean_vid,
            manifest_version=manifest_ver,
            segments=canonical_segs,
            version_label=clean_label,
        )
    elif canonical_segs:
        live_manifest = VersionedReviewPictureManifest(
            manifest_version=manifest_ver,
            segments=canonical_segs,
            version_id=clean_vid,
        )

    return build_guest_review_picture_payload(
        GuestReviewPictureRequest(
            video_enabled=True,
            deliver_listen=False,
            picture_enabled=True,
            manifest_version=manifest_ver,
            entries=tuple(entries),
            guest_mode=guest_mode,
            share_capabilities=capabilities,
            pinned_version=pinned_version,
            frozen_review=frozen_review,
            frozen_manifest=frozen_manifest,
            live_manifest=live_manifest,
            camera_id=camera_id,
            aspect_ratio=aspect_ratio,
        )
    )


__all__ = ["build_project_guest_review_picture"]

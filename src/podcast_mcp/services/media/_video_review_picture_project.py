"""Project cache assembly for Guest Review with Picture payloads (VID-17 Slice 7)."""

from __future__ import annotations

import hashlib
import math
import re
from bisect import bisect_right
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote

from podcast_mcp.engines.camera_frame import CameraSpan
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.engines.video_cache import CacheBucket, VideoCacheLocation, validate_quick_fp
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

if TYPE_CHECKING:
    from podcast_mcp.services.media.video_proxies import _Published

_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SAME_SEC = 1e-6
# Shorter than a frame at 240 fps: a rounding sliver at a file or cut edge, not a picture. The
# next entry starts where the last one ended, so the player never blinks there.
_MIN_SHOWN_SEC = 0.004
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


@dataclass(frozen=True, slots=True)
class _CameraFile:
    """One camera file that can have cached previews."""

    fp: str
    video: VideoStreamInfo
    duration_sec: float


@dataclass(frozen=True, slots=True)
class _PicturePiece:
    """A stretch of the edited timeline that plays one camera file at one rate."""

    start: float
    end: float
    camera_id: str
    media_id: str
    file_start: float
    rate: float

    def file_at(self, t: float) -> float:
        return self.file_start + (t - self.start) * self.rate


@dataclass(frozen=True, slots=True)
class _FileRange:
    """The part of a camera file one cached asset covers; ``asset`` is None when not built yet."""

    lo: float
    hi: float
    asset: _Published | None


def _camera_files(project: EpisodeProject) -> dict[str, _CameraFile]:
    """Camera files with a usable cache key and video facts, by camera media id."""
    src_by_id = {src.id: src for src in project.sources}
    files: dict[str, _CameraFile] = {}
    for media in (m for cam in project.timeline.cameras for m in cam.media):
        src = src_by_id.get(media.source_id)
        raw_fp = src.storage.quick_fp if src is not None and src.storage is not None else None
        if src is None or src.video is None or not raw_fp:
            continue
        duration = src.duration_sec if src.duration_sec is not None else src.video.duration_sec
        if not math.isfinite(duration) or duration <= 0.0:
            continue
        try:
            files[media.id] = _CameraFile(validate_quick_fp(raw_fp), src.video, duration)
        except CodedValueError:
            continue
    return files


def _picture_pieces(
    project: EpisodeProject, files: Mapping[str, _CameraFile]
) -> list[_PicturePiece]:
    """What the edited program shows, in timeline order. Stretches with no picture are left out."""
    timeline = SessionTimeline(project, frozen=True)
    pieces: list[_PicturePiece] = []
    for shown in timeline.picture_spans(0.0, timeline_duration_sec(project)):
        if shown.camera_id is None:
            continue
        for span in timeline.camera_spans(shown.camera_id, shown.start, shown.end):
            file = files.get(span.media_id) if isinstance(span, CameraSpan) else None
            if file is None or not isinstance(span, CameraSpan):
                continue
            piece = _PicturePiece(
                span.timeline_start,
                span.timeline_end,
                span.camera_id,
                span.media_id,
                max(0.0, span.pts_start - file.video.start_pts_sec),
                span.scale,
            )
            last = pieces[-1] if pieces else None
            if last is not None and _plays_on(last, piece):
                pieces[-1] = replace(last, end=piece.end)
            else:
                pieces.append(piece)
    return pieces


def _plays_on(last: _PicturePiece, piece: _PicturePiece) -> bool:
    return (
        last.media_id == piece.media_id
        and last.rate == piece.rate
        and abs(last.end - piece.start) <= _SAME_SEC
        and abs(last.file_at(piece.start) - piece.file_start) <= _SAME_SEC
    )


def _segment_ranges(
    file: _CameraFile, step: float, found: Sequence[_Published]
) -> list[_FileRange]:
    by_index = {item.index: item for item in found}
    return [
        _FileRange(k * step, (k + 1) * step, by_index.get(k))
        for k in range(math.ceil(file.duration_sec / step))
    ]


def _still_ranges(file: _CameraFile, found: Sequence[_Published]) -> list[_FileRange]:
    """Each still stands for its 10 s of the file, up to the next still in the same 10 s."""
    step = REVIEW_SEGMENT_DURATION_SEC
    out: list[_FileRange] = []
    for item in sorted(found, key=lambda still: still.index):
        at = item.index / 1000.0
        if at > file.duration_sec:
            continue
        bucket = math.floor(at / step) * step
        if out and out[-1].hi > bucket:
            out[-1] = replace(out[-1], hi=at)
            out.append(_FileRange(at, bucket + step, item))
        else:
            out.append(_FileRange(bucket, bucket + step, item))
    return out


def _on_timeline(
    piece: _PicturePiece, ranges: Sequence[_FileRange]
) -> Iterator[tuple[float, float, _FileRange]]:
    """Timeline start and end of each file range *piece* plays, in order."""
    first = max(0, bisect_right(ranges, piece.file_start, key=lambda r: r.lo) - 1)
    file_end = piece.file_at(piece.end)
    for part in ranges[first:]:
        if part.lo > file_end:
            return
        if part.hi <= piece.file_start:
            continue
        start, end = piece.start, piece.end
        if piece.rate > 0.0:
            start = max(start, piece.start + (part.lo - piece.file_start) / piece.rate)
            end = min(end, piece.start + (part.hi - piece.file_start) / piece.rate)
        if end - start >= _MIN_SHOWN_SEC:
            yield start, end, part
        if piece.rate <= 0.0:
            return


class _PictureScan:
    """Lays the cached previews of the shown camera files along the edited timeline."""

    def __init__(self, project: EpisodeProject, cache_loc: VideoCacheLocation, token: str) -> None:
        self._files = _camera_files(project)
        self._pieces = _picture_pieces(project, self._files)
        self._cache_loc = cache_loc
        self._token = token

    def entries(
        self, tier: ProxyTier | Literal["full_res_still"]
    ) -> list[ReviewPictureManifestEntry]:
        """One entry per stretch of one cached file.

        ``segment_index`` counts the stretches the edit needs, so a file that isn't cached yet
        leaves a gap in the numbers.
        """
        from podcast_mcp.services.media.video_proxies import _asset_key, _asset_sha256

        bucket: CacheBucket = (
            "stills" if tier == "full_res_still" else PROXY_TIER_SPECS[tier].cache_bucket
        )
        ranges: dict[str, list[_FileRange]] = {}
        out: list[ReviewPictureManifestEntry] = []
        index, last_end = 0, 0.0
        for piece in self._pieces:
            fp = self._files[piece.media_id].fp
            if fp not in ranges:
                ranges[fp] = self._ranges(self._files[piece.media_id], tier)
            for start, end, part in _on_timeline(piece, ranges[fp]):
                if 0.0 < start - last_end < _MIN_SHOWN_SEC:
                    start = last_end
                item, index, last_end = part.asset, index + 1, end
                if item is None:
                    continue
                moving = tier != "full_res_still"
                out.append(
                    ReviewPictureManifestEntry(
                        tier=tier,
                        uri=_picture_uri(self._token, fp, _asset_key(bucket, item.name)),
                        segment_index=index - 1,
                        segment_hash=_asset_sha256(item.path),
                        bytes=item.size,
                        start_sec=round(start, 6),
                        end_sec=round(end, 6),
                        media_start_sec=(
                            round(max(0.0, piece.file_at(start) - part.lo), 6) if moving else None
                        ),
                        media_rate=round(piece.rate, 9) if moving else None,
                        camera_id=piece.camera_id,
                    )
                )
        return out

    def _ranges(
        self, file: _CameraFile, tier: ProxyTier | Literal["full_res_still"]
    ) -> list[_FileRange]:
        from podcast_mcp.services.media.video_proxies import (
            _STILL_RE,
            _bucket_dir,
            _scan_bucket,
            _tier_published,
        )

        if tier == "full_res_still":
            directory = _bucket_dir(self._cache_loc, file.fp, "stills")
            return _still_ranges(file, _scan_bucket(directory, _STILL_RE))
        spec = PROXY_TIER_SPECS[tier]
        found = _tier_published(self._cache_loc, file.fp, spec)
        return _segment_ranges(file, spec.segment_duration_sec, found)

    def aspect_ratio(
        self, project: EpisodeProject, camera_id: str
    ) -> ReviewPictureAspectRatio | None:
        cam = next(c for c in project.timeline.cameras if c.id == camera_id)
        file = next((self._files[m.id] for m in cam.media if m.id in self._files), None)
        return _derive_camera_aspect_ratio(cam, file.video if file is not None else None)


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
            f"{entry.tier}|{entry.segment_index}|{entry.segment_hash}|{entry.bytes}|{entry.uri}"
            f"|{entry.start_sec}|{entry.end_sec}|{entry.media_start_sec}|{entry.media_rate}\n".encode()
        )
    return f"mv-{h.hexdigest()[:16]}"


def _segments(entries: Sequence[ReviewPictureManifestEntry]) -> tuple[ReviewSegmentDescriptor, ...]:
    return tuple(
        ReviewSegmentDescriptor(
            index=entry.segment_index or 0,
            hash=entry.segment_hash or "",
            bytes=entry.bytes or 0,
            start_sec=entry.start_sec or 0.0,
            end_sec=entry.end_sec or 0.0,
        )
        for entry in entries
    )


def _pick_canonical_segments(
    by_tier: Mapping[ProxyTier, list[ReviewPictureManifestEntry]],
) -> tuple[tuple[ReviewSegmentDescriptor, ...] | None, bool]:
    """Return ``(contiguous_segments, has_any_proxy_segments)``."""
    any_proxies = any(by_tier.values())
    for tier in ("proxy_540p", "proxy_360p"):
        segs = _segments(by_tier[tier])
        if segs and _contiguous_segments(segs):
            return segs, any_proxies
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

    scan = _PictureScan(project, cache_loc, clean_token)
    proxies: dict[ProxyTier, list[ReviewPictureManifestEntry]] = {
        tier: scan.entries(tier) for tier in _GUEST_PROXY_TIERS
    }
    stills = scan.entries("full_res_still")
    entries = [*(entry for tier in _GUEST_PROXY_TIERS for entry in proxies[tier]), *stills]
    if not entries:
        return None
    camera_id = min(entries, key=lambda entry: entry.start_sec or 0.0).camera_id
    assert camera_id is not None
    aspect_ratio = scan.aspect_ratio(project, camera_id)
    manifest_ver = _manifest_version(
        camera_id,
        entries,
        frozen_review=frozen_review,
        review_version_id=clean_vid,
    )
    canonical_segs, has_proxy_segs = _pick_canonical_segments(proxies)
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

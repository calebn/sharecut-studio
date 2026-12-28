"""Project cache assembly for Guest Review with Picture payloads (VID-17 Slice 7)."""

from __future__ import annotations

import hashlib
import json
import math
import re
from bisect import bisect_right
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import astuple, dataclass, replace
from typing import TYPE_CHECKING, Any, Literal
from urllib.parse import quote

from podcast_mcp.engines.heard_audio import Span
from podcast_mcp.engines.video_cache import CacheBucket, VideoCacheLocation
from podcast_mcp.engines.video_cache_project import link_location
from podcast_mcp.engines.video_proxy_plan import PROXY_TIER_SPECS, ProxyTier
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.services.media.played_footage import (
    is_whole,
    played_digest,
    played_spans,
    segment_spans,
    still_played,
)
from podcast_mcp.services.media.review_picture_over import cue_key
from podcast_mcp.services.media.review_picture_plan import (
    PicturePiece,
    PicturePlan,
    PlanFile,
    plan_review_picture,
)
from podcast_mcp.services.media.video_caption_pictures import ProgramCaptionCue
from podcast_mcp.services.media.video_review_picture import (
    _LISTEN_ONLY_MODES,
    REVIEW_SEGMENT_DURATION_SEC,
    GuestReviewPictureRequest,
    PinnedReviewPictureVersion,
    ReviewPictureFrame,
    ReviewPictureManifestEntry,
    ReviewPictureTile,
    ReviewSegmentDescriptor,
    VersionedReviewPictureManifest,
    build_guest_review_picture_payload,
    build_pinned_review_version,
)

if TYPE_CHECKING:
    from podcast_mcp.services.media.video_proxies import _Published

_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
# Shorter than a frame at 240 fps: a rounding sliver at a file or cut edge, not a picture.
_MIN_SHOWN_SEC = 0.004
_GUEST_PROXY_TIERS: tuple[ProxyTier, ...] = ("proxy_360p", "proxy_540p")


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
class _FileRange:
    """The part of a camera file one cached asset covers; ``asset`` is None when not built yet."""

    lo: float
    hi: float
    asset: _Published | None


def _segment_ranges(file: PlanFile, step: float, found: Sequence[_Published]) -> list[_FileRange]:
    by_index = {item.index: item for item in found}
    return [
        _FileRange(k * step, (k + 1) * step, by_index.get(k))
        for k in range(math.ceil(file.duration_sec / step))
    ]


def _still_ranges(file: PlanFile, found: Sequence[_Published]) -> list[_FileRange]:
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
    piece: PicturePiece, ranges: Sequence[_FileRange]
) -> list[tuple[float, float, _FileRange]]:
    """Timeline start and end of each file range *piece* plays, in order.

    A sliver goes to the range beside it, so the player never blinks there.
    """
    out: list[tuple[float, float, _FileRange]] = []
    for start, end, part in _parts(piece, ranges):
        if out and out[-1][1] - out[-1][0] < _MIN_SHOWN_SEC:
            out[-1] = (out[-1][0], end, part)
        elif out and end - start < _MIN_SHOWN_SEC:
            out[-1] = (out[-1][0], end, out[-1][2])
        else:
            out.append((start, end, part))
    return [row for row in out if row[1] - row[0] >= _MIN_SHOWN_SEC]


def _parts(
    piece: PicturePiece, ranges: Sequence[_FileRange]
) -> Iterator[tuple[float, float, _FileRange]]:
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
        if end > start:
            yield start, end, part
        if piece.rate <= 0.0:
            return


class _PictureScan:
    """Lays the cached previews of the shown camera files along the timeline of a picture plan."""

    def __init__(self, plan: PicturePlan, cache_loc: VideoCacheLocation, token: str) -> None:
        self._plan = plan
        self._files = plan.files
        self._pieces = plan.pieces
        self._cache_loc = cache_loc
        #: A preview can't be seen through, so the page holds the picture of such b-roll instead.
        self._held = {
            layer.key
            for layer in (plan.over.layers(plan.shape) if plan.over is not None else ())
            if layer.see_through
        }
        self._token = token

    def entries(
        self, tier: ProxyTier | Literal["full_res_still"]
    ) -> list[ReviewPictureManifestEntry]:
        """One entry per stretch of one cached file, for every camera on screen.

        ``segment_index`` counts the stretches the edit needs, so a file that isn't cached yet
        leaves a gap in the numbers.
        """
        from podcast_mcp.services.media.video_proxies import _asset_key

        bucket: CacheBucket = (
            "stills" if tier == "full_res_still" else PROXY_TIER_SPECS[tier].cache_bucket
        )
        ranges: dict[str, list[_FileRange]] = {}
        played: dict[str, tuple[Span, ...]] = {}
        out: list[ReviewPictureManifestEntry] = []
        index = 0
        ended: dict[str, float] = {}
        for piece in self._pieces:
            if piece.camera_id in self._held:
                continue
            fp = self._files[piece.media_id].fp
            if fp not in ranges:
                played[fp] = played_spans(self._plan, fp)
                ranges[fp] = self._ranges(self._files[piece.media_id], tier, played[fp])
            for start, end, part in _on_timeline(piece, ranges[fp]):
                # Over a piece that was itself a sliver, this one starts where the last one ended.
                last_end = ended.get(piece.camera_id, start)
                start = last_end if 0.0 < start - last_end < _MIN_SHOWN_SEC else start
                item, index, ended[piece.camera_id] = part.asset, index + 1, end
                if item is None:
                    continue
                moving = tier != "full_res_still"
                uri = _picture_uri(self._token, fp, _asset_key(bucket, item.name))
                revision = item.revision
                if moving:
                    length = min(part.hi, self._files[piece.media_id].duration_sec) - part.lo
                    local = segment_spans(played[fp], part.lo, part.lo + length)
                    if not is_whole(local, length):
                        revision = played_digest(revision, local)
                        uri = f"{uri}?played={revision}"
                out.append(
                    ReviewPictureManifestEntry(
                        tier=tier,
                        uri=uri,
                        segment_index=index - 1,
                        segment_hash=revision,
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
        self,
        file: PlanFile,
        tier: ProxyTier | Literal["full_res_still"],
        played: Sequence[Span],
    ) -> list[_FileRange]:
        from podcast_mcp.services.media.video_proxies import (
            _STILL_RE,
            _bucket_dir,
            _scan_bucket,
            _tier_published,
        )

        location = link_location(self._cache_loc, file.fp)
        if tier == "full_res_still":
            directory = _bucket_dir(location, file.fp, "stills")
            found = _scan_bucket(directory, _STILL_RE)
            return _still_ranges(file, [f for f in found if still_played(played, f.index / 1000)])
        spec = PROXY_TIER_SPECS[tier]
        found = _tier_published(location, file.fp, spec)
        return _segment_ranges(file, spec.segment_duration_sec, found)


def _shown_frames(plan: PicturePlan) -> tuple[ReviewPictureFrame, ...]:
    return tuple(
        ReviewPictureFrame(
            start_sec=round(frame.start, 6),
            end_sec=round(frame.end, 6),
            tiles=tuple(ReviewPictureTile(*astuple(tile)) for tile in frame.tiles),
        )
        for frame in plan.frames or ()
    )


def _shown_over(plan: PicturePlan, captions: Sequence[ProgramCaptionCue]) -> Mapping[str, Any]:
    """What the page needs to lay over the cameras, without a file name or an id of the show."""
    if plan.over is None:
        return {}
    layers = []
    for layer in plan.over.layers(plan.shape):
        overlay = layer.overlay
        row: dict[str, Any] = {
            "key": layer.key,
            "kind": overlay.kind,
            "startSec": round(overlay.start, 6),
            "endSec": round(overlay.end, 6),
            "row": overlay.z,
            "look": layer.look,
        }
        if overlay.kind == "lower_third":
            row["name"] = overlay.name
        elif layer.see_through:
            row["seeThrough"] = True
        elif layer.clip is not None:
            box = layer.box
            crop = () if box is None else (box.cx, box.cy, box.zoom, box.whole)
            size = (layer.clip.width, layer.clip.height)
            row["clip"] = ReviewPictureTile(layer.key, *size, *crop).to_wire()
        layers.append(row)
    shown: dict[str, Any] = {"layers": layers} if layers else {}
    if captions:
        shown["captionLook"] = plan.over.caption_look()
        shown["captions"] = [
            {
                "key": cue_key(cue),
                "startSec": cue.start_sec,
                "endSec": cue.end_sec,
                "lines": list(cue.lines),
            }
            for cue in captions
        ]
    return shown


def _manifest_version(
    camera_id: str,
    entries: Sequence[ReviewPictureManifestEntry],
    frames: Sequence[ReviewPictureFrame],
    over: Mapping[str, Any],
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
            f"|{entry.start_sec}|{entry.end_sec}|{entry.media_start_sec}|{entry.media_rate}"
            f"|{entry.camera_id}\n".encode()
        )
    for frame in frames:
        h.update(f"{astuple(frame)}\n".encode())
    h.update(json.dumps(over).encode())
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


def _complete_segments(
    by_tier: Mapping[ProxyTier, list[ReviewPictureManifestEntry]],
) -> tuple[ReviewSegmentDescriptor, ...] | None:
    """The previews of the best size that has every one the edit needs. Stills alone need none."""
    for tier in ("proxy_540p", "proxy_360p"):
        segs = _segments(by_tier[tier])
        if segs and _contiguous_segments(segs):
            return segs
    return None if any(by_tier.values()) else ()


def _ready_segments(
    by_tier: Mapping[ProxyTier, list[ReviewPictureManifestEntry]],
) -> tuple[ReviewSegmentDescriptor, ...]:
    """The previews of the size that has most of them, counted from 0 as a pinned list must be."""
    fullest = max((by_tier["proxy_540p"], by_tier["proxy_360p"]), key=len)
    return tuple(replace(seg, index=pos) for pos, seg in enumerate(_segments(fullest)))


@dataclass(frozen=True, slots=True)
class PictureLink:
    """The link that asks: what it may see, and the version it stays on."""

    token: str
    capabilities: Sequence[str] | None
    guest_mode: str | None
    deliver_listen: bool = False
    frozen_review: bool = False
    version_id: str | None = None
    version_label: str | None = None

    def shows_picture(self) -> bool:
        if self.deliver_listen:
            return False
        if self.guest_mode is not None and self.guest_mode.strip().lower() in _LISTEN_ONLY_MODES:
            return False
        return "view" in {str(cap).strip() for cap in self.capabilities or ()}


def build_project_guest_review_picture(
    shown: EpisodeProject | PicturePlan,
    cache_loc: VideoCacheLocation,
    link: PictureLink,
    captions: Sequence[ProgramCaptionCue] = (),
) -> Mapping[str, Any] | None:
    """Assemble a sanitized guest Review Picture payload from cached 360p/540p/stills.

    *shown* is the project as it is edited now, or the stored plan of a published or paused one.
    *captions* are those that this guest may read.
    """
    clean_token = _clean_opt_id(link.token)
    if clean_token is None or not link.shows_picture():
        return None
    frozen_review = link.frozen_review
    clean_vid = _clean_opt_id(link.version_id)
    if frozen_review and clean_vid is None:
        return None
    clean_label = _clean_opt_id(link.version_label)

    plan = shown if isinstance(shown, PicturePlan) else plan_review_picture(shown)
    scan = _PictureScan(plan, cache_loc, clean_token)
    proxies: dict[ProxyTier, list[ReviewPictureManifestEntry]] = {
        tier: scan.entries(tier) for tier in _GUEST_PROXY_TIERS
    }
    stills = scan.entries("full_res_still")
    entries = [*(entry for tier in _GUEST_PROXY_TIERS for entry in proxies[tier]), *stills]
    if not entries:
        return None
    camera_id = (
        plan.frames[0].tiles[0].camera_id
        if plan.frames
        else min(entries, key=lambda entry: entry.start_sec or 0.0).camera_id
    )
    assert camera_id is not None
    frames = _shown_frames(plan)
    over = _shown_over(plan, captions)
    manifest_ver = _manifest_version(
        camera_id,
        entries,
        frames,
        over,
        frozen_review=frozen_review,
        review_version_id=clean_vid,
    )
    canonical_segs = _complete_segments(proxies)
    if frozen_review and canonical_segs is None:
        # One preview still missing, or one that can't be made, must not hide all the others.
        canonical_segs = _ready_segments(proxies)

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
            frames=frames,
            over=over,
            guest_mode=link.guest_mode,
            share_capabilities=link.capabilities,
            pinned_version=pinned_version,
            frozen_review=frozen_review,
            frozen_manifest=frozen_manifest,
            live_manifest=live_manifest,
            camera_id=camera_id,
            aspect_ratio=plan.shape,
        )
    )


__all__ = ["PictureLink", "build_project_guest_review_picture"]

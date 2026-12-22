"""Pure proxy, sprite, full-res still, and audience-scoped manifest planner (VID-07, #6034).

Stdlib-only planner (zero FFmpeg argv lists) implementing ``D-video-4k-policy`` and
``VID-07`` scheduling and manifest invariants:
- Proxy tier specs (``proxy_540p`` <= 3 MiB/10s relay cap, ``proxy_360p`` for phones/tunnels,
  and host-local on-demand ``proxy_1080p_local``) with even aspect-preserving scaling.
- Deterministic sprite sheet geometry aligned with ``gui/web/src/video/filmstripPlan.ts``.
- Sprite-first, outward-from-playhead idempotent build queue.
- Frame-aligned full-res still planning with S1 decode-budget checks.
- Audience-scoped content-addressed manifests (``host``, ``share``, ``bucket``) that strip
  ``proxy_1080p_local`` and host path metadata for non-host audiences and enforce safe keys.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass
from types import MappingProxyType
from typing import Any, Literal
from urllib.parse import unquote

from podcast_mcp.engines.video_cache import CACHE_BUCKET_RELPATHS, CacheBucket
from podcast_mcp.util.coded_error import CodedValueError

ProxyTier = Literal["proxy_360p", "proxy_540p", "proxy_1080p_local"]
ManifestAudience = Literal["host", "share", "bucket"]
BuildJobKind = Literal["sprite_sheet", "proxy_segment", "proxy_1080p_segment"]

MANIFEST_SCHEMA_VERSION = 1
RELAY_MAX_SEGMENT_BYTES = 3 * 1024 * 1024
DEFAULT_SEGMENT_DURATION_SEC = 10.0
DEFAULT_STILL_BUDGET_MS = 250.0
DEFAULT_SPRITE_INTERVAL_SEC = 2.0
DEFAULT_SPRITE_TILE_WIDTH = 160
DEFAULT_SPRITE_TILE_HEIGHT = 90
DEFAULT_SPRITE_COLS = 10
DEFAULT_SPRITE_ROWS = 10

_EPS = 1e-9
_QUICK_FP_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_-]{7,127}\Z")
_SHA256_RE = re.compile(r"\A[0-9a-fA-F]{64}\Z")
_SEGMENT_NAME_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
_SCHEME_RE = re.compile(r"\A[A-Za-z][A-Za-z0-9+.-]*:")
_BASE_PROXY_TIERS: tuple[ProxyTier, ...] = ("proxy_540p", "proxy_360p")


def _invalid(message: str) -> CodedValueError:
    return CodedValueError(message, code="invalid_arguments")


def _bool(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise _invalid(f"{name} must be a bool, got {value!r}")
    return value


def _int(value: int, name: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise _invalid(f"{name} must be an integer >= {minimum}, got {value!r}")
    return value


def _flt(value: float, name: str, *, positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _invalid(f"{name} must be a finite number, got {value!r}")
    out = float(value)
    if not math.isfinite(out) or (out <= 0.0 if positive else out < 0.0):
        raise _invalid(f"{name} must be finite and {'> 0' if positive else '>= 0'}, got {value!r}")
    return 0.0 if out == 0.0 else out


def _quick_fp(value: str) -> str:
    if not isinstance(value, str) or not _QUICK_FP_RE.fullmatch(value):
        raise _invalid(f"invalid quick_fp {value!r}")
    return value


def _sha256(value: str, name: str = "sha256") -> str:
    if not isinstance(value, str) or not _SHA256_RE.fullmatch(value):
        raise _invalid(f"{name} must be a 64-char hex digest, got {value!r}")
    return value.lower()


def validate_relative_asset_key(asset_key: str) -> str:
    """Validate a safe relative forward-slash asset key (rejects traversal/schemes/controls)."""
    if not isinstance(asset_key, str) or not asset_key:
        raise _invalid("asset_key must be a non-empty string")
    if _CONTROL_RE.search(asset_key) or "\\" in asset_key or asset_key.startswith("/"):
        raise _invalid(f"unsafe asset_key {asset_key!r}")
    if _SCHEME_RE.match(asset_key) or "://" in asset_key:
        raise _invalid(f"asset_key must not contain a URI scheme: {asset_key!r}")
    decoded = unquote(asset_key)
    if decoded != asset_key and (".." in decoded or "\\" in decoded or decoded.startswith("/")):
        raise _invalid(f"asset_key must not contain percent-encoded traversal: {asset_key!r}")
    parts = asset_key.split("/")
    for part in parts:
        if part in ("", ".", "..") or not _SEGMENT_NAME_RE.fullmatch(part):
            raise _invalid(f"invalid asset_key segment {part!r} in {asset_key!r}")
    return asset_key


@dataclass(frozen=True, slots=True)
class ProxyTierSpec:
    """Bitrate, geometry, segmenting, and audience policy for one proxy tier."""

    tier: ProxyTier
    cache_bucket: CacheBucket
    max_height: int
    target_bitrate_bps: int
    maxrate_bps: int
    segment_duration_sec: float = DEFAULT_SEGMENT_DURATION_SEC
    max_segment_bytes: int | None = None
    local_only: bool = False
    on_demand: bool = False


PROXY_TIER_SPECS: dict[ProxyTier, ProxyTierSpec] = {
    "proxy_360p": ProxyTierSpec(
        "proxy_360p",
        "proxies_360p",
        360,
        850_000,
        1_000_000,
        DEFAULT_SEGMENT_DURATION_SEC,
        2 * 1024 * 1024,
    ),
    "proxy_540p": ProxyTierSpec(
        "proxy_540p",
        "proxies_540p",
        540,
        2_000_000,
        2_400_000,
        DEFAULT_SEGMENT_DURATION_SEC,
        RELAY_MAX_SEGMENT_BYTES,
    ),
    "proxy_1080p_local": ProxyTierSpec(
        "proxy_1080p_local",
        "proxies_1080p",
        1080,
        6_000_000,
        8_000_000,
        DEFAULT_SEGMENT_DURATION_SEC,
        None,
        True,
        True,
    ),
}


_TIER_LOOKUP: dict[str, ProxyTierSpec] = {str(k): v for k, v in PROXY_TIER_SPECS.items()}


def _get_tier_spec(tier: str) -> ProxyTierSpec:
    spec = _TIER_LOOKUP.get(tier)
    if spec is None:
        raise _invalid(f"unsupported proxy tier {tier!r}")
    return spec


def estimate_max_segment_bytes(
    spec: ProxyTierSpec,
    *,
    segment_duration_sec: float | None = None,
    audio_bitrate_bps: int = 0,
    mux_overhead_ratio: float = 0.04,
) -> int:
    """Compute worst-case upper bound on bytes for one segment at ``spec.maxrate_bps``."""
    if not isinstance(spec, ProxyTierSpec):
        raise _invalid("spec must be a ProxyTierSpec")
    dur = (
        spec.segment_duration_sec
        if segment_duration_sec is None
        else _flt(segment_duration_sec, "segment_duration_sec", positive=True)
    )
    aud = _int(audio_bitrate_bps, "audio_bitrate_bps", minimum=0)
    return math.ceil(
        ((spec.maxrate_bps + aud) / 8.0)
        * dur
        * (1.0 + _flt(mux_overhead_ratio, "mux_overhead_ratio"))
    )


def compute_proxy_dimensions(source_w: int, source_h: int, tier: ProxyTier) -> tuple[int, int]:
    """Return even-aligned aspect-preserving proxy dimensions that never upscale."""
    sw = _int(source_w, "source_w", minimum=2)
    sh = _int(source_h, "source_h", minimum=2)
    spec = _get_tier_spec(tier)
    max_w = sw - (sw % 2)
    max_h = min(sh, spec.max_height)
    max_h = max(2, max_h - (max_h % 2))
    scale = min(1.0, max_h / sh)
    out_w = max(2, min(max_w, round((sw * scale) / 2.0) * 2))
    out_h = max(2, min(max_h, round((sh * scale) / 2.0) * 2))
    return out_w, out_h


@dataclass(frozen=True, slots=True)
class SpriteTile:
    """One sprite tile coordinate matching ``gui/web/src/video/filmstripPlan.ts``."""

    sprite_index: int
    sheet_index: int
    col: int
    row: int
    src_x: int
    src_y: int
    source_sec: float


@dataclass(frozen=True, slots=True)
class SpriteSheetPlan:
    """One sprite sheet image containing up to ``cols * rows`` tiles."""

    sheet_index: int
    asset_key: str
    cols: int
    rows: int
    width: int
    height: int
    tiles: tuple[SpriteTile, ...]


@dataclass(frozen=True, slots=True)
class SpriteGridPlan:
    """Complete deterministic sprite-sheet layout for one source video."""

    quick_fp: str
    interval_sec: float
    tile_width: int
    tile_height: int
    cols: int
    rows: int
    total_tiles: int
    sheets: tuple[SpriteSheetPlan, ...]


def plan_sprite_sheets(
    quick_fp: str,
    duration_sec: float,
    *,
    interval_sec: float = DEFAULT_SPRITE_INTERVAL_SEC,
    tile_width: int = DEFAULT_SPRITE_TILE_WIDTH,
    tile_height: int = DEFAULT_SPRITE_TILE_HEIGHT,
    cols: int = DEFAULT_SPRITE_COLS,
    rows: int = DEFAULT_SPRITE_ROWS,
) -> SpriteGridPlan:
    """Plan deterministic sprite sheets matching ``filmstripPlan.ts`` tile math."""
    fp = _quick_fp(quick_fp)
    dur = _flt(duration_sec, "duration_sec", positive=True)
    step = _flt(interval_sec, "interval_sec", positive=True)
    tw = _int(tile_width, "tile_width", minimum=2)
    th = _int(tile_height, "tile_height", minimum=2)
    c = _int(cols, "cols", minimum=1)
    r = _int(rows, "rows", minimum=1)

    total_tiles = max(1, math.ceil(dur / step))
    per_sheet = c * r
    sheet_count = math.ceil(total_tiles / per_sheet)
    sheets: list[SpriteSheetPlan] = []
    for s_idx in range(sheet_count):
        start_tile = s_idx * per_sheet
        end_tile = min(total_tiles, start_tile + per_sheet)
        tiles = tuple(
            SpriteTile(
                idx,
                s_idx,
                (idx - start_tile) % c,
                (idx - start_tile) // c,
                ((idx - start_tile) % c) * tw,
                ((idx - start_tile) // c) * th,
                min(dur, idx * step),
            )
            for idx in range(start_tile, end_tile)
        )
        sheets.append(
            SpriteSheetPlan(s_idx, f"sprites/sheet_{s_idx:04d}.jpg", c, r, c * tw, r * th, tiles)
        )
    return SpriteGridPlan(fp, step, tw, th, c, r, total_tiles, tuple(sheets))


@dataclass(frozen=True, slots=True)
class ProxyBuildJob:
    """One scheduled unit of work in the sprite-first outward build queue."""

    priority: int
    kind: BuildJobKind
    tier: ProxyTier | None
    index: int
    start_sec: float
    end_sec: float
    asset_key: str
    distance_from_playhead: int


def _outward_indices(count: int, center: int) -> list[tuple[int, int]]:
    clamped = max(0, min(count - 1, center))
    out: list[tuple[int, int]] = [(clamped, 0)]
    dist = 1
    while len(out) < count:
        if clamped + dist < count:
            out.append((clamped + dist, dist))
        if clamped - dist >= 0:
            out.append((clamped - dist, dist))
        dist += 1
    return out


def _segment_asset_key(spec: ProxyTierSpec, index: int) -> str:
    prefix = "/".join(CACHE_BUCKET_RELPATHS[spec.cache_bucket])
    return f"{prefix}/seg_{index:05d}.mp4"


def plan_proxy_build_queue(
    quick_fp: str,
    duration_sec: float,
    *,
    playhead_sec: float = 0.0,
    tiers: Sequence[ProxyTier] = _BASE_PROXY_TIERS,
    include_1080p_local: bool = False,
    sprite_interval_sec: float = DEFAULT_SPRITE_INTERVAL_SEC,
    sprite_cols: int = DEFAULT_SPRITE_COLS,
    sprite_rows: int = DEFAULT_SPRITE_ROWS,
    cached_keys: Iterable[str] = (),
) -> tuple[ProxyBuildJob, ...]:
    """Schedule sprites first (priority 0), base proxies outward (1), then 1080p local (2).

    Base tiers take turns, so a phone (360p) gets a picture as soon as a computer (540p) does.
    """
    fp = _quick_fp(quick_fp)
    dur = _flt(duration_sec, "duration_sec", positive=True)
    playhead = min(dur, _flt(playhead_sec, "playhead_sec"))
    _bool(include_1080p_local, "include_1080p_local")
    cached = frozenset(validate_relative_asset_key(k) for k in cached_keys)

    base_tiers: list[ProxyTierSpec] = []
    want_1080p = include_1080p_local
    seen_tiers: set[ProxyTier] = set()
    for t in tiers:
        spec = _get_tier_spec(t)
        if spec.tier in seen_tiers:
            continue
        seen_tiers.add(spec.tier)
        if spec.local_only:
            want_1080p = True
        else:
            base_tiers.append(spec)

    jobs: list[ProxyBuildJob] = []
    grid = plan_sprite_sheets(
        fp, dur, interval_sec=sprite_interval_sec, cols=sprite_cols, rows=sprite_rows
    )
    playhead_tile = min(grid.total_tiles - 1, int(playhead // grid.interval_sec))
    playhead_sheet = playhead_tile // (grid.cols * grid.rows)
    for sheet_idx, dist in _outward_indices(len(grid.sheets), playhead_sheet):
        sheet = grid.sheets[sheet_idx]
        if sheet.asset_key in cached:
            continue
        start_s = sheet.tiles[0].source_sec
        end_s = min(dur, sheet.tiles[-1].source_sec + grid.interval_sec)
        jobs.append(
            ProxyBuildJob(0, "sprite_sheet", None, sheet_idx, start_s, end_s, sheet.asset_key, dist)
        )

    def _tier_jobs(
        spec: ProxyTierSpec, priority: int, kind: BuildJobKind
    ) -> Iterator[ProxyBuildJob]:
        seg_dur = spec.segment_duration_sec
        count = max(1, math.ceil(dur / seg_dur))
        center = min(count - 1, int(playhead // seg_dur))
        for seg_idx, dist in _outward_indices(count, center):
            key = _segment_asset_key(spec, seg_idx)
            if key in cached:
                continue
            s0 = seg_idx * seg_dur
            s1 = min(dur, s0 + seg_dur)
            yield ProxyBuildJob(priority, kind, spec.tier, seg_idx, s0, s1, key, dist)

    base = [job for spec in base_tiers for job in _tier_jobs(spec, 1, "proxy_segment")]
    jobs.extend(sorted(base, key=lambda job: job.distance_from_playhead))
    if want_1080p:
        jobs.extend(_tier_jobs(PROXY_TIER_SPECS["proxy_1080p_local"], 2, "proxy_1080p_segment"))
    return tuple(jobs)


@dataclass(frozen=True, slots=True)
class FullResStillPlan:
    """Deterministic frame-aligned full-res still spec for pause/reframe inspection."""

    quick_fp: str
    source_sec: float
    pts_ms: int
    width: int
    height: int
    asset_key: str
    max_budget_ms: float
    within_budget: bool


def plan_full_res_still(
    quick_fp: str,
    source_sec: float,
    *,
    duration_sec: float,
    fps: float,
    source_width: int,
    source_height: int,
    max_budget_ms: float = DEFAULT_STILL_BUDGET_MS,
    estimated_decode_ms: float | None = None,
) -> FullResStillPlan:
    """Plan one frame-aligned full-resolution still and evaluate the S1 latency budget."""
    fp = _quick_fp(quick_fp)
    dur = _flt(duration_sec, "duration_sec", positive=True)
    src = _flt(source_sec, "source_sec")
    if src > dur + _EPS:
        raise _invalid(f"source_sec ({src}) exceeds duration_sec ({dur})")
    rate = _flt(fps, "fps", positive=True)
    sw = _int(source_width, "source_width", minimum=2)
    sh = _int(source_height, "source_height", minimum=2)
    budget = _flt(max_budget_ms, "max_budget_ms", positive=True)
    est = None if estimated_decode_ms is None else _flt(estimated_decode_ms, "estimated_decode_ms")

    frame_idx = round(min(src, dur) * rate)
    aligned_sec = min(dur, frame_idx / rate)
    pts_ms = round(aligned_sec * 1000.0)
    within = True if est is None else est <= budget
    return FullResStillPlan(
        fp,
        aligned_sec,
        pts_ms,
        sw - (sw % 2),
        sh - (sh % 2),
        f"stills/still_{pts_ms:010d}.jpg",
        budget,
        within,
    )


def _init_manifest_asset(obj: object, sha256: str, byte_size: int, asset_key: str) -> None:
    object.__setattr__(obj, "sha256", _sha256(sha256))
    _int(byte_size, "byte_size", minimum=1)
    validate_relative_asset_key(asset_key)


@dataclass(frozen=True, slots=True)
class ManifestSegment:
    """Content-addressed proxy segment descriptor."""

    index: int
    start_sec: float
    end_sec: float
    sha256: str
    byte_size: int
    asset_key: str

    def __post_init__(self) -> None:
        _int(self.index, "index", minimum=0)
        s, e = _flt(self.start_sec, "start_sec"), _flt(self.end_sec, "end_sec")
        if e <= s:
            raise _invalid(f"ManifestSegment.end_sec ({e}) must be > start_sec ({s})")
        object.__setattr__(self, "start_sec", s)
        object.__setattr__(self, "end_sec", e)
        _init_manifest_asset(self, self.sha256, self.byte_size, self.asset_key)


@dataclass(frozen=True, slots=True)
class ManifestSpriteEntry:
    """Content-addressed sprite-sheet descriptor."""

    sheet_index: int
    sha256: str
    byte_size: int
    asset_key: str

    def __post_init__(self) -> None:
        _int(self.sheet_index, "sheet_index", minimum=0)
        _init_manifest_asset(self, self.sha256, self.byte_size, self.asset_key)


@dataclass(frozen=True, slots=True)
class ManifestStillEntry:
    """Content-addressed full-resolution still descriptor."""

    pts_ms: int
    sha256: str
    byte_size: int
    asset_key: str

    def __post_init__(self) -> None:
        _int(self.pts_ms, "pts_ms", minimum=0)
        _init_manifest_asset(self, self.sha256, self.byte_size, self.asset_key)


@dataclass(frozen=True, slots=True)
class VideoManifest:
    """Audience-scoped, content-addressed video proxy/sprite/still manifest."""

    schema_version: int
    audience: ManifestAudience
    quick_fp: str
    duration_sec: float
    tiers: Mapping[ProxyTier, tuple[ManifestSegment, ...]]
    sprites: tuple[ManifestSpriteEntry, ...]
    stills: tuple[ManifestStillEntry, ...]
    manifest_version: str
    host_media_hint: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize to JSON-ready dict; host_media_hint is emitted only for ``host``."""
        payload: dict[str, Any] = {
            "schema_version": self.schema_version,
            "audience": self.audience,
            "quick_fp": self.quick_fp,
            "duration_sec": self.duration_sec,
            "tiers": {t: [asdict(seg) for seg in segs] for t, segs in sorted(self.tiers.items())},
            "sprites": [asdict(sp) for sp in self.sprites],
            "stills": [asdict(st) for st in self.stills],
            "manifest_version": self.manifest_version,
        }
        if self.audience == "host" and self.host_media_hint is not None:
            payload["host_media_hint"] = self.host_media_hint
        return payload


def _validate_tier_segments(
    spec: ProxyTierSpec,
    segments: Sequence[ManifestSegment],
    duration_sec: float,
    audience: ManifestAudience,
) -> tuple[ManifestSegment, ...]:
    ordered = tuple(sorted(segments, key=lambda s: (s.index, s.start_sec)))
    prev_idx = -1
    prev_end = 0.0
    for seg in ordered:
        if seg.index <= prev_idx:
            raise _invalid(f"duplicate segment index {seg.index} in tier {spec.tier}")
        if seg.start_sec < prev_end - _EPS or seg.end_sec > duration_sec + _EPS:
            raise _invalid(f"segment {seg.index} bounds out of order or exceed duration")
        if audience != "host" and seg.asset_key.startswith("proxies/1080p/"):
            raise _invalid("host-local 1080p asset_key cannot be emitted for non-host audience")
        if spec.max_segment_bytes is not None and seg.byte_size > spec.max_segment_bytes:
            raise _invalid(
                f"segment {seg.index} ({seg.byte_size} B) exceeds {spec.tier} cap "
                f"({spec.max_segment_bytes} B)"
            )
        prev_idx = seg.index
        prev_end = seg.end_sec
    return ordered


def build_video_manifest(
    audience: ManifestAudience,
    quick_fp: str,
    duration_sec: float,
    *,
    segments_by_tier: Mapping[ProxyTier, Sequence[ManifestSegment]],
    sprites: Sequence[ManifestSpriteEntry] = (),
    stills: Sequence[ManifestStillEntry] = (),
    host_media_hint: str | None = None,
) -> VideoManifest:
    """Build an audience-scoped manifest enforcing ``D-video-4k-policy`` and relay caps."""
    if audience not in ("host", "share", "bucket"):
        raise _invalid(f"unsupported manifest audience {audience!r}")
    fp = _quick_fp(quick_fp)
    dur = _flt(duration_sec, "duration_sec", positive=True)

    filtered_tiers: dict[ProxyTier, tuple[ManifestSegment, ...]] = {}
    for tier_name, segs in segments_by_tier.items():
        spec = _get_tier_spec(tier_name)
        if spec.local_only and audience != "host":
            continue
        filtered_tiers[spec.tier] = _validate_tier_segments(spec, segs, dur, audience)

    ordered_sprites = tuple(sorted(sprites, key=lambda s: s.sheet_index))
    if len({s.sheet_index for s in ordered_sprites}) != len(ordered_sprites):
        raise _invalid("duplicate sprite sheet_index in manifest")
    ordered_stills = tuple(sorted(stills, key=lambda s: s.pts_ms))
    if len({s.pts_ms for s in ordered_stills}) != len(ordered_stills):
        raise _invalid("duplicate still pts_ms in manifest")

    safe_hint: str | None = None
    if audience == "host" and host_media_hint is not None:
        if not isinstance(host_media_hint, str) or _CONTROL_RE.search(host_media_hint):
            raise _invalid("host_media_hint must be a control-character-free string")
        safe_hint = host_media_hint.strip() or None

    digest_body: dict[str, Any] = {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "audience": audience,
        "quick_fp": fp,
        "duration_ms": round(dur * 1000.0),
        "tiers": {t: [asdict(s) for s in segs] for t, segs in sorted(filtered_tiers.items())},
        "sprites": [asdict(sp) for sp in ordered_sprites],
        "stills": [asdict(st) for st in ordered_stills],
    }
    if safe_hint is not None:
        digest_body["host_media_hint"] = safe_hint
    raw = json.dumps(digest_body, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    version = hashlib.sha256(raw.encode("utf-8")).hexdigest()

    return VideoManifest(
        MANIFEST_SCHEMA_VERSION,
        audience,
        fp,
        dur,
        MappingProxyType(filtered_tiers),
        ordered_sprites,
        ordered_stills,
        version,
        safe_hint,
    )


__all__ = [
    "DEFAULT_SEGMENT_DURATION_SEC",
    "DEFAULT_SPRITE_COLS",
    "DEFAULT_SPRITE_INTERVAL_SEC",
    "DEFAULT_SPRITE_ROWS",
    "DEFAULT_SPRITE_TILE_HEIGHT",
    "DEFAULT_SPRITE_TILE_WIDTH",
    "DEFAULT_STILL_BUDGET_MS",
    "MANIFEST_SCHEMA_VERSION",
    "PROXY_TIER_SPECS",
    "RELAY_MAX_SEGMENT_BYTES",
    "BuildJobKind",
    "FullResStillPlan",
    "ManifestAudience",
    "ManifestSegment",
    "ManifestSpriteEntry",
    "ManifestStillEntry",
    "ProxyBuildJob",
    "ProxyTier",
    "ProxyTierSpec",
    "SpriteGridPlan",
    "SpriteSheetPlan",
    "SpriteTile",
    "VideoManifest",
    "build_video_manifest",
    "compute_proxy_dimensions",
    "estimate_max_segment_bytes",
    "plan_full_res_still",
    "plan_proxy_build_queue",
    "plan_sprite_sheets",
    "validate_relative_asset_key",
]

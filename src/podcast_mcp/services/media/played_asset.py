from __future__ import annotations

import logging
import os
import threading
import time
from contextlib import suppress
from fractions import Fraction
from pathlib import Path

from podcast_mcp.engines.ffmpeg.video_held_args import build_held_proxy_args
from podcast_mcp.engines.heard_audio import Span
from podcast_mcp.engines.video_cache import CACHE_BUCKET_RELPATHS, resolve_cache_bucket_path
from podcast_mcp.engines.video_cache_project import link_location
from podcast_mcp.engines.video_export_presets import parse_frame_rate
from podcast_mcp.engines.video_proxy_plan import PROXY_TIER_SPECS, ProxyTierSpec
from podcast_mcp.services.media._video_proxies_build import _run_and_publish
from podcast_mcp.services.media.played_footage import (
    is_whole,
    kept_frames,
    played_digest,
    played_spans,
    segment_spans,
    still_played,
)
from podcast_mcp.services.media.review_picture_plan import PicturePlan
from podcast_mcp.services.media.video_proxies import (
    _SEG_RE,
    _STILL_RE,
    CachedVideoAsset,
    VideoProxyService,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.hashing import short_digest

log = logging.getLogger(__name__)

_KEPT_PER_SEGMENT = 8
_STALE_PART_SEC = 60 * 60.0
_RETRY_FAILED_SEC = 60.0
_LOCKS_GUARD = threading.Lock()
_LOCKS: dict[str, threading.Lock] = {}
_RENDER_SLOTS = threading.BoundedSemaphore(2)
_FAILED_AT: dict[str, float] = {}


class PreviewNotCutError(CodedValueError):
    """A preview has to be cut to what the show plays before it can be sent."""

    def __init__(self) -> None:
        super().__init__("This preview is not cut yet.", code="preview_not_cut")


def played_picture_asset(
    previews: VideoProxyService,
    plan: PicturePlan,
    quick_fp: str,
    asset_key: str,
    *,
    cut: bool = True,
) -> CachedVideoAsset:
    """The file of *asset_key* with only what the show plays of it.

    One that has to be cut for that takes seconds. Without *cut* it is refused with
    ``PreviewNotCutError`` instead.
    """
    asset = previews.resolve_guest_review_picture_asset(quick_fp, asset_key)
    *folder, name = asset.asset_key.split("/")
    spans = played_spans(plan, quick_fp)
    spec = next(
        (
            spec
            for spec in PROXY_TIER_SPECS.values()
            if CACHE_BUCKET_RELPATHS[spec.cache_bucket] == tuple(folder)
        ),
        None,
    )
    pattern = _STILL_RE if spec is None else _SEG_RE
    match = pattern.fullmatch(name)
    if match is None:
        raise CodedValueError(f"asset not allowed for guest: {asset_key!r}", code="forbidden")
    number = int(match.group(1))
    if spec is None:
        if still_played(spans, number / 1000):
            return asset
        raise _unplayed()
    duration = next((file.duration_sec for file in plan.files.values() if file.fp == quick_fp), 0.0)
    lo = number * spec.segment_duration_sec
    length = min(spec.segment_duration_sec, duration - lo)
    local = segment_spans(spans, lo, lo + length)
    if not local:
        raise _unplayed()
    if is_whole(local, length):
        return asset
    return _held_asset(previews, asset, spec, quick_fp, local, cut=cut)


def _unplayed() -> CodedValueError:
    return CodedValueError("The show does not play this footage.", code="not_found")


def _held_asset(
    previews: VideoProxyService,
    asset: CachedVideoAsset,
    spec: ProxyTierSpec,
    quick_fp: str,
    local: tuple[Span, ...],
    *,
    cut: bool,
) -> CachedVideoAsset:
    try:
        size, mtime_ns = file_stamp(asset.path).content
        digest = played_digest(short_digest(f"{size}:{mtime_ns}"), local)
        dest = _played_path(previews, quick_fp, spec, f"{asset.path.stem}-{digest}.mp4")
        if not dest.is_file():
            if not cut:
                raise PreviewNotCutError
            with _LOCKS_GUARD:
                lock = _LOCKS.setdefault(str(dest), threading.Lock())
            with lock:
                if not dest.is_file():
                    _render_once(previews, asset.path, dest, spec, local)
                    _prune(dest, asset.path.stem)
        length = dest.stat().st_size
    except OSError as exc:
        log.warning("Could not serve a cut preview: %s", exc)
        raise _unplayed() from exc
    return CachedVideoAsset(dest, asset.media_type, asset.asset_key, length)


def _render_once(
    previews: VideoProxyService,
    source: Path,
    dest: Path,
    spec: ProxyTierSpec,
    local: tuple[Span, ...],
) -> None:
    failed_at = _FAILED_AT.get(str(dest))
    if failed_at is not None and time.monotonic() - failed_at < _RETRY_FAILED_SEC:
        raise _unplayed()
    with _RENDER_SLOTS:
        try:
            failure = _render(previews, source, dest, spec, local)
        except (OSError, ValueError, KeyError, StopIteration) as exc:
            failure = repr(exc)
    if failure is not None:
        _FAILED_AT[str(dest)] = time.monotonic()
        log.warning("Could not cut a preview to what plays: %s", failure)
        raise _unplayed()


def _played_path(
    previews: VideoProxyService, quick_fp: str, spec: ProxyTierSpec, name: str
) -> Path:
    loc = link_location(previews.cache_location(), quick_fp)
    folder = (
        resolve_cache_bucket_path(
            loc.cache_root, quick_fp, spec.cache_bucket, workspace_root=loc.workspace_root
        )
        / "played"
    )
    folder.mkdir(exist_ok=True)
    if folder.is_symlink() or (folder / name).is_symlink():
        raise CodedValueError("refusing symlinked cache path", code="unsafe_video_cache_path")
    return folder / name


def _render(
    previews: VideoProxyService,
    source: Path,
    dest: Path,
    spec: ProxyTierSpec,
    local: tuple[Span, ...],
) -> str | None:
    engine, probe, runner = previews.encoding_tools()
    if probe.tier == "none":
        return "video_encoder_unavailable"
    video = next(
        stream
        for stream in engine.probe_video_json(source)["streams"]
        if stream.get("codec_type") == "video"
    )
    rate = parse_frame_rate(Fraction(video["r_frame_rate"]))
    frames = int(video["nb_frames"])
    temp = dest.with_name(f"part-{dest.stem}-{os.getpid()}-{threading.get_ident()}.mp4")
    argv = build_held_proxy_args(
        source,
        temp,
        tier=spec.tier,
        probe=probe,
        fps=rate,
        frames=frames,
        kept=kept_frames(local, rate.fps, frames),
        ffmpeg_bin=engine.ffmpeg,
    )
    _size, failure = _run_and_publish(runner, argv, temp, dest, spec.max_segment_bytes)
    return failure


def _mtime_ns(path: Path) -> int:
    try:
        return file_stamp(path).mtime_ns
    except OSError:
        return 0


def _prune(newest: Path, stem: str) -> None:
    older = sorted(
        (path for path in newest.parent.glob(f"{stem}-*.mp4") if path != newest),
        key=_mtime_ns,
        reverse=True,
    )
    before = (time.time() - _STALE_PART_SEC) * 1e9
    stale = [path for path in newest.parent.glob("part-*") if _mtime_ns(path) < before]
    for path in (*older[_KEPT_PER_SEGMENT - 1 :], *stale):
        with suppress(OSError):
            path.unlink(missing_ok=True)

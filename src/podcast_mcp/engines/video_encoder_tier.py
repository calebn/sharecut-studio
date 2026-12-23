"""Standalone FFmpeg H.264 video encoder tier probe (VID-02 / #6065).

Probes hardware encoders in platform preference order, then ``libopenh264``,
using bounded 1-frame smoke encodes via ``podcast_mcp.util.process.run``.
GPL encoders (such as ``libx264`` / ``libx265``) are never probed.
"""

from __future__ import annotations

import logging
import re
import shutil
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.util import host_platform, process
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from podcast_mcp.util.bounded_cache import BoundedCache
from podcast_mcp.util.hashing import sha256_file
from podcast_mcp.util.host_platform import Kernel

log = logging.getLogger(__name__)

EncoderTier = Literal["hw", "openh264", "none"]

_DARWIN_HW_CANDIDATES: tuple[str, ...] = ("h264_videotoolbox",)
_NT_HW_CANDIDATES: tuple[str, ...] = ("h264_mf", "h264_nvenc", "h264_qsv", "h264_amf")
_LINUX_HW_CANDIDATES: tuple[str, ...] = ("h264_nvenc", "h264_qsv", "h264_amf", "h264_vaapi")
DEFAULT_SW_CANDIDATES: tuple[str, ...] = ("libopenh264",)

_SMOKE_TIMEOUT_SEC = 10.0
_MAX_REASON_LEN = 160
_PATH_PREFIX_RE = re.compile(r"(?:[A-Za-z]:)?(?:[/\\][^/\\\s:;\"']+)+[/\\]([^/\\\s:;\"']+)")

_ENCODER_TIER_CACHE: BoundedCache[tuple[str, str], VideoEncoderProbe] = BoundedCache(maxsize=16)


def default_hw_candidates(kernel: Kernel | None = None) -> tuple[str, ...]:
    """Return ordered hardware H.264 encoder candidates for ``kernel``."""
    active = kernel if kernel is not None else host_platform.current().kernel
    if active == "darwin":
        return _DARWIN_HW_CANDIDATES
    if active == "nt":
        return _NT_HW_CANDIDATES
    return _LINUX_HW_CANDIDATES


@dataclass(frozen=True)
class VideoEncoderProbe:
    """Result of probing FFmpeg's usable H.264 encoder tier."""

    tier: EncoderTier
    encoder: str | None
    hw_status: str
    candidates_listed: tuple[str, ...]
    failed_candidates: tuple[tuple[str, str], ...]
    ffmpeg_sha256: str
    cached: bool = False
    #: Without libass an ffmpeg can't write captions or name titles into a video.
    draws_text: bool = True

    def summary(self) -> str:
        if self.tier == "hw" and self.encoder:
            return f"hw: {self.encoder}"
        if self.tier == "openh264" and self.encoder:
            return f"openh264: {self.encoder} ({self.hw_status})"
        return f"none ({self.hw_status})"

    def to_dict(self) -> dict[str, Any]:
        return {
            "tier": self.tier,
            "encoder": self.encoder,
            "hw_status": self.hw_status,
            "candidates_listed": list(self.candidates_listed),
            "failed_candidates": [
                {"encoder": encoder, "reason": reason} for encoder, reason in self.failed_candidates
            ],
            "ffmpeg_sha256": self.ffmpeg_sha256,
            "cached": self.cached,
            "draws_text": self.draws_text,
            "summary": self.summary(),
        }


def degraded_none_probe(
    *,
    ffmpeg_sha256: str = "",
    candidates_listed: tuple[str, ...] = (),
    failed_candidates: tuple[tuple[str, str], ...] = (),
    draws_text: bool = False,
) -> VideoEncoderProbe:
    """Return a clean ``none (hw: none)`` probe when FFmpeg or encoders are unavailable."""
    return VideoEncoderProbe(
        tier="none",
        encoder=None,
        hw_status="hw: none",
        candidates_listed=candidates_listed,
        failed_candidates=failed_candidates,
        ffmpeg_sha256=ffmpeg_sha256,
        cached=False,
        draws_text=draws_text,
    )


def _resolve_ffmpeg_path(command: str) -> Path | None:
    if not command or process.is_in_process_media_tool(command):
        return None
    direct = Path(command)
    if direct.is_file():
        return direct
    found = shutil.which(command)
    return Path(found) if found else None


def _hash_ffmpeg_binary(command: str) -> str:
    resolved = _resolve_ffmpeg_path(command)
    if resolved is None:
        return ""
    try:
        return sha256_file(resolved)
    except OSError:
        log.debug("Could not hash ffmpeg binary %s", resolved.name, exc_info=True)
        return ""


def _sanitize_reason(raw: str, *, returncode: int | None = None) -> str:
    lines = [" ".join(line.split()) for line in raw.splitlines() if line.strip()]
    text = lines[0] if lines else ""
    if not text:
        return f"exit code {returncode}" if returncode is not None else "smoke encode failed"
    text = _PATH_PREFIX_RE.sub(r"\1", text)
    if len(text) > _MAX_REASON_LEN:
        return text[: _MAX_REASON_LEN - 3] + "..."
    return text


def _smoke_encode(
    engine: FFmpegEngine, encoder: str, *, timeout_sec: float = _SMOKE_TIMEOUT_SEC
) -> str | None:
    """Run a 1-frame H.264 smoke encode. Returns None on success or a sanitized failure reason."""
    try:
        returncode, stderr_text = engine.smoke_encode_h264(encoder, timeout_sec=timeout_sec)
    except process.TimeoutExpired:
        return f"timed out after {timeout_sec:g}s"
    except OSError as exc:
        return _sanitize_reason(f"{type(exc).__name__}: {exc}")
    if returncode == 0:
        return None
    return _sanitize_reason(stderr_text, returncode=returncode)


def _probe_uncached(
    engine: FFmpegEngine,
    *,
    ffmpeg_sha256: str,
    hw_ladder: tuple[str, ...],
    sw_ladder: tuple[str, ...],
) -> tuple[VideoEncoderProbe, bool]:
    listed = engine.listed_encoders()
    if listed is None:
        return degraded_none_probe(ffmpeg_sha256=ffmpeg_sha256), False

    hw_listed = tuple(name for name in hw_ladder if name in listed)
    sw_listed = tuple(name for name in sw_ladder if name in listed)
    candidates_listed = (*hw_listed, *sw_listed)
    failed: list[tuple[str, str]] = []

    tiers: tuple[tuple[EncoderTier, tuple[str, ...]], ...] = (
        ("hw", hw_listed),
        ("openh264", sw_listed),
    )
    for tier_name, ladder in tiers:
        for encoder in ladder:
            reason = _smoke_encode(engine, encoder)
            if reason is None:
                return (
                    VideoEncoderProbe(
                        tier=tier_name,
                        encoder=encoder,
                        hw_status=f"hw: {encoder}" if tier_name == "hw" else "hw: none",
                        candidates_listed=candidates_listed,
                        failed_candidates=tuple(failed),
                        ffmpeg_sha256=ffmpeg_sha256,
                        cached=False,
                        draws_text=engine.draws_text(),
                    ),
                    True,
                )
            failed.append((encoder, reason))

    return (
        degraded_none_probe(
            ffmpeg_sha256=ffmpeg_sha256,
            candidates_listed=candidates_listed,
            failed_candidates=tuple(failed),
            draws_text=engine.draws_text(),
        ),
        True,
    )


def probe_video_encoder_tier(
    engine: FFmpegEngine | None = None,
    *,
    hw_candidates: Sequence[str] | None = None,
    sw_candidates: Sequence[str] | None = None,
) -> VideoEncoderProbe:
    """Probe and cache the usable H.264 encoder tier for ``engine``.

    Results are cached in-process by ``(ffmpeg_sha256, kernel)`` when using the
    default platform ladder and a readable FFmpeg binary.
    """
    if engine is None:
        try:
            engine = FFmpegEngine()
        except FFmpegPairResolutionError:
            return degraded_none_probe()

    if process.is_in_process_media_tool(engine.ffmpeg):
        return degraded_none_probe()

    kernel = host_platform.current().kernel
    use_cache = hw_candidates is None and sw_candidates is None
    hw_ladder = tuple(hw_candidates) if hw_candidates is not None else default_hw_candidates(kernel)
    sw_ladder = tuple(sw_candidates) if sw_candidates is not None else DEFAULT_SW_CANDIDATES
    ffmpeg_sha256 = _hash_ffmpeg_binary(engine.ffmpeg)

    if not use_cache or not ffmpeg_sha256:
        probe, _ = _probe_uncached(
            engine,
            ffmpeg_sha256=ffmpeg_sha256,
            hw_ladder=hw_ladder,
            sw_ladder=sw_ladder,
        )
        return probe

    cache_key = (ffmpeg_sha256, kernel)
    with _ENCODER_TIER_CACHE.lock:
        hit = _ENCODER_TIER_CACHE.get(cache_key)
        if hit is not None:
            return replace(hit, cached=True)
        probe, cacheable = _probe_uncached(
            engine,
            ffmpeg_sha256=ffmpeg_sha256,
            hw_ladder=hw_ladder,
            sw_ladder=sw_ladder,
        )
        if cacheable:
            _ENCODER_TIER_CACHE.put(cache_key, probe)
        return probe

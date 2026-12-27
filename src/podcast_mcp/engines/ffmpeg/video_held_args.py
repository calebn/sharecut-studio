from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from podcast_mcp.engines.ffmpeg._video_args_common import (
    _COMMON_HEAD,
    _int,
    _video_encoder_flags,
    resolve_safe_video_encoder,
    validate_cli_path,
)
from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe
from podcast_mcp.engines.video_export_presets import FrameRate
from podcast_mcp.engines.video_proxy_plan import PROXY_TIER_SPECS, ProxyTier


def build_held_proxy_args(
    segment_path: str | Path,
    output_path: str | Path,
    *,
    tier: ProxyTier,
    probe: VideoEncoderProbe,
    fps: FrameRate,
    frames: int,
    kept: Sequence[tuple[int, int]],
    ffmpeg_bin: str = "ffmpeg",
) -> tuple[str, ...]:
    src = validate_cli_path(segment_path, "segment_path")
    out = validate_cli_path(output_path, "output_path")
    bin_cmd = validate_cli_path(ffmpeg_bin, "ffmpeg_bin", allow_in_process_bin=True)
    spec = PROXY_TIER_SPECS[tier]
    encoder, enc_tier = resolve_safe_video_encoder(probe, codec="h264")
    count = _int(frames, "frames", minimum=1)
    wanted = "+".join(f"between(n\\,{first}\\,{stop - 1})" for first, stop in kept)
    held = (
        f"select={wanted},fps=fps={fps.ffmpeg_r()}:start_time=0,"
        f"tpad=stop_mode=clone:stop_duration={spec.segment_duration_sec:g}"
    )
    argv: list[str] = [bin_cmd, *_COMMON_HEAD, "-i", src, "-vf", held]
    argv.extend(["-frames:v", str(count)])
    argv.extend(
        _video_encoder_flags(
            encoder,
            enc_tier,
            bitrate_kbps=spec.target_bitrate_bps // 1000,
            maxrate_kbps=spec.maxrate_bps // 1000,
            gop_frames=max(1, round(fps.fps * spec.segment_duration_sec)),
            keyframe_interval_sec=spec.segment_duration_sec,
            profile="high" if enc_tier == "hw" else "constrained_baseline",
        )
    )
    argv.extend(["-an", "-movflags", "+faststart", out])
    return tuple(argv)

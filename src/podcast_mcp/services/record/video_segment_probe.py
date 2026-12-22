from __future__ import annotations

import json
import math
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from pathlib import Path

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.ffmpeg.probe import ProbeInvalidData
from podcast_mcp.engines.video_probe_parser import (
    parse_ffprobe_fraction,
    parse_video_probe_payload,
    video_stream_info_from_probe,
)
from podcast_mcp.models.video import MAX_FPS
from podcast_mcp.services.media import DownloadCancelled
from podcast_mcp.util.binaries import FFmpegPairResolutionError
from podcast_mcp.util.coded_error import CodedValueError

VIDEO_SEGMENT_MAX_SEC = 900.5
VIDEO_MAX_SIDE = 16384


class NotVideoError(Exception):
    pass


class ProbeUnavailableError(Exception):
    pass


class ProbeToolMissingError(Exception):
    pass


@dataclass(frozen=True)
class VideoSegmentFacts:
    width: int
    height: int
    fps_num: int
    fps_den: int
    duration_sec: float
    start_pts_sec: float
    codec: str

    @property
    def fps(self) -> float:
        return self.fps_num / self.fps_den

    def to_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_json(cls, raw: str) -> VideoSegmentFacts:
        data = json.loads(raw)
        return cls(
            width=int(data["width"]),
            height=int(data["height"]),
            fps_num=int(data["fps_num"]),
            fps_den=int(data["fps_den"]),
            duration_sec=float(data["duration_sec"]),
            start_pts_sec=float(data["start_pts_sec"]),
            codec=str(data["codec"]),
        )


def _positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _has_rate(stream: Mapping[str, object], key: str) -> bool:
    try:
        return parse_ffprobe_fraction(stream.get(key)) is not None
    except CodedValueError:
        return False


def _primary_video(payload: object) -> Mapping[str, object] | None:
    streams = payload.get("streams") if isinstance(payload, Mapping) else None
    if not isinstance(streams, list):
        return None
    for stream in streams:
        if not isinstance(stream, Mapping) or stream.get("codec_type") != "video":
            continue
        disposition = stream.get("disposition")
        if isinstance(disposition, Mapping) and disposition.get("attached_pic") == 1:
            continue
        return stream
    return None


def _payload_shows_not_video(payload: object) -> bool:
    stream = _primary_video(payload)
    return (
        stream is None
        or not stream.get("codec_name")
        or not _positive_int(stream.get("width"))
        or not _positive_int(stream.get("height"))
        or not (_has_rate(stream, "r_frame_rate") or _has_rate(stream, "avg_frame_rate"))
    )


def _scan_finds_no_video(
    engine: FFmpegEngine, path: Path, cancel: Callable[[], bool] | None
) -> bool:
    try:
        engine.video_packet_extent(path, cancel=cancel)
    except ProbeInvalidData:
        return True
    except (CodedValueError, FFmpegPairResolutionError):
        return False
    return False


def _check_cancel(cancel: Callable[[], bool] | None) -> None:
    if cancel is not None and cancel():
        raise DownloadCancelled("The probe was cancelled.")


def probe_staged_video(
    path: Path, *, cancel: Callable[[], bool] | None = None
) -> VideoSegmentFacts:
    try:
        engine = FFmpegEngine()
        payload = engine.probe_video_json(path)
    except FFmpegPairResolutionError as exc:
        raise ProbeToolMissingError from exc
    except ProbeInvalidData as exc:
        raise NotVideoError from exc
    except CodedValueError as exc:
        _check_cancel(cancel)
        raise ProbeUnavailableError from exc
    try:
        info = video_stream_info_from_probe(parse_video_probe_payload(payload))
    except CodedValueError as exc:
        if (
            exc.code == "unsupported_codec"
            or _payload_shows_not_video(payload)
            or _scan_finds_no_video(engine, path, cancel)
        ):
            raise NotVideoError from exc
        raise ProbeUnavailableError from exc
    if not 0 < info.width <= VIDEO_MAX_SIDE or not 0 < info.height <= VIDEO_MAX_SIDE:
        raise NotVideoError
    if info.fps_num <= 0 or info.fps_den <= 0 or info.fps_num > MAX_FPS * info.fps_den:
        raise NotVideoError
    _check_cancel(cancel)
    try:
        first, end = engine.video_packet_extent(path, cancel=cancel)
    except ProbeInvalidData as exc:
        raise NotVideoError from exc
    except FFmpegPairResolutionError as exc:
        raise ProbeToolMissingError from exc
    except CodedValueError as exc:
        _check_cancel(cancel)
        raise ProbeUnavailableError from exc
    length = end - first
    if not math.isfinite(first) or not math.isfinite(length):
        raise NotVideoError
    if length <= 0 or length > VIDEO_SEGMENT_MAX_SEC:
        raise NotVideoError
    return VideoSegmentFacts(
        width=info.width,
        height=info.height,
        fps_num=info.fps_num,
        fps_den=info.fps_den,
        duration_sec=length,
        start_pts_sec=first,
        codec=info.codec,
    )


__all__ = [
    "NotVideoError",
    "ProbeToolMissingError",
    "ProbeUnavailableError",
    "VideoSegmentFacts",
    "probe_staged_video",
]

"""Reusable bounded MCP AudioContent clip extraction with peak-safe boost."""

from __future__ import annotations

import base64
import math
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

import numpy as np
from typing_extensions import TypedDict

if TYPE_CHECKING:
    from mcp.types import AudioContent

from podcast_mcp.engines.align import load_mono_window
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.models import EpisodeProject, TrackRole
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.play import PlayRequest, PlayService
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.tracks import track_audio_path, track_has_audio
from podcast_mcp.util.wav import pcm_wav_header
from podcast_mcp.util.workspace_paths import raise_if_freed

MAX_AUDIO_CLIP_SEC = 6.0
DEFAULT_AUDIO_CLIP_SR = 16_000
MAX_AUDIO_CLIP_BYTES = 262_144
MIN_BOOST_DB = -24.0
MAX_BOOST_DB = 24.0
_PEAK_CEILING = 0.944  # -0.5 dBFS
_SOFT_KNEE = 0.85
_DURATION_EPS_SEC = 1e-6


class AudioClipSummary(TypedDict):
    """JSON-serializable clip metadata for accompanying TextContent payloads."""

    mime_type: str
    sample_rate: int
    duration_sec: float
    start_sec: float
    end_sec: float
    boost_db: float
    applied_gain_db: float
    clamped: bool
    peak_limited: bool
    bytes: int
    source_label: str


@dataclass(frozen=True, slots=True)
class BoundedAudioClip:
    """Bounded mono audio excerpt ready to attach as MCP ``AudioContent``."""

    data: bytes
    mime_type: str
    sample_rate: int
    duration_sec: float
    start_sec: float
    end_sec: float
    boost_db: float
    applied_gain_db: float
    clamped: bool
    peak_limited: bool
    source_label: str

    def summary(self) -> AudioClipSummary:
        """JSON-serializable clip metadata for accompanying TextContent payloads."""
        return {
            "mime_type": self.mime_type,
            "sample_rate": self.sample_rate,
            "duration_sec": round(self.duration_sec, 4),
            "start_sec": round(self.start_sec, 4),
            "end_sec": round(self.end_sec, 4),
            "boost_db": round(self.boost_db, 3),
            "applied_gain_db": round(self.applied_gain_db, 3),
            "clamped": self.clamped,
            "peak_limited": self.peak_limited,
            "bytes": len(self.data),
            "source_label": self.source_label,
        }


def to_mcp_audio_content(clip: BoundedAudioClip) -> AudioContent:
    """Wrap ``clip`` in a spec-compliant MCP ``AudioContent`` block."""
    from mcp.types import AudioContent

    return AudioContent(
        type="audio",
        data=base64.b64encode(clip.data).decode("ascii"),
        mime_type=clip.mime_type,
    )


def _validate_clip_args(
    start_sec: float,
    end_sec: float,
    *,
    timebase: str,
    max_duration_sec: float,
    boost_db: float,
    fmt: str,
    clamp_duration: bool,
) -> tuple[float, float, bool]:
    values = (start_sec, end_sec, max_duration_sec, boost_db)
    if not all(isinstance(v, int | float) and math.isfinite(float(v)) for v in values):
        raise CodedValueError(
            "Audio clip arguments must be finite numbers", code="invalid_arguments"
        )
    start = float(start_sec)
    end = float(end_sec)
    max_dur = float(max_duration_sec)
    boost = float(boost_db)
    if start < 0.0:
        raise CodedValueError("Audio clip start_sec must be >= 0", code="invalid_arguments")
    if end <= start:
        raise CodedValueError(
            "Audio clip end_sec must be after start_sec", code="invalid_arguments"
        )
    if max_dur <= 0.0 or max_dur > MAX_AUDIO_CLIP_SEC + _DURATION_EPS_SEC:
        raise CodedValueError(
            f"Audio clip max_duration_sec must be in (0, {MAX_AUDIO_CLIP_SEC:.1f}]",
            code="invalid_arguments",
        )
    if boost < MIN_BOOST_DB or boost > MAX_BOOST_DB:
        raise CodedValueError(
            f"Audio clip boost_db must be in [{MIN_BOOST_DB:.1f}, {MAX_BOOST_DB:.1f}]",
            code="invalid_arguments",
        )
    if timebase not in ("timeline", "source"):
        raise CodedValueError(
            f"Unsupported audio clip timebase {timebase!r}", code="invalid_arguments"
        )
    if fmt not in ("wav", "mp3"):
        raise CodedValueError(f"Unsupported audio clip format {fmt!r}", code="invalid_arguments")

    dur = end - start
    if dur > max_dur + _DURATION_EPS_SEC:
        if not clamp_duration:
            raise CodedValueError(
                f"Audio clip duration {dur:.2f}s exceeds {max_dur:.1f}s limit",
                code="invalid_arguments",
            )
        mid = 0.5 * (start + end)
        start = max(0.0, mid - 0.5 * max_dur)
        end = start + max_dur
        return start, end, True
    return start, end, False


def _dialogue_audio_track_ids(project: EpisodeProject) -> list[str]:
    unmuted = [
        t.id
        for t in project.tracks
        if t.role == TrackRole.DIALOGUE and track_has_audio(project, t) and not t.muted
    ]
    if unmuted:
        return unmuted
    return [
        t.id for t in project.tracks if t.role == TrackRole.DIALOGUE and track_has_audio(project, t)
    ]


def _load_clip_samples(
    ws: ProjectWorkspace,
    start_sec: float,
    end_sec: float,
    *,
    track_id: str | None,
    timebase: Literal["timeline", "source"],
) -> tuple[np.ndarray, str]:
    duration = end_sec - start_sec
    if timebase == "source":
        if not track_id:
            raise CodedValueError(
                "track_id is required when timebase='source'", code="invalid_arguments"
            )
        track = ws.project.track_by_id(track_id)
        if track is None:
            raise CodedValueError(f"Unknown track_id: {track_id}", code="track_not_found")
        path = track_audio_path(ws.project, track_id)
        raise_if_freed(ws.project, path, f"track {track_id}")
        if path is None or not path.is_file():
            raise CodedValueError(
                f"Track {track_id} has no readable source audio", code="audio_unavailable"
            )
        samples = load_mono_window(
            path,
            start_sec=start_sec,
            duration_sec=duration,
            sample_rate=DEFAULT_AUDIO_CLIP_SR,
        )
        return np.asarray(samples, dtype=np.float32), f"source:{track_id}"

    play = PlayService(ws)
    if track_id is not None:
        result = play.play(
            PlayRequest(
                source=f"processed:{track_id}",
                start_sec=start_sec,
                end_sec=end_sec,
            ),
            dry_run=True,
            publish_audition=False,
        )
    else:
        tids = _dialogue_audio_track_ids(ws.project)
        if not tids:
            raise CodedValueError("No dialogue audio tracks available", code="audio_unavailable")
        if len(tids) == 1:
            result = play.play(
                PlayRequest(
                    source=f"processed:{tids[0]}",
                    start_sec=start_sec,
                    end_sec=end_sec,
                ),
                dry_run=True,
                publish_audition=False,
            )
        else:
            result = play.play_compose(
                tids,
                start_sec,
                end_sec,
                tier="processed",
                dry_run=True,
                publish_audition=False,
            )
    samples = load_mono_window(
        result.wav_path,
        start_sec=0.0,
        duration_sec=duration,
        sample_rate=DEFAULT_AUDIO_CLIP_SR,
    )
    return np.asarray(samples, dtype=np.float32), result.source_label


def _apply_boost_and_ceiling(
    samples: np.ndarray, boost_db: float
) -> tuple[np.ndarray, float, bool]:
    arr = np.asarray(samples, dtype=np.float32)
    arr = np.nan_to_num(arr, nan=0.0, posinf=_PEAK_CEILING, neginf=-_PEAK_CEILING)
    if arr.size == 0:
        return arr, 0.0, False
    rms_before = float(np.sqrt(np.mean(arr.astype(np.float64) ** 2)))
    scaled = arr if boost_db == 0.0 else arr * float(10.0 ** (boost_db / 20.0))
    peak = float(np.max(np.abs(scaled)))
    peak_limited = False
    if peak > _SOFT_KNEE:
        headroom = _PEAK_CEILING - _SOFT_KNEE
        abs_x = np.abs(scaled)
        over = abs_x > _SOFT_KNEE
        if np.any(over):
            peak_limited = peak > _PEAK_CEILING
            compressed = _SOFT_KNEE + headroom * np.tanh((abs_x[over] - _SOFT_KNEE) / headroom)
            out = scaled.copy()
            out[over] = np.sign(scaled[over]) * compressed
            scaled = out
    scaled = np.clip(scaled, -_PEAK_CEILING, _PEAK_CEILING)
    if not peak_limited:
        return scaled.astype(np.float32), float(boost_db), False
    rms_after = float(np.sqrt(np.mean(scaled.astype(np.float64) ** 2)))
    if rms_before > 1e-12 and rms_after > 1e-12:
        effective_gain = 20.0 * math.log10(rms_after / rms_before)
    else:
        effective_gain = float(boost_db)
    return scaled.astype(np.float32), effective_gain, True


def _encode_pcm16_wav(samples: np.ndarray, sample_rate: int) -> bytes:
    pcm = np.rint(np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
    pcm_bytes = pcm.tobytes()
    return pcm_wav_header(len(pcm_bytes), sample_rate=sample_rate, channels=1) + pcm_bytes


def _encode_mp3(samples: np.ndarray, sample_rate: int) -> bytes:
    wav_bytes = _encode_pcm16_wav(samples, sample_rate)
    with tempfile.TemporaryDirectory(prefix="sharecut-clip-") as tmpdir:
        wav_path = Path(tmpdir) / "clip.wav"
        mp3_path = Path(tmpdir) / "clip.mp3"
        wav_path.write_bytes(wav_bytes)
        FFmpegEngine().export_mp3(wav_path, mp3_path, bitrate_kbps=64)
        return mp3_path.read_bytes()


def encode_bounded_audio_clip(
    samples: np.ndarray,
    start_sec: float,
    end_sec: float,
    *,
    source_label: str,
    sample_rate: int = DEFAULT_AUDIO_CLIP_SR,
    boost_db: float = 0.0,
    fmt: Literal["wav", "mp3"] = "wav",
    clamped: bool = False,
) -> BoundedAudioClip:
    """Encode an in-memory mono sample array into a bounded WAV/MP3 ``BoundedAudioClip``."""
    if (
        not math.isfinite(float(boost_db))
        or float(boost_db) < MIN_BOOST_DB
        or float(boost_db) > MAX_BOOST_DB
    ):
        raise CodedValueError(
            f"Audio clip boost_db must be in [{MIN_BOOST_DB:.1f}, {MAX_BOOST_DB:.1f}]",
            code="invalid_arguments",
        )
    if fmt not in ("wav", "mp3"):
        raise CodedValueError(f"Unsupported audio clip format {fmt!r}", code="invalid_arguments")
    if sample_rate <= 0:
        raise CodedValueError("Audio clip sample_rate must be > 0", code="invalid_arguments")
    start = float(start_sec)
    end = float(end_sec)
    if start < 0.0 or end <= start:
        raise CodedValueError(
            "Audio clip requires 0 <= start_sec < end_sec", code="invalid_arguments"
        )
    if end - start > MAX_AUDIO_CLIP_SEC + _DURATION_EPS_SEC:
        raise CodedValueError(
            f"Audio clip duration {end - start:.2f}s exceeds {MAX_AUDIO_CLIP_SEC:.1f}s limit",
            code="invalid_arguments",
        )
    arr = np.asarray(samples, dtype=np.float32).reshape(-1)
    expected_samples = max(1, round((end - start) * sample_rate))
    if arr.size > expected_samples:
        arr = arr[:expected_samples]
    processed, applied_gain_db, peak_limited = _apply_boost_and_ceiling(arr, float(boost_db))
    if fmt == "mp3":
        data = _encode_mp3(processed, sample_rate)
        mime_type = "audio/mpeg"
    else:
        data = _encode_pcm16_wav(processed, sample_rate)
        mime_type = "audio/wav"
    if len(data) > MAX_AUDIO_CLIP_BYTES:
        raise CodedValueError(
            f"Encoded audio clip ({len(data)} bytes) exceeds {MAX_AUDIO_CLIP_BYTES} byte limit",
            code="audio_clip_too_large",
        )
    actual_dur = processed.size / sample_rate if processed.size else (end - start)
    return BoundedAudioClip(
        data=data,
        mime_type=mime_type,
        sample_rate=sample_rate,
        duration_sec=actual_dur,
        start_sec=start,
        end_sec=end,
        boost_db=float(boost_db),
        applied_gain_db=applied_gain_db,
        clamped=clamped,
        peak_limited=peak_limited,
        source_label=source_label,
    )


def extract_bounded_audio_clip(
    ws: ProjectWorkspace,
    start_sec: float,
    end_sec: float,
    *,
    track_id: str | None = None,
    timebase: Literal["timeline", "source"] = "timeline",
    max_duration_sec: float = MAX_AUDIO_CLIP_SEC,
    boost_db: float = 0.0,
    fmt: Literal["wav", "mp3"] = "wav",
    clamp_duration: bool = False,
) -> BoundedAudioClip:
    """Extract a bounded mono audio clip (<= 6.0 s, <= 256 KiB) with peak-safe boost."""
    start, end, clamped = _validate_clip_args(
        start_sec,
        end_sec,
        timebase=timebase,
        max_duration_sec=max_duration_sec,
        boost_db=boost_db,
        fmt=fmt,
        clamp_duration=clamp_duration,
    )
    samples, source_label = _load_clip_samples(ws, start, end, track_id=track_id, timebase=timebase)
    return encode_bounded_audio_clip(
        samples,
        start,
        end,
        source_label=source_label,
        sample_rate=DEFAULT_AUDIO_CLIP_SR,
        boost_db=boost_db,
        fmt=fmt,
        clamped=clamped,
    )

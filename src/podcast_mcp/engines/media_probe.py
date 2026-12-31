from __future__ import annotations

import logging
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from functools import lru_cache
from math import isfinite
from pathlib import Path

from podcast_mcp.engines.ffmpeg import AudioProbe, FFmpegEngine, LateMpegAudioError
from podcast_mcp.util.batch_scope import scoped_by_file
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.process import CalledProcessError, TimeoutExpired
from podcast_mcp.util.project_state import FileRevision, file_revision
from podcast_mcp.util.wav import pcm_wav_probe_info

log = logging.getLogger(__name__)
MEDIA_PROBE_CACHE_SIZE = 1024
_DEFAULT_FFMPEG_PROBE = FFmpegEngine.probe
_PROBE_LOCKS_GUARD = threading.Lock()
_PROBE_INFLIGHT: dict[tuple[str, FileRevision], tuple[threading.Lock, int]] = {}


def _probe_pcm_wave(path: Path) -> AudioProbe | None:
    if FFmpegEngine.probe is not _DEFAULT_FFMPEG_PROBE:
        return None
    pcm = pcm_wav_probe_info(path)
    if pcm is None:
        return None
    duration_sec, sample_rate, channels, sample_fmt = pcm
    return AudioProbe(
        duration_sec=duration_sec,
        sample_rate=sample_rate,
        channels=channels,
        audio_start_sec=0.0,
        rebases_audio_reads=False,
        duration_estimated=False,
        audio_duration_sec=duration_sec,
        sample_fmt=sample_fmt,
        names_speakers=False,
        audio_stream_count=1,
        legacy_default_audio_index=0,
        scan_timed_out=False,
    )


@lru_cache(maxsize=MEDIA_PROBE_CACHE_SIZE)
def _cached_media_probe(path: str, revision: FileRevision) -> AudioProbe:
    del revision
    pcm_probe = _probe_pcm_wave(Path(path))
    if pcm_probe is not None:
        return pcm_probe
    return FFmpegEngine().probe(Path(path))


def _cached_media_probe_single_flight(path: str, revision: FileRevision) -> AudioProbe:
    key = (path, revision)
    with _PROBE_LOCKS_GUARD:
        entry = _PROBE_INFLIGHT.get(key)
        if entry is None:
            lock = threading.Lock()
            _PROBE_INFLIGHT[key] = (lock, 1)
        else:
            lock, waiters = entry
            _PROBE_INFLIGHT[key] = (lock, waiters + 1)
    try:
        with lock:
            return _cached_media_probe(path, revision)
    finally:
        with _PROBE_LOCKS_GUARD:
            current = _PROBE_INFLIGHT.get(key)
            if current is not None:
                cur_lock, waiters = current
                if waiters <= 1:
                    _PROBE_INFLIGHT.pop(key, None)
                else:
                    _PROBE_INFLIGHT[key] = (cur_lock, waiters - 1)


def probe_media(path: Path) -> AudioProbe | None:
    """Read probe metadata, or None for missing/unreadable media.

    Successful probes share a bounded process-local file-revision cache. Failed
    probes are retried on later calls. Copies keep callers from changing cached
    metadata. Same-stat media replacements remain outside this cache contract.
    """
    if not path.is_file():
        return None
    try:
        resolved = path.resolve()
        return replace(_cached_media_probe_single_flight(str(resolved), file_revision(resolved)))
    except Exception as exc:
        log.debug("probe failed for %s: %s", path, exc)
        return None


@contextmanager
def unplayable_told(path: Path) -> Iterator[None]:
    """Name *path* in a plain refusal where FFprobe can't read it as audio."""
    try:
        yield
    except TimeoutExpired as exc:
        log.info("FFprobe took too long to read %s", path.name, exc_info=True)
        raise CodedValueError(
            f"{path.name} took too long to read. Check that its drive is connected and awake, "
            "then try again.",
            code="audio_read_timeout",
        ) from exc
    except CalledProcessError as exc:
        # FFprobe's own error names the whole path; it stays in the log and the cause.
        log.info("FFprobe could not read %s", path.name, exc_info=True)
        raise CodedValueError(
            f"{path.name} is not a playable audio file.", code="invalid_audio"
        ) from exc


def _is_riff_wave(path: Path) -> bool:
    try:
        with path.open("rb") as stream:
            head = stream.read(12)
    except OSError:
        return False
    return head[:4] in (b"RIFF", b"RF64") and head[8:12] == b"WAVE"


def _is_wave_in_batch(path: Path) -> bool:
    """:func:`_is_riff_wave`, read once per file revision in a batch scope."""
    try:
        return scoped_by_file("is_riff_wave", path, None, lambda: _is_riff_wave(path))
    except OSError:
        return _is_riff_wave(path)


def audio_start_sec(path: Path) -> float:
    """How far ``path``'s first audio sample sits past its container start, from the probe cache."""
    # A WAV has no container start to lag behind, and its render path must not spawn a probe.
    if _is_wave_in_batch(path):
        return 0.0
    info = probe_media(path)
    if info is None:
        if not path.exists():
            raise CodedValueError(
                f"The recording {path.name} is missing, so it can't be played or mixed. "
                "Put it back where it was, or give the track another file.",
                code="missing_media",
            )
        raise CodedValueError(f"cannot probe {path.name} for its audio start", code="invalid_audio")
    if info.rebases_audio_reads:
        raise LateMpegAudioError
    return info.audio_start_sec


def several_audio_streams(info: AudioProbe | None) -> bool:
    """True when the probe found more than one audio stream; an absent probe found none."""
    return info is not None and info.audio_stream_count > 1


def has_several_audio_streams(path: Path) -> bool:
    """True when ``path`` holds more than one audio stream; RIFF/RF64 WAVE and unprobeable media hold none."""
    # RIFF/RF64 WAVE only ever holds one PCM audio stream; skip spawning ffprobe.
    if _is_wave_in_batch(path):
        return False
    return several_audio_streams(probe_media(path))


def probe_first_audio_duration_sec(path: Path) -> float | None:
    """Declared first-audio extent, refusing unknown, estimated or multistream media.

    No container duration substitutes for the selected audio's declared extent.
    This check does not certify continuous or decodable PCM throughout the file.
    """
    info = probe_media(path)
    if info is None or info.duration_estimated or info.audio_stream_count != 1:
        return None
    duration = info.audio_duration_sec
    return duration if duration is not None and isfinite(duration) and duration > 0 else None

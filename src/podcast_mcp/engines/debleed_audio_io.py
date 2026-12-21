"""WAV I/O, attenuated-span extraction, and bleed-restore blending for pre-compression de-bleed."""

from __future__ import annotations

import contextlib
import math
import wave
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np

from podcast_mcp.engines.debleed_samples import Samples, iter_spans
from podcast_mcp.engines.ffmpeg.decode import PCM_STREAM_CHUNK_FRAMES
from podcast_mcp.engines.media_probe import probe_media
from podcast_mcp.engines.ungated_audio import mono_chunks
from podcast_mcp.models import DebleedSpan
from podcast_mcp.util.atomic_file import atomic_write
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.pcm_stream import SequentialWindowReader
from podcast_mcp.util.wav import open_wav, pcm_wav_header

_DEFAULT_SAMPLE_RATE = 48000
_SPAN_FRAME_SEC = 0.02
_SPAN_MIN_DEPTH_DB = 6.0
_SPAN_MERGE_GAP_SEC = 0.16
_SPAN_MIN_DURATION_SEC = 0.10
_RESTORE_FADE_SEC = 0.02
_NUM_GUARD = 1e-12
_CHUNK_SAMPLES = 1 << 20


def max_abs_change(raw: Samples, processed: Samples) -> float:
    """Largest ``|processed - raw|`` over the common length; NaN anywhere makes it NaN."""
    n = min(raw.size, processed.size)
    peak = 0.0
    for lo, hi in iter_spans(n, _CHUNK_SAMPLES):
        diff = np.abs(processed[lo:hi].astype(np.float64) - raw[lo:hi].astype(np.float64))
        peak = float(np.maximum(peak, np.max(diff)))
    return peak


def extract_attenuated_spans(
    raw: Samples,
    processed: Samples,
    sample_rate: int,
    *,
    min_depth_db: float = _SPAN_MIN_DEPTH_DB,
    merge_gap_sec: float = _SPAN_MERGE_GAP_SEC,
    min_duration_sec: float = _SPAN_MIN_DURATION_SEC,
) -> tuple[list[DebleedSpan], float]:
    """Detect source-clock spans attenuated by at least ``min_depth_db`` and median depth."""
    n = min(raw.size, processed.size)
    hop = max(1, round(sample_rate * _SPAN_FRAME_SEC))
    if n < hop or sample_rate <= 0:
        return [], 0.0
    n_frames = n // hop
    raw_rms = np.empty(n_frames, dtype=np.float64)
    proc_rms = np.empty(n_frames, dtype=np.float64)
    for f_lo, f_hi in iter_spans(n_frames, max(1, _CHUNK_SAMPLES // hop)):
        for src, rms in ((raw, raw_rms), (processed, proc_rms)):
            frames = src[f_lo * hop : f_hi * hop].astype(np.float64).reshape(f_hi - f_lo, hop)
            rms[f_lo:f_hi] = np.sqrt(np.mean(frames * frames, axis=1))
    peak_rms = float(np.percentile(raw_rms, 95.0)) if raw_rms.size else 0.0
    if peak_rms <= _NUM_GUARD:
        return [], 0.0
    # Ignore pure silence frames far below active audio.
    audible = raw_rms >= peak_rms * 0.005
    drop_db = np.zeros(n_frames, dtype=np.float64)
    drop_db[audible] = 20.0 * np.log10(
        np.maximum(raw_rms[audible], _NUM_GUARD) / np.maximum(proc_rms[audible], _NUM_GUARD)
    )
    active = audible & (drop_db >= min_depth_db)
    if not np.any(active):
        return [], 0.0

    raw_runs: list[tuple[int, int]] = []
    in_run = False
    start_idx = 0
    for idx, flag in enumerate(active):
        if flag and not in_run:
            start_idx = idx
            in_run = True
        elif not flag and in_run:
            raw_runs.append((start_idx, idx))
            in_run = False
    if in_run:
        raw_runs.append((start_idx, n_frames))

    gap_frames = max(0, round(merge_gap_sec / _SPAN_FRAME_SEC))
    merged: list[tuple[int, int]] = []
    for a, b in raw_runs:
        if merged and a - merged[-1][1] <= gap_frames:
            merged[-1] = (merged[-1][0], b)
        else:
            merged.append((a, b))

    spans: list[DebleedSpan] = []
    depths: list[float] = []
    for a, b in merged:
        start_s = round(a * _SPAN_FRAME_SEC, 4)
        end_s = round(min(b * _SPAN_FRAME_SEC, n / sample_rate), 4)
        if end_s - start_s < min_duration_sec:
            continue
        depth = float(np.median(drop_db[a:b]))
        if depth >= min_depth_db:
            spans.append(DebleedSpan(start_s=start_s, end_s=end_s, depth_db=round(depth, 2)))
            depths.append(depth)
    median_depth = round(float(np.median(depths)), 2) if depths else 0.0
    return spans, median_depth


def _pcm16_bytes(samples: np.ndarray) -> bytes:
    arr = np.asarray(samples)
    if arr.dtype == np.int16:
        return arr.astype("<i2", copy=False).tobytes()
    clipped = np.clip(np.asarray(arr, dtype=np.float64), -1.0, 1.0)
    return np.round(clipped * 32767.0).astype("<i2").tobytes()


def write_pcm16_mono_wav(path: Path, samples: Samples, sample_rate: int) -> None:
    """Write mono floating audio as PCM16 WAV atomically, one chunk at a time."""
    header = pcm_wav_header(samples.size * 2, sample_rate=sample_rate, channels=1)

    def _write(handle: Any) -> None:
        handle.write(header)
        for lo, hi in iter_spans(samples.size, _CHUNK_SAMPLES):
            handle.write(_pcm16_bytes(samples[lo:hi]))

    atomic_write(path, _write)


def _pcm16_wav_shape(path: Path) -> tuple[int, int, int] | None:
    """``(sample_rate, channels, frames)`` of a PCM16 WAV, or ``None`` for anything else.

    Frames are counted by reading them: a cut-off file, or a RIFF or data size that is wrong,
    holds fewer than its header says. A payload that ends inside a frame is ``None``.
    """
    try:
        with open_wav(path) as wav:
            if wav.getsampwidth() != 2 or wav.getcomptype() != "NONE":
                return None
            declared = wav.getnframes()
            size = sum(
                len(wav.readframes(min(PCM_STREAM_CHUNK_FRAMES, declared - at)))
                for at in range(0, declared, PCM_STREAM_CHUNK_FRAMES)
            )
            frames, partial = divmod(size, 2 * wav.getnchannels())
            return None if partial else (wav.getframerate(), wav.getnchannels(), frames)
    except (OSError, wave.Error, EOFError, ValueError):
        return None


def _read_pcm16_frames(wav: wave.Wave_read, first: int, count: int) -> np.ndarray:
    wav.setpos(first)
    data = wav.readframes(count)
    if len(data) != count * 2 * wav.getnchannels():
        raise _audio_changed()
    return np.frombuffer(data, dtype="<i2").reshape(count, -1)


def _audio_changed() -> CodedValueError:
    return CodedValueError("audio changed while it was being read", code="audio_changed_while_read")


def _restore_mask(
    first: int,
    count: int,
    total: int,
    sample_rate: int,
    restore_regions: Sequence[tuple[float, float]],
    fade_sec: float,
) -> np.ndarray:
    """Samples ``[first, first + count)`` of the restore mask over ``total`` samples."""
    mask = np.zeros(count, dtype=np.float64)
    end = first + count
    fade_n = max(0, round(fade_sec * sample_rate))
    for start_s, end_s in restore_regions:
        lo = max(0, min(total, round(start_s * sample_rate)))
        hi = max(lo, min(total, round(end_s * sample_rate)))
        if hi <= lo:
            continue
        a, b = max(lo, first), min(hi, end)
        if b <= a:
            continue
        w = min(fade_n, (hi - lo) // 2)
        region_w = np.ones(b - a, dtype=np.float64)
        if w > 0:
            ramp = 0.5 - 0.5 * np.cos(np.linspace(0.0, math.pi, w))
            idx = np.arange(a - lo, b - lo)
            head = idx < w
            region_w[head] = ramp[idx[head]]
            tail = idx >= (hi - lo) - w
            region_w[tail] = ramp[::-1][idx[tail] - ((hi - lo) - w)]
        part = mask[a - first : b - first]
        np.maximum(part, region_w, out=part)
    return mask


def _sample_count(path: Path, sample_rate: int) -> int:
    with contextlib.closing(mono_chunks(path, sample_rate=sample_rate)) as chunks:
        return sum(chunk.size for chunk in chunks)


def _write_restored_stream(
    debleed: Path,
    raw: Path,
    restore_regions: Sequence[tuple[float, float]],
    out: Path,
    *,
    sample_rate: int,
    fade_sec: float,
) -> None:
    total = min(_sample_count(debleed, sample_rate), _sample_count(raw, sample_rate))
    header = pcm_wav_header(total * 2, sample_rate=sample_rate, channels=1)

    def _write(handle: Any) -> None:
        handle.write(header)
        with (
            contextlib.closing(
                SequentialWindowReader(mono_chunks(debleed, sample_rate=sample_rate), sample_rate)
            ) as deb_reader,
            contextlib.closing(
                SequentialWindowReader(mono_chunks(raw, sample_rate=sample_rate), sample_rate)
            ) as raw_reader,
        ):
            for at in range(0, total, PCM_STREAM_CHUNK_FRAMES):
                end = min(at + PCM_STREAM_CHUNK_FRAMES, total)
                deb, _ = deb_reader.window_samples(at, end)
                src, _ = raw_reader.window_samples(at, end)
                if deb.size != end - at or src.size != end - at:
                    raise _audio_changed()
                mask = _restore_mask(at, end - at, total, sample_rate, restore_regions, fade_sec)
                handle.write(
                    _pcm16_bytes(
                        deb.astype(np.float64) * (1.0 - mask) + src.astype(np.float64) * mask
                    )
                )

    atomic_write(out, _write)


def _write_restored_pcm16(
    debleed: Path,
    raw: Path,
    restore_regions: Sequence[tuple[float, float]],
    out: Path,
    *,
    sample_rate: int,
    channels: int,
    frames: int,
    fade_sec: float,
) -> None:
    """Blend two PCM16 WAVs a block at a time; samples outside the regions are copied as they are."""
    header = pcm_wav_header(frames * channels * 2, sample_rate=sample_rate, channels=channels)

    def _write(handle: Any) -> None:
        handle.write(header)
        with open_wav(debleed) as deb_wav, open_wav(raw) as raw_wav:
            for at in range(0, frames, PCM_STREAM_CHUNK_FRAMES):
                count = min(PCM_STREAM_CHUNK_FRAMES, frames - at)
                block = _read_pcm16_frames(deb_wav, at, count)
                mask = _restore_mask(at, count, frames, sample_rate, restore_regions, fade_sec)
                hit = mask > 0.0
                if np.any(hit):
                    weight = mask[hit, None]
                    src = _read_pcm16_frames(raw_wav, at, count)
                    mixed = block[hit] * (1.0 - weight) + src[hit] * weight
                    block = block.copy()
                    block[hit] = np.clip(np.rint(mixed), -32768, 32767).astype("<i2")
                handle.write(block.tobytes())

    atomic_write(out, _write)


def write_restored_debleed_wav(
    debleed_path: Path,
    raw_path: Path,
    restore_regions: Sequence[tuple[float, float]],
    out_path: Path,
    *,
    fade_sec: float = _RESTORE_FADE_SEC,
) -> Path:
    """Blend raw source audio back over ``restore_regions`` on top of ``debleed_path``."""
    deb_shape = _pcm16_wav_shape(debleed_path)
    raw_shape = _pcm16_wav_shape(raw_path)
    if deb_shape is not None and raw_shape is not None and deb_shape[:2] == raw_shape[:2]:
        rate, channels, deb_frames = deb_shape
        frames = min(deb_frames, raw_shape[2])
        _write_restored_pcm16(
            debleed_path,
            raw_path,
            restore_regions if frames else (),
            out_path,
            sample_rate=rate,
            channels=channels,
            frames=frames or deb_frames,
            fade_sec=fade_sec,
        )
        return out_path

    info = probe_media(debleed_path)
    sr = info.sample_rate if info is not None and info.sample_rate else _DEFAULT_SAMPLE_RATE
    _write_restored_stream(
        debleed_path, raw_path, restore_regions, out_path, sample_rate=sr, fade_sec=fade_sec
    )
    return out_path

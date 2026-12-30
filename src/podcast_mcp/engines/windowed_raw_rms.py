"""Bounded 8 kHz window readers for unchained tracks and raw clip layouts."""

from __future__ import annotations

import math
import wave
from collections.abc import Mapping, Sequence
from pathlib import Path

import numpy as np

from podcast_mcp.engines.level_profile import LevelProfile
from podcast_mcp.engines.pcm_cache import RMS_SAMPLE_RATE
from podcast_mcp.engines.sample_grid import Piece, PieceCells, lay_out
from podcast_mcp.engines.session_timeline import TimelineClipSpan
from podcast_mcp.engines.ungated_audio import held_mono_full
from podcast_mcp.engines.windowed_rms import (
    TimelineWindow,
    WindowedTrackRmsCache,
    windowed_recording_rms_cache,
)
from podcast_mcp.models import ClipJoinMode
from podcast_mcp.util.batch_scope import scoped_by_file, snapshot
from podcast_mcp.util.wav import open_wav

_RAW_WINDOW_SLACK = 4


def untouched_recording_spans(
    spans: Sequence[TimelineClipSpan],
    expected_samples: int,
    *,
    sample_rate: int = RMS_SAMPLE_RATE,
    require_plain_clips: bool = False,
) -> tuple[bool, str | None]:
    """Return ``(True, source_id)`` when ``spans`` contiguously tile ``[0, expected_samples]``.

    Requires zero removed audio, zero overlaps, ``clip.timing is None``, ``time_scale == 1.0``,
    ``timeline_start == source_start``, ``timeline_end == source_end``, contiguous edges on both
    the clock and ``sample_rate`` grid, one ``source_id``, and exact end sample count. With
    ``require_plain_clips=True``, also rejects fades, clip gain, mute regions, bleed restore,
    and crossfade join mode.
    """
    if expected_samples <= 0:
        return False, None
    if not spans:
        return True, None
    ordered = sorted(spans, key=lambda span: float(span.timeline_start))
    source_id = ordered[0].clip.source_id
    prev_end = 0.0
    prev_sample = 0
    for span in ordered:
        clip = span.clip
        tl_start = float(span.timeline_start)
        tl_end = float(span.timeline_end)
        src_start = float(span.source_start)
        src_end = float(span.source_end)
        if (
            clip.source_id != source_id
            or clip.timing is not None
            or clip.time_scale != 1.0
            or src_end <= src_start
            or tl_start != src_start
            or tl_end != src_end
            or abs(src_start - prev_end) > 1e-6
            or round(src_start * sample_rate) != prev_sample
        ):
            return False, None
        if require_plain_clips and (
            clip.fade_in_ms != 0
            or clip.fade_out_ms != 0
            or clip.gain_db != 0.0
            or clip.mute_regions
            or clip.bleed_restore is not None
            or clip.join_in_mode == ClipJoinMode.CROSSFADE
        ):
            return False, None
        prev_end = src_end
        prev_sample = round(src_end * sample_rate)
    if prev_sample != expected_samples:
        return False, None
    return True, source_id


def wav_non_native_info(path: Path, sample_rate: int) -> tuple[int, int] | None:
    """``(framerate, nframes)`` when ``path`` is a readable PCM WAV not already at ``sample_rate``."""
    if path.suffix.lower() != ".wav":
        return None

    def compute() -> tuple[int, int] | None:
        try:
            with open_wav(path) as wf:
                in_rate = int(wf.getframerate() or 0)
                nframes = int(wf.getnframes() or 0)
        except (OSError, EOFError, wave.Error):
            return None
        if in_rate <= 0 or in_rate == sample_rate or nframes <= 0:
            return None
        return in_rate, nframes

    try:
        return scoped_by_file("wav_non_native_info", path, sample_rate, compute)
    except OSError:
        return None


def windowed_wav_cache(
    path: Path, start_sec: float, end_sec: float, profile: LevelProfile
) -> WindowedTrackRmsCache | None:
    """Bounded ``WindowedTrackRmsCache`` of a non-native-rate PCM WAV at ``RMS_SAMPLE_RATE``."""
    if wav_non_native_info(path, RMS_SAMPLE_RATE) is None:
        return None
    return windowed_recording_rms_cache(
        path,
        start_sec,
        end_sec,
        sample_rate=RMS_SAMPLE_RATE,
        profile=lambda: profile,
        slack_samples=_RAW_WINDOW_SLACK,
    )


def _read_raw_window_slice(
    path: Path,
    first: int,
    stop: int,
    profile: LevelProfile,
    *,
    held: np.ndarray | None = None,
    held_checked: bool = False,
    non_native_checked: bool = False,
) -> tuple[np.ndarray, int] | None:
    resolved_held = held if held_checked else held_mono_full(path, sample_rate=RMS_SAMPLE_RATE)
    if resolved_held is not None:
        total = resolved_held.shape[0]
        if first < 0 or stop > total:
            return None
        return resolved_held[first:stop], total
    if not non_native_checked and wav_non_native_info(path, RMS_SAMPLE_RATE) is None:
        return None
    cached = windowed_recording_rms_cache(
        path,
        first / RMS_SAMPLE_RATE,
        stop / RMS_SAMPLE_RATE,
        sample_rate=RMS_SAMPLE_RATE,
        profile=lambda: profile,
        slack_samples=_RAW_WINDOW_SLACK,
    )
    if cached is None or first < cached.first_index or stop > cached.first_index + cached.held.size:
        return None
    return cached.held[first - cached.first_index : stop - cached.first_index], cached.total_size


_DEFAULT_READ_RAW_WINDOW_SLICE = _read_raw_window_slice


def _cell_source_slice(cell: PieceCells, k0: int, k1: int) -> tuple[int, int]:
    if cell.scale == 1.0 or cell.count == cell.source_count:
        return cell.first + (k0 - cell.dest), cell.first + (k1 - cell.dest)
    at = np.linspace(0.0, cell.source_count - 1, cell.count) if cell.count > 1 else np.zeros(1)
    at_sub = at[k0 - cell.dest : k1 - cell.dest]
    need0 = math.floor(float(at_sub[0]))
    need1 = min(cell.source_count, math.ceil(float(at_sub[-1])) + 1)
    return cell.first + need0, cell.first + need1


def _prewarm_source_windows(
    cells: Sequence[PieceCells],
    paths: Sequence[Path],
    first_idx: int,
    last_idx: int,
    held_by_path: Mapping[Path, np.ndarray | None],
    profile: LevelProfile,
) -> None:
    if snapshot()[0] is None or _read_raw_window_slice is not _DEFAULT_READ_RAW_WINDOW_SLICE:
        return
    by_path: dict[Path, list[tuple[int, int]]] = {}
    for cell, path in zip(cells, paths, strict=True):
        if held_by_path[path] is not None or cell.count <= 0 or cell.source_count <= 0:
            continue
        if (ov := cell.clip_to(first_idx, last_idx)) is None:
            continue
        by_path.setdefault(path, []).append(_cell_source_slice(cell, ov[0], ov[1]))
    for path, spans in by_path.items():
        if len(spans) < 2:
            continue
        spans.sort()
        lo, hi = spans[0]
        for s0, s1 in spans[1:]:
            if s0 <= hi + RMS_SAMPLE_RATE:
                if s1 > hi:
                    hi = s1
            else:
                windowed_recording_rms_cache(
                    path,
                    lo / RMS_SAMPLE_RATE,
                    hi / RMS_SAMPLE_RATE,
                    sample_rate=RMS_SAMPLE_RATE,
                    profile=lambda: profile,
                    slack_samples=_RAW_WINDOW_SLACK,
                )
                lo, hi = s0, s1
        windowed_recording_rms_cache(
            path,
            lo / RMS_SAMPLE_RATE,
            hi / RMS_SAMPLE_RATE,
            sample_rate=RMS_SAMPLE_RATE,
            profile=lambda: profile,
            slack_samples=_RAW_WINDOW_SLACK,
        )


def _slice_held_window(
    held: np.ndarray, window: TimelineWindow, profile: LevelProfile
) -> WindowedTrackRmsCache:
    total = held.shape[0]
    first_idx = max(
        0, min(total, math.floor(max(0.0, window.start_sec) * RMS_SAMPLE_RATE) - _RAW_WINDOW_SLACK)
    )
    last_idx = max(
        first_idx,
        min(total, math.ceil(max(0.0, window.end_sec) * RMS_SAMPLE_RATE) + _RAW_WINDOW_SLACK),
    )
    return WindowedTrackRmsCache(
        held[first_idx:last_idx].copy(),
        first_index=first_idx,
        total_size=total,
        sample_rate=RMS_SAMPLE_RATE,
        profile=profile,
    )


def _piece_cell_headers_valid(
    cells: Sequence[PieceCells],
    paths: Sequence[Path],
    *,
    held_by_path: dict[Path, np.ndarray | None] | None = None,
) -> bool:
    limits: dict[Path, int | None] = {}
    for cell, path in zip(cells, paths, strict=True):
        if path not in limits:
            held = held_mono_full(path, sample_rate=RMS_SAMPLE_RATE)
            if held_by_path is not None:
                held_by_path[path] = held
            if held is not None:
                limits[path] = None
                continue
            info = wav_non_native_info(path, RMS_SAMPLE_RATE)
            if info is None:
                return False
            in_rate, nframes = info
            limits[path] = math.ceil(nframes * RMS_SAMPLE_RATE / in_rate) + 8
        limit = limits[path]
        if limit is not None and cell.first + cell.source_count > limit:
            return False
    return True


def windowed_raw_track_cache(
    spans: Sequence[TimelineClipSpan],
    paths: list[Path],
    window: TimelineWindow,
    profile: LevelProfile,
) -> WindowedTrackRmsCache | None:
    """Bounded ``WindowedTrackRmsCache`` matching ``raw_samples_on_timeline`` bit for bit."""
    if not spans:
        path = paths[0]
        if (held := held_mono_full(path, sample_rate=RMS_SAMPLE_RATE)) is not None:
            return _slice_held_window(held, window, profile)
        return windowed_wav_cache(path, window.start_sec, window.end_sec, profile)

    if len(spans) > 1:
        starts = [float(span.timeline_start) for span in spans]
        if any(starts[i] > starts[i + 1] for i in range(len(starts) - 1)):
            order = sorted(range(len(spans)), key=starts.__getitem__)
            spans = [spans[i] for i in order]
            paths = [paths[i] for i in order]
    cells = lay_out(
        [
            Piece(
                float(span.source_start),
                float(span.source_end),
                float(span.timeline_start),
                float(span.timeline_end),
                span.clip.time_scale,
            )
            for span in spans
        ],
        RMS_SAMPLE_RATE,
    )
    total_size = 0
    for cell in cells:
        if cell.dest < 0 or cell.first < 0:
            return None
        if cell.stop > total_size:
            total_size = cell.stop
    if total_size == 0:
        return None
    held_by_path: dict[Path, np.ndarray | None] = {}
    if not _piece_cell_headers_valid(cells, paths, held_by_path=held_by_path):
        return None

    lo = max(0.0, float(window.start_sec))
    hi = max(lo, float(window.end_sec))
    first_idx = max(0, min(total_size, math.floor(lo * RMS_SAMPLE_RATE) - _RAW_WINDOW_SLACK))
    last_idx = max(first_idx, min(total_size, math.ceil(hi * RMS_SAMPLE_RATE) + _RAW_WINDOW_SLACK))
    placed = np.zeros(last_idx - first_idx, dtype=np.float32)
    _prewarm_source_windows(cells, paths, first_idx, last_idx, held_by_path, profile)

    for cell, path in zip(cells, paths, strict=True):
        if (ov := cell.clip_to(first_idx, last_idx)) is None:
            continue
        if cell.count <= 0 or cell.source_count <= 0:
            continue
        k0, k1 = ov
        held = held_by_path[path]
        if cell.scale == 1.0 or cell.count == cell.source_count:
            s0 = cell.first + (k0 - cell.dest)
            s1 = cell.first + (k1 - cell.dest)
            got = _read_raw_window_slice(
                path,
                s0,
                s1,
                profile,
                held=held,
                held_checked=True,
                non_native_checked=True,
            )
            if got is None or cell.first + cell.source_count > got[1]:
                return None
            placed[k0 - first_idx : k1 - first_idx] += got[0]
            continue
        at = np.linspace(0.0, cell.source_count - 1, cell.count) if cell.count > 1 else np.zeros(1)
        at_sub = at[k0 - cell.dest : k1 - cell.dest]
        need0 = math.floor(float(at_sub[0]))
        need1 = min(cell.source_count, math.ceil(float(at_sub[-1])) + 1)
        got = _read_raw_window_slice(
            path,
            cell.first + need0,
            cell.first + need1,
            profile,
            held=held,
            held_checked=True,
            non_native_checked=True,
        )
        if got is None or cell.first + cell.source_count > got[1]:
            return None
        interp = np.interp(at_sub, np.arange(need0, need0 + got[0].size), got[0]).astype(np.float32)
        placed[k0 - first_idx : k1 - first_idx] += interp

    return WindowedTrackRmsCache(
        placed,
        first_index=first_idx,
        total_size=total_size,
        sample_rate=RMS_SAMPLE_RATE,
        profile=profile,
    )

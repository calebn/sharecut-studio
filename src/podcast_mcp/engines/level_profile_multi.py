"""Single-pass multi-rate whole-track :class:`LevelProfile` extraction."""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from podcast_mcp.engines import level_profile as lp
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.ffmpeg.decode_multi import decode_levels_multi_pass
from podcast_mcp.util import process as process_util
from podcast_mcp.util.coded_error import CodedValueError

_ORIG_MONO_CHUNKS = lp.mono_chunks
_ORIG_FILE_FRAME_LEVELS_DB = lp.file_frame_levels_db
_ORIG_LOAD_MONO_FULL = lp.load_mono_full
_ORIG_STREAM_MONO_F32 = FFmpegEngine.stream_mono_f32


def _has_decode_overrides() -> bool:
    """Return True when tests intercept single-rate decode hooks on ``level_profile``."""
    return (
        lp.mono_chunks is not _ORIG_MONO_CHUNKS
        or lp.file_frame_levels_db is not _ORIG_FILE_FRAME_LEVELS_DB
        or lp.load_mono_full is not _ORIG_LOAD_MONO_FULL
        or FFmpegEngine.stream_mono_f32 is not _ORIG_STREAM_MONO_F32
    )


def _store_profile(
    resolved: Path,
    key: tuple[str, lp.FileRevision, int],
    profile: lp.LevelProfile,
    *,
    record_dir: Path | None,
    write_record: bool,
) -> lp.LevelProfile:
    if record_dir is not None and write_record:
        lp._write_record(lp._record_path(resolved, key, record_dir), profile)
    lp._FILE_PROFILES.put(key, profile)
    return profile


def file_level_profiles(
    path: Path,
    sample_rates: Iterable[int],
    *,
    record_dir: Path | None = None,
    write_record: bool = False,
) -> dict[int, lp.LevelProfile]:
    """Measure or reuse whole-track :class:`LevelProfile` entries across ``sample_rates``.

    Reuses in-memory cache, on-disk records, and chunked native/gated PCM WAV fast paths first;
    when two or more rates still require FFmpeg decode on POSIX, extracts all remaining rates
    in a single FFmpeg process using OS pipes in O(chunk) memory.
    """
    rates = tuple(dict.fromkeys(int(rate) for rate in sample_rates))
    for rate in rates:
        if rate < 1:
            raise CodedValueError("sample_rate must be >= 1", code="invalid_arguments")
    if not rates:
        return {}

    out: dict[int, lp.LevelProfile] = {}
    missing: list[tuple[int, Path, tuple[str, lp.FileRevision, int]]] = []
    for rate in rates:
        key = lp._profile_key(path, rate)
        resolved = Path(key[0])
        known = lp._FILE_PROFILES.get(key)
        if known is not None:
            out[rate] = _store_profile(
                resolved, key, known, record_dir=record_dir, write_record=write_record
            )
            continue
        record = lp._record_path(resolved, key, record_dir) if record_dir else None
        recorded = lp._read_record(record) if record else None
        if recorded is not None:
            out[rate] = _store_profile(resolved, key, recorded, record_dir=None, write_record=False)
            continue
        missing.append((rate, resolved, key))

    if not missing:
        return out

    if len(missing) == 1 or not process_util.supports_pass_fds() or _has_decode_overrides():
        for rate, _, _ in missing:
            out[rate] = lp.file_level_profile(
                path, sample_rate=rate, record_dir=record_dir, write_record=write_record
            )
        return out

    resolved = missing[0][1]
    pending: list[tuple[int, Path, tuple[str, lp.FileRevision, int]]] = []
    for rate, res, key in missing:
        wav_levels = lp._wav_frame_levels_db(res, rate)
        if wav_levels is not None:
            profile = lp.profile_from_levels(wav_levels, whole_track=True) or lp.SILENT
            out[rate] = _store_profile(
                res, key, profile, record_dir=record_dir, write_record=write_record
            )
        else:
            pending.append((rate, res, key))

    if len(pending) == 1:
        rate = pending[0][0]
        out[rate] = lp.file_level_profile(
            path, sample_rate=rate, record_dir=record_dir, write_record=write_record
        )
        return out

    if pending:
        pending_rates = tuple(rate for rate, _, _ in pending)
        levels_by_rate = decode_levels_multi_pass(
            resolved,
            pending_rates,
            frame_sec=lp.LEVEL_FRAME_SEC,
            floor_db=lp.DIGITAL_SILENCE_DB,
        )
        for rate, res, key in pending:
            profile = lp.profile_from_levels(levels_by_rate[rate], whole_track=True) or lp.SILENT
            out[rate] = _store_profile(
                res, key, profile, record_dir=record_dir, write_record=write_record
            )
    return out

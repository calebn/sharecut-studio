"""Waveform pyramid status, tiles and PCM windows for the host and guest viewers.

Media refs and build hooks live in ``engines/waveform_media`` (so the pipeline
never imports services) and are re-exported here. This module adds:

- ``media_index`` — a small LRU of each project's refs, keyed by the project
  JSON revision and checked against a stat signature of the media and stem
  files, parsed with a before/after revision check so a racing save is never
  cached;
- ``waveform_status`` — per-ref ``ready`` / ``generating`` / ``unavailable``,
  scheduling missing pyramids;
- ``tile_bytes`` — raw data-tile bins, with no project parse;
- ``pcm_block`` — host-only int16 min/max PCM windows for deep zoom;
  compressed blocks are served from a small LRU before the media is probed, and
  a miss holds a per-block ``KeyedLocks`` lock, so concurrent requests for one
  block share one probe and one decode, and compressed media then takes one of
  ``PCM_DECODE_MAX_CONCURRENT`` process-wide decode slots (``WaveformBusyError``
  when none is free);
- ``gc_pyramids`` — once per process per project, drop orphaned pyramids.

See ``docs/waveform.md``.
"""

from __future__ import annotations

import contextlib
import functools
import logging
import re
import time
import wave
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from threading import Lock
from typing import Literal, cast

from filelock import Timeout as FileLockTimeout

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.ffmpeg import PCM_WINDOW_TIMEOUT_SEC
from podcast_mcp.engines.waveform_media import (
    REASON_DECODE_FAILED,
    REASON_NO_MEDIA,
    MediaEntry,
    MediaKind,
    MediaRefs,
    collect_media_candidates,
    collect_media_refs,
    current_key,
    current_ref_key,
    ensure_project_waveforms,
    ensure_track_waveforms,
    media_watch_paths,
    pyramid_target,
    schedule_stem_waveforms,
    schedule_track_waveforms,
)
from podcast_mcp.engines.waveform_pyramid import (
    BIN_BYTES,
    PYRAMID_LOCK_TIMEOUT_SEC,
    PcmSource,
    PyramidMeta,
    media_key,
    probe_pcm_source,
    pyramid_build_failed,
    pyramid_build_pending,
    pyramid_path,
    read_bins,
    read_meta,
    read_pcm_minmax,
    ref_slug,
    schedule_pyramid_build,
)
from podcast_mcp.models import EpisodeProject, workspace_artifacts_dir
from podcast_mcp.project.io import open_project
from podcast_mcp.services.media.results import (
    GeneratingWaveformEntry,
    ReadyWaveformEntry,
    UnavailableWaveformEntry,
    WaveformEntry,
    WaveformLevel,
    WaveformStatusResult,
)
from podcast_mcp.services.media.storage_ledger import ledger_path, read_ledger
from podcast_mcp.services.media.storage_record import released_paths
from podcast_mcp.util.bounded_cache import BoundedCache
from podcast_mcp.util.coded_error import CodedError, CodedKeyError, CodedValueError
from podcast_mcp.util.file_locks import hold_shared_file_lock
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.keyed_lock import KeyedLocks
from podcast_mcp.util.project_state import FileRevision, file_revision, waveform_lock_path
from podcast_mcp.util.rate_limit import ConcurrencyGate, RateLimitDecision
from podcast_mcp.util.timeline_zoom import (
    max_tiles_per_request,
    pcm_block_frames,
    waveform_format_version,
)
from podcast_mcp.util.workspace_admission import WorkspaceRef, operation

__all__ = [
    "PCM_DECODE_MAX_CONCURRENT",
    "MediaEntry",
    "MediaIndex",
    "StaleWaveformKeyError",
    "WaveformBusyError",
    "WaveformDecodeError",
    "current_key",
    "ensure_project_waveforms",
    "ensure_track_waveforms",
    "gc_pyramids",
    "live_key",
    "media_index",
    "parse_ref",
    "pcm_block",
    "schedule_stem_waveforms",
    "schedule_track_waveforms",
    "tile_bytes",
    "waveform_status",
]

RefKind = Literal["track", "source", "stem"]

_REF_RE = re.compile(r"^(track|source|stem):(.+)$")
_KEY_RE = re.compile(r"^[0-9a-f]{20}$")
_PYRAMID_NAME_RE = re.compile(r"^([A-Za-z0-9_-]+)\.[0-9a-f]{20}\.wfpk$")

_INDEX_MAX = 16
_META_MAX = 256
_PCM_MAX = 32  # decoded compressed blocks; each at most pcm_block_frames * 4 bytes (256 KiB)
# Process-wide, shared by every tab and project: one tab's fetchLimit (4) never trips it
# alone; more tabs doing compressed deep zoom get a 503 the client re-queues (latency only).
PCM_DECODE_MAX_CONCURRENT = 4
# A request waiting on another's read of its block gives up (busy 503) after one decode
# watchdog, so parked request threads stay bounded even if a read ever outlives it.
_PCM_WAIT_SEC = PCM_WINDOW_TIMEOUT_SEC
GC_MIN_AGE_SEC = 7 * 86_400.0

log = logging.getLogger(__name__)


class StaleWaveformKeyError(CodedError, ValueError):
    """The requested key is not the ref's current key (HTTP 409)."""

    code = "waveform_stale"


class WaveformDecodeError(CodedError, LookupError):
    """The media could not be read or decoded (HTTP 404, like a missing ref)."""

    code = "waveform_not_found"


class WaveformBusyError(CodedError, RuntimeError):
    """Every compressed-media PCM decode slot is taken (HTTP 503 with ``Retry-After``)."""

    code = "waveform_busy"

    def __init__(self, decision: RateLimitDecision) -> None:
        super().__init__("waveform decoder busy")
        self.retry_after = decision.retry_after_header


_WatchSig = tuple[tuple[int, int] | None, ...]


@dataclass(frozen=True)
class MediaIndex:
    artifacts_dir: Path
    refs: dict[str, MediaEntry]
    unavailable: dict[str, str]
    watch_paths: tuple[Path, ...] = ()
    watch_sig: _WatchSig = ()


_IndexKey = tuple[str, FileRevision]
_INDEX: BoundedCache[_IndexKey, MediaIndex] = BoundedCache(_INDEX_MAX)
_META: BoundedCache[tuple[str, str], PyramidMeta] = BoundedCache(_META_MAX)
_GC_DONE: set[str] = set()
_GC_LOCK = Lock()
_PCM_DECODES = ConcurrencyGate(limit=PCM_DECODE_MAX_CONCURRENT, bucket_name="pcm_decode")
_PCM_GATE_KEY = "host"  # the gate is keyed; the decode budget is one process-wide key
_PcmKey = tuple[str, str, int]  # (media path, pyramid key, block)
_PCM: BoundedCache[_PcmKey, bytes] = BoundedCache(_PCM_MAX)
# One lock per block being read, dropped once idle: concurrent requests for a block wait
# on it, then find the first one's decode in the LRU instead of probing or decoding again.
_PCM_LOCKS: KeyedLocks[_PcmKey, Lock] = KeyedLocks(Lock)


def parse_ref(ref: str) -> tuple[RefKind, str]:
    """Split ``track:<id>`` / ``source:<id>`` / ``stem:<id>``; ``ValueError`` otherwise."""
    match = _REF_RE.fullmatch(ref)
    if match is None:
        raise CodedValueError(f"invalid media ref: {ref!r}", code="invalid_waveform_request")
    return cast(RefKind, match.group(1)), match.group(2)


def _artifacts_dir(project_path: Path) -> Path:
    return workspace_artifacts_dir(project_path.parent.resolve())


def _watch_signature(paths: tuple[Path, ...]) -> _WatchSig:
    out: list[tuple[int, int] | None] = []
    for path in paths:
        try:
            stamp = file_stamp(path)
        except OSError:
            out.append(None)
            continue
        out.append(stamp.content)
    return tuple(out)


def _with_freed_refs(project: EpisodeProject, peaks_dir: Path, collected: MediaRefs) -> MediaRefs:
    """*collected* with each ref Free up space deleted, but whose pyramid is here, resolvable."""
    freed = released_paths(project)
    if not freed or not collected.missing:
        return collected
    ledger, _warnings = read_ledger(ledger_path(project))
    found: dict[str, MediaEntry] = {}
    for ref, entry in collected.missing.items():
        row = ledger.get(entry.rel_path) if entry.rel_path in freed else None
        if row is None or row.size_bytes is None or row.mtime_ns is None:
            continue
        slug = ref_slug(*parse_ref(ref))
        for guessed_first_stream in (False, True):
            key = media_key(
                entry.rel_path,
                row.size_bytes,
                row.mtime_ns,
                first_stream=guessed_first_stream,
            )
            if pyramid_path(peaks_dir, slug, key).is_file():
                found[ref] = replace(entry, freed_key=key)
                break
    return MediaRefs(
        refs=collected.refs | found,
        unavailable={ref: why for ref, why in collected.unavailable.items() if ref not in found},
        missing={ref: entry for ref, entry in collected.missing.items() if ref not in found},
    )


def media_index(project_path: Path) -> MediaIndex:
    """Refs of the project at *project_path* (LRU of 16 keyed by file revision).

    A hit is reused only while its watched media and stem files are unchanged.
    """
    cache_key: _IndexKey = (str(project_path), file_revision(project_path))
    hit = _INDEX.get(cache_key)
    if hit is not None and _watch_signature(hit.watch_paths) == hit.watch_sig:
        return hit
    before = file_revision(project_path)
    _, project = open_project(project_path)
    after = file_revision(project_path)
    candidates = collect_media_candidates(project)
    watch_paths = media_watch_paths(project, candidates=candidates)
    watch_sig = _watch_signature(watch_paths)  # before collecting: a later change misses next time
    from podcast_mcp.services.pipeline import run_defaults_for

    refs = collect_media_refs(
        project,
        defaults=dict(run_defaults_for(project_path)),
        candidates=candidates,
    )
    artifacts_dir = _artifacts_dir(project_path)
    refs = _with_freed_refs(project, artifacts_dir / "peaks", refs)
    index = MediaIndex(
        artifacts_dir=artifacts_dir,
        refs=refs.refs,
        unavailable=refs.unavailable,
        watch_paths=watch_paths,
        watch_sig=watch_sig,
    )
    if before == after == cache_key[1]:
        _INDEX.put(cache_key, index)
    return index


def live_key(entry: MediaEntry) -> str:
    """``current_key`` for request paths: missing or unreadable media is ``LookupError`` (404).

    Use this, not ``current_key``, on any HTTP path (``pcm_block``, guest tiles)."""
    try:
        return current_key(entry)
    except OSError as exc:
        raise CodedKeyError("waveform media not found", code="waveform_not_found") from exc


def _meta(path: Path, key: str) -> PyramidMeta:
    cache_key = (str(path), key)
    hit = _META.get(cache_key)
    if hit is not None:
        return hit
    meta = read_meta(path)
    _META.put(cache_key, meta)
    return meta


def _drop_pyramid(path: Path, key: str) -> None:
    _META.pop((str(path), key))
    with (
        contextlib.suppress(OSError, FileLockTimeout),
        hold_shared_file_lock(waveform_lock_path(path.parent), timeout=PYRAMID_LOCK_TIMEOUT_SEC),
    ):
        try:
            read_meta(path)
        except ValueError:
            path.unlink(missing_ok=True)


def _served_meta(path: Path, key: str) -> PyramidMeta:
    """``_meta`` for request paths: an unreadable pyramid is ``WaveformDecodeError`` (404).

    A corrupt file is deleted so the next status call queues a rebuild, as ``_ref_status`` does.
    """
    try:
        return _meta(path, key)
    except ValueError as exc:
        _drop_pyramid(path, key)
        raise WaveformDecodeError("waveform pyramid could not be read") from exc
    except OSError as exc:
        raise WaveformDecodeError("waveform pyramid could not be read") from exc


def _ready_entry(key: str, meta: PyramidMeta) -> ReadyWaveformEntry:
    return ReadyWaveformEntry(
        key=key,
        sample_rate=meta.sample_rate,
        channels=meta.channels,
        total_frames=meta.total_frames,
        base_spp=meta.base_spp,
        level_factor=meta.level_factor,
        bins_per_tile=meta.bins_per_tile,
        levels=[WaveformLevel(spp=lv.spp, bins=lv.bins) for lv in meta.levels],
    )


def _ref_status(
    project_path: Path,
    artifacts_dir: Path,
    ref: str,
    entry: MediaEntry,
    *,
    peaks_dir: Path,
    workspace: WorkspaceRef,
    get_defaults: Callable[[], EffectiveConfig],
) -> WaveformEntry:
    try:
        target = pyramid_target(artifacts_dir, ref, entry, peaks_dir=peaks_dir)
    except OSError:
        return UnavailableWaveformEntry(reason=REASON_NO_MEDIA)
    # Pending first: a job drops its pending mark only after os.replace (#421).
    if pyramid_build_pending(target.out):
        return GeneratingWaveformEntry()
    if target.out.is_file():
        try:
            return _ready_entry(target.key, _meta(target.out, target.key))
        except (OSError, ValueError):
            _drop_pyramid(target.out, target.key)
    if pyramid_build_failed(peaks_dir, target.key):
        return UnavailableWaveformEntry(reason=REASON_DECODE_FAILED)
    defaults = get_defaults()
    if schedule_pyramid_build(
        ref,
        target.key,
        entry.abs_path,
        target.out,
        workspace=workspace,
        current_key=functools.partial(current_ref_key, project_path, ref, defaults=defaults),
    ):
        return GeneratingWaveformEntry()
    return UnavailableWaveformEntry(reason=REASON_DECODE_FAILED)


def _ref_kind(ref: str) -> MediaKind:
    return "stem" if ref.startswith("stem:") else "raw"


def waveform_status(project_path: Path, kind: MediaKind) -> WaveformStatusResult:
    """Typed pyramid status for every ref of *kind*, sorted by media ref."""
    with operation(project_path.parent) as workspace:
        index = media_index(project_path)
        try:
            gc_pyramids(project_path, index)
        except Exception:
            log.warning("waveform pyramid GC failed for %s", project_path, exc_info=True)
        cached_defaults: EffectiveConfig | None = None

        def get_defaults() -> EffectiveConfig:
            nonlocal cached_defaults
            if cached_defaults is None:
                from podcast_mcp.services.pipeline import run_defaults_for

                cached_defaults = dict(run_defaults_for(project_path))
            return cached_defaults

        peaks_dir = index.artifacts_dir / "peaks"
        media: dict[str, WaveformEntry] = {}
        for ref, entry in index.refs.items():
            if entry.kind == kind:
                media[ref] = _ref_status(
                    project_path,
                    index.artifacts_dir,
                    ref,
                    entry,
                    peaks_dir=peaks_dir,
                    workspace=workspace,
                    get_defaults=get_defaults,
                )
        for ref, reason in index.unavailable.items():
            if _ref_kind(ref) == kind:
                media[ref] = UnavailableWaveformEntry(reason=reason)
        return WaveformStatusResult(
            format_version=waveform_format_version(), media=dict(sorted(media.items()))
        )


def _pyramid_file(project_path: Path, ref: str, key: str, folder: str = "") -> Path:
    if not _KEY_RE.fullmatch(key):
        raise CodedValueError("invalid waveform key", code="invalid_waveform_request")
    kind, ref_id = parse_ref(ref)
    peaks = _artifacts_dir(project_path) / "peaks" / folder
    path = pyramid_path(peaks, ref_slug(kind, ref_id), key)
    if not path.is_file():
        raise CodedKeyError("waveform pyramid not found", code="waveform_not_found")
    return path


def tile_bytes(
    project_path: Path,
    ref: str,
    key: str,
    level: int,
    start: int,
    count: int,
    *,
    folder: str = "",
) -> bytes:
    """Concatenated bins of data tiles ``[start, start+count)``, clipped at the level end.

    Does not parse the project: the file name is derived from *ref* and *key*.
    ``ValueError`` for bad input, ``LookupError`` when the pyramid is missing or
    corrupt, including a short read under a cached header (the file and its
    cached header are dropped).
    """
    with operation(project_path.parent):
        path = _pyramid_file(project_path, ref, key, folder)
        meta = _served_meta(path, key)
        if not 0 <= level < len(meta.levels):
            raise CodedValueError("level out of range", code="invalid_waveform_request")
        if not 1 <= count <= max_tiles_per_request():
            raise CodedValueError(
                f"count must be 1..{max_tiles_per_request()}", code="invalid_waveform_request"
            )
        first_bin = start * meta.bins_per_tile
        if start < 0 or first_bin >= meta.levels[level].bins:
            raise CodedValueError("start out of range", code="invalid_waveform_request")
        data = read_bins(path, meta, level, first_bin, count * meta.bins_per_tile)
        want = min(count * meta.bins_per_tile, meta.levels[level].bins - first_bin) * BIN_BYTES
        if len(data) != want:  # the file changed under a cached header: never serve it as immutable
            _drop_pyramid(path, key)
            raise WaveformDecodeError("waveform pyramid could not be read")
        return data


def _read_pcm_bytes(
    entry: MediaEntry, key: str, meta: PyramidMeta, start: int, frames: int, source: PcmSource
) -> bytes:
    try:
        pairs = read_pcm_minmax(
            entry.abs_path,
            start,
            frames,
            sample_rate=meta.sample_rate,
            channels=meta.channels,
            source=source,
        )
    except (OSError, EOFError, RuntimeError, wave.Error) as exc:
        raise WaveformDecodeError("waveform media could not be decoded") from exc
    if live_key(entry) != key:  # media replaced mid-read: never cache the wrong samples
        raise StaleWaveformKeyError("waveform key is stale")
    return pairs.astype("<i2").tobytes()


def _read_pcm_block_locked(
    entry: MediaEntry, key: str, meta: PyramidMeta, start: int, frames: int, cache_key: _PcmKey
) -> bytes:
    """One block read while holding *cache_key*'s ``_PCM_LOCKS`` lock.

    The LRU is checked again first: a request that waited on another's decode of
    the block returns its bytes without probing the media. Otherwise the media is
    probed once; WAVs read on the fast path (no slot, not cached), and other media
    take a decode slot without waiting (``WaveformBusyError`` when none is free),
    decode, and store the block.
    """
    hit = _PCM.get(cache_key)
    if hit is not None:
        return hit
    try:
        source = probe_pcm_source(entry.abs_path)
    except OSError as exc:
        raise WaveformDecodeError("waveform media could not be decoded") from exc
    if not source.needs_decode:
        return _read_pcm_bytes(entry, key, meta, start, frames, source)
    decision = _PCM_DECODES.try_enter(_PCM_GATE_KEY)
    if not decision.allowed:
        raise WaveformBusyError(decision)
    try:
        body = _read_pcm_bytes(entry, key, meta, start, frames, source)
    finally:
        _PCM_DECODES.exit(_PCM_GATE_KEY)
    _PCM.put(cache_key, body)
    return body


def pcm_block(project_path: Path, ref: str, key: str, block: int) -> bytes:
    """int16 ``(min, max)`` pairs for frames ``[block*B, min((block+1)*B, total))``.

    ``StaleWaveformKeyError`` when *key* is not the ref's current key, checked before
    and after the read. Compressed blocks are kept in an LRU of ``_PCM_MAX`` (32)
    keyed by media path, key and block, looked up before the media is probed; only
    bytes that passed the after-read key check are stored. The LRU trusts the key
    (size + ``mtime_ns``): same-size media replaced within one mtime tick keeps
    serving old samples until evicted, as tiles and the browser cache already do.
    On a miss the request holds the block's ``_PCM_LOCKS`` lock for
    ``_read_pcm_block_locked``, so concurrent requests for one block share one probe
    and one decode; media off the WAV fast path takes one of
    ``PCM_DECODE_MAX_CONCURRENT`` process-wide slots without waiting
    (``WaveformBusyError`` when none is free). A decode runs to the end (at most the
    ffmpeg watchdog) even when its client has gone away and holds its slot until
    then; its block is still cached. A request waiting on another's read of the
    block gives up with ``WaveformBusyError`` after ``_PCM_WAIT_SEC`` (the ffmpeg
    watchdog).
    """
    with operation(project_path.parent):
        parse_ref(ref)
        entry = media_index(project_path).refs.get(ref)
        if entry is None:
            raise CodedKeyError("unknown media ref", code="waveform_not_found")
        if live_key(entry) != key:
            raise StaleWaveformKeyError("waveform key is stale")
        meta = _served_meta(_pyramid_file(project_path, ref, key), key)
        frames_per_block = pcm_block_frames()
        start = block * frames_per_block
        if block < 0 or start >= meta.total_frames:
            raise CodedValueError("block out of range", code="invalid_waveform_request")
        frames = min(frames_per_block, meta.total_frames - start)
        cache_key: _PcmKey = (str(entry.abs_path), key, block)
        hit = _PCM.get(cache_key)
        if hit is not None:  # only compressed blocks are stored, and the key was checked live above
            return hit
        lock = _PCM_LOCKS.get(cache_key)
        try:
            if not lock.acquire(timeout=_PCM_WAIT_SEC):
                raise WaveformBusyError(
                    RateLimitDecision(
                        allowed=False, bucket=_PCM_DECODES.bucket_name, retry_after_sec=1.0
                    )
                )
            try:
                return _read_pcm_block_locked(entry, key, meta, start, frames, cache_key)
            finally:
                lock.release()
        finally:
            # The block is cached now (or the read failed and the next waiter reads it), so the
            # lock has done its job; a waiter already holding it re-checks the LRU.
            _PCM_LOCKS.discard_idle(cache_key)


def gc_pyramids(project_path: Path, index: MediaIndex | None = None) -> int:
    """Drop week-old orphan pyramids once per process per project.

    Per-ref pruning never reaches deleted refs. The age guard protects recent
    files when a guest status poll triggers this pass. Failed passes retry.
    """
    with operation(project_path.parent):
        marker = str(project_path.resolve())
        with _GC_LOCK:
            if marker in _GC_DONE:
                return 0
            _GC_DONE.add(marker)
        try:
            cutoff = time.time() - GC_MIN_AGE_SEC
            removed = 0
            peaks = (
                index.artifacts_dir if index is not None else _artifacts_dir(project_path)
            ) / "peaks"
            with hold_shared_file_lock(waveform_lock_path(peaks), timeout=PYRAMID_LOCK_TIMEOUT_SEC):
                index = media_index(project_path)
                live = {ref_slug(*parse_ref(ref)) for ref in (*index.refs, *index.unavailable)}
                for path in peaks.glob("*.wfpk"):
                    match = _PYRAMID_NAME_RE.fullmatch(path.name)
                    if match is None:
                        continue
                    if match.group(1) in live:
                        continue
                    with contextlib.suppress(OSError):
                        if path.stat().st_mtime < cutoff:
                            path.unlink()
                            removed += 1
        except BaseException:
            with _GC_LOCK:
                _GC_DONE.discard(marker)
            raise
        return removed

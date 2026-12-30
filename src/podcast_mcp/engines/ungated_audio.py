from __future__ import annotations

import contextlib
import itertools
import json
import math
import threading
from collections import Counter
from collections.abc import Callable, Generator, Sequence
from pathlib import Path

import numpy as np

from podcast_mcp.engines import audibility_reuse
from podcast_mcp.engines.align import load_whole_mono_window
from podcast_mcp.engines.ffmpeg import PCM_STREAM_CHUNK_FRAMES, FFmpegEngine
from podcast_mcp.engines.media_probe import probe_media
from podcast_mcp.engines.mono_downmix import ffmpeg_mono_mean_layout
from podcast_mcp.engines.sample_grid import Piece, cell_samples, lay_out, stretch
from podcast_mcp.engines.session_timeline import (
    SessionTimeline,
    TimelineClipSpan,
    clip_timeline_overlap_to_source,
)
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.batch_scope import scoped_by_file, scoped_by_file_if_held, snapshot, unscoped
from podcast_mcp.util.binaries import in_process_identity, resolve_ffmpeg_pair
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.fingerprint import FileStamp, file_stamp
from podcast_mcp.util.parallel import run_parallel
from podcast_mcp.util.pcm_stream import NoAudioDecodedError, PcmDecodeError, array_chunks
from podcast_mcp.util.process import CalledProcessError
from podcast_mcp.util.tracks import track_audio_path
from podcast_mcp.util.wav import open_wav


def _decode_f32(
    path: Path,
    sample_rate: int,
    ffmpeg: str | None,
    layout: list[str],
    *,
    cancel_check: Callable[[], bool] | None = None,
) -> np.ndarray:
    def decode() -> np.ndarray:
        engine = FFmpegEngine(ffmpeg=ffmpeg)
        if cancel_check is None:
            return engine.decode_full_f32(path, sample_rate=sample_rate, layout=layout)
        return engine.decode_full_f32(
            path, sample_rate=sample_rate, layout=layout, cancel_check=cancel_check
        )

    return scoped_by_file(
        "decode",
        path,
        (sample_rate, ffmpeg, tuple(layout)),
        decode,
    )


# A policy gate, not a technical need: calibration is generic over the rate. A new source rate also
# needs a test parametrization. Chunked level profiles keep their own list (``level_profile``).
_LOCALITY_SOURCE_RATES = (16000, 22050, 24000, 32000, 44100, 48000, 88200, 96000)
_LOCALITY_RATES = (8000, 16000)
_LOCALITY_CEILING = 8192
# Reference points in input samples; each is rounded down to a whole period (``resampler_grid``)
# where it is used, and ``_blocks_match`` adds one period after the second edge for the seam.
_LOCALITY_RESTART_AT = 12000
_LOCALITY_CUT_AT = 60000
_LOCALITY_BLOCK_EDGES = (12000, 30000, 60000, 84000)
_LOCALITY_SEED = 1958
_LOCALITY_DISK_VERSION = 1
_LOCALITY_DISK_FILE = "resampler_locality.json"
_LOCALITY_DISK_MAX_ENTRIES = 128
_LOCALITY_CACHE: dict[tuple[object, ...], tuple[int, int] | None] = {}
_LOCALITY_LOCK = threading.Lock()


def resampler_grid(from_rate: int, rate: int) -> tuple[int, int]:
    """``(inputs, outputs)`` of one resampling period: ``inputs`` samples at ``from_rate`` give
    ``outputs`` samples at ``rate`` and the filter's phase repeats (6:1 for 48 kHz into 8 kHz,
    441:80 for 44.1 kHz into 8 kHz)."""
    common = math.gcd(from_rate, rate)
    return from_rate // common, rate // common


def _resample_array(samples: np.ndarray, from_rate: int, rate: int) -> np.ndarray:
    return FFmpegEngine.resample_streams(iter([samples]), from_rate, [rate])[rate]


def _same_bits(got: np.ndarray, want: np.ndarray) -> bool:
    """Equal float32 bit patterns, so that +0.0 and -0.0 differ."""
    return got.shape == want.shape and np.array_equal(got.view(np.uint32), want.view(np.uint32))


def ffmpeg_build_id() -> tuple[object, ...]:
    pair = resolve_ffmpeg_pair()
    if pair.is_in_process:
        version, build_id = in_process_identity()
        return (pair.ffmpeg, version, build_id)
    return (pair.ffmpeg, pair.version, file_stamp(Path(pair.ffmpeg)).content)


def _restart_matches(
    signal: np.ndarray, reference: np.ndarray, from_rate: int, rate: int, warm_up: int
) -> bool:
    inputs, outputs = resampler_grid(from_rate, rate)
    at = _LOCALITY_RESTART_AT // inputs * inputs
    assert warm_up <= at, f"warm_up {warm_up} reaches before the start of the signal"
    restarted = _resample_array(signal[at - warm_up :], from_rate, rate)
    return _same_bits(restarted[warm_up // inputs * outputs :], reference[at // inputs * outputs :])


def _truncation_matches(
    signal: np.ndarray, reference: np.ndarray, from_rate: int, rate: int, guard: int
) -> bool:
    inputs, outputs = resampler_grid(from_rate, rate)
    cut = _LOCALITY_CUT_AT // inputs * inputs
    truncated = _resample_array(signal[:cut], from_rate, rate)
    kept = (cut - guard) // inputs * outputs
    # A cut that keeps no output compares nothing and proves nothing.
    return kept > 0 and _same_bits(truncated[:kept], reference[:kept])


def _smallest_passing(period: int, passes: Callable[[int], bool]) -> int | None:
    """The smallest multiple of ``period`` up to the ceiling for which ``passes`` holds, or ``None``.

    The ceiling is rounded down to a whole period."""
    top = _LOCALITY_CEILING // period * period
    width = 0
    low = 0
    while not passes(width):
        if width == top:
            return None
        low = width
        width = min(max(period, width * 2), top)
    high = width
    while high - low > period:
        middle = (low + high) // 2 // period * period
        if passes(middle):
            high = middle
        else:
            low = middle
    return high


def _blocks_match(
    signal: np.ndarray,
    reference: np.ndarray,
    from_rate: int,
    rate: int,
    warm_up: int,
    guard: int,
) -> bool:
    inputs, outputs = resampler_grid(from_rate, rate)
    first, second, third, fourth = (edge // inputs * inputs for edge in _LOCALITY_BLOCK_EDGES)
    seam = second + inputs
    edges = (first, second, seam, third, fourth)
    joined = []
    for begin, end in itertools.pairwise(edges):
        block = _resample_array(signal[begin - warm_up : end + guard], from_rate, rate)
        start = warm_up // inputs * outputs
        joined.append(block[start : start + (end - begin) // inputs * outputs])
    return _same_bits(
        np.concatenate(joined),
        reference[edges[0] // inputs * outputs : edges[-1] // inputs * outputs],
    )


def _resampler_unpatched() -> bool:
    return (
        getattr(_resample_array, "__module__", "") == __name__
        and getattr(FFmpegEngine.resample_streams, "__module__", "") == "podcast_mcp.engines.ffmpeg"
    )


def _locality_disk_key(build_id: tuple[object, ...], from_rate: int, rate: int) -> str | None:
    signature = (
        _LOCALITY_DISK_VERSION,
        _LOCALITY_CEILING,
        _LOCALITY_RESTART_AT,
        _LOCALITY_CUT_AT,
        _LOCALITY_BLOCK_EDGES,
        _LOCALITY_SEED,
    )
    try:
        return json.dumps([signature, build_id, from_rate, rate], separators=(",", ":"))
    except TypeError:
        return None


def _valid_locality_entry(
    value: object, from_rate: int, rate: int
) -> tuple[tuple[int, int] | None, bool]:
    if value is None:
        return None, True
    if not isinstance(value, list) or len(value) != 2:
        return None, False
    warm_up, guard = value
    if type(warm_up) is not int or type(guard) is not int:
        return None, False
    inputs, _ = resampler_grid(from_rate, rate)
    max_warm_up = min(_LOCALITY_CEILING, _LOCALITY_RESTART_AT) // inputs * inputs
    max_guard = _LOCALITY_CEILING // inputs * inputs
    if (
        not (0 <= warm_up <= max_warm_up)
        or not (0 <= guard <= max_guard)
        or warm_up % inputs != 0
        or guard % inputs != 0
    ):
        return None, False
    return (warm_up, guard), True


def _locality_cache_path() -> Path:
    from podcast_mcp.config.defaults import cache_dir

    return cache_dir() / _LOCALITY_DISK_FILE


def _read_locality_disk_cache(
    build_id: tuple[object, ...], from_rate: int, rate: int
) -> tuple[tuple[int, int] | None, bool]:
    disk_key = _locality_disk_key(build_id, from_rate, rate)
    if disk_key is None:
        return None, False
    try:
        path = _locality_cache_path()
        if not path.is_file():
            return None, False
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, False
    if (
        not isinstance(payload, dict)
        or payload.get("version") != _LOCALITY_DISK_VERSION
        or not isinstance(payload.get("entries"), dict)
        or disk_key not in payload["entries"]
    ):
        return None, False
    return _valid_locality_entry(payload["entries"][disk_key], from_rate, rate)


def _write_locality_disk_cache(
    build_id: tuple[object, ...],
    from_rate: int,
    rate: int,
    value: tuple[int, int] | None,
) -> None:
    disk_key = _locality_disk_key(build_id, from_rate, rate)
    if disk_key is None:
        return
    try:
        from podcast_mcp.util.atomic_json import write_json_atomic

        path = _locality_cache_path()
        entries: dict[str, object] = {}
        if path.is_file():
            try:
                existing = json.loads(path.read_text(encoding="utf-8"))
                if (
                    isinstance(existing, dict)
                    and existing.get("version") == _LOCALITY_DISK_VERSION
                    and isinstance(existing.get("entries"), dict)
                ):
                    entries = dict(existing["entries"])
            except (OSError, ValueError):
                entries = {}
        entries.pop(disk_key, None)
        entries[disk_key] = None if value is None else [value[0], value[1]]
        while len(entries) > _LOCALITY_DISK_MAX_ENTRIES:
            entries.pop(next(iter(entries)))
        path.parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(
            path,
            {"version": _LOCALITY_DISK_VERSION, "entries": entries},
            compact=True,
        )
    except (OSError, ValueError):
        return


def resampler_locality(from_rate: int, rate: int) -> tuple[int, int] | None:
    """Return ``(warm_up, guard)`` in input samples, or ``None`` if the resampler is not local.

    Restarting ``FFmpegEngine.resample_streams`` ``warm_up`` samples before a period boundary and
    dropping the outputs before it, or feeding the input up to ``guard`` samples past a cut and
    keeping only the outputs that end at least ``guard`` samples before it, reproduces the
    continuous run bit for bit. A period is ``resampler_grid(from_rate, rate)``: 6 input samples
    for 48 kHz into 8 kHz, 441 for 44.1 kHz; both widths are whole periods. The source rates in
    ``_LOCALITY_SOURCE_RATES`` into 8 and 16 kHz are calibrated. The result is measured on the
    running ffmpeg build and cached per build (in memory and under ``cache_dir()``). It is ``None``
    when no width up to the ceiling (8192 samples, rounded down to a whole period) works or when
    blocks stitched with the widths found differ from the continuous run.
    """
    if from_rate not in _LOCALITY_SOURCE_RATES or rate not in _LOCALITY_RATES:
        return None
    build_id = ffmpeg_build_id()
    key = (*build_id, from_rate, rate)
    with _LOCALITY_LOCK:
        if key in _LOCALITY_CACHE:
            return _LOCALITY_CACHE[key]
        unpatched = _resampler_unpatched()
        if unpatched:
            cached, hit = _read_locality_disk_cache(build_id, from_rate, rate)
            if hit:
                _LOCALITY_CACHE[key] = cached
                return cached
        measured = _calibrate_locality(from_rate, rate)
        _LOCALITY_CACHE[key] = measured
        if unpatched:
            _write_locality_disk_cache(build_id, from_rate, rate, measured)
        return measured


def _calibrate_locality(from_rate: int, rate: int) -> tuple[int, int] | None:
    inputs, _ = resampler_grid(from_rate, rate)
    rng = np.random.default_rng(_LOCALITY_SEED)
    # Two seconds, and long enough for the last block edge to be followed by a ceiling-wide guard.
    length = max(2 * from_rate, _LOCALITY_BLOCK_EDGES[-1] + _LOCALITY_CEILING)
    signal = (rng.standard_normal(length) * 0.1).astype(np.float32)
    reference = _resample_array(signal, from_rate, rate)
    warm_up, guard = run_parallel(
        [
            lambda: _smallest_passing(
                inputs, lambda width: _restart_matches(signal, reference, from_rate, rate, width)
            ),
            lambda: _smallest_passing(
                inputs, lambda width: _truncation_matches(signal, reference, from_rate, rate, width)
            ),
        ],
        lambda search: search(),
        max_workers=2,
    )
    if warm_up is None or guard is None:
        return None
    if not _blocks_match(signal, reference, from_rate, rate, warm_up, guard):
        return None
    return warm_up, guard


def load_mono_full(
    path: Path,
    *,
    sample_rate: int = 8000,
    ffmpeg: str | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> np.ndarray:
    layout = ffmpeg_mono_mean_layout(path)
    if cancel_check is None:
        return _decode_f32(path, sample_rate, ffmpeg, layout)
    return _decode_f32(path, sample_rate, ffmpeg, layout, cancel_check=cancel_check)


def load_published_stem_mono(path: Path, *, sample_rate: int) -> np.ndarray:
    """Reuse unchanged PCM for a fresh published stem during a pipeline run."""
    if not audibility_reuse.scope_active():
        return load_mono_full(path, sample_rate=sample_rate)
    try:
        resolved = path.resolve(strict=True)
        stamp = file_stamp(resolved)
        layout = ffmpeg_mono_mean_layout(path)
        decoder = (sample_rate, ffmpeg_build_id(), tuple(layout))
    except (OSError, ValueError, RuntimeError, CalledProcessError):
        return load_mono_full(path, sample_rate=sample_rate)

    def decode() -> np.ndarray:
        with unscoped():
            return _decode_f32(path, sample_rate, None, layout)

    samples = audibility_reuse.shared_stem_pcm(path, resolved, stamp, decoder, decode)
    return samples if samples is not None else load_mono_full(path, sample_rate=sample_rate)


def held_mono_full(path: Path, *, sample_rate: int = 8000) -> np.ndarray | None:
    """What :func:`load_mono_full` returns for these arguments if the batch already decoded it.

    ``None`` outside a batch, for a missing file or before the first decode; it probes the
    layout but never decodes. The array is the batch's own and read-only.
    """
    if snapshot()[0] is None or not path.is_file():
        return None
    return scoped_by_file_if_held(
        "decode", path, (sample_rate, None, tuple(ffmpeg_mono_mean_layout(path)))
    )


def mono_chunks(path: Path, *, sample_rate: int = 8000) -> Generator[np.ndarray, None, None]:
    """What :func:`load_mono_full` returns, in order, without holding it.

    Slices the batch's decode when it has one, else streams. Raises what
    :func:`load_mono_full` raises: ``CalledProcessError`` for a failed decode,
    ``NoAudioDecodedError`` for one with no samples.
    """
    held = held_mono_full(path, sample_rate=sample_rate)
    if held is not None:
        yield from array_chunks(held, PCM_STREAM_CHUNK_FRAMES)
        return
    seen = False
    try:
        with contextlib.closing(
            FFmpegEngine().stream_mono_f32(path, sample_rate=sample_rate)
        ) as stream:
            for chunk in stream:
                seen = seen or chunk.size > 0
                yield chunk
    except PcmDecodeError as exc:
        raise CalledProcessError(exc.returncode, exc.cmd, stderr=exc.stderr) from exc
    if not seen:
        raise NoAudioDecodedError(path)


def keep_mono_full(
    path: Path,
    samples: np.ndarray,
    *,
    sample_rate: int = 8000,
    unchanged_since: FileStamp | None = None,
) -> None:
    """Hand the batch a decode made elsewhere, so :func:`load_mono_full` of the same file reuses it.

    A no-op outside a batch, and when ``unchanged_since`` is given and the file no longer has
    that stamp. ``samples`` must be what :func:`load_mono_full` returns for these arguments,
    and the batch keeps the array as given.
    """
    if snapshot()[0] is None:
        return
    key = (sample_rate, None, tuple(ffmpeg_mono_mean_layout(path)))
    if unchanged_since is not None and file_stamp(path) != unchanged_since:
        return
    scoped_by_file("decode", path, key, lambda: samples)


def load_channels_full(path: Path, *, sample_rate: int = 8000) -> np.ndarray:
    """Every channel of the first audio stream, one column each."""
    probe = probe_media(path)
    if probe is None:
        raise CodedValueError(
            f"{path.name} could not be probed. Choose a playable audio file.", code="invalid_audio"
        )
    channels = max(1, probe.channels)
    # No -ac: any channel count asks ffmpeg to remix a layout that is not its default for
    # that count (quad, 3.0(back)), which sums channels the gate must judge apart.
    return _decode_f32(path, sample_rate, None, []).reshape(-1, channels)


def raw_samples_on_timeline(
    spans: Sequence[TimelineClipSpan],
    paths: list[Path],
    *,
    sources: dict[Path, np.ndarray],
    sample_rate: int = 8000,
    preserve_channels: bool = False,
) -> np.ndarray:
    """Raw clips placed on the timeline: mono, or ``(frames, channels)`` with
    ``preserve_channels``, where a mono clip on a multichannel lane fills every channel.

    A span is one virtual piece of its clip, so a hole at a positive timing step stays zero."""
    load = load_channels_full if preserve_channels else load_mono_full
    for path in paths:
        if path not in sources:
            sources[path] = load(path, sample_rate=sample_rate)
    if not spans:
        return sources[paths[0]]
    if len(spans) == 1:
        span = spans[0]
        source = sources[paths[0]]
        if (
            float(span.timeline_start) == 0
            and float(span.source_start) == 0
            and float(span.timeline_end) == float(span.source_end)
            and round(float(span.source_end) * sample_rate) == source.shape[0]
        ):
            return source
    order = sorted(range(len(spans)), key=lambda i: float(spans[i].timeline_start))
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
            for span, path in zip(spans, paths, strict=True)
        ],
        sample_rate,
    )
    for span, path, cell in zip(spans, paths, cells, strict=True):
        if (
            cell.dest < 0
            or cell.first < 0
            or cell.first + cell.source_count > sources[path].shape[0]
        ):
            raise CodedValueError(
                f"clip {span.clip.id} source samples are unavailable. Re-render the track and try again.",
                code="source_samples_unavailable",
            )
    layout = max(sources[path].shape[1:] for path in paths)
    placed = np.zeros((max(0, *(cell.stop for cell in cells)), *layout), dtype=np.float32)
    for path, cell in zip(paths, cells, strict=True):
        placed[cell.dest : cell.stop] += cell_samples(sources[path], cell)
    return placed


def raw_timeline_samples(
    project: EpisodeProject,
    track_id: str,
    *,
    sample_rate: int = 8000,
    sources: dict[Path, np.ndarray] | None = None,
    preserve_channels: bool = False,
) -> np.ndarray:
    from podcast_mcp.engines.clip_sources import resolve_clip_audio_path

    track = project.track_by_id(track_id)
    if track is None:
        raise CodedValueError(
            f"track {track_id} is unavailable. Add media to that track first.",
            code="track_has_no_media",
        )
    spans = SessionTimeline(project).lane_clip_spans(track_id)
    paths = (
        [resolve_clip_audio_path(project, track, span.clip) for span in spans]
        if spans
        else [track_audio_path(project, track_id).resolve()]
    )
    samples = raw_samples_on_timeline(
        spans,
        paths,
        sources=sources if sources is not None else {},
        sample_rate=sample_rate,
        preserve_channels=preserve_channels,
    )
    return np.zeros_like(samples) if not spans and track.timeline_empty else samples


def raw_timeline_window(
    project: EpisodeProject,
    track_id: str,
    start: float,
    end: float,
    *,
    sample_rate: int = 48_000,
    preserve_channels: bool = False,
    prefer_debleed: bool = False,
) -> np.ndarray:
    """Decode only selected timeline clip windows, optionally preferring active de-bleed WAVs."""
    from podcast_mcp.engines.clip_sources import resolve_clip_audio_path
    from podcast_mcp.engines.debleed_pipeline import resolve_effective_source_path

    track = project.track_by_id(track_id)
    if track is None or start < 0 or end <= start:
        raise CodedValueError(
            "raw timeline window is unavailable. Re-render the track and try again.",
            code="source_samples_unavailable",
        )
    spans = SessionTimeline(project).lane_clip_spans(track_id)
    if not spans:
        src = track_audio_path(project, track_id)
        if prefer_debleed:
            src = resolve_effective_source_path(project, track, None, src)
        loader = load_wav_channels_window if preserve_channels else load_whole_mono_window
        window = loader(
            src,
            start_sec=start,
            duration_sec=end - start,
            sample_rate=sample_rate,
        )
        return np.zeros_like(window) if track.timeline_empty else window
    samples: np.ndarray | None = None
    for span in spans:
        lo, hi = max(start, float(span.timeline_start)), min(end, float(span.timeline_end))
        if span.clip.timing is None:
            mapped = clip_timeline_overlap_to_source(span.clip, start, end)
        else:
            back = 1.0 / span.clip.time_scale - 1.0  # 0.0 without clock drift
            into = lo - float(span.timeline_start)
            first = float(span.source_start) + lo - float(span.timeline_start) + into * back
            mapped = (first, first + hi - lo + (hi - lo) * back) if hi - lo > 1e-9 else None
        if mapped is None:
            continue
        src = resolve_clip_audio_path(project, track, span.clip)
        if prefer_debleed:
            src = resolve_effective_source_path(project, track, span.clip, src)
        loader = load_wav_channels_window if preserve_channels else load_whole_mono_window
        window = loader(
            src,
            start_sec=float(mapped[0]),
            duration_sec=float(mapped[1] - mapped[0]),
            sample_rate=sample_rate,
        )
        offset = round((lo - start) * sample_rate)
        count = round((hi - lo) * sample_rate)
        need = count if span.clip.time_scale == 1 else round((mapped[1] - mapped[0]) * sample_rate)
        if window.shape[0] < need:
            raise CodedValueError(
                f"clip {span.clip.id} source samples are unavailable. Re-render the track and try again.",
                code="source_samples_unavailable",
            )
        if need != count:
            window = stretch(window[:need], count)
        if samples is None:
            samples = np.zeros(
                (round((end - start) * sample_rate), *window.shape[1:]), dtype=np.float32
            )
        if samples.shape[1:] != window.shape[1:]:
            raise CodedValueError(
                "selected media channel layouts differ. Use clips with the same channel layout.",
                code="channel_layout_mismatch",
            )
        samples[offset : offset + count] += window[:count]
    return (
        samples
        if samples is not None
        else np.zeros(
            (round((end - start) * sample_rate), 1)
            if preserve_channels
            else round((end - start) * sample_rate),
            dtype=np.float32,
        )
    )


def load_wav_channels_window(
    path: Path, *, start_sec: float, duration_sec: float, sample_rate: int
) -> np.ndarray:
    """Bounded PCM16 reads retain every channel for speech-preservation vetoes."""
    with open_wav(path) as source:
        rate, channels = source.getframerate(), source.getnchannels()
        if source.getsampwidth() != 2 or rate > sample_rate or channels not in (1, 2):
            raise CodedValueError(
                "full-band channel evidence needs mono/stereo PCM16 at the evidence rate or below",
                code="stem_format_unsupported",
            )
        first = round(start_sec * rate)
        count = round(duration_sec * rate)
        if first < 0 or first + count > source.getnframes():
            raise CodedValueError(
                "source channel samples are unavailable. Re-render the track and try again.",
                code="source_samples_unavailable",
            )
        source.setpos(first)
        samples = (
            np.frombuffer(source.readframes(count), dtype="<i2")
            .reshape(-1, channels)
            .astype(np.float32)
            / 32768
        )
    if samples.shape[0] != count:
        raise CodedValueError(
            "source channel samples are unavailable. Re-render the track and try again.",
            code="source_samples_unavailable",
        )
    if rate == sample_rate:
        return samples
    positions = np.arange(round(duration_sec * sample_rate)) * rate / sample_rate
    return np.column_stack(
        [np.interp(positions, np.arange(count), samples[:, channel]) for channel in range(channels)]
    ).astype(np.float32)


def raw_tracks_on_timeline(
    raw_tracks: dict[str, tuple[Sequence[TimelineClipSpan], list[Path]]],
    *,
    sources: dict[Path, np.ndarray],
) -> Generator[tuple[str, np.ndarray], None, None]:
    """:func:`raw_samples_on_timeline` of each track's ``(spans, paths)``, in order.

    ``sources`` holds the decodes, any already read included; each is dropped after the last
    track that reads it. A track that cannot be decoded, or has no samples, is left out.
    """
    remaining_users = Counter(path for _, paths in raw_tracks.values() for path in set(paths))
    for tid, (spans, paths) in raw_tracks.items():
        try:
            samples = raw_samples_on_timeline(spans, paths, sources=sources)
        except (OSError, CalledProcessError, NoAudioDecodedError, ValueError):
            continue
        finally:
            for path in set(paths):
                remaining_users[path] -= 1
                if remaining_users[path] == 0:
                    sources.pop(path, None)
        if samples.size:
            yield tid, samples

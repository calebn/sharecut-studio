"""Room tone under a track's source-gate holes, so it never drops to dead air (#1111).

A recorder's noise gate (Zoom records each participant through one) leaves a track at
digital silence between words: the mix falls to dead air where every track is gated, and
a voice seems to cut in and out where one gate dips mid-phrase. The pipeline's
``fill_gate_holes`` step writes, per dialogue track, a fill on the media's clock (the fill
inside each hole, digital silence everywhere else), and render sums it under the media.

**Holes** are read from the media itself. A hole is a run of samples too quiet for a
16-bit sample on every channel (``SILENT_AMPLITUDE``), at least ``MIN_HOLE_SEC`` long,
holding an exact zero, with live audio on both sides. No microphone and converter hold
exact zero for 20 ms; a gate does, and a lossy codec leaves sub-LSB residue at its edges,
which the run takes in. Silence before the first sound or after the last (a late joiner,
padding) is not a gate closing between words and stays. Our own mutes, cuts and pads are
not in the media, so they are never holes, and render applies them to the fill as it
does to the media.

**Fill sources**, tried in order (``FILL_SOURCES``): the track's recorded room-tone bed,
then comfort noise matched to the track's own noise under its speech. No source reads
another track: bleed is never the main audio (#945).

**Comfort noise** follows telephony comfort-noise generation: estimate the noise the track
carries under its own speech, then synthesise noise with that power spectrum. The estimate
is read from, in order:

1. **The gate's hold**: what the gate holds open before closing, after the voice fell
   below its threshold (the *hangover* a telephony encoder sends its SID frames from). It
   is measured per track (``_measure_hold``) on the median level of each ``BLOCK_SEC``
   going back from the closures: the longest *steady run* there (within ``FLAT_DB`` of its
   quietest block, rising slower than ``MAX_RISE_DB_PER_SEC``, at least ``MIN_HOLD_SEC``)
   with the voice back at least ``SPEECH_ABOVE_NOISE_DB`` over it further back. Blocks
   between it and the closure are the gate's release (a ramp, or a codec's quieter last
   frame): all under the run, and no longer than it. A voice's reverberant tail decays
   faster than the rise bound, so a gate that closes on a tail with no hold has no steady
   run.
2. **The track's own room**, when no hold is measured: the quiet runs the room-tone
   sampler finds in its pauses (``engines/room_tone_floor.py``, #1054), once they add up to
   ``MIN_ROOM_SEC``. A gate that stays open through whole pauses has them, and when it
   closes further than ``MAX_HOLD_SEC`` from the voice no hold is measured.

**DC is never room.** A decoder can leave the open gate's audio off zero (Zoom's sits about
8 LSB under it) while the closed gate is exact zero, and the offset drifts as the gate
releases. Every frame and block is measured with its own mean removed, and the fill
carries nothing under ``MIN_FILL_HZ``.

**Digital residue is never room.** A closed gate rounds a near-zero signal to ±1 LSB before
its exact zero, and a gate can dip to that residue while open. Samples within
``RESIDUE_LSB`` steps of the media's quantization (its smallest nonzero sample,
``GateHoles.lsb``) are residue: each closure starts at the last sample above it, and a frame
or block of nothing but residue is skipped.

Both read periodograms (frames of about 20 ms, or one shorter frame per hold) of every
channel, since the fill is written to each channel at the level it measures. They keep
those within ``NOISE_SPREAD_DB`` of the median (a word, a breath or a peer's bleed that a hold or a pause
still carries sits over it; a steady floor sits within it) and average them per frequency
bin. The fill must sit ``MIN_BELOW_SPEECH_DB`` under the track's own speech level, as room
tone must; otherwise it is not a floor and the holes stay silent. Estimators measured
against these and dropped are in [audio-engineering.md § Gate fill].

The noise is synthesised once as a seamless loop (random phases over the spectrum, one
inverse FFT), and each hole reads the loop at its own position on the media's clock, so no
two holes start on the same noise.

**Crossfades.** The fill fades in over the first ``fade_ms`` of each hole and out over its
last, inside the hole, so the gate's edges and the speech they carry keep every sample.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Sequence
from contextlib import closing
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np

from podcast_mcp.engines.gate_fill_dsp import (
    LOOP_SEC as LOOP_SEC,
)
from podcast_mcp.engines.gate_fill_dsp import (
    MIN_FILL_HZ as MIN_FILL_HZ,
)
from podcast_mcp.engines.gate_fill_dsp import (
    MIN_HOLE_SEC,
    SILENT_AMPLITUDE,
    FillLoop,
    GateHoles,
    _fill_chunks,
    _fill_digest,
    _hold_noise,
    _Noise,
    _noise_over_runs,
    _room_noise,
)
from podcast_mcp.engines.gate_fill_dsp import (
    MIN_ROOM_SEC as MIN_ROOM_SEC,
)
from podcast_mcp.engines.gate_fill_dsp import (
    NOISE_SPREAD_DB as NOISE_SPREAD_DB,
)
from podcast_mcp.engines.gate_fill_dsp import (
    measure_noise_psd as measure_noise_psd,
)
from podcast_mcp.engines.gate_fill_dsp import (
    synthesise_noise as synthesise_noise,
)
from podcast_mcp.engines.media_probe import has_several_audio_streams
from podcast_mcp.engines.room_tone_floor import (
    MIN_BELOW_SPEECH_DB,
    SPEECH_GUARD_SEC,
    LiveFloor,
    TrackFloor,
    track_floor,
)
from podcast_mcp.engines.room_tone_recorded_bed import BedUnavailable, room_tone_bed
from podcast_mcp.engines.snr_adaptive import FrameLevelAccumulator, detect_plateau_hole_bounds
from podcast_mcp.models import EpisodeProject, GateFill, GateFillSource, Track, TrackRole
from podcast_mcp.util.atomic_render import render_atomic
from podcast_mcp.util.bounded_cache import BoundedCache
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.dsp import rms_db
from podcast_mcp.util.fingerprint import FileStamp, file_stamp
from podcast_mcp.util.progress import resolve_progress_task
from podcast_mcp.util.project_state import FileRevision, file_revision
from podcast_mcp.util.workspace_paths import resolve_under_workspace

log = logging.getLogger(__name__)

GATE_FILL_DIR = "artifacts/gate_fill"
MODES = ("auto", "off")

FillSourceFn = Callable[[EpisodeProject, Track, Path, GateHoles], FillLoop | str]


def detect_gate_holes(path: Path) -> GateHoles:
    """The source-gate holes of the media at ``path`` (cached per file revision)."""
    resolved = path.resolve(strict=True)
    return _detect(resolved, file_revision(resolved))


@lru_cache(maxsize=8)
def _detect(path: Path, revision: FileRevision) -> GateHoles:
    del revision  # part of the cache key: a replaced file is read again
    from podcast_mcp.engines.ffmpeg import FFmpegEngine

    sr, channels, chunks = FFmpegEngine().stream_pcm_f32(path)
    min_len = max(1, round(MIN_HOLE_SEC * sr))
    bounds: list[tuple[int, int]] = []
    pos = 0
    # The media starts inside a silent run: one that ends before any live sample leads.
    in_run, run_start, run_zero = True, 0, False
    first_live: int | None = None
    last_live, lsb, acc = 0, math.inf, FrameLevelAccumulator(sr)
    with closing(chunks):
        for chunk in chunks:
            block = np.asarray(chunk).reshape(-1, channels)
            acc.push(block)
            magnitude = np.abs(block[block != 0.0])
            lsb = min(lsb, float(magnitude.min())) if magnitude.size else lsb
            silent = np.all(np.abs(block) < SILENT_AMPLITUDE, axis=1)
            live = np.flatnonzero(~silent)
            if live.size:
                first_live = pos + int(live[0]) if first_live is None else first_live
                last_live = pos + int(live[-1]) + 1
            edges = np.diff(silent.astype(np.int8), prepend=np.int8(in_run))
            for i in (int(j) for j in np.flatnonzero(edges)):
                if edges[i] > 0:
                    in_run, run_start, run_zero = True, pos + i, False
                    continue
                run_end, s0 = pos + i, max(run_start - pos, 0)
                if (
                    first_live is not None
                    and first_live < run_start
                    and run_end - run_start >= min_len
                    and (run_zero or np.all(block[s0:i] == 0.0, axis=1).any())
                ):
                    bounds.append((run_start, run_end))
                in_run = False
            if in_run and not run_zero:
                run_zero = bool(np.all(block[max(run_start - pos, 0) :] == 0.0, axis=1).any())
            pos += block.shape[0]
    live_bounds, merged = detect_plateau_hole_bounds(
        acc.finish(),
        sample_rate=sr,
        total_frames=pos,
        live_bounds=(first_live or 0, last_live),
        existing_bounds=bounds,
    )
    return GateHoles(sr, channels, pos, live_bounds, merged, 0.0 if math.isinf(lsb) else lsb)


_COMFORT_SPECTRA: BoundedCache[tuple[Path, FileStamp, GateHoles, TrackFloor], _Noise] = (
    BoundedCache(maxsize=8)
)


def _comfort_spectrum(path: Path, holes: GateHoles, floor: TrackFloor) -> _Noise | str:
    stamp = file_stamp(path)
    key = (path, stamp, holes, floor)
    cached = _COMFORT_SPECTRA.get(key)
    if cached is not None and file_stamp(path) == stamp:
        return cached
    held = _hold_noise(path, holes)
    noise = held if isinstance(held, _Noise) else _room_noise(path, holes, floor) or held
    if isinstance(noise, _Noise) and file_stamp(path) == stamp:
        _COMFORT_SPECTRA.put(key, noise)
    return noise


def _comfort_noise(
    project: EpisodeProject, track: Track, path: Path, holes: GateHoles
) -> FillLoop | str:
    del project
    read = track_floor(path)
    if not isinstance(read, LiveFloor):
        return "no noise measured under its speech"
    floor = read.floor
    noise = _comfort_spectrum(path, holes, floor)
    if isinstance(noise, str):
        return noise
    if floor.speech_db is None:
        return "no speech above its noise"
    loop = synthesise_noise(
        noise.psd,
        noise.nfft,
        holes.sample_rate,
        seed_key=f"recorder-gate:{track.id}:{GateFillSource.COMFORT_NOISE.value}",
    )
    noise_db = rms_db(loop)
    if noise_db > floor.speech_db - MIN_BELOW_SPEECH_DB:
        return (
            f"its noise ({noise_db:.1f} dBFS) sits near its speech ({floor.speech_db:.1f} dBFS), "
            "not a floor"
        )
    return FillLoop(loop, noise_db, noise_db, noise.basis, noise.psd, noise.nfft, holes.sample_rate)


def _room_tone_bed(
    project: EpisodeProject, track: Track, path: Path, holes: GateHoles
) -> FillLoop | str:
    del path
    from podcast_mcp.engines.align import load_mono_window

    bed = room_tone_bed(project, track.id)
    if isinstance(bed, BedUnavailable):
        if bed.rejected_checks:
            return f"recorded room-tone bed rejected ({', '.join(bed.rejected_checks)})"
        return "no recorded room-tone bed"
    registered = float(track.room_tone.duration_sec or 0.0) if track.room_tone else 0.0
    if bed.end - bed.start < min(registered, LOOP_SEC) - SPEECH_GUARD_SEC:
        return "recorded room-tone bed has too little clean room tone left to loop"
    samples = load_mono_window(
        bed.path,
        start_sec=bed.start,
        duration_sec=bed.end - bed.start,
        sample_rate=holes.sample_rate,
    )
    measured = measure_noise_psd(samples, holes.sample_rate)
    return FillLoop(
        samples=samples,
        level_db=rms_db(samples),
        noise_db=None,
        psd=measured[0] if measured else None,
        nfft=measured[1] if measured else 0,
        sample_rate=holes.sample_rate,
    )


# Tried in order; the first that yields a loop fills the track. None reads another track.
FILL_SOURCES: tuple[tuple[GateFillSource, FillSourceFn], ...] = (
    (GateFillSource.ROOM_TONE_BED, _room_tone_bed),
    (GateFillSource.COMFORT_NOISE, _comfort_noise),
)


def _quiet_run_noise(
    track_id: str, path: Path, holes: GateHoles, runs: Sequence[tuple[float, float]]
) -> FillLoop | str:
    """Comfort noise read from ``runs``: stretches the caller knows hold no speech.

    The room is read from ``runs`` only. They are trimmed ``SPEECH_GUARD_SEC`` from each end,
    where a word's attack or tail still sits, and the result must sit ``MIN_BELOW_SPEECH_DB``
    under the track's speech, as any fill must.
    """
    read = track_floor(path)
    if not isinstance(read, LiveFloor) or read.floor.speech_db is None:
        return "no noise measured under its speech"
    trimmed = [
        (a + SPEECH_GUARD_SEC, b - SPEECH_GUARD_SEC)
        for a, b in runs
        if b - a > 2 * SPEECH_GUARD_SEC
    ]
    noise = _noise_over_runs(path, holes, trimmed)
    if noise is None:
        return "no quiet stretch of its own long enough to read its room from"
    loop = synthesise_noise(
        noise.psd,
        noise.nfft,
        holes.sample_rate,
        seed_key=f"recorder-gate:{track_id}:{GateFillSource.COMFORT_NOISE.value}",
    )
    noise_db = rms_db(loop)
    if noise_db > read.floor.speech_db - MIN_BELOW_SPEECH_DB:
        return (
            f"its noise ({noise_db:.1f} dBFS) sits near its speech "
            f"({read.floor.speech_db:.1f} dBFS), not a floor"
        )
    return FillLoop(loop, noise_db, noise_db, noise.basis, noise.psd, noise.nfft, holes.sample_rate)


def measure_track_fill(
    project: EpisodeProject,
    track: Track,
    quiet_runs: Sequence[tuple[float, float]] | None = None,
) -> FillLoop | str:
    """The fill the first source gives ``track``'s own room, or why it has none.

    Read from the track's media with or without gate holes. Sources, in order: the recorded bed;
    ``quiet_runs`` (media-clock stretches the caller knows hold no speech, when given); then the
    same comfort noise the recorder-gate fill reads. No source reads another track.
    """
    assert track.media is not None
    path = resolve_under_workspace(project, track.media.path)
    holes = detect_gate_holes(path)
    reasons: list[str] = []
    attempts: list[Callable[[], FillLoop | str]] = [
        lambda: _room_tone_bed(project, track, path, holes),
        *([lambda: _quiet_run_noise(track.id, path, holes, quiet_runs)] if quiet_runs else []),
        lambda: _comfort_noise(project, track, path, holes),
    ]
    for attempt in attempts:
        made = attempt()
        if not isinstance(made, str):
            return made
        reasons.append(made)
    return reasons[-1]


def _write_fill(
    project: EpisodeProject, track_id: str, holes: GateHoles, loop: np.ndarray, fade: int
) -> str:
    """Write the fill once per content digest; returns its workspace-relative path."""
    from podcast_mcp.engines.ffmpeg import FFmpegEngine

    rel = f"{GATE_FILL_DIR}/{track_id}_{_fill_digest(holes, loop, fade)}.flac"
    dest = resolve_under_workspace(project, rel)
    if not dest.is_file():
        render_atomic(
            dest,
            lambda tmp: FFmpegEngine().encode_flac_f32(
                _fill_chunks(holes, loop, fade),
                tmp,
                sample_rate=holes.sample_rate,
                channels=holes.channels,
            ),
        )
    return rel


@dataclass(frozen=True)
class GateFillResult:
    """One track's outcome: its fill, or why it has none."""

    track_id: str
    fill: GateFill | None
    holes: int
    reason: str | None = None
    basis: str | None = None

    def describe(self) -> str:
        if self.fill is not None:
            f = self.fill
            noise = (
                f" (noise under speech {f.noise_db:.1f}, read {self.basis})"
                if f.noise_db is not None and self.basis is not None
                else ""
            )
            what = "comfort noise" if f.source is GateFillSource.COMFORT_NOISE else "room-tone bed"
            return (
                f"{self.track_id}: {f.holes} holes, {f.filled_sec:.1f}s filled with {what} "
                f"at {f.level_db:.1f} dBFS{noise}"
            )
        if not self.holes:
            return f"{self.track_id}: no gate holes"
        return f"{self.track_id}: {self.holes} holes left silent, {self.reason}"


def plan_gate_fill(project: EpisodeProject, track: Track, *, fade_ms: int) -> GateFillResult:
    """Measure ``track``'s holes and write their fill from the first source that has one."""
    assert track.media is not None
    path = resolve_under_workspace(project, track.media.path)
    stamp = file_stamp(path)
    holes = detect_gate_holes(path)
    if not holes.bounds:
        return GateFillResult(track.id, None, 0, "no gate holes")
    reasons: list[str] = []
    for source, fn in FILL_SOURCES:
        made = fn(project, track, path, holes)
        if isinstance(made, str):
            reasons.append(made)
            continue
        fade = round(fade_ms / 1000.0 * holes.sample_rate)
        rel = _write_fill(project, track.id, holes, made.samples, fade)
        if file_stamp(path) != stamp:
            return GateFillResult(track.id, None, len(holes.bounds), "media changed while read")
        fill = GateFill(
            source=source,
            path=rel,
            media_size=stamp.size,
            media_mtime_ns=stamp.mtime_ns,
            holes=len(holes.bounds),
            filled_sec=round(holes.seconds, 3),
            level_db=round(made.level_db, 2),
            noise_db=None if made.noise_db is None else round(made.noise_db, 2),
            fade_ms=fade_ms,
            audio_stream=0 if has_several_audio_streams(path) else None,
        )
        return GateFillResult(track.id, fill, len(holes.bounds), basis=made.basis)
    return GateFillResult(track.id, None, len(holes.bounds), reasons[-1])


def _config(defaults: dict[str, Any]) -> tuple[str, int]:
    cfg = defaults.get("gate_fill") or {}
    mode = str(cfg.get("mode", "auto"))
    if mode not in MODES:
        raise CodedValueError(
            f"gate_fill.mode must be one of {MODES}, not {mode!r}",
            code="pipeline_config_value_invalid",
        )
    fade_ms = int(cfg.get("fade_ms", 10))
    if fade_ms < 0:
        raise CodedValueError(
            "gate_fill.fade_ms must be >= 0. Set it to 0 or more.",
            code="pipeline_config_value_invalid",
        )
    return mode, fade_ms


def fill_gate_holes(project: EpisodeProject, defaults: dict[str, Any]) -> str:
    """Pipeline step: set or clear every dialogue track's ``gate_fill``; returns the summary."""
    mode, fade_ms = _config(defaults)
    tracks = [t for t in project.tracks if t.role == TrackRole.DIALOGUE and t.media]
    if mode == "off":
        cleared = [t.id for t in tracks if t.gate_fill is not None]
        for track in tracks:
            track.gate_fill = None
        return f"off (gate_fill.mode); cleared {len(cleared)} track(s)"
    results: list[GateFillResult] = []
    with resolve_progress_task(
        "fill_gate_holes", "Filling gate holes", total=max(1, len(tracks)), prefer_parent=True
    ) as prog:
        prog.set_phase("measure", f"Measuring {len(tracks)} tracks…")
        for done, track in enumerate(tracks, start=1):
            results.append(plan_gate_fill(project, track, fade_ms=fade_ms))
            prog.advance(1, message=f"Measured {track.id} ({done}/{len(tracks)})")
    # Applied once every track is measured: a failure mid-loop changes no track.
    for track, result in zip(tracks, results, strict=True):
        track.gate_fill = result.fill
    return "; ".join(r.describe() for r in results) or "no dialogue tracks"


def current_gate_fill_path(project: EpisodeProject, track: Track) -> Path | None:
    """The track's fill file while it matches the media it was measured on, else None."""
    fill = track.gate_fill
    if fill is None or track.media is None:
        return None
    try:
        media = resolve_under_workspace(project, track.media.path)
        stamp = file_stamp(media)
        path = resolve_under_workspace(project, fill.path)
    except (OSError, ValueError):
        return None
    if stamp.content != (fill.media_size, fill.media_mtime_ns):
        log.debug("gate fill for %s ignored: its media changed since it was measured", track.id)
        return None
    if fill.audio_stream != 0 and has_several_audio_streams(media):
        log.debug("gate fill for %s ignored: not measured on the first audio stream", track.id)
        return None
    return path if path.is_file() else None


def gate_fill_payload(project: EpisodeProject, track: Track) -> dict[str, Any] | None:
    """What the render hash needs: the fill in force and its file revision."""
    path = current_gate_fill_path(project, track)
    if path is None or track.gate_fill is None:
        return None
    return {
        "fill": track.gate_fill.model_dump(
            mode="json", exclude={"audio_stream"} if track.gate_fill.audio_stream is None else None
        ),
        "file": list(file_stamp(path).content),
    }

"""Post-fade splice rendering, 48 kHz click discrimination, room-floor resolution, and baseline caching."""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

import numpy as np

from podcast_mcp.edits.join_detectors import DetectorHit
from podcast_mcp.edits.recording_slices import Samples
from podcast_mcp.engines.align import read_open_wav_mono_window
from podcast_mcp.engines.clips_ops import clips_abut, clips_for_track, splice_joins
from podcast_mcp.engines.room_tone import room_tone_source_id
from podcast_mcp.engines.room_tone_synth import SYNTH_ID_PREFIX
from podcast_mcp.engines.session_timeline import SessionTimeline, TimelineSec
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.models.timeline import Clip, ClipJoinMode
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.dsp import DIGITAL_SILENCE_DB, clamp01, linear_rms, rms_db
from podcast_mcp.util.process import CalledProcessError
from podcast_mcp.util.tracks import recording_audio_path

if TYPE_CHECKING:
    from podcast_mcp.edits.audio_cache import TrackAudioCache
    from podcast_mcp.edits.join_continuity import JoinContinuityConfig

_HIRES_STEP_MIN_SR = 32000
_STEP_OVER_RMS_MIN = 0.5
_STEP_RATIO_RMS_TRIGGER = 20.0
_STEP_RATIO_MAX_TRIGGER = 5.0
_STEP_SPIKE_CAP = 24.0
_PAD_SEAM_SEC = 0.006

PadSide = Literal["left", "right", "both"]
PadSpan = tuple[str | None, float, float]


def is_room_tone_source_id(source_id: str | None, track_id: str) -> bool:
    """True when ``source_id`` names a track's recorded/extracted or synthesized room-tone bed."""
    if not source_id:
        return False
    return source_id == room_tone_source_id(track_id) or source_id.startswith(SYNTH_ID_PREFIX)


def logged_pad_spans(project: EpisodeProject, track_id: str) -> tuple[PadSpan, ...]:
    """Source spans recorded in ``edit_log`` as inserted room-tone pad tiles for ``track_id``."""
    spans: list[PadSpan] = []
    for record in project.editorial.edit_log:
        samples = record.params.get("pad_samples")
        if not isinstance(samples, (list, tuple)):
            continue
        for sample in samples:
            if not isinstance(sample, dict) or sample.get("track_id") != track_id:
                continue
            lo, hi = sample.get("source_start"), sample.get("source_end")
            if (
                isinstance(lo, (int, float))
                and isinstance(hi, (int, float))
                and not (isinstance(lo, bool) or isinstance(hi, bool))
                and math.isfinite(lo)
                and math.isfinite(hi)
                and hi > lo
            ):
                sid = sample.get("source_id")
                if sid is None or isinstance(sid, str):
                    spans.append((sid, float(lo), float(hi)))
    return tuple(spans)


def is_room_tone_pad_clip(
    clip: Clip,
    track_id: str,
    *,
    pad_spans: Sequence[PadSpan] = (),
) -> bool:
    """True when ``clip`` is a room-tone pad tile (bed, synth bed, or logged own-quiet pad)."""
    if is_room_tone_source_id(clip.source_id, track_id):
        return True
    if not pad_spans:
        return False
    c_lo, c_hi = float(clip.source_start), float(clip.source_end)
    return any(
        sid == clip.source_id and c_lo >= lo - 1e-4 and c_hi <= hi + 1e-4
        for sid, lo, hi in pad_spans
    )


def abutting_splice_joins(clips: Sequence[Clip]) -> list[tuple[Clip, Clip]]:
    """Abutting neighbouring clip pairs whose source is discontinuous (excludes timeline gaps)."""
    return [(prev, cur) for prev, cur in splice_joins(clips) if clips_abut(prev, cur)]


def _pad_side_for_pair(
    prev: Clip,
    cur: Clip,
    *,
    track_id: str | None,
    pad_spans: Sequence[PadSpan] = (),
) -> PadSide | None:
    if not track_id:
        return None
    left_pad = is_room_tone_pad_clip(prev, track_id, pad_spans=pad_spans)
    right_pad = is_room_tone_pad_clip(cur, track_id, pad_spans=pad_spans)
    if left_pad and right_pad:
        return "both"
    if left_pad:
        return "left"
    if right_pad:
        return "right"
    return None


@dataclass(frozen=True)
class JoinBlendSpec:
    """How the render blends the two clip edges at a join."""

    join_in_mode: str = "cut"
    fade_out_ms: float = 0.0
    fade_in_ms: float = 0.0
    pad_side: PadSide | None = None

    @classmethod
    def from_fade(
        cls,
        fade_ms: float | None = None,
        join_in_mode: str = "cut",
    ) -> JoinBlendSpec:
        mode = str(join_in_mode).strip().lower() or "cut"
        dur = max(0.0, float(fade_ms)) if fade_ms is not None else 0.0
        if mode == "cut" or dur <= 0.0:
            return cls("cut", 0.0, 0.0)
        return cls(mode, dur, dur)

    @classmethod
    def from_clips(
        cls,
        prev: Clip,
        cur: Clip,
        *,
        track_id: str | None = None,
        pad_spans: Sequence[PadSpan] = (),
    ) -> JoinBlendSpec:
        pad_side = _pad_side_for_pair(prev, cur, track_id=track_id, pad_spans=pad_spans)
        mode = cur.join_in_mode
        if mode == ClipJoinMode.CUT:
            return cls("cut", 0.0, 0.0, pad_side=pad_side)
        fade_out = max(0.0, float(prev.fade_out_ms))
        fade_in = max(0.0, float(cur.fade_in_ms))
        if mode == ClipJoinMode.CROSSFADE:
            overlap = min(fade_out, fade_in)
            if overlap <= 0.0:
                return cls("cut", 0.0, 0.0, pad_side=pad_side)
            return cls("crossfade", overlap, overlap, pad_side=pad_side)
        if fade_out <= 0.0 and fade_in <= 0.0:
            return cls("cut", 0.0, 0.0, pad_side=pad_side)
        return cls("fade", fade_out, fade_in, pad_side=pad_side)

    @property
    def active(self) -> bool:
        return self.join_in_mode != "cut" and (self.fade_out_ms > 0.0 or self.fade_in_ms > 0.0)

    @property
    def is_pad_transition(self) -> bool:
        return self.active and self.pad_side is not None


@dataclass(frozen=True)
class ResolvedJoin:
    """Resolved source endpoints, source IDs, blend spec, and optional pre-fetched buffers."""

    points: tuple[float, float]
    left_source_id: str | None = None
    right_source_id: str | None = None
    blend: JoinBlendSpec = field(default_factory=JoinBlendSpec)
    left_samples: Samples | None = None
    right_samples: Samples | None = None
    paths: tuple[Path, Path] | None = None


class SourceSampleCache:
    """Per-track decoded mono sample and path cache keyed by ``source_id``."""

    def __init__(
        self,
        project: EpisodeProject,
        track_id: str,
        sample_rate: int,
        *,
        primary_samples: Samples | None = None,
    ) -> None:
        self._project = project
        self._track_id = track_id
        self._sample_rate = sample_rate
        self._samples: dict[str | None, Samples] = {}
        self._by_path: dict[tuple[Path, Path | None], np.ndarray] = {}
        self._paths: dict[str | None, Path | None] = {}
        if primary_samples is not None:
            self._samples[None] = primary_samples

    def path_for(self, source_id: str | None) -> Path | None:
        if source_id not in self._paths:
            try:
                self._paths[source_id] = recording_audio_path(
                    self._project, self._track_id, source_id, from_project=True
                )
            except (CodedValueError, ValueError, OSError):
                self._paths[source_id] = None
        return self._paths[source_id]

    def samples_for(self, source_id: str | None) -> Samples:
        if source_id in self._samples:
            return self._samples[source_id]
        from podcast_mcp.edits.audio_cache import (
            composite_rms_cache,
            is_primary_source,
            source_gate_fill_path,
        )

        if None in self._samples and is_primary_source(self._project, self._track_id, source_id):
            self._samples[source_id] = self._samples[None]
            return self._samples[None]
        path = self.path_for(source_id)
        if path is None:
            empty = np.empty(0, dtype=np.float32)
            self._samples[source_id] = empty
            return empty
        fill_path = source_gate_fill_path(self._project, self._track_id, source_id)
        cache_key = (path, fill_path)
        if cache_key in self._by_path:
            self._samples[source_id] = self._by_path[cache_key]
            return self._samples[source_id]
        from podcast_mcp.engines.align import AudioWindowUnavailableError

        try:
            decoded = composite_rms_cache(path, fill_path, sample_rate=self._sample_rate).samples
        except (
            AudioWindowUnavailableError,
            CalledProcessError,
            CodedValueError,
            ValueError,
            OSError,
        ):
            decoded = np.empty(0, dtype=np.float32)
        self._by_path[cache_key] = decoded
        self._samples[source_id] = decoded
        return decoded


def resolve_join_at(
    project: EpisodeProject,
    track_id: str,
    join_sec: float,
    *,
    timebase: str,
    timeline: SessionTimeline | None = None,
) -> ResolvedJoin:
    """Resolve source endpoints, source IDs, and blend spec for an existing join instant."""
    if timebase == "source":
        return ResolvedJoin((float(join_sec), float(join_sec)))
    clips = clips_for_track(project, track_id)
    pad_spans = logged_pad_spans(project, track_id)
    for prev, cur in abutting_splice_joins(clips):
        if abs(float(cur.timeline_start) - float(join_sec)) <= 1e-3:
            return ResolvedJoin(
                points=(float(prev.source_end), float(cur.source_start)),
                left_source_id=prev.source_id,
                right_source_id=cur.source_id,
                blend=JoinBlendSpec.from_clips(prev, cur, track_id=track_id, pad_spans=pad_spans),
            )
    st = timeline or SessionTimeline(project)
    mapped = st.timeline_to_source(track_id, TimelineSec(join_sec))
    if mapped is None:
        raise CodedValueError(
            f"timeline join {join_sec} falls in a gap on track {track_id!r}. Pick a join point on a clip.",
            code="no_clip_at_time",
        )
    covering = next(
        (c for c in clips if c.timeline_start - 1e-6 <= join_sec <= c.timeline_end + 1e-6),
        None,
    )
    sid = covering.source_id if covering is not None else None
    return ResolvedJoin((float(mapped), float(mapped)), left_source_id=sid, right_source_id=sid)


def resolve_join_buffers(
    project: EpisodeProject,
    track_id: str,
    info: ResolvedJoin,
    primary_samples: Samples,
    sample_rate: int,
) -> tuple[Samples, Samples, tuple[Path, Path] | None]:
    """Return ``(left_samples, right_samples, paths)`` for ``info``, decoding extra sources once."""
    if info.left_samples is not None and info.right_samples is not None:
        return info.left_samples, info.right_samples, info.paths
    if info.left_source_id is None and info.right_source_id is None:
        return primary_samples, primary_samples, info.paths
    cache = SourceSampleCache(project, track_id, sample_rate, primary_samples=primary_samples)
    left_samples = cache.samples_for(info.left_source_id)
    right_samples = cache.samples_for(info.right_source_id)
    paths = info.paths
    if paths is None:
        lp, rp = cache.path_for(info.left_source_id), cache.path_for(info.right_source_id)
        paths = (lp, rp) if lp is not None and rp is not None else None
    return left_samples, right_samples, paths


def build_track_resolved_joins(
    project: EpisodeProject,
    track_id: str,
    joins: Sequence[tuple[Clip, Clip]],
    primary_samples: Samples,
    sample_rate: int,
) -> list[ResolvedJoin]:
    """Resolve all abutting joins on one track with a shared per-source decode and path cache."""
    cache = SourceSampleCache(project, track_id, sample_rate, primary_samples=primary_samples)
    pad_spans = logged_pad_spans(project, track_id)
    resolved: list[ResolvedJoin] = []
    for prev, cur in joins:
        lp, rp = cache.path_for(prev.source_id), cache.path_for(cur.source_id)
        resolved.append(
            ResolvedJoin(
                points=(float(prev.source_end), float(cur.source_start)),
                left_source_id=prev.source_id,
                right_source_id=cur.source_id,
                blend=JoinBlendSpec.from_clips(prev, cur, track_id=track_id, pad_spans=pad_spans),
                left_samples=cache.samples_for(prev.source_id),
                right_samples=cache.samples_for(cur.source_id),
                paths=(lp, rp) if lp is not None and rp is not None else None,
            )
        )
    return resolved


def render_join_abutment_with_seam(
    left: np.ndarray,
    right: np.ndarray,
    *,
    sr: int,
    fade_ms: float | None = None,
    join_in_mode: str = "cut",
    fade_out_ms: float | None = None,
    fade_in_ms: float | None = None,
) -> tuple[np.ndarray, int, int]:
    """Render ``left`` and ``right`` across a join and return ``(audio, seam_lo, seam_hi)``.

    ``[seam_lo, seam_hi)`` marks the transition span in the rendered array (a single seam
    index when un-faded, or the overlap/fade interval when faded/crossfaded).
    """
    left_64 = np.asarray(left, dtype=np.float64)
    right_64 = np.asarray(right, dtype=np.float64)
    mode = str(join_in_mode).strip().lower() or "cut"
    f_out = max(0.0, float(fade_out_ms if fade_out_ms is not None else (fade_ms or 0.0)))
    f_in = max(0.0, float(fade_in_ms if fade_in_ms is not None else (fade_ms or 0.0)))

    if mode == "crossfade":
        overlap_ms = (
            min(f_out, f_in) if (fade_out_ms is not None or fade_in_ms is not None) else f_out
        )
        n = min(round(overlap_ms * sr / 1000.0), left_64.size, right_64.size)
        if n >= 2:
            t = np.linspace(0.0, 1.0, n, dtype=np.float64)
            blended = left_64[-n:] * np.cos(0.5 * np.pi * t) + right_64[:n] * np.sin(
                0.5 * np.pi * t
            )
            seam_lo = left_64.size - n
            rendered = np.concatenate([left_64[:-n], blended, right_64[n:]])
            return rendered, seam_lo, seam_lo + n

    if mode == "fade" and (f_out > 0.0 or f_in > 0.0):
        out_arr = left_64.copy()
        in_arr = right_64.copy()
        n_out = min(round(f_out * sr / 1000.0), out_arr.size)
        n_in = min(round(f_in * sr / 1000.0), in_arr.size)
        if n_out >= 2:
            ramp_out = 0.5 * (1.0 + np.cos(np.pi * np.linspace(0.0, 1.0, n_out, dtype=np.float64)))
            out_arr[-n_out:] *= ramp_out
        if n_in >= 2:
            ramp_in = 0.5 * (1.0 - np.cos(np.pi * np.linspace(0.0, 1.0, n_in, dtype=np.float64)))
            in_arr[:n_in] *= ramp_in
        rendered = np.concatenate([out_arr, in_arr])
        return rendered, left_64.size - n_out, left_64.size + n_in

    rendered = np.concatenate([left_64, right_64])
    return rendered, left_64.size, left_64.size


def render_join_abutment(
    left: np.ndarray,
    right: np.ndarray,
    *,
    sr: int,
    fade_ms: float | None = None,
    join_in_mode: str = "cut",
    fade_out_ms: float | None = None,
    fade_in_ms: float | None = None,
) -> np.ndarray:
    """Render ``left`` and ``right`` across a ``cut``, ``fade``, or ``crossfade`` join."""
    return render_join_abutment_with_seam(
        left,
        right,
        sr=sr,
        fade_ms=fade_ms,
        join_in_mode=join_in_mode,
        fade_out_ms=fade_out_ms,
        fade_in_ms=fade_in_ms,
    )[0]


def _seam_step_spike(region: np.ndarray, seam_idx: int, local_rms: float, sr: int) -> float:
    """Measure an isolated 1-sample DC/phase step discontinuity at a high-rate un-faded seam."""
    if sr < _HIRES_STEP_MIN_SR or region.size < 8 or seam_idx <= 2 or seam_idx >= region.size - 2:
        return 0.0
    d1 = np.abs(np.diff(region))
    s_lo = max(0, seam_idx - 2)
    s_hi = min(d1.size, seam_idx + 1)
    seam_step = float(np.max(d1[s_lo:s_hi])) if s_hi > s_lo else 0.0
    if seam_step / local_rms < _STEP_OVER_RMS_MIN:
        return 0.0
    bg = np.concatenate([d1[: max(0, seam_idx - 3)], d1[min(d1.size, seam_idx + 2) :]])
    if bg.size < 4:
        return 0.0
    bg_rms = linear_rms(bg, epsilon=1e-20)
    bg_max = float(np.max(bg))
    ratio_rms = seam_step / (bg_rms + 1e-8)
    ratio_max = seam_step / (bg_max + 1e-8)
    if ratio_rms < _STEP_RATIO_RMS_TRIGGER or ratio_max < _STEP_RATIO_MAX_TRIGGER:
        return 0.0
    return min(_STEP_SPIKE_CAP, ratio_rms)


def measure_click_spike(
    left: np.ndarray,
    right: np.ndarray,
    *,
    sr: int,
    blend: JoinBlendSpec | None = None,
    window_samples: int | None = None,
) -> float | None:
    """Evaluate click discontinuity on the post-fade/post-crossfade rendered join abutment."""
    if min(left.size, right.size) < 4:
        return None
    spec = blend or JoinBlendSpec()
    rendered, seam_lo, seam_hi = render_join_abutment_with_seam(
        left,
        right,
        sr=sr,
        join_in_mode=spec.join_in_mode,
        fade_out_ms=spec.fade_out_ms,
        fade_in_ms=spec.fade_in_ms,
    )
    margin = window_samples if window_samples is not None else max(32, round(0.002 * sr))
    lo = max(0, seam_lo - margin)
    hi = min(rendered.size, seam_hi + margin)
    region = rendered[lo:hi]
    if region.size < 8:
        return None
    d2 = np.diff(np.diff(region))
    local_rms = linear_rms(region, epsilon=1e-20) + 1e-8
    spike = float(np.max(np.abs(d2))) / local_rms if d2.size else 0.0
    if not spec.active:
        spike = max(spike, _seam_step_spike(region, seam_lo - lo, local_rms, sr))
    return spike


_UNSET_FILL: Any = object()


def hires_pair_kwargs(
    primary: Path,
    fill_path: Path | None,
    left_path: Path,
    right_path: Path,
) -> dict[str, Any]:
    """Optional ``right_path`` / gate-fill kwargs for a high-rate splice window."""
    kw: dict[str, Any] = {}
    if right_path != left_path:
        kw["right_path"] = right_path
    if fill_path is not None:
        left_fill = fill_path if left_path == primary else None
        right_fill = fill_path if right_path == primary else None
        if left_fill is not None or right_fill is not None:
            kw["fill_path"] = left_fill
            kw["right_fill_path"] = right_fill
    return kw


def load_hires_pair_for_paths(
    path: Path,
    points: tuple[float, float],
    *,
    side_sec: float,
    sample_rate: int,
    right_path: Path | None = None,
    fill_path: Path | None = None,
    right_fill_path: Any = _UNSET_FILL,
) -> tuple[np.ndarray, np.ndarray]:
    """Load left and right high-rate windows, compositing primary gate fill per side."""
    from podcast_mcp.edits.audio_cache import load_composited_window, load_hires_splice_pair

    rpath = path if right_path is None else right_path
    rfill: Path | None = fill_path if right_fill_path is _UNSET_FILL else right_fill_path
    if rpath == path and rfill == fill_path:
        return load_hires_splice_pair(
            path, points, side_sec=side_sec, sample_rate=sample_rate, fill_path=fill_path
        )
    left = load_composited_window(
        path,
        fill_path,
        start_sec=max(0.0, points[0] - side_sec),
        duration_sec=side_sec,
        sample_rate=sample_rate,
    )
    right = load_composited_window(
        rpath, rfill, start_sec=max(0.0, points[1]), duration_sec=side_sec, sample_rate=sample_rate
    )
    return left, right


def _fade_ramp_sides(
    left: np.ndarray, right: np.ndarray, *, sr: int, blend: JoinBlendSpec
) -> tuple[np.ndarray, np.ndarray]:
    """Return ``(out_arr, in_arr)`` after applying ``fade`` ramps (or raw arrays for ``crossfade``)."""
    out_arr = np.asarray(left, dtype=np.float64).copy()
    in_arr = np.asarray(right, dtype=np.float64).copy()
    if blend.join_in_mode == "fade":
        n_out = min(round(blend.fade_out_ms * sr / 1000.0), out_arr.size)
        n_in = min(round(blend.fade_in_ms * sr / 1000.0), in_arr.size)
        if n_out >= 2:
            out_arr[-n_out:] *= 0.5 * (
                1.0 + np.cos(np.pi * np.linspace(0.0, 1.0, n_out, dtype=np.float64))
            )
        if n_in >= 2:
            in_arr[:n_in] *= 0.5 * (
                1.0 - np.cos(np.pi * np.linspace(0.0, 1.0, n_in, dtype=np.float64))
            )
    return out_arr, in_arr


def score_pad_transition(
    left: np.ndarray,
    right: np.ndarray,
    *,
    sample_rate: int,
    config: JoinContinuityConfig,
    blend: JoinBlendSpec,
) -> tuple[float, list[DetectorHit]]:
    """Score a faded room-tone pad transition (#978) without dialogue-splice continuity detectors."""
    hits: list[DetectorHit] = []
    spike = measure_click_spike(left, right, sr=sample_rate, blend=blend)
    if spike is not None:
        hits.append(
            DetectorHit(
                "click",
                clamp01(spike / 12.0),
                config.weight_click,
                {"spike_over_rms": round(spike, 4)},
            )
        )

    seam_n = min(left.size, right.size, max(8, round(_PAD_SEAM_SEC * sample_rate)))
    out_arr, in_arr = _fade_ramp_sides(left, right, sr=sample_rate, blend=blend)
    pre_db = rms_db(out_arr[-seam_n:])
    post_db = rms_db(in_arr[:seam_n])

    refs = [
        v
        for v in (config.room_db, config.inaudible_floor_db)
        if v is not None and math.isfinite(v) and v > DIGITAL_SILENCE_DB
    ]
    floor_ref = max(refs) if refs else -math.inf
    jump = abs(max(post_db, floor_ref) - max(pre_db, floor_ref))
    hits.append(
        DetectorHit(
            "level_jump",
            clamp01(jump / 12.0),
            config.weight_level,
            {"jump_db": round(jump, 3), "pre_db": round(pre_db, 2), "post_db": round(post_db, 2)},
        )
    )

    left_floor = rms_db(left) if blend.pad_side in ("left", "both") else rms_db(left[-seam_n:])
    right_floor = rms_db(right) if blend.pad_side in ("right", "both") else rms_db(right[:seam_n])
    nf = abs(max(right_floor, floor_ref) - max(left_floor, floor_ref))
    room_db = config.room_db
    if room_db is not None and math.isfinite(room_db) and room_db > DIGITAL_SILENCE_DB:
        if blend.pad_side in ("left", "both"):
            nf = max(nf, max(0.0, left_floor - room_db))
        if blend.pad_side in ("right", "both"):
            nf = max(nf, max(0.0, right_floor - room_db))
        reported_floor = round(room_db, 2)
    else:
        reported_floor = round(min(left_floor, right_floor), 2)
    hits.append(
        DetectorHit(
            "noise_floor",
            clamp01(nf / 10.0),
            config.weight_noise_floor,
            {"floor_delta_db": round(nf, 3), "noise_floor_db": reported_floor},
        )
    )

    wsum = sum(h.weight for h in hits) or 1.0
    risk = sum(h.score * h.weight for h in hits) / wsum
    return float(risk), hits


def score_open_wav_pair(
    left_reader: Any,
    right_reader: Any,
    points: tuple[float, float],
    *,
    side_sec: float,
    sample_rate: int,
    blend: JoinBlendSpec | None = None,
) -> float | None:
    """Read bounded mono windows from open WAV readers and score 48 kHz click discontinuity."""
    import wave

    try:
        left, _ = read_open_wav_mono_window(
            left_reader,
            start_sec=max(0.0, points[0] - side_sec),
            duration_sec=side_sec,
            out_rate=sample_rate,
        )
        right, _ = read_open_wav_mono_window(
            right_reader, start_sec=max(0.0, points[1]), duration_sec=side_sec, out_rate=sample_rate
        )
    except (OSError, ValueError, wave.Error):
        return None
    return score_hires_pair(left, right, side_sec=side_sec, sample_rate=sample_rate, blend=blend)


def score_hires_pair(
    left: np.ndarray,
    right: np.ndarray,
    *,
    side_sec: float,
    sample_rate: int,
    blend: JoinBlendSpec | None = None,
) -> float | None:
    """Score a 48 kHz splice window post-fade (or raw abutment when ``blend`` is inactive)."""
    side = int(side_sec * sample_rate)
    l_seg = np.asarray(left)[-side:]
    r_seg = np.asarray(right)[:side]
    if blend is not None and blend.active:
        return measure_click_spike(l_seg, r_seg, sr=sample_rate, blend=blend)
    win = np.concatenate([l_seg, r_seg]).astype(np.float64)
    if win.size < 64:
        return None
    d2 = np.diff(np.diff(win))
    local = float(np.sqrt(np.mean(win * win)) + 1e-8)
    spike = float(np.max(np.abs(d2))) / local
    return max(spike, _seam_step_spike(win, l_seg.size, local, sample_rate))


def resolve_noise_floor_hit(
    left_floor_db: float,
    right_floor_db: float,
    config: JoinContinuityConfig,
) -> DetectorHit:
    """Score noise-floor continuity using ``LevelProfile.room_db`` on active-speech joins.

    A 45 ms splice window inside active speech contains no room-tone frames, so its 10th
    percentile reads syllable RMS instead of the track's noise floor. When ``config.room_db``
    is set from ``LevelProfile``, active-speech joins report ``config.room_db`` with zero
    floor delta while keeping ``config.weight_noise_floor`` so ``wsum`` and baseline
    calibration remain consistent, while joins with at least one quiet/gated side keep full
    floor-jump detection.
    """
    room_db = config.room_db
    if room_db is not None and math.isfinite(room_db):
        if room_db > DIGITAL_SILENCE_DB:
            speech_cutoff = (
                config.voice_floor_db if math.isfinite(config.voice_floor_db) else room_db + 6.0
            )
            if left_floor_db > speech_cutoff and right_floor_db > speech_cutoff:
                return DetectorHit(
                    "noise_floor",
                    0.0,
                    config.weight_noise_floor,
                    {"floor_delta_db": 0.0, "noise_floor_db": round(room_db, 2)},
                )
        nf = abs(left_floor_db - right_floor_db)
        return DetectorHit(
            "noise_floor",
            clamp01(nf / 10.0),
            config.weight_noise_floor,
            {"floor_delta_db": round(nf, 3), "noise_floor_db": round(room_db, 2)},
        )
    nf = abs(left_floor_db - right_floor_db)
    return DetectorHit(
        "noise_floor",
        clamp01(nf / 10.0),
        config.weight_noise_floor,
        {
            "floor_delta_db": round(nf, 3),
            "noise_floor_db": round(min(left_floor_db, right_floor_db), 2),
        },
    )


def resolve_proposed_cut_source_bounds(
    project: EpisodeProject,
    track_id: str,
    cut_start: float,
    cut_end: float,
    *,
    timebase: str,
) -> tuple[float, float]:
    """Map a proposed cut range to source seconds, raising CodedValueError on invalid ranges."""
    if cut_end <= cut_start:
        raise CodedValueError(
            "cut_end must be > cut_start. Pick a cut_end later than cut_start.",
            code="range_end_before_start",
        )
    if timebase != "timeline":
        return float(cut_start), float(cut_end)
    st = SessionTimeline(project)
    mapped0 = st.timeline_to_source(track_id, TimelineSec(cut_start))
    mapped1 = st.timeline_to_source(track_id, TimelineSec(cut_end))
    if mapped0 is None or mapped1 is None:
        raise CodedValueError(
            f"timeline cut {cut_start}->{cut_end} falls in a gap on track {track_id!r}. Pick a range inside the track's clips.",
            code="no_clip_at_time",
        )
    return float(mapped0), float(mapped1)


def resolve_cached_baseline(
    track_cache: TrackAudioCache | None,
    samples: np.ndarray,
    cfg: JoinContinuityConfig,
    compute: Callable[[np.ndarray, int, JoinContinuityConfig], float | None],
) -> tuple[float | None, bool]:
    """Resolve a track-local ``natural_p95`` once per ``TrackAudioCache`` and config."""
    if not cfg.calibrate:
        return None, False
    if track_cache is not None and track_cache.waveform.sample_rate == cfg.sample_rate:
        value = track_cache.cached_join_baseline(
            cfg, lambda: compute(samples, cfg.sample_rate, cfg)
        )
        return value, True
    return None, False


def compute_natural_baseline_p95(
    samples: Samples,
    sr: int,
    config: JoinContinuityConfig,
    score_mid: Callable[[Samples, int, int, JoinContinuityConfig], float],
) -> float | None:
    """Compute the 95th-percentile self-join risk across ``config.calibrate_n`` random points."""
    side = max(8, int(config.side_sec * sr))
    need = side * 2 + 8
    if samples.size < need * 4:
        return None
    gen = np.random.default_rng(0)
    lo = side + 1
    hi = samples.size - side - 1
    if hi <= lo:  # pragma: no cover
        return None
    risks = [
        score_mid(samples, sr, int(gen.integers(lo, hi)), config) for _ in range(config.calibrate_n)
    ]
    if len(risks) < 5:  # pragma: no cover
        return None
    p95 = float(np.percentile(risks, 95))
    return p95 if p95 > 1e-6 else None


def apply_baseline_calibration(
    risk: float,
    reasons: list[str],
    samples: Samples,
    cfg: JoinContinuityConfig,
    natural_p95: float | None,
    baseline_ready: bool,
    compute_baseline: Callable[[Samples, int, JoinContinuityConfig], float | None],
) -> tuple[float, bool, float | None]:
    """Escalate a passable splice risk to review when it exceeds ``natural_p95 * margin``."""
    if not cfg.calibrate:
        return risk, False, None
    natural = natural_p95 if baseline_ready else compute_baseline(samples, cfg.sample_rate, cfg)
    if natural is None:
        return risk, False, None
    gate = natural * cfg.calibrate_margin
    if risk > gate and risk < cfg.review_below:
        reasons.append(
            f"above natural p95xmargin ({natural:.2f}x{cfg.calibrate_margin:.2f}={gate:.2f})"
        )
        risk = max(risk, cfg.review_below)
    return risk, True, natural

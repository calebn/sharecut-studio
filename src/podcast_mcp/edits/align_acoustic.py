"""Waveform cross-correlation that confirms small bleed offsets and large moves."""

from __future__ import annotations

import statistics
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np

from podcast_mcp.edits.align_plan import (
    LOCKED_METHODS,
    REFERENCE_METHOD,
    UNCONFIRMED_HOLD,
    UNSURE_METHODS,
    ClipAlignPlan,
)
from podcast_mcp.engines.align import ACOUSTIC_MIN_PEAK_Z, ROBUST_CLIP_SIGMA
from podcast_mcp.engines.clip_sources import resolve_clip_audio_path
from podcast_mcp.engines.play_audit import probe_wav_duration_sec
from podcast_mcp.engines.transcript_align import raise_if_cancelled
from podcast_mcp.models import Clip, EpisodeProject, Track
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.process import CalledProcessError

LARGE_MOVE_MIN_PEAK = 0.1
ACOUSTIC_CONFIRM_MIN_WINDOWS = 3
_ACOUSTIC_METHODS = frozenset({"bleed_acoustic", "bleed_near_identity"})
ACOUSTIC_MIN_PEAK = 0.05
ACOUSTIC_FLOOR_SEC = 0.05  # |lag| below this → treat as synced
ACOUSTIC_AGREE_SEC = 0.25  # |acoustic - bleed| must agree when both present
ACOUSTIC_WINDOW_SEC = 8.0
ACOUSTIC_MIN_WINDOW_SEC = 2.0
ACOUSTIC_MAX_LAG_SEC = 1.0


@dataclass
class AcousticOffset:
    """Clip-geometry signed lag: negative advances source (trim), positive delays it."""

    offset_sec: float
    peak: float
    n_windows: int
    detail: str


@dataclass(frozen=True)
class _AcousticCheck:
    min_peak: float
    floor_sec: float
    agree_sec: float
    fn: Callable[[Path, Path], AcousticOffset | None] | None


def resolve_clip_wav(project: EpisodeProject, track: Track, clip: Clip) -> Path | None:
    """Resolve on-disk WAV for a dialogue clip (primary media or sources[] row)."""
    try:
        path = resolve_clip_audio_path(project, track, clip)
    except (ValueError, FileNotFoundError, OSError):
        return None
    return path if path.is_file() else None


def _acoustic_window_and_starts(
    duration_sec: float | None,
    *,
    window_sec: float,
    max_lag_sec: float,
    starts: list[float] | None,
) -> tuple[float, list[float]]:
    """Fit xcorr window and start times to file duration. ``window_sec`` is a cap."""
    if starts is not None:
        win = window_sec
        if duration_sec is not None and duration_sec > 0:
            win = min(window_sec, max(0.1, duration_sec))
        return win, list(starts)
    if duration_sec is None or duration_sec <= 0:
        return window_sec, [float(s) for s in range(15, 400, 10)]
    win = min(window_sec, max(ACOUSTIC_MIN_WINDOW_SEC, duration_sec - max_lag_sec))
    win = min(max(0.1, win), duration_sec)
    last = max(0.0, duration_sec - win)
    out = [0.0]
    mid = last / 2.0
    if mid > 0.05:
        out.append(mid)
    t = 15.0
    while t <= last + 1e-9:
        out.append(t)
        t += 10.0
    uniq = sorted({round(s, 3) for s in out if 0.0 <= s <= last + 1e-9})
    return win, uniq


def _acoustic_window_pairs(
    reference: Path,
    source: Path,
    *,
    window_sec: float,
    max_lag_sec: float,
    starts: list[float] | None,
    source_starts: list[float] | None,
    source_shift_sec: float,
) -> tuple[float, list[tuple[float, float]]]:
    """Compute bounded ``(ref_start, src_start)`` window pairs for both audio files."""
    ref_dur = probe_wav_duration_sec(reference)
    src_dur = probe_wav_duration_sec(source)
    known_durs = [d for d in (ref_dur, src_dur) if d is not None]
    win, ref_starts = _acoustic_window_and_starts(
        min(known_durs, default=None),
        window_sec=window_sec,
        max_lag_sec=max_lag_sec,
        starts=starts,
    )
    resolved_src_starts = (
        [s - source_shift_sec for s in ref_starts] if source_starts is None else source_starts
    )
    pairs: list[tuple[float, float]] = []
    for ref_start, src_start in zip(ref_starts, resolved_src_starts, strict=True):
        if ref_start < 0 or src_start < 0:
            continue
        if ref_dur is not None and ref_start > max(0.0, ref_dur - win):
            continue
        if src_dur is not None and src_start > max(0.0, src_dur - win):
            continue
        pairs.append((ref_start, src_start))
    return win, pairs


def _score_acoustic_windows(
    reference: Path,
    source: Path,
    pairs: list[tuple[float, float]],
    *,
    window_sec: float,
    max_lag_sec: float,
    min_peak: float,
    cancel_check: Callable[[], bool] | None,
    sample_rate: int = 8000,
    min_rms: float = 0.01,
) -> tuple[list[float], list[float], int, int]:
    """Load each window pair, compute xcorr lag/peak, and stop once 5 agree."""
    from podcast_mcp.engines.align import (
        MonoWindowReader,
        estimate_offset_from_arrays,
        load_mono_window,
    )

    offsets: list[float] = []
    peaks: list[float] = []
    n_tried = 0
    n_decode_error = 0
    with MonoWindowReader(reference) as ref_reader, MonoWindowReader(source) as src_reader:
        for ref_start, src_start in pairs:
            raise_if_cancelled(cancel_check)
            n_tried += 1
            try:
                ref = load_mono_window(
                    reference,
                    start_sec=ref_start,
                    duration_sec=window_sec,
                    sample_rate=sample_rate,
                    reader=ref_reader,
                )
                src = load_mono_window(
                    source,
                    start_sec=src_start,
                    duration_sec=window_sec,
                    sample_rate=sample_rate,
                    reader=src_reader,
                )
            except (OSError, ValueError, CalledProcessError):
                n_decode_error += 1
                continue
            if (
                float(np.sqrt(np.mean(ref**2))) < min_rms
                or float(np.sqrt(np.mean(src**2))) < min_rms
            ):
                continue
            try:
                result = estimate_offset_from_arrays(
                    ref,
                    src,
                    max_lag_sec=max_lag_sec,
                    sample_rate=sample_rate,
                    reference=reference,
                    source=source,
                    clip_sigma=ROBUST_CLIP_SIGMA,
                )
            except (OSError, ValueError, CalledProcessError):
                n_decode_error += 1
                continue
            z = result.peak_z or 0.0  # NaN fails both comparisons below
            if not (result.correlation_peak >= min_peak and z >= ACOUSTIC_MIN_PEAK_Z):
                continue
            offsets.append(-float(result.offset_sec))
            peaks.append(float(result.correlation_peak))
            if len(offsets) >= 5:
                med = float(statistics.median(offsets))
                if all(abs(o - med) <= ACOUSTIC_AGREE_SEC for o in offsets[-5:]):
                    break
    return offsets, peaks, n_tried, n_decode_error


def acoustic_clip_offset(
    reference: Path,
    source: Path,
    *,
    max_lag_sec: float = ACOUSTIC_MAX_LAG_SEC,
    window_sec: float = ACOUSTIC_WINDOW_SEC,
    starts: list[float] | None = None,
    source_starts: list[float] | None = None,
    min_peak: float = ACOUSTIC_MIN_PEAK,
    source_shift_sec: float = 0.0,
    cancel_check: Callable[[], bool] | None = None,
) -> AcousticOffset | None:
    """Median multi-window lag in clip-geometry sign (not estimate_offset_sec's mix delay).

    Uses ``-estimate_offset_sec(ref, source)`` so positive delays the source clip and
    negative advances it (``source_start`` trim) — matching ``offset_to_clip_geometry``.

    Source windows start at ``ref_start - source_shift_sec`` (confirm a candidate plan
    offset; the residual lag is returned).
    """
    if starts is not None and source_starts is not None and len(source_starts) != len(starts):
        raise CodedValueError(
            "source_starts must match starts. Pass one source start per start.",
            code="align_starts_mismatch",
        )
    fit_window_sec, pairs = _acoustic_window_pairs(
        reference,
        source,
        window_sec=window_sec,
        max_lag_sec=max_lag_sec,
        starts=starts,
        source_starts=source_starts,
        source_shift_sec=source_shift_sec,
    )
    offsets, peaks, n_tried, n_decode_error = _score_acoustic_windows(
        reference,
        source,
        pairs,
        window_sec=fit_window_sec,
        max_lag_sec=max_lag_sec,
        min_peak=min_peak,
        cancel_check=cancel_check,
    )
    if not offsets:
        if n_tried > 0 and n_decode_error == n_tried:
            raise RuntimeError(
                f"acoustic confirm failed: could not decode any window ({reference} / {source})"
            )
        return None
    med = float(statistics.median(offsets))
    peak = float(statistics.median(peaks))
    return AcousticOffset(
        offset_sec=med,
        peak=peak,
        n_windows=len(offsets),
        detail=f"acoustic median={med:+.3f}s peak={peak:.3f} n={len(offsets)}",
    )


def _confirm_small_bleed(
    bleed_off: float,
    *,
    bleed_detail: str | None,
    ref_audio: Path | None,
    src_audio: Path | None,
    check: _AcousticCheck,
    cancel_check: Callable[[], bool] | None = None,
) -> tuple[str, float, str]:
    """Return (method, offset, detail) for |bleed| below identity threshold."""
    acoustic: AcousticOffset | None = None
    if check.fn is not None:
        # Tests inject a stub; paths may be missing for fixture projects.
        acoustic = check.fn(ref_audio or Path("ref"), src_audio or Path("src"))
    elif ref_audio is not None and src_audio is not None:
        acoustic = acoustic_clip_offset(
            ref_audio,
            src_audio,
            min_peak=check.min_peak,
            cancel_check=cancel_check,
        )

    if acoustic is None:
        return (
            "bleed_near_identity",
            0.0,
            f"bleed |Δt|={abs(bleed_off):.2f}s; no acoustic confirm; held at 0"
            + (f"; {bleed_detail}" if bleed_detail else ""),
        )

    if abs(acoustic.offset_sec) < check.floor_sec:
        return (
            "bleed_near_identity",
            0.0,
            f"bleed |Δt|={abs(bleed_off):.2f}s; {acoustic.detail}; synced; held at 0",
        )

    same_sign = bleed_off == 0.0 or (acoustic.offset_sec * bleed_off) > 0
    agrees = abs(acoustic.offset_sec - bleed_off) <= check.agree_sec
    if same_sign and agrees:
        return (
            "bleed_acoustic",
            acoustic.offset_sec,
            f"{acoustic.detail}; bleed={bleed_off:+.3f}s"
            + (f"; {bleed_detail}" if bleed_detail else ""),
        )

    return (
        "bleed_near_identity",
        0.0,
        f"bleed={bleed_off:+.3f}s disagrees with {acoustic.detail}; held at 0",
    )


def kept_in_place(
    scored: ClipAlignPlan, in_place: ClipAlignPlan, together: bool, large_move_sec: float
) -> ClipAlignPlan:
    """The scored plan for a clip beside a room recording, or its place when that says more.

    Only the waveforms themselves prove a move. Without them a clip that one clock placed with
    the reference stays locked. Another one also stays, but a person is asked when the words
    and pauses put it elsewhere.
    """
    place = in_place.offset_sec
    if scored.method == "bleed_acoustic" or scored.acoustic_confirmed:
        return replace(scored, room_offset_sec=place)
    if together:
        return in_place
    if scored.method in UNSURE_METHODS:
        return replace(scored, offset_sec=place, room_offset_sec=place)
    if abs(scored.offset_sec - place) <= large_move_sec:
        return replace(scored, room_offset_sec=place)
    return replace(
        scored,
        offset_sec=place,
        method=UNCONFIRMED_HOLD,
        candidate_offset_sec=scored.offset_sec,
        room_offset_sec=place,
        detail=f"{scored.detail}; no waveform proof, left where it was - listen and nudge if real",
    )


def _confirm_large_move(
    plan: ClipAlignPlan,
    *,
    ref_audio: Path | None,
    src_audio: Path | None,
    large_move_sec: float,
    min_peak: float,
    agree_sec: float,
    confirm_fn: Callable[[Path, Path, float], AcousticOffset | None] | None,
    prev_plan: ClipAlignPlan | None,
    cancel_check: Callable[[], bool] | None = None,
) -> ClipAlignPlan:
    """Keep a move above ``large_move_sec`` only when waveform xcorr confirms it.

    Unconfirmed candidates are held at identity (``unconfirmed_hold``) and kept in
    ``candidate_offset_sec`` so a person can listen and nudge.
    """
    if (
        plan.method in LOCKED_METHODS | _ACOUSTIC_METHODS | {REFERENCE_METHOD}
        or abs(plan.offset_sec) <= large_move_sec
    ):
        return plan
    candidate = plan.offset_sec
    if (
        prev_plan is not None
        and prev_plan.candidate_offset_sec is not None
        and abs(prev_plan.candidate_offset_sec - candidate) < 1e-9
        and prev_plan.acoustic_confirmed is not None
    ):
        return replace(prev_plan)

    acoustic: AcousticOffset | None = None
    if confirm_fn is not None:
        acoustic = confirm_fn(ref_audio or Path("ref"), src_audio or Path("src"), candidate)
        why = acoustic.detail if acoustic is not None else "no correlated window"
    elif ref_audio is not None and src_audio is not None:
        try:
            acoustic = acoustic_clip_offset(
                ref_audio,
                src_audio,
                source_shift_sec=candidate,
                min_peak=min_peak,
                cancel_check=cancel_check,
            )
        except RuntimeError as exc:
            if not str(exc).startswith("acoustic confirm failed: could not decode any window"):
                raise
            why = str(exc)
        else:
            why = acoustic.detail if acoustic is not None else "no correlated window"
    else:
        why = "no audio to cross-correlate"

    if (
        acoustic is not None
        and acoustic.n_windows >= ACOUSTIC_CONFIRM_MIN_WINDOWS
        and abs(acoustic.offset_sec) <= agree_sec
    ):
        return replace(
            plan,
            offset_sec=candidate + acoustic.offset_sec,
            candidate_offset_sec=candidate,
            acoustic_confirmed=True,
            detail=f"{plan.detail}; confirmed by {acoustic.detail}",
        )
    return replace(
        plan,
        offset_sec=0.0,
        method=UNCONFIRMED_HOLD,
        candidate_offset_sec=candidate,
        acoustic_confirmed=False,
        detail=(
            f"{plan.method} candidate {candidate:+.2f}s not confirmed by waveform xcorr "
            f"({why}); held at 0 - listen and nudge if real; {plan.detail}"
        ),
    )

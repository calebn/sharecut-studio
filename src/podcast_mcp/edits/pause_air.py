"""The stretches of a pause that hold nothing but room (#1055, #2168)."""

from __future__ import annotations

from collections.abc import Sequence

from podcast_mcp.edits.session_air import PauseAirSkip, SessionAir, SessionSound
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.util.timebase import SourceSec, TimelineSec

# Two clocks that agree to a microsecond are the same instant (clip placements are floats).
CLOCK_EPS_SEC = 1e-6
# A source jump this small still plays as one span (``exact_timeline_source_span``).
_UNBROKEN_SEC = 1e-9


def _subtract(runs: list[tuple[float, float]], sound: SessionSound) -> list[tuple[float, float]]:
    """``runs`` with the stretch ``sound`` covers taken out."""
    out: list[tuple[float, float]] = []
    for lo, hi in runs:
        if sound.hi <= lo + CLOCK_EPS_SEC or sound.lo >= hi - CLOCK_EPS_SEC:
            out.append((lo, hi))
            continue
        if sound.lo > lo:
            out.append((lo, sound.lo))
        if sound.hi < hi:
            out.append((sound.hi, hi))
    return out


def _off_sounds(lo: float, hi: float, sounds: Sequence[SessionSound]) -> tuple[float, float]:
    """``[lo, hi)`` with each edge moved off any of ``sounds`` it sits inside.

    An edge one sound moves can land in another, so they move together until settled.
    """
    moved = True
    while moved and lo < hi:
        moved = False
        for sound in sounds:
            if sound.lo + CLOCK_EPS_SEC < lo < sound.hi - CLOCK_EPS_SEC:
                lo, moved = sound.hi, True
            if sound.lo + CLOCK_EPS_SEC < hi < sound.hi - CLOCK_EPS_SEC:
                hi, moved = sound.lo, True
    return lo, hi


def _air_runs(
    region: tuple[float, float], sounds: Sequence[SessionSound]
) -> list[tuple[float, float]]:
    """The stretches of the session ``region`` a trim may take, longest first.

    A sound that reaches 40 dB under its track's speech level stays whole and splits the
    air; a quieter one goes whole when a stretch holds all of it and stays whole when it
    crosses an edge, so a stretch's edges move off it.
    """
    runs = [region]
    for sound in sounds:
        if not sound.removable:
            runs = _subtract(runs, sound)
    removable = [s for s in sounds if s.removable]
    settled = [_off_sounds(lo, hi, removable) for lo, hi in runs]
    return sorted((r for r in settled if r[1] - r[0] > CLOCK_EPS_SEC), key=lambda r: r[0] - r[1])


def _own_span(
    timeline: SessionTimeline, track_id: str, run: tuple[float, float]
) -> tuple[float, float] | None:
    """``run`` (session seconds) as a span of ``track_id``'s source seconds, or ``None`` when
    approving that span would not remove exactly ``run``.

    A source span removes whatever session time its seconds are played at, so a lane that
    plays the same source twice, or a run that starts or ends where the lane plays nothing,
    maps to a different window.
    """
    span = timeline.exact_timeline_source_span(track_id, TimelineSec(run[0]), TimelineSec(run[1]))
    return (float(span[0]), float(span[1])) if span is not None else None


def _unbroken(
    timeline: SessionTimeline, track_id: str, lo: float, hi: float
) -> list[tuple[float, float]]:
    """The session window ``[lo, hi)`` split where the lane's source jumps, as at a cut.

    One trim is one span of source, so it can't take air on both sides of a jump.
    """
    parts: list[tuple[float, float]] = []
    source_end = 0.0
    pieces = timeline.map_timeline_spans(track_id, TimelineSec(lo), TimelineSec(hi))
    for piece in sorted(pieces, key=lambda p: p.timeline_start):
        start, end = float(piece.timeline_start), float(piece.timeline_end)
        follows = (
            bool(parts)
            and abs(start - parts[-1][1]) <= _UNBROKEN_SEC
            and abs(float(piece.source_start) - source_end) <= _UNBROKEN_SEC
        )
        if follows:
            parts[-1] = (parts[-1][0], end)
        else:
            parts.append((start, end))
        source_end = float(piece.source_end)
    return parts


def pause_air_runs(
    air: SessionAir, timeline: SessionTimeline, track_id: str, start: float, end: float
) -> list[tuple[tuple[float, float], tuple[float, float]]] | PauseAirSkip:
    """Every stretch of air in ``[start, end)``, longest first: its session span, then its source.

    A word of the transcript often runs a little past the voice. That tail is room, but no
    trim ends in it: a cut that takes a part of a word takes the word out of the script. A
    word with no sound in it goes whole, like a breath, and approving that asks first.
    """
    regions = timeline.map_source_span(track_id, SourceSec(start), SourceSec(end))
    if not regions:
        return PauseAirSkip.NO_AIR
    window = float(regions[0][0]), float(regions[-1][1])
    sounds = air.sounds_in(*window, needs_speech=track_id)
    if isinstance(sounds, PauseAirSkip):
        return sounds
    sounds = [*sounds, *(SessionSound(lo, hi, True) for lo, hi in air.speaking().within(*window))]
    parts = [p for lo, hi in regions for p in _unbroken(timeline, track_id, float(lo), float(hi))]
    runs = sorted((run for p in parts for run in _air_runs(p, sounds)), key=lambda r: r[0] - r[1])
    spans = ((run, _own_span(timeline, track_id, run)) for run in runs)
    return [(run, span) for run, span in spans if span is not None] or PauseAirSkip.NO_AIR

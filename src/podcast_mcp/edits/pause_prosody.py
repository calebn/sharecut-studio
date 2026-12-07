"""Prosody-adaptive pause floor and trailing-silence scaling.

Leaf helper shared by ``edits/pause_floor.py`` and ``edits/inaudible_cuts.py`` so
neither pulls in ``session_air`` or ``timeline_span`` cycles.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

import numpy as np

from podcast_mcp.edits.prosody_profile import load_track_profile
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.dsp import clamp, clamp01

# Conversational English reference articulation rate (syllables/s) and adaptive bounds.
REFERENCE_ARTICULATION_RATE = 3.8
PAUSE_FLOOR_MIN_SEC = 0.10
PAUSE_FLOOR_MAX_SEC = 0.90
TRAILING_RETAIN_MIN_SEC = 0.22
TRAILING_RETAIN_MAX_SEC = 0.65

_TEMPO_SCALE_MIN = 0.65
_TEMPO_SCALE_MAX = 1.45
_BOUNDARY_SCALE_MIN = 0.75
_BOUNDARY_SCALE_SPAN = 0.60
_BOUNDARY_SCALE_MAX = 1.35
_BOUNDARY_PUNCT_NUDGE = 0.06
_SENTENCE_PUNCT_SCALE = 1.20
_CLAUSE_PUNCT_SCALE = 0.85
_BOUNDARY_MATCH_TOL_SEC = 0.35
_SEGMENT_NEAR_TOL_SEC = 2.0
_PUNCT_MATCH_BEFORE_SEC = 0.35
_PUNCT_MATCH_AFTER_SEC = 0.10
_SENTENCE_END_PUNCT = frozenset({".", "?", "!"})
_CLAUSE_PUNCT = frozenset({",", ";", ":"})
_CLOSING_QUOTE_CHARS = "\"'\u201d\u2019)]}"


@dataclass(frozen=True)
class ProsodyPauseContext:
    """Prosody tempo and phrase-boundary inputs governing adaptive pause retention."""

    articulation_rate: float | None = None
    boundary_strength: float | None = None
    trailing_punctuation: str | None = None


def _positive_rate(seg: Mapping[str, Any]) -> float | None:
    rate = seg.get("rate")
    if not isinstance(rate, Mapping):
        return None
    val = rate.get("articulation_rate")
    if isinstance(val, int | float) and math.isfinite(val) and val > 0.0:
        return float(val)
    return None


def load_pause_prosody_context(
    project: EpisodeProject,
    track_id: str,
    time_sec: float,
) -> tuple[float | None, float | None]:
    """Read ``(articulation_rate, boundary_strength)`` from the cached ``ProsodyProfile``.

    Never decodes audio or runs Praat; returns ``(None, None)`` when the track has no
    fresh cached prosody profile.
    """
    lookup = load_track_profile(project, track_id)
    if lookup.status != "fresh" or lookup.profile is None or not lookup.profile.segments:
        return None, None

    segments = lookup.profile.segments
    local_rate: float | None = None
    best_seg_dist = math.inf
    all_rates: list[float] = []
    boundary_strength: float | None = None
    best_boundary_dist = _BOUNDARY_MATCH_TOL_SEC + 1e-9

    for seg in segments:
        if not isinstance(seg, Mapping):
            continue
        seg_rate = _positive_rate(seg)
        if seg_rate is not None:
            all_rates.append(seg_rate)
            seg_start = seg.get("start")
            seg_end = seg.get("end")
            if isinstance(seg_start, int | float) and isinstance(seg_end, int | float):
                if float(seg_start) - 0.1 <= time_sec <= float(seg_end) + 0.1:
                    dist = 0.0
                else:
                    dist = min(abs(time_sec - float(seg_start)), abs(time_sec - float(seg_end)))
                if dist <= _SEGMENT_NEAR_TOL_SEC and dist < best_seg_dist:
                    best_seg_dist = dist
                    local_rate = seg_rate

        boundaries = seg.get("boundaries")
        if isinstance(boundaries, list):
            for boundary in boundaries:
                if not isinstance(boundary, Mapping):
                    continue
                b_time = boundary.get("time")
                b_strength = boundary.get("strength")
                if not (
                    isinstance(b_time, int | float)
                    and isinstance(b_strength, int | float)
                    and math.isfinite(b_time)
                    and math.isfinite(b_strength)
                ):
                    continue
                dist = abs(float(b_time) - time_sec)
                if dist < best_boundary_dist:
                    best_boundary_dist = dist
                    boundary_strength = clamp01(float(b_strength))

    articulation_rate = (
        local_rate
        if local_rate is not None
        else (float(np.median(all_rates)) if all_rates else None)
    )
    return articulation_rate, boundary_strength


def trailing_punctuation_before(
    project: EpisodeProject,
    track_id: str,
    time_sec: float,
) -> str | None:
    tr = project.transcript_for_track(track_id)
    if tr is None or not tr.words:
        return None
    best_end = float("-inf")
    best_text: str | None = None
    for word in tr.words:
        if word.suppressed or word.suspect_hallucination:
            continue
        end = float(word.end)
        if (
            time_sec - _PUNCT_MATCH_BEFORE_SEC <= end <= time_sec + _PUNCT_MATCH_AFTER_SEC
            and end >= best_end
        ):
            best_end = end
            best_text = word.text
    if not best_text:
        return None
    cleaned = best_text.strip().rstrip(_CLOSING_QUOTE_CHARS)
    if not cleaned:
        return None
    last = cleaned[-1]
    return last if (last in _SENTENCE_END_PUNCT or last in _CLAUSE_PUNCT) else None


def adaptive_pause_floor_sec(
    base_sec: float,
    *,
    articulation_rate: float | None = None,
    boundary_strength: float | None = None,
    trailing_punctuation: str | None = None,
    min_sec: float = PAUSE_FLOOR_MIN_SEC,
    max_sec: float = PAUSE_FLOOR_MAX_SEC,
) -> float:
    """Scale ``base_sec`` by speaker articulation rate and prosodic boundary strength.

    Returns the exact unscaled ``base_sec`` when neither ``articulation_rate`` nor
    ``boundary_strength`` is available.
    """
    if articulation_rate is None and boundary_strength is None:
        return float(base_sec)

    if (
        articulation_rate is not None
        and math.isfinite(articulation_rate)
        and articulation_rate > 0.0
    ):
        tempo_scale = clamp(
            REFERENCE_ARTICULATION_RATE / articulation_rate,
            _TEMPO_SCALE_MIN,
            _TEMPO_SCALE_MAX,
        )
    else:
        tempo_scale = 1.0

    if boundary_strength is not None and math.isfinite(boundary_strength):
        boundary_scale = _BOUNDARY_SCALE_MIN + _BOUNDARY_SCALE_SPAN * clamp01(boundary_strength)
        if trailing_punctuation in _SENTENCE_END_PUNCT:
            boundary_scale = min(_BOUNDARY_SCALE_MAX, boundary_scale + _BOUNDARY_PUNCT_NUDGE)
        elif trailing_punctuation in _CLAUSE_PUNCT:
            boundary_scale = max(_BOUNDARY_SCALE_MIN, boundary_scale - _BOUNDARY_PUNCT_NUDGE)
    elif trailing_punctuation in _SENTENCE_END_PUNCT:
        boundary_scale = _SENTENCE_PUNCT_SCALE
    elif trailing_punctuation in _CLAUSE_PUNCT:
        boundary_scale = _CLAUSE_PUNCT_SCALE
    else:
        boundary_scale = 1.0

    return float(clamp(float(base_sec) * tempo_scale * boundary_scale, min_sec, max_sec))


def adaptive_trailing_silence_retain_sec(
    project: EpisodeProject,
    track_id: str,
    cut_start: float,
    base_sec: float,
) -> float:
    """Prosody-adaptive retained breath/beat for trailing-silence absorption."""
    base = max(0.05, float(base_sec))
    articulation_rate, boundary_strength = load_pause_prosody_context(project, track_id, cut_start)
    if articulation_rate is None and boundary_strength is None:
        return base
    punct = trailing_punctuation_before(project, track_id, cut_start)
    return adaptive_pause_floor_sec(
        base,
        articulation_rate=articulation_rate,
        boundary_strength=boundary_strength,
        trailing_punctuation=punct,
        min_sec=TRAILING_RETAIN_MIN_SEC,
        max_sec=TRAILING_RETAIN_MAX_SEC,
    )

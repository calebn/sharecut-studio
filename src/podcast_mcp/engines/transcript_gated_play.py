"""Transcript word-interval helpers for ``play --follow-transcript`` and ``balance_tracks``."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject, TrackRole, Transcript
from podcast_mcp.util.timebase import TimelineSec
from podcast_mcp.util.tracks import track_has_audio

GATE_FADE_SEC = 0.012
GATE_MERGE_GAP_SEC = 0.25


def word_intervals(
    project: EpisodeProject,
    track_id: str,
    start_sec: float,
    end_sec: float,
    *,
    merge_gap_sec: float = GATE_MERGE_GAP_SEC,
) -> list[tuple[float, float]]:
    """Timeline-clock spans of non-suppressed words within ``[start_sec, end_sec)``."""
    return [
        (float(s), float(e))
        for s, e in SessionTimeline(project).word_intervals_timeline(
            track_id,
            TimelineSec(start_sec),
            TimelineSec(end_sec),
            merge_gap_sec=merge_gap_sec,
        )
    ]


def source_word_intervals(
    project: EpisodeProject,
    track_id: str,
    start_sec: float,
    end_sec: float,
    *,
    merge_gap_sec: float = GATE_MERGE_GAP_SEC,
) -> list[tuple[float, float]]:
    """Source-clock spans of non-suppressed words within ``[start_sec, end_sec)``."""
    return word_spans(
        project.transcript_for_track(track_id), start_sec, end_sec, merge_gap_sec=merge_gap_sec
    )


def word_spans(
    transcript: Transcript | None,
    start_sec: float,
    end_sec: float,
    *,
    merge_gap_sec: float = GATE_MERGE_GAP_SEC,
) -> list[tuple[float, float]]:
    """:func:`source_word_intervals` of one transcript; none without it."""
    if transcript is None:
        return []
    raw: list[tuple[float, float]] = []
    for w in transcript.words:
        if w.suppressed:
            continue
        if w.end <= start_sec or w.start >= end_sec:
            continue
        raw.append((max(start_sec, w.start), min(end_sec, w.end)))
    if not raw:
        return []
    raw.sort()
    merged: list[tuple[float, float]] = [raw[0]]
    for s, e in raw[1:]:
        ps, pe = merged[-1]
        if s <= pe + merge_gap_sec:
            merged[-1] = (ps, max(pe, e))
        else:
            merged.append((s, e))
    return merged


def transcript_gate_fingerprint(
    project: EpisodeProject,
    track_ids: list[str],
    start_sec: float,
    end_sec: float,
) -> str:
    """Cache key for ``play --follow-transcript`` renders."""
    st = SessionTimeline(project)
    parts: list[dict[str, Any]] = []
    for tid in sorted(track_ids):
        tr = project.transcript_for_track(tid)
        if not tr:
            continue
        intervals = st.word_intervals_timeline(tid, TimelineSec(start_sec), TimelineSec(end_sec))
        parts.append(
            {
                "track_id": tid,
                "intervals": [(round(float(s), 4), round(float(e), 4)) for s, e in intervals],
            }
        )
    raw = json.dumps(parts, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()[:16]


def dialogue_tracks_for_play(project: EpisodeProject) -> list[str]:
    """Ordered dialogue track IDs eligible for transcript-follow playback."""
    return [
        t.id
        for t in project.tracks
        if t.role == TrackRole.DIALOGUE and not t.muted and track_has_audio(project, t)
    ]

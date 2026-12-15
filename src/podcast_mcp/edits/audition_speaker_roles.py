"""Which speaker each lane holds in an audition window, scored on its own recording."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from podcast_mcp.engines.ranges import SPAN_EPS_S
from podcast_mcp.engines.session_timeline import origin_resolver
from podcast_mcp.models import EpisodeProject

# Half of the shortest span scored when a lane has no words in the window.
_MIN_HALF_SEC = 0.15
# Less speech than this in a piece is an edge fragment, not a phrase to score.
_MIN_SPEECH_SEC = 0.3
# Words closer than this belong to one phrase.
_PHRASE_GAP_SEC = 0.5


@dataclass(frozen=True)
class _Piece:
    source_id: str | None
    source_start: float
    source_end: float


@dataclass(frozen=True)
class ScoringSpan:
    """Source-clock span of one recording to score for a lane."""

    source_id: str | None
    start: float
    end: float


def _window_pieces(
    project: EpisodeProject, track_id: str, start: float, end: float
) -> list[_Piece]:
    """Source spans of ``track_id``'s recordings that play inside the timeline window."""
    origin = origin_resolver(project)
    taken = {tr.source_id for tr in project.transcripts if tr.track_id == track_id and tr.source_id}
    pieces: list[_Piece] = []
    for clip in project.clips:
        if not (origin(clip) == track_id or clip.source_id in taken):
            continue
        stretch = 1.0 / clip.time_scale - 1.0
        for src_a, src_b, tl_a in clip.virtual_pieces():
            shift = tl_a - src_a
            left = max(src_a, start - shift + (start - tl_a) * stretch)
            right = min(src_b, end - shift + (end - tl_a) * stretch)
            if right > left + SPAN_EPS_S:
                pieces.append(_Piece(clip.source_id, left, right))
    track = project.track_by_id(track_id)
    if (
        track is None
        or track.timeline_empty
        or track.media is None
        or any(clip.track_id == track_id for clip in project.clips)
    ):
        return pieces
    # A lane with no stored clips plays its whole recording from timeline 0.
    duration = track.media.duration_sec
    right = end if duration is None else min(end, duration)
    if right > start + SPAN_EPS_S:
        pieces.append(_Piece(None, start, right))
    return pieces


def _longest_phrase(voiced: list[tuple[float, float]]) -> tuple[float, float, float] | None:
    """``(spoken seconds, start, end)`` of the run of words with the most speech.

    Overlapping words count their shared time once.
    """
    best: tuple[float, float, float] | None = None
    current: tuple[float, float, float] | None = None
    for a, b in sorted(voiced):
        if current is not None and a - current[2] <= _PHRASE_GAP_SEC:
            spoken = current[0] + max(0.0, b - max(a, current[2]))
            current = (spoken, current[1], max(current[2], b))
        else:
            current = (b - a, a, b)
        if best is None or current[0] > best[0]:
            best = current
    return best


def scoring_span(
    project: EpisodeProject, track_id: str, start: float, end: float
) -> ScoringSpan | None:
    """A lane's longest phrase in the window, on the recording that plays there.

    Scoring the window's midpoint can land on a pause, or read the primary recording
    where a later one plays. The phrase with the most word time wins; with no phrase of
    at least ``_MIN_SPEECH_SEC``, the piece holding the most of the window, around its middle.
    """
    best: tuple[tuple[bool, float], ScoringSpan] | None = None
    for piece in _window_pieces(project, track_id, start, end):
        transcript = project.transcript_for_source(track_id, piece.source_id)
        voiced = [
            (max(piece.source_start, w.start), min(piece.source_end, w.end))
            for w in (transcript.words if transcript is not None else ())
            if not w.ignored and w.end > piece.source_start and w.start < piece.source_end
        ]
        phrase = _longest_phrase(voiced)
        if phrase is not None and phrase[0] >= _MIN_SPEECH_SEC:
            spoken, phrase_start, phrase_end = phrase
            rank = (True, spoken)
            span = ScoringSpan(piece.source_id, phrase_start, phrase_end)
        else:
            length = piece.source_end - piece.source_start
            mid = (piece.source_start + piece.source_end) / 2.0
            half = max(_MIN_HALF_SEC, length / 4.0)
            rank = (False, length)
            span = ScoringSpan(piece.source_id, mid - half, mid + half)
        if best is None or rank > best[0]:
            best = (rank, span)
    return best[1] if best is not None else None


def speaker_roles_for_window(
    project: EpisodeProject,
    track_ids: list[str],
    timeline_start: float,
    timeline_end: float,
) -> dict[str, Any] | None:
    from podcast_mcp.engines.speaker_id import (
        SpeakerBackendUnavailable,
        classify_track_role,
        load_all_profiles,
        resolve_speaker_backend,
        score_window,
    )
    from podcast_mcp.project.transcript_context import load_transcript_context

    profiles = load_all_profiles(project)
    if not profiles:
        return None
    ctx = load_transcript_context(project.workspace_path())
    try:
        backend = resolve_speaker_backend()
    except SpeakerBackendUnavailable:
        return None
    tracks_out: dict[str, Any] = {}
    for tid in track_ids:
        span = scoring_span(project, tid, timeline_start, timeline_end)
        if span is None:
            continue
        ws = score_window(
            project,
            tid,
            span.start,
            span.end,
            ctx.speaker_id,
            backend,
            profiles=profiles,
            source_id=span.source_id,
        )
        role, match_id = classify_track_role(ws, tid, ctx.speaker_id)
        tracks_out[tid] = {
            "role": role,
            "match_identity": match_id,
            "margin": ws.margin if ws else 0.0,
            "best_home_track": ws.best_track_id if ws else None,
        }
    return tracks_out if tracks_out else None

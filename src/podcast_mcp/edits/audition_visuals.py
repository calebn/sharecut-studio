"""Time-grounded events, word boundaries and PNG publication for audition visuals."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from heapq import nsmallest
from pathlib import Path
from typing import Any

from podcast_mcp.edits.audition_timeline import (
    PlacedWord as _PlacedWord,
)
from podcast_mcp.edits.audition_timeline import (
    placed_words_in_window,
)
from podcast_mcp.edits.audition_waveform import CombinedWaveform, build_combined_waveform
from podcast_mcp.engines.audition_plot import publish_audition_png
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.atomic_file import publish_completed_file
from podcast_mcp.util.timebase import TimelineSec

log = logging.getLogger("podcast_mcp.edits.audition_context")


@dataclass(frozen=True)
class _VisualWord:
    start: TimelineSec
    text: str
    end: TimelineSec | None


MAX_VISUAL_EVENTS = 20


MAX_BURNED_LABELS = 8


MAX_VISUAL_WORD_BOUNDARIES = 256


def event_x(t: float, window_start: float, window_end: float) -> float:
    """Linear plot-relative x in [0, 1] for timeline instant ``t``."""
    span = window_end - window_start
    if span <= 0:
        return 0.0
    x = (t - window_start) / span
    return max(0.0, min(1.0, round(x, 6)))


def cap_visual_events(
    events: Sequence[dict[str, Any]],
    *,
    limit: int = MAX_VISUAL_EVENTS,
) -> list[dict[str, Any]]:
    """Keep all non-word events; drop lowest-priority words to fit ``limit``."""
    non_words = [e for e in events if e.get("kind") != "word"]
    words = [e for e in events if e.get("kind") == "word"]
    room = max(0, limit - len(non_words))
    return list(non_words) + words[:room]


def build_visual_events(
    *,
    track_id: str,
    window_start: float,
    window_end: float,
    words: Sequence[_VisualWord],
    comments: Sequence[dict[str, Any]],
    pending_edits: Sequence[dict[str, Any]],
    hypotheses: Sequence[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Time-grounded sidecar events for one track visual (timeline clock)."""
    hyp_windows = [h.get("window") or {} for h in hypotheses if track_id in (h.get("tracks") or [])]
    word_events: list[dict[str, Any]] = []
    for i, word in enumerate(words):
        t = float(word.start)
        if t > window_end:
            continue
        if t < window_start:
            if word.end is None or word.end <= window_start:
                continue
            t = window_start
        in_hyp = any(
            float(w.get("start", window_start)) <= t <= float(w.get("end", window_end))
            for w in hyp_windows
        )
        keep = i == 0 or in_hyp
        if not keep:
            continue
        event: dict[str, Any] = {
            "t": t,
            "x": event_x(t, window_start, window_end),
            "kind": "word",
            "track_id": track_id,
            "text": word.text,
        }
        if word.end is not None:
            t_end = min(word.end, window_end)
            if t_end > t:
                event.update(t_end=t_end, x_end=event_x(t_end, window_start, window_end))
        word_events.append(event)

    other: list[dict[str, Any]] = []
    for c in comments:
        c_tracks = c.get("track_ids")
        if c_tracks and track_id not in c_tracks:
            continue
        t = float(c.get("timeline_start", window_start))
        other.append(
            {
                "t": t,
                "x": event_x(t, window_start, window_end),
                "kind": "comment",
                "track_id": track_id,
                "id": c.get("id"),
                "text": c.get("body"),
            }
        )
    for e in pending_edits:
        if e.get("track_id") not in (None, track_id):
            continue
        t = float(e.get("timeline_start", window_start))
        other.append(
            {
                "t": t,
                "x": event_x(t, window_start, window_end),
                "kind": "pending_edit",
                "track_id": e.get("track_id", track_id),
                "id": e.get("id"),
                "text": e.get("reason"),
            }
        )
    for h in hypotheses:
        if track_id not in (h.get("tracks") or []):
            continue
        win = h.get("window") or {}
        t = float(win.get("start", window_start))
        other.append(
            {
                "t": t,
                "x": event_x(t, window_start, window_end),
                "kind": "hypothesis",
                "track_id": track_id,
                "id": h.get("code"),
                "text": h.get("code"),
            }
        )
    return cap_visual_events(other + word_events)


@dataclass(frozen=True)
class _VisualEnrichContext:
    """Timeline, word, and plot inputs shared across visual enrichment."""

    project: EpisodeProject
    timeline: SessionTimeline
    timeline_start: float
    timeline_end: float
    words_timeline: dict[str, list[_VisualWord]]
    rendered_words: Mapping[str, Sequence[_PlacedWord]]
    comments: list[dict[str, Any]]
    edits: dict[str, Any]
    hypotheses: list[dict[str, Any]]
    staged_plot_dirs: dict[Path, Path]
    include_combined: bool


def _enrich_visuals(
    visuals: list[dict[str, Any]],
    *,
    context: _VisualEnrichContext,
) -> CombinedWaveform | None:

    plot = {
        "x0": 0.0,
        "x1": 1.0,
        "time_linear": True,
        "freq": "log",
        "read_for": "degradation_not_asr",
    }
    pending = context.edits.get("pending") or []
    for vis in visuals:
        if vis.get("dsp_unavailable") or vis.get("error"):
            continue
        tid = vis["track_id"]
        start, end = context.timeline_start, context.timeline_end
        if "window_render" in vis:
            start, end = vis["window"]["start"], vis["window"]["end"]
        words = context.words_timeline.get(tid) or []
        if vis.get("_window_clock_proven"):
            boundaries = _visual_word_boundaries(
                context.project,
                context.timeline,
                tid,
                start,
                end,
                placed=context.rendered_words.get(tid),
            )
            vis["word_boundaries"] = boundaries
            words = [
                _VisualWord(TimelineSec(word["t"]), word["text"], TimelineSec(word["t_end"]))
                for word in boundaries["entries"]
                if not word["suppressed"]
            ]
        vis["plot"] = plot
        vis["events"] = build_visual_events(
            track_id=tid,
            window_start=start,
            window_end=end,
            words=words,
            comments=context.comments,
            pending_edits=pending,
            hypotheses=context.hypotheses,
        )
    combined = (
        build_combined_waveform(
            context.project,
            context.timeline,
            visuals,
            context.staged_plot_dirs,
            _burn_marks,
            context.timeline_start,
            context.timeline_end,
        )
        if context.include_combined
        else None
    )
    _publish_visuals(
        visuals, context.timeline_start, context.timeline_end, context.staged_plot_dirs
    )
    return combined


def _publish_visuals(
    visuals: list[dict[str, Any]],
    timeline_start: float,
    timeline_end: float,
    staged_plot_dirs: dict[Path, Path],
) -> None:
    from podcast_mcp.engines.ffmpeg import FFmpegEngine

    eng = FFmpegEngine()
    for vis in visuals:
        vis.pop("_window_clock_proven", None)
        vis.pop("_window_fresh_stem", None)
        marks = _burn_marks(vis.get("events") or ())
        start, end = timeline_start, timeline_end
        if "window_render" in vis:
            start, end = vis["window"]["start"], vis["window"]["end"]
        for key in ("spectrogram_png", "waveform_png"):
            png = vis.get(key)
            if not png:
                continue
            path = Path(png)
            staged_dir = staged_plot_dirs.get(path.parent)
            if staged_dir is None:
                continue
            staged_path = staged_dir / path.name
            try:
                eng.annotate_time_marks(
                    staged_path,
                    marks,
                    staged_path,
                    window_start=start,
                    window_end=end,
                )
            except Exception as exc:
                log.debug("Time-mark annotation failed for %s", path, exc_info=True)
                vis["annotate_error"] = type(exc).__name__
            try:
                if "window_render" in vis:
                    path = publish_audition_png(staged_path, path.parent, key.removesuffix("_png"))
                    vis[key] = str(path)
                else:
                    publish_completed_file(staged_path, path)
            except OSError as exc:
                vis[key] = None
                vis["annotate_error"] = type(exc).__name__


def _visual_word_boundaries(
    project: EpisodeProject,
    timeline: SessionTimeline,
    track_id: str,
    start: float,
    end: float,
    *,
    placed: Sequence[_PlacedWord] | None = None,
) -> dict[str, Any]:
    if placed is None:
        placed = nsmallest(
            MAX_VISUAL_WORD_BOUNDARIES + 1,
            placed_words_in_window(project, timeline, track_id, start, end),
            key=lambda entry: (entry.start, entry.end),
        )
    return {
        "truncated": len(placed) > MAX_VISUAL_WORD_BOUNDARIES,
        "entries": [
            {
                "track_id": track_id,
                "text": entry.word.text,
                "t": entry.start,
                "t_end": entry.end,
                "x": event_x(entry.start, start, end),
                "x_end": event_x(entry.end, start, end),
                "suppressed": entry.word.suppressed,
                "audibility_status": entry.word.audibility_status,
            }
            for entry in placed[:MAX_VISUAL_WORD_BOUNDARIES]
        ],
    }


def _burn_marks(events: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    priority = {"hypothesis": 0, "pending_edit": 1, "comment": 2, "word": 3}
    ordered = sorted(events, key=lambda e: (priority.get(str(e.get("kind")), 9), e.get("t", 0)))
    marks: list[dict[str, Any]] = []
    for ev in ordered[:MAX_BURNED_LABELS]:
        label = ev.get("id") or ev.get("text") or ev.get("kind")
        if label is None:
            continue
        marks.append({"x": float(ev["x"]), "label": str(label), "kind": ev.get("kind")})
    return marks

"""Audition context: captions, clock maps, and freshness for a timeline window.

Used before play/compare so agents (and humans) can see what each track is
saying at the same session clock - and whether stale stems would make the
premix misleading.

``detail``:
- ``summary`` (default) - captions, freshness, comments, effects, edits,
  and windowed hum/clip hypotheses (no PNGs; DSP skipped above 60s)
- ``full`` - summary plus fuller edit/comment payloads
- ``visual`` - full plus per-track waveform/spectrogram PNGs (slower)

Payload ``schema`` is ``audition_context.v2``: typed hypotheses, suggested
listens, and explicit clocks. Existing keys (``summary``, ``warnings``,
``tracks[].text``) stay so older skill lines still parse.
"""

from __future__ import annotations

import contextlib
import logging
import tempfile
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from heapq import nsmallest
from pathlib import Path
from statistics import median
from typing import TYPE_CHECKING, Any, Literal, NamedTuple

from typing_extensions import TypedDict

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.audition_cut_edges import CutEdgeEvidence, CutTarget, pending_cut_target
from podcast_mcp.edits.audition_waveform import CombinedWaveform, build_combined_waveform
from podcast_mcp.edits.comments import list_comments
from podcast_mcp.edits.join_speech import SpeechCrossing, speech_crossings_in_window
from podcast_mcp.edits.tighten_reasons import is_acoustic_filler_reason
from podcast_mcp.edits.trim_suggestion import check_suggested_trim
from podcast_mcp.engines.audio_audit import clipping_indicated
from podcast_mcp.engines.audition_plot import publish_audition_png
from podcast_mcp.engines.bleed_echo import EchoConfig, EchoPairProfile, echo_profiles
from podcast_mcp.engines.clips_ops import clips_for_track, is_session_join
from podcast_mcp.engines.ranges import SPAN_EPS_S
from podcast_mcp.engines.render_status import render_status_report
from podcast_mcp.engines.session_timeline import (
    SessionTimeline,
    TimelineSourceSpan,
    clip_source_to_timeline_shift,
    shift_at,
)
from podcast_mcp.engines.stem_activity import detected_speech_islands
from podcast_mcp.engines.window_render import RenderedLaneWindow
from podcast_mcp.models import Clip, EditMode, EpisodeProject, TrackRole, TranscriptWord
from podcast_mcp.util.atomic_file import publish_completed_file
from podcast_mcp.util.batch_scope import batch_scope
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.intervals import HalfOpenIntervalIndex
from podcast_mcp.util.text import count_noun
from podcast_mcp.util.timebase import SourceSec, TimelineSec
from podcast_mcp.util.tracks import dialogue_track_ids

log = logging.getLogger(__name__)

if TYPE_CHECKING:
    from podcast_mcp.engines.prosody import ProsodyParams
    from podcast_mcp.engines.stem_activity import SpeechActivity

DetailLevel = Literal["summary", "full", "visual"]


@dataclass(frozen=True)
class _VisualWord:
    start: TimelineSec
    text: str
    end: TimelineSec | None


class _PlacedWord(NamedTuple):
    start: float
    end: float
    word: TranscriptWord
    word_aligner: str | None


class _PlacementRange(TypedDict):
    clock: Literal["timeline", "source"]
    unit: Literal["sec"]
    start: float
    end: float


class _AuxiliaryPlacement(TypedDict):
    clip_id: str
    source_id: str | None
    timeline: _PlacementRange
    source: _PlacementRange


class _AuxiliaryTrack(TypedDict):
    track_id: str
    role: TrackRole
    muted: bool
    placements: list[_AuxiliaryPlacement]


SCHEMA_ID = "audition_context.v2"

DEFAULT_SKEW_WARN_SEC = 0.05

MAX_VISUAL_EVENTS = 20
MAX_BURNED_LABELS = 8
MAX_VISUAL_WORD_BOUNDARIES = 256
MAX_SUGGESTED_LISTEN = 4
MAX_DSP_WINDOW_SEC = 60.0
MAX_PROSODY_NOTES = 8

# Dialogue tracks' source clocks at one timeline instant are reported on
# ``tracks[].source_at_mid`` / ``clip_skew.pairs``. Unequal per-track cuts make
# those clocks diverge; that is remaining-clip math, not recorder desync.

_GLOBAL_HYPOTHESIS_CODES = frozenset(
    {
        "stale_render",
        "stale_reconciliation",
        "uneven_transcript_density",
        "edits_in_window",
    }
)

HYPOTHESIS_CATALOG: dict[str, dict[str, Any]] = {
    "stale_render": {
        "severity": "warn",
        "confidence": "measured",
        "autonomy": "auto_ok",
        "skill": None,
        "tools": ["render_preview"],
        "meaning": (
            "Stems and/or premix are stale relative to the current timeline; "
            "play may not match these captions."
        ),
    },
    "stale_reconciliation": {
        "severity": "warn",
        "confidence": "measured",
        "autonomy": "auto_ok",
        "skill": "podcast-transcript-reconcile",
        "tools": ["reconcile_transcript_tool"],
        "meaning": "Transcript reconciliation is stale versus current audio state.",
    },
    "edits_in_window": {
        "severity": "info",
        "confidence": "measured",
        "autonomy": "needs_approval",
        "skill": "podcast-edit-natural-language",
        "tools": ["play_pending_preview_tool"],
        "meaning": "Pending or applied edits overlap this window.",
    },
    "acoustic_gap_filler": {
        "severity": "info",
        "confidence": "heuristic",
        "autonomy": "needs_approval",
        "skill": "podcast-tighten-dialogue",
        "tools": ["play_pending_preview_tool"],
        "meaning": "A local DSP candidate found voiced audio inside an ASR gap; review before cutting.",
    },
    "suppressed_only_track": {
        "severity": "info",
        "confidence": "measured",
        "autonomy": "needs_approval",
        "skill": "podcast-mute-bleed",
        "tools": ["apply_transcript_gate_tool"],
        "meaning": "This track's words in the window are all suppressed (bleed smell).",
    },
    "clip_skew": {
        "severity": "warn",
        "confidence": "measured",
        "autonomy": "needs_approval",
        "skill": None,
        "tools": ["history_undo", "trim_clip_edge_tool"],
        "meaning": (
            "Dialogue tracks have drifted apart relative to their alignment: a single-track "
            "ripple (a trim or cut on one track only) moved that track's later clips."
        ),
    },
    "muted_track_speaking": {
        "severity": "warn",
        "confidence": "measured",
        "autonomy": "present_only",
        "skill": None,
        "tools": [],
        "meaning": "Track is muted but has caption words in this window; confirm intent.",
    },
    "uneven_transcript_density": {
        "severity": "info",
        "confidence": "heuristic",
        "autonomy": "present_only",
        "skill": None,
        "tools": [],
        "meaning": (
            "One track has a full line while another has only fragments "
            "in this window (bleed or desync smell)."
        ),
    },
    "hum_in_window": {
        "severity": "warn",
        "confidence": "measured",
        "autonomy": "needs_approval",
        "skill": "podcast-audio-cleanup",
        "tools": ["audio_diagnostics_tool"],
        "meaning": "Mains hum detected in this window on the named track.",
    },
    "clipping_in_window": {
        "severity": "warn",
        "confidence": "measured",
        "autonomy": "needs_approval",
        "skill": "podcast-audio-cleanup",
        "tools": ["audio_diagnostics_tool"],
        "meaning": "Clipping indicators (peak/flat-factor) in this window on the named track.",
    },
    "dsp_unavailable": {
        "severity": "info",
        "confidence": "measured",
        "autonomy": "present_only",
        "skill": None,
        "tools": ["audio_diagnostics_tool"],
        "meaning": "Windowed astats/hum could not run for this span; do not treat the window as clean.",
    },
    "speech_crosses_cut": {
        "severity": "warn",
        "confidence": "measured",
        "autonomy": "needs_approval",
        "skill": "podcast-inaudible-cuts",
        "tools": ["trim_clip_edge_tool", "suggest_handoff_cut_tool", "play_audio_tool"],
        "meaning": (
            "Voiced speech runs through a clip edge at this join: the cut removed the start "
            "(clipped onset) or the end (clipped tail) of a phrase."
        ),
    },
    "retained_bleed_misalignment": {
        "severity": "warn",
        "confidence": "measured",
        "autonomy": "auto_ok",
        "skill": "podcast-mute-bleed",
        "tools": [
            "play_compose_tool",
            "align_retained_bleed_tool",
            "set_retained_bleed_alignment_mode_tool",
        ],
        "meaning": (
            "A local delayed copy remains audible. Timing evidence does not establish owner absence. "
            "Preserve overlapping speech; preview safe local alignment and respect saved timing choices."
        ),
    },
    "echo_risk": {
        "severity": "warn",
        "confidence": "measured",
        "autonomy": "needs_approval",
        "skill": "podcast-mute-bleed",
        "tools": ["play_compose_tool", "apply_transcript_gate_tool"],
        "meaning": (
            "One dialogue mic carries a delayed, attenuated copy of another speaker "
            "(same-room bleed): the mix doubles that voice."
        ),
    },
}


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


def _prosody_for_track(
    project: EpisodeProject,
    st: SessionTimeline,
    track_id: str,
    spans: list[tuple[SourceSec, SourceSec]],
    params: ProsodyParams | None,
) -> dict[str, Any]:
    """The cached prosody window for one track; any cache/read error becomes a redacted `unavailable` entry."""
    from podcast_mcp.edits.prosody_profile import prosody_window

    try:
        return prosody_window(project, st, track_id, spans, params=params)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        # KeyError/TypeError: a hand-edited or truncated-but-valid cache file.
        return {"status": "unavailable", "error": _safe_dsp_reason(exc, project)}


def _prosody_notes(tracks_out: list[dict[str, Any]]) -> list[str]:
    """Up to ``MAX_PROSODY_NOTES`` one-line prosody summaries across tracks."""
    notes: list[str] = []
    for t in tracks_out:
        prosody = t.get("prosody") or {}
        if prosody.get("status") != "fresh":
            continue
        for seg in prosody.get("segments") or []:
            line = seg.get("line")
            if not line:
                continue
            notes.append(f"{t['track_id']}: {line}")
            if len(notes) >= MAX_PROSODY_NOTES:
                return notes
    return notes


def _auxiliary_tracks(
    project: EpisodeProject,
    timeline: SessionTimeline,
    start: float,
    end: float,
) -> list[_AuxiliaryTrack]:
    tracks: list[_AuxiliaryTrack] = []
    for track in project.tracks:
        if track.role not in (TrackRole.MUSIC, TrackRole.SFX):
            continue
        spans = sorted(
            timeline.lane_clip_spans(track.id), key=lambda span: (span.timeline_start, span.clip.id)
        )
        placements: list[_AuxiliaryPlacement] = [
            {
                "clip_id": span.clip.id,
                "source_id": span.clip.source_id,
                "timeline": {
                    "clock": "timeline",
                    "unit": "sec",
                    "start": span.timeline_start,
                    "end": span.timeline_end,
                },
                "source": {
                    "clock": "source",
                    "unit": "sec",
                    "start": span.source_start,
                    "end": span.source_end,
                },
            }
            for span in spans
            if min(end, span.timeline_end) > max(start, span.timeline_start) + SPAN_EPS_S
        ]
        if placements:
            tracks.append(
                {
                    "track_id": track.id,
                    "role": track.role,
                    "muted": track.muted,
                    "placements": placements,
                }
            )
    return tracks


def build_audition_context(
    project: EpisodeProject,
    timeline_start: float,
    timeline_end: float,
    *,
    skew_warn_sec: float = DEFAULT_SKEW_WARN_SEC,
    detail: DetailLevel = "summary",
    render_visual_pngs: bool | None = None,
    include_dsp: bool = True,
    include_prosody: bool = True,
    prosody_params: ProsodyParams | None = None,
    rendered_lanes: Mapping[str, RenderedLaneWindow] | None = None,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    if timeline_end <= timeline_start:
        raise CodedValueError("timeline_end must be after timeline_start", code="invalid_range")
    if detail not in ("summary", "full", "visual"):
        raise CodedValueError(
            "detail must be summary, full, or visual. Pass one of those levels.",
            code="invalid_detail",
        )
    pngs_requested = detail == "visual" if render_visual_pngs is None else render_visual_pngs

    speaker_roles: dict[str, Any] | None = None
    if detail in ("full", "visual"):
        speaker_roles = _speaker_roles_for_window(
            project,
            dialogue_track_ids(project),
            timeline_start,
            timeline_end,
        )

    st = SessionTimeline(project)
    track_ids = dialogue_track_ids(project)
    mid = (timeline_start + timeline_end) / 2.0
    window = _clock_window(timeline_start, timeline_end)
    tracks_out: list[dict[str, Any]] = []
    source_at_mid: dict[str, float | None] = {}
    alignment_shift: dict[str, tuple[float, ...]] = {}
    words_timeline: dict[str, list[_VisualWord]] = {}
    rendered_words: dict[str, list[_PlacedWord]] = {}
    whisper_only_tracks: list[str] = []

    for tid in track_ids:
        spans = st.map_timeline_span(tid, TimelineSec(timeline_start), TimelineSec(timeline_end))
        src_mid = st.timeline_to_source(tid, TimelineSec(mid))
        source_at_mid[tid] = float(src_mid) if src_mid is not None else None
        first = next(iter(clips_for_track(project, tid)), None)
        if first is not None:
            alignment_shift[tid] = _alignment_shifts(first, mid, src_mid)
        if rendered_lanes is None:
            transcript = project.transcript_for_track(tid)
            word_aligner = transcript.word_aligner if transcript is not None else None
            whisper_times = bool(transcript and transcript.words and word_aligner is None)
            words = _words_in_source_spans(project, tid, spans)
            suppressed_only = not words and _has_any_words(project, tid, spans)
        else:
            lane = rendered_lanes.get(tid)
            start, end = (
                (lane.start, lane.end) if lane is not None else (timeline_start, timeline_end)
            )
            placed = sorted(
                _placed_visual_words(project, st, tid, start, end),
                key=lambda entry: (entry.start, entry.end),
            )
            rendered_words[tid] = placed
            words = [entry.word for entry in placed if not entry.word.suppressed]
            suppressed_only = bool(placed) and not words
            aligners = {entry.word_aligner for entry in placed}
            word_aligner = next(iter(aligners)) if len(aligners) == 1 else None
            whisper_times = None in aligners
        if whisper_times:
            whisper_only_tracks.append(tid)
        text = " ".join(w.text for w in words).strip()
        if detail == "visual" and not pngs_requested:
            anchors = st.anchor_source_spans(
                tid, [(SourceSec(w.start), SourceSec(w.end)) for w in words]
            )
            words_timeline[tid] = [
                _VisualWord(anchor.start, word.text, anchor.end)
                for word, anchor in zip(words, anchors, strict=True)
                if anchor is not None
            ]
        track_info: dict[str, Any] = {
            "track_id": tid,
            "kind": "transcript_caption",
            "source_spans": [
                {"clock": "source", "start": float(a), "end": float(b)} for a, b in spans
            ],
            "source_at_mid": source_at_mid[tid],
            "word_count": len(words),
            "text": text,
            "suppressed_only": suppressed_only,
            "effects": _active_effects(project, tid),
            "muted": bool(getattr(project.track_by_id(tid), "muted", False)),
            "word_aligner": word_aligner,
        }
        if include_prosody:
            track_info["prosody"] = _prosody_for_track(project, st, tid, spans, prosody_params)
        tracks_out.append(track_info)

    skew = _clip_skew_warnings(
        source_at_mid, mid=mid, alignment_shift=alignment_shift, skew_warn_sec=skew_warn_sec
    )
    render = render_status_report(project, defaults=defaults)
    activity: dict[str, SpeechActivity] = {}
    if include_dsp and detail != "summary":
        for row in tracks_out:
            tid = row["track_id"]
            if rendered_lanes is not None:
                activity[tid] = _rendered_speech_activity(rendered_lanes.get(tid))
            else:
                activity[tid] = _speech_activity(
                    project, tid, render["tracks"][tid], timeline_start, timeline_end
                )
            row["speech_activity"] = activity[tid]
    comments = _comments_in_window(project, timeline_start, timeline_end, full=detail != "summary")
    edges = CutEdgeEvidence(track_ids, activity) if detail != "summary" else None
    edits = _edits_in_window(
        project, st, timeline_start, timeline_end, full=detail != "summary", edges=edges
    )
    render_status = {
        "needs_rerender": render.get("needs_rerender"),
        "tracks": {
            tid: {
                "stem_exists": info.get("stem_exists"),
                "stem_is_fresh": info.get("stem_is_fresh"),
            }
            for tid, info in (render.get("tracks") or {}).items()
        },
        "premix_exists": bool((render.get("premix") or {}).get("exists")),
        "reconciliation_stale": bool((render.get("reconciliation") or {}).get("stale")),
    }

    hypotheses = _build_hypotheses(
        window=window,
        tracks_out=tracks_out,
        render_status=render_status,
        edits=edits,
        track_ids=track_ids,
    )
    if skew["any_skewed"]:
        hypotheses.append(
            _hypothesis(
                "clip_skew",
                tracks=sorted(
                    {t for p in skew["pairs"] if p["skewed"] for t in (p["track_a"], p["track_b"])}
                ),
                window=window,
                evidence={
                    "pairs": [p for p in skew["pairs"] if p["skewed"]],
                    "threshold_sec": skew_warn_sec,
                },
                meaning="clip_skew: " + "; ".join(skew["warnings"]),
            )
        )

    combined_waveform = None
    with contextlib.ExitStack() as plot_scratch:
        staged_plot_dirs: dict[Path, Path] = {}

        def stage_plots(directory: Path) -> Path:
            staged_dir = Path(
                plot_scratch.enter_context(
                    tempfile.TemporaryDirectory(prefix=".audition-", dir=directory)
                )
            )
            staged_plot_dirs[directory] = staged_dir
            return staged_dir

        dsp = (
            _diagnostics_for_tracks(
                project,
                track_ids,
                timeline_start,
                timeline_end,
                pngs=pngs_requested,
                stage_plots=stage_plots if detail == "visual" else None,
                prove_window_clock=detail == "visual",
                rendered_lanes=rendered_lanes,
                activity=activity,
                defaults=defaults,
            )
            if include_dsp
            else []
        )
        hypotheses.extend(_visual_hypotheses(window, dsp))
        echo_skipped = False
        if include_dsp:
            hypotheses.extend(
                _speech_cut_hypotheses(
                    project, track_ids, timeline_start, timeline_end, defaults=defaults
                )
            )
            if rendered_lanes is None:
                echo_hyps, echo_skipped = _echo_hypotheses(
                    project, window, timeline_start, timeline_end, defaults=defaults
                )
                hypotheses.extend(echo_hyps)

        visuals: list[dict[str, Any]] | None = None
        if detail == "visual":
            visuals = dsp
            combined_waveform = _enrich_visuals(
                visuals,
                project=project,
                timeline=st,
                timeline_start=timeline_start,
                timeline_end=timeline_end,
                words_timeline=words_timeline,
                rendered_words=rendered_words,
                comments=comments,
                edits=edits,
                hypotheses=hypotheses,
                staged_plot_dirs=staged_plot_dirs,
                include_combined=include_dsp and pngs_requested,
            )

    suggested = _build_suggested_listen(hypotheses, window, track_ids)
    _attach_listen_refs(hypotheses, suggested)
    warnings = [_warning_line(h) for h in hypotheses]

    out: dict[str, Any] = {
        "schema": SCHEMA_ID,
        "window": window,
        "timeline_start": timeline_start,
        "timeline_end": timeline_end,
        "mid_sec": mid,
        "detail": detail,
        "tracks": tracks_out,
        "auxiliary_tracks": _auxiliary_tracks(project, st, timeline_start, timeline_end),
        "clip_skew": skew,
        "comments": comments,
        "edits": edits,
        "render_status": render_status,
        "hypotheses": hypotheses,
        "suggested_listen": suggested,
        "limits": _limits(
            detail=detail,
            needs_rerender=bool(render_status.get("needs_rerender")),
            echo_skipped=echo_skipped,
            whisper_word_times=bool(whisper_only_tracks),
            window_render=rendered_lanes is not None,
        ),
        "warnings": warnings,
        "summary": _summary(tracks_out, warnings, comments),
        "prosody_notes": _prosody_notes(tracks_out) if include_prosody else [],
    }
    if speaker_roles is not None:
        out["speaker_roles"] = speaker_roles
    if visuals is not None:
        out["visuals"] = visuals
    if combined_waveform is not None:
        out["combined_waveform"] = combined_waveform
    return out


def _clock_window(start: float, end: float) -> dict[str, Any]:
    return {"clock": "timeline", "unit": "sec", "start": start, "end": end}


def _hypothesis(
    code: str,
    *,
    tracks: list[str],
    window: dict[str, Any],
    evidence: dict[str, Any],
    meaning: str | None = None,
) -> dict[str, Any]:
    spec = HYPOTHESIS_CATALOG[code]
    return {
        "code": code,
        "severity": spec["severity"],
        "confidence": spec["confidence"],
        "tracks": list(tracks),
        "window": dict(window),
        "evidence": evidence,
        "meaning": meaning or spec["meaning"],
        "next": {
            "listen": None,
            "tools": list(spec.get("tools") or []),
            "fix": {"skill": spec.get("skill"), "autonomy": spec["autonomy"]},
        },
    }


def _build_hypotheses(
    *,
    window: dict[str, Any],
    tracks_out: list[dict[str, Any]],
    render_status: dict[str, Any],
    edits: dict[str, Any],
    track_ids: list[str],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if render_status.get("needs_rerender"):
        out.append(
            _hypothesis(
                "stale_render",
                tracks=list(track_ids),
                window=window,
                evidence={
                    "premix_exists": render_status.get("premix_exists"),
                    "needs_rerender": True,
                },
            )
        )
    if render_status.get("reconciliation_stale"):
        out.append(
            _hypothesis(
                "stale_reconciliation",
                tracks=list(track_ids),
                window=window,
                evidence={"reconciliation_stale": True},
            )
        )
    pending = edits.get("pending") or []
    applied = edits.get("applied") or []
    if pending or applied:
        out.append(
            _hypothesis(
                "edits_in_window",
                tracks=sorted(
                    {
                        *(e.get("track_id") for e in pending if e.get("track_id")),
                        *(tid for e in applied for tid in (e.get("track_ids") or [])),
                    }
                )
                or list(track_ids),
                window=window,
                evidence={"pending": len(pending), "applied": len(applied)},
                meaning=(
                    f"edits_in_window: {len(pending)} pending, "
                    f"{len(applied)} applied overlapping this span"
                ),
            )
        )
        for e in pending:
            if not is_acoustic_filler_reason(e.get("reason")):
                continue
            # The edit's own span (not the whole audition window) so the reviewer
            # can seek straight to the candidate.
            span_keys = ("timeline_start", "timeline_end", "source_start", "source_end")
            out.append(
                _hypothesis(
                    "acoustic_gap_filler",
                    tracks=[e["track_id"]] if e.get("track_id") else list(track_ids),
                    window=window,
                    evidence={
                        "edit_id": e.get("id"),
                        "reason": e.get("reason"),
                        **{key: e[key] for key in span_keys if e.get(key) is not None},
                    },
                )
            )
    for t in tracks_out:
        if t.get("suppressed_only"):
            out.append(
                _hypothesis(
                    "suppressed_only_track",
                    tracks=[t["track_id"]],
                    window=window,
                    evidence={"suppressed_only": True},
                )
            )
        if t.get("muted") and (t.get("text") or "").strip():
            out.append(
                _hypothesis(
                    "muted_track_speaking",
                    tracks=[t["track_id"]],
                    window=window,
                    evidence={"muted": True, "word_count": t.get("word_count")},
                )
            )
    dense = [t for t in tracks_out if t["word_count"] >= 8]
    sparse = [t for t in tracks_out if 0 < t["word_count"] <= 3]
    if dense and sparse:
        out.append(
            _hypothesis(
                "uneven_transcript_density",
                tracks=[t["track_id"] for t in dense + sparse],
                window=window,
                evidence={
                    "dense": [t["track_id"] for t in dense],
                    "sparse": [t["track_id"] for t in sparse],
                },
            )
        )
    return out


def _visual_hypotheses(
    window: dict[str, Any],
    visuals: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for vis in visuals:
        tid = vis.get("track_id")
        if not tid:
            continue
        if vis.get("dsp_unavailable") or vis.get("error"):
            reason = vis.get("reason") or vis.get("error") or "dsp_failed"
            out.append(
                _hypothesis(
                    "dsp_unavailable",
                    tracks=[tid],
                    window=window,
                    evidence={"reason": str(reason)[:200]},
                )
            )
            continue
        hum = vis.get("hum") or {}
        if hum.get("hum_detected"):
            out.append(
                _hypothesis(
                    "hum_in_window",
                    tracks=[tid],
                    window=window,
                    evidence={
                        "hum_detected": True,
                        "dominant_frequency": hum.get("dominant_frequency"),
                        "energy_ratios": hum.get("energy_ratios"),
                    },
                )
            )
        astats = vis.get("astats") or {}
        if clipping_indicated(astats):
            out.append(
                _hypothesis(
                    "clipping_in_window",
                    tracks=[tid],
                    window=window,
                    evidence={
                        "peak_level_db": astats.get("peak_level_db"),
                        "flat_factor": astats.get("flat_factor"),
                        "peak_count": astats.get("peak_count"),
                    },
                )
            )
    return out


JOIN_LISTEN_PAD_SEC = 1.0


def _speech_cut_fix(c: SpeechCrossing, session_join: bool) -> dict[str, Any]:
    """The one command that restores the clipped audio, as arguments an agent can pass."""
    return {
        "tool": "trim_clip_edge_tool",
        "clip_id": c.clip_id,
        "edge": "in" if c.direction == "clipped_onset" else "out",
        "source_sec": round(c.suggested_source_sec, 3),
        "mode": (EditMode.RIPPLE if session_join else EditMode.GAP).value,
    }


def _speech_cut_meaning(
    c: SpeechCrossing,
    session_join: bool,
    suggested_sec: float | None = None,
    held: list[str] | None = None,
) -> str:
    suggested_sec = c.suggested_source_sec if suggested_sec is None else suggested_sec
    onset = c.direction == "clipped_onset"
    edge = "starts" if onset else "ends"
    where = (
        f"voice from source {c.voice_edge_source_sec:.2f}s, clip in-point {c.cut_source_sec:.2f}s"
        if onset
        else f"voice to source {c.voice_edge_source_sec:.2f}s, clip out-point {c.cut_source_sec:.2f}s"
    )
    head = (
        f"{c.track_id}: clip {edge} {c.removed_ms:.0f} ms "
        f"{'into' if onset else 'before the end of'} voiced speech ({where})"
    )
    if c.asr_disagrees:
        words = []
        if c.asr_prev_word is not None and c.asr_prev_end_sec is not None:
            words.append(f"'{c.asr_prev_word}' ends {c.asr_prev_end_sec:.2f}s")
        if c.asr_next_word is not None and c.asr_next_start_sec is not None:
            words.append(f"'{c.asr_next_word}' starts {c.asr_next_start_sec:.2f}s")
        lag = f", {c.asr_lag_ms:.0f} ms off the voice edge" if c.asr_lag_ms is not None else ""
        asr = f"; the transcript puts the cut between words ({'; '.join(words) or 'no word nearby'}{lag}): word times disagree with the audio here"
    else:
        asr = "; a transcript word covers the cut"
    move = (
        f"trim the in-point back to {suggested_sec:.2f}s"
        if onset
        else f"extend the out-point to {suggested_sec:.2f}s"
    )
    scope = (
        " on every track (trim_clip_edge_tool mode=ripple; this join is a session-wide cut,"
        " so every track's edge moves with it)"
        if session_join
        else f" on clip {c.clip_id} (trim_clip_edge_tool mode=gap; this edge is track-local,"
        " so only it moves; use mode=ripple when the next clip leaves no room)"
    )
    advice = (
        f"speech_crosses_cut: {head}{asr}. {move}{scope}, or move the cut to a handoff silence."
    )
    if held:
        advice += (
            f" The trim's own audio check holds this edge ({'; '.join(held)}) and no edge with"
            " a little more air passes: listen with play_audio_tool, then apply it with"
            " override_audio_checks=true, or move the cut to a handoff silence."
        )
    return advice


@batch_scope()
def _speech_cut_hypotheses(
    project: EpisodeProject,
    track_ids: list[str],
    timeline_start: float,
    timeline_end: float,
    *,
    defaults: EffectiveConfig,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for c in speech_crossings_in_window(project, track_ids, timeline_start, timeline_end):
        edge: Literal["in", "out"] = "in" if c.direction == "clipped_onset" else "out"
        session_join = is_session_join(project, c.join_timeline_sec, edge)
        fix = _speech_cut_fix(c, session_join)
        checked = check_suggested_trim(
            project,
            clip_id=c.clip_id,
            edge=edge,
            source_sec=c.suggested_source_sec,
            mode=EditMode(fix["mode"]),
            defaults=defaults,
        )
        fix["source_sec"] = round(checked.source_sec, 3)
        out.append(
            _hypothesis(
                "speech_crosses_cut",
                tracks=[c.track_id],
                window=_clock_window(
                    max(0.0, c.join_timeline_sec - JOIN_LISTEN_PAD_SEC),
                    c.join_timeline_sec + JOIN_LISTEN_PAD_SEC,
                ),
                evidence={
                    **c.to_dict(),
                    "session_join": session_join,
                    "fix": fix,
                    "fix_check": checked.to_dict(),
                },
                meaning=_speech_cut_meaning(
                    c, session_join, checked.source_sec, checked.held or None
                ),
            )
        )
    return out


ECHO_LISTEN_PAD_SEC = 1.5


def _echo_meaning(p: EchoPairProfile) -> str:
    lag = f"{p.lag_ms:+.1f} ms" if p.lag_ms is not None else "an unresolved lag"
    level = f"{p.level_db:.0f} dB down" if p.level_db is not None else "at an unmeasured level"
    example = f" (e.g. {p.examples[0]:.1f}s)" if p.examples else ""
    return (
        f"echo_risk: {p.bleed_track_id} carries {p.source_track_id}'s voice {level} at {lag} lag "
        f"in {p.consistent_frames} of {p.copy_frames} correlated frames over timeline "
        f"{p.span_start:.0f}-{p.span_end:.0f}s{example}: same-room bleed doubles "
        f"{p.source_track_id} in the mix. Inspect verified removal and retained-bleed alignment "
        f"(podcast-mute-bleed) or check mic placement."
    )


def _echo_hypotheses(
    project: EpisodeProject,
    window: dict[str, Any],
    timeline_start: float,
    timeline_end: float,
    *,
    defaults: EffectiveConfig,
) -> tuple[list[dict[str, Any]], bool]:
    """``echo_risk`` per directed mic pair, and whether any stem was skipped as stale."""
    cfg = EchoConfig()
    profiles, skipped = echo_profiles(
        project, start_sec=timeline_start, end_sec=timeline_end, defaults=defaults
    )
    out = [
        _hypothesis(
            "echo_risk",
            tracks=[p.source_track_id, p.bleed_track_id],
            window=window,
            evidence=p.to_dict(cfg),
            meaning=_echo_meaning(p),
        )
        for p in profiles
        if p.echo_risk(cfg)
    ]
    local_config = EchoConfig(
        measure_long_delays=True,
        analysis_span_sec=min(60.0, max(30.0, timeline_end - timeline_start)),
    )
    local_profiles, local_skipped = echo_profiles(
        project,
        start_sec=timeline_start,
        end_sec=timeline_end,
        config=local_config,
        defaults=defaults,
    )
    for profile in local_profiles:
        local_rows = [
            row
            for row in profile.long_delay_regions
            if row.start < timeline_end and row.end > timeline_start
        ]
        supported = [row for row in local_rows if row.supported and row.lag_ms is not None]
        lags = [row.lag_ms for row in supported if row.lag_ms is not None]
        if not lags or not any(abs(lag) > 10 for lag in lags):
            continue
        evidence = profile.to_dict(local_config)
        evidence["long_delay_regions"] = [
            row.to_dict() for row in supported[: local_config.max_examples]
        ]
        evidence["long_delay_summary"] = {
            "measured_windows": len(local_rows),
            "supported_windows": len(supported),
            "lag_ms": median(lags),
            "owner_absence_proven": False,
        }
        out.append(
            _hypothesis(
                "retained_bleed_misalignment",
                tracks=[profile.source_track_id, profile.bleed_track_id],
                window=window,
                evidence=evidence,
            )
        )
    return out, bool(skipped or local_skipped)


def _build_suggested_listen(
    hypotheses: list[dict[str, Any]],
    window: dict[str, Any],
    dialogue_ids: list[str],
) -> list[dict[str, Any]]:
    start, end = float(window["start"]), float(window["end"])
    entries: list[dict[str, Any]] = [
        {
            "id": "sl-1",
            "why": "Hear what the listener hears in this window",
            "source": "premix",
            "start": start,
            "end": end,
            "clock": "timeline",
        }
    ]
    track_specific = [h for h in hypotheses if h["code"] not in _GLOBAL_HYPOTHESIS_CODES]
    compose_ids: list[str] = []
    seen_compose: set[str] = set()
    for h in track_specific:
        for tid in h.get("tracks") or []:
            if tid in dialogue_ids and tid not in seen_compose:
                seen_compose.add(tid)
                compose_ids.append(tid)
    if len(compose_ids) >= 2 and len(entries) < MAX_SUGGESTED_LISTEN:
        entries.append(
            {
                "id": f"sl-{len(entries) + 1}",
                "why": "Hear the named tracks together without the rest of the premix",
                "track_ids": compose_ids,
                "tier": "processed",
                "start": start,
                "end": end,
                "clock": "timeline",
            }
        )
    for h in track_specific:
        examples = (h.get("evidence") or {}).get("examples") or []
        if h["code"] != "echo_risk" or not examples or len(entries) >= MAX_SUGGESTED_LISTEN:
            continue
        source, bleed = h["tracks"]
        entries.append(
            {
                "id": f"sl-{len(entries) + 1}",
                "why": f"Hear {source} doubled in {bleed} at the strongest example",
                "track_ids": [source, bleed],
                "pair": [source, bleed],
                "tier": "processed",
                "start": max(0.0, float(examples[0]) - ECHO_LISTEN_PAD_SEC),
                "end": float(examples[0]) + ECHO_LISTEN_PAD_SEC,
                "clock": "timeline",
            }
        )
    warn_tracks: list[str] = []
    seen_warn: set[str] = set()
    for h in track_specific:
        if h.get("severity") not in ("warn", "error"):
            continue
        for tid in h.get("tracks") or []:
            if tid in dialogue_ids and tid not in seen_warn:
                seen_warn.add(tid)
                warn_tracks.append(tid)
    for tid in warn_tracks:
        if len(entries) >= MAX_SUGGESTED_LISTEN:
            break
        entries.append(
            {
                "id": f"sl-{len(entries) + 1}",
                "why": f"Isolate {tid} with FX+edits",
                "source": f"processed:{tid}",
                "start": start,
                "end": end,
                "clock": "timeline",
            }
        )
    return entries


def _attach_listen_refs(
    hypotheses: list[dict[str, Any]],
    suggested: list[dict[str, Any]],
) -> None:
    premix_id = next((s["id"] for s in suggested if s.get("source") == "premix"), None)
    compose_id = next((s["id"] for s in suggested if s.get("track_ids")), None)
    isolate_by_track = {
        s["source"].split(":", 1)[1]: s["id"]
        for s in suggested
        if isinstance(s.get("source"), str) and s["source"].startswith("processed:")
    }
    pair_listen = {tuple(s["pair"]): s["id"] for s in suggested if s.get("pair")}
    for h in hypotheses:
        tracks = h.get("tracks") or []
        listen = premix_id
        if tuple(tracks) in pair_listen:
            listen = pair_listen[tuple(tracks)]
        elif len(tracks) == 1 and tracks[0] in isolate_by_track:
            listen = isolate_by_track[tracks[0]]
        elif len(tracks) >= 2 and compose_id:
            listen = compose_id
        h["next"]["listen"] = listen


def _limits(
    *,
    detail: str,
    needs_rerender: bool,
    echo_skipped: bool = False,
    whisper_word_times: bool = False,
    window_render: bool = False,
) -> list[str]:
    out = ["cannot_hear", "captions_are_transcript_not_audio"]
    if needs_rerender:
        out.append("needs_rerender")
    if echo_skipped:
        out.append("echo_check_needs_fresh_stems")
    if window_render:
        out.append("echo_check_not_run_on_window_render")
    if whisper_word_times:
        out.append("whisper_word_times")
    if detail == "visual":
        out.append("visuals_are_degradation_not_asr")
    return out


def _warning_line(hypothesis: dict[str, Any]) -> str:
    code = hypothesis["code"]
    meaning = hypothesis.get("meaning") or ""
    if meaning.startswith(f"{code}:"):
        return meaning
    return f"{code}: {meaning}"


def _speaker_roles_for_window(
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
    st = SessionTimeline(project)
    mid = (timeline_start + timeline_end) / 2.0
    tracks_out: dict[str, Any] = {}
    for tid in track_ids:
        src = st.timeline_to_source(tid, TimelineSec(mid))
        if src is None:
            continue
        center = float(src)
        half = max(0.15, (timeline_end - timeline_start) / 4.0)
        ws = score_window(
            project,
            tid,
            center - half,
            center + half,
            ctx.speaker_id,
            backend,
            profiles=profiles,
        )
        role, match_id = classify_track_role(ws, tid, ctx.speaker_id)
        tracks_out[tid] = {
            "role": role,
            "match_identity": match_id,
            "margin": ws.margin if ws else 0.0,
            "best_home_track": ws.best_track_id if ws else None,
        }
    return tracks_out if tracks_out else None


def _active_effects(project: EpisodeProject, track_id: str) -> list[dict[str, Any]]:
    chain = next((c for c in project.processing_chains if c.track_id == track_id), None)
    if chain is None:
        return []
    return [
        {
            "effect": fx.effect,
            "bypass": fx.bypass,
            "params": fx.params if not fx.bypass else {},
        }
        for fx in chain.effects
        if not fx.bypass
    ]


def _comments_in_window(
    project: EpisodeProject,
    timeline_start: float,
    timeline_end: float,
    *,
    full: bool,
) -> list[dict[str, Any]]:
    rows = []
    for c in list_comments(project, include_resolved=True):
        c_end = c.timeline_end if c.timeline_end is not None else c.timeline_start
        if c_end < timeline_start or c.timeline_start > timeline_end:
            continue
        open_actions = [a for a in c.action_items if not a.done]
        entry: dict[str, Any] = {
            "id": c.id,
            "body": c.body,
            "author": c.author,
            "timeline_start": c.timeline_start,
            "timeline_end": c.timeline_end,
            "resolved": c.resolved,
            "open_action_count": len(open_actions),
        }
        if full:
            entry["track_ids"] = list(c.track_ids)
            entry["action_items"] = [
                {"id": a.id, "text": a.text, "done": a.done} for a in c.action_items
            ]
        rows.append(entry)
    return rows


def _edits_in_window(
    project: EpisodeProject,
    st: SessionTimeline,
    timeline_start: float,
    timeline_end: float,
    *,
    full: bool,
    edges: CutEdgeEvidence | None = None,
) -> dict[str, Any]:
    pending: list[dict[str, Any]] = []
    for e in project.edit_decisions:
        if e.applied:
            continue
        selected = e.exact_range if edges is not None else None
        requested = (
            tuple((interval.start, interval.end) for interval in selected.intervals)
            if selected
            else ()
        )
        if requested and not any(a <= timeline_end and b >= timeline_start for a, b in requested):
            continue
        target = pending_cut_target(project, e) if edges is not None else None
        tl: Sequence[tuple[float, float]]
        if isinstance(target, CutTarget):
            tl = target.ranges
        elif requested:
            # A stale selection belongs in its requested window without claiming placed edges.
            tl = requested
        elif e.timebase == "timeline" or e.track_id is None:
            tl = [(float(e.start), float(e.end))]
        else:
            tl = st.map_source_span(e.track_id, SourceSec(e.start), SourceSec(e.end))
        if tl:
            tl_start = min(a for a, _ in tl)
            tl_end = max(b for _, b in tl)
            if tl_end < timeline_start or tl_start > timeline_end:
                continue
        elif e.track_id is not None:
            mid_src = (e.start + e.end) / 2.0
            mid_tl = st.source_to_timeline(e.track_id, SourceSec(mid_src))
            if mid_tl is None or not (timeline_start <= float(mid_tl) <= timeline_end):
                continue
            tl_start, tl_end = float(mid_tl), float(mid_tl)
        else:
            continue
        entry: dict[str, Any] = {
            "id": e.id,
            "track_id": e.track_id,
            "reason": e.reason,
            "review_required": e.review_required,
            "cut_confidence": e.cut_confidence,
            "timeline_start": tl_start,
            "timeline_end": tl_end,
        }
        if full:
            entry.update(
                {"source_start": e.start, "source_end": e.end, "boundary_mode": e.boundary_mode}
            )
        if edges is not None and target is not None:
            entry["cut_edges"] = edges.report(target) if isinstance(target, CutTarget) else target
        pending.append(entry)

    applied: list[dict[str, Any]] = []
    for r in project.editorial.edit_log:
        rs, re_ = r.timeline_start, r.timeline_end
        if rs is None or re_ is None:
            continue
        if re_ < timeline_start or rs > timeline_end:
            continue
        entry = {
            "id": r.id,
            "operation": r.operation,
            "reason": r.reason,
            "timeline_start": rs,
            "timeline_end": re_,
            "cut_confidence": r.cut_confidence,
        }
        if full:
            entry.update(
                {
                    "track_ids": list(r.track_ids),
                    "source_start": r.source_start,
                    "source_end": r.source_end,
                    "boundary_mode": r.boundary_mode,
                }
            )
        applied.append(entry)

    return {"pending": pending, "applied": applied}


def _safe_dsp_reason(exc: BaseException, project: EpisodeProject) -> str:
    text = f"{type(exc).__name__}: {exc}"
    with contextlib.suppress(OSError):
        text = text.replace(str(project.workspace_path()), "")
    return text[:300]


def _speech_activity(
    project: EpisodeProject,
    track_id: str,
    stem_status: dict[str, Any],
    timeline_start: float,
    timeline_end: float,
) -> SpeechActivity:
    from podcast_mcp.engines.play_audit import stem_hash_matches, stem_revision
    from podcast_mcp.engines.stem_activity import measure_stem_activity

    if timeline_end - timeline_start > MAX_DSP_WINDOW_SEC:
        return {"status": "unavailable", "reason": "window_too_long"}
    stem = stem_status.get("stem_path")
    if not stem:
        return {"status": "unavailable", "reason": "missing_stem"}
    if not stem_status.get("stem_is_fresh"):
        return {"status": "unavailable", "reason": "stale_stem"}
    expected_end = stem_status.get("expected_duration_sec")
    if expected_end is not None:
        timeline_end = min(expected_end, timeline_end)
    # Stem publishes replace the WAV and its hash sidecar separately. Measure
    # only if the same expected revision is present before and after the read.
    revision = stem_revision(project, track_id)
    expected_hash = stem_status["render_hash"]
    if revision is None or not stem_hash_matches(project, track_id, expected_hash):
        return {"status": "unavailable", "reason": "stale_stem"}
    activity = measure_stem_activity(Path(stem), timeline_start, timeline_end)
    if (
        not stem_hash_matches(project, track_id, expected_hash)
        or stem_revision(project, track_id) != revision
    ):
        return {"status": "unavailable", "reason": "stale_stem"}
    return activity


def _rendered_speech_activity(lane: RenderedLaneWindow | None) -> SpeechActivity:
    from podcast_mcp.engines.stem_activity import measure_stem_activity

    if lane is None:
        return {"status": "unavailable", "reason": "render_unavailable"}
    duration = lane.clock["frames"] / lane.clock["sample_rate"]
    return measure_stem_activity(lane.path, 0.0, duration, timeline_origin=lane.start)


def _diagnostics_for_tracks(
    project: EpisodeProject,
    track_ids: list[str],
    timeline_start: float,
    timeline_end: float,
    *,
    pngs: bool = True,
    stage_plots: Callable[[Path], Path] | None = None,
    prove_window_clock: bool = False,
    rendered_lanes: Mapping[str, RenderedLaneWindow] | None = None,
    activity: Mapping[str, SpeechActivity],
    defaults: EffectiveConfig,
) -> list[dict[str, Any]]:
    from podcast_mcp.edits.audio_quality import DiagnosticsWindowError, audio_diagnostics_report

    window = _clock_window(timeline_start, timeline_end)
    span = timeline_end - timeline_start
    visuals: list[dict[str, Any]] = []
    if rendered_lanes is None and span > MAX_DSP_WINDOW_SEC:
        reason = f"window_too_long:{span:.1f}s>{MAX_DSP_WINDOW_SEC:.0f}s"
        for tid in track_ids:
            visuals.append({"track_id": tid, "dsp_unavailable": True, "reason": reason})
        return visuals
    for tid in track_ids:
        lane = rendered_lanes.get(tid) if rendered_lanes is not None else None
        if rendered_lanes is not None and lane is None:
            visuals.append(
                {"track_id": tid, "dsp_unavailable": True, "reason": "render_unavailable"}
            )
            continue
        try:
            report = audio_diagnostics_report(
                project,
                tid,
                start_sec=timeline_start,
                end_sec=timeline_end,
                pngs=pngs,
                stage_plots=stage_plots,
                prove_window_clock=prove_window_clock,
                rendered_window=lane,
                defaults=defaults,
            )
            row: dict[str, Any] = {
                "track_id": tid,
                "window": report.get("window") or window,
                "astats": report.get("astats"),
                "hum": report.get("hum"),
            }
            if "window_render" in report:
                row["window_render"] = {
                    **report["window_render"],
                    "speech_islands": detected_speech_islands(activity[tid]),
                }
            if prove_window_clock:
                row["_window_clock_proven"] = report.get("_window_clock_proven")
                row["_window_fresh_stem"] = report.get("_window_fresh_stem")
            if pngs:
                row["spectrogram_png"] = report.get("spectrogram_png")
                row["waveform_png"] = report.get("waveform_png")
            visuals.append(row)
        except DiagnosticsWindowError as exc:
            visuals.append({"track_id": tid, "dsp_unavailable": True, "reason": str(exc)[:300]})
        except Exception as exc:
            log.debug("Visual DSP audit failed for %s", tid, exc_info=True)
            visuals.append(
                {
                    "track_id": tid,
                    "dsp_unavailable": True,
                    "reason": _safe_dsp_reason(exc, project),
                }
            )
    return visuals


def _enrich_visuals(
    visuals: list[dict[str, Any]],
    *,
    project: EpisodeProject,
    timeline: SessionTimeline,
    timeline_start: float,
    timeline_end: float,
    words_timeline: dict[str, list[_VisualWord]],
    rendered_words: Mapping[str, Sequence[_PlacedWord]],
    comments: list[dict[str, Any]],
    edits: dict[str, Any],
    hypotheses: list[dict[str, Any]],
    staged_plot_dirs: dict[Path, Path],
    include_combined: bool,
) -> CombinedWaveform | None:

    plot = {
        "x0": 0.0,
        "x1": 1.0,
        "time_linear": True,
        "freq": "log",
        "read_for": "degradation_not_asr",
    }
    pending = edits.get("pending") or []
    for vis in visuals:
        if vis.get("dsp_unavailable") or vis.get("error"):
            continue
        tid = vis["track_id"]
        start, end = timeline_start, timeline_end
        if "window_render" in vis:
            start, end = vis["window"]["start"], vis["window"]["end"]
        words = words_timeline.get(tid) or []
        if vis.get("_window_clock_proven"):
            boundaries = _visual_word_boundaries(
                project, timeline, tid, start, end, placed=rendered_words.get(tid)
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
            comments=comments,
            pending_edits=pending,
            hypotheses=hypotheses,
        )
    combined = (
        build_combined_waveform(
            project, timeline, visuals, staged_plot_dirs, _burn_marks, timeline_start, timeline_end
        )
        if include_combined
        else None
    )
    _publish_visuals(visuals, timeline_start, timeline_end, staged_plot_dirs)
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


def _word_boundary_pieces(
    project: EpisodeProject, timeline: SessionTimeline, track_id: str
) -> Iterator[tuple[str | None, TimelineSourceSpan]]:
    """The selected recording and paired clocks of each lane placement."""
    pieces = timeline.lane_clip_spans(track_id)
    if pieces:
        for piece in pieces:
            yield piece.clip.source_id, piece
        return

    track = project.track_by_id(track_id)
    if track and not track.timeline_empty and track.media and track.media.duration_sec:
        duration = track.media.duration_sec
        yield (
            None,
            TimelineSourceSpan(
                timeline_start=TimelineSec(0.0),
                timeline_end=TimelineSec(duration),
                source_start=SourceSec(0.0),
                source_end=SourceSec(duration),
            ),
        )


def _placed_visual_words(
    project: EpisodeProject,
    timeline: SessionTimeline,
    track_id: str,
    start: float,
    end: float,
) -> Iterator[_PlacedWord]:
    transcripts = dict(project.selected_source_transcripts(track_id))
    indexes: dict[str | None, HalfOpenIntervalIndex] = {}
    for source_id, piece in _word_boundary_pieces(project, timeline, track_id):
        shift = clip_source_to_timeline_shift(piece)
        left = max(piece.source_start, start - shift)
        right = min(piece.source_end, end - shift)
        transcript = transcripts.get(source_id)
        if transcript is None or right <= left:
            continue
        if source_id not in indexes:
            indexes[source_id] = HalfOpenIntervalIndex.build(
                (word.start, word.end) for word in transcript.words
            )
        for ordinal in indexes[source_id].overlapping_ordinals(left, right):
            word = transcript.words[ordinal]
            if word.ignored:
                continue
            a = max(start, max(left, word.start) + shift)
            b = min(end, min(right, word.end) + shift)
            if b > a:
                yield _PlacedWord(a, b, word, transcript.word_aligner)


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
            _placed_visual_words(project, timeline, track_id, start, end),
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


def _has_any_words(
    project: EpisodeProject,
    track_id: str,
    spans: Sequence[tuple[Any, Any]],
) -> bool:
    tr = project.transcript_for_track(track_id)
    if not tr or not tr.words or not spans:
        return False
    for w in tr.words:
        for a, b in spans:
            if w.end > float(a) and w.start < float(b):
                return True
    return False


def _words_in_source_spans(
    project: EpisodeProject,
    track_id: str,
    spans: Sequence[tuple[Any, Any]],
) -> list[Any]:
    tr = project.transcript_for_track(track_id)
    if not tr or not tr.words or not spans:
        return []
    out = []
    for w in tr.words:
        if w.suppressed:
            continue
        for a, b in spans:
            if w.end > float(a) and w.start < float(b):
                out.append(w)
                break
    return out


def _alignment_shifts(first: Clip, mid: float, src_mid: float | None) -> tuple[float, ...]:
    """The shifts (timeline minus source) a track's first clip accepts as its alignment at ``mid``.

    An untimed first clip has one. A timed one has the shift in force when the window is
    inside it; elsewhere its base shift or the shift after its last step, so a later clip
    that stayed put or followed a timing step is the same alignment in every window.
    """
    base = float(first.timeline_start) - float(first.source_start)
    if first.timing is None:
        return (base,)
    if src_mid is not None and first.timeline_start <= mid < first.timeline_end:
        return (shift_at(first, float(src_mid)),)
    return (base, shift_at(first, float(first.source_end)))


def _clip_skew_warnings(
    source_at_mid: dict[str, float | None],
    *,
    mid: float,
    alignment_shift: dict[str, tuple[float, ...]],
    skew_warn_sec: float,
) -> dict[str, Any]:
    """Source-clock deltas at window mid, and which pairs have drifted apart.

    ``source_delta_sec`` alone is not desync: tracks aligned with different offsets
    (local recorders) differ by design. Each track's shift at mid (timeline minus
    source) is compared with its own first clip's shift (its alignment); a session
    ripple moves every track's shift alike and a track-local punch moves none, so a
    pair whose shifts moved apart by more than ``skew_warn_sec`` was rippled on one
    track only (``skewed``).
    """
    pairs: list[dict[str, Any]] = []
    warnings: list[str] = []
    present = {tid: src for tid, src in source_at_mid.items() if src is not None}
    ids = list(present)
    drift = {
        tid: [(mid - present[tid]) - shift for shift in alignment_shift[tid]]
        for tid in ids
        if tid in alignment_shift
    }
    for i, left in enumerate(ids):
        for right in ids[i + 1 :]:
            delta = abs(present[left] - present[right])
            skew = (
                min(abs(a - b) for a in drift[left] for b in drift[right])
                if left in drift and right in drift
                else 0.0
            )
            skewed = skew > skew_warn_sec
            pairs.append(
                {
                    "track_a": left,
                    "track_b": right,
                    "source_delta_sec": round(delta, 6),
                    "skew_sec": round(skew, 6),
                    "skewed": skewed,
                }
            )
            if skewed:
                warnings.append(
                    f"{left} and {right} are {skew * 1000:.0f} ms out of sync at "
                    f"{mid:.2f}s relative to their alignment (a single-track ripple moved "
                    f"one of them); undo it, or trim the join on every track"
                )
    return {
        "threshold_sec": skew_warn_sec,
        "pairs": pairs,
        "warnings": warnings,
        "any_skewed": bool(warnings),
    }


def _summary(
    tracks: list[dict[str, Any]],
    warnings: list[str],
    comments: list[dict[str, Any]],
) -> str:
    bits = []
    for t in tracks:
        label = t["track_id"]
        text = t["text"] or "(silence / no words)"
        if len(text) > 120:
            text = text[:117] + "…"
        fx = t.get("effects") or []
        fx_note = f" [{len(fx)} fx]" if fx else ""
        bits.append(f"{label}: {text}{fx_note}")
    head = " | ".join(bits) if bits else "no dialogue tracks"
    extras = []
    if comments:
        extras.append(count_noun(len(comments), "comment"))
    if warnings:
        extras.append(count_noun(len(warnings), "warning"))
    if extras:
        return f"{head}  [{', '.join(extras)}]"
    return head

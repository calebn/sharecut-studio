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
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.audition_acoustics import attach_audition_acoustics
from podcast_mcp.edits.audition_cut_edges import CutEdgeEvidence
from podcast_mcp.edits.audition_dsp import (
    _diagnostics_for_tracks,
    _rendered_speech_activity,
    _safe_dsp_reason,
    _speech_activity,
)
from podcast_mcp.edits.audition_hypotheses import (
    _attach_listen_refs,
    _build_hypotheses,
    _build_suggested_listen,
    _clip_skew_hypothesis,
    _clock_window,
    _visual_hypotheses,
    _warning_line,
)
from podcast_mcp.edits.audition_join_echo import _echo_hypotheses, _speech_cut_hypotheses
from podcast_mcp.edits.audition_skew import alignment_shifts, clip_skew_warnings
from podcast_mcp.edits.audition_speaker_roles import speaker_roles_for_window
from podcast_mcp.edits.audition_timeline import (
    PlacedWord as _PlacedWord,
)
from podcast_mcp.edits.audition_timeline import (
    build_word_timeline,
    once_each,
    placed_words_in_window,
)
from podcast_mcp.edits.audition_visuals import _enrich_visuals, _VisualWord
from podcast_mcp.edits.audition_window_rows import (
    _active_effects,
    _auxiliary_tracks,
    _comments_in_window,
    _edits_in_window,
    _has_any_words,
    _words_in_source_spans,
)
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.engines.render_status import render_status_report
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.window_render import RenderedLaneWindow
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.text import count_noun
from podcast_mcp.util.timebase import SourceSec, TimelineSec
from podcast_mcp.util.tracks import dialogue_track_ids

if TYPE_CHECKING:
    from podcast_mcp.engines.prosody import ProsodyParams
    from podcast_mcp.engines.stem_activity import SpeechActivity

DetailLevel = Literal["summary", "full", "visual"]


SCHEMA_ID = "audition_context.v2"

DEFAULT_SKEW_WARN_SEC = 0.05

MAX_PROSODY_NOTES = 8

# Dialogue tracks' source clocks at one timeline instant are reported on
# ``tracks[].source_at_mid`` / ``clip_skew.pairs``. Unequal per-track cuts make
# those clocks diverge; that is remaining-clip math, not recorder desync.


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


def _render_status_summary(render: Mapping[str, Any]) -> dict[str, Any]:
    return {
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


def build_audition_context(
    project: EpisodeProject,
    timeline_start: float,
    timeline_end: float,
    *,
    skew_warn_sec: float = DEFAULT_SKEW_WARN_SEC,
    detail: str = "summary",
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
        speaker_roles = speaker_roles_for_window(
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
            alignment_shift[tid] = alignment_shifts(first, mid, src_mid)
        # A track's first transcript says nothing about another file that plays here.
        if rendered_lanes is None and len(project.selected_source_transcripts(tid)) < 2:
            transcript = project.transcript_for_track(tid)
            word_aligner = transcript.word_aligner if transcript is not None else None
            whisper_times = bool(transcript and transcript.words and word_aligner is None)
            words = _words_in_source_spans(project, tid, spans)
            suppressed_only = not words and _has_any_words(project, tid, spans)
        else:
            lane = (rendered_lanes or {}).get(tid)
            heard = (lane.start, lane.end) if lane else (timeline_start, timeline_end)
            placed = sorted(
                placed_words_in_window(project, st, tid, *heard),
                key=lambda entry: (entry.start, entry.end),
            )
            rendered_words[tid] = placed
            words = [entry.word for entry in once_each(placed) if not entry.word.suppressed]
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

    skew = clip_skew_warnings(
        source_at_mid,
        mid=mid,
        alignment_shift=alignment_shift,
        skew_warn_sec=skew_warn_sec,
        project=project,
        timeline=st,
        track_ids=track_ids,
        window=(timeline_start, timeline_end),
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
    render_status = _render_status_summary(render)

    hypotheses = _build_hypotheses(
        window=window,
        tracks_out=tracks_out,
        render_status=render_status,
        edits=edits,
        track_ids=track_ids,
    )
    if skew["any_skewed"]:
        hypotheses.append(_clip_skew_hypothesis(skew, window, skew_warn_sec))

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
            # Fresh stems stay primary; under ``fresh=True`` stale stems fall back to rendered lanes.
            echo_hyps, echo_skipped = _echo_hypotheses(
                project,
                window,
                timeline_start,
                timeline_end,
                rendered_lanes=rendered_lanes,
                defaults=defaults,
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
        "word_timeline": build_word_timeline(
            project, st, track_ids, timeline_start, timeline_end, rendered_words=rendered_words
        ),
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
    attach_audition_acoustics(
        out, project, st, dsp, activity, include_dsp=include_dsp, defaults=defaults
    )
    return out


def _limits(
    *,
    detail: str,
    needs_rerender: bool,
    echo_skipped: bool = False,
    whisper_word_times: bool = False,
) -> list[str]:
    out = ["cannot_hear", "captions_are_transcript_not_audio"]
    if needs_rerender:
        out.append("needs_rerender")
    if echo_skipped:
        out.append("echo_check_needs_fresh_stems")
    if whisper_word_times:
        out.append("whisper_word_times")
    if detail == "visual":
        out.append("visuals_are_degradation_not_asr")
    return out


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

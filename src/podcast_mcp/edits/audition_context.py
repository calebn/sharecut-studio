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
from dataclasses import dataclass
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
from podcast_mcp.edits.audition_visuals import (
    _enrich_visuals,
    _VisualEnrichContext,
    _VisualWord,
)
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
from podcast_mcp.util.word_spacing import spaced

if TYPE_CHECKING:
    from podcast_mcp.edits.audition_waveform import CombinedWaveform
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


@dataclass(frozen=True)
class AuditionOptions:
    """Optional acoustics, prosody, and visual-rendering options for :func:`build_audition_context`."""

    skew_warn_sec: float = DEFAULT_SKEW_WARN_SEC
    render_visual_pngs: bool | None = None
    include_dsp: bool = True
    include_prosody: bool = True
    prosody_params: ProsodyParams | None = None
    rendered_lanes: Mapping[str, RenderedLaneWindow] | None = None


DEFAULT_AUDITION_OPTIONS = AuditionOptions()


@dataclass(frozen=True)
class _AuditionOptions:
    project: EpisodeProject
    st: SessionTimeline
    track_ids: list[str]
    timeline_start: float
    timeline_end: float
    mid: float
    detail: str
    pngs_requested: bool
    include_dsp: bool
    include_prosody: bool
    prosody_params: ProsodyParams | None
    rendered_lanes: Mapping[str, RenderedLaneWindow] | None
    defaults: EffectiveConfig


@dataclass(frozen=True)
class _TrackWords:
    words: list[Any]
    suppressed_only: bool
    word_aligner: str | None
    whisper_times: bool
    placed: list[_PlacedWord] | None


@dataclass(frozen=True)
class _TrackWindowState:
    tracks_out: list[dict[str, Any]]
    source_at_mid: dict[str, float | None]
    alignment_shift: dict[str, tuple[float, ...]]
    words_timeline: dict[str, list[_VisualWord]]
    rendered_words: dict[str, list[_PlacedWord]]
    whisper_only_tracks: list[str]


def _validate_audition_args(
    timeline_start: float,
    timeline_end: float,
    detail: str,
    render_visual_pngs: bool | None,
) -> bool:
    if timeline_end <= timeline_start:
        raise CodedValueError("timeline_end must be after timeline_start", code="invalid_range")
    if detail not in ("summary", "full", "visual"):
        raise CodedValueError(
            "detail must be summary, full, or visual. Pass one of those levels.",
            code="invalid_detail",
        )
    return detail == "visual" if render_visual_pngs is None else render_visual_pngs


def _track_words(
    opts: _AuditionOptions,
    tid: str,
    spans: list[tuple[SourceSec, SourceSec]],
) -> _TrackWords:
    # A track's first transcript says nothing about another file that plays here.
    if opts.rendered_lanes is None and len(opts.project.selected_source_transcripts(tid)) < 2:
        transcript = opts.project.transcript_for_track(tid)
        word_aligner = transcript.word_aligner if transcript is not None else None
        whisper_times = bool(transcript and transcript.words and word_aligner is None)
        words = _words_in_source_spans(opts.project, tid, spans)
        suppressed_only = not words and _has_any_words(opts.project, tid, spans)
        return _TrackWords(words, suppressed_only, word_aligner, whisper_times, None)

    lane = (opts.rendered_lanes or {}).get(tid)
    heard = (lane.start, lane.end) if lane else (opts.timeline_start, opts.timeline_end)
    placed = sorted(
        placed_words_in_window(opts.project, opts.st, tid, *heard),
        key=lambda entry: (entry.start, entry.end),
    )
    words = [entry.word for entry in once_each(placed) if not entry.word.suppressed]
    suppressed_only = bool(placed) and not words
    aligners = {entry.word_aligner for entry in placed}
    word_aligner = next(iter(aligners)) if len(aligners) == 1 else None
    whisper_times = None in aligners
    return _TrackWords(words, suppressed_only, word_aligner, whisper_times, placed)


def _collect_tracks_window(opts: _AuditionOptions) -> _TrackWindowState:
    state = _TrackWindowState(
        tracks_out=[],
        source_at_mid={},
        alignment_shift={},
        words_timeline={},
        rendered_words={},
        whisper_only_tracks=[],
    )
    for tid in opts.track_ids:
        spans = opts.st.map_timeline_span(
            tid, TimelineSec(opts.timeline_start), TimelineSec(opts.timeline_end)
        )
        src_mid = opts.st.timeline_to_source(tid, TimelineSec(opts.mid))
        state.source_at_mid[tid] = float(src_mid) if src_mid is not None else None
        first = next(iter(clips_for_track(opts.project, tid)), None)
        if first is not None:
            state.alignment_shift[tid] = alignment_shifts(first, opts.mid, src_mid)
        tw = _track_words(opts, tid, spans)
        if tw.placed is not None:
            state.rendered_words[tid] = tw.placed
        if tw.whisper_times:
            state.whisper_only_tracks.append(tid)
        text = spaced([w.text for w in tw.words]).strip()
        if opts.detail == "visual" and not opts.pngs_requested:
            anchors = opts.st.anchor_source_spans(
                tid, [(SourceSec(w.start), SourceSec(w.end)) for w in tw.words]
            )
            state.words_timeline[tid] = [
                _VisualWord(anchor.start, word.text, anchor.end)
                for word, anchor in zip(tw.words, anchors, strict=True)
                if anchor is not None
            ]
        track_info: dict[str, Any] = {
            "track_id": tid,
            "kind": "transcript_caption",
            "source_spans": [
                {"clock": "source", "start": float(a), "end": float(b)} for a, b in spans
            ],
            "source_at_mid": state.source_at_mid[tid],
            "word_count": len(tw.words),
            "text": text,
            "suppressed_only": tw.suppressed_only,
            "effects": _active_effects(opts.project, tid),
            "muted": bool(getattr(opts.project.track_by_id(tid), "muted", False)),
            "word_aligner": tw.word_aligner,
        }
        if opts.include_prosody:
            track_info["prosody"] = _prosody_for_track(
                opts.project, opts.st, tid, spans, opts.prosody_params
            )
        state.tracks_out.append(track_info)
    return state


def _populate_speech_activity(
    opts: _AuditionOptions,
    tracks_out: list[dict[str, Any]],
    render: Mapping[str, Any],
) -> dict[str, SpeechActivity]:
    activity: dict[str, SpeechActivity] = {}
    if opts.include_dsp and opts.detail != "summary":
        for row in tracks_out:
            tid = row["track_id"]
            if opts.rendered_lanes is not None:
                activity[tid] = _rendered_speech_activity(opts.rendered_lanes.get(tid))
            else:
                activity[tid] = _speech_activity(
                    opts.project, tid, render["tracks"][tid], opts.timeline_start, opts.timeline_end
                )
            row["speech_activity"] = activity[tid]
    return activity


def _run_dsp_and_visuals(
    opts: _AuditionOptions,
    state: _TrackWindowState,
    *,
    window: dict[str, Any],
    activity: dict[str, SpeechActivity],
    comments: list[dict[str, Any]],
    edits: dict[str, Any],
    hypotheses: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]] | None, CombinedWaveform | None, bool]:
    combined_waveform: CombinedWaveform | None = None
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
                opts.project,
                opts.track_ids,
                opts.timeline_start,
                opts.timeline_end,
                pngs=opts.pngs_requested,
                stage_plots=stage_plots if opts.detail == "visual" else None,
                prove_window_clock=opts.detail == "visual",
                rendered_lanes=opts.rendered_lanes,
                activity=activity,
                defaults=opts.defaults,
            )
            if opts.include_dsp
            else []
        )
        hypotheses.extend(_visual_hypotheses(window, dsp))
        echo_skipped = False
        if opts.include_dsp:
            hypotheses.extend(
                _speech_cut_hypotheses(
                    opts.project,
                    opts.track_ids,
                    opts.timeline_start,
                    opts.timeline_end,
                    defaults=opts.defaults,
                )
            )
            # Fresh stems stay primary; under ``fresh=True`` stale stems fall back to rendered lanes.
            echo_hyps, echo_skipped = _echo_hypotheses(
                opts.project,
                window,
                opts.timeline_start,
                opts.timeline_end,
                rendered_lanes=opts.rendered_lanes,
                defaults=opts.defaults,
            )
            hypotheses.extend(echo_hyps)

        visuals: list[dict[str, Any]] | None = None
        if opts.detail == "visual":
            visuals = dsp
            combined_waveform = _enrich_visuals(
                visuals,
                context=_VisualEnrichContext(
                    project=opts.project,
                    timeline=opts.st,
                    timeline_start=opts.timeline_start,
                    timeline_end=opts.timeline_end,
                    words_timeline=state.words_timeline,
                    rendered_words=state.rendered_words,
                    comments=comments,
                    edits=edits,
                    hypotheses=hypotheses,
                    staged_plot_dirs=staged_plot_dirs,
                    include_combined=opts.include_dsp and opts.pngs_requested,
                ),
            )
    return dsp, visuals, combined_waveform, echo_skipped


@dataclass(frozen=True)
class _DspVisualOutputs:
    dsp: list[dict[str, Any]]
    visuals: list[dict[str, Any]] | None
    combined_waveform: CombinedWaveform | None
    echo_skipped: bool
    activity: dict[str, SpeechActivity]


@dataclass(frozen=True)
class _WindowPayloadParts:
    window: dict[str, Any]
    skew: dict[str, Any]
    render_status: dict[str, Any]
    comments: list[dict[str, Any]]
    edits: dict[str, Any]
    hypotheses: list[dict[str, Any]]
    speaker_roles: dict[str, Any] | None


def _assemble_audition_payload(
    opts: _AuditionOptions,
    state: _TrackWindowState,
    parts: _WindowPayloadParts,
    dsp_out: _DspVisualOutputs,
) -> dict[str, Any]:
    suggested = _build_suggested_listen(parts.hypotheses, parts.window, opts.track_ids)
    _attach_listen_refs(parts.hypotheses, suggested)
    warnings = [_warning_line(h) for h in parts.hypotheses]

    out: dict[str, Any] = {
        "schema": SCHEMA_ID,
        "window": parts.window,
        "timeline_start": opts.timeline_start,
        "timeline_end": opts.timeline_end,
        "mid_sec": opts.mid,
        "detail": opts.detail,
        "tracks": state.tracks_out,
        "word_timeline": build_word_timeline(
            opts.project,
            opts.st,
            opts.track_ids,
            opts.timeline_start,
            opts.timeline_end,
            rendered_words=state.rendered_words,
        ),
        "auxiliary_tracks": _auxiliary_tracks(
            opts.project, opts.st, opts.timeline_start, opts.timeline_end
        ),
        "clip_skew": parts.skew,
        "comments": parts.comments,
        "edits": parts.edits,
        "render_status": parts.render_status,
        "hypotheses": parts.hypotheses,
        "suggested_listen": suggested,
        "limits": _limits(
            detail=opts.detail,
            needs_rerender=bool(parts.render_status.get("needs_rerender")),
            echo_skipped=dsp_out.echo_skipped,
            whisper_word_times=bool(state.whisper_only_tracks),
        ),
        "warnings": warnings,
        "summary": _summary(state.tracks_out, warnings, parts.comments),
        "prosody_notes": _prosody_notes(state.tracks_out) if opts.include_prosody else [],
    }
    if parts.speaker_roles is not None:
        out["speaker_roles"] = parts.speaker_roles
    if dsp_out.visuals is not None:
        out["visuals"] = dsp_out.visuals
    if dsp_out.combined_waveform is not None:
        out["combined_waveform"] = dsp_out.combined_waveform
    attach_audition_acoustics(
        out,
        opts.project,
        opts.st,
        dsp_out.dsp,
        dsp_out.activity,
        include_dsp=opts.include_dsp,
        defaults=opts.defaults,
    )
    return out


def build_audition_context(
    project: EpisodeProject,
    timeline_start: float,
    timeline_end: float,
    *,
    detail: str = "summary",
    options: AuditionOptions = DEFAULT_AUDITION_OPTIONS,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    pngs_requested = _validate_audition_args(
        timeline_start, timeline_end, detail, options.render_visual_pngs
    )
    track_ids = dialogue_track_ids(project)
    speaker_roles: dict[str, Any] | None = None
    if detail in ("full", "visual"):
        speaker_roles = speaker_roles_for_window(project, track_ids, timeline_start, timeline_end)

    st = SessionTimeline(project)
    mid = (timeline_start + timeline_end) / 2.0
    window = _clock_window(timeline_start, timeline_end)
    opts = _AuditionOptions(
        project=project,
        st=st,
        track_ids=track_ids,
        timeline_start=timeline_start,
        timeline_end=timeline_end,
        mid=mid,
        detail=detail,
        pngs_requested=pngs_requested,
        include_dsp=options.include_dsp,
        include_prosody=options.include_prosody,
        prosody_params=options.prosody_params,
        rendered_lanes=options.rendered_lanes,
        defaults=defaults,
    )
    state = _collect_tracks_window(opts)
    skew = clip_skew_warnings(
        state.source_at_mid,
        mid=mid,
        alignment_shift=state.alignment_shift,
        skew_warn_sec=options.skew_warn_sec,
        project=project,
        timeline=st,
        track_ids=track_ids,
        window=(timeline_start, timeline_end),
    )
    render = render_status_report(project, defaults=defaults)
    activity = _populate_speech_activity(opts, state.tracks_out, render)
    comments = _comments_in_window(project, timeline_start, timeline_end, full=detail != "summary")
    edges = CutEdgeEvidence(track_ids, activity) if detail != "summary" else None
    edits = _edits_in_window(
        project, st, timeline_start, timeline_end, full=detail != "summary", edges=edges
    )
    render_status = _render_status_summary(render)

    hypotheses = _build_hypotheses(
        window=window,
        tracks_out=state.tracks_out,
        render_status=render_status,
        edits=edits,
        track_ids=track_ids,
    )
    if skew["any_skewed"]:
        hypotheses.append(_clip_skew_hypothesis(skew, window, options.skew_warn_sec))

    dsp, visuals, combined_waveform, echo_skipped = _run_dsp_and_visuals(
        opts,
        state,
        window=window,
        activity=activity,
        comments=comments,
        edits=edits,
        hypotheses=hypotheses,
    )
    return _assemble_audition_payload(
        opts,
        state,
        _WindowPayloadParts(
            window=window,
            skew=skew,
            render_status=render_status,
            comments=comments,
            edits=edits,
            hypotheses=hypotheses,
            speaker_roles=speaker_roles,
        ),
        _DspVisualOutputs(
            dsp=dsp,
            visuals=visuals,
            combined_waveform=combined_waveform,
            echo_skipped=echo_skipped,
            activity=activity,
        ),
    )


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

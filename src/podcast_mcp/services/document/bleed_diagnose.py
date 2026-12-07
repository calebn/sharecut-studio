"""Service orchestration for acoustic before-vs-after bleed verification reports (#5630)."""

from __future__ import annotations

import logging
import math
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, NotRequired

import numpy as np
from typing_extensions import TypedDict

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.align import load_mono_window
from podcast_mcp.engines.analysis_policy import AnalysisPolicy
from podcast_mcp.engines.bleed_diagnose import (
    DIAGNOSE_SAMPLE_RATE,
    BleedAttributionContext,
    BleedPairDiagnosis,
    BleedRegime,
    ResidualBleedWindow,
    diagnose_bleed_pair,
)
from podcast_mcp.engines.bleed_gate import bleed_gate_geometry
from podcast_mcp.engines.level_profile import LevelProfile, file_level_profile, track_profile
from podcast_mcp.engines.play_audit import stem_is_fresh
from podcast_mcp.engines.session_timeline import SessionTimeline, source_span_on_timeline
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.engines.ungated_audio import raw_timeline_window
from podcast_mcp.engines.window_render import render_window_segment
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.audio_clip import (
    DEFAULT_AUDIO_CLIP_SR,
    MAX_AUDIO_CLIP_SEC,
    MAX_BOOST_DB,
    MIN_BOOST_DB,
    AudioClipSummary,
    BoundedAudioClip,
    encode_bounded_audio_clip,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.process import CalledProcessError
from podcast_mcp.util.tracks import (
    dialogue_track_ids,
    existing_stem_path,
    track_audio_path,
    track_has_audio,
)

log = logging.getLogger(__name__)

SCHEMA_VERSION: Literal["bleed_diagnose.v1"] = "bleed_diagnose.v1"


class ResidualBleedWindowWire(TypedDict):
    """JSON-serializable flagged residual bleed window."""

    start: float
    end: float
    bleed_before_db: float
    bleed_after_db: float
    reduction_db: float
    residual_above_floor_db: float
    lag_ms: float | None
    ncc_before: float
    ncc_after: float
    causes: list[str]


class BleedPairDiagnosisWire(TypedDict):
    """JSON-serializable before-vs-after acoustic bleed diagnosis for one track pair."""

    victim_track_id: str
    peer_track_id: str
    window_start: float
    window_end: float
    peer_only_sec: float
    bleed_before_db: float | None
    bleed_after_db: float | None
    reduction_db: float | None
    room_floor_db: float | None
    residual_above_floor_db: float | None
    lag_ms: float | None
    ncc_before: float
    ncc_after: float
    regime: BleedRegime
    floor_step_max_db: float
    floor_variance_db: float
    dropout_fraction: float
    room_floor_continuity_score: float
    pumping_detected: bool
    dropout_detected: bool
    own_speech_rms_delta_db: float | None
    own_speech_onset_retention: float
    own_speech_preservation_score: float
    residual_windows: list[ResidualBleedWindowWire]
    causes: list[str]


class BleedDiagnoseWindowWire(TypedDict):
    """Timeline window evaluated by the diagnostic."""

    clock: Literal["timeline"]
    start: float
    end: float


class BleedDiagnoseSummaryWire(TypedDict):
    """Rollup summary across all diagnosed track pairs."""

    pair_count: int
    pairs_with_residual_bleed: int
    comb_filter_pairs: int
    echo_risk_pairs: int
    pumping_pairs: int
    dropout_pairs: int
    worst_residual_above_floor_db: float | None
    min_continuity_score: float
    min_preservation_score: float
    causes: list[str]


class BleedDiagnoseReport(TypedDict):
    """Top-level wire report returned by ``BleedDiagnoseService.diagnose``."""

    schema: Literal["bleed_diagnose.v1"]
    window: BleedDiagnoseWindowWire
    pairs: list[BleedPairDiagnosisWire]
    summary: BleedDiagnoseSummaryWire
    audio_clips: NotRequired[list[AudioClipSummary]]


@dataclass(frozen=True, slots=True)
class BleedDiagnoseBundle:
    """Typed report plus optional bounded raw-vs-processed A/B audio clips."""

    report: BleedDiagnoseReport
    clips: tuple[BoundedAudioClip, ...]


def _round_opt(value: float | None, digits: int = 2) -> float | None:
    return None if value is None else round(value, digits)


def _window_to_wire(win: ResidualBleedWindow) -> ResidualBleedWindowWire:
    return {
        "start": round(win.start, 3),
        "end": round(win.end, 3),
        "bleed_before_db": round(win.bleed_before_db, 2),
        "bleed_after_db": round(win.bleed_after_db, 2),
        "reduction_db": round(win.reduction_db, 2),
        "residual_above_floor_db": round(win.residual_above_floor_db, 2),
        "lag_ms": _round_opt(win.lag_ms, 2),
        "ncc_before": round(win.ncc_before, 4),
        "ncc_after": round(win.ncc_after, 4),
        "causes": list(win.causes),
    }


def _pair_to_wire(pair: BleedPairDiagnosis) -> BleedPairDiagnosisWire:
    return {
        "victim_track_id": pair.victim_track_id,
        "peer_track_id": pair.peer_track_id,
        "window_start": round(pair.window_start, 3),
        "window_end": round(pair.window_end, 3),
        "peer_only_sec": round(pair.peer_only_sec, 3),
        "bleed_before_db": _round_opt(pair.bleed_before_db, 2),
        "bleed_after_db": _round_opt(pair.bleed_after_db, 2),
        "reduction_db": _round_opt(pair.reduction_db, 2),
        "room_floor_db": _round_opt(pair.room_floor_db, 2),
        "residual_above_floor_db": _round_opt(pair.residual_above_floor_db, 2),
        "lag_ms": _round_opt(pair.lag_ms, 2),
        "ncc_before": round(pair.ncc_before, 4),
        "ncc_after": round(pair.ncc_after, 4),
        "regime": pair.regime,
        "floor_step_max_db": round(pair.floor_step_max_db, 2),
        "floor_variance_db": round(pair.floor_variance_db, 2),
        "dropout_fraction": round(pair.dropout_fraction, 4),
        "room_floor_continuity_score": round(pair.room_floor_continuity_score, 4),
        "pumping_detected": pair.pumping_detected,
        "dropout_detected": pair.dropout_detected,
        "own_speech_rms_delta_db": _round_opt(pair.own_speech_rms_delta_db, 2),
        "own_speech_onset_retention": round(pair.own_speech_onset_retention, 4),
        "own_speech_preservation_score": round(pair.own_speech_preservation_score, 4),
        "residual_windows": [_window_to_wire(w) for w in pair.residual_windows],
        "causes": list(pair.causes),
    }


def _summarize(pairs: list[BleedPairDiagnosis]) -> BleedDiagnoseSummaryWire:
    residuals = [w.residual_above_floor_db for p in pairs for w in p.residual_windows]
    all_causes = list(dict.fromkeys(c for p in pairs for c in p.causes))
    return {
        "pair_count": len(pairs),
        "pairs_with_residual_bleed": sum(1 for p in pairs if p.regime != "clean"),
        "comb_filter_pairs": sum(1 for p in pairs if p.regime == "comb_filter_risk"),
        "echo_risk_pairs": sum(1 for p in pairs if p.regime == "echo_risk"),
        "pumping_pairs": sum(1 for p in pairs if p.pumping_detected),
        "dropout_pairs": sum(1 for p in pairs if p.dropout_detected),
        "worst_residual_above_floor_db": round(max(residuals), 2) if residuals else None,
        "min_continuity_score": round(
            min((p.room_floor_continuity_score for p in pairs), default=1.0), 4
        ),
        "min_preservation_score": round(
            min((p.own_speech_preservation_score for p in pairs), default=1.0), 4
        ),
        "causes": all_causes,
    }


def _resolve_window_bounds(
    project: EpisodeProject,
    track_ids: list[str],
    start: float | None,
    end: float | None,
) -> tuple[float, float]:
    total = timeline_duration_sec(project)
    if total <= 0.0:
        st = SessionTimeline(project)
        extents = [st.timeline_extent(tid) for tid in track_ids]
        total = max((float(e[0]) for e in extents if e is not None), default=0.0)
    win_start = 0.0 if start is None else float(start)
    win_end = total if end is None else float(end)
    if not math.isfinite(win_start) or not math.isfinite(win_end):
        raise CodedValueError("start and end must be finite numbers", code="invalid_arguments")
    if win_start < 0.0:
        raise CodedValueError("start must be >= 0", code="invalid_arguments")
    if total > 0.0 and end is not None:
        win_end = min(win_end, total)
    if win_end <= win_start:
        raise CodedValueError(
            "end must be after start (and within episode duration)", code="invalid_arguments"
        )
    return win_start, win_end


def _load_processed_window(
    project: EpisodeProject,
    track_id: str,
    start: float,
    end: float,
    *,
    sample_rate: int,
    defaults: EffectiveConfig,
) -> np.ndarray:
    duration = end - start
    stem = existing_stem_path(project, track_id)
    if stem is not None and stem_is_fresh(project, track_id, defaults=defaults):
        return np.asarray(
            load_mono_window(stem, start_sec=start, duration_sec=duration, sample_rate=sample_rate),
            dtype=np.float32,
        )
    with tempfile.TemporaryDirectory(prefix="sharecut-bleed-diag-") as tmpdir:
        out_wav = Path(tmpdir) / f"{track_id}.wav"
        render_window_segment(project, track_id, start, end, out_wav, defaults)
        return np.asarray(
            load_mono_window(
                out_wav, start_sec=0.0, duration_sec=duration, sample_rate=sample_rate
            ),
            dtype=np.float32,
        )


def _track_level_profile(
    project: EpisodeProject, track_id: str, fallback_samples: np.ndarray, sample_rate: int
) -> LevelProfile:
    try:
        path = track_audio_path(project, track_id)
        if path.is_file():
            return file_level_profile(path)
    except (OSError, ValueError, CalledProcessError):
        log.debug("Falling back to window LevelProfile for track %s", track_id, exc_info=True)
    return track_profile(fallback_samples, sample_rate)


def _build_attribution_context(
    project: EpisodeProject,
    victim_id: str,
    peer_id: str,
    defaults: EffectiveConfig,
) -> BleedAttributionContext:
    victim = project.track_by_id(victim_id)
    policy = AnalysisPolicy.from_defaults(defaults)
    geometry = bleed_gate_geometry(project, victim_id)
    victim_transcripts = project.selected_source_transcripts(victim_id)
    peer_transcripts = project.selected_source_transcripts(peer_id)
    victim_has_transcript = any(bool(tr.words) for _, tr in victim_transcripts)
    peer_has_transcript = any(bool(tr.words) for _, tr in peer_transcripts)
    unsuppressed = tuple(
        (float(a), float(b))
        for mapped in geometry.words
        if not mapped.word.suppressed and not mapped.word.ignored
        for a, b in mapped.spans
    )
    off_speaker_spans: list[tuple[float, float]] = []
    restore_spans: list[tuple[float, float]] = []
    for clip in project.clips:
        if clip.track_id != victim_id:
            continue
        for region in clip.off_speaker_mute_regions:
            off_speaker_spans.extend(source_span_on_timeline(clip, region.start_s, region.end_s))
        if clip.bleed_restore is not None:
            for restore_region in clip.bleed_restore.regions:
                restore_spans.extend(
                    source_span_on_timeline(clip, restore_region.start_s, restore_region.end_s)
                )
    return BleedAttributionContext(
        transcript_gate_enabled=bool(victim.transcript_gate) if victim is not None else False,
        bleed_handling=policy.bleed_handling,
        bleed_attenuation_db=policy.bleed_attenuation_db,
        victim_has_transcript=victim_has_transcript,
        peer_has_transcript=peer_has_transcript,
        victim_unsuppressed_word_spans=unsuppressed,
        victim_untranscribed_spans=geometry.untranscribed_spans,
        off_speaker_mute_spans=tuple(off_speaker_spans),
        bleed_restore_spans=tuple(restore_spans),
    )


def _pick_ab_clip_target(
    pairs: list[BleedPairDiagnosis], window_start: float, window_end: float, max_clip_sec: float
) -> tuple[str, float, float, bool] | None:
    if not pairs:
        return None
    best_pair: BleedPairDiagnosis | None = None
    best_win: ResidualBleedWindow | None = None
    for pair in pairs:
        if pair.residual_windows:
            cand = pair.residual_windows[0]
            if best_win is None or (
                cand.residual_above_floor_db,
                cand.ncc_after,
            ) > (best_win.residual_above_floor_db, best_win.ncc_after):
                best_pair = pair
                best_win = cand
    if best_pair is not None and best_win is not None:
        tid, start, end = best_pair.victim_track_id, best_win.start, best_win.end
    else:
        tid, start, end = pairs[0].victim_track_id, window_start, window_end
    clamped = False
    if end - start > max_clip_sec:
        mid = 0.5 * (start + end)
        start = max(window_start, mid - 0.5 * max_clip_sec)
        end = min(window_end, start + max_clip_sec)
        if end - start > max_clip_sec:
            end = start + max_clip_sec
        clamped = True
    return tid, start, end, clamped


def _build_ab_clips(
    project: EpisodeProject,
    defaults: EffectiveConfig,
    diagnoses: list[BleedPairDiagnosis],
    *,
    window_start: float,
    window_end: float,
    boost_db: float,
    max_clip_sec: float,
) -> tuple[BoundedAudioClip, ...]:
    target = _pick_ab_clip_target(diagnoses, window_start, window_end, max_clip_sec)
    if target is None:
        return ()
    clip_vid, clip_start, clip_end, clamped = target
    raw_16k = np.asarray(
        raw_timeline_window(
            project, clip_vid, clip_start, clip_end, sample_rate=DEFAULT_AUDIO_CLIP_SR
        ),
        dtype=np.float32,
    )
    proc_16k = _load_processed_window(
        project,
        clip_vid,
        clip_start,
        clip_end,
        sample_rate=DEFAULT_AUDIO_CLIP_SR,
        defaults=defaults,
    )
    return (
        encode_bounded_audio_clip(
            raw_16k,
            clip_start,
            clip_end,
            source_label=f"raw:{clip_vid}",
            sample_rate=DEFAULT_AUDIO_CLIP_SR,
            boost_db=boost_db,
            clamped=clamped,
        ),
        encode_bounded_audio_clip(
            proc_16k,
            clip_start,
            clip_end,
            source_label=f"processed:{clip_vid}",
            sample_rate=DEFAULT_AUDIO_CLIP_SR,
            boost_db=boost_db,
            clamped=clamped,
        ),
    )


def _resolve_pair_ids(
    project: EpisodeProject,
    victim_track_id: str | None,
    peer_track_id: str | None,
) -> tuple[list[str], list[tuple[str, str]]]:
    dialogue_ids = [
        tid
        for tid in dialogue_track_ids(project)
        if (tr := project.track_by_id(tid)) is not None and track_has_audio(project, tr)
    ]
    for tid in (victim_track_id, peer_track_id):
        if tid is not None and project.track_by_id(tid) is None:
            raise CodedValueError(f"Unknown track_id: {tid}", code="track_not_found")
    if victim_track_id is not None and victim_track_id not in dialogue_ids:
        raise CodedValueError(
            f"Track {victim_track_id!r} has no dialogue audio", code="audio_unavailable"
        )
    if peer_track_id is not None and peer_track_id not in dialogue_ids:
        raise CodedValueError(
            f"Track {peer_track_id!r} has no dialogue audio", code="audio_unavailable"
        )
    victims = [victim_track_id] if victim_track_id is not None else list(dialogue_ids)
    peers = [peer_track_id] if peer_track_id is not None else list(dialogue_ids)
    return dialogue_ids, [(v, p) for v in victims for p in peers if v != p]


class BleedDiagnoseService:
    """Orchestrate acoustic before-vs-after bleed diagnostics over a workspace."""

    def __init__(self, ws: ProjectWorkspace) -> None:
        self._ws = ws

    def diagnose(
        self,
        *,
        start: float | None = None,
        end: float | None = None,
        victim_track_id: str | None = None,
        peer_track_id: str | None = None,
        include_audio: bool = False,
        boost_db: float = 0.0,
        max_clip_sec: float = MAX_AUDIO_CLIP_SEC,
    ) -> BleedDiagnoseBundle:
        """Diagnose directed dialogue track pairs across ``[start, end]``."""
        if (
            not math.isfinite(float(boost_db))
            or float(boost_db) < MIN_BOOST_DB
            or float(boost_db) > MAX_BOOST_DB
        ):
            raise CodedValueError(
                f"boost_db must be in [{MIN_BOOST_DB:.1f}, {MAX_BOOST_DB:.1f}]",
                code="invalid_arguments",
            )
        if (
            not math.isfinite(float(max_clip_sec))
            or float(max_clip_sec) <= 0.0
            or float(max_clip_sec) > MAX_AUDIO_CLIP_SEC + 1e-6
        ):
            raise CodedValueError(
                f"max_clip_sec must be in (0, {MAX_AUDIO_CLIP_SEC:.1f}]",
                code="invalid_arguments",
            )

        project = self._ws.project
        defaults = self._ws.effective_config()
        dialogue_ids, pair_ids = _resolve_pair_ids(project, victim_track_id, peer_track_id)
        involved = list(dict.fromkeys([tid for pair in pair_ids for tid in pair]))
        win_start, win_end = _resolve_window_bounds(project, involved or dialogue_ids, start, end)

        raw_audio: dict[str, np.ndarray] = {}
        proc_audio: dict[str, np.ndarray] = {}
        profiles: dict[str, LevelProfile] = {}
        for tid in involved:
            raw_audio[tid] = np.asarray(
                raw_timeline_window(
                    project, tid, win_start, win_end, sample_rate=DIAGNOSE_SAMPLE_RATE
                ),
                dtype=np.float32,
            )
            profiles[tid] = _track_level_profile(project, tid, raw_audio[tid], DIAGNOSE_SAMPLE_RATE)
        for vid in dict.fromkeys(v for v, _ in pair_ids):
            proc_audio[vid] = _load_processed_window(
                project,
                vid,
                win_start,
                win_end,
                sample_rate=DIAGNOSE_SAMPLE_RATE,
                defaults=defaults,
            )

        diagnoses = [
            diagnose_bleed_pair(
                raw_audio[vid],
                proc_audio[vid],
                raw_audio[pid],
                sample_rate=DIAGNOSE_SAMPLE_RATE,
                victim_track_id=vid,
                peer_track_id=pid,
                window_start=win_start,
                victim_profile=profiles[vid],
                peer_profile=profiles[pid],
                attribution=_build_attribution_context(project, vid, pid, defaults),
            )
            for vid, pid in pair_ids
        ]

        clips = (
            _build_ab_clips(
                project,
                defaults,
                diagnoses,
                window_start=win_start,
                window_end=win_end,
                boost_db=float(boost_db),
                max_clip_sec=float(max_clip_sec),
            )
            if include_audio
            else ()
        )
        report: BleedDiagnoseReport = {
            "schema": SCHEMA_VERSION,
            "window": {
                "clock": "timeline",
                "start": round(win_start, 3),
                "end": round(win_end, 3),
            },
            "pairs": [_pair_to_wire(p) for p in diagnoses],
            "summary": _summarize(diagnoses),
        }
        if include_audio:
            report["audio_clips"] = [c.summary() for c in clips]
        return BleedDiagnoseBundle(report=report, clips=clips)

"""Noise-gate overreach, boundary-fade recommendations, and cleanup analysis reports."""

from __future__ import annotations

import contextlib
import logging
import math
from collections.abc import Callable
from itertools import pairwise
from pathlib import Path
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.analysis_policy import AnalysisPolicy
from podcast_mcp.engines.audio_audit_audibility import _FLAGGED_STATUSES, _track_has_gate
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.lane_words import WordKey, lane_transcripts, transcript_word_key
from podcast_mcp.engines.pcm_cache import TrackRmsCache, TrackRmsCacheSet
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import EpisodeProject, TrackRole
from podcast_mcp.util.media_identity import same_recording
from podcast_mcp.util.progress import (
    ProgressReporter,
    raise_if_cancel_requested,
    resolve_progress_task,
)
from podcast_mcp.util.tracks import dialogue_track_ids, track_audio_path

_LOG = logging.getLogger(__name__)


def analyze_gate_overreach(
    project: EpisodeProject,
    track_id: str,
    *,
    policy: AnalysisPolicy | None = None,
    progress: ProgressReporter | None = None,
    caches: TrackRmsCacheSet | None = None,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """Detect likely noise-gate clipping on syllable onsets/offsets."""
    pol = policy or AnalysisPolicy.from_defaults(defaults=defaults)
    return _noise_gate_overreach(
        project, track_id, policy=pol, progress=progress, caches=caches, defaults=defaults
    )


def _open_gate_caches(
    project: EpisodeProject, track_id: str, caches: TrackRmsCacheSet | None
) -> tuple[TrackRmsCache | None, Path | None, TrackRmsCache | None]:
    from podcast_mcp.engines import audio_audit

    proc = audio_audit._processed_track_path(project, track_id)
    proc_cache = None
    if proc is not None:
        proc_cache = caches.get(track_id) if caches is not None else None
        if proc_cache is None:
            proc_cache = TrackRmsCache.from_timeline_stem(proc)

    raw_path: Path | None
    try:
        raw_path = track_audio_path(project, track_id)
    except Exception:
        _LOG.debug("Raw audio path unavailable for %s", track_id, exc_info=True)
        raw_path = None
    raw_cache: TrackRmsCache | None = None
    if raw_path is not None:
        with contextlib.suppress(Exception):
            raw_cache = TrackRmsCache.from_recording(raw_path)
    return proc_cache, raw_path, raw_cache


def _word_gate_issues(
    i: int,
    w: Any,
    raw_path: Path | None,
    raw_cache: TrackRmsCache | None,
    proc_cache: TrackRmsCache | None,
    tl_span: tuple[float, float] | None,
    onset_drop_db: float,
) -> list[dict[str, Any]]:
    from podcast_mcp.engines import audio_audit

    if raw_path is None:
        return []
    src_start, src_end = w.start, w.end
    body_start = src_start + (src_end - src_start) * 0.35
    body_end = src_start + (src_end - src_start) * 0.65
    onset_end = min(src_start + 0.03, body_start)
    body_db = audio_audit.measure_window_rms_db(raw_path, body_start, body_end, cache=raw_cache)
    onset_db = audio_audit.measure_window_rms_db(raw_path, src_start, onset_end, cache=raw_cache)
    if body_db is None or onset_db is None:
        return []

    found: list[dict[str, Any]] = []
    if body_db - onset_db >= onset_drop_db:
        found.append(
            {
                "word_index": i,
                "text": w.text,
                "start": w.start,
                "end": w.end,
                "kind": "clipped_onset",
                "body_rms_db": round(body_db, 2),
                "onset_rms_db": round(onset_db, 2),
                "drop_db": round(body_db - onset_db, 2),
            }
        )

    if proc_cache is not None and tl_span is not None:
        tl_start, tl_end = tl_span
        tl_onset = proc_cache.rms_db(tl_start, min(tl_start + 0.03, tl_end))
        tl_body = proc_cache.rms_db(
            tl_start + (tl_end - tl_start) * 0.35,
            tl_start + (tl_end - tl_start) * 0.65,
        )
        if tl_onset is not None and tl_body is not None and tl_body - tl_onset >= onset_drop_db + 3:
            found.append(
                {
                    "word_index": i,
                    "text": w.text,
                    "start": w.start,
                    "end": w.end,
                    "kind": "processed_onset_chop",
                    "body_rms_db": round(tl_body, 2),
                    "onset_rms_db": round(tl_onset, 2),
                }
            )
    return found


def _noise_gate_overreach(
    project: EpisodeProject,
    track_id: str,
    *,
    policy: AnalysisPolicy | None = None,
    progress: ProgressReporter | None = None,
    caches: TrackRmsCacheSet | None = None,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """Detect likely gate clipping on syllable onsets/offsets."""
    from podcast_mcp.engines import audio_audit

    pol = policy or AnalysisPolicy.from_defaults(defaults=defaults)
    if not _track_has_gate(project, track_id):
        return {
            "track_id": track_id,
            "gate_present": False,
            "risk": "none",
            "issues": [],
            "advice": "No noise gate on this track.",
        }

    tr = project.transcript_for_track(track_id)
    if not tr or not tr.words:
        return {
            "track_id": track_id,
            "gate_present": True,
            "risk": "unknown",
            "issues": [],
            "advice": "No transcript words to analyze gate behavior.",
        }

    issues: list[dict[str, Any]] = []
    st = SessionTimeline(project, frozen=True)
    proc_cache, raw_path, raw_cache = _open_gate_caches(project, track_id, caches)
    candidates = [
        (i, w) for i, w in enumerate(tr.words) if not w.suppressed and w.end - w.start >= 0.08
    ]

    with resolve_progress_task(
        "gate-overreach",
        f"Analyzing gate on {track_id}",
        total=len(candidates) or None,
        prefer_parent=False,
        progress=progress,
    ) as task:
        for n, (i, w) in enumerate(candidates, start=1):
            tl_span = audio_audit._word_timeline_span(st, track_id, w.start, w.end)
            issues.extend(
                _word_gate_issues(
                    i, w, raw_path, raw_cache, proc_cache, tl_span, pol.gate_onset_drop_db
                )
            )
            if n % 50 == 0 or n == len(candidates):
                task.advance_to(n, total=len(candidates))

    risk = "none"
    if len(issues) >= 5:
        risk = "high"
    elif issues:
        risk = "moderate"

    advice = "Gate settings look acceptable for analyzed words."
    if risk == "high":
        advice = (
            "Lower gate threshold, increase hold (80-120 ms) and release (200-400 ms); "
            "audition with play --source processed:<track>."
        )
    elif risk == "moderate":
        advice = "Review flagged words; consider slightly longer hold/release."

    return {
        "track_id": track_id,
        "gate_present": True,
        "risk": risk,
        "issue_count": len(issues),
        "issues": issues[:30],
        "advice": advice,
    }


def fade_ms_for_level_jump(jump_db: float, policy: AnalysisPolicy | None = None) -> int:
    """Scale boundary fade length with measured level jump (same idea as cut fades)."""
    pol = policy or AnalysisPolicy()
    base = int(pol.recommended_fade_ms)
    if jump_db < float(pol.boundary_jump_db):
        return base
    # ~2 ms per dB of jump, floored at recommended_fade_ms, capped for dialogue.
    return max(base, min(int(pol.harsh_fade_max_ms), int(jump_db * 2)))


def _join_audio_cache(
    project: EpisodeProject,
    tid: str,
    track: Any,
    audio_path: Path | None,
    use_timeline: bool,
    caches: TrackRmsCacheSet | None,
) -> TrackRmsCache | None:
    join_cache = caches.get(tid) if use_timeline and caches is not None else None
    if join_cache is None and (use_timeline or (track is not None and track.media is not None)):
        with contextlib.suppress(Exception):
            join_cache = (
                TrackRmsCache.from_timeline_stem(audio_path)
                if use_timeline and audio_path
                else TrackRmsCache.from_recording(track_audio_path(project, tid))
            )
    return join_cache


def _measure_join_levels(
    project: EpisodeProject,
    tid: str,
    track: Any,
    left: Any,
    right: Any,
    audio_path: Path | None,
    use_timeline: bool,
    join_cache: TrackRmsCache | None,
    to_source: Any,
) -> tuple[float | None, float | None]:
    from podcast_mcp.engines import audio_audit

    if use_timeline and audio_path:
        t_join = left.timeline_end
        pre = audio_audit.measure_window_rms_db(
            audio_path, max(0.0, t_join - 0.05), t_join, cache=join_cache
        )
        post = audio_audit.measure_window_rms_db(
            audio_path, t_join, min(t_join + 0.05, t_join + 0.1), cache=join_cache
        )
        return pre, post
    if not track:
        return None, None
    raw_pair: tuple[Path, float, Path, float] | None = None
    try:
        raw_pair = (*to_source(left.timeline_end, end=True), *to_source(right.timeline_start))
    except Exception:
        _LOG.debug(
            "Timeline-to-source mapping failed for %s at %.3f",
            tid,
            left.timeline_end,
            exc_info=True,
        )
    if not raw_pair:
        return None, None
    lp, ls, rp, rs = raw_pair
    raw = track_audio_path(project, tid) if track.media is not None else None
    c_l = join_cache if raw and same_recording(lp, raw) else None
    c_r = join_cache if raw and same_recording(rp, raw) else None
    return (
        audio_audit.measure_window_rms_db(lp, max(0.0, ls - 0.05), ls, cache=c_l),
        audio_audit.measure_window_rms_db(rp, rs, rs + 0.05, cache=c_r),
    )


def _evaluate_clip_join(
    project: EpisodeProject,
    tid: str,
    track: Any,
    left: Any,
    right: Any,
    pol: AnalysisPolicy,
    audio_path: Path | None,
    use_timeline: bool,
    join_cache: TrackRmsCache | None,
    to_source: Any,
) -> dict[str, Any] | None:
    needs_fade = left.fade_out_ms < pol.min_fade_ms or right.fade_in_ms < pol.min_fade_ms
    pre, post = _measure_join_levels(
        project, tid, track, left, right, audio_path, use_timeline, join_cache, to_source
    )
    jump = abs(post - pre) if pre is not None and post is not None else 0.0
    harsh = jump >= pol.boundary_jump_db
    if not needs_fade and not harsh:
        return None

    reason_parts = []
    if harsh:
        reason_parts.append(f"level jump ~{jump:.1f} dB at join")
    if needs_fade:
        reason_parts.append("missing boundary fades")
    fade_ms = fade_ms_for_level_jump(jump, pol) if harsh else int(pol.recommended_fade_ms)
    return {
        "track_id": tid,
        "clip_id": right.id,
        "left_clip_id": left.id,
        "timeline_time": left.timeline_end,
        "kind": "harsh_join",
        "level_jump_db": round(jump, 2) if harsh else None,
        "recommended_fade_in_ms": fade_ms,
        "recommended_fade_out_ms": fade_ms,
        "current_fade_in_ms": right.fade_in_ms,
        "current_fade_out_ms": left.fade_out_ms,
        "reason": "; ".join(reason_parts),
    }


def recommend_boundary_fades(
    project: EpisodeProject,
    *,
    policy: AnalysisPolicy | None = None,
    track_id: str | None = None,
    caches: TrackRmsCacheSet | None = None,
    defaults: EffectiveConfig,
) -> list[dict[str, Any]]:
    """Recommend clip fades where joins have large level jumps or no fades."""
    # Deferred: engines/clips_ops.py sits behind the edits package __init__, which
    # imports edits/cut_quality.py, which imports back from audio_audit -- a
    # module-level import here would make that a real circular import depending
    # on which module a process happens to touch first.
    from podcast_mcp.engines import audio_audit
    from podcast_mcp.engines.clips_ops import clips_abut, clips_for_track

    pol = policy or AnalysisPolicy.from_defaults(defaults=defaults)
    recs: list[dict[str, Any]] = []
    tracks = [track_id] if track_id else dialogue_track_ids(project)

    for tid in tracks:
        clips = clips_for_track(project, tid)
        if len(clips) < 2:
            continue
        audio_path = audio_audit._processed_track_path(project, tid)
        use_timeline = audio_path is not None
        track = project.track_by_id(tid)
        # One join-audio source per track -- decode once instead of spawning ffmpeg per join.
        join_cache = _join_audio_cache(project, tid, track, audio_path, use_timeline, caches)
        to_source = audio_audit.lane_to_source(project, tid)

        for left, right in pairwise(clips):
            if not clips_abut(left, right):
                gap = right.timeline_start - left.timeline_end
                recs.append(
                    {
                        "track_id": tid,
                        "clip_id": right.id,
                        "timeline_time": right.timeline_start,
                        "kind": "gap_between_clips",
                        "gap_sec": round(gap, 3),
                        "recommended_fade_in_ms": pol.recommended_fade_ms,
                        "recommended_fade_out_ms": pol.recommended_fade_ms,
                        "reason": "Timeline gap between clips; fade to silence or fill room tone.",
                    }
                )
                continue
            row = _evaluate_clip_join(
                project,
                tid,
                track,
                left,
                right,
                pol,
                audio_path,
                use_timeline,
                join_cache,
                to_source,
            )
            if row is not None:
                recs.append(row)

    return recs


def _analyze_dialogue_track(
    project: EpisodeProject,
    tid: str,
    pol: AnalysisPolicy,
    caches: TrackRmsCacheSet,
    flagged_by_track: dict[str, list[dict[str, Any]]],
    targets: dict[WordKey, dict[str, Any]],
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    from podcast_mcp.engines import audio_audit

    gate = audio_audit.analyze_gate_overreach(
        project, tid, policy=pol, progress=None, caches=caches, defaults=defaults
    )
    low_aud = audio_audit.list_low_audibility_words(
        project, track_id=tid, progress=None, caches=caches, defaults=defaults
    )
    flagged = flagged_by_track.get(tid, [])
    bleed = [f for f in flagged if f["audibility_status"] == "bleed"]
    lanes = lane_transcripts(project, tid)
    total_words = sum(len(lane.transcript.words) for lane in lanes)
    bleed_ratio = round(len(bleed) / total_words, 3) if total_words else None
    fades = audio_audit.recommend_boundary_fades(
        project, policy=pol, track_id=tid, caches=caches, defaults=defaults
    )
    chain = next((c for c in project.processing_chains if c.track_id == tid), None)
    effects = [e.effect for e in chain.effects] if chain else []

    proc_path = audio_audit._processed_track_path(project, tid)
    health: dict[str, Any] | None = None
    if proc_path is not None:
        stats: dict[str, Any] = dict(FFmpegEngine.astats(proc_path))
        stats["hum"] = audio_audit.detect_mains_hum(proc_path)
        voice = audio_audit.file_level_profile(proc_path).voice_db
        stats["voice_db"] = round(voice, 2) if math.isfinite(voice) else None
        health = stats

    track_row: dict[str, Any] = {
        "track_id": tid,
        "effects": effects,
        "health": health,
        "gate_analysis": gate,
        "low_audibility_count": len(low_aud),
        "low_audibility_sample": low_aud[:10],
        "flagged_count": len(flagged),
        "bleed_count": len(bleed),
        "bleed_ratio": bleed_ratio,
        "flagged_sample": flagged[:10],
        "fade_recommendations": fades,
    }
    if bleed_ratio is not None and bleed_ratio >= pol.bleed_ratio_warn_threshold:
        track_row["high_bleed_warning"] = (
            f"{bleed_ratio:.0%} of words are cross-track bleed - this looks like a "
            "multi-mic bleed session, not isolated crosstalk. Transcript suppression "
            "alone won't remove it from the audio; see podcast-mute-bleed to gate "
            "stems, and check mic gain staging/placement for future recordings."
        )
    if pol.transcript_mode == "suggest" and lanes:
        recs = [
            {"track_id": tid, "source_id": lane.transcript.source_id, "word_index": i}
            for lane in lanes
            for i, w in enumerate(lane.transcript.words)
            if not (w.ignored or w.audibility_locked or w.suppressed)
            and (target := targets.get(transcript_word_key(lane.transcript, i))) is not None
            and target["audibility_status"] in _FLAGGED_STATUSES
        ]
        if recs:
            track_row["suppression_recommendations"] = recs
    return track_row


def analyze_cleanup(
    project: EpisodeProject,
    *,
    track_id: str | None = None,
    policy: AnalysisPolicy | None = None,
    progress: ProgressReporter | None = None,
    cancel_check: Callable[[], bool] | None = None,
    defaults: EffectiveConfig,
) -> dict[str, Any]:
    """Full cleanup analysis report for one or all dialogue tracks.

    ``cancel_check`` is polled before each track; true raises ``CancelledProgress``.
    """
    from podcast_mcp.engines import audio_audit

    pol = policy or AnalysisPolicy.from_defaults(defaults=defaults)
    tracks = [track_id] if track_id else dialogue_track_ids(project)
    caches = audio_audit.build_track_rms_caches(project, defaults=defaults)
    per_track: list[dict[str, Any]] = []

    raise_if_cancel_requested(cancel_check, "Cleanup analysis cancelled")
    flagged_by_track: dict[str, list[dict[str, Any]]] = {}
    targets: dict[WordKey, dict[str, Any]] = {}
    if pol.transcript_mode != "off":
        # Whole project, not just `tracks`: a text-match loser's winner may sit on a
        # track outside this report's scope (#805, #806).
        audibility_map = audio_audit.compute_word_audibility_map(
            project, policy=pol, progress=None, caches=caches, defaults=defaults
        )
        for row in audibility_map:
            if row["audibility_status"] in _FLAGGED_STATUSES:
                flagged_by_track.setdefault(row["track_id"], []).append(row)

        from podcast_mcp.engines.transcript_reconcile import word_targets

        targets = word_targets(
            project, policy=pol, audibility_map=audibility_map, caches=caches, defaults=defaults
        )

    with resolve_progress_task(
        "analyze-cleanup",
        "Running cleanup analysis",
        total=len(tracks) or None,
        prefer_parent=True,
        progress=progress,
    ) as task:
        for tid in tracks:
            raise_if_cancel_requested(cancel_check, "Cleanup analysis cancelled")
            track = project.track_by_id(tid)
            if not track or track.role != TrackRole.DIALOGUE:
                task.advance(1, total=len(tracks), message=f"track {tid}")
                continue
            per_track.append(
                _analyze_dialogue_track(
                    project, tid, pol, caches, flagged_by_track, targets, defaults
                )
            )
            task.advance(1, total=len(tracks), message=f"track {tid}")

    from podcast_mcp.engines.reconciliation_state import reconciliation_status

    return {
        "tracks": per_track,
        "policy": {
            "bleed_dominance_db": pol.bleed_dominance_db,
            "bleed_ratio_warn_threshold": pol.bleed_ratio_warn_threshold,
            "ml_backend": pol.ml_backend,
            "transcript_mode": pol.transcript_mode,
            "reconcile_on_render": pol.reconcile_on_render,
        },
        "reconciliation": reconciliation_status(project, defaults=defaults),
        "summary": _summarize_report(per_track),
    }


def _summarize_report(per_track: list[dict[str, Any]]) -> str:
    if not per_track:
        return "No dialogue tracks to analyze."
    parts: list[str] = []
    for row in per_track:
        tid = row["track_id"]
        gate = row["gate_analysis"]
        if gate.get("risk") in ("moderate", "high"):
            parts.append(f"{tid}: gate risk {gate['risk']}")
        if row["low_audibility_count"]:
            parts.append(f"{tid}: {row['low_audibility_count']} low-audibility words")
        if row.get("flagged_count"):
            parts.append(f"{tid}: {row['flagged_count']} flagged words")
        if row.get("bleed_count"):
            parts.append(f"{tid}: {row['bleed_count']} bleed words")
        if row.get("high_bleed_warning"):
            parts.append(f"{tid}: HIGH BLEED ({row['bleed_ratio']:.0%} of words)")
        if row["fade_recommendations"]:
            parts.append(f"{tid}: {len(row['fade_recommendations'])} boundary fade suggestions")
    return "; ".join(parts) if parts else "No significant cleanup issues detected."

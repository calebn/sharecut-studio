"""Speaker window comparison, labeling, home-speaker gating, and bleed attribution helpers."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from podcast_mcp.engines.speaker_id_audio import (
    _WavWindowReader,
    attribution_word_update,
    resolve_source_audio,
)
from podcast_mcp.engines.speaker_id_backends import (
    SpeakerBackend,
    SpeakerProfile,
    WindowScore,
    _FirstBleedWindowIndex,
    profile_home_track,
)
from podcast_mcp.models import EpisodeProject, TrackRole, Transcript
from podcast_mcp.models.words_revision import set_word
from podcast_mcp.project.transcript_context import SpeakerIdConfig
from podcast_mcp.util.progress import ProgressReporter, resolve_progress_task
from podcast_mcp.util.timebase import TimelineSec


@dataclass(frozen=True)
class SpeakerOps:
    """Call-time collaborators resolved from ``engines/speaker_id.py``."""

    score_window: Callable[..., WindowScore | None]
    classify_role: Callable[[WindowScore | None, str, SpeakerIdConfig], tuple[str, str | None]]
    speech_regions: Callable[[EpisodeProject, str], list[tuple[float, float]]] | None = None
    enroll_track: Callable[..., SpeakerProfile | None] | None = None


def infer_expected_speaker_count(
    project: EpisodeProject,
    cfg: SpeakerIdConfig,
    *,
    load_profiles_fn: Callable[[EpisodeProject], dict[str, SpeakerProfile]],
) -> tuple[int | None, str]:
    if cfg.expected_speaker_count is not None and cfg.expected_speaker_count > 0:
        return cfg.expected_speaker_count, cfg.speaker_count_source or "user"
    dialogue = [t.id for t in project.tracks if t.role == TrackRole.DIALOGUE and t.media]
    if dialogue:
        return len(dialogue), "inferred"
    profiles = load_profiles_fn(project)
    if profiles:
        homes = {profile_home_track(p) for p in profiles.values()}
        return len(homes), "inferred"
    labels: set[str] = set()
    for t in project.tracks:
        if t.role != TrackRole.DIALOGUE:
            continue
        if t.speaker:
            labels.add(t.speaker.strip().lower())
        elif t.label:
            labels.add(t.label.strip().lower())
    if labels:
        return len(labels), "inferred"
    return None, "unknown"


def build_profile_entries(
    project: EpisodeProject,
    *,
    status_fn: Callable[[EpisodeProject, SpeakerProfile], str],
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    d = project.artifacts_dir() / "speaker_profiles"
    if not d.is_dir():
        return out
    for f in sorted(d.glob("*.json")):
        data = json.loads(f.read_text(encoding="utf-8"))
        prof = SpeakerProfile.from_dict(data)
        status = status_fn(project, prof)
        out.append(
            {
                "speaker_id": prof.speaker_id,
                "track_id": prof.track_id,
                "home_track_id": profile_home_track(prof),
                "enrollment_sec": prof.enrollment_sec,
                "stem_hash": prof.stem_hash,
                "stem_content": prof.stem_content,
                "valid": status == "ok",
                "status": status,
                "source_start": prof.source_start,
                "source_end": prof.source_end,
                "audio_source": prof.audio_source,
                "path": str(f),
            }
        )
    return out


def compare_window_tracks(
    project: EpisodeProject,
    targets: list[str],
    span: tuple[float, float],
    cfg: SpeakerIdConfig,
    backend: SpeakerBackend,
    profiles: dict[str, SpeakerProfile],
    *,
    ops: SpeakerOps,
    expected_info: tuple[int | None, str],
    source_id: str | None = None,
) -> dict[str, Any]:
    start_sec, end_sec = span
    expected, count_source = expected_info
    tracks_out: list[dict[str, Any]] = []
    owner_track_id: str | None = None
    best_own_margin = -1.0

    for tid in targets:
        ws = ops.score_window(
            project,
            tid,
            start_sec,
            end_sec,
            cfg,
            backend,
            profiles=profiles or None,
            source_id=source_id,
        )
        role, match_id = ops.classify_role(ws, tid, cfg)
        entry: dict[str, Any] = {
            "track_id": tid,
            "role": role,
            "match_identity": match_id,
            "margin": ws.margin if ws else 0.0,
            "scores": ws.scores if ws else {},
            "best_home_track": ws.best_track_id if ws else None,
        }
        if role == "own" and ws and ws.margin > best_own_margin:
            owner_track_id = tid
            best_own_margin = ws.margin
        elif role == "bleed" and match_id and ws:
            entry["match_home_track"] = ws.best_track_id
        tracks_out.append(entry)

    return {
        "start_sec": start_sec,
        "end_sec": end_sec,
        "expected_speaker_count": expected,
        "speaker_count_source": count_source,
        "owner_track_id": owner_track_id,
        "tracks": tracks_out,
        "profile_count": len(profiles),
    }


def apply_window_labels(
    tr: Transcript,
    track_id: str,
    span: tuple[float, float],
    ws: WindowScore,
    role: str,
    cfg: SpeakerIdConfig,
    *,
    dry_run: bool,
) -> int:
    start_sec, end_sec = span
    changed = 0
    for i, w in enumerate(tr.words):
        if w.end <= start_sec or w.start >= end_sec:
            continue
        if role == "own":
            if not dry_run:
                set_word(
                    tr,
                    i,
                    w.model_copy(
                        update={
                            "speaker_match_track": track_id,
                            "speaker_match_score": round(
                                ws.scores.get(ws.best_identity or track_id, 0), 4
                            ),
                        }
                    ),
                )
            changed += 1
        else:
            if not dry_run:
                set_word(
                    tr,
                    i,
                    w.model_copy(
                        update={
                            "speaker_match_track": ws.best_track_id,
                            "speaker_match_score": round(
                                ws.scores.get(ws.best_identity or "", 0), 4
                            ),
                            "suppressed": w.resolve_auto_suppression(
                                cfg.auto_suppress or w.suppressed
                            ),
                        }
                    ),
                )
            changed += 1
    return changed


def extend_speaker_gap_intervals(
    project: EpisodeProject,
    track_id: str,
    intervals: list[tuple[float, float]],
    cfg: SpeakerIdConfig,
    backend: SpeakerBackend,
    *,
    ops: SpeakerOps,
) -> list[tuple[float, float]]:
    from podcast_mcp.engines.session_timeline import SessionTimeline

    st = SessionTimeline(project)
    sorted_iv = sorted(intervals)
    out: list[tuple[float, float]] = [sorted_iv[0]]

    for start, end in sorted_iv[1:]:
        prev_start, prev_end = out[-1]
        gap = start - prev_end
        if gap <= 0:
            out[-1] = (prev_start, max(prev_end, end))
            continue
        if gap > cfg.max_speaker_gap_sec:
            out.append((start, end))
            continue

        gap_src_start = st.timeline_to_source(track_id, TimelineSec(prev_end))
        gap_src_end = st.timeline_to_source(track_id, TimelineSec(start))
        if gap_src_start is None or gap_src_end is None:
            out.append((start, end))
            continue
        gs, ge = float(gap_src_start), float(gap_src_end)
        if ge <= gs:
            out.append((start, end))
            continue

        ws = ops.score_window(project, track_id, gs, ge, cfg, backend)
        role, _ = ops.classify_role(ws, track_id, cfg)
        if role == "own":
            out[-1] = (prev_start, end)
        else:
            out.append((start, end))

    return out


def scan_track_home_bleed(
    project: EpisodeProject,
    tid: str,
    tr: Transcript,
    cfg: SpeakerIdConfig,
    backend: SpeakerBackend,
    profiles: dict[str, SpeakerProfile],
    *,
    ops: SpeakerOps,
) -> tuple[list[tuple[float, float, WindowScore]], set[str]]:
    assert ops.speech_regions is not None
    stem, _ = resolve_source_audio(project, tid, tr.source_id)
    snapshot = _WavWindowReader.open(stem) if stem is not None else None
    bleed_hits: list[tuple[float, float, WindowScore]] = []
    winning_identities: set[str] = set()
    try:
        for region_start, region_end in ops.speech_regions(project, tid):
            cursor = region_start
            while cursor < region_end:
                win_end = min(cursor + cfg.gate_window_sec, region_end)
                if win_end - cursor < cfg.min_window_sec * 0.5:
                    break
                ws = ops.score_window(
                    project,
                    tid,
                    cursor,
                    win_end,
                    cfg,
                    backend,
                    profiles=profiles,
                    snapshot=snapshot,
                    source_id=tr.source_id,
                )
                role, _ = ops.classify_role(ws, tid, cfg)
                if ws and role == "own" and ws.best_identity:
                    winning_identities.add(ws.best_identity)
                if ws and role == "bleed":
                    bleed_hits.append((cursor, win_end, ws))
                cursor += cfg.gate_hop_sec
    finally:
        if snapshot is not None:
            snapshot.close()
    return bleed_hits, winning_identities


def apply_home_speaker_bleed_hits(
    tr: Transcript,
    bleed_hits: list[tuple[float, float, WindowScore]],
    *,
    dry_run: bool,
) -> tuple[int, int]:
    track_would = 0
    track_done = 0
    bleed_index = _FirstBleedWindowIndex(bleed_hits)
    for i, w in enumerate(tr.words):
        ws = bleed_index.first(w.start, w.end)
        if ws is None:
            continue
        track_would += 1
        if not dry_run:
            new_suppressed = w.resolve_auto_suppression(True)
            set_word(
                tr,
                i,
                w.model_copy(
                    update={
                        "speaker_match_track": ws.best_track_id,
                        "speaker_match_score": round(ws.scores.get(ws.best_identity or "", 0), 4),
                        "suppressed": new_suppressed,
                    }
                ),
            )
            # A locked word's suppressed value doesn't move (#781): don't
            # count it as suppressed just because this pass touched it.
            if new_suppressed != w.suppressed:
                track_done += 1
    return track_would, track_done


def run_home_speaker_gate(
    project: EpisodeProject,
    targets: list[str],
    cfg: SpeakerIdConfig,
    backend: SpeakerBackend,
    profiles: dict[str, SpeakerProfile],
    *,
    ops: SpeakerOps,
    expected_info: tuple[int | None, str],
    dry_run: bool,
    progress: ProgressReporter | None,
) -> dict[str, Any]:
    expected, count_source = expected_info
    would_suppress = 0
    suppressed = 0
    tracks_out: list[dict[str, Any]] = []
    winning_identities: set[str] = set()

    with resolve_progress_task(
        "speaker-gate",
        "Home-speaker gate",
        total=max(len(targets), 1),
        prefer_parent=True,
        progress=progress,
    ) as task:
        for tid in targets:
            tr = project.transcript_for_track(tid)
            if not tr:
                task.advance(1, total=len(targets))
                continue
            bleed_hits, track_winners = scan_track_home_bleed(
                project, tid, tr, cfg, backend, profiles, ops=ops
            )
            winning_identities.update(track_winners)
            track_would, track_done = apply_home_speaker_bleed_hits(tr, bleed_hits, dry_run=dry_run)
            would_suppress += track_would
            suppressed += track_done
            tracks_out.append(
                {
                    "track_id": tid,
                    "bleed_windows": len(bleed_hits),
                    "words_would_suppress": track_would,
                    "words_suppressed": track_done,
                }
            )
            task.advance(1, total=len(targets))

    speaker_count_warning: str | None = None
    if expected is not None and len(winning_identities) > expected:
        speaker_count_warning = (
            f"distinct winning identities ({len(winning_identities)}) "
            f"exceed expected_speaker_count ({expected})"
        )

    return {
        "dry_run": dry_run,
        "backend": backend.name(),
        "expected_speaker_count": expected,
        "speaker_count_source": count_source,
        "words_would_suppress": would_suppress,
        "words_suppressed": suppressed,
        "tracks": tracks_out,
        "speaker_count_warning": speaker_count_warning,
    }


def run_bleed_attribution(
    project: EpisodeProject,
    cfg: SpeakerIdConfig,
    eng: SpeakerBackend,
    profiles: dict[str, SpeakerProfile],
    windows: list[tuple[str, int, float, float, str | None]],
    *,
    ops: SpeakerOps,
    expected_info: tuple[int | None, str],
    dry_run: bool,
    progress: ProgressReporter | None,
) -> dict[str, Any]:
    assert ops.enroll_track is not None
    expected, count_source = expected_info
    dialogue_ids = [
        t.id
        for t in project.tracks
        if t.role == TrackRole.DIALOGUE
        and (t.media or any(tr.track_id == t.id and tr.source_id for tr in project.transcripts))
    ]
    would_change = 0
    changed = 0
    scored: list[dict[str, Any]] = []

    with resolve_progress_task(
        "speaker-enroll",
        "Speaker enrollment",
        total=max(len(dialogue_ids), 1),
        prefer_parent=False,
        progress=progress,
    ) as task:
        for tid in dialogue_ids:
            has_profile = any(
                p.speaker_id == tid or profile_home_track(p) == tid for p in profiles.values()
            )
            if not has_profile:
                prof = ops.enroll_track(project, tid, cfg, eng, progress=None)
                if prof:
                    profiles[prof.speaker_id] = prof
            task.advance(1, total=len(dialogue_ids))

    with resolve_progress_task(
        "speaker-attribute",
        "Speaker attribution",
        total=max(len(windows), 1),
        prefer_parent=False,
        progress=progress,
    ) as task:
        for idx, (track_id, word_idx, start, end, source_id) in enumerate(windows):
            ws = ops.score_window(
                project,
                track_id,
                start,
                end,
                cfg,
                eng,
                profiles=profiles,
                source_id=source_id,
            )
            if ws is None:
                continue
            scored.append(ws.to_dict())
            role, _ = ops.classify_role(ws, track_id, cfg)
            tr = (
                project.transcript_by_key((track_id, source_id))
                if source_id is not None
                else project.transcript_for_track(track_id)
            )
            if not tr or word_idx >= len(tr.words):
                continue
            w = tr.words[word_idx]
            score_key = (
                (ws.best_identity or track_id) if role == "own" else (ws.best_identity or "")
            )
            update = attribution_word_update(
                w,
                track_id=track_id,
                best_track_id=ws.best_track_id,
                match_score=ws.scores.get(score_key, 0.0),
                role=role,
                auto_suppress=cfg.auto_suppress,
            )
            if update is None:
                continue
            would_change += 1
            if not dry_run:
                set_word(tr, word_idx, w.model_copy(update=update))
                changed += 1

            if (idx + 1) % 50 == 0:
                task.advance_to(idx + 1)

        if windows:
            task.advance_to(len(windows))
        else:
            task.advance(0)

    return {
        "ran": True,
        "skipped_reason": None,
        "backend": eng.name(),
        "profiles": list(profiles.keys()),
        "expected_speaker_count": expected,
        "speaker_count_source": count_source,
        "windows_scored": len(scored),
        "attributions_would_change": would_change,
        "attributions_changed": changed,
        "scores": scored[:50],
    }

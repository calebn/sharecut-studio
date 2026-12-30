"""The ``conversation_align.json`` artifact and the alignment fingerprint."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import Any

from podcast_mcp.edits.align_plan import AlignResult, ClipAlignPlan
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import Clip, EpisodeProject, TrackRole
from podcast_mcp.util.atomic_json import write_json_atomic
from podcast_mcp.util.hashing import short_digest
from podcast_mcp.util.tracks import SEGMENT_SOURCE_PREFIX


def align_artifact_path(project: EpisodeProject) -> Path:
    """``artifacts/alignment/conversation_align.json`` (writer, rollback and readers share it)."""
    return project.artifacts_dir() / "alignment" / "conversation_align.json"


_PLACEMENT_KEYS = ("source_id", "source_start", "source_end", "rel_drift_sec")


def recordings_only(project: EpisodeProject) -> EpisodeProject:
    """The episode without the takes a person accepted into it and the segments inserted from the
    library: their seconds say nothing about how the recordings lie to each other. Only for
    reading: clips are the project's own."""
    takes = project.editorial.accepted_take_sources()
    clips = [
        c
        for c in project.clips
        if c.source_id not in takes and not (c.source_id or "").startswith(SEGMENT_SOURCE_PREFIX)
    ]
    if len(clips) == len(project.clips):
        return project
    emptied = {c.track_id for c in project.clips} - {c.track_id for c in clips}
    tracks = [
        t.model_copy(update={"timeline_empty": True}) if t.id in emptied else t
        for t in project.tracks
    ]
    timeline = project.timeline.model_copy(update={"clips": clips, "tracks": tracks})
    return project.model_copy(update={"timeline": timeline})


def reference_clips(project: EpisodeProject, track_id: str) -> list[Clip]:
    """What plays of the reference's recordings, which the other tracks are placed by."""
    return clips_for_track(recordings_only(project), track_id)


def clip_drift_rows(project: EpisodeProject, reference_track_id: str) -> list[dict[str, Any]]:
    """Source range and relative drift vs the reference of each non-reference dialogue clip.

    Recorded on locked artifact rows and on an ``align done`` or waive (not a run's unattended
    waiver) so export QC can tell whether a clip still sits where it was placed. Drift accounts
    for its virtual pieces.
    """
    project = recordings_only(project)
    st = SessionTimeline(project)
    dialogue = {
        t.id for t in project.tracks if t.role == TrackRole.DIALOGUE and t.id != reference_track_id
    }
    return [
        {
            "track_id": c.track_id,
            "clip_id": c.id,
            "source_id": c.source_id,
            "source_start": c.source_start,
            "source_end": c.source_end,
            "rel_drift_sec": round(st.clip_relative_drift(c, reference_track_id), 4),
        }
        for c in project.clips
        if c.track_id in dialogue
    ]


def _timing_steps(plan: ClipAlignPlan) -> dict[str, Any]:
    if plan.timing is None or plan.skipped_reason:
        return {}
    return {
        "timing_steps": [
            {
                "at": step.at,
                "delta_sec": step.delta_sec,
                "quiet": step.quiet.model_dump() if step.quiet else None,
            }
            for step in plan.timing.steps
        ]
    }


def write_alignment_artifact(project: EpisodeProject, result: AlignResult) -> Path:
    path = align_artifact_path(project)
    path.parent.mkdir(parents=True, exist_ok=True)
    placed = (
        {
            (r["track_id"], r["clip_id"]): r
            for r in clip_drift_rows(project, result.reference_track_id)
        }
        if result.reference_track_id
        else {}
    )
    payload = {
        "reference_track_id": result.reference_track_id,
        "skipped_reason": result.skipped_reason,
        "large_move_sec": result.large_move_sec,
        "bleed_latency": result.latency.to_dict() if result.latency else None,
        "bleed_lag_segments": {
            track_id: {
                "step_cost": steps.step_cost,
                "segments": [asdict(segment) for segment in steps.segments],
            }
            for track_id, steps in result.lag_segments.items()
        },
        "plans": [
            {
                "track_id": p.track_id,
                "clip_id": p.clip_id,
                "offset_sec": p.offset_sec,
                "method": p.method,
                "detail": p.detail,
                "gap_offset_sec": p.gap_offset_sec,
                "bleed_offset_sec": p.bleed_offset_sec,
                "same_length_prior": p.same_length_prior,
                "candidate_offset_sec": p.candidate_offset_sec,
                "acoustic_confirmed": p.acoustic_confirmed,
                "skipped_reason": p.skipped_reason,
                "proposal": p.proposal,
                **_timing_steps(p),
                **({} if p.room_offset_sec is None else {"room_offset_sec": p.room_offset_sec}),
                **{k: (placed.get((p.track_id, p.clip_id)) or {}).get(k) for k in _PLACEMENT_KEYS},
            }
            for p in result.plans
        ],
    }
    write_json_atomic(path, payload)
    return path


def alignment_fingerprint(project: EpisodeProject, *, pin_names: bool = False) -> str:
    """Digest of where the clips are, and of what put them there.

    An offset set by hand counts without the name it is filed under, which a rename changes.
    ``pin_names`` gives the digest that older accepts stored.
    """
    parts: list[str] = []
    for clip in sorted(project.clips, key=lambda c: (c.track_id, c.id)):
        part = (
            f"{clip.track_id}:{clip.id}:{clip.source_start:.4f}:"
            f"{clip.source_end:.4f}:{clip.timeline_start:.4f}"
        )
        if clip.timing is not None:
            steps = ",".join(f"{s.at:.4f}/{s.delta_sec:.4f}" for s in clip.timing.steps)
            part += f":t{clip.timeline_end:.4f}:{steps}"
        parts.append(part)
    meta = project.meta.ingest_alignment or {}
    pins: set[str] = set()
    for key in sorted(meta.keys()):
        a = meta[key]
        part = f"{a.session_start_in_file_sec:.4f}:{a.content_align_sec:.4f}:{a.align_method}"
        if a.align_method == "manual" and not pin_names:
            pins.add(part)
        else:
            parts.append(f"{key}:{part}")
    parts += sorted(pins)
    return short_digest("|".join(parts))

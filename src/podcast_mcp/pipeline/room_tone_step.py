from __future__ import annotations

import logging
from typing import Any

from podcast_mcp.models import EpisodeProject, TrackRole
from podcast_mcp.util.progress import (
    CancelledProgress,
    raise_if_cancel_requested,
    resolve_progress_task,
)
from podcast_mcp.util.project_state import current_cancel_check

log = logging.getLogger(__name__)


def extract_room_tone_beds(project: EpisodeProject, defaults: dict[str, Any]) -> str | None:
    from podcast_mcp.edits.extracted_bed import bedless_reason, register_extracted_bed
    from podcast_mcp.edits.pipeline_restorers import archive_extracted_beds
    from podcast_mcp.engines.room_tone_extract import plan_extracted_bed
    from podcast_mcp.engines.room_tone_pick import SampleAbsent
    from podcast_mcp.pipeline.meta import step_noop_reason
    from podcast_mcp.util.project_state import live_project

    if reason := step_noop_reason("extract_room_tone_beds", defaults):
        return f"skipped ({reason})"
    tracks = [t for t in project.tracks if t.role == TrackRole.DIALOGUE and t.media]
    live = live_project(project)
    cut: list[str] = []
    extracted: list[tuple[str, bool]] = []
    kept: list[str] = []
    absent: list[str] = []
    with resolve_progress_task(
        "extract_room_tone_beds",
        "Extracting room tone",
        total=max(1, len(tracks)),
        prefer_parent=True,
    ) as prog:
        for done, track in enumerate(tracks, start=1):
            raise_if_cancel_requested(current_cancel_check())
            prog.set_phase("extract", f"Extracting room tone from {track.id}…")
            skip = None
            try:
                skip = bedless_reason(project, track.id)
                if skip is None:
                    plan = plan_extracted_bed(project, track.id)
                    if isinstance(plan, SampleAbsent):
                        absent.append(f"{track.id}: {plan.cause}")
                    elif (skip := bedless_reason(live, track.id)) is None:
                        had_bed = track.room_tone is not None
                        reply = register_extracted_bed(project, track.id, plan)
                        if reply["extracted"]:
                            cut.append(f"{track.id} {plan.duration_sec:.1f} s")
                            extracted.append((track.id, had_bed))
                        else:
                            absent.append(f"{track.id}: {reply['reason']}")
            except CancelledProgress:
                raise
            except Exception:
                log.warning("room tone extraction for %s failed", track.id, exc_info=True)
                absent.append(f"{track.id}: step_error")
            if skip is not None:
                kept.append(f"{track.id}: {skip}")
            prog.advance(1, message=f"Done {track.id} ({done}/{len(tracks)})")
    archive_extracted_beds(project, extracted)
    return (
        f"{len(cut)} beds extracted ({', '.join(cut) or 'none'}); "
        f"{len(kept)} kept ({', '.join(kept) or 'none'}); "
        f"{len(absent)} none ({', '.join(absent) or 'none'})"
    )

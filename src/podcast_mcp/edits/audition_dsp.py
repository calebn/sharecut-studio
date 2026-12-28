"""Stem speech activity and windowed diagnostics for an audition window."""

from __future__ import annotations

import contextlib
import logging
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.audition_hypotheses import _clock_window
from podcast_mcp.engines.stem_activity import detected_speech_islands
from podcast_mcp.engines.window_render import RenderedLaneWindow
from podcast_mcp.models import EpisodeProject

if TYPE_CHECKING:
    from podcast_mcp.engines.stem_activity import SpeechActivity

log = logging.getLogger("podcast_mcp.edits.audition_context")

MAX_DSP_WINDOW_SEC = 60.0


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

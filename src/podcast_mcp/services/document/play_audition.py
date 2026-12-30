"""Host-only fresh audition and Suggested evidence over a saved timeline snapshot."""

import math
import tempfile
import wave
from dataclasses import replace
from pathlib import Path
from typing import cast

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.audition_context import AuditionOptions, build_audition_context
from podcast_mcp.edits.audition_dsp import MAX_DSP_WINDOW_SEC
from podcast_mcp.edits.audition_join_echo import skip_echo_hypotheses
from podcast_mcp.edits.pending_preview import apply_for_suggested, resolve_pending_preview
from podcast_mcp.engines.play_audit import RenderDependencies
from podcast_mcp.engines.prosody import ProsodyParams
from podcast_mcp.engines.ranges import SPAN_EPS_S
from podcast_mcp.engines.room_tone_recorded_bed import room_tone_source_id
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.engines.window_render import RenderedLaneWindow, render_window_segment
from podcast_mcp.models import EditDecisionType, EpisodeProject, Track
from podcast_mcp.util.batch_scope import batch_scope, unscoped
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.process import CalledProcessError, SpawnUnavailableError, TimeoutExpired
from podcast_mcp.util.project_state import snapshot_project
from podcast_mcp.util.tracks import dialogue_track_ids, recording_audio_path, track_has_audio

from .play_compose_results import AuditionComparisonSide, AuditionContextReport


def _check_window(project: EpisodeProject, start: float, end: float) -> None:
    if not (math.isfinite(start) and math.isfinite(end) and 0 <= start < end):
        raise CodedValueError(
            "Choose a non-empty audition window on the timeline.", code="invalid_range"
        )
    if end - start > MAX_DSP_WINDOW_SEC + SPAN_EPS_S:
        raise CodedValueError(
            f"Choose a fresh audition window of at most {MAX_DSP_WINDOW_SEC:g} seconds.",
            code="audition_window_too_long",
        )
    if end > timeline_duration_sec(project) + SPAN_EPS_S:
        raise CodedValueError(
            "Choose a window within the timeline.", code="audition_window_outside_timeline"
        )


def _require_covered_edit(start: float, end: float, edit_start: float, edit_end: float) -> None:
    if edit_start < start - SPAN_EPS_S or edit_end > end + SPAN_EPS_S:
        raise CodedValueError(
            "Choose a window that contains the entire pending edit.",
            code="audition_window_excludes_pending_edit",
        )


def _capture_inputs(
    project: EpisodeProject, track: Track, defaults: EffectiveConfig
) -> RenderDependencies:
    paths = []
    if track.media is not None:
        paths.append(recording_audio_path(project, track.id, None, from_project=True))
    bed_id = room_tone_source_id(track.id)
    if project.source_by_id(bed_id) is not None:
        paths.append(recording_audio_path(project, track.id, bed_id, from_project=True))
    return RenderDependencies.capture(project, track.id, tuple(paths), defaults=defaults)


def _render_side(
    project: EpisodeProject,
    track_ids: list[str],
    start: float,
    end: float,
    skew_warn_sec: float,
    prosody_params: ProsodyParams | None,
    defaults: EffectiveConfig,
) -> AuditionContextReport:
    lanes: dict[str, RenderedLaneWindow] = {}
    with tempfile.TemporaryDirectory(prefix="sharecut-audition-") as scratch:
        for index, track_id in enumerate(track_ids):
            wav = Path(scratch) / f"{index}.wav"
            try:
                render_window_segment(project, track_id, start, end, wav, defaults)
                lanes[track_id] = RenderedLaneWindow.read(wav, start, end)
            except (
                CalledProcessError,
                CodedValueError,
                EOFError,
                OSError,
                SpawnUnavailableError,
                TimeoutExpired,
                wave.Error,
            ):
                # The host report marks this lane unavailable for both visual and numeric
                # evidence. It must not substitute stale stem or raw audio for a fresh render;
                # when stems are stale, the echo check falls back to rendered lanes that succeeded.
                continue
        return cast(
            AuditionContextReport,
            build_audition_context(
                project,
                start,
                end,
                detail="visual",
                options=AuditionOptions(
                    skew_warn_sec=skew_warn_sec,
                    prosody_params=prosody_params,
                    rendered_lanes=lanes,
                ),
                defaults=defaults,
            ),
        )


def fresh_audition(
    project: EpisodeProject,
    start: float,
    end: float,
    *,
    compare_edit_id: str | None,
    skew_warn_sec: float,
    prosody_params: ProsodyParams | None,
    defaults: EffectiveConfig,
) -> AuditionContextReport:
    current = snapshot_project(project)
    _check_window(current, start, end)
    dialogue_ids = set(dialogue_track_ids(current))
    inputs: dict[str, RenderDependencies] = {}
    with batch_scope():
        for track in current.tracks:
            if track.id not in dialogue_ids or not track_has_audio(current, track):
                continue
            try:
                inputs[track.id] = _capture_inputs(current, track, defaults)
            except (OSError, CodedValueError):
                # Unresolved lane media cannot provide fresh evidence.
                continue
        track_ids = list(inputs)
        suggested = None
        after_end = end
        if compare_edit_id is not None:
            preview = resolve_pending_preview(current, compare_edit_id)
            edit = next(edit for edit in current.edit_decisions if edit.id == compare_edit_id)
            if edit.applied or edit.type not in (EditDecisionType.REMOVE, EditDecisionType.MUTE):
                raise CodedValueError(
                    "Choose a pending remove or mute to compare.",
                    code="pending_preview_unavailable",
                )
            if preview.suggest_reason:
                raise CodedValueError(preview.suggest_reason, code="pending_preview_unavailable")
            _require_covered_edit(start, end, preview.timeline_start, preview.timeline_end)
            suggested = snapshot_project(current)
            after_end = apply_for_suggested(
                suggested, replace(preview, play_start=start, play_end=end), defaults=defaults
            )
            _check_window(suggested, start, after_end)
            applied = suggested.editorial.edit_log[len(current.editorial.edit_log)]
            if applied.timeline_start is not None and applied.timeline_end is not None:
                _require_covered_edit(start, end, applied.timeline_start, applied.timeline_end)

        report = _render_side(
            current, track_ids, start, end, skew_warn_sec, prosody_params, defaults
        )
        if suggested is not None and compare_edit_id is not None:
            # Comparison side discards hypotheses, so skip duplicate stem echo scans.
            with skip_echo_hypotheses():
                after = _render_side(
                    suggested, track_ids, start, after_end, skew_warn_sec, prosody_params, defaults
                )
            side: AuditionComparisonSide = {
                "window": after["window"],
                "tracks": after["tracks"],
                "word_timeline": after["word_timeline"],
                "visuals": after.get("visuals", []),
            }
            if "combined_waveform" in after:
                side["combined_waveform"] = after["combined_waveform"]
            if "join_continuity" in after:
                side["join_continuity"] = after["join_continuity"]
            report["comparison"] = {
                "edit_id": compare_edit_id,
                "current_window": report["window"],
                "suggested": side,
            }
    # Validate outside the request's memoized render reads. Both sides started with the
    # same project snapshot, so only material input replacement can invalidate the pair.
    with unscoped():
        for tid, dependency in inputs.items():
            try:
                dependency.validate(current, tid, defaults=defaults)
            except CodedValueError as exc:
                raise CodedValueError(
                    "Audio inputs changed during the audition. Run the report again.",
                    code="audition_inputs_changed",
                ) from exc
    return report

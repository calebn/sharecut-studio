"""The shared-clock audition waveform and its saved mute evidence."""

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal, NotRequired

from typing_extensions import TypedDict

from podcast_mcp.edits.bleed_restore_targets import region_fragments
from podcast_mcp.engines.audition_plot import WaveformPanel
from podcast_mcp.engines.debleed_pipeline import current_debleed_path
from podcast_mcp.engines.dragged_clips import is_primary_track_clip
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.session_timeline import SessionTimeline, clip_source_to_timeline_shift
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.timeline import SourceSpan
from podcast_mcp.util.intervals import merge_intervals
from podcast_mcp.util.process import CalledProcessError, TimeoutExpired

MAX_COMBINED_WAVEFORM_LANES = 4
_AudioEvidence = Literal["fresh_stem", "window_render", "source_audio", "unavailable"]
_AUDIO_LABELS: dict[_AudioEvidence, str] = {
    "fresh_stem": "Fresh stem",
    "window_render": "Fresh window render",
    "source_audio": "Raw source audio",
    "unavailable": "Full-window audio unavailable",
}


class BleedMutedSpan(TypedDict):
    start: float
    end: float


class CombinedWaveformLane(TypedDict):
    track_id: str
    label: str
    audio: _AudioEvidence
    bleed_muted: list[BleedMutedSpan] | None


class CombinedWaveform(TypedDict):
    waveform_png: str | None
    lanes: list[CombinedWaveformLane]
    omitted_track_ids: list[str]
    reason: NotRequired[Literal["no_proven_waveforms", "render_failed"]]


def _bleed_muted_spans(
    project: EpisodeProject, timeline: SessionTimeline, track_id: str, start: float, end: float
) -> list[BleedMutedSpan]:
    spans: list[tuple[float, float]] = []
    for piece in timeline.lane_clip_spans(track_id):
        if piece.timeline_start >= end or piece.timeline_end <= start:
            continue
        clip = piece.clip
        if not clip.auto_reduction:
            continue
        saved_restore_regions = clip.bleed_restore.regions if clip.bleed_restore is not None else ()
        shift = clip_source_to_timeline_shift(piece)
        track = project.track_by_id(clip.track_id)
        debleed_spans = (
            track.debleed.spans
            if track is not None
            and track.debleed is not None
            and is_primary_track_clip(project, clip.track_id, clip)
            and current_debleed_path(project, track) is not None
            else ()
        )
        for mute in debleed_spans:
            _, remaining = region_fragments(
                clip, SourceSpan(start_s=mute.start_s, end_s=mute.end_s), saved_restore_regions
            )
            for span in remaining:
                lo = max(start, piece.timeline_start, span.start_s + shift)
                hi = min(end, piece.timeline_end, span.end_s + shift)
                if hi > lo:
                    spans.append((lo, hi))
    return [{"start": lo, "end": hi} for lo, hi in merge_intervals(spans)]


def build_combined_waveform(
    project: EpisodeProject,
    timeline: SessionTimeline,
    visuals: Sequence[dict[str, Any]],
    staged_plot_dirs: Mapping[Path, Path],
    burn_marks: Callable[[Sequence[dict[str, Any]]], list[dict[str, Any]]],
    start: float,
    end: float,
) -> CombinedWaveform | None:
    if len(visuals) < 2:
        return None
    panels: list[WaveformPanel] = []
    lanes: list[CombinedWaveformLane] = []
    events: dict[tuple[str, float, str, str | None], dict[str, Any]] = {}
    destination: Path | None = None
    for visual in visuals[:MAX_COMBINED_WAVEFORM_LANES]:
        tid = visual["track_id"]
        track = project.track_by_id(tid)
        label = track.label if track else tid
        lane_name = f"{label} [{tid}]" if label != tid else tid
        evidence: _AudioEvidence = "unavailable"
        candidate: Path | None = None
        spans: list[BleedMutedSpan] | None = None
        if visual.get("_window_clock_proven") and visual.get("waveform_png"):
            final = Path(visual["waveform_png"])
            staged = staged_plot_dirs.get(final.parent)
            if staged is not None and (staged / final.name).is_file():
                destination = final.parent.parent
                candidate = staged / final.name
                evidence = "source_audio"
                if visual.get("_window_fresh_stem"):
                    evidence = "fresh_stem"
                if "window_render" in visual:
                    evidence = "window_render"
        if evidence in ("fresh_stem", "window_render"):
            spans = _bleed_muted_spans(project, timeline, tid, start, end)

        for event in visual.get("events") or ():
            kind = event["kind"]
            if kind == "word":
                if candidate is None:
                    continue
                event = {**event, "text": f"{lane_name} · {event['text']}"}
            if "window_render" in visual:
                x = round((event["t"] - start) / (end - start), 6)
                event = {**event, "x": max(0.0, min(1.0, x))}
            lane_key = tid if kind == "word" else None
            events[kind, event["x"], event.get("id") or event["text"], lane_key] = event
        lanes.append({"track_id": tid, "label": label, "audio": evidence, "bleed_muted": spans})
        bands = tuple(
            ((span["start"] - start) / (end - start), (span["end"] - start) / (end - start))
            for span in spans or ()
        )
        panels.append(WaveformPanel(candidate, f"{_AUDIO_LABELS[evidence]}  {lane_name}", bands))

    report: CombinedWaveform = {
        "waveform_png": None,
        "lanes": lanes,
        "omitted_track_ids": [row["track_id"] for row in visuals[MAX_COMBINED_WAVEFORM_LANES:]],
    }
    if destination is None:
        report["reason"] = "no_proven_waveforms"
        return report
    try:
        path = FFmpegEngine().render_combined_waveform(
            panels,
            burn_marks(list(events.values())),
            destination,
            window_start=start,
            window_end=end,
        )
    except (OSError, ValueError, CalledProcessError, TimeoutExpired):
        report["reason"] = "render_failed"
    else:
        report["waveform_png"] = str(path)
    return report

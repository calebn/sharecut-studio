"""How much of each recording an ingest listens to, and the alignment report (#6033)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from podcast_mcp.ingest.consolidate import AlignMode, alignment_report, report_reach_sec
from podcast_mcp.ingest.manifest import IngestManifest
from podcast_mcp.services.media.video_sound_file import wavs_to_hear
from podcast_mcp.util.atomic_json import write_json_atomic

#: Where the later window of the drift check starts, at the earliest.
_DRIFT_START_SEC = 240.0


def drift_window(analysis_start_sec: float, analysis_duration_sec: float) -> tuple[float, float]:
    """The start and the length of the later window that the drift is checked in."""
    end = analysis_start_sec + analysis_duration_sec
    return max(end, _DRIFT_START_SEC), min(analysis_duration_sec, 60.0)


def suggest_reach_sec(
    starts: Sequence[float], analysis_start_sec: float, analysis_duration_sec: float
) -> float:
    """How far into a file a suggestion can listen, where session 0 may be at any of *starts*."""
    # A second more than the last window, for readers that look a little past it.
    return max(starts) + sum(drift_window(analysis_start_sec, analysis_duration_sec)) + 1.0


def alignment_report_for_manifest(
    manifest: IngestManifest,
    audio_dir: Path,
    *,
    analysis_start_sec: float = 60.0,
    analysis_duration_sec: float = 90.0,
    align_mode: AlignMode = "auto",
    transcript_path: Path | None = None,
) -> list[dict[str, Any]]:
    """``alignment_report``, which listens to the sound of videos as the tracks get it."""
    reach = report_reach_sec(
        manifest,
        analysis_start_sec=analysis_start_sec,
        analysis_duration_sec=analysis_duration_sec,
        transcript_path=transcript_path,
    )
    firsts = [paths[0] for _name, paths in manifest.resolve_sources(audio_dir) if paths]
    with wavs_to_hear(firsts, reach) as videos:
        return alignment_report(
            manifest,
            audio_dir,
            analysis_start_sec=analysis_start_sec,
            analysis_duration_sec=analysis_duration_sec,
            align_mode=align_mode,
            transcript_path=transcript_path,
            videos=videos.wavs,
        )


def write_alignment_report(path: Path, rows: list[dict[str, Any]]) -> Path:
    return write_json_atomic(path, rows)

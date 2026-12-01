"""Part export: one time range of the premix, mastered on its own, with sidecars cut to match.

A Part never touches the episode's own files: not ``mastered.wav``, its QC or hash,
``export_render.json`` or the feed. It is re-mastered from the premix because the episode
master carries one gain for the whole episode, which would leave a quiet Part off target.
"""

from __future__ import annotations

import math
import tempfile
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig, join_micro_fade_ms
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.ffmpeg.runtime import ENCODE_CANCELLED
from podcast_mcp.engines.mastering import MasterQcLimits, MasterTarget, master_qc_issues
from podcast_mcp.export.audio import ExportFormatSpec, render_audio_formats
from podcast_mcp.export.chapters import render_chapters_json, window_chapters
from podcast_mcp.export.episode import resolve_episode_audio_plan
from podcast_mcp.export.names import part_export_stem, sanitize_export_stem
from podcast_mcp.export.transcript import (
    READABLE_TRANSCRIPT_FORMAT,
    TRANSCRIPT_FORMATS,
    render_transcript_formats,
    resolve_caption_limits,
)
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.atomic_json import write_text_atomic
from podcast_mcp.util.atomic_render import render_atomic_new_all
from podcast_mcp.util.coded_error import CodedFileExistsError, CodedValueError
from podcast_mcp.util.export_marker import with_export_marker
from podcast_mcp.util.progress import raise_if_cancel_requested

PARTS_WORKDIR = "parts"
PART_MIN_SEC = 1.0


@dataclass(frozen=True)
class PartExport:
    """The files one Part export wrote and how its audio measured."""

    number: int
    start_s: float
    end_s: float
    paths: list[Path]
    # Loudness of the Part's own master (the shape of ``master_qc.json``'s ``measured``).
    measured: dict[str, float | None] | None
    issues: list[str]
    target: MasterTarget

    def job_result(self) -> dict[str, Any]:
        """What a finished Part export job reports: its files (``file_ids`` are their listing ids) and master."""
        return {
            "paths": [str(path) for path in self.paths],
            "file_ids": [path.name for path in self.paths],
            "part": {
                "number": self.number,
                "start_s": self.start_s,
                "end_s": self.end_s,
                "master": {
                    "target_integrated_lufs": self.target.integrated_lufs,
                    "target_true_peak_db": self.target.true_peak_db,
                    "measured": self.measured,
                    "issues": self.issues,
                },
            },
        }


def validate_part_range(start_s: float, end_s: float, duration_s: float) -> None:
    """Raise ``export_range_invalid`` unless ``[start_s, end_s)`` is finite, at least a second
    long and inside the ``duration_s`` timeline."""
    if not (math.isfinite(start_s) and math.isfinite(end_s)):
        raise CodedValueError("The range must be finite numbers.", code="export_range_invalid")
    if start_s < 0 or end_s > duration_s:
        raise CodedValueError(
            f"The range must lie inside the timeline (0 to {duration_s:g} s).",
            code="export_range_invalid",
        )
    if end_s <= start_s:
        raise CodedValueError("The end must be after the start.", code="export_range_invalid")
    if end_s - start_s < PART_MIN_SEC:
        raise CodedValueError(
            f"A part must be at least {PART_MIN_SEC:g} s long.", code="export_range_invalid"
        )


@dataclass(frozen=True)
class PartMastering:
    """How a Part's own master measured and judged."""

    measured: dict[str, float | None] | None
    issues: list[str]
    target: MasterTarget


def check_part_target(target: object | None) -> None:
    """Raise ``export_range_target_conflict`` when a Part is asked for with a named target."""
    if target is not None:
        raise CodedValueError(
            "A part uses the canonical target; named loudness targets are whole-episode files.",
            code="export_range_target_conflict",
        )


def parse_part_range(start_s: float | None, end_s: float | None) -> tuple[float, float] | None:
    """The ``(start, end)`` of a Part request, ``None`` for none, and an error for half of one."""
    if start_s is None and end_s is None:
        return None
    if start_s is None or end_s is None:
        raise CodedValueError(
            "Give both a start and an end for a Part, or neither for the whole episode.",
            code="export_range_invalid",
        )
    return start_s, end_s


def part_audio_plan(export_cfg: dict[str, Any]) -> tuple[ExportFormatSpec, ...]:
    """The episode's audio plan with one spec per extension (an explicit one beats the default WAV).

    Two specs of one extension would publish to one name, and the second would fail.
    """
    by_ext: dict[str, ExportFormatSpec] = {}
    for spec in resolve_episode_audio_plan(export_cfg):
        by_ext[spec.ext] = spec
    return tuple(by_ext.values())


def part_sidecar_formats(project: EpisodeProject) -> tuple[str, ...]:
    """Transcript formats a Part writes: md and srt always, vtt and txt when the episode has them.

    The reading copy has no Part form.
    """
    stem = project.export_dir() / sanitize_export_stem(project.name)
    return tuple(
        fmt
        for fmt in TRANSCRIPT_FORMATS
        if fmt != READABLE_TRANSCRIPT_FORMAT
        and (fmt in ("md", "srt") or stem.with_name(f"{stem.name}.{fmt}").is_file())
    )


def master_part(
    eng: FFmpegEngine,
    premix: Path,
    out: Path,
    defaults: EffectiveConfig,
    start_s: float,
    end_s: float,
    workdir: Path,
) -> PartMastering:
    """Cut ``[start_s, end_s)`` from *premix* and master it to the export's target at *out*."""
    target = MasterTarget.from_defaults(defaults)
    cut = workdir / "cut.wav"
    eng.extract_segment(premix, cut, start_s, end_s)
    result = eng.master_loudness(
        cut,
        workdir / "master.wav",
        integrated_lufs=target.integrated_lufs,
        true_peak_db=target.true_peak_db,
        lra=target.lra,
    )
    # The Part starts and ends mid-signal. Fading after mastering leaves its length and level
    # alone and makes the first and last samples silent, whatever loudnorm did to the cut.
    eng.fade_edges(workdir / "master.wav", out, join_micro_fade_ms(defaults) / 1000)
    measured = eng.measure_loudness_full(out)
    limiter: dict[str, Any] | None = asdict(result.limiter) if result.limiter else None
    issues = (
        master_qc_issues(measured, target, MasterQcLimits.from_defaults(defaults), limiter)
        if measured
        else []
    )
    return PartMastering(measured, issues, target)


@with_export_marker
def export_part(
    project: EpisodeProject,
    eng: FFmpegEngine,
    premix: Path,
    defaults: EffectiveConfig,
    *,
    start_s: float,
    end_s: float,
    number: int,
    cancel_check: Callable[[], bool] | None = None,
) -> PartExport:
    """Write ``<Episode> - Part <number>`` audio and sidecars; never replace an existing file.

    Callers hold ``render_lock`` and have made *premix* current. On error or cancellation no
    file of this call is left, so *number* stays free.
    """
    export_cfg = defaults.get("export", {})
    stem = project.export_dir() / part_export_stem(project.name, number)
    specs = part_audio_plan(export_cfg)
    window = (start_s, end_s)
    sidecars: dict[Path, str] = {}
    if project.transcripts:
        rendered = render_transcript_formats(
            project,
            defaults,
            part_sidecar_formats(project),
            resolve_caption_limits(export_cfg),
            window=window,
        )
        for fmt, content in rendered.items():
            sidecars[stem.with_name(f"{stem.name}.{fmt}")] = content
    chapters = window_chapters(project.chapters, start_s, end_s)
    if chapters:
        sidecars[stem.with_name(f"{stem.name}.chapters.json")] = render_chapters_json(chapters)
    destinations = [stem.with_name(f"{stem.name}.{spec.ext}") for spec in specs] + list(sidecars)
    workroot = project.artifacts_dir() / PARTS_WORKDIR
    workroot.mkdir(parents=True, exist_ok=True)
    mastering: list[PartMastering] = []

    with tempfile.TemporaryDirectory(dir=workroot) as work:
        mastered = Path(work) / "mastered.wav"

        def render(temps: list[Path]) -> None:
            raise_if_cancel_requested(cancel_check, ENCODE_CANCELLED)
            mastering.append(
                master_part(eng, premix, mastered, defaults, start_s, end_s, Path(work))
            )
            raise_if_cancel_requested(cancel_check, ENCODE_CANCELLED)
            render_audio_formats(
                eng,
                mastered,
                list(zip(specs, temps[: len(specs)], strict=True)),
                metadata={"title": f"{project.name} - Part {number}", "album": project.name},
                max_workers=defaults.get("performance", {}).get("max_workers"),
                cancel_check=cancel_check,
            )
            for output, content in zip(temps[len(specs) :], sidecars.values(), strict=True):
                write_text_atomic(output, content)

        try:
            written = render_atomic_new_all(
                destinations,
                render,
                before_publish=lambda: raise_if_cancel_requested(cancel_check, ENCODE_CANCELLED),
            )
        except FileExistsError as exc:
            raise CodedFileExistsError(
                f"A file named {Path(exc.filename).name if exc.filename else 'one of the part files'} "
                "appeared while the part was exporting. Nothing was written; export again.",
                code="export_part_name_taken",
            ) from exc
    done = mastering[0]
    return PartExport(number, start_s, end_s, written, done.measured, done.issues, done.target)

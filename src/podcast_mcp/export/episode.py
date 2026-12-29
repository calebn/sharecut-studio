from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.ffmpeg.runtime import ENCODE_CANCELLED
from podcast_mcp.export.audio import (
    ExportFormatSpec,
    export_wav_enabled,
    render_audio_formats,
    resolve_export_formats,
)
from podcast_mcp.export.chapters import chapters_in_show, render_chapters_json
from podcast_mcp.export.held_audio import heard_from_mix, record_held_audio
from podcast_mcp.export.names import sanitize_export_stem
from podcast_mcp.export.render_record import (
    audio_export_input_digest,
    cached_file_sha256,
    can_reuse_audio,
    canonical_settings_record,
    read_export_render,
    write_export_render,
)
from podcast_mcp.export.transcript import (
    READABLE_TRANSCRIPT_FORMAT,
    TRANSCRIPT_FORMATS,
    render_transcript_formats,
    resolve_caption_limits,
)
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.atomic_json import write_text_atomic
from podcast_mcp.util.atomic_render import remove_partials, render_atomic_all
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.export_marker import with_export_marker
from podcast_mcp.util.progress import raise_if_cancel_requested


def resolve_episode_audio_plan(export_cfg: dict[str, Any]) -> tuple[ExportFormatSpec, ...]:
    specs = [ExportFormatSpec(ext="wav")] if export_wav_enabled(export_cfg) else []
    specs.extend(resolve_export_formats(export_cfg))
    return tuple(specs)


def _can_reuse_sidecar(dest: Path, content: str) -> bool:
    try:
        if dest.is_symlink() or not dest.is_file():
            return False
        return dest.read_bytes() == content.encode("utf-8")
    except OSError:
        return False


def _record_export_render(
    project: EpisodeProject,
    head: str,
    audio_dests: list[Path],
    recorded_inputs: Mapping[str, str],
    defaults: EffectiveConfig,
    specs: tuple[ExportFormatSpec, ...],
    source_wav: Path,
    *,
    export_id: str | None = None,
    finished_at: str | None = None,
    applied_settings: Mapping[str, Any] | None = None,
) -> None:
    record_id = export_id or uuid.uuid4().hex
    record_finished = finished_at or (
        datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    )
    record_settings = (
        applied_settings
        if applied_settings is not None
        else canonical_settings_record(defaults, specs)
    )
    with suppress(OSError, ValueError):
        write_export_render(
            project,
            head,
            audio_dests,
            audio_inputs=recorded_inputs,
            export_id=record_id,
            finished_at=record_finished,
            applied_settings=record_settings,
            mastered_sha256=cached_file_sha256(source_wav),
        )
    record_held_audio(project, audio_dests, heard_from_mix(project, defaults, source_wav))


def _sidecar_formats(project: EpisodeProject, stem: Path) -> tuple[str, ...]:
    """md and srt, and a vtt or txt already there; none without a transcript."""
    combined = project.combined_transcript
    if not project.transcripts and (combined is None or not combined.utterances):
        return ()
    return tuple(
        fmt
        for fmt in TRANSCRIPT_FORMATS
        if fmt != READABLE_TRANSCRIPT_FORMAT
        and (fmt in ("md", "srt") or stem.with_name(f"{stem.name}.{fmt}").is_file())
    )


def episode_destinations(
    project: EpisodeProject, export_cfg: dict[str, Any]
) -> tuple[list[Path], list[Path]]:
    """The files an episode export writes, and the one it would delete."""
    stem = project.export_dir() / sanitize_export_stem(project.name)
    extensions = [spec.ext for spec in resolve_episode_audio_plan(export_cfg)]
    extensions += _sidecar_formats(project, stem)
    chapters = chapters_in_show(project)
    if chapters:
        extensions.append("chapters.json")
    written = [stem.with_name(f"{stem.name}.{ext}") for ext in dict.fromkeys(extensions)]
    removed = [] if chapters else [stem.with_name(f"{stem.name}.chapters.json")]
    return written, removed


def _sidecar_contents(
    project: EpisodeProject, defaults: EffectiveConfig, export_cfg: dict[str, Any], stem: Path
) -> dict[Path, str]:
    sidecars: dict[Path, str] = {}
    if refreshed := _sidecar_formats(project, stem):
        rendered = render_transcript_formats(
            project, defaults, refreshed, resolve_caption_limits(export_cfg)
        )
        for fmt, content in rendered.items():
            sidecars[stem.with_name(f"{stem.name}.{fmt}")] = content
    chapters_path = stem.with_name(f"{stem.name}.chapters.json")
    if chapters := chapters_in_show(project):
        sidecars[chapters_path] = render_chapters_json(chapters)
    return sidecars


def refuse_when_all_is_cut(project: EpisodeProject) -> None:
    """An episode whose every lane was emptied would export as silence of its old length."""
    if any(clip.source_end > clip.source_start for clip in project.clips):
        return
    plays_whole = any(track.media and not track.timeline_empty for track in project.tracks)
    if not plays_whole and any(track.timeline_empty for track in project.tracks):
        raise CodedValueError(
            "Everything in this episode is cut, so there is nothing to export. "
            "Undo or restore a cut first.",
            code="nothing_to_export",
        )


@dataclass(frozen=True, slots=True)
class _DeliverablePlan:
    current_digests: list[str | None]
    dest_counts: Counter[Path]
    pending_specs: list[tuple[ExportFormatSpec, Path]]
    pending_sidecars: list[tuple[Path, str]]
    reused_dests: list[Path]


def _plan_deliverable_reuse(
    project: EpisodeProject,
    eng: FFmpegEngine,
    source_wav: Path,
    specs: tuple[ExportFormatSpec, ...],
    audio_dests: list[Path],
    sidecars: Mapping[Path, str],
    metadata: dict[str, str],
) -> _DeliverablePlan:
    """Partition deliverables into files to re-render vs unchanged outputs to keep."""
    previous = read_export_render(project)
    previous_files = previous["files"] if previous is not None else {}
    previous_inputs = previous.get("audio_inputs") if previous is not None else None
    previous_ctimes = previous.get("audio_ctimes") if previous is not None else None

    current_digests = [
        audio_export_input_digest(project, eng, source_wav, spec, metadata=metadata)
        for spec in specs
    ]
    dest_counts = Counter(audio_dests)

    pending_specs: list[tuple[ExportFormatSpec, Path]] = []
    reused_dests: list[Path] = []
    for spec, dest, digest in zip(specs, audio_dests, current_digests, strict=True):
        if dest_counts[dest] == 1 and can_reuse_audio(
            dest, digest, previous_files, previous_inputs, previous_ctimes
        ):
            reused_dests.append(dest)
        else:
            pending_specs.append((spec, dest))

    pending_sidecars: list[tuple[Path, str]] = []
    for dest, content in sidecars.items():
        if _can_reuse_sidecar(dest, content):
            reused_dests.append(dest)
        else:
            pending_sidecars.append((dest, content))

    return _DeliverablePlan(
        current_digests=current_digests,
        dest_counts=dest_counts,
        pending_specs=pending_specs,
        pending_sidecars=pending_sidecars,
        reused_dests=reused_dests,
    )


def _publish_pending_deliverables(
    eng: FFmpegEngine,
    source_wav: Path,
    defaults: EffectiveConfig,
    metadata: dict[str, str],
    plan: _DeliverablePlan,
    cancel_check: Callable[[], bool] | None,
) -> None:
    """Render dirty audio formats and sidecars atomically and prune reused partials."""
    pending_dests = [dest for _, dest in plan.pending_specs] + [
        dest for dest, _ in plan.pending_sidecars
    ]

    def render(temps: list[Path]) -> None:
        audio_count = len(plan.pending_specs)
        if audio_count:
            render_audio_formats(
                eng,
                source_wav,
                [
                    (spec, temp)
                    for (spec, _), temp in zip(plan.pending_specs, temps[:audio_count], strict=True)
                ],
                metadata=metadata,
                max_workers=defaults.get("performance", {}).get("max_workers"),
                cancel_check=cancel_check,
            )
        for output, (_, content) in zip(temps[audio_count:], plan.pending_sidecars, strict=True):
            write_text_atomic(output, content)

    if pending_dests:
        render_atomic_all(
            pending_dests,
            render,
            before_publish=lambda: raise_if_cancel_requested(cancel_check, ENCODE_CANCELLED),
            reap_partials=True,
        )
    else:
        raise_if_cancel_requested(cancel_check, ENCODE_CANCELLED)
    for dest in plan.reused_dests:
        remove_partials(dest)


@with_export_marker
def export_episode_deliverables(
    project: EpisodeProject,
    eng: FFmpegEngine,
    source_wav: Path,
    defaults: EffectiveConfig,
    *,
    cancel_check: Callable[[], bool] | None = None,
    persist_project: Callable[[], object] | None = None,
    capture_audio_plan: Callable[[tuple[ExportFormatSpec, ...]], None] | None = None,
    export_id: str | None = None,
    finished_at: str | None = None,
    applied_settings: Mapping[str, Any] | None = None,
) -> list[Path]:
    """Publish episode audio, edited transcripts and chapters after all files are prepared.

    Unchanged audio deliverables (matching ``audio_inputs`` digest and file stamp in
    ``artifacts/export_render.json``) and unchanged text sidecars are reused in place
    without rewriting or re-encoding.

    A project without chapters has its previous ``.chapters.json`` removed after the new
    set is published. A crash or a locked file in between leaves the previous list behind.

    The podcast feed file (``<stem>.feed.xml``) is refreshed last when the listing has no
    blocker; a failure there never fails the export (``feed.writer.write_after_export``).
    ``persist_project`` saves the project before the feed file is published, so the guid and
    number the feed carries are never lost.

    Once the files are published, ``artifacts/export_render.json`` records the edit head read at
    the start and the size, mtime, ctime and input digests of each audio file, so the listing
    can tell audio edited since the export and later exports can reuse unchanged formats; a
    failure to write it never fails the export.

    Callers hold render_lock. Preparation failure or cancellation before publication
    preserves previous outputs. Final replacements are not a cross-file transaction.
    """
    head = project.history.edit_head_id()
    export_cfg = defaults.get("export", {})
    stem = project.export_dir() / sanitize_export_stem(project.name)
    specs = resolve_episode_audio_plan(export_cfg)
    chapters_path = stem.with_name(f"{stem.name}.chapters.json")
    sidecars = _sidecar_contents(project, defaults, export_cfg, stem)

    audio_dests = [stem.with_name(f"{stem.name}.{spec.ext}") for spec in specs]
    destinations = audio_dests + list(sidecars)
    from podcast_mcp.feed.audio_tags import audio_tags  # The feed imports the export names.

    metadata = audio_tags(project)
    plan = _plan_deliverable_reuse(project, eng, source_wav, specs, audio_dests, sidecars, metadata)
    _publish_pending_deliverables(eng, source_wav, defaults, metadata, plan, cancel_check)

    if chapters_path not in sidecars:
        with suppress(OSError):
            chapters_path.unlink(missing_ok=True)
    recorded_inputs = {
        dest.name: digest
        for dest, digest in zip(audio_dests, plan.current_digests, strict=True)
        if digest is not None and plan.dest_counts[dest] == 1
    }
    _record_export_render(
        project,
        head,
        audio_dests,
        recorded_inputs,
        defaults,
        specs,
        source_wav,
        export_id=export_id,
        finished_at=finished_at,
        applied_settings=applied_settings,
    )
    # The feed file follows the audio it names. Imported here: the feed reads export names.
    from podcast_mcp.feed.writer import write_after_export

    write_after_export(project, persist=persist_project)
    if capture_audio_plan is not None:
        with suppress(Exception):
            capture_audio_plan(specs)
    return destinations

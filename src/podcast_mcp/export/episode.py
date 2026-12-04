from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from contextlib import suppress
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
from podcast_mcp.export.chapters import render_chapters_json
from podcast_mcp.export.names import sanitize_export_stem
from podcast_mcp.export.render_record import (
    audio_export_input_digest,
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
from podcast_mcp.util.atomic_render import remove_partials, render_atomic_all
from podcast_mcp.util.export_marker import with_export_marker
from podcast_mcp.util.fingerprint import file_stamp
from podcast_mcp.util.progress import raise_if_cancel_requested


def resolve_episode_audio_plan(export_cfg: dict[str, Any]) -> tuple[ExportFormatSpec, ...]:
    specs = [ExportFormatSpec(ext="wav")] if export_wav_enabled(export_cfg) else []
    specs.extend(resolve_export_formats(export_cfg))
    return tuple(specs)


def _can_reuse_audio(
    dest: Path,
    digest: str | None,
    previous_files: Mapping[str, Any],
    previous_inputs: Mapping[str, str] | None,
    previous_ctimes: Mapping[str, int] | None,
) -> bool:
    if digest is None or previous_inputs is None:
        return False
    if previous_inputs.get(dest.name) != digest:
        return False
    expected_stamp = previous_files.get(dest.name)
    if expected_stamp is None:
        return False
    try:
        if dest.is_symlink() or not dest.is_file():
            return False
        current_stamp = file_stamp(dest)
    except OSError:
        return False
    if list(current_stamp.content) != expected_stamp:
        return False
    if previous_ctimes is not None:
        expected_ctime = previous_ctimes.get(dest.name)
        if expected_ctime is not None and current_stamp.ctime_ns != expected_ctime:
            return False
    return True


def _can_reuse_sidecar(dest: Path, content: str) -> bool:
    try:
        if dest.is_symlink() or not dest.is_file():
            return False
        return dest.read_bytes() == content.encode("utf-8")
    except OSError:
        return False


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
    sidecars: dict[Path, str] = {}
    if project.transcripts or project.combined_transcript:
        refreshed = tuple(
            fmt
            for fmt in TRANSCRIPT_FORMATS
            if fmt != READABLE_TRANSCRIPT_FORMAT
            and (fmt in ("md", "srt") or stem.with_name(f"{stem.name}.{fmt}").is_file())
        )
        rendered = render_transcript_formats(
            project, defaults, refreshed, resolve_caption_limits(export_cfg)
        )
        for fmt, content in rendered.items():
            sidecars[stem.with_name(f"{stem.name}.{fmt}")] = content
    chapters_path = stem.with_name(f"{stem.name}.chapters.json")
    if project.chapters:
        sidecars[chapters_path] = render_chapters_json(project.chapters)

    audio_dests = [stem.with_name(f"{stem.name}.{spec.ext}") for spec in specs]
    destinations = audio_dests + list(sidecars)

    metadata = {"title": project.name, "album": project.name}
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
        if dest_counts[dest] == 1 and _can_reuse_audio(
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

    pending_dests = [dest for _, dest in pending_specs] + [dest for dest, _ in pending_sidecars]

    def render(temps: list[Path]) -> None:
        audio_count = len(pending_specs)
        if audio_count:
            render_audio_formats(
                eng,
                source_wav,
                [
                    (spec, temp)
                    for (spec, _), temp in zip(pending_specs, temps[:audio_count], strict=True)
                ],
                metadata=metadata,
                max_workers=defaults.get("performance", {}).get("max_workers"),
                cancel_check=cancel_check,
            )
        for output, (_, content) in zip(temps[audio_count:], pending_sidecars, strict=True):
            output.write_text(content, encoding="utf-8")

    if pending_dests:
        render_atomic_all(
            pending_dests,
            render,
            before_publish=lambda: raise_if_cancel_requested(cancel_check, ENCODE_CANCELLED),
            reap_partials=True,
        )
    else:
        raise_if_cancel_requested(cancel_check, ENCODE_CANCELLED)
    for dest in reused_dests:
        remove_partials(dest)

    if chapters_path not in sidecars:
        with suppress(OSError):
            chapters_path.unlink(missing_ok=True)
    recorded_inputs = {
        dest.name: digest
        for dest, digest in zip(audio_dests, current_digests, strict=True)
        if digest is not None and dest_counts[dest] == 1
    }
    with suppress(OSError, ValueError):
        write_export_render(project, head, audio_dests, audio_inputs=recorded_inputs)
    # The feed file follows the audio it names. Imported here: the feed reads export names.
    from podcast_mcp.feed.writer import write_after_export

    write_after_export(project, persist=persist_project)
    if capture_audio_plan is not None:
        with suppress(Exception):
            capture_audio_plan(specs)
    return destinations

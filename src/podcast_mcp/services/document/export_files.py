"""The files an export left in the project's export folder, as a closed set a client can fetch."""

from __future__ import annotations

import hashlib
import logging
import os
import re
import shutil
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from stat import S_ISDIR
from typing import IO, Any, Literal

from podcast_mcp.export.audio import AUDIO_EXPORT_MEDIA
from podcast_mcp.export.chapters import render_chapters_json
from podcast_mcp.export.daw_format import DawFormat
from podcast_mcp.export.names import (
    BOUNCES_DIRNAME,
    CAPTION_FILE_ASPECTS,
    PARTIAL_TEMP,
    episode_audio_file_names,
    is_plain_file_name,
    name_key,
    parse_part_file,
    parse_replace_journal,
    part_file_names,
    part_stem_number,
    sanitize_export_stem,
    stem_of,
)
from podcast_mcp.export.part_record import caption_file_names, read_export_parts
from podcast_mcp.export.render_record import read_export_render
from podcast_mcp.export.transcript import (
    TRANSCRIPT_FORMATS,
    TRANSCRIPT_MIME,
    format_clock,
)
from podcast_mcp.feed.inputs import feed_path
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.history import HISTORY_ENTRY_LIMIT, HISTORY_ROOT_ID, baseline_entry_id
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.feed import FeedService
from podcast_mcp.services.document.transcript import TranscriptService
from podcast_mcp.services.pipeline import (
    TARGET_INTEGRATED_LUFS,
    completed_variant_files,
    current_source_digest,
    export_config_snapshot,
)
from podcast_mcp.util.atomic_file import atomic_write
from podcast_mcp.util.atomic_json import load_json_object
from podcast_mcp.util.atomic_render import recover_replace_journals
from podcast_mcp.util.coded_error import (
    CodedFileNotFoundError,
    CodedPermissionError,
    CodedValueError,
)
from podcast_mcp.util.fingerprint import FileStamp, file_stamp
from podcast_mcp.util.pinned_media import open_pinned_media
from podcast_mcp.util.project_state import RenderBusyError, render_lock, render_lock_held
from podcast_mcp.util.zip_stream import ZipMember, stored_zip_length

log = logging.getLogger(__name__)

ExportedFileKind = Literal[
    "audio", "transcript", "chapters", "feed", "bounce", "part", "daw", "video"
]

CLIPS_DIRNAME = "clips"

_AUDIO_LABELS = {"wav": "Lossless master", "flac": "Lossless"}
_LISTENING_LABEL = "Listening file"
_TRANSCRIPT_LABELS = {
    "txt": "Plain text",
    "md": "Markdown",
    "readable.txt": "Reading copy",
    "srt": "Captions",
    "vtt": "Captions",
}
_JSON_CHAPTERS_MEDIA = "application/json"
_CHAPTERS_EXTENSION = "chapters.json"
_FEED_MEDIA = "application/rss+xml"
_VIDEO_MEDIA = "video/mp4"
#: What the video studio writes: the show, and the edit as a file for another video editor.
_VIDEO_EXPORT_MEDIA = {
    "mp4": _VIDEO_MEDIA,
    "otio": "application/json",
    "fcpxml": "application/xml",
}
_CAPTION_FILE_MEDIA = {**TRANSCRIPT_MIME, "ass": "text/plain"}


@dataclass(frozen=True)
class ExportedFile:
    """One listed file. ``id`` is its name relative to the export folder, for example ``clips/a.wav``."""

    id: str
    name: str
    kind: ExportedFileKind
    label: str
    bytes: int
    current: bool
    format: str | None = None


@dataclass(frozen=True)
class ServedFile:
    """A listed file with the host path to stream it from; never serialized."""

    id: str
    kind: ExportedFileKind
    path: Path
    media_type: str
    mtime_ns: int
    size: int
    format: str | None = None
    label: str | None = None
    source_digest: str | None = None

    @property
    def version(self) -> str:
        return f"{self.size}-{self.mtime_ns}"


ListedFiles = list[tuple[ExportedFile, ServedFile]]

ARCHIVE_KINDS: frozenset[ExportedFileKind] = frozenset({"audio", "transcript", "chapters", "feed"})


@dataclass(frozen=True)
class ArchivePlan:
    """The current files of a listing as one stored zip; only ``plan_archive`` builds one."""

    name: str
    members: tuple[ZipMember, ...]
    digest: str
    bytes: int


def plan_archive(listed: ListedFiles, *, stem: str) -> ArchivePlan | None:
    """Pack the current rows of ``ARCHIVE_KINDS`` in listing order; ``None`` when there are none.

    A row whose id is not a plain relative zip name, or repeats an earlier row's, is left out
    rather than renamed, so the plan's count and bytes are exactly what the archive holds.
    """
    members: list[ZipMember] = []
    packed: set[str] = set()
    for entry, served in listed:
        if entry.kind not in ARCHIVE_KINDS or not entry.current or served.id in packed:
            continue
        try:
            members.append(ZipMember(served.id, served.path, served.size, served.mtime_ns))
        except ValueError:
            continue
        packed.add(served.id)
    if not members:
        return None
    lines = "".join(f"{m.name}\0{m.size}-{m.mtime_ns}\n" for m in members)
    return ArchivePlan(
        f"{stem}-export.zip",
        tuple(members),
        hashlib.sha256(lines.encode()).hexdigest()[:32],
        stored_zip_length(members),
    )


def _same_text(path: Path, expected: str) -> bool:
    try:
        return path.read_text(encoding="utf-8") == expected
    except (OSError, ValueError):
        return False


def _directory_stamp(path: Path, *, follow_symlinks: bool) -> FileStamp | None:
    try:
        stamp = path.stat(follow_symlinks=follow_symlinks)
    except (FileNotFoundError, NotADirectoryError):
        return None
    return file_stamp(stamp) if S_ISDIR(stamp.st_mode) else None


class ExportCopyInExportDirError(CodedPermissionError):
    """Refusal when a Save a copy destination lands inside the episode's canonical export folder."""

    code = "export_copy_in_export_dir"


class ExportFilesService:
    """Lists and opens only files that an export writer produces, found by their own names.

    A client never supplies a path. ``open`` looks an id up in a fresh listing, so anything
    that is not a regular file inside the export folder (a traversal, a name no writer makes,
    a symlink) is not found.
    """

    def __init__(
        self, ws: ProjectWorkspace, *, host_files: bool = False, proven_audio: bool = False
    ) -> None:
        self.ws = ws
        self.host_files = host_files
        self.proven_audio = proven_audio

    def publication_stamp(self) -> tuple[FileStamp | None, ...]:
        """A cheap hint that an atomic export publication changed the folder entries."""
        root = self.ws.project.export_dir()
        stamps: list[FileStamp | None] = [
            _directory_stamp(root, follow_symlinks=True),
            _directory_stamp(root / CLIPS_DIRNAME, follow_symlinks=False),
            _directory_stamp(root / "variants", follow_symlinks=False),
        ]
        if root.is_dir() and not root.is_symlink():
            for entry in sorted(root.iterdir()):
                if entry.suffix[1:].lower() in AUDIO_EXPORT_MEDIA and not entry.is_symlink():
                    try:
                        stamps.append(file_stamp(entry))
                    except OSError:
                        stamps.append(None)
        return tuple(stamps)

    def _found(self) -> list[ServedFile]:
        project = self.ws.project
        export_root = project.export_dir()
        root = export_root.resolve()
        stem = sanitize_export_stem(project.name)

        def served(
            relative: str,
            kind: ExportedFileKind,
            media_type: str,
            format: str | None = None,
            label: str | None = None,
            source_digest: str | None = None,
        ) -> ServedFile | None:
            path = export_root / relative
            if path.is_symlink():
                return None
            try:
                resolved = path.resolve(strict=True)
            except OSError:
                return None
            if not resolved.is_file() or not resolved.is_relative_to(root):
                return None
            try:
                stamp = file_stamp(resolved)
            except OSError:
                return None
            if kind == "daw":
                saved_at = datetime.fromtimestamp(stamp.mtime_ns / 1_000_000_000, UTC)
                label = f"Exported {saved_at.isoformat(sep=' ', timespec='milliseconds')[:-6]} UTC"
            return ServedFile(
                relative,
                kind,
                resolved,
                media_type,
                stamp.mtime_ns,
                stamp.size,
                format,
                label,
                source_digest,
            )

        wanted: list[tuple[str, ExportedFileKind, str, str | None]] = [
            (f"{stem}.{ext}", "audio", media, None) for ext, media in AUDIO_EXPORT_MEDIA.items()
        ]

        labels: dict[str, str] = {}

        def children(dirname: str, kind: ExportedFileKind, media: Mapping[str, str]) -> None:
            folder = export_root / dirname
            if not folder.is_dir() or folder.is_symlink():
                return
            wanted.extend(
                (f"{dirname}/{p.name}".removeprefix("/"), kind, media[p.suffix[1:].lower()], None)
                for p in sorted(folder.iterdir())
                if p.suffix[1:].lower() in media
                and is_plain_file_name(p.name)
                and not p.name.startswith(".")
                and PARTIAL_TEMP.search(p.name) is None
            )

        children(CLIPS_DIRNAME, "audio", AUDIO_EXPORT_MEDIA)
        if self.host_files:
            children(BOUNCES_DIRNAME, "bounce", AUDIO_EXPORT_MEDIA)
            children("", "video", _VIDEO_EXPORT_MEDIA)
            children(CLIPS_DIRNAME, "video", {"mp4": _VIDEO_MEDIA})
            captions = caption_file_names(project)
            for (aspect, fmt), name in captions.items():
                wanted.append((name, "video", _CAPTION_FILE_MEDIA[fmt], None))
                shape = "" if aspect == CAPTION_FILE_ASPECTS[0] else f", {aspect}"
                labels[name] = f"Captions, {fmt.upper()}{shape}"
        wanted.extend(
            (f"{stem}.{fmt}", "transcript", TRANSCRIPT_MIME[fmt], fmt) for fmt in TRANSCRIPT_FORMATS
        )
        wanted.append((f"{stem}.chapters.json", "chapters", _JSON_CHAPTERS_MEDIA, None))
        wanted.append((feed_path(project).name, "feed", _FEED_MEDIA, None))
        found = [
            found
            for relative, kind, media_type, format in wanted
            if (found := served(relative, kind, media_type, format, labels.get(relative)))
            is not None
        ]
        if self.host_files and export_root.is_dir() and not export_root.is_symlink():
            found.extend(self._part_files(project, served, captions.values()))
            packages = []
            for directory in export_root.glob("daw-*"):
                if directory.is_symlink() or not re.fullmatch(r"daw-[0-9a-f]{12}", directory.name):
                    continue
                for format in DawFormat:
                    entry = served(
                        f"{directory.name}/{format.archive_name}", "daw", "application/zip"
                    )
                    if entry:
                        packages.append(entry)
            found.extend(sorted(packages, key=lambda row: (-row.mtime_ns, row.id)))
        for variant in completed_variant_files(project):
            label = (
                f"{variant.target.value.title()} ({TARGET_INTEGRATED_LUFS[variant.target]:g} LUFS) "
                f"· {variant.format.upper()}"
            )
            entry = served(
                variant.file_id,
                "audio",
                AUDIO_EXPORT_MEDIA[variant.format],
                variant.format,
                label,
                variant.source_digest,
            )
            if entry is not None and entry.path == variant.path:
                found.append(entry)
        return found

    @staticmethod
    def _part_files(
        project: EpisodeProject,
        served: Callable[..., ServedFile | None],
        captions: Iterable[str],
    ) -> list[ServedFile]:
        """The files of every Part export, numbered Parts first; host only, like bounces.

        A Part is a stem: a recorded name, or ``<Episode> - Part <N>`` found on disk. Its files are
        the plain regular files named ``<stem>.<ext>`` for each extension an export writes. The
        label carries the Part's range when the record has it. The episode's own files are never
        a Part's, so a renamed episode does not turn its files into one, and neither is a file
        of *captions*.
        """
        parts = read_export_parts(project)
        export_dir = project.export_dir()
        reserved = {name_key(name) for name in (*episode_audio_file_names(project.name), *captions)}
        stems: dict[str, str] = {key: part["name"] for key, part in parts.items()}
        for path in export_dir.iterdir():
            parsed = parse_part_file(project.name, path.name)
            if parsed is not None:
                stem = stem_of(path.name, parsed[1])
                stems.setdefault(name_key(stem), stem)
        rows: list[tuple[tuple[int, int, str], str, ServedFile]] = []
        for key, stem in stems.items():
            if "/" in stem or "\\" in stem or stem.startswith(".") or not is_plain_file_name(stem):
                continue
            recorded = parts.get(key)
            number = recorded["number"] if recorded is not None else None
            if number is None:
                number = part_stem_number(project.name, stem)
            label = f"Part {number}" if number is not None else stem
            if recorded is not None:
                start, end = format_clock(recorded["start_s"]), format_clock(recorded["end_s"])
                label += f" \u00b7 {start}\u2013{end}"
            order = (0, number, key) if number is not None else (1, 0, key)
            for file_name in part_file_names(stem):
                if name_key(file_name) in reserved:
                    continue
                extension = file_name[len(stem) + 1 :]
                media = AUDIO_EXPORT_MEDIA.get(extension)
                if extension == _CHAPTERS_EXTENSION:
                    media = _JSON_CHAPTERS_MEDIA
                elif extension in TRANSCRIPT_MIME:
                    media = TRANSCRIPT_MIME[extension]
                if media is None:
                    continue
                entry = served(file_name, "part", media, extension, label)
                if entry is not None:
                    rows.append((order, extension, entry))
        return [entry for _, _, entry in sorted(rows, key=lambda row: (row[0], row[1]))]

    def _recover_interrupted_parts(self) -> None:
        """Roll back or finish a Part overwrite a dead process left, when no render is running.

        ``render_lock`` is re-entrant per thread, so a swap in progress in this thread would pass
        the try-lock: ``render_lock_held`` rules it out first. A busy lock means a live swap.
        """
        project = self.ws.project
        export_dir = project.export_dir()
        if not export_dir.is_dir():
            return
        try:
            if not any(parse_replace_journal(path.name) for path in export_dir.iterdir()):
                return
            if render_lock_held(project):
                return
            with render_lock(project, timeout=0):
                recover_replace_journals(export_dir, project.name)
        except (RenderBusyError, RuntimeError):
            return
        except OSError:
            log.warning("could not recover an interrupted part export", exc_info=True)

    def open(self, file_id: str) -> ServedFile:
        """The listed file *file_id*; raises ``CodedFileNotFoundError`` (``export_file_gone``)."""
        for found in self._found():
            if found.id == file_id:
                return found
        raise CodedFileNotFoundError("That export file is not listed.", code="export_file_gone")

    def save_copy(self, found: ServedFile, destination: Path) -> None:
        """Publish a copy to *destination* without touching the canonical export folder."""
        if not destination.name:
            raise CodedValueError("Destination must name a file.", code="export_copy_failed")
        if destination.is_dir():
            raise IsADirectoryError(destination)
        if not destination.parent.is_dir():
            raise FileNotFoundError(destination.parent)
        export_dir = self.ws.project.export_dir().resolve()
        dest_resolved = destination.resolve()
        parent_resolved = destination.parent.resolve()
        if (
            dest_resolved == export_dir
            or dest_resolved.is_relative_to(export_dir)
            or parent_resolved == export_dir
            or parent_resolved.is_relative_to(export_dir)
        ):
            raise ExportCopyInExportDirError(
                "Choose a folder outside this episode's export folder."
            )

        def copy_to_temp(output: IO[bytes]) -> None:
            with open_pinned_media(found.path) as source:
                before = file_stamp(os.fstat(source.fileno()))
                if before.content != (found.size, found.mtime_ns):
                    raise CodedFileNotFoundError("The export changed.", code="export_copy_changed")
                shutil.copyfileobj(source, output)
                if file_stamp(os.fstat(source.fileno())) != before:
                    raise CodedFileNotFoundError("The export changed.", code="export_copy_changed")

        atomic_write(destination, copy_to_temp)

    def list(self) -> list[ExportedFile]:
        """Every listed file; see ``listed``."""
        return [entry for entry, _ in self.listed()]

    def listed(self) -> ListedFiles:
        """Every listed file with the file it was judged from, read in one pass.

        Audio, chapters and the feed are judged against the project here. Transcripts reuse
        ``TranscriptService.exported`` for ``current``. Chapters are current when the file equals
        a fresh render. The feed is current when the listing's own check says so. Canonical audio
        is current while the project's edit head equals the head recorded in
        ``artifacts/export_render.json`` when the file was exported, so an edit makes it stale
        and Undo makes it current again; with a valid record, a file the record does not name,
        or whose size or mtime differ, is not current. With no record, an unreadable one or an
        unknown version it is current. Named variants
        compare their admitted source digest with current source evidence. Saved clips are
        current when candidate metadata references their writer-relative path.
        """
        project = self.ws.project
        if self.host_files:
            self._recover_interrupted_parts()
        found = self._found()
        clip_references = {
            clip.exported_path for clip in project.social_clip_candidates if clip.exported_path
        }
        clip_directory = (project.export_dir() / CLIPS_DIRNAME).relative_to(
            project.workspace_path()
        )
        transcript_files = [entry for entry in found if entry.kind == "transcript"]
        has_variants = any(entry.source_digest is not None for entry in found)
        config = (
            export_config_snapshot(self.ws.effective_config)
            if transcript_files or has_variants
            else None
        )
        source_digest = current_source_digest(project, config) if has_variants else None
        transcript_current = (
            {
                transcript.name: transcript.current
                for transcript in TranscriptService(self.ws).exported(config)
            }
            if transcript_files
            else {}
        )
        chapters_text = render_chapters_json(project.chapters) if project.chapters else None
        feed_current: bool | None = None
        record: dict[str, Any] | None = None
        record_read = False
        parts: dict[str, dict[str, Any]] | None = None
        edit_head: str | None = None
        first_entry: str | None = None
        out: ListedFiles = []
        for found_entry in found:
            name = found_entry.path.name
            try:
                size = found_entry.path.stat().st_size
            except OSError:
                continue
            if found_entry.kind == "transcript":
                current = transcript_current.get(name, False)
            elif found_entry.kind == "chapters":
                current = chapters_text is not None and _same_text(found_entry.path, chapters_text)
            elif found_entry.kind == "feed":
                if feed_current is None:
                    feed_current = FeedService(self.ws).read().file != "stale"
                current = feed_current
            elif found_entry.source_digest is not None:
                current = source_digest == found_entry.source_digest
            elif found_entry.kind == "audio" and found_entry.id.startswith(f"{CLIPS_DIRNAME}/"):
                filename = found_entry.id[len(CLIPS_DIRNAME) + 1 :]
                current = str(clip_directory / filename) in clip_references
                if current and self.proven_audio:
                    current = _clip_from_current_edit(project, found_entry)
            elif found_entry.kind == "part":
                if parts is None:
                    parts = read_export_parts(project)
                if edit_head is None:
                    edit_head = project.history.edit_head_id()
                    first_entry = baseline_entry_id(
                        project.history.entries, entry_limit=HISTORY_ENTRY_LIMIT
                    )
                stem = stem_of(name, found_entry.format) if found_entry.format else name
                recorded = parts.get(name_key(stem))
                current = recorded is not None and _canonical_audio_current(
                    {"files": recorded["files"], "edit_head_id": recorded["edit_head_id"]},
                    found_entry,
                    edit_head,
                    first_entry,
                )
            elif found_entry.kind == "audio":
                if not record_read:
                    record = read_export_render(project)
                    record_read = True
                if record is None:
                    current = not self.proven_audio
                else:
                    if edit_head is None:
                        edit_head = project.history.edit_head_id()
                        entries = project.history.entries
                        first_entry = baseline_entry_id(entries, entry_limit=HISTORY_ENTRY_LIMIT)
                    current = _canonical_audio_current(record, found_entry, edit_head, first_entry)
            else:
                current = True
            entry = ExportedFile(
                id=found_entry.id,
                name=name,
                kind=found_entry.kind,
                label=self._label(found_entry),
                bytes=size,
                current=current,
                format=found_entry.format,
            )
            out.append((entry, found_entry))
        return out

    @staticmethod
    def _label(found: ServedFile) -> str:
        if found.label is not None:
            return found.label
        suffix = found.path.suffix[1:].lower()
        match found.kind:
            case "audio":
                return (
                    "Clip"
                    if found.id.startswith(f"{CLIPS_DIRNAME}/")
                    else _AUDIO_LABELS.get(suffix, _LISTENING_LABEL)
                )
            case "transcript":
                return _TRANSCRIPT_LABELS[found.format or suffix]
            case "chapters":
                return "Chapters"
            case "feed":
                return "Feed file"
            case "daw":
                return "Editable DAW session"
            case "bounce":
                return "Unmastered export"
            case "part":
                return "Part"
            case "video":
                if suffix != "mp4":
                    return "For another video editor"
                return "Video clip" if found.id.startswith(f"{CLIPS_DIRNAME}/") else "Video"


def _clip_from_current_edit(project: EpisodeProject, found: ServedFile) -> bool:
    try:
        sidecar = load_json_object(found.path.with_suffix(".json"))
    except (ValueError, RecursionError):
        return False
    head = None if sidecar is None else sidecar.get("edit_head_id")
    if not isinstance(head, str):
        return False
    record = {"files": {found.id: list(file_stamp(found.path).content)}, "edit_head_id": head}
    return _canonical_audio_current(
        record,
        found,
        project.history.edit_head_id(),
        baseline_entry_id(project.history.entries, entry_limit=HISTORY_ENTRY_LIMIT),
    )


def _canonical_audio_current(
    record: dict[str, Any], found: ServedFile, edit_head: str, first_entry: str | None
) -> bool:
    stamp = record["files"].get(found.id)
    if stamp is None:
        return False
    try:
        current_stamp = file_stamp(found.path).content
    except OSError:
        return False
    if list(current_stamp) != stamp:
        return False
    recorded = record["edit_head_id"]
    if recorded == HISTORY_ROOT_ID:
        return edit_head in (HISTORY_ROOT_ID, first_entry)
    return recorded == edit_head

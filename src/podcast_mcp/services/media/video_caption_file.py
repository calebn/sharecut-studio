"""Writes the show's captions to a file of their own in the export folder (#6037)."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

from podcast_mcp.engines.video_captions import CaptionFormat
from podcast_mcp.engines.video_reframe import AspectRatio
from podcast_mcp.export.names import refuse_existing
from podcast_mcp.export.part_record import caption_file_names
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._video_export_paths import _resolve_contained_path
from podcast_mcp.services.media.video_reframe import render_project_captions
from podcast_mcp.util.atomic_json import write_text_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.write_failure import is_disk_full


@dataclass(frozen=True)
class CaptionFileResult:
    """The file that was written, ``output_relpath`` from the project folder."""

    fmt: CaptionFormat
    aspect: AspectRatio
    output_relpath: str
    cue_count: int


def export_caption_file(
    ws: ProjectWorkspace,
    *,
    fmt: CaptionFormat = "srt",
    aspect: AspectRatio = "16:9",
    highlight_active_word: bool = False,
    replaceable: Collection[str] | None = None,
) -> CaptionFileResult:
    """Write the captions as ``export/<Episode> captions.<fmt>``, over the one made before.

    A shape other than 16:9 is in the name (``<Episode> captions 9x16.<fmt>``). Like the
    episode's transcripts, the file is derived: it is replaced whole. Without words nothing is
    written, and an earlier file stays then and when the write fails.
    ``replaceable`` names the files it may replace; ``None`` replaces any.
    """
    made = render_project_captions(
        ws, fmt=fmt, aspect=aspect, highlight_active_word=highlight_active_word
    )
    if made.cue_count == 0:
        raise CodedValueError(
            "There are no words to caption yet. Transcribe the episode first.",
            code="no_caption_words",
        )
    root = ws.path.parent
    name = caption_file_names(ws.project)[made.aspect, made.fmt]
    out = _resolve_contained_path(root, name, sub_rel=Path("export"), label="The caption file")
    if replaceable is not None:
        refuse_existing([out], replaceable)
    try:
        write_text_atomic(out, made.text)
    except OSError as exc:
        raise _write_failed(name, exc) from exc
    relpath = out.relative_to(root.expanduser().resolve()).as_posix()
    return CaptionFileResult(made.fmt, made.aspect, relpath, made.cue_count)


def _write_failed(name: str, exc: OSError) -> CodedValueError:
    if is_disk_full(exc):
        return CodedValueError(
            f"The disk is full, so {name} could not be written. Free some space, then try again.",
            code="disk_full",
        )
    return CodedValueError(
        f"Couldn't write {name}. Close it in other programs, or check the disk, then try again.",
        code="caption_file_write_failed",
    )

"""Every approved social clip as a video in one export, from one mix and one state of the edit."""

from __future__ import annotations

import math
import re
import shutil
import tempfile
import unicodedata
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import chain, count
from pathlib import Path

from podcast_mcp.engines.video_export_orchestrator import EncoderCandidate
from podcast_mcp.export.names import is_device_name
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.social import SocialClipCandidate
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._video_export_notes import black_clips_warning, encoder_change
from podcast_mcp.services.media._video_ffmpeg_run import disk_full_said_plainly
from podcast_mcp.services.media._video_master import held_master
from podcast_mcp.services.media._video_piece_cache import (
    PIECE_DIR_REL,
    crashed_export_bytes,
    drop_crashed_parts,
    piece_root,
)
from podcast_mcp.services.media._video_shown_camera import listed, not_fetched_text
from podcast_mcp.services.media.video_export import _require_video, _resolve_preset
from podcast_mcp.services.media.video_render import (
    SocialClipRenderOptions,
    SocialClipRenderResult,
    VideoRenderService,
    _DictResult,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.export_marker import video_pieces_marker
from podcast_mcp.util.progress import (
    CancelledProgress,
    raise_if_cancel_requested,
    resolve_progress_task,
)
from podcast_mcp.util.project_state import render_cancel_scope
from podcast_mcp.util.text import collapse_whitespace, count_noun, size_text

_UNTITLED = "Untitled clip"
_NAMED = 3
_NAME_MAX = 40
_STEM_MAX = 80
_NOT_WRITTEN = (
    "The file couldn't be written. If it is open in another app, close it, then export again."
)
_FOLDER_NOT_WRITTEN = (
    "ShareCut can't write to the folder for clips, export/clips. Check that it isn't read-only and "
    "that ShareCut may use it, then export again."
)


def _short(title: str) -> str:
    """The title, short enough for a line with others."""
    return title if len(title) <= _NAME_MAX else f"{title[: _NAME_MAX - 1]}…"


def _not_exported(titles: Sequence[str]) -> str:
    """``"Tea" and "Dog" weren't exported``"""
    names = [f'"{_short(title)}"' for title in titles]
    more = len(names) - _NAMED
    said = listed([*names[:_NAMED], f"{more} more"] if more > 0 else names)
    return f"{said} {'wasn' if len(names) == 1 else 'weren'}'t exported"


@dataclass(frozen=True)
class ApprovedClip:
    clip_id: str
    title: str
    start_sec: float
    end_sec: float
    #: The name of its file, without the ending. No two clips have the same one.
    stem: str

    @property
    def span(self) -> tuple[float, float]:
        return self.start_sec, self.end_sec


@dataclass(frozen=True)
class ExportedClip(_DictResult):
    clip_id: str
    title: str
    video_relpath: str
    bytes_written: int
    duration_sec: float


@dataclass(frozen=True)
class ClipNotExported(_DictResult):
    clip_id: str
    title: str
    reason: str


@dataclass(frozen=True)
class SocialClipsRenderResult(_DictResult):
    #: What happened, in the words that Studio, the command line and an assistant all show.
    summary: str
    asked: int
    clips: tuple[ExportedClip, ...]
    failed: tuple[ClipNotExported, ...]
    #: Someone stopped the export before the last clip.
    cancelled: bool
    #: One line for each reason that clips weren't exported, then what to know about the files.
    warnings: tuple[str, ...]

    @property
    def notice(self) -> str:
        """The summary with the clips that weren't exported, for one line away from the reasons."""
        if not self.failed:
            return self.summary
        missing = _not_exported([clip.title for clip in self.failed])
        return f"{self.summary} {missing}. The Export tab says why."


def _file_stem(name: str) -> str:
    """The file name of a clip called *name*, as the Export tab makes it (``clipFileStem``)."""
    plain = (c for c in unicodedata.normalize("NFKD", name) if unicodedata.category(c)[0] != "M")
    stem = re.sub(r"[^A-Za-z0-9_-]+", "-", "".join(plain)).lstrip("-_")
    stem = stem[:_STEM_MAX].rstrip("-")
    return f"{stem}_file" if is_device_name(stem) else stem


def _title(clip: SocialClipCandidate) -> str:
    title = clip.title_suggestion or ""
    printable = "".join(" " if unicodedata.category(c) == "Cc" else c for c in title)
    return collapse_whitespace(printable) or _UNTITLED


def _free_stem(clip_id: str, title: str, taken: Collection[str]) -> str:
    """The first of its possible file names that no earlier clip has."""
    numbered = (f"{number} {clip_id} {title}" for number in count(2))
    stems = map(_file_stem, chain((title, f"{clip_id} {title}"), numbered))
    # A Mac or Windows disk takes "Hook.mp4" and "hook.mp4" for one file.
    return next(stem for stem in stems if stem and stem.lower() not in taken)


def approved_clips(project: EpisodeProject) -> list[ApprovedClip]:
    """The approved clips in the order of the episode, each with the file name that the Export
    tab gives it, so that one exported again by itself replaces its file."""
    clips: list[ApprovedClip] = []
    taken: set[str] = set()
    saved = (clip for clip in project.social_clip_candidates if clip.approved)
    for clip in sorted(saved, key=lambda c: (c.start, c.id)):
        title = _title(clip)
        stem = _free_stem(clip.id, title, taken)
        taken.add(stem.lower())
        clips.append(ApprovedClip(clip.id, title, clip.start, clip.end, stem))
    return clips


def approved_clip_files(project: EpisodeProject) -> list[Path]:
    folder = project.export_dir() / "clips"
    return [folder / f"{clip.stem}.mp4" for clip in approved_clips(project)]


def _refuse_full_disk(ws: ProjectWorkspace, clips: Sequence[ApprovedClip], preset_id: str) -> None:
    preset = _resolve_preset(preset_id)
    rate = (preset.video_bitrate_kbps + preset.audio_bitrate_kbps) * 1000 / 8
    lengths = [clip.end_sec - clip.start_sec for clip in clips]
    # A clip's picture is written once more, before the sound goes in.
    needed = math.ceil((sum(lengths) + max(lengths)) * rate)
    folder = ws.path.parent
    free = shutil.disk_usage(folder).free + crashed_export_bytes(folder)
    if free < needed:
        raise CodedValueError(
            f"Not enough free disk space for {count_noun(len(clips), 'clip')}. "
            f"Free about {size_text(max(needed - free, 10**6))} more.",
            code="disk_full",
        )


def _clips_to_export(ws: ProjectWorkspace) -> list[ApprovedClip]:
    clips = approved_clips(_require_video(ws))
    if not clips:
        raise CodedValueError(
            "No clip is approved yet. Approve the clips to export first.",
            code="social_clip_not_found",
        )
    return clips


def check_approved_clips(ws: ProjectWorkspace, options: SocialClipRenderOptions) -> None:
    """Refuse an export that would make no clip at all, or has no room for them.

    It looks no further than the first clip that can be made. The export names the others.
    """
    clips = _clips_to_export(ws)
    _refuse_full_disk(ws, clips, str(options.preset_id))
    service = VideoRenderService()
    refused: list[tuple[ApprovedClip, CodedValueError]] = []
    for clip in clips:
        try:
            service.check_project_social_clip(ws, clip.stem, *clip.span, options)
        except CodedValueError as exc:
            refused.append((clip, exc))
        else:
            return
    raise _none_exported(refused)


def _refused_lines(refused: Sequence[tuple[ApprovedClip, CodedValueError]]) -> list[str]:
    """One line for each reason, with the clips it stopped."""
    lines: list[str] = []
    for reason in dict.fromkeys(str(exc) for _, exc in refused):
        titles = [clip.title for clip, exc in refused if str(exc) == reason]
        lines.append(f"{_not_exported(titles)}: {reason}")
    return lines


def _none_exported(refused: Sequence[tuple[ApprovedClip, CodedValueError]]) -> CodedValueError:
    first = refused[0][1]
    alike = all(str(exc) == str(first) for _, exc in refused)
    return CodedValueError(
        str(first) if alike else " ".join(_refused_lines(refused)), code=first.code
    )


def _summary(done: int, asked: int, *, cancelled: bool) -> str:
    clips = count_noun(asked, "clip")
    if cancelled:
        return f"Export cancelled. {done} of {clips} {'is' if done == 1 else 'are'} done."
    return f"Exported {clips}." if done == asked else f"Exported {done} of {clips}."


def _why_not_written(folder: Path) -> str:
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=folder):
            return _NOT_WRITTEN
    except OSError:
        return _FOLDER_NOT_WRITTEN


def render_approved_clips(
    ws: ProjectWorkspace,
    options: SocialClipRenderOptions,
    *,
    not_fetched: Mapping[str, str] | None = None,
    replaceable: Collection[str] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> SocialClipsRenderResult:
    """Render every approved clip, one after another, into ``export/clips/``.

    The clips and the show are those of the edit once its mix is made. A clip that can't be made
    doesn't stop the others, except on a full disk. A cancel keeps the finished files.
    ``not_fetched`` says why pictures are still in the bucket, by stored path. ``replaceable``
    names the files it may replace (``None``: any).
    """
    folder = ws.path.parent
    drop_crashed_parts(folder)
    with (
        disk_full_said_plainly(),
        render_cancel_scope(cancel_check),
        video_pieces_marker(folder),
        held_master(
            ws,
            options.master_audio_path,
            piece_root(folder) / PIECE_DIR_REL,
            required=options.require_master_audio,
            cancel_check=cancel_check,
        ) as master_audio,
    ):
        return _render_each(ws, options, master_audio, not_fetched or {}, replaceable, cancel_check)


def _render_each(
    ws: ProjectWorkspace,
    options: SocialClipRenderOptions,
    master_audio: Path | None,
    not_fetched: Mapping[str, str],
    replaceable: Collection[str] | None,
    cancel_check: Callable[[], bool] | None,
) -> SocialClipsRenderResult:
    clips = _clips_to_export(ws)
    service = VideoRenderService()
    done: list[tuple[ApprovedClip, SocialClipRenderResult, EncoderCandidate]] = []
    refused: list[tuple[ApprovedClip, CodedValueError]] = []
    in_bucket: list[ApprovedClip] = []
    cancelled = False
    with resolve_progress_task("video_clips_render", "Exporting clips", total=len(clips)) as task:
        for number, clip in enumerate(clips, 1):
            task.set_phase("clip", f"Clip {number} of {len(clips)}: {_short(clip.title)}")
            new_only = replaceable is not None and f"{clip.stem}.mp4" not in replaceable
            try:
                raise_if_cancel_requested(cancel_check, "Clip export cancelled")
                with disk_full_said_plainly():
                    made = service.render_clip_with_mix(
                        ws,
                        clip.stem,
                        clip.span,
                        replace(options, new_only=new_only),
                        master_audio,
                        cancel_check=cancel_check,
                    )
            except CancelledProgress:
                if not done:
                    raise
                cancelled = True
                break
            except CodedValueError as exc:
                if exc.code == "disk_full":
                    refused += [(left, exc) for left in clips[number - 1 :]]
                    break
                if exc.code == "source_released" and (
                    why := not_fetched_text(ws.project, [clip.span], not_fetched)
                ):
                    in_bucket.append(clip)
                    exc = CodedValueError(why, code=exc.code)
                refused.append((clip, exc))
            except OSError:
                why = _why_not_written(ws.project.export_dir() / "clips")
                refused.append((clip, CodedValueError(why, code="video_render_failed")))
            else:
                done.append((clip, *made))
            task.advance(1)
    if len(in_bucket) == len(clips):
        why = not_fetched_text(ws.project, [clip.span for clip in clips], not_fetched)
        raise CodedValueError(why, code="source_released")
    if not done:
        raise _none_exported(refused)
    warnings = _refused_lines(refused)
    if black := black_clips_warning(ws.project, [clip.span for clip, _, _ in done]):
        warnings.append(black)
    planned = done[0][2]
    changed = [made for _, made, _ in done if made.encoder_used != planned.encoder_name]
    if changed:
        said = encoder_change(planned, changed[0].encoder_used, count_noun(len(changed), "clip"))
        warnings += filter(None, [said])
    return SocialClipsRenderResult(
        summary=_summary(len(done), len(clips), cancelled=cancelled),
        asked=len(clips),
        clips=tuple(
            ExportedClip(
                clip.clip_id, clip.title, made.video_relpath, made.bytes_written, made.duration_sec
            )
            for clip, made, _ in done
        ),
        failed=tuple(ClipNotExported(clip.clip_id, clip.title, str(exc)) for clip, exc in refused),
        cancelled=cancelled,
        warnings=tuple(warnings),
    )

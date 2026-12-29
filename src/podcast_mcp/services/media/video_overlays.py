"""Video overlay edits and listing (VID-18, #6194, #6045).

The ``apply_*`` functions change one project in place; the document command handlers wrap them
in a single undo step. A project with no cameras is refused with ``project_has_no_video``.
Overlays move with cuts and inserts in ``edits/program_remap.py``.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import Any, get_args

from podcast_mcp.edits.overlay_sound_clips import all_clips
from podcast_mcp.edits.overlay_sound_file import OtherFile
from podcast_mcp.edits.part_times import check_starts_in_the_show
from podcast_mcp.engines import video_overlays as _vo
from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.video_image_probe import probe_image_file
from podcast_mcp.engines.video_probe_parser import (
    parse_video_probe_payload,
    video_stream_info_from_probe,
)
from podcast_mcp.engines.video_reframe import AspectRatio, parse_aspect_ratio
from podcast_mcp.models import EpisodeProject, SourceRecording, VideoStreamInfo
from podcast_mcp.models.video import Aspect, FrameBox, Overlay, OverlayKind
from podcast_mcp.project.history.program_times import overlay_times
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._lower_third_name import lower_third_name
from podcast_mcp.services.media.video_export import _resolve_contained_path
from podcast_mcp.services.media.video_overlay_sound import (
    TALK_LUFS,
    SoundToPlay,
    listened_again,
    ready_overlay_sound,
    sound_to_play,
)
from podcast_mcp.util.coded_error import CodedValueError

_CTRL_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_SLUG_RE = re.compile(r"[^A-Za-z0-9._-]+")
_SAME_LENGTH_SEC = 1e-6
_TEXT_FIELDS = ("name", "subtitle", "align")


class _DictResult:
    def to_dict(self: Any) -> Mapping[str, Any]:
        def p(v: Any) -> Any:
            if hasattr(v, "to_dict"):
                return v.to_dict()
            if isinstance(v, Mapping):
                return {str(k): p(x) for k, x in v.items()}
            if isinstance(v, tuple):
                return [p(x) for x in v]
            return v

        return {f.name: p(getattr(self, f.name)) for f in fields(self)}


@dataclass(frozen=True)
class OverlayEntryView(_DictResult):
    id: str
    kind: OverlayKind
    start_sec: float
    end_sec: float
    duration_sec: float
    ref: str
    z: int
    framing: Mapping[Aspect, Mapping[str, Any]] | None = None
    media_path: str | None = None
    name: str | None = None
    subtitle: str | None = None
    align: _vo.LowerThirdAlign = "left"
    source_start: float = 0.0
    #: Whether b-roll plays its file's own sound.
    sound: bool = False
    #: Whether someone moved that sound by hand, so it plays but doesn't follow the b-roll.
    sound_moved: bool = False


@dataclass(frozen=True)
class OverlayListResult(_DictResult):
    overlays: tuple[OverlayEntryView, ...]
    total_count: int
    counts_by_kind: Mapping[str, int]
    aspect: AspectRatio
    width: int
    height: int
    overlays_digest: str


@dataclass(frozen=True)
class OverlayEditOutcome:
    """What one overlay edit did; ``source_id`` names a media source the edit registered."""

    overlay_id: str
    changed: bool = True
    source_id: str | None = None
    #: What to tell about its sound: which sound track it is, or what is missing of it.
    note: str | None = None


def _err(msg: str, code: str = "invalid_arguments") -> CodedValueError:
    return CodedValueError(msg, code=code)


def _require_video(project: EpisodeProject) -> None:
    if not project.timeline.cameras:
        raise _err("This project has no video.", "project_has_no_video")


def _safe_id(value: object, name: str) -> str:
    if not isinstance(value, str) or _CTRL_RE.search(value) or not value.strip():
        raise _err(f"{name} must be a non-empty string without control characters.")
    return value.strip()


def _checked_aspect(aspect: object) -> AspectRatio:
    if not isinstance(aspect, str):
        raise _err("aspect must be a string.", "invalid_aspect_ratio")
    return parse_aspect_ratio(aspect)


def _probe_overlay_source_video(kind: OverlayKind, media_file: Path) -> VideoStreamInfo | None:
    if kind == "still":
        info = probe_image_file(media_file)
        if info is None or info.codec not in ("png", "jpeg", "webp"):
            return None
        return VideoStreamInfo(
            codec=info.codec,
            width=info.width,
            height=info.height,
            fps_num=1,
            fps_den=1,
            duration_sec=0.0,
        )
    if kind == "broll":
        try:
            payload = FFmpegEngine().probe_video_json(media_file)
            return video_stream_info_from_probe(parse_video_probe_payload(payload))
        except (CodedValueError, OSError, RuntimeError, ValueError):
            return None
    return None


def _resolve_media(
    project: EpisodeProject,
    ws_root: Path,
    kind: OverlayKind,
    ref: str,
    media_path: Path | str | None,
) -> SourceRecording | None:
    existing = project.source_by_id(ref)
    if media_path is not None:
        res = _resolve_contained_path(ws_root, media_path, label="media_path")
        if not res.is_file():
            raise _err("Overlay media file is absent on disk.", "missing_media")
        if existing is not None:
            if _resolve_contained_path(ws_root, existing.path, label=f"source {ref!r}") != res:
                raise _err(f"Source {ref!r} is already bound to a different media path.")
            return None
        rel = res.relative_to(ws_root.expanduser().resolve()).as_posix()
        video = _probe_overlay_source_video(kind, res)
        dur = (
            video.duration_sec
            if (kind == "broll" and video is not None and video.duration_sec > 0)
            else None
        )
        return SourceRecording(id=ref, path=rel, duration_sec=dur, video=video)
    if existing is None:
        raise _err(f"Overlay media source {ref!r} is absent from project sources.", "missing_media")
    if not _resolve_contained_path(ws_root, existing.path, label=f"source {ref!r}").is_file():
        raise _err(f"Overlay media file for source {ref!r} is absent on disk.", "missing_media")
    return None


def _set_text(row: Overlay, given: Mapping[str, Any], now: Overlay | None = None) -> None:
    """Give a lower third its name, line and side. An empty one goes back to its default."""
    if row.kind != "lower_third" and any(given.get(k) is not None for k in _TEXT_FIELDS):
        raise _err("Only a lower third has a name, a subtitle and a side.")

    def wanted(key: str) -> Any:
        value = given.get(key)
        return getattr(now, key, None) if value is None else value

    row.name, row.subtitle = wanted("name") or None, wanted("subtitle") or None
    row.align = wanted("align") or "left"


def _set_whole(row: Overlay, whole: bool | None) -> None:
    """Show all of the picture in every shape, or fill the frame. The crops stay either way."""
    if whole is None:
        return
    if row.kind == "lower_third":
        raise _err("A lower third has no picture to show all of.")
    held = row.framing or {}
    boxes = {
        aspect: (held.get(aspect) or FrameBox(aspect=aspect)).model_copy(update={"whole": whole})
        for aspect in get_args(Aspect)
    }
    row.framing = {k: box for k, box in boxes.items() if box != FrameBox(aspect=k)} or None


def _set_source_start(
    project: EpisodeProject, row: Overlay, seconds: float | None, added: SourceRecording | None
) -> None:
    if not seconds:
        return
    if row.kind != "broll":
        raise _err("Only b-roll starts at a moment of its clip.")
    source = added or project.source_by_id(row.ref)
    length = source.duration_sec if source is not None else None
    if length and seconds >= length:
        raise _err(f"The clip is only {length:.1f} s long, so it can't start at {seconds:.1f} s.")
    row.source_start = seconds


@dataclass(frozen=True)
class _SoundSet:
    #: The source with the sound, where the show does not have it yet.
    source: SourceRecording | None = None
    note: str | None = None


def _part(overlay: Overlay) -> tuple[float, float]:
    """What of its file b-roll plays, to a thousandth of a second."""
    return round(overlay.source_start, 3), round(overlay.end - overlay.start, 3)


def _set_sound(
    project: EpisodeProject,
    ws_root: Path,
    row: Overlay,
    wanted: bool | None,
    added: SourceRecording | None,
    talk_lufs: float,
    now: Overlay | None = None,
) -> _SoundSet:
    """Let b-roll play its file's own sound, or not; without *wanted* as it was *now*.

    ``edits/overlay_sound.py`` puts the sound on a track at the end of the edit.
    """
    if wanted and row.kind != "broll":
        raise _err("Only b-roll has a sound of its own.")
    held = now.sound if now is not None else None
    same_file = now is not None and now.ref == row.ref
    asked = wanted is True
    if wanted is None:
        wanted = held is not None  # another file brings its own sound
    if not wanted:
        return _SoundSet()
    if held is not None and now is not None and same_file:
        row.sound = held.model_copy(update={"moved_clips": ()}) if asked else held
        if not row.sound.moved and (held.moved or _part(row) != _part(now)):
            row.sound = listened_again(project, ws_root, now, row, row.sound, talk_lufs)
        return _SoundSet()
    moved = now if held is not None and held.moved and not asked else None
    video = added or project.source_by_id(row.ref)
    if video is None or added is None:
        _resolve_media(project, ws_root, row.kind, row.ref, None)
    assert video is not None
    try:
        made = sound_to_play(project, ws_root, row, video, talk_lufs)
    except CodedValueError as exc:
        if asked or exc.code != "invalid_audio":
            raise
        # Another file took the place of one with sound, and has none.
        gone = f"{Path(video.path).name} has no sound, so the one that was moved by hand is gone."
        return _SoundSet(note=gone if moved else str(exc))
    row.sound = made.sound
    if moved is None:
        return _SoundSet(made.source, made.note)
    told = _keep_moved_place(project, moved, row, made, Path(video.path).name)
    return _SoundSet(made.source, " ".join(filter(None, [made.note, told])))


def _keep_moved_place(
    project: EpisodeProject, was: Overlay, row: Overlay, made: SoundToPlay, name: str
) -> str:
    """Leave the sound of *row*'s new file where someone moved that of *was*, and tell so."""
    assert was.sound is not None
    moved = [c for c in all_clips(project, [was.sound.ref]) if c.id in was.sound.moved_clips]
    in_show = {clip.id for clip in project.clips}
    there = [clip for clip in moved if clip.id in in_show]
    source = made.source or project.source_by_id(made.sound.ref)
    file_sec = source.duration_sec if source is not None else None
    other = OtherFile.of(was, row, made.sound, file_sec, moved)
    placed = [clip for clip in map(other.in_file, there) if clip is not None]
    if not placed:
        return (
            f"The sound of {name} is too short to play where the old one was moved by hand, "
            "so it follows the video again."
        )
    row.sound = made.sound.model_copy(update={"moved_clips": was.sound.moved_clips})
    lengths = [sum(c.timeline_end - c.timeline_start for c in clips) for clips in (there, placed)]
    shorter = ", but ends earlier, because it is shorter" if lengths[1] < lengths[0] - 1e-3 else ""
    return f"The sound of {name} plays where the old one was moved by hand{shorter}."


def _sort_key(ov: Overlay) -> tuple[int, float, float, str]:
    return (ov.z, ov.start, ov.end, ov.id)


def _entry_view(project: EpisodeProject, ov: Overlay) -> OverlayEntryView:
    fr = (
        {
            k: {"aspect": b.aspect, "cx": b.cx, "cy": b.cy, "zoom": b.zoom, "whole": b.whole}
            for k, b in ov.framing.items()
        }
        if ov.framing
        else None
    )
    src = project.source_by_id(ov.ref) if ov.kind in ("broll", "still") else None
    head = (ov.id, ov.kind, ov.start, ov.end, ov.end - ov.start, ov.ref, ov.z)
    text = (ov.name, ov.subtitle, ov.align, ov.source_start)
    moved = ov.sound is not None and ov.sound.moved
    heard = (ov.sound is not None and not moved, moved)
    return OverlayEntryView(*head, fr, src.path if src else None, *text, *heard)


def _to_engine(
    project: EpisodeProject, overlays: Sequence[Overlay]
) -> tuple[_vo.VideoOverlay, ...]:
    out: list[_vo.VideoOverlay] = []
    for ov in sorted(overlays, key=_sort_key):
        if ov.kind == "lower_third":
            c: _vo.MediaOverlayContent | _vo.LowerThirdContent = _vo.LowerThirdContent(
                ov.ref, lower_third_name(project, ov), ov.subtitle or "", ov.align
            )
        else:
            c = _vo.MediaOverlayContent(ov.ref, ov.source_start)
        out.append(_vo.VideoOverlay(ov.id, ov.kind, ov.z, ov.start, ov.end, c))
    return tuple(out)


def list_project_overlays(
    ws: ProjectWorkspace,
    *,
    aspect: Aspect = "16:9",
    width: int = 1920,
    height: int = 1080,
) -> OverlayListResult:
    """List ``program.overlays`` deterministically with counts and digest."""
    _require_video(ws.project)
    asp = _checked_aspect(aspect)
    ordered = sorted(ws.project.timeline.program.overlays, key=_sort_key)
    dig = _vo.overlays_digest(_to_engine(ws.project, ordered), asp, width, height)
    views = tuple(_entry_view(ws.project, ov) for ov in ordered)
    counts = {k: sum(1 for o in ordered if o.kind == k) for k in ("broll", "still", "lower_third")}
    return OverlayListResult(views, len(views), counts, asp, width, height, dig)


def _unique_id(base: str, used: frozenset[str]) -> str:
    n, cand = 2, base
    while cand in used:
        cand, n = f"{base}-{n}", n + 1
    return cand


def _find_overlay(project: EpisodeProject, overlay_id: str) -> Overlay:
    _require_video(project)
    for overlay in project.timeline.program.overlays:
        if overlay.id == overlay_id:
            return overlay
    raise _err("That overlay isn't in the show any more.", "overlay_not_found")


def _store(
    project: EpisodeProject, overlays: Sequence[Overlay], *sources: SourceRecording | None
) -> None:
    project.sources.extend(source for source in sources if source is not None)
    project.timeline.program.overlays = sorted(overlays, key=_sort_key)


def overlay_label(project: EpisodeProject, overlay: Overlay) -> str:
    """What to call an overlay on screen: the name it shows, or its file's name."""
    if overlay.kind == "lower_third":
        return lower_third_name(project, overlay)
    source = project.source_by_id(overlay.ref)
    return Path(source.path).name if source else overlay.ref


def _new_row(
    project: EpisodeProject, ws_root: Path, payload: Mapping[str, Any]
) -> tuple[Overlay, SourceRecording | None]:
    """The overlay to add, still silent, and its source where the project lacks that."""
    _require_video(project)
    payload = overlay_times(project, payload)
    kind, ref = payload["kind"], _safe_id(payload["ref"], "ref")
    start, end, z = payload["start"], payload["end"], payload.get("z", 0)
    _check_in_show(project, start, end)
    media_path = payload.get("media_path")
    source: SourceRecording | None = None
    if kind == "lower_third":
        if media_path is not None:
            raise _err("lower_third overlays do not accept media_path.")
        added = _vo.build_speaker_lower_third(
            ref, payload.get("name") or ref, start_sec=start, duration_sec=end - start, row=z
        )
    else:
        source = _resolve_media(project, ws_root, kind, ref, media_path)
        slug = _SLUG_RE.sub("-", ref).strip("-") or kind
        added = _vo.VideoOverlay(
            f"{kind}-{slug}-{round(start * 1000)}",
            kind,
            z,
            start,
            end,
            _vo.MediaOverlayContent(ref),
        )
    overlays = project.timeline.program.overlays
    overlay_id = _unique_id(added.overlay_id, frozenset(o.id for o in overlays))
    _vo.add_overlay(_to_engine(project, overlays), replace(added, overlay_id=overlay_id))
    row = Overlay(
        id=overlay_id,
        kind=kind,
        start=start,
        end=end,
        ref=ref,
        z=z,
        framing=payload.get("framing") or None,
    )
    whole = payload.get("whole")
    if whole is None and kind == "still" and payload.get("framing") is None:
        # A slide or a cover loses its text to a crop, and editors show stills whole too.
        whole = True
    _set_whole(row, whole)
    _set_text(row, payload)
    _set_source_start(project, row, payload.get("source_start"), source)
    return row, source


def apply_add_overlay(
    project: EpisodeProject,
    ws_root: Path,
    payload: Mapping[str, Any],
    talk_lufs: float = TALK_LUFS,
) -> OverlayEditOutcome:
    """Add an overlay, registering ``media_path`` as source ``ref`` when the project lacks it."""
    row, source = _new_row(project, ws_root, payload)
    sound = _set_sound(project, ws_root, row, payload.get("sound"), source, talk_lufs)
    _store(project, [*project.timeline.program.overlays, row], source, sound.source)
    return OverlayEditOutcome(row.id, source_id=source.id if source else None, note=sound.note)


def _check_in_show(project: EpisodeProject, start: float, end: float) -> None:
    if project.clips:
        check_starts_in_the_show(project, start, end)


def _check_place(
    project: EpisodeProject, target: Overlay, start: float, end: float, z: int
) -> float:
    """Move ``target`` when its length is kept, else trim it, then check its row is free there.

    Returns where in its clip b-roll starts then: a trimmed start takes that along.
    """
    others = tuple(
        o
        for o in _to_engine(project, project.timeline.program.overlays)
        if o.overlay_id != target.id
    )
    current = _to_engine(project, [target])
    if abs((end - start) - (target.end - target.start)) <= _SAME_LENGTH_SEC:
        (placed,) = _vo.move_overlay(current, target.id, new_start_sec=start, new_row=z)
    elif start >= target.end or end <= target.start:
        # Somewhere else altogether, so its clip starts where it did.
        elsewhere = replace(current[0], start_sec=start, end_sec=end)
        (placed,) = _vo.trim_overlay([elsewhere], target.id)
    else:
        (placed,) = _vo.trim_overlay(current, target.id, new_start_sec=start, new_end_sec=end)
    placed = replace(placed, row=z)
    _vo.add_overlay(others, placed)
    content = placed.content
    return content.source_start_sec if isinstance(content, _vo.MediaOverlayContent) else 0.0


def _changed_row(
    project: EpisodeProject, ws_root: Path, target: Overlay, payload: Mapping[str, Any]
) -> tuple[Overlay, SourceRecording | None]:
    """*target* with what *payload* names, still silent, and its source where that is new."""
    payload = overlay_times(project, payload, target)

    def wanted(key: str) -> Any:
        value = payload.get(key)
        return getattr(target, key) if value is None else value

    ref, media_path = _safe_id(wanted("ref"), "ref"), payload.get("media_path")
    source: SourceRecording | None = None
    if target.kind == "lower_third":
        if media_path is not None:
            raise _err("lower_third overlays do not accept media_path.")
    elif ref != target.ref or media_path is not None:
        source = _resolve_media(project, ws_root, target.kind, ref, media_path)
    start, end, z = wanted("start"), wanted("end"), wanted("z")
    source_start = payload.get("source_start")
    if source_start is None and ref != target.ref:
        source_start = 0.0
    checked = target
    if source_start is not None and target.kind == "broll":
        # Where it starts is named, so an earlier start needs no earlier picture.
        checked = target.model_copy(update={"source_start": max(0.0, target.start - start)})
    if start != target.start:
        _check_in_show(project, start, end)
    trimmed = _check_place(project, checked, start, end, z)
    row = Overlay(
        id=target.id,
        kind=target.kind,
        start=start,
        end=end,
        ref=ref,
        z=z,
        framing=wanted("framing") or None,
    )
    _set_whole(row, payload.get("whole"))
    _set_text(row, payload, target)
    if source_start is None:
        row.source_start = trimmed
    else:
        _set_source_start(project, row, source_start, source)
    return row, source


def apply_update_overlay(
    project: EpisodeProject,
    ws_root: Path,
    payload: Mapping[str, Any],
    talk_lufs: float = TALK_LUFS,
) -> OverlayEditOutcome:
    """Change what ``payload`` names on one overlay; an empty ``framing`` clears it."""
    target = _find_overlay(project, payload["overlay_id"])
    row, source = _changed_row(project, ws_root, target, payload)
    sound = _set_sound(project, ws_root, row, payload.get("sound"), source, talk_lufs, target)
    if row == target and source is None:
        return OverlayEditOutcome(target.id, changed=False)
    others = [o for o in project.timeline.program.overlays if o.id != target.id]
    _store(project, [*others, row], source, sound.source)
    return OverlayEditOutcome(target.id, source_id=source.id if source else None, note=sound.note)


def ready_sound_for(ws: ProjectWorkspace, payload: Mapping[str, Any]) -> None:
    """Take the sound out of the video that ``AddOverlay`` or ``UpdateOverlay`` will play.

    That takes a while for a long one, and the edit holds the show. What the edit will refuse,
    such as a row that is taken, is refused there, before anything is taken out.
    """
    project = ws.project
    overlay_id, wanted = payload.get("overlay_id"), payload.get("sound")
    now = next((o for o in project.timeline.program.overlays if o.id == overlay_id), None)
    if wanted is None:
        wanted = now is not None and now.sound is not None
    if not wanted:
        return
    root = ws.path.parent.expanduser().resolve()
    with suppress(CodedValueError, OSError):
        if overlay_id is None:
            row, source = _new_row(project, root, payload)
        else:
            target = _find_overlay(project, overlay_id)
            row, source = _changed_row(project, root, target, payload)
            if target.sound is not None and target.ref == row.ref:
                return  # the show has it
        source = source or project.source_by_id(row.ref)
        if row.kind == "broll" and source is not None:
            ready_overlay_sound(
                root, _resolve_contained_path(root, source.path, label="media_path")
            )


def apply_move_overlay(
    project: EpisodeProject, ws_root: Path, payload: Mapping[str, Any]
) -> OverlayEditOutcome:
    """Start an overlay at another time, and optionally on another row, keeping its length."""
    target = _find_overlay(project, payload["overlay_id"])
    payload = overlay_times(project, payload, target, keeps_length=True)
    start, end = payload["start"], payload.get("end")
    if end is None:
        end = target.end if start == target.start else start + (target.end - target.start)
    return apply_update_overlay(project, ws_root, {**payload, "end": end})


def apply_remove_overlay(
    project: EpisodeProject, _ws_root: Path, payload: Mapping[str, Any]
) -> OverlayEditOutcome:
    target = _find_overlay(project, payload["overlay_id"])
    _store(project, [o for o in project.timeline.program.overlays if o.id != target.id])
    return OverlayEditOutcome(target.id)

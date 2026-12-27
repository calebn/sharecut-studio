"""What importing a camera would do, before anything is read in full, copied or saved (#6033)."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from datetime import datetime
from itertools import combinations, count
from pathlib import Path
from typing import Any

from podcast_mcp.engines.ffmpeg import FFmpegEngine
from podcast_mcp.engines.ffmpeg.probe import ProbeInvalidData
from podcast_mcp.engines.video_identity import compute_quick_fp
from podcast_mcp.engines.video_ingest_plan import (
    CameraChapterGroup,
    StorageMode,
    VideoPreflightInput,
    group_camera_chapters,
    person_of,
    plan_video_ingest_preflight,
)
from podcast_mcp.engines.video_probe_parser import VideoProbeMetadata, parse_video_probe_payload
from podcast_mcp.models import EpisodeProject
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._video_new_person import refuse_long_name, sound_of_person
from podcast_mcp.services.media.video_ingest import (
    VIDEO_DIR,
    VideoImportOptions,
    VideoProbeFn,
    checked_source_path,
    file_in_project,
    files_in_cameras,
    files_of,
    known_camera,
    preflight_input,
    requested_storage_mode,
)
from podcast_mcp.services.media.video_sound_file import SoundToMake
from podcast_mcp.util.coded_error import CodedValueError

__all__ = ["CameraImportPlan", "PlannedCameraFile", "PlannedPerson", "plan_camera_import"]

#: Clocks in camera files count whole seconds.
_TOGETHER_SEC = 2.0


@dataclass(frozen=True)
class PlannedCameraFile:
    """One file of the import. ``refusal`` says why it can't be imported."""

    path: str
    size_bytes: int
    duration_sec: float | None
    display_width: int | None
    display_height: int | None
    codec: str | None
    storage_mode: StorageMode | None
    copy_bytes: int
    preview_bytes: int
    refusal: str | None
    #: Which sound track is used, where the file has several and makes a new person.
    sound_note: str | None = None


@dataclass(frozen=True)
class PlannedPerson:
    """A new person, and their files by place in the list that was asked about."""

    label: str
    files: tuple[int, ...]


@dataclass(frozen=True)
class CameraImportPlan:
    """Every file with its totals. ``same_time`` files may be of two cameras."""

    files: tuple[PlannedCameraFile, ...]
    source_bytes: int
    copy_bytes: int
    preview_bytes: int
    free_bytes: int | None
    enough_space: bool | None
    same_time: bool
    #: What the sound of the files takes as tracks of its own.
    sound_bytes: int = 0
    #: Who the files make, when they are to make new people.
    people: tuple[PlannedPerson, ...] = ()

    @property
    def ready(self) -> bool:
        return self.enough_space is not False and all(row.refusal is None for row in self.files)

    def to_dict(self) -> Mapping[str, Any]:
        rows = {name: [asdict(row) for row in getattr(self, name)] for name in ("files", "people")}
        return {**asdict(self), **rows, "ready": self.ready}


def _look(
    project: EpisodeProject, raw: Path, probe: VideoProbeFn
) -> tuple[VideoPreflightInput, VideoProbeMetadata, str]:
    """What the planner and the check need to know about one file, and its quick fingerprint."""
    path = checked_source_path(raw)
    try:
        meta = parse_video_probe_payload(probe(path))
    except CodedValueError as exc:
        if exc.code != "probe_failed":
            raise
        reason = (
            "can't be read as video. It may be damaged or still copying."
            if isinstance(exc, ProbeInvalidData)
            else "couldn't be checked. Try again."
        )
        raise CodedValueError(f"{path.name} {reason}", code="probe_failed") from exc
    if meta.duration_sec is None:
        raise CodedValueError(
            f"{path.name} reports no duration. Export it again and import that file.",
            code="invalid_arguments",
        )
    prints = compute_quick_fp(path)
    in_project = file_in_project(project, path, prints) is not None
    found = preflight_input(path, prints.size_bytes, meta, in_project=in_project)
    return found, meta, prints.digest


def _refused(raw: Path, reason: str) -> PlannedCameraFile:
    try:
        size = raw.expanduser().stat().st_size
    except OSError:
        size = 0
    return PlannedCameraFile(str(raw), size, None, None, None, None, None, 0, 0, reason)


def _recorded_together(groups: Sequence[Sequence[VideoProbeMetadata]]) -> bool:
    """Whether two of the recordings ran at the same time, by the clock in their files.

    Some cameras note when a file started and some when it was finished, so it counts only
    when they overlap either way. Chapters count as the one recording they are.
    """
    spans: list[tuple[float, float, float]] = []
    for group in groups:
        noted = [_noted_time(meta.camera_tags.creation_time) for meta in group]
        if not (times := [t for t in noted if t is not None]):
            continue
        length = sum(meta.duration_sec or 0.0 for meta in group)
        spans.append((min(times), max(times), length))

    def shared(a: float, b: float, c: float, d: float) -> bool:
        return min(b, d) - max(a, c) > _TOGETHER_SEC

    return any(
        shared(a0, a0 + long_a, b0, b0 + long_b) and shared(a1 - long_a, a1, b1 - long_b, b1)
        for (a0, a1, long_a), (b0, b1, long_b) in combinations(spans, 2)
    )


def _new_people(
    project: EpisodeProject,
    label: str | None,
    groups: Sequence[CameraChapterGroup],
    metas: Mapping[Path, VideoProbeMetadata],
) -> list[tuple[str, list[Path]]]:
    """Who the recordings are of: one person for each name, or all of the one that was typed.

    The recordings of one person follow each other. Two that ran at the same time are of two
    people, whatever their files are called.
    """
    if label is not None and label.strip():
        files = [path for group in groups for path in group.files]
        return [(label.strip(), files)] if files else []
    people: list[tuple[str, list[CameraChapterGroup]]] = []
    for group in groups:
        name, meta = person_of(group), [metas[path] for path in group.files]
        for other, theirs in people:
            before = [metas[path] for one in theirs for path in one.files]
            if other == name and not _recorded_together([before, meta]):
                theirs.append(group)
                break
        else:
            people.append((name, [group]))
    taken = {(track.label or track.id).casefold() for track in project.tracks}
    named: list[tuple[str, list[Path]]] = []
    for name, theirs in people:
        numbers = (name if n == 1 else f"{name} {n}" for n in count(1))
        free = next(one for one in numbers if one.casefold() not in taken)
        taken.add(free.casefold())
        named.append((free, [path for group in theirs for path in group.files]))
    return named


def _noted_time(text: str | None) -> float | None:
    try:
        return datetime.fromisoformat(text).timestamp() if text else None
    except (ValueError, OverflowError, OSError):
        return None


def plan_camera_import(
    ws: ProjectWorkspace,
    *,
    source_paths: Sequence[Path],
    camera_id: str | None = None,
    options: VideoImportOptions | None = None,
    storage_mode: str = "auto",
    people_from: Collection[Path] = (),
    label: str | None = None,
) -> CameraImportPlan:
    """Plan ``import_video_camera`` for these files, of a new camera or *camera_id*. Changes nothing.

    The files in *people_from* make new people with their sound, all of them the one called
    *label* if that is given. A file that can't be imported is listed with its reason instead of failing the plan.
    Only headers are read, so a large file answers as fast as a small one.
    """
    requested = requested_storage_mode(storage_mode)
    if people_from and label is not None:
        refuse_long_name(label.strip())
    opts = options if options is not None else VideoImportOptions()
    probe = opts.probe if opts.probe is not None else FFmpegEngine().probe_video_json
    known = known_camera(ws.project, camera_id) if camera_id is not None else None
    held = dict(files_of(ws.project, known))
    in_show = files_in_cameras(ws.project) if people_from else {}
    refused: list[PlannedCameraFile] = []
    seen: dict[Path, tuple[VideoPreflightInput, VideoProbeMetadata]] = {}
    asked: dict[Path, int] = {}
    sounds: dict[Path, SoundToMake] = {}
    for place, raw in enumerate(source_paths):
        try:
            found, meta, digest = _look(ws.project, raw, probe)
        except CodedValueError as exc:
            refused.append(_refused(raw, str(exc)))
            continue
        except OSError:
            refused.append(_refused(raw, f"This computer can't open {raw.name}."))
            continue
        if found.path in seen:
            refused.append(_refused(raw, f"{raw.name} is listed twice."))
            continue
        is_new = raw in people_from
        if told := held.get(digest) or (in_show.get(digest) if is_new else None):
            refused.append(_refused(raw, f"{raw.name} {told}"))
            continue
        if is_new:
            try:
                sounds[found.path] = sound_of_person(found.path, meta)
            except CodedValueError as exc:
                refused.append(_refused(raw, str(exc)))
                continue
            found = replace(found, sound_bytes=sounds[found.path].bytes)
        held[digest] = f"is the same file as {raw.name}."
        seen[found.path] = (found, meta)
        asked[found.path] = place

    groups = group_camera_chapters(list(seen))
    # The order the import joins the files in.
    ordered = [seen[path] for group in groups for path in group.files]
    metas = {path: meta for path, (_found, meta) in seen.items()}
    plan = plan_video_ingest_preflight(
        [found for found, _meta in ordered],
        ws.project.raw_dir() / VIDEO_DIR,
        volume_probe=opts.volume_probe,
        requested_mode=requested,
    )
    can_come = {row.path for row in plan.items if row.accepted}
    of_new = [group for group in groups if can_come.intersection(sounds).issuperset(group.files)]
    files = [
        PlannedCameraFile(
            path=str(row.path),
            size_bytes=row.size_bytes,
            duration_sec=meta.duration_sec,
            display_width=meta.display_width,
            display_height=meta.display_height,
            codec=meta.codec_name,
            storage_mode=row.storage_mode,
            copy_bytes=row.copy_bytes,
            preview_bytes=row.preview_bytes,
            refusal=row.refusal_reason,
            sound_note=(
                sounds[row.path].sound.which(row.path.name) if row.path in sounds else None
            ),
        )
        for row, (_found, meta) in zip(plan.items, ordered, strict=True)
    ]
    return CameraImportPlan(
        files=(*files, *refused),
        source_bytes=plan.total_source_bytes,
        copy_bytes=plan.total_copy_bytes,
        preview_bytes=plan.total_preview_bytes,
        free_bytes=plan.destination_free_bytes,
        enough_space=plan.has_sufficient_space,
        same_time=_recorded_together([[metas[p] for p in group.files] for group in groups]),
        sound_bytes=plan.total_sound_bytes,
        people=tuple(
            PlannedPerson(name, tuple(asked[path] for path in paths))
            for name, paths in _new_people(ws.project, label, of_new, metas)
        ),
    )

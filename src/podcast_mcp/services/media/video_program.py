"""Multicam Program direction and shot-editing service (VID-09 Slice 3).

Orchestrates ``engines.video_director`` over an ``EpisodeProject`` workspace.
Every mutation routes through ``services.document_sync.submit_system_mutation``
(atomic, invariant-checked, undoable). Audio-only projects fail with ``project_has_no_video``.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any, Literal, TypeVar, cast, get_args

from pydantic import ValidationError

from podcast_mcp.edits.program_direct import (
    direct_full,
    duration_of,
    locks,
    next_shot_number,
    redirect_after_edit,
    redirect_program,
    switch_count,
)
from podcast_mcp.engines import video_director as vd
from podcast_mcp.engines.camera_frame import CameraSpan
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import Camera, Director, EpisodeProject, Shot
from podcast_mcp.models.video import ShotSource
from podcast_mcp.util.coded_error import CodedValueError

if TYPE_CHECKING:
    from podcast_mcp.services.app import ProjectWorkspace

ProgramMode = Literal["auto", "manual"]
ShotLayout = Literal["single", "wide", "split_2up", "grid_3up", "grid_4up", "pip"]

_EPS = 1e-6
_SHAPE = ("min_shot_sec", "max_shot_sec", "interjection_sec", "lead_in_sec")
_T = TypeVar("_T")

_LAYOUTS: Mapping[str, tuple[ShotLayout, int]] = {
    "single": ("single", 1),
    "wide": ("wide", 1),
    "split_2up": ("split_2up", 2),
    "pip": ("pip", 2),
    "grid_3up": ("grid_3up", 3),
    "grid_4up": ("grid_4up", 4),
}
_PARAM_FIELDS: tuple[tuple[str, bool], ...] = (
    ("min_shot_sec", True),
    ("max_shot_sec", True),
    ("interjection_sec", False),
    ("lead_in_sec", False),
    ("recut_window_sec", True),
)


@dataclass(frozen=True)
class ProgramShotSummary:
    id: str
    start_sec: float
    end_sec: float
    camera_id: str
    also_camera_ids: tuple[str, ...]
    source: ShotSource
    reviewed: bool
    reason: str | None = None

    def to_dict(self) -> Mapping[str, Any]:
        return {**asdict(self), "also_camera_ids": list(self.also_camera_ids)}


@dataclass(frozen=True)
class DirectProgramResult:
    mode: ProgramMode
    enabled: bool
    ruleset: str
    duration_sec: float
    switch_count: int
    shot_count: int
    preserved_shot_count: int
    skipped_unsynced_camera_ids: tuple[str, ...]
    no_camera_spans: tuple[vd.TimeSpan, ...]
    shots: tuple[ProgramShotSummary, ...]

    def to_dict(self) -> Mapping[str, Any]:
        return {
            **asdict(self),
            "skipped_unsynced_camera_ids": list(self.skipped_unsynced_camera_ids),
            "no_camera_spans": [asdict(sp) for sp in self.no_camera_spans],
            "shots": [sh.to_dict() for sh in self.shots],
        }


@dataclass(frozen=True)
class ProgramMutationResult:
    mode: ProgramMode
    enabled: bool
    ruleset: str
    shot_count: int
    affected_shot_ids: tuple[str, ...]
    shots: tuple[ProgramShotSummary, ...]

    def to_dict(self) -> Mapping[str, Any]:
        return {
            **asdict(self),
            "affected_shot_ids": list(self.affected_shot_ids),
            "shots": [sh.to_dict() for sh in self.shots],
        }


@dataclass(frozen=True)
class DirectorParamsUpdate:
    min_shot_sec: float | None = None
    max_shot_sec: float | None = None
    interjection_sec: float | None = None
    lead_in_sec: float | None = None
    recut_window_sec: float | None = None

    def to_dict(self) -> Mapping[str, Any]:
        return {k: v for k, v in asdict(self).items() if v is not None}


def _refuse(message: str, code: str = "invalid_arguments") -> CodedValueError:
    return CodedValueError(message, code=code)


def _require_video(project: EpisodeProject) -> None:
    if not project.timeline.cameras:
        raise _refuse("This project has no video.", code="project_has_no_video")


def _require_finite(value: object, name: str, *, strict_positive: bool = False) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _refuse(f"{name} must be a finite number.")
    try:
        out = float(value)
    except OverflowError:
        raise _refuse(f"{name} is out of range.") from None
    if not math.isfinite(out) or (out <= 0.0 if strict_positive else out < 0.0):
        raise _refuse(f"{name} must be a finite number {'> 0' if strict_positive else '>= 0'}.")
    return out


def _program_mode(d: Director) -> ProgramMode:
    return "auto" if d.enabled else "manual"


def _shot_summaries(shots: Sequence[Shot]) -> tuple[ProgramShotSummary, ...]:
    return tuple(
        ProgramShotSummary(
            s.id, s.start, s.end, s.cam, tuple(s.also), s.source, s.reviewed, s.reason
        )
        for s in sorted(shots, key=lambda x: (x.start, x.end))
    )


def _submit(ws: ProjectWorkspace, label: str, op: str, fn: Callable[[EpisodeProject], _T]) -> _T:
    from podcast_mcp.services.document_sync import SystemHistorySpec, submit_system_mutation

    spec = SystemHistorySpec(before=label, after=label, operation=op)
    return submit_system_mutation(
        ws,
        label,
        fn,
        mode="mutate",
        client_id="system:video_program",
        projection="full",
        history=spec,
    )


def _mutate(
    ws: ProjectWorkspace, label: str, op: str, fn: Callable[[EpisodeProject], tuple[str, ...]]
) -> ProgramMutationResult:
    def apply(project: EpisodeProject) -> ProgramMutationResult:
        _require_video(project)
        affected = fn(project)
        d = project.timeline.program.director
        shots = _shot_summaries(project.timeline.program.shots)
        return ProgramMutationResult(
            _program_mode(d), d.enabled, d.ruleset, len(shots), affected, shots
        )

    return _submit(ws, label, op, apply)


def _synced(cam: Camera) -> bool:
    return any(row.usable for media in cam.media for row in media.sync)


def _holes(shots: Sequence[Shot], duration: float) -> tuple[vd.TimeSpan, ...]:
    holes: list[vd.TimeSpan] = []
    cursor = 0.0
    for sh in sorted(shots, key=lambda s: (s.start, s.end)):
        if sh.start - cursor > _EPS:
            holes.append(vd.TimeSpan(cursor, sh.start))
        cursor = max(cursor, sh.end)
    if duration - cursor > _EPS:
        holes.append(vd.TimeSpan(cursor, duration))
    return tuple(holes)


def direct_project_program(
    ws: ProjectWorkspace, *, window_seam_sec: float | None = None, window_radius_sec: float = 12.0
) -> DirectProgramResult:
    """Run full or windowed multicam direction and persist shots atomically."""
    _require_video(ws.project)
    seam = None
    if window_seam_sec is not None:
        seam = round(_require_finite(window_seam_sec, "window_seam_sec"), 6)
    radius = round(_require_finite(window_radius_sec, "window_radius_sec"), 6)

    def apply(project: EpisodeProject) -> DirectProgramResult:
        _require_video(project)
        prog = project.timeline.program
        before = {s.id for s in prog.shots}
        if seam is None:
            prog.director.enabled = True
            direct_full(project)
        else:
            redirect_program(project, [(seam, seam)], radius)
        duration = duration_of(project)
        shots, d = _shot_summaries(prog.shots), prog.director
        return DirectProgramResult(
            _program_mode(d),
            d.enabled,
            d.ruleset,
            duration,
            switch_count(prog.shots, duration),
            len(shots),
            sum(s.id in before for s in prog.shots),
            tuple(c.id for c in project.timeline.cameras if not _synced(c)),
            _holes(prog.shots, duration),
            shots,
        )

    label = "direct program" if seam is None else f"re-direct program around {seam:.2f}s"
    return _submit(ws, label, "direct_project_program", apply)


@dataclass(frozen=True)
class ProgramEditOutcome:
    changed: bool
    switch_count: int
    still_locked: tuple[str, ...] = ()

    @property
    def summary(self) -> str:
        noun = "switch" if self.switch_count == 1 else "switches"
        return f"Director made {self.switch_count} {noun}"


def _outcome(
    project: EpisodeProject, before: str, still_locked: tuple[str, ...] = ()
) -> ProgramEditOutcome:
    program = project.timeline.program
    return ProgramEditOutcome(
        changed=program.model_dump_json() != before,
        switch_count=switch_count(program.shots, duration_of(project)),
        still_locked=still_locked,
    )


def apply_program_mode(project: EpisodeProject, mode: ProgramMode) -> ProgramEditOutcome:
    enabled = mode == "auto"
    if enabled:
        _require_video(project)
    program = project.timeline.program
    before = program.model_dump_json()
    if program.director.enabled != enabled:
        program.director = program.director.model_copy(update={"enabled": enabled})
        if enabled:
            direct_full(project)
    return _outcome(project, before)


def apply_director_params(
    project: EpisodeProject, changes: Mapping[str, float]
) -> ProgramEditOutcome:
    _require_video(project)
    if not changes:
        raise _refuse("name at least one director setting to change", code="director_params_empty")
    program = project.timeline.program
    before = program.model_dump_json()
    old = program.director
    try:
        new = Director.model_validate({**old.model_dump(), **changes})
    except ValidationError as exc:
        raise _refuse(str(exc), code="invalid_director_params") from exc
    if new.max_shot_sec < 2 * new.min_shot_sec:
        raise _refuse(
            "max_shot_sec must be at least twice min_shot_sec", code="invalid_director_params"
        )
    program.director = new
    if (
        new.enabled
        and project.timeline.cameras
        and any(getattr(old, key) != getattr(new, key) for key in _SHAPE)
    ):
        direct_full(project)
    return _outcome(project, before)


def set_program_mode(ws: ProjectWorkspace, *, mode: str) -> ProgramMutationResult:
    _require_video(ws.project)
    if mode not in get_args(ProgramMode):
        raise _refuse("mode must be auto or manual.")
    chosen = cast(ProgramMode, mode)

    def apply(project: EpisodeProject) -> tuple[str, ...]:
        apply_program_mode(project, chosen)
        return ()

    return _mutate(ws, f"set program mode {mode}", "set_program_mode", apply)


def _parse_params(params: DirectorParamsUpdate | Mapping[str, Any]) -> Mapping[str, float]:
    valid_keys = {name for name, _ in _PARAM_FIELDS}
    if isinstance(params, DirectorParamsUpdate):
        raw: Mapping[str, Any] = params.to_dict()
    elif isinstance(params, Mapping):
        bad = [k for k in params if not isinstance(k, str) or k not in valid_keys]
        if bad:
            raise _refuse(f"Unknown director parameter(s): {', '.join(repr(k) for k in bad)}.")
        raw = params
    else:
        raise _refuse("params must be a DirectorParamsUpdate or mapping.")
    return {
        k: _require_finite(raw[k], k, strict_positive=pos) for k, pos in _PARAM_FIELDS if k in raw
    }


def set_director_params(
    ws: ProjectWorkspace, *, params: DirectorParamsUpdate | Mapping[str, Any]
) -> ProgramMutationResult:
    """Update one or more stored ``Director`` switch thresholds atomically."""
    updates = _parse_params(params)

    def apply(project: EpisodeProject) -> tuple[str, ...]:
        apply_director_params(project, updates)
        return ()

    return _mutate(ws, "update director params", "set_director_params", apply)


def _resolve_angle(
    project: EpisodeProject,
    *,
    camera_id: str | None,
    layout: str | None,
    fallback_id: str | None = None,
) -> tuple[str, tuple[str, ...]]:
    if camera_id is None and layout is None:
        raise _refuse("Specify camera_id or layout.")
    if layout is None:
        resolved, needed = _LAYOUTS["single"]
    elif isinstance(layout, str) and layout in _LAYOUTS:
        resolved, needed = _LAYOUTS[layout]
    else:
        raise _refuse("layout must be one of single, wide, split_2up, grid_3up, grid_4up, or pip.")
    synced = [c for c in project.timeline.cameras if _synced(c)]
    if camera_id is not None:
        if not isinstance(camera_id, str) or not camera_id.strip():
            raise _refuse("camera_id must be a non-empty string.")
        cam = next((c for c in project.timeline.cameras if c.id == camera_id), None)
        if cam is None:
            raise _refuse(f"Unknown camera {camera_id!r}.", code="unknown_camera")
        if not _synced(cam):
            raise _refuse(f"Camera {camera_id!r} is unsynced.", code="unsynced_camera")
        primary = cam
    elif resolved == "wide":
        if (w := next((c for c in synced if c.wide), None)) is not None:
            primary = w
        elif any(c.wide for c in project.timeline.cameras):
            raise _refuse("Wide camera is unsynced.", code="unsynced_camera")
        else:
            raise _refuse("This project has no wide camera.")
    elif (fb := next((c for c in synced if c.id == fallback_id), None)) is not None:
        primary = fb
    elif synced:
        primary = next((c for c in synced if not c.wide), synced[0])
    else:
        raise _refuse("No synced cameras are available.", code="unsynced_camera")
    if needed == 1:
        return primary.id, ()
    others = sorted((c for c in synced if c.id != primary.id), key=lambda c: c.wide)
    if len(others) < needed - 1:
        raise _refuse(
            f"Layout {resolved!r} requires {needed} synced cameras; only {1 + len(others)} available.",
            code="insufficient_cameras",
        )
    return primary.id, tuple(c.id for c in others[: needed - 1])


def _splice_shot(
    shots: Sequence[Shot], span: tuple[float, float], cam: str, also: tuple[str, ...], reason: str
) -> tuple[list[Shot], tuple[str, ...]]:
    lo, hi = span
    numbers = itertools.count(next_shot_number(shots))

    def alloc_id() -> str:
        return f"shot-{next(numbers):04d}"

    pin_id = alloc_id()
    affected, out = [pin_id], []
    for sh in sorted(shots, key=lambda s: (s.start, s.end)):
        if sh.end <= lo or sh.start >= hi:
            out.append(sh)
        elif sh.start < lo - _EPS and sh.end > hi + _EPS:
            rid = alloc_id()
            out.extend(
                (sh.model_copy(update={"end": lo}), sh.model_copy(update={"id": rid, "start": hi}))
            )
            affected.extend((sh.id, rid))
        elif sh.start < lo - _EPS:
            out.append(sh.model_copy(update={"end": lo}))
            affected.append(sh.id)
        elif sh.end > hi + _EPS:
            out.append(sh.model_copy(update={"start": hi}))
            affected.append(sh.id)
    out.append(
        Shot(id=pin_id, start=lo, end=hi, cam=cam, also=list(also), source="pinned", reason=reason)
    )
    out.sort(key=lambda s: (s.start, s.end))
    return out, tuple(affected)


def pin_program_shot(
    ws: ProjectWorkspace,
    *,
    start_sec: float,
    end_sec: float,
    camera_id: str | None = None,
    layout: str | None = None,
) -> ProgramMutationResult:
    """Splice a pinned shot over ``[start_sec, end_sec)`` without overlapping neighbors."""
    _require_video(ws.project)
    s = round(_require_finite(start_sec, "start_sec"), 6)
    e = round(_require_finite(end_sec, "end_sec"), 6)
    if e - s <= _EPS:
        raise _refuse("end_sec must be greater than start_sec.")
    _resolve_angle(ws.project, camera_id=camera_id, layout=layout)

    def apply(project: EpisodeProject) -> tuple[str, ...]:
        cam_id, also_ids = _resolve_angle(project, camera_id=camera_id, layout=layout)
        reason = "layout_override" if also_ids else "manual_pin"
        spliced, affected = _splice_shot(
            project.timeline.program.shots, (s, e), cam_id, also_ids, reason
        )
        project.timeline.program.shots = spliced
        return affected

    return _mutate(ws, f"pin shot [{s:.2f}s, {e:.2f}s)", "pin_program_shot", apply)


def _locate_shots(
    project: EpisodeProject, shot_ids: Sequence[str]
) -> tuple[tuple[str, ...], tuple[Shot, ...]]:
    if isinstance(shot_ids, (str, bytes, bytearray, memoryview)) or not isinstance(
        shot_ids, Sequence
    ):
        raise _refuse("shot_ids must be a sequence of shot IDs.")
    if not shot_ids:
        raise _refuse("Provide at least one shot_id.")
    if any(not isinstance(item, str) or not item.strip() for item in shot_ids):
        raise _refuse("Each shot_id must be a non-empty string.")
    ids = tuple(dict.fromkeys(shot_ids))
    by_id = {s.id: s for s in project.timeline.program.shots}
    missing = [sid for sid in ids if sid not in by_id]
    if missing:
        raise _refuse(f"Unknown shot ID(s): {', '.join(missing)}.", code="unknown_shot")
    return ids, tuple(by_id[sid] for sid in ids)


def _update_shots(
    ws: ProjectWorkspace, shot_ids: Sequence[str], label: str, op: str, edit: Callable[[Shot], None]
) -> ProgramMutationResult:
    _require_video(ws.project)
    ids, _ = _locate_shots(ws.project, shot_ids)

    def apply(project: EpisodeProject) -> tuple[str, ...]:
        for sh in _locate_shots(project, ids)[1]:
            edit(sh)
        return ids

    return _mutate(ws, label.format(n=len(ids)), op, apply)


def unpin_program_shots(ws: ProjectWorkspace, *, shot_ids: Sequence[str]) -> ProgramMutationResult:
    """Return one or more pinned shots to ``source='auto'``."""
    return _update_shots(
        ws,
        shot_ids,
        "unpin {n} shot(s)",
        "unpin_program_shots",
        lambda s: setattr(s, "source", "auto"),
    )


def set_shot_angle(
    ws: ProjectWorkspace, *, shot_id: str, camera_id: str | None = None, layout: str | None = None
) -> ProgramMutationResult:
    """Change a stored shot's camera/layout and pin it."""
    _require_video(ws.project)
    if not isinstance(shot_id, str) or not shot_id.strip():
        raise _refuse("shot_id must be a non-empty string.")
    _, (existing,) = _locate_shots(ws.project, (shot_id,))
    _resolve_angle(ws.project, camera_id=camera_id, layout=layout, fallback_id=existing.cam)

    def apply(project: EpisodeProject) -> tuple[str, ...]:
        _, (sh,) = _locate_shots(project, (shot_id,))
        cam_id, also_ids = _resolve_angle(
            project, camera_id=camera_id, layout=layout, fallback_id=sh.cam
        )
        sh.cam, sh.also, sh.source = cam_id, list(also_ids), "pinned"
        sh.reason = "layout_override" if also_ids else "manual_pin"
        return (sh.id,)

    return _mutate(ws, f"set angle {shot_id}", "set_shot_angle", apply)


def mark_shots_reviewed(
    ws: ProjectWorkspace, *, shot_ids: Sequence[str], reviewed: bool = True
) -> ProgramMutationResult:
    """Mark one or more shots as reviewed (or unreviewed) so director re-cuts preserve them."""
    _require_video(ws.project)
    if not isinstance(reviewed, bool):
        raise _refuse("reviewed must be a boolean.")
    tag = "reviewed" if reviewed else "unreviewed"
    return _update_shots(
        ws,
        shot_ids,
        f"mark {{n}} shot(s) {tag}",
        "mark_shots_reviewed",
        lambda s: setattr(s, "reviewed", reviewed),
    )


def _check_cameras(
    project: EpisodeProject, camera_ids: Sequence[str], start: float, end: float
) -> None:
    cameras = {c.id: c for c in project.timeline.cameras}
    for camera_id in camera_ids:
        if camera_id not in cameras:
            raise _refuse(f"No camera {camera_id!r}.", code="camera_not_found")
        if not _synced(cameras[camera_id]):
            raise _refuse(f"Camera {camera_id!r} is unsynced.", code="camera_unsynced")
    timeline = SessionTimeline(project, frozen=True)
    for camera_id in camera_ids:
        spans = timeline.camera_spans(cameras[camera_id], start, end)
        if not any(
            isinstance(sp, CameraSpan)
            and sp.how != "hold"
            and sp.timeline_end > start
            and sp.timeline_start < end
            for sp in spans
        ):
            raise _refuse(
                f"Camera {camera_id!r} has no media between {start:g}s and {end:g}s.",
                code="camera_has_no_media_here",
            )


def _layout_reason(also: Sequence[str]) -> str:
    return "layout_override" if also else "manual_pin"


def apply_pin_shot(
    project: EpisodeProject, cam: str, start: float, end: float, also: Sequence[str]
) -> ProgramEditOutcome:
    _require_video(project)
    program = project.timeline.program
    before = program.model_dump_json()
    lo, hi = round(start, 6), round(min(end, duration_of(project)), 6)
    if hi - lo <= _EPS:
        raise _refuse("The pin lies outside the episode.")
    _check_cameras(project, [cam, *also], lo, hi)
    twin = any(
        s.source == "pinned"
        and (s.cam, s.also) == (cam, list(also))
        and abs(s.start - lo) <= _EPS
        and abs(s.end - hi) <= _EPS
        for s in program.shots
    )
    if not twin:
        program.shots, _ = _splice_shot(
            program.shots, (lo, hi), cam, tuple(also), _layout_reason(also)
        )
        redirect_after_edit(project, [(lo, hi)])
    return _outcome(project, before)


def _pick_shots(project: EpisodeProject, shot_ids: Sequence[str]) -> list[Shot]:
    by_id = {s.id: s for s in project.timeline.program.shots}
    missing = [sid for sid in dict.fromkeys(shot_ids) if sid not in by_id]
    if missing:
        raise _refuse(f"No shot {', '.join(missing)}.", code="shot_not_found")
    return [by_id[sid] for sid in dict.fromkeys(shot_ids)]


def apply_unpin_shots(
    project: EpisodeProject, shot_ids: Sequence[str] | None, start: float | None, end: float | None
) -> ProgramEditOutcome:
    _require_video(project)
    program = project.timeline.program
    before = program.model_dump_json()
    if shot_ids is not None:
        chosen = _pick_shots(project, shot_ids)
    else:
        chosen = [
            s
            for s in program.shots
            if s.source == "pinned" and s.start < (end or 0.0) and s.end > (start or 0.0)
        ]
    flipped = [s for s in chosen if s.source == "pinned"]
    for shot in flipped:
        shot.source = "auto"
    held = locks(project)
    still = tuple(s.id for s in chosen if s.id in held)
    if flipped:
        redirect_after_edit(project, [(s.start, s.end) for s in flipped])
    return _outcome(project, before, still)


def apply_set_shot_angle(
    project: EpisodeProject, shot_id: str, cam: str, also: Sequence[str]
) -> ProgramEditOutcome:
    _require_video(project)
    program = project.timeline.program
    before = program.model_dump_json()
    (shot,) = _pick_shots(project, [shot_id])
    _check_cameras(project, [cam, *also], shot.start, shot.end)
    if (shot.cam, shot.also, shot.source) != (cam, list(also), "pinned"):
        shot.cam, shot.also, shot.source = cam, list(also), "pinned"
        shot.reason = _layout_reason(also)
    return _outcome(project, before)


def apply_mark_shots_reviewed(
    project: EpisodeProject, shot_ids: Sequence[str] | None
) -> ProgramEditOutcome:
    _require_video(project)
    program = project.timeline.program
    before = program.model_dump_json()
    if shot_ids is None:
        chosen = [s for s in program.shots if s.source == "auto"]
    else:
        chosen = _pick_shots(project, shot_ids)
    for shot in chosen:
        shot.reviewed = True
    return _outcome(project, before)

"""Multicam Program direction and shot-editing service (VID-09 Slice 3).

Orchestrates ``engines.video_director`` over an ``EpisodeProject`` workspace.
Every mutation routes through ``services.document_sync.submit_system_mutation``
(atomic, invariant-checked, undoable). Audio-only projects fail with ``project_has_no_video``.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from typing import TYPE_CHECKING, Any, Literal, TypeVar, cast, get_args

from pydantic import ValidationError

from podcast_mcp.edits.program_direct import (
    crops_there,
    direct_full,
    duration_of,
    locks,
    redirect_after_edit,
    switch_count,
)
from podcast_mcp.edits.program_remap import new_shot_ids
from podcast_mcp.edits.timeline_moves import joined
from podcast_mcp.engines.camera_frame import CameraSpan, camera_syncs
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import Camera, Director, EpisodeProject, Shot
from podcast_mcp.models.video import Aspect, FrameBox, ShotSource, camera_name
from podcast_mcp.project.history.program_times import Span, pin_spans, time_put_in
from podcast_mcp.services.media._newer_crop import keep_newer_crop
from podcast_mcp.services.media._video_export_paths import resolve_frame_box
from podcast_mcp.services.media._video_new_person import NAME_NEEDED, refuse_long_name
from podcast_mcp.services.media._video_shown_camera import listed
from podcast_mcp.services.media.camera_sync import dialogue_track
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.text import is_utf8, plain_name

if TYPE_CHECKING:
    from podcast_mcp.services.app import ProjectWorkspace

ProgramMode = Literal["auto", "manual"]

_EPS = 1e-6
_SHAPE = ("min_shot_sec", "max_shot_sec", "interjection_sec", "lead_in_sec")
_T = TypeVar("_T")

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


@dataclass(frozen=True)
class ProgramEditOutcome:
    changed: bool
    switch_count: int
    still_locked: tuple[str, ...] = ()
    shot_id: str | None = None

    @property
    def summary(self) -> str:
        noun = "switch" if self.switch_count == 1 else "switches"
        text = f"Director made {self.switch_count} {noun}"
        return (
            f"{text}. Resolve the comment to free {', '.join(self.still_locked)}"
            if self.still_locked
            else text
        )


def _outcome(
    project: EpisodeProject,
    before: str,
    still_locked: tuple[str, ...] = (),
    shot_id: str | None = None,
) -> ProgramEditOutcome:
    program = project.timeline.program
    return ProgramEditOutcome(
        changed=program.model_dump_json() != before,
        switch_count=switch_count(program.shots),
        still_locked=still_locked,
        shot_id=shot_id,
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


def _camera(project: EpisodeProject, camera_id: str) -> Camera:
    _require_video(project)
    camera = next((cam for cam in project.timeline.cameras if cam.id == camera_id), None)
    if camera is None:
        raise _refuse(f"No camera {camera_id}.", code="camera_not_found")
    return camera


def _set_on_camera(
    project: EpisodeProject, camera_id: str, field: Literal["wide", "follows_track_id"], value: Any
) -> ProgramEditOutcome:
    camera = _camera(project, camera_id)
    program = project.timeline.program
    before = program.model_dump_json()
    changed = getattr(camera, field) != value
    if changed:
        setattr(camera, field, value)
        if program.director.enabled:
            direct_full(project)
    return replace(_outcome(project, before), changed=changed)


def apply_camera_wide(project: EpisodeProject, camera_id: str, wide: bool) -> ProgramEditOutcome:
    """Say whether a camera shows everyone. In auto the show is cut again around it."""
    return _set_on_camera(project, camera_id, "wide", wide)


def apply_camera_follows(
    project: EpisodeProject, camera_id: str, track_id: str
) -> ProgramEditOutcome:
    """Say whose picture a camera has. In auto the show is cut again around it.

    Its files keep the sync they have with each recording, so a lane that plays the same one, as
    after a speaker split, needs no new sync, and following the first track again brings its back.
    """
    _require_video(project)
    dialogue_track(project, track_id)
    return _set_on_camera(project, camera_id, "follows_track_id", track_id)


def apply_camera_label(
    project: EpisodeProject, camera_id: str, label: str, *, instead_of: str | None = None
) -> ProgramEditOutcome:
    """Call a camera *label*, by the rules an import has for it. The shots stay as they are.

    One that was asked for while the camera was called *instead_of* is refused when it has another
    name by now: a camera that is removed leaves its id to the next one.
    """
    camera = _camera(project, camera_id)
    name = plain_name(label)
    if not name:
        raise _refuse(NAME_NEEDED)
    refuse_long_name(name)
    if not is_utf8(name):
        raise _refuse("This name has a character that can't be saved. Type it again without it.")
    changed = camera.label != name
    if changed and instead_of is not None and plain_name(camera.label) != plain_name(instead_of):
        called = camera_name(camera, project.timeline.cameras)
        raise _refuse(
            f"This camera is called {called} now, so it keeps that name. "
            "If it is the one you mean, rename it again.",
            code="camera_name_changed",
        )
    camera.label = name
    return ProgramEditOutcome(changed, switch_count(project.timeline.program.shots))


def camera_label(ws: ProjectWorkspace, camera_id: str) -> str | None:
    """What a camera is called now, to send with another name for it (``apply_camera_label``)."""
    cameras = ws.project.timeline.cameras
    return next((camera.label for camera in cameras if camera.id == camera_id), None)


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


def _splice_shot(
    shots: Sequence[Shot], span: tuple[float, float], cam: str, also: tuple[str, ...], reason: str
) -> tuple[list[Shot], str]:
    lo, hi = span
    ids = new_shot_ids(shots)
    pin_id = next(ids)
    out: list[Shot] = []
    for sh in sorted(shots, key=lambda s: (s.start, s.end)):
        if sh.end <= lo or sh.start >= hi:
            out.append(sh)
        elif sh.start < lo - _EPS and sh.end > hi + _EPS:
            rid = next(ids)
            out.extend(
                (sh.model_copy(update={"end": lo}), sh.model_copy(update={"id": rid, "start": hi}))
            )
        elif sh.start < lo - _EPS:
            out.append(sh.model_copy(update={"end": lo}))
        elif sh.end > hi + _EPS:
            out.append(sh.model_copy(update={"start": hi}))
    out.append(
        Shot(
            id=pin_id,
            start=lo,
            end=hi,
            cam=cam,
            also=list(also),
            source="pinned",
            reason=reason,
            # Pinning the camera that shows already must not move its picture.
            framing=crops_there(shots, cam, lo, hi),
        )
    )
    out.sort(key=lambda s: (s.start, s.end))
    return out, pin_id


def _check_cameras(
    project: EpisodeProject,
    camera_ids: Sequence[str],
    start: float,
    end: float,
    put_in: Sequence[Span] = (),
) -> None:
    """Refuse cameras that leave a part of *start* to *end* without a picture.

    The time that was *put_in* may have none. A grid closes up while one of its cameras is away, so
    each camera needs a picture somewhere, and one of them at every moment.
    """
    cameras = {c.id: c for c in project.timeline.cameras}
    names = {c.id: camera_name(c, project.timeline.cameras) for c in project.timeline.cameras}
    for camera_id in camera_ids:
        if camera_id not in cameras:
            raise _refuse(f"No camera {camera_id!r}.", code="camera_not_found")
        if not camera_syncs(project, cameras[camera_id]):
            raise _refuse(f"{names[camera_id]} is unsynced.", code="camera_unsynced")
    timeline = SessionTimeline(project, frozen=True)
    fine = [(max(lo, start), min(hi, end)) for lo, hi in put_in if lo < end and hi > start]
    if _parts_without(fine, start, end):
        for camera_id in camera_ids:
            covered = [
                (max(sp.timeline_start, start), min(sp.timeline_end, end))
                for sp in timeline.camera_spans(cameras[camera_id], start, end)
                if isinstance(sp, CameraSpan)
                and sp.timeline_end > start
                and sp.timeline_start < end
            ]
            if not covered:
                raise _refuse(
                    f"{names[camera_id]} has no media between {start:g}s and {end:g}s.",
                    code="camera_has_no_media_here",
                )
            fine.extend(covered)
    if holes := _parts_without(fine, start, end):
        who = listed(names[camera_id] for camera_id in camera_ids)
        parts = " and ".join(f"{lo:g}s to {hi:g}s" for lo, hi in holes)
        raise _refuse(
            f"{who} {'have' if len(set(camera_ids)) > 1 else 'has'} no media from {parts}.",
            code="camera_has_no_media_here",
        )


def _parts_without(spans: Sequence[Span], start: float, end: float) -> list[Span]:
    """The parts of *start* to *end* that none of the *spans* in it covers."""
    fine = joined(spans)
    edges = zip([start, *(hi for _, hi in fine)], [*(lo for lo, _ in fine), end], strict=True)
    return [(lo, hi) for lo, hi in edges if hi > lo + _EPS]


def _layout_reason(also: Sequence[str]) -> str:
    return "layout_override" if also else "manual_pin"


def _next_cut(shots: Sequence[Shot], start: float, duration: float) -> float:
    ordered = sorted(shots, key=lambda s: (s.start, s.end))
    under = next((s for s in ordered if s.start - _EPS <= start < s.end - _EPS), None)
    if under is not None:
        return under.end
    return next((s.start for s in ordered if s.start > start), duration)


def apply_pin_shot(
    project: EpisodeProject,
    cam: str,
    start: float,
    end: float | None,
    also: Sequence[str],
    *,
    put_in: Sequence[Span] = (),
) -> ProgramEditOutcome:
    """Show a camera from *start* to *end*, or to the next cut.

    It needs a picture all the way, but for the time that someone *put_in* since the times were
    read: a pin that was there reaches across that too.
    """
    _require_video(project)
    program = project.timeline.program
    before = program.model_dump_json()
    duration = duration_of(project)
    lo = round(start, 6)
    hi = round(min(_next_cut(program.shots, lo, duration) if end is None else end, duration), 6)
    if hi - lo <= _EPS:
        raise _refuse("The pin lies outside the episode.")
    _check_cameras(project, [cam, *also], lo, hi, put_in)
    twin = next(
        (
            s
            for s in program.shots
            if s.source == "pinned"
            and (s.cam, s.also) == (cam, list(also))
            and abs(s.start - lo) <= _EPS
            and abs(s.end - hi) <= _EPS
        ),
        None,
    )
    if twin is not None:
        return _outcome(project, before, shot_id=twin.id)
    program.shots, pin_id = _splice_shot(
        program.shots, (lo, hi), cam, tuple(also), _layout_reason(also)
    )
    redirect_after_edit(project, [(lo, hi)])
    if program.director.enabled:
        _absorb_slivers(project, (lo, hi), [cam, *also])
    return _outcome(project, before, shot_id=pin_id)


def _absorb_slivers(
    project: EpisodeProject, span: tuple[float, float], cams: Sequence[str]
) -> None:
    program = project.timeline.program
    floor = program.director.min_shot_sec
    held = locks(project)
    shots = program.shots
    at = next(
        i for i, s in enumerate(shots) if s.source == "pinned" and abs(s.start - span[0]) <= _EPS
    )
    for step in (-1, 1):
        near, far = at + step, at + 2 * step
        if not 0 <= near < len(shots):
            continue
        sliver = shots[near]
        walled = not 0 <= far < len(shots) or shots[far].id in held
        if sliver.id in held or sliver.end - sliver.start >= floor - _EPS or not walled:
            continue
        lo, hi = min(sliver.start, shots[at].start), max(sliver.end, shots[at].end)
        try:
            _check_cameras(project, cams, lo, hi)
        except CodedValueError:
            continue
        shots[at].start, shots[at].end = lo, hi
        del shots[near]
        at -= max(-step, 0)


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
        chosen = [s for s in program.shots if s.start < (end or 0.0) and s.end > (start or 0.0)]
    freed = [s for s in chosen if s.source == "pinned" or s.reviewed]
    for shot in freed:
        if shot.source == "pinned":
            shot.reason = None  # it named the pin
        shot.source = "auto"
        shot.reviewed = False
    held = locks(project)
    still = tuple(s.id for s in freed if s.id in held)
    if freed:
        redirect_after_edit(project, [(s.start, s.end) for s in freed])
    return _outcome(project, before, still)


def apply_set_shot_angle(
    project: EpisodeProject, shot_id: str, cam: str, also: Sequence[str]
) -> ProgramEditOutcome:
    _require_video(project)
    program = project.timeline.program
    before = program.model_dump_json()
    (shot,) = _pick_shots(project, [shot_id])
    _check_cameras(project, [cam, *also], shot.start, shot.end)
    if shot.cam != cam:
        shot.framing = None  # it frames the other camera's picture
    if (shot.cam, shot.also, shot.source) != (cam, list(also), "pinned"):
        shot.cam, shot.also, shot.source = cam, list(also), "pinned"
        shot.reason = _layout_reason(also)
    return _outcome(project, before, shot_id=shot.id)


def apply_shot_framing(
    project: EpisodeProject,
    shot_id: str,
    box: FrameBox | None,
    clear: Aspect | None,
    *,
    camera_id: str | None = None,
    instead_of: FrameBox | None = None,
) -> bool:
    """Set one aspect's crop on a shot, or remove it. A crop pins the shot, so no re-cut drops it.

    A crop made for *camera_id* is refused once the shot shows another camera, and one worked
    out over *instead_of* once another crop shows.
    """
    _require_video(project)
    (shot,) = _pick_shots(project, [shot_id])
    if camera_id is not None and shot.cam != camera_id:
        raise _refuse(
            "That shot shows another camera now, so this crop isn't for it.", code="shot_not_found"
        )
    camera = next((c for c in project.timeline.cameras if c.id == shot.cam), None)
    if instead_of is not None:
        keep_newer_crop(resolve_frame_box(shot.framing, instead_of.aspect, camera), instead_of)
    before = shot.model_dump_json()
    framing = {k: v for k, v in (shot.framing or {}).items() if k != clear}
    if box is not None:
        framing[box.aspect] = box.over(resolve_frame_box(shot.framing, box.aspect, camera))
        if shot.source != "pinned":
            shot.source, shot.reason = "pinned", _layout_reason(shot.also)
    shot.framing = framing or None
    return shot.model_dump_json() != before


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


PinEdit = Literal["pin_shot", "unpin_shots", "set_shot_angle", "mark_shots_reviewed"]


def apply_pin_edit(
    project: EpisodeProject, edit: PinEdit, payload: Mapping[str, Any]
) -> ProgramEditOutcome:
    if edit == "pin_shot":
        cam, also = payload["cam"], payload.get("also", [])
        spans, put_in = pin_spans(project, payload), time_put_in(project, payload)
        pinned = [
            apply_pin_shot(project, cam, start, end, also, put_in=put_in) for start, end in spans
        ]
        return replace(pinned[-1], changed=any(outcome.changed for outcome in pinned))
    if edit == "unpin_shots":
        return apply_unpin_shots(
            project, payload.get("shot_ids"), payload.get("start"), payload.get("end")
        )
    if edit == "set_shot_angle":
        return apply_set_shot_angle(
            project, payload["shot_id"], payload["cam"], payload.get("also", [])
        )
    return apply_mark_shots_reviewed(project, payload.get("shot_ids"))

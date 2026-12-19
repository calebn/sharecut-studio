"""Multicam Program direction and shot-editing service (VID-09 Slice 3).

Orchestrates ``engines.video_director`` over an ``EpisodeProject`` workspace.
Every mutation routes through ``services.document_sync.submit_system_mutation``
(atomic, invariant-checked, undoable). Audio-only projects fail with ``no_video``.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any, Literal, TypeVar

from podcast_mcp.engines import video_director as vd
from podcast_mcp.engines.camera_frame import CONTINUITY_TOL_SEC, PAD_SOURCE_PREFIXES, CameraSpan
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.models import Camera, Director, EpisodeProject, Shot, TimelineComment
from podcast_mcp.models.video import ShotSource
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.timebase import TimelineSec
from podcast_mcp.util.tracks import dialogue_track_ids

ProgramMode = Literal["auto_director", "assisted", "manual"]
ShotLayout = Literal["single", "wide", "split_2up", "grid_3up", "grid_4up", "pip"]

_EPS = 1e-6
_TURN_MERGE_GAP_SEC = 0.35
_T = TypeVar("_T")

_MODES: Mapping[str, tuple[bool, str]] = {
    "auto_director": (True, "v1"),
    "assisted": (True, "assisted"),
    "manual": (False, "manual"),
}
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
        raise _refuse("This project has no video.", code="no_video")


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
    if not d.enabled:
        return "manual"
    return "assisted" if d.ruleset == "assisted" else "auto_director"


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


def _extract_cameras(
    project: EpisodeProject, tl: SessionTimeline, dur: float
) -> tuple[vd.CameraAngle, ...]:
    angles: list[vd.CameraAngle] = []
    for idx, cam in enumerate(project.timeline.cameras):
        synced = _synced(cam)
        avail: tuple[vd.TimeSpan, ...] | None = None
        if synced and dur > _EPS and tl.lane_clip_spans(cam.follows_track_id):
            avail = tuple(
                vd.TimeSpan(sp.timeline_start, sp.timeline_end)
                for sp in tl.camera_spans(cam.id, 0.0, dur)
                if isinstance(sp, CameraSpan)
                and sp.how != "hold"
                and sp.timeline_end > sp.timeline_start + _EPS
            )
        role: vd.CameraRole = "wide" if cam.wide else "speaker"
        angles.append(vd.CameraAngle(cam.id, role, cam.follows_track_id, synced, None, avail, idx))
    return tuple(angles)


def _extract_turns_and_seams(
    project: EpisodeProject, tl: SessionTimeline, dur: float
) -> tuple[tuple[vd.SpeechTurn, ...], tuple[vd.AudioSeam, ...]]:
    if dur <= _EPS:
        return (), ()
    turns: list[vd.SpeechTurn] = []
    seams: list[vd.AudioSeam] = []
    for tid in dialogue_track_ids(project):
        clips = [
            sp
            for sp in sorted(
                tl.lane_clip_spans(tid),
                key=lambda x: (float(x.timeline_start), float(x.timeline_end)),
            )
            if not (sp.clip.source_id and sp.clip.source_id.startswith(PAD_SOURCE_PREFIXES))
            and float(sp.timeline_end) > float(sp.timeline_start) + _EPS
        ]
        for a, b in itertools.pairwise(clips):
            da = float(a.timeline_end) - float(a.source_end)
            db = float(b.timeline_start) - float(b.source_start)
            same = a.clip.source_id == b.clip.source_id and abs(da - db) <= CONTINUITY_TOL_SEC
            seam_t = float(b.timeline_start)
            if not same and 0.0 <= seam_t <= dur:
                seams.append(vd.AudioSeam(seam_t, tid, "cut"))
        words = tl.word_intervals_timeline(
            tid, TimelineSec(0.0), TimelineSec(dur), merge_gap_sec=_TURN_MERGE_GAP_SEC
        )
        if words:
            turns.extend(vd.SpeechTurn(tid, float(s), float(e), float(s)) for s, e in words)
        elif (tr := project.transcript_for_track(tid)) is None or not tr.words:
            for sp in clips:
                t0, t1 = float(sp.timeline_start), min(dur, float(sp.timeline_end))
                turns.append(vd.SpeechTurn(tid, t0, t1, t0))
    return tuple(turns), tuple(seams)


def _comment_overlaps(c: TimelineComment, start: float, end: float) -> bool:
    if c.timeline_spans:
        return any(sp.start < end - _EPS and sp.end > start + _EPS for sp in c.timeline_spans)
    if c.timeline_end is not None and c.timeline_end > c.timeline_start + _EPS:
        return c.timeline_start < end - _EPS and c.timeline_end > start + _EPS
    return start - _EPS <= c.timeline_start < end - _EPS


def _stored_pairs(project: EpisodeProject) -> list[tuple[Shot, vd.DirectorShot]]:
    cmts = project.review.comments
    return [
        (
            sh,
            vd.DirectorShot(
                sh.id,
                sh.start,
                sh.end,
                camera_id=sh.cam,
                origin=sh.source,
                reviewed=sh.reviewed,
                commented=any(_comment_overlaps(c, sh.start, sh.end) for c in cmts),
                reason=sh.reason or "",
            ),
        )
        for sh in sorted(project.timeline.program.shots, key=lambda s: (s.start, s.end))
    ]


def _map_plan(plan: vd.DirectorPlan, kept: Mapping[str, Shot]) -> tuple[list[Shot], int]:
    mapped: list[Shot] = []
    preserved = 0
    for d in plan.shots:
        if d.camera_id is None:
            continue
        if (orig := kept.get(d.shot_id)) is not None:
            preserved += 1
            upd = {"start": d.start_sec, "end": d.end_sec, "cam": d.camera_id}
            mapped.append(orig.model_copy(update=upd))
            continue
        rsn = d.reason or None
        mapped.append(
            Shot(
                id=d.shot_id,
                start=d.start_sec,
                end=d.end_sec,
                cam=d.camera_id,
                source=d.origin,
                reviewed=d.reviewed,
                reason=rsn,
            )
        )
    return mapped, preserved


def _run_plan(
    project: EpisodeProject, seam_sec: float | None, radius_sec: float
) -> tuple[vd.DirectorPlan, Mapping[str, Shot]]:
    dur = round(float(timeline_duration_sec(project)), 6)
    tl = SessionTimeline(project)
    cams = _extract_cameras(project, tl, dur)
    turns, seams = _extract_turns_and_seams(project, tl, dur)
    d = project.timeline.program.director
    cfg = vd.DirectorConfig(
        d.min_shot_sec, d.max_shot_sec, d.interjection_sec, d.lead_in_sec, 0.5, d.recut_window_sec
    )
    pairs = _stored_pairs(project)
    if seam_sec is None:
        locked = [(sh, x) for sh, x in pairs if x.is_locked and x.start_sec < dur - _EPS]
        if not locked:
            plan = vd.direct_episode(
                duration_sec=dur, cameras=cams, turns=turns, seams=seams, config=cfg
            )
            return plan, {}
        dshots, kept, eff_s, eff_r = [x for _, x in locked], {s.id: s for s, _ in locked}, 0.0, dur
    else:
        lo, hi = (
            max(0.0, round(seam_sec - radius_sec, 6)),
            min(dur, round(seam_sec + radius_sec, 6)),
        )
        dshots = [x for _, x in pairs]
        kept = {
            sh.id: sh
            for sh, x in pairs
            if x.start_sec < dur - _EPS
            and (x.is_locked or x.start_sec < lo - _EPS or min(x.end_sec, dur) > hi + _EPS)
        }
        eff_s, eff_r = seam_sec, radius_sec
    return (
        vd.redirect_window(
            dshots,
            seam_sec=eff_s,
            duration_sec=dur,
            cameras=cams,
            turns=turns,
            seams=seams,
            config=cfg,
            window_sec=eff_r,
        ),
        kept,
    )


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
        plan, kept = _run_plan(project, seam, radius)
        mapped, preserved = _map_plan(plan, kept)
        prog = project.timeline.program
        prog.shots = mapped
        if seam is None:
            prog.director.enabled = True
            prog.director.ruleset = "assisted" if prog.director.ruleset == "assisted" else "v1"
        shots, d = _shot_summaries(prog.shots), prog.director
        return DirectProgramResult(
            _program_mode(d),
            d.enabled,
            d.ruleset,
            plan.duration_sec,
            plan.switch_count,
            len(shots),
            preserved,
            plan.skipped_unsynced_camera_ids,
            plan.no_camera_spans,
            shots,
        )

    label = "direct program" if seam is None else f"re-direct program around {seam:.2f}s"
    return _submit(ws, label, "direct_project_program", apply)


def set_program_mode(ws: ProjectWorkspace, *, mode: str) -> ProgramMutationResult:
    """Switch the Program director between ``auto_director``, ``assisted`` and ``manual``."""
    _require_video(ws.project)
    if not isinstance(mode, str) or mode not in _MODES:
        raise _refuse("mode must be one of auto_director, assisted, or manual.")
    enabled, ruleset = _MODES[mode]

    def apply(project: EpisodeProject) -> tuple[str, ...]:
        d = project.timeline.program.director
        d.enabled, d.ruleset = enabled, ruleset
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
    if not raw:
        raise _refuse("Provide at least one director parameter to update.")
    return {
        k: _require_finite(raw[k], k, strict_positive=pos) for k, pos in _PARAM_FIELDS if k in raw
    }


def _updated_director(cur: Director, upd: Mapping[str, float]) -> Director:
    if upd.get("min_shot_sec", cur.min_shot_sec) > upd.get("max_shot_sec", cur.max_shot_sec):
        raise _refuse("min_shot_sec must not exceed max_shot_sec.")
    return cur.model_copy(update=dict(upd))


def set_director_params(
    ws: ProjectWorkspace, *, params: DirectorParamsUpdate | Mapping[str, Any]
) -> ProgramMutationResult:
    """Update one or more stored ``Director`` switch thresholds atomically."""
    _require_video(ws.project)
    updates = _parse_params(params)
    _updated_director(ws.project.timeline.program.director, updates)

    def apply(project: EpisodeProject) -> tuple[str, ...]:
        project.timeline.program.director = _updated_director(
            project.timeline.program.director, updates
        )
        return ()

    return _mutate(ws, "update director params", "set_director_params", apply)


def _resolve_angle(
    project: EpisodeProject,
    *,
    camera_id: str | None,
    layout: str | None,
    fallback_id: str | None = None,
) -> tuple[str, tuple[str, ...], ShotLayout]:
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
        return primary.id, (), resolved
    others = sorted((c for c in synced if c.id != primary.id), key=lambda c: c.wide)
    if len(others) < needed - 1:
        raise _refuse(
            f"Layout {resolved!r} requires {needed} synced cameras; only {1 + len(others)} available.",
            code="insufficient_cameras",
        )
    return primary.id, tuple(c.id for c in others[: needed - 1]), resolved


def _splice_shot(
    shots: Sequence[Shot], span: tuple[float, float], cam: str, also: tuple[str, ...], reason: str
) -> tuple[list[Shot], tuple[str, ...]]:
    lo, hi = span
    taken = {s.id for s in shots}

    def alloc_id() -> str:
        n = 1
        while (cid := f"shot-{n:04d}") in taken:
            n += 1
        taken.add(cid)
        return cid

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
        cam_id, also_ids, resolved = _resolve_angle(project, camera_id=camera_id, layout=layout)
        reason = f"pinned {resolved}" if layout is not None else "pinned"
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
        cam_id, also_ids, resolved = _resolve_angle(
            project, camera_id=camera_id, layout=layout, fallback_id=sh.cam
        )
        sh.cam, sh.also, sh.source = cam_id, list(also_ids), "pinned"
        sh.reason = f"angle {resolved}" if layout is not None else "angle override"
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

"""Auto-frame of every shot by itself: a crop that stands still for each, saved in one step (#6037).

A crop that a person sets pins its shot. One found here doesn't, so the automatic cameras go on
as before, and a pinned shot that has a crop is one that a person framed: it is left alone.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from statistics import median_low
from typing import Any, get_args

from podcast_mcp.engines.models.registry import require_model
from podcast_mcp.engines.models.video_faces import VIDEO_FACES_ASSET, yunet_path
from podcast_mcp.engines.video_face_yunet import Point2D, YuNetSession
from podcast_mcp.engines.video_reframe import (
    NormalizedRect,
    ReframeConfig,
    SampledFrameDetections,
    ShotReframePlan,
    crop_rect_around,
    plan_shot_reframe,
    within_deadband,
)
from podcast_mcp.models import EpisodeProject, load_project
from podcast_mcp.models.video import Aspect, Camera, FrameBox, Shot, camera_name
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._newer_crop import same_crop
from podcast_mcp.services.media._shot_frames import ShotFaces, look_at_shots, plan_reading
from podcast_mcp.services.media._video_export_paths import resolve_frame_box
from podcast_mcp.services.media._video_reframe_sample import FaceDetector
from podcast_mcp.services.media._video_shown_camera import listed
from podcast_mcp.services.media.video_reframe import (
    camera_dimensions,
    find_camera,
    require_video,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import raise_if_cancel_requested, resolve_progress_task
from podcast_mcp.util.text import count_noun

_CANCELLED = "Auto-frame was cancelled. No crop was changed."

Submit = Callable[[Mapping[str, Any]], Mapping[str, Any]]


@dataclass(frozen=True)
class AllShotsFramed:
    """What an auto-frame of all shots did, by the number of shots in the show once it was saved."""

    changed: bool
    aspect: Aspect
    shots: int
    #: Show a crop around a face now, one of their own or their camera's.
    framed: int
    #: Of those, the ones with two people too far apart for the crop.
    one_of_two: int = 0
    pinned: int = 0
    whole: int = 0
    no_face: int = 0
    unreadable: int = 0
    #: Of those, the ones with a crop of their own from before. The rest use their camera's.
    unreadable_own: int = 0
    unreadable_cameras: tuple[str, ...] = ()
    newer: int = 0

    @property
    def summary(self) -> str:
        return " ".join(self._sentences())

    def _sentences(self) -> list[str]:
        if not self.shots:
            return ["There are no shots to frame."]
        of = f"{self.framed} of {count_noun(self.shots, 'shot')}"
        if self.framed == self.shots:
            of = "the only shot" if self.shots == 1 else f"all {self.shots} shots"
        if not self.framed:
            lead = f"Framed no shot in {self.aspect}."
        elif self.changed:
            lead = f"Framed {of} in {self.aspect}."
        else:
            verb = "is" if self.framed == 1 else "are"
            lead = f"Nothing to change: {of} {verb} framed in {self.aspect} already."
        rest = (
            (self.one_of_two, "shows one of two people who don't both fit",
             "show one of two people who don't both fit"),
            (self.pinned, "is pinned and keeps its crop", "are pinned and keep their crops"),
            (self.whole, "shows all of the picture", "show all of the picture"),
            (self.no_face, "shows no clear face, so it uses its camera's crop",
             "show no clear face, so they use their camera's crop"),
            (self.newer, "changed meanwhile, so it stays as it is",
             "changed meanwhile, so they stay as they are"),
        )  # fmt: skip
        lines = [
            f"{count_noun(n, 'shot')} {one if n == 1 else many}." for n, one, many in rest if n
        ]
        if self.unreadable:
            lines.append(
                f"The video of {listed(self.unreadable_cameras)} can't be read for "
                f"{count_noun(self.unreadable, 'shot')}, so {self._unread_shows()}."
            )
        return [lead, *lines]

    def _unread_shows(self) -> str:
        one = self.unreadable == 1
        if not self.unreadable_own:
            return "it uses its camera's crop" if one else "they use their camera's crop"
        if self.unreadable_own == self.unreadable:
            return "it keeps the crop it has" if one else "they keep the crops they have"
        return "they keep the crop they have or use their camera's"

    def to_dict(self) -> Mapping[str, Any]:
        return {
            **asdict(self),
            "unreadable_cameras": list(self.unreadable_cameras),
            "summary": self.summary,
        }


@dataclass(frozen=True)
class SavedShotCrops:
    changed: bool
    #: Shots that are gone, show another camera or got another crop since the faces were looked for.
    newer_shot_ids: tuple[str, ...]


@dataclass
class _Search:
    """The shots to look at, and what was seen of each."""

    aspect: Aspect
    pinned: list[Shot] = field(default_factory=list)
    whole: list[Shot] = field(default_factory=list)
    look: list[Shot] = field(default_factory=list)
    seen: dict[str, list[SampledFrameDetections]] = field(default_factory=dict)
    missing: frozenset[str] = frozenset()

    def readable(self, shot: Shot) -> bool:
        return shot.id not in self.missing and shot.id in self.seen


@dataclass(frozen=True)
class _Found:
    """The crops of one camera's shots; None for the camera's own."""

    crops: dict[str, FrameBox | None]
    no_face: frozenset[str]
    one_of_two: frozenset[str]
    #: A crop for the camera, which had none.
    camera_crop: FrameBox | None
    #: What the camera shows once that is saved.
    camera_shows: FrameBox


def _framed_by_hand(shot: Shot, aspect: Aspect) -> bool:
    """A crop that a person sets pins the shot. One that was found here doesn't."""
    return shot.source == "pinned" and aspect in (shot.framing or {})


def _shots_of(project: EpisodeProject, aspect: Aspect, camera_id: str | None) -> _Search:
    cameras = {camera.id: camera for camera in project.timeline.cameras}
    search = _Search(aspect)
    for shot in sorted(project.timeline.program.shots, key=lambda s: (s.start, s.end)):
        if shot.cam not in cameras or camera_id not in (None, shot.cam):
            continue
        shown = resolve_frame_box(shot.framing, aspect, cameras[shot.cam])
        if shown is not None and shown.whole:
            search.whole.append(shot)
        elif _framed_by_hand(shot, aspect):
            search.pinned.append(shot)
        else:
            search.look.append(shot)
    return search


def _look(
    ws: ProjectWorkspace,
    search: _Search,
    detect: FaceDetector,
    cancel_check: Callable[[], bool] | None,
) -> None:
    plan = plan_reading(ws, search.look)
    search.missing = plan.missing
    names = {c.id: camera_name(c, ws.project.timeline.cameras) for c in ws.project.timeline.cameras}
    camera_of = {shot.id: names[shot.cam] for shot in search.look}

    def check() -> None:
        raise_if_cancel_requested(cancel_check, _CANCELLED)

    with resolve_progress_task(
        "video_frame", "Auto-frame all shots", total=len(search.look) or None
    ) as task:
        # A shot can be in two files. It counts once, and one without a picture right away.
        search.seen = {shot.id: [] for shot in search.look if shot.id not in plan.missing}
        waiting = {part.shot_id for stretch in plan.stretches for part in stretch.parts}
        task.message("Looking for faces")
        task.advance_to(len(search.look) - len(waiting))

        def on_seen(faces: Sequence[ShotFaces]) -> None:
            check()
            for shot in faces:
                search.seen[shot.shot_id].extend(shot.frames)
                waiting.discard(shot.shot_id)
            if faces:
                task.message(f"Looking for faces in {camera_of[faces[-1].shot_id]}")
            task.advance_to(len(search.look) - len(waiting))

        look_at_shots(plan.stretches, detect, check=check, on_seen=on_seen)
        check()
    # Every file gives at least one frame of what it shows, so none means that it can't be read.
    read_from = {part.shot_id for stretch in plan.stretches for part in stretch.parts}
    for shot_id in read_from:
        if not search.seen[shot_id]:
            del search.seen[shot_id]


def _box(aspect: Aspect, crop: NormalizedRect, zoom: float) -> FrameBox:
    return FrameBox(
        aspect=aspect, cx=round(crop.center_x, 6), cy=round(crop.center_y, 6), zoom=zoom
    )


def _frame_camera(project: EpisodeProject, camera: Camera, search: _Search) -> _Found:
    """The crops for the shots of one camera that were looked at."""
    aspect = search.aspect
    shots = [s for s in search.look if s.cam == camera.id and search.readable(s)]
    by_hand = [s for s in search.pinned if s.cam == camera.id]
    width, height = camera_dimensions(project, camera)
    own = camera.crop_for(aspect)
    zoom = 1.0 if own is None else own.zoom
    usual = ReframeConfig()
    cfg = replace(
        usual, zoom=zoom, deadband_x=usual.deadband_x / zoom, deadband_y=usual.deadband_y / zoom
    )

    def around(x: float, y: float) -> NormalizedRect:
        return crop_rect_around(width, height, aspect, Point2D(x, y), zoom=zoom)

    plans: dict[str, ShotReframePlan] = {
        shot.id: plan_shot_reframe(
            search.seen[shot.id], src_width=width, src_height=height, aspect=aspect, config=cfg
        )
        for shot in shots
    }
    faces = {shot_id: plan for shot_id, plan in plans.items() if plan.source == "face"}
    of_camera = around(0.5, 0.5) if own is None else around(own.cx, own.cy)
    camera_crop = None
    if own is None and faces:
        # Where someone sits, not halfway between two seats. New shots, a grid and shots without a
        # face look there too. A pin keeps what it gets now and is not looked at again, so it counts
        # only without others: the next run then finds the same place.
        pins = {shot.id for shot in shots if shot.source == "pinned"}
        crops = [plan.crop for shot_id, plan in faces.items() if shot_id not in pins]
        crops = crops or [plan.crop for plan in faces.values()]
        mostly = around(
            median_low([c.center_x for c in crops]), median_low([c.center_y for c in crops])
        )
        if not within_deadband(mostly, of_camera, cfg):
            of_camera, camera_crop = mostly, _box(aspect, mostly, zoom)

    found: dict[str, FrameBox | None] = {}
    last = of_camera
    for shot in sorted([*shots, *by_hand], key=lambda s: (s.start, s.end)):
        if shot.id not in plans:
            box = (shot.framing or {})[aspect]
            last = around(box.cx, box.cy) if box.zoom == zoom else last
            continue
        plan = plans[shot.id]
        crop = plan.crop
        if plan.source != "face" or within_deadband(crop, of_camera, cfg):
            found[shot.id] = None
            continue
        # The same crop again rather than one a little beside it, so that the picture holds still.
        last = last if within_deadband(crop, last, cfg) else crop
        found[shot.id] = _box(aspect, last, zoom)
    return _Found(
        crops=found,
        no_face=frozenset(plans.keys() - faces.keys()),
        one_of_two=frozenset(i for i, plan in faces.items() if plan.split_recommended),
        camera_crop=camera_crop,
        camera_shows=camera_crop or own or FrameBox(aspect=aspect),
    )


def _shown(shot: Shot, aspect: Aspect, camera: Camera) -> FrameBox:
    box = resolve_frame_box(shot.framing, aspect, camera) or FrameBox(aspect=aspect)
    # A camera without a crop for the shape lends the center of another one's.
    return box.model_copy(update={"aspect": aspect})


def _payload(
    project: EpisodeProject, search: _Search, found: Mapping[str, _Found]
) -> Mapping[str, Any] | None:
    """The ``AutoFrameShots`` fields that save the crops, or None when all are there already."""
    aspect = search.aspect
    cameras = {camera.id: camera for camera in project.timeline.cameras}
    rows = [
        {
            "shot_id": shot.id,
            "camera_id": shot.cam,
            "framing": wanted and wanted.model_dump(),
            "instead_of": _shown(shot, aspect, cameras[shot.cam]).model_dump(),
        }
        for shot in search.look
        if shot.cam in found and shot.id in found[shot.cam].crops
        for wanted in (found[shot.cam].crops[shot.id],)
        if wanted != (shot.framing or {}).get(aspect)
    ]
    of_cameras = [
        {"camera_id": camera_id, "framing": crops.camera_crop.model_dump()}
        for camera_id, crops in found.items()
        if crops.camera_crop is not None
    ]
    if not rows and not of_cameras:
        return None
    return {"aspect": aspect, "shots": rows, "cameras": of_cameras}


def check_frame_all_shots(ws: ProjectWorkspace, *, aspect: str, camera_id: str | None) -> None:
    """Refuse at once what can't be framed, or without the face finder, before minutes of work."""
    require_video(ws.project)
    if aspect not in get_args(Aspect):
        raise CodedValueError("aspect must be 16:9, 9:16 or 1:1.", code="invalid_aspect_ratio")
    if camera_id is not None:
        find_camera(ws.project, camera_id)
    require_model(VIDEO_FACES_ASSET)


def frame_all_shots(
    ws: ProjectWorkspace,
    submit: Submit,
    *,
    aspect: Aspect = "9:16",
    camera_id: str | None = None,
    cancel_check: Callable[[], bool] | None = None,
    face_detector: FaceDetector | None = None,
) -> AllShotsFramed:
    """Look at every shot, of one camera or of all, and save the crops around the faces at once.

    *submit* sends the ``AutoFrameShots`` payload. Until then nothing is saved, so a cancel
    leaves the show as it was.
    """
    if face_detector is None:
        check_frame_all_shots(ws, aspect=aspect, camera_id=camera_id)
        face_detector = YuNetSession(yunet_path()).detect_bgr
    project = ws.project
    search = _shots_of(project, aspect, camera_id)
    _look(ws, search, face_detector, cancel_check)
    found = {
        camera.id: _frame_camera(project, camera, search)
        for camera in project.timeline.cameras
        if any(s.cam == camera.id and search.readable(s) for s in search.look)
    }
    payload = _payload(project, search, found)
    raise_if_cancel_requested(cancel_check, _CANCELLED)
    reply: Mapping[str, Any] = {} if payload is None else submit(payload)
    # Someone can have edited the show meanwhile, so what counts is what is there now.
    return _counted(
        load_project(ws.path), search, found, camera_id, changed=bool(reply.get("changed"))
    )


def _counted(
    project: EpisodeProject,
    search: _Search,
    found: Mapping[str, _Found],
    camera_id: str | None,
    *,
    changed: bool,
) -> AllShotsFramed:
    aspect = search.aspect
    everyone = project.timeline.cameras
    cameras = {camera.id: camera for camera in everyone}
    looked = {shot.id: shot for shot in search.look}
    now = _shots_of(project, aspect, camera_id)

    def outcome(shot: Shot) -> str:
        before, own = looked.get(shot.id), (shot.framing or {}).get(aspect)
        if before is None or before.cam != shot.cam:
            return "pinned" if _framed_by_hand(shot, aspect) else "newer"
        if not search.readable(before):
            return "unreadable" if own == (before.framing or {}).get(aspect) else "newer"
        crops = found[shot.cam]
        if shot.id in crops.no_face:
            return "no_face" if own is None else "newer"
        wanted = crops.crops[shot.id] or crops.camera_shows
        return "framed" if same_crop(_shown(shot, aspect, cameras[shot.cam]), wanted) else "newer"

    outcomes = {shot.id: outcome(shot) for shot in (*now.pinned, *now.look)}
    count = Counter(outcomes.values())
    unread = [s for s in (*now.pinned, *now.look) if outcomes[s.id] == "unreadable"]
    unread_ids = {shot.cam for shot in unread}
    return AllShotsFramed(
        changed=changed,
        aspect=aspect,
        shots=len(outcomes) + len(now.whole),
        framed=count["framed"],
        one_of_two=sum(
            outcomes.get(i) == "framed" for crops in found.values() for i in crops.one_of_two
        ),
        pinned=count["pinned"],
        whole=len(now.whole),
        no_face=count["no_face"],
        unreadable=len(unread),
        unreadable_own=sum(aspect in (shot.framing or {}) for shot in unread),
        unreadable_cameras=tuple(camera_name(c, everyone) for c in everyone if c.id in unread_ids),
        newer=count["newer"],
    )


def _still_shown(shot: Shot | None, camera: Camera | None, row: Mapping[str, Any]) -> bool:
    if shot is None or camera is None or shot.cam != row["camera_id"]:
        return False
    before = FrameBox.model_validate(row["instead_of"])
    # Someone can have set the very crop that its camera lent it.
    return not _framed_by_hand(shot, before.aspect) and same_crop(
        _shown(shot, before.aspect, camera), before
    )


def apply_auto_frame_shots(project: EpisodeProject, payload: Mapping[str, Any]) -> SavedShotCrops:
    """Save the crops of an ``AutoFrameShots`` payload, each only where the one it was found over
    still shows.

    A shot is not pinned by it. Without a ``framing`` it uses its camera's crop.
    """
    aspect: Aspect = payload["aspect"]
    shots, cameras = payload.get("shots", ()), payload.get("cameras", ())
    require_video(project)
    by_id = {camera.id: camera for camera in project.timeline.cameras}
    there = {shot.id: shot for shot in project.timeline.program.shots}
    # Checked first, since a crop for a camera changes what its shots show.
    good = [
        row
        for row in shots
        if _still_shown(there.get(row["shot_id"]), by_id.get(row["camera_id"]), row)
    ]
    changed = False
    for row in cameras:
        camera = by_id.get(row["camera_id"])
        if camera is not None and camera.crop_for(aspect) is None:
            camera.framing = {
                **(camera.framing or {}),
                aspect: FrameBox.model_validate(row["framing"]),
            }
            changed = True
    for row in good:
        shot = there[row["shot_id"]]
        framing = {k: v for k, v in (shot.framing or {}).items() if k != aspect}
        if row.get("framing") is not None:
            framing[aspect] = FrameBox.model_validate(row["framing"])
        changed = changed or framing != (shot.framing or {})
        shot.framing = framing or None
    saved = {row["shot_id"] for row in good}
    newer = tuple(row["shot_id"] for row in shots if row["shot_id"] not in saved)
    return SavedShotCrops(changed, newer)


def frame_all_shots_job(
    ws: ProjectWorkspace,
    *,
    aspect: Aspect,
    camera_id: str | None,
    cancel_check: Callable[[], bool] | None,
) -> AllShotsFramed:
    """:func:`frame_all_shots` as a job of Studio, which writes as the app and not as a person."""
    from podcast_mcp.services.document_sync import SystemHistorySpec, submit_system_mutation

    def submit(payload: Mapping[str, Any]) -> Mapping[str, Any]:
        saved = submit_system_mutation(
            ws,
            "auto-frame shots",
            lambda project: apply_auto_frame_shots(project, payload),
            mode="mutate",
            client_id="system:video_frame",
            projection="full",
            history=SystemHistorySpec(
                before="before auto-frame shots",
                after="after auto-frame shots",
                operation="auto_frame_shots",
                params={"aspect": aspect, "shots": len(payload["shots"])},
            ),
        )
        return asdict(saved)

    return frame_all_shots(
        ws, submit, aspect=aspect, camera_id=camera_id, cancel_check=cancel_check
    )

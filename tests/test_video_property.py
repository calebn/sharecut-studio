from __future__ import annotations

import os
import random
from collections import Counter
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from fractions import Fraction
from functools import partial
from math import ceil, floor
from pathlib import Path
from typing import TypeVar, get_args

import pytest
from tests.video_fixtures import (
    BEEP_LEN_SEC,
    EDGE_MARGIN_SEC,
    SYNC_ERROR_SEC,
    TALK_SEC,
    UNSYNCED_CAMERA,
    CameraTruth,
    Flash,
    LeadAudio,
    Rig,
    lane_clip,
    talk_project,
)
from tests.video_rig_program import (
    after_cut,
    after_insert,
    after_replace,
    assert_spans,
    overlay_spans,
    remapped,
)

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.comment_remap import remap_review_anchors_for_replace
from podcast_mcp.edits.cut_application import (
    TimelineCut,
    apply_timeline_cut,
    apply_trim,
)
from podcast_mcp.edits.program_direct import ShotReason, direct_full, locks
from podcast_mcp.edits.program_remap import _SLIVER, move_project_program
from podcast_mcp.edits.ripple import RippleRemoval, TrackExtent, plan_trim
from podcast_mcp.edits.timeline_moves import Swapped
from podcast_mcp.edits.timeline_ops import insert_gap, move_segment, split_clips_at
from podcast_mcp.engines.camera_frame import CameraFrame, CameraSpan, Hole
from podcast_mcp.engines.clips_ops import update_timeline_duration
from podcast_mcp.engines.mute_regions import add_source_mute
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.engines.video_plan import TICK_HZ, RenderPlan, build_render_plan, sample_at
from podcast_mcp.models import (
    Clip,
    CutIntent,
    EditMode,
    EpisodeProject,
    MediaStorage,
    Program,
    Shot,
    TimelineComment,
    save_project,
)
from podcast_mcp.models.project_format import apply_editable_snapshot, snapshot_editable_state
from podcast_mcp.models.timeline import ClipMuteRegion
from podcast_mcp.models.video import ProgramOutput
from podcast_mcp.project.invariants import project_invariant_violations
from podcast_mcp.project.object_store import MemoryObjects
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.util.coded_error import CodedValueError
from ripple_helpers import ripple_cut

_T = TypeVar("_T")
SEQUENCES = int(os.environ.get("PODCAST_VIDEO_PROPERTY_SEQUENCES", "300"))
SEEDS_PER_CHUNK = 50
SLOW_ENABLED = os.environ.get("PODCAST_VIDEO_PROPERTY_SLOW") == "1"
ONLY_SEED = os.environ.get("PODCAST_VIDEO_PROPERTY_SEED")
HOLD_LIMIT_SEC = 0.5
LIMIT_BAND_SEC = 0.05
HOLD_PROBE_SEC = 0.4
GAP_PROBE_SEC = 0.6
SLOW_SEQUENCES = 10_000
SLOW_SEEDS_PER_CHUNK = 100
MAX_OPS = 12
OUTPUT_FPS = (30000, 1001)
OUTPUT_FRAME_SEC = OUTPUT_FPS[1] / OUTPUT_FPS[0]
SAMPLE_PER_CLIP = 2
EDGE_ONSETS_PER_CLIP = 2
MAX_ONSETS_PER_SEQUENCE = 120
HOLE_LENGTHS = (0.3, HOLD_PROBE_SEC, 0.5, GAP_PROBE_SEC, 0.8, 2.0, 5.0)
CUT_LENGTHS = (0.2, HOLD_PROBE_SEC, 0.5, GAP_PROBE_SEC, 0.8, 1.5, 3.0, 6.0)
GEOMETRY_EPS = 1e-6
MOVE_SPLITS = 3
FLOORS_PER_SEQUENCE = {
    "heard": 25.0,
    "muted": 4.0,
    "hole_continuity": 1.0,
    "hold": 1.2,
    "long_gap": 10.0,
    "seam": 7.0,
    "seam_flag": 6.0,
    "hold_below_limit": 0.3,
    "gap_above_limit": 0.3,
    "overlay_cases": 6.0,
    "output_frame": 30.0,
    "unsynced": 15.0,
    "constant_shift": 2.0,
}
OP_WEIGHTS = {
    "cut": 3,
    "gap": 3,
    "pad": 3,
    "insert": 2,
    "trim": 3,
    "move": 1,
    "split": 2,
    "mute_region": 2,
    "mute_track": 1,
    "hop": 1,
}
PROGRAM_UNCHANGED_OPS = frozenset({"gap", "split", "mute_region", "mute_track", "hop"})
PROGRAM_NOT_REMAPPED_OPS = frozenset({"move", "trim"})
REFUSALS = (CodedValueError,)


@dataclass(frozen=True)
class Op:
    kind: str
    u: tuple[float, float, float, float]

    def __str__(self) -> str:
        return f"{self.kind}{tuple(round(x, 4) for x in self.u)}"


@dataclass(frozen=True)
class Applied:
    cut: tuple[float, float] | None = None
    insert: tuple[float, float] | None = None
    refused: bool = False


def random_ops(seed: int) -> list[Op]:
    rng = random.Random(seed * 7919 + 17)
    kinds = [k for k, w in OP_WEIGHTS.items() for _ in range(w)]
    count = rng.randint(1, MAX_OPS)
    return [
        Op(rng.choice(kinds), (rng.random(), rng.random(), rng.random(), rng.random()))
        for _ in range(count)
    ]


def track_ids(project: EpisodeProject) -> list[str]:
    return [t.id for t in project.timeline.tracks]


def pick(items: Sequence[_T], u: float) -> _T:
    return items[min(int(u * len(items)), len(items) - 1)]


def timeline_clips(project: EpisodeProject, track_id: str) -> list[Clip]:
    return sorted(
        (c for c in project.timeline.clips if c.track_id == track_id),
        key=lambda c: c.timeline_start,
    )


def is_pad(clip: Clip) -> bool:
    return (clip.source_id or "").startswith("room-tone-")


def cut_range(project: EpisodeProject, op: Op, lengths: tuple[float, ...]) -> tuple[float, float]:
    length = pick(lengths, op.u[1])
    duration = project.timeline.duration_sec or 0.0
    start = round(op.u[2] * max(duration - length - 0.01, 0.0), 3)
    return start, round(start + length, 3)


def run_cut(project: EpisodeProject, track_id: str, span: tuple[float, float], mode: EditMode):
    removal = RippleRemoval.of([TrackExtent(track_id, *span)])
    return apply_timeline_cut(
        project,
        TimelineCut(removal, mode),
        application_intent=CutIntent.HUMAN_BOUNDARIES,
        params={},
        defaults=load_defaults(),
    )


def lay_pad(rig: Rig, op: Op, at: float, length: float, serial: int) -> None:
    project = rig.project
    own = op.u[3] > 0.85
    for tid in track_ids(project):
        source_id = f"room-tone-{tid}"
        start = 0.0
        if own:
            lead = rig.leads_of(tid)[0]
            source_id = lead.source_id
            start = round(op.u[0] * max(lead.duration - length - 1.0, 0.0), 3)
        project.timeline.clips.append(
            lane_clip(
                f"pad-{serial}-{tid}",
                at,
                start,
                start + length,
                track_id=tid,
                source_id=source_id,
            )
        )
    update_timeline_duration(project)


def apply_pad(rig: Rig, op: Op, serial: int) -> Applied:
    project = rig.project
    tid = pick(track_ids(project), op.u[0])
    span = cut_range(project, op, CUT_LENGTHS)
    equal = op.u[3] < 0.5
    pad = round(span[1] - span[0] if equal else 0.1 + op.u[3] * 2.0, 3)
    run_cut(project, tid, span, EditMode.RIPPLE)
    insert_gap(project, span[0], pad, defaults=load_defaults(), shift_anchors=True)
    lay_pad(rig, op, span[0], pad, serial)
    return Applied(cut=span, insert=(span[0], pad))


def apply_trim_op(project: EpisodeProject, op: Op) -> Applied:
    clips = [c for c in project.timeline.clips if not is_pad(c)]
    clip = pick(sorted(clips, key=lambda c: (c.track_id, c.timeline_start)), op.u[0])
    edge = "in" if op.u[1] < 0.5 else "out"
    span = clip.source_end - clip.source_start
    base = clip.source_start if edge == "in" else clip.source_end
    target = round(base + (op.u[2] - 0.45) * min(span, 4.0), 3)
    mode = EditMode.RIPPLE if op.u[3] < 0.6 else EditMode.GAP
    plan = plan_trim(project, clip.id, edge, target, mode)
    if plan.unchanged:
        return Applied(refused=True)
    apply_trim(
        project, plan, application_intent=CutIntent.HUMAN_BOUNDARIES, defaults=load_defaults()
    )
    return Applied()


def apply_mute_region(project: EpisodeProject, op: Op) -> Applied:
    clips = [c for c in project.timeline.clips if not is_pad(c)]
    clip = pick(sorted(clips, key=lambda c: (c.track_id, c.timeline_start)), op.u[0])
    length = min(0.2 + op.u[1] * 3.0, clip.source_end - clip.source_start)
    start = clip.source_start + op.u[2] * (clip.source_end - clip.source_start - length)
    region = ClipMuteRegion(start_s=round(start, 3), end_s=round(start + length, 3))
    return Applied(refused=not add_source_mute(clip, region))


def apply_move(project: EpisodeProject, op: Op) -> Applied:
    duration = project.timeline.duration_sec or 0.0
    length = 0.5 + op.u[1] * 7.5
    start = round(op.u[0] * max(duration - length - 0.01, 0.0), 3)
    destination = round(op.u[2] * duration, 3)
    move_segment(project, start, round(start + length, 3), destination, defaults=load_defaults())
    return Applied(cut=(start, round(start + length, 3)))


def apply_op(rig: Rig, op: Op, serial: int) -> Applied:
    project = rig.project
    duration = project.timeline.duration_sec or 0.0
    if op.kind in ("cut", "gap"):
        tid = pick(track_ids(project), op.u[0])
        mode = EditMode.RIPPLE if op.kind == "cut" else EditMode.GAP
        lengths = CUT_LENGTHS if op.kind == "cut" else HOLE_LENGTHS
        span = cut_range(project, op, lengths)
        run_cut(project, tid, span, mode)
        return Applied(cut=span if mode is EditMode.RIPPLE else None)
    if op.kind == "pad":
        return apply_pad(rig, op, serial)
    if op.kind == "insert":
        at, length = round(op.u[0] * duration, 3), round(0.2 + op.u[1] * 3.0, 3)
        insert_gap(project, at, length, defaults=load_defaults(), shift_anchors=True)
        return Applied(insert=(at, length))
    if op.kind == "trim":
        return apply_trim_op(project, op)
    if op.kind == "move":
        return apply_move(project, op)
    if op.kind == "split":
        split_clips_at(project, round(op.u[0] * duration, 3), None, defaults=load_defaults())
        return Applied()
    if op.kind == "mute_region":
        return apply_mute_region(project, op)
    pick(project.timeline.tracks, op.u[0]).muted = True
    return Applied()


def program_shots(project: EpisodeProject) -> dict[str, tuple[float, float, str, str]]:
    return {s.id: (s.start, s.end, s.cam, s.source) for s in project.timeline.program.shots}


def overhang(shots: dict[str, tuple[float, float, str, str]], duration: float) -> float:
    return max([e - duration for _, e, _, _ in shots.values()] + [0.0])


def expected_overlays(
    before: dict[str, tuple[float, float]], op: Op, applied: Applied
) -> dict[str, tuple[float, float]] | None:
    if op.kind in PROGRAM_NOT_REMAPPED_OPS:
        return None
    expected = before
    if applied.cut is not None and not applied.refused:
        lo, hi = applied.cut
        expected = remapped(expected, lambda span: after_cut(span, lo, hi))
    if applied.insert is not None and not applied.refused:
        at, length = applied.insert
        expected = remapped(expected, lambda span: after_insert(span, at, length))
    return expected


def assert_shots_moved(
    before: dict[str, tuple[float, float, str, str]],
    after: dict[str, tuple[float, float, str, str]],
) -> None:
    """A move splits a shot at each end of the part and where it lands, and loses no picture."""
    assert len(set(after) - set(before)) <= MOVE_SPLITS
    for shown in {shot[2:] for shot in (*before.values(), *after.values())}:
        was, now = (
            sum(end - start for start, end, *rest in shots.values() if tuple(rest) == shown)
            for shots in (before, after)
        )
        assert abs(now - was) <= MOVE_SPLITS * _SLIVER + GEOMETRY_EPS, (shown, was, now)


def assert_program_after(
    before: dict[str, tuple[float, float, str, str]],
    overlays_before: dict[str, tuple[float, float]],
    duration_before: float,
    project: EpisodeProject,
    op: Op,
    applied: Applied,
    counts: Counter[str],
) -> None:
    expected = expected_overlays(overlays_before, op, applied)
    if expected is not None:
        assert_spans(overlay_spans(project), expected, str(op))
        counts["overlay_cases"] += len(expected)
    after = program_shots(project)
    assert not project_invariant_violations(project)
    if op.kind == "move":
        assert_shots_moved(before, after)
    else:
        assert set(after) <= set(before)
    for shot_id in set(after) & set(before):
        assert before[shot_id][2:] == after[shot_id][2:]
    if op.kind in PROGRAM_UNCHANGED_OPS or applied.refused:
        assert after == before
    if op.kind == "insert":
        assert set(after) == set(before)
    if op.kind in ("cut", "pad"):
        assert applied.cut is not None
        dropped = set(before) - set(after)
        lo, hi = applied.cut
        assert all(
            before[i][0] >= lo - GEOMETRY_EPS and before[i][1] <= hi + GEOMETRY_EPS for i in dropped
        )
    if op.kind not in PROGRAM_NOT_REMAPPED_OPS:
        limit = (project.timeline.duration_sec or 0.0) + overhang(before, duration_before)
        assert all(0.0 <= s <= e <= limit + GEOMETRY_EPS for s, e, _, _ in after.values())


def restore_hop(project: EpisodeProject, pair: tuple[tuple[dict, dict], tuple[dict, dict]]) -> None:
    for snap, blobs in pair:
        apply_editable_snapshot(project, snap, MemoryObjects(blobs))


def timeline_state(project: EpisodeProject) -> str:
    return project.timeline.model_dump_json()


@dataclass(frozen=True)
class Piece:
    clip: Clip
    lead: LeadAudio

    @property
    def shift_start(self) -> float:
        return self.clip.timeline_start - self.clip.source_start

    @property
    def shift_end(self) -> float:
        return self.clip.timeline_end - self.clip.source_end


def lane_pieces(rig: Rig, track_id: str) -> list[Piece]:
    pieces = []
    for clip in timeline_clips(rig.project, track_id):
        lead = rig.lead_for(clip)
        if lead is not None and not is_pad(clip):
            pieces.append(Piece(clip, lead))
    return pieces


def cameras_on(rig: Rig, track_id: str) -> list[CameraTruth]:
    return [c for c in rig.cameras.values() if c.track_id == track_id and c.synced]


def frame_distance(truth: CameraTruth, flash: Flash, found: CameraFrame) -> int:
    media = next(m for m in truth.media if m.media_id == found.media_id)
    return abs(media.frames.index_at(found.pts_sec) - flash.index)


def expect_flash(
    truth: CameraTruth, flash: Flash, shown: CameraFrame | Hole, how: str, label: str
) -> bool:
    if flash.margin < EDGE_MARGIN_SEC:
        return False
    if flash.media_id is None:
        assert shown == Hole(truth.camera_id, "outside_media"), (label, shown)
        return False
    assert isinstance(shown, CameraFrame), (label, shown)
    assert shown.how == how, (label, shown)
    assert shown.media_id == flash.media_id, (label, shown, flash)
    assert frame_distance(truth, flash, shown) <= 1, (label, shown, flash)
    assert abs(shown.pts_sec - flash.local_pts) <= SYNC_ERROR_SEC + 2 * GEOMETRY_EPS, (
        label,
        shown,
        flash,
    )
    return True


def heard_onsets(rig: Rig, rng: random.Random) -> list[tuple[Piece, int]]:
    chosen: list[tuple[Piece, int]] = []
    for track_id in track_ids(rig.project):
        for piece in lane_pieces(rig, track_id):
            ks = list(piece.lead.onsets_within(piece.clip.source_start, piece.clip.source_end))
            picks = {*ks[:EDGE_ONSETS_PER_CLIP], *ks[-EDGE_ONSETS_PER_CLIP:]}
            if ks:
                picks.update(rng.choice(ks) for _ in range(SAMPLE_PER_CLIP))
            chosen.extend((piece, k) for k in sorted(picks))
    rng.shuffle(chosen)
    return chosen[:MAX_ONSETS_PER_SEQUENCE]


def covering(rig: Rig, track_id: str, t: float) -> int:
    return sum(
        1
        for p in lane_pieces(rig, track_id)
        if p.clip.timeline_start - GEOMETRY_EPS <= t < p.clip.timeline_end + GEOMETRY_EPS
    )


def is_muted(rig: Rig, piece: Piece, onset: float) -> bool:
    track = rig.project.track_by_id(piece.clip.track_id)
    assert track is not None
    touched = any(
        r.start_s < onset + BEEP_LEN_SEC and onset < r.end_s for r in piece.clip.mute_regions
    )
    return track.muted or touched


def next_boundary(rig: Rig, track_id: str, t: float) -> float:
    edges = [
        e
        for p in lane_pieces(rig, track_id)
        for e in (p.clip.timeline_start, p.clip.timeline_end)
        if e > t + GEOMETRY_EPS
    ]
    return min(edges, default=float("inf"))


def check_onsets(
    rig: Rig,
    st: SessionTimeline,
    plans: dict[str, RenderPlan],
    counts: Counter[str],
    rng: random.Random,
) -> None:
    for piece, k in heard_onsets(rig, rng):
        clip, lead = piece.clip, piece.lead
        onset = lead.onset(k)
        t = clip.source_to_timeline(onset)
        assert t is not None
        if covering(rig, clip.track_id, t) != 1:
            continue
        kind = "muted" if is_muted(rig, piece, onset) else "heard"
        for truth in cameras_on(rig, clip.track_id):
            flash = rig.flash(truth.camera_id, lead, onset)
            shown = st.camera_frame_at(truth.camera_id, t)
            label = f"{kind} {truth.camera_id} {clip.id} onset {k} at {t}"
            if expect_flash(truth, flash, shown, "mapped", label):
                counts[kind] += 1
                check_output_frame(rig, plans[truth.camera_id], truth, flash, t, counts, label)
            check_unsynced(rig, st, plans, t, counts)
            check_picture(rig, st, t, label)


def plan_frame(plan: RenderPlan, n: int) -> tuple[str, float] | None:
    layer = sample_at(plan, n)["layers"][0]
    if "mediaKey" not in layer:
        return None
    return layer["mediaKey"].removeprefix("qfp:"), layer["sourceTick"] / TICK_HZ


def solo_plan(project: EpisodeProject, camera_id: str) -> RenderPlan:
    solo = project.model_copy(deep=True)
    for camera in solo.timeline.cameras:
        for media in camera.media:
            source = solo.source_by_id(media.source_id)
            assert source is not None
            source.storage = MediaStorage(mode="reference", quick_fp=media.id)
    output = ProgramOutput(
        id="solo", aspect="16:9", preset=None, fps_num=OUTPUT_FPS[0], fps_den=OUTPUT_FPS[1]
    )
    end = timeline_duration_sec(solo)
    shot = Shot(id="solo", start=0.0, end=end, cam=camera_id)
    solo.timeline.program = Program(shots=[shot], outputs=[output])
    return build_render_plan(solo, "solo")


def check_output_frame(
    rig: Rig,
    plan: RenderPlan,
    truth: CameraTruth,
    flash: Flash,
    t: float,
    counts: Counter[str],
    label: str,
) -> None:
    n = floor(t * OUTPUT_FPS[0] / OUTPUT_FPS[1])
    hi = (n + 1) * OUTPUT_FRAME_SEC
    if (
        n >= plan.frames
        or next_boundary(rig, truth.track_id, n * OUTPUT_FRAME_SEC) < hi + GEOMETRY_EPS
    ):
        return
    shown = plan_frame(plan, n)
    assert shown is not None, (label, n)
    assert shown[0] == flash.media_id, (label, shown, flash)
    low = flash.local_pts - 1.5 * OUTPUT_FRAME_SEC - 2 * SYNC_ERROR_SEC
    high = flash.local_pts + 0.5 * OUTPUT_FRAME_SEC + 2 * SYNC_ERROR_SEC
    assert low <= shown[1] <= high, (label, shown, flash)
    counts["output_frame"] += 1


def check_unsynced(
    rig: Rig, st: SessionTimeline, plans: dict[str, RenderPlan], t: float, counts: Counter[str]
) -> None:
    if UNSYNCED_CAMERA not in rig.cameras:
        return
    shown = st.camera_frame_at(UNSYNCED_CAMERA, t)
    assert isinstance(shown, Hole), (t, shown)
    plan = plans[UNSYNCED_CAMERA]
    n = min(floor(t * OUTPUT_FPS[0] / OUTPUT_FPS[1]), plan.frames - 1)
    media = {m.media_id for m in rig.cameras[UNSYNCED_CAMERA].media}
    assert all(
        layer.get("mediaKey", "").removeprefix("qfp:") not in media
        for layer in sample_at(plan, n)["layers"]
    ), (t, n)
    counts["unsynced"] += 1


def check_picture(rig: Rig, st: SessionTimeline, t: float, label: str) -> None:
    picture = st.picture_at(t)
    if picture.frame is None:
        assert picture.kind == "no_camera", (label, picture)
        return
    assert picture.camera_id in rig.synced_camera_ids, (label, picture)
    assert picture.camera_id is not None
    assert st.camera_frame_at(picture.camera_id, t) == picture.frame, (label, picture)


def hole_probes(lo: float, hi: float) -> list[float]:
    length = hi - lo
    if length < 4 * GEOMETRY_EPS:
        return []
    return [lo + length / 2, lo + min(0.1, length / 4)]


def check_hole(
    rig: Rig,
    st: SessionTimeline,
    plans: dict[str, RenderPlan],
    truth: CameraTruth,
    before: Piece,
    after: Piece | None,
    counts: Counter[str],
) -> None:
    lo = before.clip.timeline_end
    hi = after.clip.timeline_start if after is not None else lo + 3.0
    if before.clip.timeline_end > hi - 4 * GEOMETRY_EPS:
        return
    equal = (
        after is not None
        and before.lead == after.lead
        and abs(before.shift_end - after.shift_start) <= GEOMETRY_EPS
    )
    length = hi - lo
    for t in hole_probes(lo, hi):
        label = f"hole {truth.camera_id} {lo:.3f}-{hi:.3f} at {t:.3f}"
        shown = st.camera_frame_at(truth.camera_id, t)
        check_picture(rig, st, t, label)
        check_unsynced(rig, st, plans, t, counts)
        if equal:
            flash = rig.flash(truth.camera_id, before.lead, t - before.shift_end)
            if expect_flash(truth, flash, shown, "continuity", label):
                counts["hole_continuity"] += 1
        elif after is None or length > HOLD_LIMIT_SEC + GEOMETRY_EPS:
            assert shown == Hole(truth.camera_id, "long_gap"), (label, shown)
            counts["long_gap"] += 1
            if after is not None and abs(length - GAP_PROBE_SEC) < LIMIT_BAND_SEC:
                counts["gap_above_limit"] += 1
        elif length < HOLD_LIMIT_SEC - GEOMETRY_EPS:
            flash = rig.flash(truth.camera_id, before.lead, before.clip.source_end)
            if expect_flash(truth, flash, shown, "hold", label):
                counts["hold"] += 1
                if abs(length - HOLD_PROBE_SEC) < LIMIT_BAND_SEC:
                    counts["hold_below_limit"] += 1


def check_seam(
    rig: Rig, plan: RenderPlan, truth: CameraTruth, after: Piece, counts: Counter[str]
) -> None:
    seam = after.clip.timeline_start
    n = floor(seam * OUTPUT_FPS[0] / OUTPUT_FPS[1])
    lo, hi = n * OUTPUT_FRAME_SEC, (n + 1) * OUTPUT_FRAME_SEC
    if not lo + 1e-4 < seam < hi - 1e-4:
        return
    on_tick = Fraction(round(Fraction(seam) * TICK_HZ), TICK_HZ)
    first = ceil(on_tick * Fraction(*OUTPUT_FPS) - Fraction(1, 2))
    end = max(hi, seam + 2 * OUTPUT_FRAME_SEC)
    inside = [
        e
        for p in lane_pieces(rig, truth.track_id)
        for e in (p.clip.timeline_start, p.clip.timeline_end)
        if lo - GEOMETRY_EPS < e < end + GEOMETRY_EPS and abs(e - seam) > GEOMETRY_EPS
    ]
    if inside or first >= plan.frames:
        return
    flash = rig.flash(truth.camera_id, after.lead, after.clip.source_start)
    if flash.margin < max(EDGE_MARGIN_SEC, 2 * OUTPUT_FRAME_SEC) or flash.media_id is None:
        return
    shown = plan_frame(plan, first)
    assert shown is not None, (seam, first)
    assert shown[0] == flash.media_id, (seam, shown, flash)
    assert abs(shown[1] - flash.local_pts) <= SYNC_ERROR_SEC + 2 / TICK_HZ, (seam, shown, flash)
    counts["seam"] += 1


def check_seam_flag(
    rig: Rig,
    st: SessionTimeline,
    truth: CameraTruth,
    before: Piece,
    after: Piece,
    counts: Counter[str],
) -> None:
    at = after.clip.timeline_start
    if covering(rig, truth.track_id, at) != 1:
        return
    shown = st.camera_frame_at(truth.camera_id, at)
    if isinstance(shown, CameraFrame):
        assert shown.seam == (not continuous(before, after)), (truth.camera_id, at, shown)
        counts["seam_flag"] += 1


def check_lane(
    rig: Rig,
    st: SessionTimeline,
    plans: dict[str, RenderPlan],
    track_id: str,
    counts: Counter[str],
) -> None:
    pieces = lane_pieces(rig, track_id)
    for truth in cameras_on(rig, track_id):
        first = pieces[0]
        if first.clip.timeline_start > 4 * GEOMETRY_EPS:
            t = first.clip.timeline_start / 2
            assert st.camera_frame_at(truth.camera_id, t) == Hole(truth.camera_id, "no_lead_clip")
        for before, after in zip(pieces, [*pieces[1:], None], strict=True):
            check_hole(rig, st, plans, truth, before, after, counts)
            if after is not None:
                check_seam_flag(rig, st, truth, before, after, counts)
            if after is not None and not continuous(before, after):
                check_seam(rig, plans[truth.camera_id], truth, after, counts)


def continuous(before: Piece, after: Piece) -> bool:
    return before.lead == after.lead and abs(before.shift_end - after.shift_start) <= GEOMETRY_EPS


def check_constant_shift(
    rig: Rig, st: SessionTimeline, rng: random.Random, counts: Counter[str]
) -> None:
    for track_id in track_ids(rig.project):
        for piece in rng.sample(
            lane_pieces(rig, track_id), k=min(4, len(lane_pieces(rig, track_id)))
        ):
            clip = piece.clip
            length = clip.timeline_end - clip.timeline_start
            if length < 0.4:
                continue
            for truth in cameras_on(rig, track_id):
                check_piece_rate(rig, st, truth, piece, counts)


def check_piece_rate(
    rig: Rig, st: SessionTimeline, truth: CameraTruth, piece: Piece, counts: Counter[str]
) -> None:
    clip = piece.clip
    length = clip.timeline_end - clip.timeline_start
    t1, t2 = clip.timeline_start + 0.1 * length, clip.timeline_start + 0.9 * length
    a, b = st.camera_frame_at(truth.camera_id, t1), st.camera_frame_at(truth.camera_id, t2)
    if not (isinstance(a, CameraFrame) and isinstance(b, CameraFrame)):
        return
    if a.media_id != b.media_id:
        return
    source1, source2 = clip.timeline_to_source(t1), clip.timeline_to_source(t2)
    assert source1 is not None
    assert source2 is not None
    lead1, lead2 = source1, source2
    if any(lead1 < at <= lead2 for at, _ in truth.steps):
        return
    drift = 1.0 + truth.drift
    assert abs((b.pts_sec - a.pts_sec) - (lead2 - lead1) * drift) < 1e-6, (truth.camera_id, a, b)
    spans = st.camera_spans(truth.camera_id, t1, t2)
    expected_scale = drift / clip.time_scale
    assert all(abs(s.scale - expected_scale) < 1e-9 for s in spans if isinstance(s, CameraSpan))
    counts["constant_shift"] += 1


def check_final(rig: Rig, rng: random.Random) -> Counter[str]:
    counts: Counter[str] = Counter()
    st = SessionTimeline(rig.project, frozen=True)
    plans = {camera_id: solo_plan(rig.project, camera_id) for camera_id in rig.cameras}
    check_onsets(rig, st, plans, counts, rng)
    for track_id in track_ids(rig.project):
        check_lane(rig, st, plans, track_id, counts)
    check_constant_shift(rig, st, rng, counts)
    return counts


def hop_follows(ops: list[Op], index: int) -> bool:
    return index + 1 < len(ops) and ops[index + 1].kind == "hop"


def run_sequence(seed: int, ops: list[Op]) -> Counter[str]:
    rig = Rig(seed)
    project = rig.project
    pair: tuple[dict, dict] | None = None
    counts: Counter[str] = Counter()
    for serial, op in enumerate(ops):
        before = program_shots(project)
        overlays_before = overlay_spans(project)
        duration_before = project.timeline.duration_sec or 0.0
        if op.kind == "hop":
            applied = Applied()
            if pair is not None:
                state = timeline_state(project)
                restore_hop(project, pair)
                assert timeline_state(project) == state
        else:
            snapshot = snapshot_editable_state(project) if hop_follows(ops, serial) else None
            try:
                applied = apply_op(rig, op, serial)
            except REFUSALS:
                applied = Applied(refused=True)
            if snapshot is not None:
                pair = (snapshot, snapshot_editable_state(project))
        assert_program_after(before, overlays_before, duration_before, project, op, applied, counts)
    counts.update(check_final(rig, random.Random(seed)))
    return counts


def shrink(seed: int, ops: list[Op]) -> list[Op]:
    for n in range(len(ops) + 1):
        try:
            run_sequence(seed, ops[:n])
        except AssertionError:
            return ops[:n]
    return ops


def run_checked(seed: int) -> Counter[str]:
    ops = random_ops(seed)
    try:
        return run_sequence(seed, ops)
    except AssertionError as err:
        minimal = shrink(seed, ops)
        listing = "; ".join(str(op) for op in minimal)
        rerun = f"PODCAST_VIDEO_PROPERTY_SEED={seed} pytest --no-cov tests/test_video_property.py"
        raise AssertionError(
            f"seed {seed}: {err}\nops ({len(minimal)}): {listing}\nrerun: {rerun}"
        ) from err


def run_seeds(seeds: range) -> Counter[str]:
    total: Counter[str] = Counter()
    for seed in seeds:
        total.update(run_checked(seed))
    return total


def assert_floors(total: Counter[str], seeds: int) -> None:
    if ONLY_SEED is not None:
        return
    short = {
        k: (total[k], ceil(f * seeds))
        for k, f in FLOORS_PER_SEQUENCE.items()
        if total[k] < f * seeds
    }
    assert not short, short


def chunks(count: int, size: int) -> list[range]:
    if ONLY_SEED is not None:
        return [range(int(ONLY_SEED), int(ONLY_SEED) + 1)]
    return [range(lo, min(lo + size, count)) for lo in range(0, count, size)]


@pytest.mark.parametrize(
    "seeds", chunks(SEQUENCES, SEEDS_PER_CHUNK), ids=lambda r: f"{r.start}-{r.stop}"
)
def test_random_edits_keep_the_picture_on_the_flash_frame(seeds: range) -> None:
    assert_floors(run_seeds(seeds), len(seeds))


@pytest.mark.slow
@pytest.mark.timeout(3600)
@pytest.mark.skipif(
    not SLOW_ENABLED, reason="set PODCAST_VIDEO_PROPERTY_SLOW=1 to run 10,000 seeds"
)
@pytest.mark.parametrize(
    "seeds", chunks(SLOW_SEQUENCES, SLOW_SEEDS_PER_CHUNK), ids=lambda r: f"{r.start}-{r.stop}"
)
def test_random_edits_slow_lane(seeds: range) -> None:
    assert_floors(run_seeds(seeds), len(seeds))


def rig_state(seed: int) -> tuple[str, list[str]]:
    project = Rig(seed).project
    return project.timeline.model_dump_json(), [s.model_dump_json() for s in project.sources]


def test_the_rig_is_deterministic_per_seed() -> None:
    assert rig_state(11) == rig_state(11)
    assert rig_state(11) != rig_state(12)
    assert Rig(11).project.timeline.program != Program()


def test_replace_remaps_overlays_like_the_oracle() -> None:
    cases = 0
    for seed in range(60):
        rig = Rig(seed)
        rng = random.Random(seed)
        for _ in range(4):
            before = overlay_spans(rig.project)
            lo = round(rng.uniform(0.0, rig.total), 3)
            hi = round(lo + rng.uniform(0.2, 12.0), 3)
            new = round(rng.uniform(0.1, 15.0), 3)
            move_project_program(rig.project, Swapped(lo, hi, new))
            expected = remapped(before, partial(after_replace, lo=lo, hi=hi, new=new))
            assert_spans(overlay_spans(rig.project), expected, (seed, lo, hi, new))
            cases += len(expected)
    assert cases > 200


def _seed_locks(project: EpisodeProject, rng: random.Random) -> None:
    shots = project.timeline.program.shots
    picked = rng.sample(range(len(shots)), 12)
    for n, i in enumerate(picked):
        shot = shots[i].model_copy(update={"cam": "camB" if shots[i].cam == "camA" else "camA"})
        shots[i] = shot
        if n % 3 == 0:
            shots[i] = shot.model_copy(update={"source": "pinned"})
        elif n % 3 == 1:
            shots[i] = shot.model_copy(update={"reviewed": True})
        else:
            mid = (shot.start + shot.end) / 2
            project.review.comments.append(
                TimelineComment(
                    id=f"c-{n}",
                    body="note",
                    author="host",
                    created_at="2026-12-01T00:00:00Z",
                    timeline_start=mid,
                )
            )


def _random_edit(rng: random.Random, total: float) -> Callable[[EpisodeProject], object]:
    at = rng.uniform(5.0, total - 30.0)
    span = rng.uniform(0.2, 6.0)
    kind = rng.choice(("cut", "insert", "replace"))
    if kind == "cut":
        return lambda p: ripple_cut(p, at, at + span, use_inaudible_opt=False)
    if kind == "insert":
        return lambda p: insert_gap(p, at, span, defaults=load_defaults(), shift_anchors=True)
    new = rng.uniform(0.2, 6.0)
    return lambda p: remap_review_anchors_for_replace(p, at, at + span, new)


def _shots_by_id(ws: ProjectWorkspace, ids: Collection[str]) -> dict[str, Shot]:
    return {s.id: s for s in ws.project.timeline.program.shots if s.id in ids}


@pytest.mark.parametrize("seed", range(8))
def test_random_edits_in_auto_mode_keep_locked_shots(tmp_path: Path, seed: int) -> None:
    rng = random.Random(seed)
    project = talk_project([])
    direct_full(project)
    _seed_locks(project, rng)
    spaces: list[ProjectWorkspace] = []
    with write_grant(WriteGrantKind.DISPATCHER):
        for name, enabled in (("auto", True), ("manual", False)):
            twin = project.model_copy(deep=True)
            twin.timeline.program.director.enabled = enabled
            (tmp_path / name).mkdir()
            twin.meta.workspace_dir = str((tmp_path / name).resolve())
            spaces.append(ProjectWorkspace.open(save_project(twin)))
        for step in range(6):
            edit = _random_edit(rng, TALK_SEC)
            for ws in spaces:
                ws.mutate(f"before {step}", f"after {step}", edit)
            auto, manual = spaces
            held = locks(manual.project)
            assert held, (seed, step)
            assert _shots_by_id(auto, held) == _shots_by_id(manual, held), (seed, step)
            shots = auto.project.timeline.program.shots
            reasons = {s.reason for s in shots if s.source == "auto"}
            assert reasons <= set(get_args(ShotReason)), (seed, step, reasons)

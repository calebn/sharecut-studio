"""Pure multicam windowed video director engine (VID-09 Slice 0).

Implements ``docs/video-editing.md`` rules: ``D-video-stored-windowed-director``
(``MIN_SHOT_SEC = 2.0``, ``MAX_SHOT_SEC = 12.0``, ``INTERJECTION_MAX_SEC = 0.8``,
``CUT_LEAD_SEC = 0.120``, ``±12 s`` windowed re-cuts preserving outside, pinned,
reviewed, and commented shots), ``D-video-sync-measured`` (unsynced exclusion),
and ``D-video-picture-rule`` (seam cover, ``<= 0.5 s`` hold vs fallback / slate).
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence
from dataclasses import dataclass, fields, replace
from typing import Literal

from podcast_mcp.util.coded_error import CodedValueError

MIN_SHOT_SEC = 2.0
MAX_SHOT_SEC = 12.0
INTERJECTION_MAX_SEC = 0.8
CUT_LEAD_SEC = 0.120
HOLD_HOLE_MAX_SEC = 0.5
WINDOW_HALF_SEC = 12.0
MIN_SYNC_CONFIDENCE = 3.0

_EPS = 1e-6
_CUTAWAY_SEC = 3.0
_SEAM_PRE_ROLL_SEC = 0.5

CameraRole = Literal["speaker", "wide", "cutaway"]
ShotKind = Literal["camera", "hold", "no_camera"]
ShotOrigin = Literal["auto", "pinned"]
AudioSeamKind = Literal["cut", "pad", "mute"]


def _round_t(value: float) -> float:
    return round(float(value), 6)


def _check(cond: bool, msg: str) -> None:
    if not cond:
        raise CodedValueError(msg, code="invalid_arguments")


def _require_finite(value: float, name: str) -> float:
    _check(
        not isinstance(value, bool) and math.isfinite(value),
        f"{name} must be finite, got {value!r}",
    )
    return float(value)


def _set_attrs(obj: object, **pairs: object) -> None:
    for key, val in pairs.items():
        object.__setattr__(obj, key, val)


def _validate_bounds(
    start_sec: float, end_sec: float, *, strict: bool = False
) -> tuple[float, float]:
    s, e = _require_finite(start_sec, "start_sec"), _require_finite(end_sec, "end_sec")
    _check(s >= 0.0 and (e > s if strict else e >= s), f"invalid bounds [{s!r}, {e!r})")
    return _round_t(s), _round_t(e)


@dataclass(frozen=True)
class TimeSpan:
    """Half-open timeline interval ``[start_sec, end_sec)``."""

    start_sec: float
    end_sec: float

    def __post_init__(self) -> None:
        s, e = _validate_bounds(self.start_sec, self.end_sec)
        _set_attrs(self, start_sec=s, end_sec=e)

    @property
    def duration_sec(self) -> float:
        return _round_t(self.end_sec - self.start_sec)


@dataclass(frozen=True)
class CameraAngle:
    """Candidate camera angle and its measured sync/media availability."""

    camera_id: str
    role: CameraRole = "speaker"
    follows_track_id: str | None = None
    synced: bool = True
    sync_confidence: float | None = None
    available_spans: tuple[TimeSpan, ...] | None = None
    priority: int = 0

    def __post_init__(self) -> None:
        _check(bool(self.camera_id.strip()), "camera_id must be non-empty")
        if self.sync_confidence is not None:
            _require_finite(self.sync_confidence, "sync_confidence")

    def is_synced(self, min_confidence: float = MIN_SYNC_CONFIDENCE) -> bool:
        return self.synced and (
            self.sync_confidence is None or self.sync_confidence >= min_confidence
        )


@dataclass(frozen=True)
class SpeechTurn:
    """Timed dialogue turn on a track used to drive speaker switches."""

    track_id: str
    start_sec: float
    end_sec: float
    first_word_sec: float | None = None
    confidence: float = 1.0

    def __post_init__(self) -> None:
        _check(bool(self.track_id.strip()), "track_id must be non-empty")
        s, e = _validate_bounds(self.start_sec, self.end_sec)
        fw = s if self.first_word_sec is None else _require_finite(self.first_word_sec, "fw")
        _check(fw >= 0.0, f"first_word_sec must be >= 0, got {fw!r}")
        _require_finite(self.confidence, "confidence")
        _set_attrs(self, start_sec=s, end_sec=e, first_word_sec=_round_t(fw))

    @property
    def duration_sec(self) -> float:
        return _round_t(self.end_sec - self.start_sec)


@dataclass(frozen=True)
class AudioSeam:
    """Timeline marker for an edit seam, pad, or mute region."""

    time_sec: float
    track_id: str | None = None
    kind: AudioSeamKind = "cut"

    def __post_init__(self) -> None:
        t = _require_finite(self.time_sec, "time_sec")
        _check(t >= 0.0, f"time_sec must be >= 0, got {t!r}")
        _set_attrs(self, time_sec=_round_t(t))


@dataclass(frozen=True)
class DirectorShot:
    """One contiguous shot on the Program timeline."""

    shot_id: str
    start_sec: float
    end_sec: float
    kind: ShotKind = "camera"
    camera_id: str | None = None
    origin: ShotOrigin = "auto"
    reviewed: bool = False
    commented: bool = False
    held_from_sec: float | None = None
    reason: str = ""

    def __post_init__(self) -> None:
        s, e = _validate_bounds(self.start_sec, self.end_sec, strict=True)
        _check(
            not (self.kind == "no_camera" and self.camera_id is not None),
            "no_camera shot must have camera_id=None",
        )
        _check(
            self.kind == "no_camera" or bool(self.camera_id and self.camera_id.strip()),
            f"{self.kind} shot requires camera_id",
        )
        _set_attrs(self, start_sec=s, end_sec=e)

    @property
    def duration_sec(self) -> float:
        return _round_t(self.end_sec - self.start_sec)

    @property
    def is_locked(self) -> bool:
        return self.origin == "pinned" or self.reviewed or self.commented


@dataclass(frozen=True)
class DirectorConfig:
    """Director switch thresholds and picture-rule bounds."""

    min_shot_sec: float = MIN_SHOT_SEC
    max_shot_sec: float = MAX_SHOT_SEC
    interjection_max_sec: float = INTERJECTION_MAX_SEC
    cut_lead_sec: float = CUT_LEAD_SEC
    hold_hole_max_sec: float = HOLD_HOLE_MAX_SEC
    window_sec: float = WINDOW_HALF_SEC
    min_sync_confidence: float = MIN_SYNC_CONFIDENCE

    def __post_init__(self) -> None:
        for f in fields(self):
            _check(_require_finite(getattr(self, f.name), f.name) >= 0.0, f"{f.name} must be >= 0")
        _check(
            0.0 < self.min_shot_sec <= self.max_shot_sec, "require 0 < min_shot_sec <= max_shot_sec"
        )


@dataclass(frozen=True)
class DirectorPlan:
    """Deterministic Program output for an episode timeline."""

    duration_sec: float
    shots: tuple[DirectorShot, ...]
    switch_count: int
    no_camera_spans: tuple[TimeSpan, ...]
    skipped_unsynced_camera_ids: tuple[str, ...]

    def summary(self) -> str:
        noun = "switch" if self.switch_count == 1 else "switches"
        return f"Director made {self.switch_count} {noun}"


@dataclass(frozen=True)
class _IntentSegment:
    start_sec: float
    end_sec: float
    track_id: str
    camera_id: str | None
    reason: str


@dataclass(frozen=True)
class _Ctx:
    duration_sec: float
    usable: tuple[CameraAngle, ...]
    spans_by_id: dict[str, tuple[TimeSpan, ...] | None]
    skipped: tuple[str, ...]
    config: DirectorConfig


def _merge_spans(spans: Sequence[TimeSpan], dur: float) -> tuple[TimeSpan, ...]:
    ordered = sorted(
        (
            TimeSpan(s, e)
            for sp in spans
            if (e := min(sp.end_sec, dur)) - (s := max(0.0, sp.start_sec)) > _EPS
        ),
        key=lambda x: (x.start_sec, x.end_sec),
    )
    merged: list[TimeSpan] = []
    for sp in ordered:
        if merged and sp.start_sec <= merged[-1].end_sec + _EPS:
            merged[-1] = TimeSpan(merged[-1].start_sec, max(merged[-1].end_sec, sp.end_sec))
        else:
            merged.append(sp)
    return tuple(merged)


def _build_ctx(cameras: Sequence[CameraAngle], duration_sec: float, config: DirectorConfig) -> _Ctx:
    usable: list[CameraAngle] = []
    skipped: list[str] = []
    spans_by_id: dict[str, tuple[TimeSpan, ...] | None] = {}
    seen: set[str] = set()
    for cam in cameras:
        _check(cam.camera_id not in seen, f"Duplicate camera_id: {cam.camera_id!r}")
        seen.add(cam.camera_id)
        if not cam.is_synced(config.min_sync_confidence):
            skipped.append(cam.camera_id)
        else:
            usable.append(cam)
            spans_by_id[cam.camera_id] = (
                None
                if cam.available_spans is None
                else _merge_spans(cam.available_spans, duration_sec)
            )
    usable.sort(key=lambda c: (c.priority, c.camera_id))
    return _Ctx(_round_t(duration_sec), tuple(usable), spans_by_id, tuple(sorted(skipped)), config)


def _has_media(spans: tuple[TimeSpan, ...] | None, a: float, b: float) -> bool:
    return spans is None or any(sp.start_sec - _EPS <= a and b <= sp.end_sec + _EPS for sp in spans)


def _hole_bounds(
    spans: tuple[TimeSpan, ...] | None, t_mid: float, duration_sec: float
) -> tuple[float, float] | None:
    if spans is None:
        return None
    prev_end = 0.0
    for sp in spans:
        if t_mid < sp.start_sec - _EPS:
            return prev_end, sp.start_sec
        if t_mid <= sp.end_sec + _EPS:
            return None
        prev_end = sp.end_sec
    return (prev_end, duration_sec) if t_mid < duration_sec + _EPS else None


def _pick_by_roles(
    usable: Sequence[CameraAngle],
    roles: tuple[CameraRole, ...],
    exclude: str | None = None,
    track_id: str | None = None,
) -> CameraAngle | None:
    return next(
        (
            c
            for r in roles
            for c in usable
            if c.role == r
            and c.camera_id != exclude
            and (track_id is None or c.follows_track_id == track_id)
        ),
        None,
    )


def _pick_available_fallback(
    ctx: _Ctx, pref_track: str | None, a: float, b: float
) -> CameraAngle | None:
    ordered = [c for c in ctx.usable if pref_track is not None and c.follows_track_id == pref_track]
    ordered.extend(
        c for role in ("speaker", "wide", "cutaway") for c in ctx.usable if c.role == role
    )
    return next((c for c in ordered if _has_media(ctx.spans_by_id[c.camera_id], a, b)), None)


def _build_intents(
    ctx: _Ctx, rs: float, re: float, turns: Sequence[SpeechTurn]
) -> list[_IntentSegment]:
    qual = [
        t
        for t in turns
        if t.duration_sec >= ctx.config.interjection_max_sec - _EPS
        and t.end_sec > rs + _EPS
        and t.start_sec < re - _EPS
    ]
    raw: list[tuple[float, float, SpeechTurn]] = []
    for turn in sorted(qual, key=lambda t: (t.start_sec, -t.confidence, t.track_id)):
        fw = turn.start_sec if turn.first_word_sec is None else turn.first_word_sec
        lead = max(0.0, min(ctx.duration_sec, _round_t(fw - ctx.config.cut_lead_sec)))
        s, e = max(rs, min(lead, turn.start_sec)), min(re, turn.end_sec)
        if e - s > _EPS:
            raw.append((s, e, turn))
    if not raw:
        return []
    pts = sorted({_round_t(rs), _round_t(re), *(_round_t(p) for s, e, _ in raw for p in (s, e))})
    out: list[_IntentSegment] = []
    for a, b in itertools.pairwise(pts):
        if b - a <= _EPS:
            continue
        mid = 0.5 * (a + b)
        active = [x for x in raw if x[0] - _EPS <= mid <= x[1] + _EPS]
        if not active:
            continue
        chosen = max(active, key=lambda x: (x[0], x[2].confidence, -len(x[2].track_id)))
        turn = chosen[2]
        cam = _pick_by_roles(ctx.usable, ("speaker", "wide", "cutaway"), track_id=turn.track_id)
        cid = cam.camera_id if cam else None
        rsn = "cut lead 120ms" if chosen[0] < turn.start_sec - _EPS else "primary speaker"
        if (
            out
            and (out[-1].track_id, out[-1].camera_id) == (turn.track_id, cid)
            and _round_t(out[-1].end_sec) == _round_t(a)
        ):
            out[-1] = replace(out[-1], end_sec=b)
        else:
            out.append(_IntentSegment(a, b, turn.track_id, cid, rsn))
    return out


def _build_seam_covers(
    ctx: _Ctx,
    rs: float,
    re: float,
    seams: Sequence[AudioSeam],
    intents: Sequence[_IntentSegment],
    fallback_cam_id: str | None,
) -> list[tuple[float, float, str, str]]:
    cover_len = min(ctx.config.min_shot_sec, re - rs)
    if not ctx.usable or cover_len <= _EPS:
        return []
    covers: list[tuple[float, float, str, str]] = []
    for seam in sorted(seams, key=lambda sm: sm.time_sec):
        if seam.kind != "cut" or seam.time_sec < rs - _EPS or seam.time_sec > re + _EPS:
            continue
        seg = next(
            (s for s in intents if s.start_sec - _EPS <= seam.time_sec <= s.end_sec + _EPS), None
        )
        eff_seg = seg or next(
            (s for s in reversed(intents) if s.end_sec <= seam.time_sec + _EPS), None
        )
        active_cid = eff_seg.camera_id if eff_seg and eff_seg.camera_id else fallback_cam_id
        if seam.track_id is not None and eff_seg is not None and seam.track_id != eff_seg.track_id:
            cam_active = next((c for c in ctx.usable if c.camera_id == active_cid), None)
            if cam_active is None or cam_active.follows_track_id != seam.track_id:
                continue
        c_start = max(rs, _round_t(seam.time_sec - _SEAM_PRE_ROLL_SEC))
        c_end = min(re, _round_t(c_start + cover_len))
        if c_end - c_start < cover_len - _EPS:
            c_start = max(rs, _round_t(c_end - cover_len))
        cover_cam = next(
            (
                c
                for r in ("wide", "cutaway", "speaker")
                for c in ctx.usable
                if c.role == r
                and c.camera_id != active_cid
                and _has_media(ctx.spans_by_id[c.camera_id], c_start, c_end)
            ),
            None,
        )
        if cover_cam is not None and c_end - c_start > _EPS:
            covers.append((c_start, c_end, cover_cam.camera_id, "seam cover"))
    return covers


def _split_long_shot(
    ctx: _Ctx, start_sec: float, end_sec: float, cam_id: str, reason: str
) -> list[tuple[float, float, str, str]]:
    cfg = ctx.config
    out: list[tuple[float, float, str, str]] = []
    cur = start_sec
    while end_sec - cur > cfg.max_shot_sec + _EPS:
        if _round_t(end_sec - cur) < 2.0 * cfg.min_shot_sec - _EPS:
            break
        split_t = min(_round_t(cur + cfg.max_shot_sec), _round_t(end_sec - cfg.min_shot_sec))
        if split_t >= end_sec - _EPS:
            break
        rem_after = _round_t(end_sec - split_t)
        cutaway_len = (
            max(cfg.min_shot_sec, min(_CUTAWAY_SEC, _round_t(rem_after - cfg.min_shot_sec)))
            if rem_after > cfg.max_shot_sec + _EPS
            else rem_after
        )
        cutaway_end = min(end_sec, _round_t(split_t + cutaway_len))
        alt = next(
            (
                c
                for role in ("wide", "cutaway", "speaker")
                for c in ctx.usable
                if c.role == role
                and c.camera_id != cam_id
                and _has_media(ctx.spans_by_id[c.camera_id], split_t, cutaway_end)
            ),
            None,
        )
        if alt is None:
            break
        out.append((cur, split_t, cam_id, reason))
        out.append((split_t, cutaway_end, alt.camera_id, "long shot cutaway"))
        cur = cutaway_end
    if end_sec - cur > _EPS:
        out.append((cur, end_sec, cam_id, reason))
    return out


def _apply_media_and_holes(
    ctx: _Ctx,
    raw_shots: Sequence[tuple[float, float, str, str]],
    rs: float,
    re: float,
    intents: Sequence[_IntentSegment],
) -> list[DirectorShot]:
    if not ctx.usable:
        return [DirectorShot("tmp", rs, re, kind="no_camera", reason="no synced camera media")]
    bounds = {rs, re, *(_round_t(p) for s, e, _, _ in raw_shots for p in (s, e))}
    for spans in ctx.spans_by_id.values():
        if spans:
            bounds.update(
                _round_t(p) for sp in spans for p in (sp.start_sec, sp.end_sec) if rs < p < re
            )
    last_frame: dict[str, float] = {}
    if rs > _EPS:
        for c in ctx.usable:
            spans = ctx.spans_by_id[c.camera_id]
            prior = (
                [rs]
                if spans is None
                else [min(sp.end_sec, rs) for sp in spans if sp.start_sec < rs - _EPS]
            )
            if prior:
                last_frame[c.camera_id] = max(prior)
    emitted: list[DirectorShot] = []
    for a, b in itertools.pairwise(sorted(bounds)):
        if b - a <= _EPS:
            continue
        mid = 0.5 * (a + b)
        chosen = next((x for x in raw_shots if x[0] - _EPS <= mid <= x[1] + _EPS), raw_shots[-1])
        cam_id, reason = chosen[2], chosen[3]
        kind: ShotKind = "camera"
        out_cid: str | None = cam_id
        held: float | None = None
        if _has_media(ctx.spans_by_id[cam_id], a, b):
            last_frame[cam_id] = b
        else:
            hole = _hole_bounds(ctx.spans_by_id[cam_id], mid, ctx.duration_sec)
            hole_len = (hole[1] - hole[0]) if hole is not None else (b - a)
            if cam_id in last_frame and hole_len <= ctx.config.hold_hole_max_sec + _EPS:
                kind, held, reason = "hold", last_frame[cam_id], "hole hold <= 0.5s"
            else:
                pref_track = next(
                    (
                        seg.track_id
                        for seg in intents
                        if seg.start_sec - _EPS <= mid <= seg.end_sec + _EPS
                    ),
                    None,
                )
                fb = _pick_available_fallback(ctx, pref_track, a, b)
                if fb is not None:
                    last_frame[fb.camera_id] = b
                    out_cid, reason = fb.camera_id, "hole fallback"
                else:
                    kind, out_cid, reason = "no_camera", None, "no synced camera media"
        emitted.append(
            DirectorShot(
                "tmp", a, b, kind=kind, camera_id=out_cid, held_from_sec=held, reason=reason
            )
        )
    return emitted


def _direct_interval(
    ctx: _Ctx,
    rs: float,
    re: float,
    turns: Sequence[SpeechTurn],
    seams: Sequence[AudioSeam],
    seed_camera_id: str | None = None,
) -> list[DirectorShot]:
    if re - rs <= _EPS:
        return []
    intents = _build_intents(ctx, rs, re, turns)
    init_cam = next(
        (c for c in ctx.usable if c.camera_id == seed_camera_id), None
    ) or _pick_by_roles(ctx.usable, ("wide", "speaker", "cutaway"))
    if init_cam is None:
        return _apply_media_and_holes(ctx, [], rs, re, intents)
    covers = _build_seam_covers(ctx, rs, re, seams, intents, init_cam.camera_id)

    def _desired_at(t: float, active_cam: str | None, active_reason: str) -> tuple[str, str]:
        horizon = _round_t(t + ctx.config.min_shot_sec)
        for cs, ce, cid, creason in covers:
            hit = cs - _EPS <= t < ce - _EPS or (abs(t - rs) <= _EPS and cs <= rs + _EPS)
            soon = t < cs < horizon - _EPS and ce > cs + _EPS
            if hit or soon:
                return cid, creason
        seg = next((s for s in intents if s.start_sec - _EPS <= t < s.end_sec - _EPS), None)
        if seg is not None:
            return (seg.camera_id or active_cam or init_cam.camera_id), seg.reason
        if active_cam is not None:
            return active_cam, active_reason
        return init_cam.camera_id, (
            "default wide" if init_cam.role == "wide" else "hold primary angle"
        )

    raw_pts = [
        rs,
        re,
        *(p for s in intents for p in (s.start_sec, s.end_sec)),
        *(p for c in covers for p in c[:2]),
    ]
    pts = sorted({_round_t(p) for p in raw_pts if rs - _EPS <= p <= re + _EPS})
    cur_cam, cur_reason = _desired_at(rs, None, "")
    cur_start, switched, idx = rs, [], 0
    while idx < len(pts) - 1:
        t0 = pts[idx]
        t_cam, t_rsn = _desired_at(t0, cur_cam, cur_reason)
        if t_cam != cur_cam:
            if (
                t0 - cur_start >= ctx.config.min_shot_sec - _EPS
                and re - t0 >= ctx.config.min_shot_sec - _EPS
            ):
                if t0 > cur_start + _EPS:
                    switched.append((cur_start, t0, cur_cam, cur_reason))
                cur_cam, cur_reason, cur_start = t_cam, t_rsn, t0
            elif (
                t_rsn == "seam cover"
                and cur_start == rs
                and t0 - rs < 1.0
                and re - rs >= ctx.config.min_shot_sec - _EPS
            ):
                cur_cam, cur_reason = t_cam, t_rsn
            else:
                earliest = _round_t(cur_start + ctx.config.min_shot_sec)
                if (
                    earliest < pts[idx + 1] - _EPS
                    and re - earliest >= ctx.config.min_shot_sec - _EPS
                    and earliest not in pts
                ):
                    pts.insert(idx + 1, earliest)
        idx += 1
    if re - cur_start > _EPS:
        switched.append((cur_start, re, cur_cam, cur_reason))
    split_shots = [
        x for s0, s1, cid, rsn in switched for x in _split_long_shot(ctx, s0, s1, cid, rsn)
    ]
    return _apply_media_and_holes(ctx, split_shots, rs, re, intents)


def _coalesce_shots(
    shots: Sequence[DirectorShot], *, only_touching_tmp: bool = False
) -> list[DirectorShot]:
    out: list[DirectorShot] = []
    for sh in shots:
        if (
            out
            and not out[-1].is_locked
            and not sh.is_locked
            and (not only_touching_tmp or out[-1].shot_id == "tmp" or sh.shot_id == "tmp")
            and (out[-1].kind, out[-1].camera_id, out[-1].reason, out[-1].held_from_sec)
            == (sh.kind, sh.camera_id, sh.reason, sh.held_from_sec)
            and abs(out[-1].end_sec - sh.start_sec) <= _EPS
        ):
            sid = out[-1].shot_id if out[-1].shot_id != "tmp" else sh.shot_id
            out[-1] = replace(out[-1], shot_id=sid, end_sec=sh.end_sec)
        else:
            out.append(sh)
    return out


def _finalize_plan(
    ctx: _Ctx, shots: Sequence[DirectorShot], *, preserve_locked_ids: bool = True
) -> DirectorPlan:
    used = {sh.shot_id for sh in shots if preserve_locked_ids and sh.shot_id != "tmp"}
    numbered: list[DirectorShot] = []
    no_cam: list[TimeSpan] = []
    switches, prev_cam, next_num = 0, None, 1
    for sh in shots:
        if preserve_locked_ids and sh.shot_id != "tmp":
            sid = sh.shot_id
        else:
            while (sid := f"shot-{next_num:04d}") in used:
                next_num += 1
            used.add(sid)
            next_num += 1
        numbered.append(replace(sh, shot_id=sid))
        if sh.kind == "no_camera":
            no_cam.append(TimeSpan(sh.start_sec, sh.end_sec))
            switches += int(prev_cam is not None)
            prev_cam = None
        else:
            switches += int(prev_cam is not None and sh.camera_id != prev_cam)
            prev_cam = sh.camera_id
    return DirectorPlan(ctx.duration_sec, tuple(numbered), switches, tuple(no_cam), ctx.skipped)


def direct_episode(
    *,
    duration_sec: float,
    cameras: Sequence[CameraAngle],
    turns: Sequence[SpeechTurn],
    seams: Sequence[AudioSeam] = (),
    config: DirectorConfig | None = None,
) -> DirectorPlan:
    """Deterministically direct an entire episode timeline ``[0.0, duration_sec)``."""
    dur = _require_finite(duration_sec, "duration_sec")
    _check(dur >= 0.0, f"duration_sec must be >= 0, got {dur!r}")
    ctx = _build_ctx(cameras, dur, config or DirectorConfig())
    if dur <= _EPS:
        return DirectorPlan(0.0, (), 0, (), ctx.skipped)
    return _finalize_plan(
        ctx,
        _coalesce_shots(_direct_interval(ctx, 0.0, dur, turns, seams)),
        preserve_locked_ids=False,
    )


def _subtract_intervals(
    base_start: float, base_end: float, blockers: Sequence[tuple[float, float]]
) -> list[tuple[float, float]]:
    pts = sorted(
        {
            base_start,
            base_end,
            *(max(base_start, min(p, base_end)) for bs, be in blockers for p in (bs, be)),
        }
    )
    return [
        (a, b)
        for a, b in itertools.pairwise(pts)
        if b - a > _EPS and not any(bs - _EPS <= 0.5 * (a + b) <= be + _EPS for bs, be in blockers)
    ]


def redirect_window(
    existing_plan: DirectorPlan | Sequence[DirectorShot],
    *,
    seam_sec: float,
    duration_sec: float,
    cameras: Sequence[CameraAngle],
    turns: Sequence[SpeechTurn],
    seams: Sequence[AudioSeam] = (),
    config: DirectorConfig | None = None,
    window_sec: float | None = None,
) -> DirectorPlan:
    """Re-direct only ``[seam_sec - window_sec, seam_sec + window_sec]`` while keeping outside and locked shots intact."""
    dur, seam_t = (
        _require_finite(duration_sec, "duration_sec"),
        _require_finite(seam_sec, "seam_sec"),
    )
    cfg = config or DirectorConfig()
    half = cfg.window_sec if window_sec is None else _require_finite(window_sec, "window_sec")
    _check(
        dur >= 0.0 and seam_t >= 0.0 and half >= 0.0,
        "duration_sec, seam_sec, and window_sec must be >= 0",
    )
    ctx = _build_ctx(cameras, dur, cfg)
    if dur <= _EPS:
        return DirectorPlan(0.0, (), 0, (), ctx.skipped)
    existing = existing_plan.shots if isinstance(existing_plan, DirectorPlan) else existing_plan
    ws, we = max(0.0, _round_t(seam_t - half)), min(ctx.duration_sec, _round_t(seam_t + half))
    preserved: list[DirectorShot] = []
    for sh in existing:
        if sh.start_sec >= dur - _EPS:
            continue
        sh_end = min(sh.end_sec, ctx.duration_sec)
        if sh.is_locked or sh_end <= ws + _EPS or sh.start_sec >= we - _EPS:
            preserved.append(replace(sh, end_sec=sh_end))
            continue
        if sh.start_sec < ws - _EPS:
            preserved.append(replace(sh, end_sec=ws))
        if sh_end > we + _EPS:
            preserved.append(
                replace(
                    sh,
                    shot_id=sh.shot_id if sh.start_sec >= ws - _EPS else "tmp",
                    start_sec=we,
                    end_sec=sh_end,
                )
            )
    preserved.sort(key=lambda s: (s.start_sec, s.end_sec))
    combined = list(preserved)
    for gs, ge in _subtract_intervals(
        0.0, ctx.duration_sec, [(s.start_sec, s.end_sec) for s in preserved]
    ):
        seed = next(
            (s.camera_id for s in reversed(preserved) if s.end_sec <= gs + _EPS and s.camera_id),
            None,
        )
        combined.extend(
            _coalesce_shots(_direct_interval(ctx, gs, ge, turns, seams, seed_camera_id=seed))
        )
    combined.sort(key=lambda s: (s.start_sec, s.end_sec))
    return _finalize_plan(
        ctx, _coalesce_shots(combined, only_touching_tmp=True), preserve_locked_ids=True
    )

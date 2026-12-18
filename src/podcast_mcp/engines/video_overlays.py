"""Pure video overlays, lower thirds, brand template, and ripple remap engine (VID-18, #6045).

Composes with :mod:`podcast_mcp.engines.video_reframe` for ``broll``, ``still``, and
``lower_third`` overlays: aspect-aware even-aligned layout, deterministic z-order and
fade alpha, CRUD + Phone single-row enforcement, audio-cut ripple remap, and SHA-256 digest.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from typing import Literal

from podcast_mcp.engines.video_reframe import AspectRatio, parse_aspect_ratio
from podcast_mcp.util.coded_error import CodedValueError

OverlayKind = Literal["broll", "still", "lower_third"]
ImageFitMode = Literal["contain", "cover"]
LowerThirdAlign = Literal["left", "center", "right"]
RippleCoordSpace = Literal["sequential", "original"]

DEFAULT_LOWER_THIRD_DURATION_SEC = 4.0
DEFAULT_MIN_OVERLAY_DURATION_SEC = 0.05
PHONE_MAX_OVERLAY_ROWS = 1

_EPS = 1e-9
_HEX_COLOR_RE = re.compile(r"^#(?:[0-9A-Fa-f]{6}|[0-9A-Fa-f]{8})$")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]")
_ID_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")

# aspect -> (width_frac, height_frac, bottom_margin_frac, side_margin_frac)
_LOWER_THIRD_LAYOUT: dict[AspectRatio, tuple[float, float, float, float]] = {
    "16:9": (0.44, 0.11, 0.10, 0.075),
    "9:16": (0.80, 0.09, 0.30, 0.10),
    "1:1": (0.72, 0.11, 0.16, 0.08),
    "4:5": (0.74, 0.10, 0.18, 0.08),
}


def _invalid(message: str) -> CodedValueError:
    return CodedValueError(message, code="invalid_arguments")


def _set_attrs(obj: object, **values: object) -> None:
    for key, val in values.items():
        object.__setattr__(obj, key, val)


def _bool(value: object, name: str) -> bool:
    if not isinstance(value, bool):
        raise _invalid(f"{name} must be a bool, got {value!r}")
    return value


def _flt(value: float, name: str, *, positive: bool = False, max_val: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _invalid(f"{name} must be a finite number, got {value!r}")
    out = float(value)
    if not math.isfinite(out) or (out <= 0.0 if positive else out < 0.0):
        raise _invalid(f"{name} must be finite and {'> 0' if positive else '>= 0'}, got {value!r}")
    if max_val is not None and out > max_val:
        raise _invalid(f"{name} must be <= {max_val}, got {value!r}")
    return 0.0 if out == 0.0 else out


def _int(value: int, name: str, *, minimum: int = 0) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise _invalid(f"{name} must be an integer >= {minimum}, got {value!r}")
    return value


def _txt(value: str, name: str, *, allow_empty: bool = False) -> str:
    if not isinstance(value, str) or _CONTROL_CHARS_RE.search(value):
        raise _invalid(f"{name} must be a string without control characters or line breaks")
    cleaned = value.strip()
    if not allow_empty and not cleaned:
        raise _invalid(f"{name} must be non-empty")
    return cleaned


def _hex(value: str, name: str) -> str:
    if not isinstance(value, str) or not _HEX_COLOR_RE.match(value):
        raise _invalid(f"{name} must be a #RRGGBB or #RRGGBBAA hex color, got {value!r}")
    return value.upper()


@dataclass(frozen=True, slots=True)
class LowerThirdContent:
    """Speaker identity lower-third payload."""

    speaker_id: str
    display_name: str
    subtitle: str = ""
    alignment: LowerThirdAlign = "left"
    fade_in_sec: float = 0.25
    fade_out_sec: float = 0.25

    def __post_init__(self) -> None:
        if self.alignment not in ("left", "center", "right"):
            raise _invalid(f"unsupported lower-third alignment {self.alignment!r}")
        for k in ("speaker_id", "display_name"):
            object.__setattr__(self, k, _txt(getattr(self, k), k))
        object.__setattr__(self, "subtitle", _txt(self.subtitle, "subtitle", allow_empty=True))
        for k in ("fade_in_sec", "fade_out_sec"):
            object.__setattr__(self, k, _flt(getattr(self, k), k))


@dataclass(frozen=True, slots=True)
class MediaOverlayContent:
    """B-roll or still image overlay payload (master audio stays sovereign by default)."""

    asset_id: str
    source_start_sec: float = 0.0
    fit_mode: ImageFitMode = "cover"
    opacity: float = 1.0
    mute_audio: bool = True
    fade_in_sec: float = 0.0
    fade_out_sec: float = 0.0

    def __post_init__(self) -> None:
        if self.fit_mode not in ("contain", "cover"):
            raise _invalid(f"unsupported fit_mode {self.fit_mode!r}")
        _bool(self.mute_audio, "mute_audio")
        object.__setattr__(self, "asset_id", _txt(self.asset_id, "asset_id"))
        op = _flt(self.opacity, "opacity", positive=True, max_val=1.0)
        object.__setattr__(self, "opacity", op)
        for k in ("source_start_sec", "fade_in_sec", "fade_out_sec"):
            object.__setattr__(self, k, _flt(getattr(self, k), k))


@dataclass(frozen=True, slots=True)
class VideoOverlay:
    """One timed overlay placed on an overlay track row."""

    overlay_id: str
    kind: OverlayKind
    row: int
    start_sec: float
    end_sec: float
    content: MediaOverlayContent | LowerThirdContent
    pinned: bool = False
    anchor_source_sec: float | None = None

    def __post_init__(self) -> None:
        oid = _txt(self.overlay_id, "overlay_id")
        if self.kind not in ("broll", "still", "lower_third"):
            raise _invalid(f"unsupported overlay kind {self.kind!r}")
        _int(self.row, "row", minimum=0)
        start, end = (
            _flt(self.start_sec, "start_sec"),
            _flt(self.end_sec, "end_sec"),
        )
        if end <= start:
            raise _invalid(f"end_sec ({end}) must be > start_sec ({start})")
        if self.kind == "lower_third":
            if not isinstance(self.content, LowerThirdContent):
                raise _invalid("lower_third overlay requires LowerThirdContent")
        elif not isinstance(self.content, MediaOverlayContent):
            raise _invalid(f"{self.kind} overlay requires MediaOverlayContent")
        elif self.kind == "still" and self.content.source_start_sec != 0.0:
            raise _invalid("still overlay requires source_start_sec == 0.0")
        _bool(self.pinned, "pinned")
        anchor = (
            None
            if self.anchor_source_sec is None
            else _flt(self.anchor_source_sec, "anchor_source_sec")
        )
        _set_attrs(self, overlay_id=oid, start_sec=start, end_sec=end, anchor_source_sec=anchor)

    @property
    def duration_sec(self) -> float:
        """Overlay duration in timeline seconds."""
        return self.end_sec - self.start_sec


@dataclass(frozen=True, slots=True)
class BrandTemplate:
    """Show-level visual branding for lower thirds and caption styling."""

    name: str = "Default Brand"
    font_family: str = "Inter"
    primary_color: str = "#1D4ED8"
    secondary_color: str = "#0F172A"
    text_color: str = "#FFFFFF"
    background_color: str = "#0F172AE6"
    background_opacity: float = 0.9
    caption_style_preset: str = "clean"
    corner_radius_px: int = 12
    lower_third_duration_sec: float = DEFAULT_LOWER_THIRD_DURATION_SEC

    def __post_init__(self) -> None:
        _int(self.corner_radius_px, "corner_radius_px", minimum=0)
        for a in ("name", "font_family", "caption_style_preset"):
            object.__setattr__(self, a, _txt(getattr(self, a), a))
        for a in ("primary_color", "secondary_color", "text_color", "background_color"):
            object.__setattr__(self, a, _hex(getattr(self, a), a))
        bg = _flt(self.background_opacity, "background_opacity", max_val=1.0)
        dur = _flt(self.lower_third_duration_sec, "lower_third_duration_sec", positive=True)
        _set_attrs(self, background_opacity=bg, lower_third_duration_sec=dur)


@dataclass(frozen=True, slots=True)
class OverlayRect:
    """Even-aligned pixel rectangle strictly inside a target output canvas."""

    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True, slots=True)
class ActiveOverlayRender:
    """Resolved render instruction for one active overlay at timestamp ``t``."""

    overlay: VideoOverlay
    rect: OverlayRect
    alpha: float
    z_index: int


@dataclass(frozen=True, slots=True)
class TimelineCut:
    """Audio timeline deletion ``[start_sec, end_sec)`` to ripple overlays across."""

    start_sec: float
    end_sec: float

    def __post_init__(self) -> None:
        s, e = _flt(self.start_sec, "start_sec"), _flt(self.end_sec, "end_sec")
        if e <= s:
            raise _invalid(f"TimelineCut.end_sec ({e}) must be > start_sec ({s})")
        _set_attrs(self, start_sec=s, end_sec=e)


@dataclass(frozen=True, slots=True)
class TimelineInsert:
    """Audio timeline insertion of ``delta_sec`` seconds at ``at_sec``."""

    at_sec: float
    delta_sec: float

    def __post_init__(self) -> None:
        a, d = _flt(self.at_sec, "at_sec"), _flt(self.delta_sec, "delta_sec", positive=True)
        _set_attrs(self, at_sec=a, delta_sec=d)


TimelineEdit = TimelineCut | TimelineInsert


@dataclass(frozen=True, slots=True)
class RippleResult:
    """Result of remapping overlays across one or more audio timeline edits."""

    overlays: tuple[VideoOverlay, ...]
    removed_ids: tuple[str, ...]


def build_speaker_lower_third(
    speaker_id: str,
    display_name: str,
    subtitle: str = "",
    *,
    start_sec: float,
    template: BrandTemplate | None = None,
    duration_sec: float | None = None,
    overlay_id: str | None = None,
    row: int = 0,
    alignment: LowerThirdAlign = "left",
    fade_sec: float = 0.25,
) -> VideoOverlay:
    """Build a validated speaker lower-third overlay from speaker identity and template."""
    tpl = template if template is not None else BrandTemplate()
    start = _flt(start_sec, "start_sec")
    dur = (
        tpl.lower_third_duration_sec
        if duration_sec is None
        else _flt(duration_sec, "duration_sec", positive=True)
    )
    clean_sp = _txt(speaker_id, "speaker_id")
    slug = _ID_SAFE_RE.sub("-", clean_sp).strip("-") or "speaker"
    oid = (
        f"lt-{slug}-{round(start * 1000)}" if overlay_id is None else _txt(overlay_id, "overlay_id")
    )
    content = LowerThirdContent(clean_sp, display_name, subtitle, alignment, fade_sec, fade_sec)
    return VideoOverlay(oid, "lower_third", row, start, start + dur, content)


def _even(value: float, minimum: int, maximum: int) -> int:
    hi, lo = maximum - (maximum % 2), minimum + (minimum % 2)
    return max(0, hi) if hi < lo else max(lo, min(hi, math.floor(value / 2.0 + 0.5) * 2))


def resolve_overlay_rect(
    kind: OverlayKind,
    *,
    aspect: AspectRatio | str,
    canvas_width: int,
    canvas_height: int,
    fit_mode: ImageFitMode = "cover",
    source_width: int | None = None,
    source_height: int | None = None,
    alignment: LowerThirdAlign = "left",
) -> OverlayRect:
    """Compute an even-aligned pixel rectangle strictly within ``(canvas_width, canvas_height)``."""
    parsed = parse_aspect_ratio(aspect)
    cw, ch = (
        _int(canvas_width, "canvas_width", minimum=2),
        _int(canvas_height, "canvas_height", minimum=2),
    )
    cw_even, ch_even = cw - (cw % 2), ch - (ch % 2)

    if kind == "lower_third":
        if alignment not in ("left", "center", "right"):
            raise _invalid(f"unsupported lower-third alignment {alignment!r}")
        wf, hf, bf, sf = _LOWER_THIRD_LAYOUT[parsed]
        w, h = _even(cw * wf, 2, cw_even), _even(ch * hf, 2, ch_even)
        side, bot = _even(cw * sf, 0, max(0, cw_even - w)), _even(ch * bf, 0, max(0, ch_even - h))
        cx = _even((cw_even - w) / 2.0, 0, max(0, cw_even - w))
        x = (
            side
            if alignment == "left"
            else (cx if alignment == "center" else max(0, cw_even - side - w))
        )
        return OverlayRect(x, max(0, ch_even - bot - h), w, h)

    if kind not in ("broll", "still") or fit_mode not in ("contain", "cover"):
        raise _invalid(f"unsupported overlay layout kind={kind!r} fit_mode={fit_mode!r}")
    if fit_mode == "cover":
        return OverlayRect(0, 0, cw_even, ch_even)
    sw = cw if source_width is None else _int(source_width, "source_width", minimum=1)
    sh = ch if source_height is None else _int(source_height, "source_height", minimum=1)
    scale = min(cw_even / sw, ch_even / sh)
    w, h = _even(sw * scale, 2, cw_even), _even(sh * scale, 2, ch_even)
    cx = _even((cw_even - w) / 2.0, 0, max(0, cw_even - w))
    cy = _even((ch_even - h) / 2.0, 0, max(0, ch_even - h))
    return OverlayRect(cx, cy, w, h)


def compute_overlay_alpha(overlay: VideoOverlay, t_sec: float) -> float:
    """Compute effective opacity in ``[0.0, 1.0]`` for ``overlay`` at ``t_sec``."""
    t = _flt(t_sec, "t_sec")
    if t < overlay.start_sec or t >= overlay.end_sec:
        return 0.0
    content = overlay.content
    base_opacity = content.opacity if isinstance(content, MediaOverlayContent) else 1.0
    fi, fo = content.fade_in_sec, content.fade_out_sec
    in_a = 1.0 if fi <= 0.0 else min(1.0, (t - overlay.start_sec) / fi)
    out_a = 1.0 if fo <= 0.0 else min(1.0, (overlay.end_sec - t) / fo)
    return max(0.0, min(1.0, base_opacity * min(in_a, out_a)))


def plan_overlay_frame(
    overlays: Sequence[VideoOverlay],
    t_sec: float,
    *,
    aspect: AspectRatio | str,
    canvas_width: int,
    canvas_height: int,
    source_dims: Mapping[str, tuple[int, int]] | None = None,
) -> tuple[ActiveOverlayRender, ...]:
    """Resolve active overlays at ``t_sec`` in deterministic ``(row, start_sec, overlay_id)`` z-order."""
    t = _flt(t_sec, "t_sec")
    parsed = parse_aspect_ratio(aspect)
    _int(canvas_width, "canvas_width", minimum=2)
    _int(canvas_height, "canvas_height", minimum=2)

    active = sorted(
        (ov for ov in overlays if ov.start_sec <= t < ov.end_sec),
        key=lambda ov: (ov.row, ov.start_sec, ov.overlay_id),
    )
    renders: list[ActiveOverlayRender] = []
    for z_idx, ov in enumerate(active):
        c = ov.content
        fit: ImageFitMode = "cover" if isinstance(c, LowerThirdContent) else c.fit_mode
        align: LowerThirdAlign = c.alignment if isinstance(c, LowerThirdContent) else "left"
        dims = (
            None
            if isinstance(c, LowerThirdContent) or not source_dims
            else source_dims.get(c.asset_id)
        )
        sw, sh = dims if dims is not None else (None, None)
        rect = resolve_overlay_rect(
            ov.kind,
            aspect=parsed,
            canvas_width=canvas_width,
            canvas_height=canvas_height,
            fit_mode=fit,
            source_width=sw,
            source_height=sh,
            alignment=align,
        )
        renders.append(ActiveOverlayRender(ov, rect, compute_overlay_alpha(ov, t), z_idx))
    return tuple(renders)


def _validate_overlays(
    overlays: Sequence[VideoOverlay], *, max_rows: int | None = None
) -> tuple[VideoOverlay, ...]:
    if max_rows is not None:
        _int(max_rows, "max_rows", minimum=1)
    ordered = sorted(overlays, key=lambda ov: (ov.row, ov.start_sec, ov.end_sec, ov.overlay_id))
    seen_ids: set[str] = set()
    last_by_row: dict[int, VideoOverlay] = {}
    for ov in ordered:
        if ov.overlay_id in seen_ids:
            raise _invalid(f"duplicate overlay_id {ov.overlay_id!r}")
        seen_ids.add(ov.overlay_id)
        if max_rows is not None and ov.row >= max_rows:
            raise _invalid(f"overlay row {ov.row} exceeds max_rows={max_rows}")
        prev = last_by_row.get(ov.row)
        if prev is not None and ov.start_sec < prev.end_sec - _EPS:
            raise _invalid(
                f"overlay {ov.overlay_id!r} overlaps {prev.overlay_id!r} on row {ov.row}"
            )
        last_by_row[ov.row] = ov
    return tuple(ordered)


def _find_overlay_index(overlays: Sequence[VideoOverlay], overlay_id: str) -> int:
    target_id = _txt(overlay_id, "overlay_id")
    for idx, ov in enumerate(overlays):
        if ov.overlay_id == target_id:
            return idx
    raise _invalid(f"overlay {target_id!r} is missing")


def add_overlay(
    overlays: Sequence[VideoOverlay], overlay: VideoOverlay, *, max_rows: int | None = None
) -> tuple[VideoOverlay, ...]:
    """Add ``overlay`` enforcing unique IDs, row bounds, and no same-row overlap."""
    return _validate_overlays([*overlays, overlay], max_rows=max_rows)


def move_overlay(
    overlays: Sequence[VideoOverlay],
    overlay_id: str,
    *,
    new_start_sec: float,
    new_row: int | None = None,
    max_rows: int | None = None,
) -> tuple[VideoOverlay, ...]:
    """Move ``overlay_id`` to ``new_start_sec`` (and optional ``new_row``), preserving duration."""
    idx = _find_overlay_index(overlays, overlay_id)
    start = _flt(new_start_sec, "new_start_sec")
    ov = overlays[idx]
    row = ov.row if new_row is None else _int(new_row, "new_row", minimum=0)
    updated = list(overlays)
    updated[idx] = replace(ov, row=row, start_sec=start, end_sec=start + ov.duration_sec)
    return _validate_overlays(updated, max_rows=max_rows)


def trim_overlay(
    overlays: Sequence[VideoOverlay],
    overlay_id: str,
    *,
    new_start_sec: float | None = None,
    new_end_sec: float | None = None,
    min_duration_sec: float = DEFAULT_MIN_OVERLAY_DURATION_SEC,
) -> tuple[VideoOverlay, ...]:
    """Trim ``overlay_id`` edges; advances b-roll ``source_start_sec`` on leading-edge trim."""
    idx = _find_overlay_index(overlays, overlay_id)
    min_dur = _flt(min_duration_sec, "min_duration_sec", positive=True)
    ov = overlays[idx]
    start = ov.start_sec if new_start_sec is None else _flt(new_start_sec, "new_start_sec")
    end = ov.end_sec if new_end_sec is None else _flt(new_end_sec, "new_end_sec")
    if end - start < min_dur - _EPS:
        raise _invalid(f"trimmed overlay duration ({end - start:.3f}s) < {min_dur}s")
    content = ov.content
    if ov.kind == "broll" and isinstance(content, MediaOverlayContent):
        new_src_start = content.source_start_sec + (start - ov.start_sec)
        if new_src_start < -_EPS:
            raise _invalid("cannot extend b-roll leading edge before source_start_sec 0.0")
        content = replace(content, source_start_sec=max(0.0, new_src_start))
    updated = list(overlays)
    updated[idx] = replace(ov, start_sec=start, end_sec=end, content=content)
    return _validate_overlays(updated)


def remove_overlay(overlays: Sequence[VideoOverlay], overlay_id: str) -> tuple[VideoOverlay, ...]:
    """Remove ``overlay_id`` from ``overlays``; raises if the overlay is missing."""
    idx = _find_overlay_index(overlays, overlay_id)
    return _validate_overlays([*overlays[:idx], *overlays[idx + 1 :]])


def enforce_phone_single_row(
    overlays: Sequence[VideoOverlay], *, drop_conflicts: bool = False
) -> tuple[VideoOverlay, ...]:
    """Project overlays onto Phone Edit's single overlay row (``row == 0``)."""
    _bool(drop_conflicts, "drop_conflicts")
    projected: list[VideoOverlay] = []
    for ov in _validate_overlays(overlays):
        cand = replace(ov, row=0)
        conflict = any(
            cand.start_sec < ex.end_sec - _EPS and ex.start_sec < cand.end_sec - _EPS
            for ex in projected
        )
        if conflict:
            if drop_conflicts:
                continue
            raise _invalid(f"overlay {ov.overlay_id!r} conflicts on single phone row (row=0)")
        projected.append(cand)
    return _validate_overlays(projected, max_rows=PHONE_MAX_OVERLAY_ROWS)


def _apply_cut_to_overlay(
    ov: VideoOverlay, cut: TimelineCut, min_dur: float
) -> VideoOverlay | None:
    cut_dur = cut.end_sec - cut.start_sec
    s, e = ov.start_sec, ov.end_sec
    if e <= cut.start_sec + _EPS:
        return ov
    if s >= cut.end_sec - _EPS:
        return replace(ov, start_sec=max(0.0, s - cut_dur), end_sec=max(0.0, e - cut_dur))
    if s >= cut.start_sec - _EPS and e <= cut.end_sec + _EPS:
        return None
    if s < cut.start_sec and e > cut.end_sec:
        new_s, new_e, lead_cut = s, e - cut_dur, 0.0
    elif s < cut.start_sec:
        new_s, new_e, lead_cut = s, cut.start_sec, 0.0
    else:
        lead_cut = cut.end_sec - s
        new_s, new_e = cut.start_sec, e - cut_dur
    if new_e - new_s < min_dur - _EPS:
        return None
    content = ov.content
    if lead_cut > 0.0 and ov.kind == "broll" and isinstance(content, MediaOverlayContent):
        content = replace(content, source_start_sec=content.source_start_sec + lead_cut)
    return replace(ov, start_sec=max(0.0, new_s), end_sec=max(0.0, new_e), content=content)


def ripple_overlays(
    overlays: Sequence[VideoOverlay],
    edits: Sequence[TimelineEdit],
    *,
    min_duration_sec: float = DEFAULT_MIN_OVERLAY_DURATION_SEC,
    coordinate_space: RippleCoordSpace = "sequential",
) -> RippleResult:
    """Remap overlays deterministically across audio timeline cuts and insertions."""
    min_dur = _flt(min_duration_sec, "min_duration_sec", positive=True)
    if coordinate_space not in ("sequential", "original"):
        raise _invalid(f"unsupported coordinate_space {coordinate_space!r}")

    ordered_edits = list(edits)
    if coordinate_space == "original":
        if any(not isinstance(ed, TimelineCut) for ed in ordered_edits):
            raise _invalid("coordinate_space='original' supports batch TimelineCut edits only")
        cuts = sorted(
            (ed for ed in ordered_edits if isinstance(ed, TimelineCut)), key=lambda c: c.start_sec
        )
        if any(cuts[i + 1].start_sec < cuts[i].end_sec - _EPS for i in range(len(cuts) - 1)):
            raise _invalid("batch original-coordinate cuts must not overlap")
        ordered_edits = list(reversed(cuts))

    current = list(_validate_overlays(overlays))
    removed: list[str] = []
    for edit in ordered_edits:
        if isinstance(edit, TimelineInsert):
            at, dt = edit.at_sec, edit.delta_sec
            current = [
                ov
                if ov.end_sec <= at + _EPS
                else replace(ov, start_sec=ov.start_sec + dt, end_sec=ov.end_sec + dt)
                if ov.start_sec >= at - _EPS
                else replace(ov, end_sec=ov.end_sec + dt)
                for ov in current
            ]
            continue
        if not isinstance(edit, TimelineCut):
            raise _invalid(f"unsupported timeline edit {edit!r}")
        next_items: list[VideoOverlay] = []
        for ov in current:
            mapped = _apply_cut_to_overlay(ov, edit, min_dur)
            if mapped is None:
                removed.append(ov.overlay_id)
            else:
                next_items.append(mapped)
        current = next_items
    return RippleResult(_validate_overlays(current), tuple(removed))


def overlays_digest(
    overlays: Sequence[VideoOverlay],
    template: BrandTemplate | None,
    aspect_ratio: AspectRatio | str,
    width: int,
    height: int,
) -> str:
    """Return a deterministic SHA-256 hex digest for ``VID-04`` render-plan invalidation."""
    parsed = parse_aspect_ratio(aspect_ratio)
    cw, ch = _int(width, "width", minimum=2), _int(height, "height", minimum=2)
    tpl = template if template is not None else BrandTemplate()
    rows = [
        {
            **asdict(ov),
            "start_us": round(ov.start_sec * 1_000_000),
            "end_us": round(ov.end_sec * 1_000_000),
        }
        for ov in _validate_overlays(overlays)
    ]
    envelope = {"aspect": parsed, "canvas": [cw, ch], "template": asdict(tpl), "overlays": rows}
    raw = json.dumps(envelope, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


__all__ = [
    "DEFAULT_LOWER_THIRD_DURATION_SEC",
    "DEFAULT_MIN_OVERLAY_DURATION_SEC",
    "PHONE_MAX_OVERLAY_ROWS",
    "ActiveOverlayRender",
    "BrandTemplate",
    "ImageFitMode",
    "LowerThirdAlign",
    "LowerThirdContent",
    "MediaOverlayContent",
    "OverlayKind",
    "OverlayRect",
    "RippleCoordSpace",
    "RippleResult",
    "TimelineCut",
    "TimelineEdit",
    "TimelineInsert",
    "VideoOverlay",
    "add_overlay",
    "build_speaker_lower_third",
    "compute_overlay_alpha",
    "enforce_phone_single_row",
    "move_overlay",
    "overlays_digest",
    "plan_overlay_frame",
    "remove_overlay",
    "resolve_overlay_rect",
    "ripple_overlays",
    "trim_overlay",
]

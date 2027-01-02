"""Clip range cuts, splits, extraction, placement, and clip moves."""

from __future__ import annotations

import copy
import math
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from enum import Enum
from typing import Any

from podcast_mcp.config.defaults import EffectiveConfig, join_micro_fade_ms
from podcast_mcp.engines import mute_regions, session_timeline
from podcast_mcp.engines.crossfade_ends import within, without_partner
from podcast_mcp.engines.dragged_clips import mark_emptied_lanes, unpin_at_home
from podcast_mcp.engines.ranges import SPAN_EPS_S
from podcast_mcp.models import Clip, ClipJoinMode, EpisodeProject, FadeCurve, SourceRecording
from podcast_mcp.util.batch_scope import scoped
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.tracks import unknown_track


def split_micro_fade_ms(defaults: EffectiveConfig) -> int:
    """The fade a split or a range cut gives the new edge it makes inside a clip.

    ``inaudible_cuts.micro_fade_ms``, floored at 1 ms, so a zero or negative setting
    never leaves a hard edge where the clip used to play on.
    """
    return max(1, join_micro_fade_ms(defaults))


def _piece_ms(source_start: float, source_end: float) -> int:
    """A piece's length in whole ms, the bound a fade on it is clamped to."""
    return max(0, math.floor((source_end - source_start) * 1000 + 1e-6))


@dataclass(frozen=True, slots=True)
class RangeEdgeFade:
    """What a range end that falls inside a clip gets when the range is extracted.

    There is no default: each caller names the rule. :meth:`cut` is for content that is cut
    or moved (the range end is a new edge, so it gets a linear ``ms`` fade and never the
    clip's far-edge fade). :meth:`keep_clip_fades` is for a plain copy, which carries the
    clip's own fades and curves as they are (``copy_segment``, Studio Copy).
    """

    keep_clip: bool
    ms: int

    @classmethod
    def cut(cls, ms: int) -> RangeEdgeFade:
        if ms < 0:
            raise CodedValueError(
                f"a cut edge fade cannot be negative: {ms}", code="cut_edge_fade_negative"
            )
        return cls(keep_clip=False, ms=ms)

    @classmethod
    def keep_clip_fades(cls) -> RangeEdgeFade:
        return cls(keep_clip=True, ms=0)


_ATOMS = (str, int, float, bool, type(None), Enum)
_CLIP_SLOTS = ("__dict__", "__pydantic_fields_set__", "__pydantic_extra__", "__pydantic_private__")
_CLIP_FAST_NON_ATOMS = frozenset({"mute_regions", "bleed_restore", "timing", "segment_ref"})
_CLIP_FAST_FIELDS = frozenset(
    {
        "id",
        "track_id",
        "source_start",
        "source_end",
        "timeline_start",
        "source_id",
        "fade_in_ms",
        "fade_out_ms",
        "fade_in_curve",
        "fade_out_curve",
        "gain_db",
        "join_in_mode",
        "auto_reduction",
    }
    | _CLIP_FAST_NON_ATOMS
)
_CLIP_FAST_COUNT = len(_CLIP_FAST_FIELDS)
_CLIP_FAST_LAYOUT = (
    Clip.__slots__ == _CLIP_SLOTS
    and not Clip.__private_attributes__
    and Clip.model_config.get("extra") != "allow"
    and set(Clip.model_fields) == _CLIP_FAST_FIELDS
)
_OBJECT_NEW = object.__new__
_OBJECT_SETATTR = object.__setattr__
_DEEPCOPY = copy.deepcopy


def shell_copy_clip(clip: Clip, update: Mapping[str, Any] | None = None) -> Clip:
    """``clip.model_copy(deep=True, update=update)`` without deep-copying the usual empty lists.

    Every field value that is not an atom gets a fresh ``[]`` or a deep copy, so a field added
    to Clip is separated from the original the day it exists. Values go in through ``__dict__``
    because assigning a field would add it to ``model_fields_set``, which decides whether the
    optional automatic fields are dumped. ``update`` keys are written as ``model_copy`` writes
    them, uncopied and marked set.
    """
    if (
        type(clip) is Clip
        and _CLIP_FAST_LAYOUT
        and clip.__pydantic_extra__ is None
        and clip.__pydantic_private__ is None
    ):
        src = clip.__dict__
        if len(src) == _CLIP_FAST_COUNT:
            deepcopy = _DEEPCOPY
            values = src.copy()
            if update is None:
                fields_set = clip.__pydantic_fields_set__.copy()
                mutes = values["mute_regions"]
                values["mute_regions"] = (
                    [] if type(mutes) is list and not mutes else deepcopy(mutes)
                )
                if (bleed_restore := values["bleed_restore"]) is not None:
                    values["bleed_restore"] = deepcopy(bleed_restore)
                if (timing := values["timing"]) is not None:
                    values["timing"] = deepcopy(timing)
                if (segment_ref := values["segment_ref"]) is not None:
                    values["segment_ref"] = deepcopy(segment_ref)
            else:
                if update:
                    values.update(update)
                    fields_set = clip.__pydantic_fields_set__ | update.keys()
                else:
                    fields_set = clip.__pydantic_fields_set__.copy()
                if "mute_regions" not in update:
                    mutes = values["mute_regions"]
                    values["mute_regions"] = (
                        [] if type(mutes) is list and not mutes else deepcopy(mutes)
                    )
                if (
                    bleed_restore := values["bleed_restore"]
                ) is not None and "bleed_restore" not in update:
                    values["bleed_restore"] = deepcopy(bleed_restore)
                if (timing := values["timing"]) is not None and "timing" not in update:
                    values["timing"] = deepcopy(timing)
                if (
                    segment_ref := values["segment_ref"]
                ) is not None and "segment_ref" not in update:
                    values["segment_ref"] = deepcopy(segment_ref)
            shell: Clip = _OBJECT_NEW(Clip)
            _OBJECT_SETATTR(shell, "__dict__", values)
            _OBJECT_SETATTR(shell, "__pydantic_fields_set__", fields_set)
            _OBJECT_SETATTR(shell, "__pydantic_extra__", None)
            _OBJECT_SETATTR(shell, "__pydantic_private__", None)
            return shell
    shell = clip.model_copy(update=update)
    values = shell.__dict__
    for name, value in values.items():
        if isinstance(value, _ATOMS) or (update is not None and name in update):
            continue
        values[name] = [] if type(value) is list and not value else copy.deepcopy(value)
    return shell


def clip_clear_of_range(clip: Clip, timeline_start: float, timeline_end: float) -> bool:
    """True when the clip lies wholly before or after the range, so a cut leaves its source alone."""
    return clip.timeline_end <= timeline_start + 1e-9 or clip.timeline_start >= timeline_end - 1e-9


def _split_parents() -> dict[str, str]:
    return scoped("clip_split_parents", dict)


def clip_split_origin(clip_id: str | None, before_ids: set[str | None]) -> str | None:
    parents = _split_parents()
    while clip_id is not None and clip_id not in before_ids and clip_id in parents:
        clip_id = parents[clip_id]
    return clip_id


def _timed_split_point(clip: Clip, timeline_time: float) -> tuple[float, float]:
    """``(source_split, right_timeline_start)`` for a split of a clip with a timing map.

    A time in a hole, or a rounding before any step, splits at the next piece's source start.
    """
    pieces, scale = clip.virtual_pieces(), clip.time_scale
    for index, (src_a, src_b, tl_a) in enumerate(pieces):
        tl_b = tl_a + (src_b - src_a) * scale
        following = pieces[index + 1] if index + 1 < len(pieces) else None
        if following and tl_b - 1e-9 <= timeline_time < max(tl_b, following[2]):
            return following[0], following[2]
        if tl_a <= timeline_time < tl_b:
            return src_a + (timeline_time - tl_a) / scale, timeline_time
    raise CodedValueError(
        "split time must be strictly inside clip timeline bounds. Pick a time between the clip's start and end.",
        code="split_outside_clip",
    )


def split_clip_at(
    clip: Clip,
    timeline_time: float,
    *,
    defaults: EffectiveConfig,
    new_id: Callable[[], str],
) -> tuple[Clip, Clip]:
    """Split clip at session timeline position.

    The two new inner edges get only :func:`split_micro_fade_ms`, clamped to each piece's
    length; the outer edges keep the clip's fades and curves.
    """
    tl_end = clip.timeline_end
    if timeline_time <= clip.timeline_start + 1e-9 or timeline_time >= tl_end - 1e-9:
        raise CodedValueError(
            "split time must be strictly inside clip timeline bounds. Pick a time between the clip's start and end.",
            code="split_outside_clip",
        )
    source_split, after_start = (
        (session_timeline.clip_timeline_point_to_source(clip, timeline_time), timeline_time)
        if clip.timing is None
        else _timed_split_point(clip, timeline_time)
    )
    fade = split_micro_fade_ms(defaults)
    before = clip.model_copy(
        deep=True,
        update={
            "id": new_id(),
            "source_end": source_split,
            "fade_out_ms": min(fade, _piece_ms(clip.source_start, source_split)),
            "fade_out_curve": FadeCurve.LINEAR,
        },
    )
    after = clip.model_copy(
        deep=True,
        update={
            "id": new_id(),
            "source_start": source_split,
            "timeline_start": after_start,
            "fade_in_ms": min(fade, _piece_ms(source_split, clip.source_end)),
            "fade_in_curve": FadeCurve.LINEAR,
            "join_in_mode": ClipJoinMode.FADE,
        },
    )
    if clip.timing is not None:
        before.timing = clip.timing.sliced(before.source_start, source_split)
        after.timing = clip.timing.sliced(source_split, after.source_end)
    for piece in (before, after):
        piece.mute_regions = mute_regions.mute_regions_overlapping(
            clip.mute_regions, piece.source_start, piece.source_end
        )
    _split_parents().update({before.id: clip.id, after.id: clip.id})
    return before, after


def shift_clips_timeline(clips: list[Clip], from_time: float, delta_sec: float) -> None:
    for c in clips:
        if c.timeline_start >= from_time - 1e-9:
            c.timeline_start += delta_sec


def cut_timeline_range_from_clips(
    clips: list[Clip],
    timeline_start: float,
    timeline_end: float,
    *,
    defaults: EffectiveConfig,
    ripple: bool,
    new_id: Callable[[], str],
) -> list[Clip]:
    """Cut ``[timeline_start, timeline_end)`` from ``clips``, optionally rippling later clips."""
    if timeline_end <= timeline_start:
        return clips
    duration = timeline_end - timeline_start
    out: list[Clip] = []
    for clip in clips:
        if clip_clear_of_range(clip, timeline_start, timeline_end):
            out.append(
                shell_copy_clip(clip, {"timeline_start": max(clip.timeline_start - duration, 0.0)})
                if ripple and clip.timeline_start >= timeline_end - 1e-9
                else clip
            )
            continue
        if (
            clip.timeline_start >= timeline_start - 1e-9
            and clip.timeline_end <= timeline_end + 1e-9
        ):
            continue
        working = clip
        if working.timeline_start < timeline_start - SPAN_EPS_S:
            before, working = split_clip_at(
                working, timeline_start, defaults=defaults, new_id=new_id
            )
            out.append(before)
        if timeline_end <= working.timeline_start + 1e-9:
            piece = working
        elif working.timeline_end > timeline_end + 1e-9:
            _, piece = split_clip_at(working, timeline_end, defaults=defaults, new_id=new_id)
        else:
            continue
        # Rounding can leave the first clip a hair before 0, and such a project can't be saved.
        out.append(
            piece.model_copy(
                deep=True, update={"timeline_start": max(piece.timeline_start - duration, 0.0)}
            )
            if ripple
            else piece
        )
    return without_partner(clips, out, split_micro_fade_ms(defaults))


def slice_timeline_range_from_clips(
    clips: list[Clip],
    timeline_start: float,
    timeline_end: float,
    *,
    defaults: EffectiveConfig,
    new_id: Callable[[], str],
) -> list[Clip]:
    """Copies of the material a ripple removal takes out of the range.

    A clip that crosses an edge is split exactly as the removal splits it. Timeline starts are
    relative to ``timeline_start``, so the slice can be placed at any seam.
    """
    out: list[Clip] = []
    for clip in clips:
        if clip_clear_of_range(clip, timeline_start, timeline_end):
            continue
        working = clip
        if working.timeline_start < timeline_start - SPAN_EPS_S:
            _, working = split_clip_at(working, timeline_start, defaults=defaults, new_id=new_id)
            if working.timeline_start >= timeline_end - 1e-9:
                continue  # the range is inside a hole of the timing map, with no audio in it
        if working.timeline_end > timeline_end + 1e-9:
            working, _ = split_clip_at(working, timeline_end, defaults=defaults, new_id=new_id)
        relative_start = working.timeline_start - timeline_start
        out.append(working.model_copy(deep=True, update={"timeline_start": relative_start}))
    return sorted(out, key=lambda c: c.timeline_start)


def extract_clips_in_timeline_range(
    clips: list[Clip],
    timeline_start: float,
    timeline_end: float,
    *,
    edge_fade: RangeEdgeFade,
    new_id: Callable[[], str],
) -> list[Clip]:
    """Return new clip copies for content in [timeline_start, timeline_end).

    A range end inside a clip is a new edge. With :meth:`RangeEdgeFade.cut` that edge gets
    the cut's linear fade, clamped to the piece (and a fade join on the in edge), instead of
    the clip's own fade from its far edge. :meth:`RangeEdgeFade.keep_clip_fades` copies the
    clip's fades as they are, except a crossfade's that the range leaves out.
    ``gui/web/src/edit/selectionClipboard.ts`` ``extractClipsInRange`` follows the same rule.
    """
    extracted: list[Clip] = []
    for clip in within(clips, timeline_start, timeline_end, edge_fade.ms):
        ov_start = max(timeline_start, clip.timeline_start)
        ov_end = min(timeline_end, clip.timeline_end)
        if ov_end <= ov_start + 1e-9:
            continue
        cut_in = not edge_fade.keep_clip and clip.timeline_start < timeline_start - 1e-6
        cut_out = not edge_fade.keep_clip and clip.timeline_end > timeline_end + 1e-6
        if (
            src_bounds := session_timeline.clip_timeline_overlap_to_source(clip, ov_start, ov_end)
        ) is None:
            continue
        src_start, src_end = src_bounds
        src_end = src_end if clip.timing is None else clip.timing.end_on_step(src_end)
        cut_ms = min(edge_fade.ms, _piece_ms(src_start, src_end))
        timing = None if clip.timing is None else clip.timing.sliced(src_start, src_end)
        placed_at = (
            next(
                (
                    piece_tl + max(0.0, src_start - piece_a) * clip.time_scale
                    for piece_a, piece_b, piece_tl in clip.virtual_pieces()
                    if piece_b > src_start
                ),
                ov_start,
            )
            if clip.timing is not None
            else ov_start
        )
        extracted.append(
            Clip(
                id=new_id(),
                track_id=clip.track_id,
                source_start=src_start,
                source_end=src_end,
                timeline_start=max(placed_at - timeline_start, 0.0),
                source_id=clip.source_id,
                fade_in_ms=cut_ms if cut_in else clip.fade_in_ms,
                fade_out_ms=cut_ms if cut_out else clip.fade_out_ms,
                fade_in_curve=FadeCurve.LINEAR if cut_in else clip.fade_in_curve,
                fade_out_curve=FadeCurve.LINEAR if cut_out else clip.fade_out_curve,
                gain_db=clip.gain_db,
                join_in_mode=ClipJoinMode.FADE if cut_in else clip.join_in_mode,
                mute_regions=mute_regions.mute_regions_overlapping(
                    clip.mute_regions, src_start, src_end
                ),
                auto_reduction=clip.auto_reduction,
                bleed_restore=clip.bleed_restore.model_copy(deep=True)
                if clip.bleed_restore
                else None,
                timing=timing,
            )
        )
    return extracted


def place_clips_at(
    clips: list[Clip],
    extracted: list[Clip],
    insert_at: float,
) -> list[Clip]:
    """Insert extracted clips (relative timeline) at insert_at on a track."""
    placed = [
        c.model_copy(deep=True, update={"timeline_start": insert_at + c.timeline_start})
        for c in extracted
    ]
    return sorted([*clips, *placed], key=lambda c: c.timeline_start)


def update_timeline_duration(project: EpisodeProject) -> None:
    end = max((clip.timeline_end for clip in project.clips), default=0.0)
    if end > 0:
        project.timeline.duration_sec = end


def pin_clip_source_id(project: EpisodeProject, clip: Clip) -> None:
    """Bind ``clip.source_id`` to the media currently on its track.

    Required before changing ``track_id`` so render keeps the originating file
    (``resolve_clip_audio_path`` falls back to destination ``track.media``).
    """
    if clip.source_id and project.source_by_id(clip.source_id) is not None:
        return
    track = project.track_by_id(clip.track_id)
    if track is None or track.media is None:
        return
    path = track.media.path
    existing = next((s for s in project.sources if s.path == path), None)
    if existing is not None:
        clip.source_id = existing.id
        return
    clip.source_id = f"src_{uuid.uuid4().hex[:8]}"
    project.sources.append(
        SourceRecording(
            id=clip.source_id,
            path=path,
            duration_sec=track.media.duration_sec,
            sample_rate=track.media.sample_rate,
            channels=track.media.channels,
        )
    )


def move_clips(project: EpisodeProject, moves: Sequence[Mapping[str, Any]]) -> list[Clip]:
    """Reposition clips in time and/or onto another track (no shuffle/ripple).

    Each item is ``{clip_id, timeline_start, track_id}``. Gaps and overlap are
    allowed. Inter-track moves pin ``source_id`` to the originating media.
    """
    if not moves:
        raise CodedValueError(
            "clips must be a non-empty list. Pass at least one clip to move.",
            code="missing_argument",
        )
    seen: set[str] = set()
    parsed: list[tuple[Clip, float, str]] = []
    for raw in moves:
        cid = str(raw["clip_id"])
        if cid in seen:
            raise CodedValueError(
                f"duplicate clip_id: {cid!r}. Name each clip once.", code="duplicate_clip_id"
            )
        seen.add(cid)
        if (clip := next((c for c in project.clips if c.id == cid), None)) is None:
            raise CodedValueError(f"unknown clip_id: {cid!r}", code="clip_not_found")
        tl = float(raw["timeline_start"])
        if not math.isfinite(tl) or tl < 0:
            raise CodedValueError(
                f"timeline_start must be >= 0, got {tl!r}. Pick a start at or after 0.",
                code="out_of_range",
            )
        tid = str(raw["track_id"])
        if project.track_by_id(tid) is None:
            raise unknown_track(tid)
        parsed.append((clip, tl, tid))
    touched = {lane for clip, _, tid in parsed for lane in (clip.track_id, tid)}
    for clip, tl, tid in parsed:
        if tid != clip.track_id:
            pin_clip_source_id(project, clip)
            if not clip.source_id:
                raise CodedValueError(
                    f"cannot move clip {clip.id!r} to another track without origin media. Move it within its own track instead.",
                    code="clip_move_needs_media",
                )
            clip.track_id = tid
            unpin_at_home(project, clip)
        clip.timeline_start = tl
    mark_emptied_lanes(project, touched)
    update_timeline_duration(project)
    return [c for c, _, _ in parsed]

"""Midpoint and interior-join clip-skew detection for audition context (#5604).

Two tracks stay in sync across a session ripple because every dialogue track's
timeline-minus-source shift changes by the same delta. A single-track ripple
shifts only one track's later clips, creating a permanent relative shift change.

To avoid false positives on normal non-skew edits, interior-join detection:
- excludes room-tone fill clips (``room-tone-*`` / ``synth-room-tone-*``) and
  library-segment clips (``segment_ref is not None``);
- clusters clip boundaries within :data:`ROLL_GROUP_TOLERANCE_SEC` so a one-track
  roll at a session join is evaluated as a single boundary transition;
- computes per-clip edit shift deltas using ``shift_at(clip, source_start/end)``
  so internal ``ClipTiming`` steps (clock-drift solver corrections) do not look
  like single-track ripples;
- requires matching ``source_id`` before and after each join on both tracks;
- suppresses bounded one-track punches/pastes (``paste_segment mode=gap``) whose
  relative shift returns to its pre-join value later on the timeline (entry edge)
  or restores an earlier aligned relative shift (exit edge).
"""

from __future__ import annotations

from bisect import bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from podcast_mcp.edits.join_splice_dsp import is_room_tone_source_id
from podcast_mcp.engines.session_timeline import SessionTimeline, TimelineClipSpan, shift_at
from podcast_mcp.models import Clip

ROLL_GROUP_TOLERANCE_SEC = 0.25
_EDGE_EPS = 1e-6


@dataclass(frozen=True)
class _TrackClips:
    """Sorted primary-dialogue clips and pieces for one track."""

    clips: tuple[Clip, ...]
    clip_starts: tuple[float, ...]
    pieces: tuple[TimelineClipSpan, ...]
    piece_starts: tuple[float, ...]


@dataclass(frozen=True)
class _JoinSkew:
    skew_sec: float
    join_sec: float
    source_delta_sec: float


def alignment_shifts(first: Clip, mid: float, src_mid: float | None) -> tuple[float, ...]:
    """Shifts (timeline minus source) a track's first clip accepts as its alignment at ``mid``.

    An untimed first clip has one. A timed one has the shift in force when the window is
    inside it; elsewhere its base shift or the shift after its last step, so a later clip
    that stayed put or followed a timing step is the same alignment in every window.
    """
    base = float(first.timeline_start) - float(first.source_start)
    if first.timing is None:
        return (base,)
    if src_mid is not None and first.timeline_start <= mid < first.timeline_end:
        before = shift_at(first, float(src_mid) - _EDGE_EPS)
        after = shift_at(first, float(src_mid))
        return (after,) if before == after else (before, after)
    return (base, shift_at(first, float(first.source_end)))


def _is_primary_dialogue_clip(clip: Clip) -> bool:
    return clip.segment_ref is None and not is_room_tone_source_id(clip.source_id, clip.track_id)


def _index_track_clips(
    timeline: SessionTimeline, track_ids: Sequence[str]
) -> dict[str, _TrackClips]:
    indexed: dict[str, _TrackClips] = {}
    for tid in track_ids:
        pieces = tuple(
            sorted(
                (
                    span
                    for span in timeline.lane_clip_spans(tid)
                    if _is_primary_dialogue_clip(span.clip)
                ),
                key=lambda span: (float(span.timeline_start), float(span.timeline_end)),
            )
        )
        seen: dict[str, Clip] = {}
        for span in pieces:
            seen.setdefault(span.clip.id, span.clip)
        clips = tuple(
            sorted(seen.values(), key=lambda c: (float(c.timeline_start), float(c.timeline_end)))
        )
        indexed[tid] = _TrackClips(
            clips=clips,
            clip_starts=tuple(float(c.timeline_start) for c in clips),
            pieces=pieces,
            piece_starts=tuple(float(p.timeline_start) for p in pieces),
        )
    return indexed


def _clip_before(track: _TrackClips, edge_t: float) -> Clip | None:
    idx = bisect_right(track.clip_starts, edge_t - _EDGE_EPS) - 1
    while idx >= 0:
        clip = track.clips[idx]
        if float(clip.timeline_end) >= edge_t - _EDGE_EPS:
            return clip
        idx -= 1
    return None


def _clip_after(track: _TrackClips, edge_t: float) -> Clip | None:
    idx = bisect_right(track.clip_starts, edge_t + _EDGE_EPS) - 1
    while idx >= 0:
        clip = track.clips[idx]
        if float(clip.timeline_end) > edge_t + _EDGE_EPS:
            return clip
        idx -= 1
    return None


def _piece_before(track: _TrackClips, edge_t: float) -> TimelineClipSpan | None:
    idx = bisect_right(track.piece_starts, edge_t - _EDGE_EPS) - 1
    while idx >= 0:
        piece = track.pieces[idx]
        if float(piece.timeline_end) >= edge_t - _EDGE_EPS:
            return piece
        idx -= 1
    return None


def _piece_after(track: _TrackClips, edge_t: float) -> TimelineClipSpan | None:
    idx = bisect_right(track.piece_starts, edge_t + _EDGE_EPS) - 1
    while idx >= 0:
        piece = track.pieces[idx]
        if float(piece.timeline_end) > edge_t + _EDGE_EPS:
            return piece
        idx -= 1
    return None


def _piece_shift(piece: TimelineClipSpan) -> float:
    return float(piece.timeline_start) - float(piece.source_start)


def _edit_shift_delta(before: Clip, after: Clip) -> float:
    """Shift change attributable to a clip boundary (excluding internal ``ClipTiming`` steps)."""
    if before.id == after.id:
        return 0.0
    return shift_at(after, float(after.source_start)) - shift_at(before, float(before.source_end))


def _interior_edge_groups(
    indexed: Mapping[str, _TrackClips],
    timeline_start: float,
    timeline_end: float,
) -> list[tuple[float, float]]:
    lo = timeline_start + _EDGE_EPS
    hi = timeline_end - _EDGE_EPS
    edges: list[float] = []
    for track in indexed.values():
        for clip in track.clips:
            t_start = float(clip.timeline_start)
            t_end = float(clip.timeline_end)
            if lo < t_start < hi:
                edges.append(t_start)
            if lo < t_end < hi:
                edges.append(t_end)
    if not edges:
        return []
    edges.sort()
    groups: list[tuple[float, float]] = []
    g_start = g_end = edges[0]
    for edge in edges[1:]:
        if edge - g_end <= ROLL_GROUP_TOLERANCE_SEC + _EDGE_EPS:
            g_end = edge
        else:
            groups.append((g_start, g_end))
            g_start = g_end = edge
    groups.append((g_start, g_end))
    return groups


def _has_matching_overlap_rel(
    left: _TrackClips,
    right: _TrackClips,
    *,
    source_ids: tuple[str | None, str | None],
    target_rel: float,
    tol: float,
    bound: tuple[str, float, tuple[str, str]],
) -> bool:
    """Two-pointer sweep checking whether ``(left, right)`` achieves ``target_rel`` beyond a punch.

    ``bound`` is ``("after", g_end, (left_after_id, right_after_id))`` for punch-entry checks or
    ``("before", g_start, (left_before_id, right_before_id))`` for punch-exit checks.
    """
    direction, edge_t, excluded_pair = bound
    l_src, r_src = source_ids
    i = j = 0
    lp, rp = left.pieces, right.pieces
    while i < len(lp) and j < len(rp):
        pl, pr = lp[i], rp[j]
        ov_start = max(float(pl.timeline_start), float(pr.timeline_start))
        ov_end = min(float(pl.timeline_end), float(pr.timeline_end))
        if ov_end > ov_start + _EDGE_EPS:
            in_side = (
                ov_start >= edge_t - _EDGE_EPS
                if direction == "after"
                else ov_end <= edge_t + _EDGE_EPS
            )
            if (
                in_side
                and (pl.clip.id, pr.clip.id) != excluded_pair
                and pl.clip.source_id == l_src
                and pr.clip.source_id == r_src
                and abs((_piece_shift(pl) - _piece_shift(pr)) - target_rel) <= tol
            ):
                return True
        if float(pl.timeline_end) <= float(pr.timeline_end):
            i += 1
        else:
            j += 1
    return False


def _pair_join_skew(
    left: _TrackClips,
    right: _TrackClips,
    groups: Sequence[tuple[float, float]],
    *,
    skew_warn_sec: float,
) -> _JoinSkew | None:
    worst: _JoinSkew | None = None
    for g_start, g_end in groups:
        cl0, cl1 = _clip_before(left, g_start), _clip_after(left, g_end)
        cr0, cr1 = _clip_before(right, g_start), _clip_after(right, g_end)
        if cl0 is None or cl1 is None or cr0 is None or cr1 is None:
            continue
        if cl0.id == cl1.id and cr0.id == cr1.id:
            continue
        if cl0.source_id != cl1.source_id or cr0.source_id != cr1.source_id:
            continue
        skew = abs(_edit_shift_delta(cl0, cl1) - _edit_shift_delta(cr0, cr1))
        if skew <= skew_warn_sec:
            continue
        pl0, pl1 = _piece_before(left, g_start), _piece_after(left, g_end)
        pr0, pr1 = _piece_before(right, g_start), _piece_after(right, g_end)
        if pl0 is None or pl1 is None or pr0 is None or pr1 is None:
            continue
        rel_before = _piece_shift(pl0) - _piece_shift(pr0)
        rel_after = _piece_shift(pl1) - _piece_shift(pr1)
        src_ids = (cl0.source_id, cr0.source_id)
        if _has_matching_overlap_rel(
            left,
            right,
            source_ids=src_ids,
            target_rel=rel_before,
            tol=skew_warn_sec,
            bound=("after", g_end, (cl1.id, cr1.id)),
        ) or _has_matching_overlap_rel(
            left,
            right,
            source_ids=src_ids,
            target_rel=rel_after,
            tol=skew_warn_sec,
            bound=("before", g_start, (cl0.id, cr0.id)),
        ):
            continue
        # Source-clock delta immediately after the skewed join on the two tracks.
        src_delta = abs(rel_after)
        if worst is None or skew > worst.skew_sec:
            worst = _JoinSkew(
                skew_sec=skew, join_sec=(g_start + g_end) / 2.0, source_delta_sec=src_delta
            )
    return worst


def _mid_lands_on_non_primary_clip(timeline: SessionTimeline, track_id: str, mid: float) -> bool:
    """True when ``mid`` falls on an excluded fill/segment clip (room-tone bed or library ref)."""
    for span in timeline.lane_clip_spans(track_id):
        if float(span.timeline_start) <= mid < float(span.timeline_end):
            return not _is_primary_dialogue_clip(span.clip)
    return False


def clip_skew_warnings(
    source_at_mid: Mapping[str, float | None],
    *,
    mid: float,
    alignment_shift: Mapping[str, tuple[float, ...]],
    skew_warn_sec: float,
    timeline: SessionTimeline | None = None,
    track_ids: Sequence[str] = (),
    window: tuple[float, float] | None = None,
) -> dict[str, Any]:
    """Source-clock deltas at window mid and single-track ripple skew across midpoint or joins."""
    pairs: list[dict[str, Any]] = []
    warnings: list[str] = []
    present = {
        tid: src
        for tid, src in source_at_mid.items()
        if src is not None
        and (timeline is None or not _mid_lands_on_non_primary_clip(timeline, tid, mid))
    }
    present_ids = list(present)
    drift = {
        tid: [(mid - present[tid]) - shift for shift in alignment_shift[tid]]
        for tid in present_ids
        if tid in alignment_shift
    }
    indexed: dict[str, _TrackClips] = {}
    groups: list[tuple[float, float]] = []
    if timeline is not None and window is not None and len(track_ids) >= 2:
        indexed = _index_track_clips(timeline, track_ids)
        groups = _interior_edge_groups(indexed, window[0], window[1])

    emitted_pairs: set[tuple[str, str]] = set()
    for i, left in enumerate(present_ids):
        for right in present_ids[i + 1 :]:
            emitted_pairs.add((left, right))
            delta = abs(present[left] - present[right])
            mid_skew = (
                min(abs(a - b) for a in drift[left] for b in drift[right])
                if left in drift and right in drift
                else 0.0
            )
            mid_skewed = mid_skew > skew_warn_sec
            join_hit = (
                _pair_join_skew(indexed[left], indexed[right], groups, skew_warn_sec=skew_warn_sec)
                if groups and left in indexed and right in indexed
                else None
            )
            skew = max(mid_skew, join_hit.skew_sec if join_hit is not None else 0.0)
            skewed = mid_skewed or join_hit is not None
            pairs.append(
                {
                    "track_a": left,
                    "track_b": right,
                    "source_delta_sec": round(delta, 6),
                    "skew_sec": round(skew, 6),
                    "skewed": skewed,
                }
            )
            if mid_skewed:
                warnings.append(
                    f"{left} and {right} are {skew * 1000:.0f} ms out of sync at "
                    f"{mid:.2f}s relative to their alignment (a single-track ripple moved "
                    f"one of them); undo it, or trim the join on every track"
                )
            elif join_hit is not None:
                warnings.append(
                    f"{left} and {right} drift {join_hit.skew_sec * 1000:.0f} ms out of sync "
                    f"across the join at {join_hit.join_sec:.2f}s (a single-track ripple moved "
                    f"one of them); undo it, or trim the join on every track"
                )

    if groups:
        ordered_ids = list(track_ids)
        for i, left in enumerate(ordered_ids):
            for right in ordered_ids[i + 1 :]:
                if (left, right) in emitted_pairs or left not in indexed or right not in indexed:
                    continue
                join_hit = _pair_join_skew(
                    indexed[left], indexed[right], groups, skew_warn_sec=skew_warn_sec
                )
                if join_hit is None:
                    continue
                pairs.append(
                    {
                        "track_a": left,
                        "track_b": right,
                        "source_delta_sec": round(join_hit.source_delta_sec, 6),
                        "skew_sec": round(join_hit.skew_sec, 6),
                        "skewed": True,
                    }
                )
                warnings.append(
                    f"{left} and {right} drift {join_hit.skew_sec * 1000:.0f} ms out of sync "
                    f"across the join at {join_hit.join_sec:.2f}s (a single-track ripple moved "
                    f"one of them); undo it, or trim the join on every track"
                )

    return {
        "threshold_sec": skew_warn_sec,
        "pairs": pairs,
        "warnings": warnings,
        "any_skewed": bool(warnings),
    }

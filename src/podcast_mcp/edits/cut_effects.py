"""Audio effects, pad origins and receipts a source cut carries, read from the completed candidate.

Builds on ``cut_placement``; ``cut_safety`` assesses acoustics on top of it."""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from podcast_mcp.edits.cut_policy import (
    CutJoin,
)
from podcast_mcp.edits.cut_quality import LONG_FADE_SEC
from podcast_mcp.edits.receipt_index import TailReceiptState as TailReceiptState
from podcast_mcp.edits.receipt_index import (
    find_unremoved_sources,
    first_written_by_edit,
    index_rows_by_decision,
    trim_receipt_ok,
)
from podcast_mcp.edits.ripple import RippleRemoval, TrimPlan, ripple_track_ids
from podcast_mcp.engines.audio import Audio, GainRamp, MuteSampleEnvelope, PlacedSource, SourceAudio
from podcast_mcp.models import (
    Clip,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    Track,
)
from podcast_mcp.util.batch_scope import frozen_state, scoped, scoped_by_file
from podcast_mcp.util.intervals import subtract_intervals
from podcast_mcp.util.media_identity import resolved_path, same_recording

if TYPE_CHECKING:
    from podcast_mcp.edits.audio_cache import TrackAudioCache
    from podcast_mcp.edits.timeline_ops import PauseEdgeFade, RoomTonePad

from podcast_mcp.edits.cut_effects_cache import (
    build_by_origin as _build_by_origin,
)
from podcast_mcp.edits.cut_effects_cache import (
    check_duplicate_replays as _check_duplicate_replays,
)
from podcast_mcp.edits.cut_effects_cache import (
    placed_before_and_after as _cached_placed_before_and_after,
)
from podcast_mcp.edits.cut_effects_cache import ramps_match_in_source
from podcast_mcp.edits.cut_effects_cache import (
    track_clips_only_shifted as _track_clips_only_shifted,
)
from podcast_mcp.edits.cut_placement import (
    SOURCE_GEOMETRY_TOLERANCE_SEC,
    CutScopeHold,
    DuplicateSourceOccurrence,
)
from podcast_mcp.edits.edit_log import seam_source_by_track
from podcast_mcp.engines import ffmpeg
from podcast_mcp.engines.clips_ops import (
    clip_split_origin,
    clips_for_track,
    clips_for_track_readonly,
)
from podcast_mcp.engines.split_lanes import without_given
from podcast_mcp.engines.track_media import full_span_clip
from podcast_mcp.engines.track_placement import placed_track_audio
from podcast_mcp.util.coded_error import CodedError
from podcast_mcp.util.tracks import recording_audio_path


def _probe_on_miss(path: Path) -> ffmpeg.AudioProbe:
    """Probe ``path`` with a new engine; the batch scope calls this only when it has no probe yet."""
    return ffmpeg.FFmpegEngine().probe(path)


@dataclass(frozen=True)
class CutAudioEffect:
    track_id: str
    source_id: str | None
    recording: Path
    start: float
    end: float
    join: CutJoin
    contributors: frozenset[str]
    retained: bool = False
    envelope: GainRamp | MuteSampleEnvelope | None = None
    timeline_start: float = 0.0
    before: PlacedSource | None = None
    before_plain_graph: tuple[Audio, str] | None = field(default=None, compare=False, repr=False)

    def mutes(self) -> list[tuple[float, float]]:
        """The accepted mutes that this touches, on its source clock."""
        if self.before is None:
            return []
        source = self.before.source
        mutes = [(source.src_start + m.start, source.src_start + m.end) for m in source.mute_spans]
        return [(lo, hi) for lo, hi in mutes if lo < self.end and self.start < hi]

    def is_handed_over(self, project: EpisodeProject) -> bool:
        """Whether only a speaker split mutes this: another lane has the audio there."""
        mutes = self.mutes() if self.source_id is None else []
        left = without_given(project, self.track_id, mutes)
        return bool(mutes) and not any(lo < self.end and self.start < hi for lo, hi in left)


def heard_at_join(
    project: EpisodeProject,
    effect: CutAudioEffect,
    lane: TrackAudioCache,
    recording: Callable[[Path], TrackAudioCache],
) -> TrackAudioCache:
    """What plays at the join: the whole recording where only a speaker split mutes the lane.

    Another lane plays on where this one stops, so the join is not one from or into silence.
    """
    return recording(effect.recording) if effect.is_handed_over(project) else lane


def _placed_before_and_after(
    before: EpisodeProject,
    candidate: EpisodeProject,
    track: Track,
    old_clips: Sequence[Clip],
    new_clips: Sequence[Clip],
    curve: str,
    defaults: dict[str, Any],
    *,
    has_raw_old: bool | None = None,
) -> tuple[list[PlacedSource], list[PlacedSource], tuple[Audio, str] | None]:
    return _cached_placed_before_and_after(
        before,
        candidate,
        track,
        old_clips,
        new_clips,
        curve,
        defaults,
        place_fn=placed_track_audio,
        has_raw_old=has_raw_old,
    )


@dataclass(frozen=True, slots=True)
class _EffectEmissionContext:
    """Shared context for emitting CutAudioEffect rows on one modified track."""

    track_id: str
    contributors: frozenset[str]
    contributors_by_clip: Mapping[str, frozenset[str]] | None
    before_plain: tuple[Audio, str] | None


def _effective_track_clips(lane: Track | None, track_id: str, clips: list[Clip]) -> list[Clip]:
    if not clips and lane and not lane.timeline_empty and lane.media and lane.media.duration_sec:
        return [full_span_clip(track_id, lane.media.duration_sec)]
    return clips


def _make_cut_audio_effect(
    ctx: _EffectEmissionContext,
    leaf: PlacedSource,
    start: float,
    end: float,
    join: CutJoin,
    *,
    retained: bool = False,
    envelope: GainRamp | MuteSampleEnvelope | None = None,
    before_leaf: PlacedSource | None = None,
) -> CutAudioEffect:
    source = leaf.source
    ids = (ctx.contributors_by_clip or {}).get(source.clip_id or "", ctx.contributors)
    valid_before = (
        before_leaf
        if before_leaf is not None
        and before_leaf.source.src_start <= start + SOURCE_GEOMETRY_TOLERANCE_SEC
        and before_leaf.source.src_end >= end - SOURCE_GEOMETRY_TOLERANCE_SEC
        else None
    )
    return CutAudioEffect(
        ctx.track_id,
        source.source_id,
        resolved_path(source.path),
        start,
        end,
        join,
        ids,
        retained,
        envelope,
        leaf.timeline_at(start),
        valid_before,
        before_plain_graph=ctx.before_plain,
    )


def _leaf_effect_envelopes(
    leaf: PlacedSource,
) -> list[tuple[float, float, CutJoin, bool, GainRamp | MuteSampleEnvelope | None]]:
    source = leaf.source
    result: list[tuple[float, float, CutJoin, bool, GainRamp | MuteSampleEnvelope | None]] = [
        (source.src_start, source.src_start, CutJoin.SPLICE, False, None),
        (source.src_end, source.src_end, CutJoin.SPLICE, False, None),
    ]
    for ramp in leaf.ramps:
        if _is_manual_long_fade(ramp, source):
            continue
        local = replace(
            ramp,
            start=max(source.src_start, leaf.source_at(ramp.start)),
            end=min(source.src_end, leaf.source_at(ramp.end)),
        )
        result.append((local.start, local.end, CutJoin.SPLICE, True, local))
    if source.mute_spans:
        rate = scoped_by_file(
            "complete_effect_probe",
            source.path,
            None,
            partial(_probe_on_miss, source.path),
        ).sample_rate
        for mute in source.mute_spans:
            samples = mute.samples(rate, source_start=source.src_start)
            result.append(
                (
                    max(source.src_start, samples.first / rate),
                    min(source.src_end, samples.last / rate),
                    CutJoin.MUTE,
                    False,
                    samples,
                )
            )
            if samples.fade_out + samples.fade_in <= samples.last - samples.first:
                for first, last in (
                    (samples.first, samples.first + samples.fade_out),
                    (samples.last - samples.fade_in, samples.last),
                ):
                    lo, hi = (
                        max(source.src_start, first / rate),
                        min(source.src_end, last / rate),
                    )
                    if lo < hi:
                        result.append((lo, hi, CutJoin.MUTE, True, samples))
    return result


def _collect_track_effects(
    ctx: _EffectEmissionContext,
    old: Sequence[PlacedSource],
    new: Sequence[PlacedSource],
    bindings: Sequence[int | None],
) -> list[CutAudioEffect]:
    effects: list[CutAudioEffect] = []
    surviving_by_occurrence: dict[int, list[tuple[float, float]]] = {}
    for leaf, binding in zip(new, bindings, strict=True):
        before_leaf = old[binding] if binding is not None else None
        if binding is not None:
            surviving_by_occurrence.setdefault(binding, []).append(
                (leaf.source.src_start, leaf.source.src_end)
            )
            if (
                before_leaf is not None
                and not leaf.source.mute_spans
                and leaf.source == before_leaf.source
                and (
                    (not leaf.ramps and not before_leaf.ramps)
                    or ramps_match_in_source(
                        leaf,
                        before_leaf,
                        is_manual_long_fade=_is_manual_long_fade,
                        tolerance=SOURCE_GEOMETRY_TOLERANCE_SEC,
                    )
                )
            ):
                continue
        previous = _leaf_effect_envelopes(before_leaf) if before_leaf is not None else []
        for start, end, join, retained, envelope in _leaf_effect_envelopes(leaf):
            if not any(
                prior_start <= start + SOURCE_GEOMETRY_TOLERANCE_SEC
                and end <= prior_end + SOURCE_GEOMETRY_TOLERANCE_SEC
                and (join, retained) == (prior_join, prior_retained)
                and _same_envelope(envelope, prior_envelope)
                for prior_start, prior_end, prior_join, prior_retained, prior_envelope in previous
            ):
                effects.append(
                    _make_cut_audio_effect(
                        ctx,
                        leaf,
                        start,
                        end,
                        join,
                        retained=retained,
                        envelope=envelope,
                        before_leaf=before_leaf,
                    )
                )
    for index, leaf in enumerate(old):
        surviving = surviving_by_occurrence.get(index)
        src_start, src_end = leaf.source.src_start, leaf.source.src_end
        if surviving == [(src_start, src_end)] and src_end > src_start:
            continue
        for start, end in subtract_intervals([(src_start, src_end)], surviving or ()):
            effects.append(
                _make_cut_audio_effect(ctx, leaf, start, end, CutJoin.SPLICE, before_leaf=leaf)
            )
    return effects


def completed_audio_effects(
    before: EpisodeProject,
    candidate: EpisodeProject,
    contributors: frozenset[str],
    *,
    defaults: dict[str, Any],
    contributors_by_clip: Mapping[str, frozenset[str]] | None = None,
    introduced_clips: frozenset[str] = frozenset(),
) -> tuple[CutAudioEffect, ...]:

    effects: list[CutAudioEffect] = []
    curve = str(defaults.get("render", {}).get("crossfade_curve", "tri"))
    with frozen_state():
        for track in candidate.tracks:
            before_track = before.track_by_id(track.id)
            raw_old = clips_for_track_readonly(before, track.id)
            raw_new = clips_for_track_readonly(candidate, track.id)
            if track == before_track and raw_old == raw_new:
                continue
            old_clips = _effective_track_clips(before_track, track.id, raw_old)
            new_clips = _effective_track_clips(track, track.id, raw_new)
            if old_clips == new_clips or _track_clips_only_shifted(
                before, candidate, before_track, track, old_clips, new_clips
            ):
                continue
            old, new, before_plain = _placed_before_and_after(
                before,
                candidate,
                track,
                old_clips,
                new_clips,
                curve,
                defaults,
                has_raw_old=bool(raw_old),
            )
            bindings = _before_occurrences(old, new, introduced_clips)
            ctx = _EffectEmissionContext(
                track_id=track.id,
                contributors=contributors,
                contributors_by_clip=contributors_by_clip,
                before_plain=before_plain,
            )
            effects.extend(_collect_track_effects(ctx, old, new, bindings))
    return tuple(effects)


def _is_manual_long_fade(ramp: GainRamp, source: SourceAudio) -> bool:
    """Whether ``ramp`` is the clip fade of ``LONG_FADE_SEC`` or more that its source was asked for.

    A manual long fade is shaped over speech on purpose, so it is not a ramp a cut must find
    in dead air. A cut inside or near it can still change the ramp: the render shortens a fade
    its clip has no room for, so splitting the clip can shorten it. That changed ramp is not a finding;
    the cut's own removed span, assessed on the recording, is. The requested length decides,
    not the shortened ramp, so a long fade a split cut short stays one.
    """
    requested = source.fade_in_sec if ramp.rising else source.fade_out_sec
    return ramp.clip_fade and requested >= LONG_FADE_SEC


def _same_envelope(
    new: GainRamp | MuteSampleEnvelope | None, prior: GainRamp | MuteSampleEnvelope | None
) -> bool:
    """Whether two envelopes are the same, ramp times compared within the geometry tolerance.

    A ripple shifts a downstream ramp by a float subtraction that leaves ~1e-14 of drift, so
    exact equality would call every unchanged downstream ramp a new effect.
    """
    if isinstance(new, GainRamp) and isinstance(prior, GainRamp):
        return (
            new.rising == prior.rising
            and new.curve == prior.curve
            and abs(new.start - prior.start) <= SOURCE_GEOMETRY_TOLERANCE_SEC
            and abs(new.end - prior.end) <= SOURCE_GEOMETRY_TOLERANCE_SEC
        )
    return new == prior


def _same_recording_leaves(old: Sequence[PlacedSource]) -> Callable[[SourceAudio], list[int]]:
    """Indexes of the ``old`` leaves that play ``source``'s recording, ascending.

    Leaves are grouped by source id, fill flag and path, so each distinct path pair within
    a source id and fill group is compared once however many leaves play it. Paths are
    compared in order of their first leaf, so the first comparison to raise is the one an
    all-pairs scan reaches first.
    """
    by_path: dict[tuple[str | None, bool], dict[Path, list[int]]] = {}
    for index, previous in enumerate(old):
        paths = by_path.setdefault((previous.source.source_id, previous.source.is_fill), {})
        paths.setdefault(previous.source.path, []).append(index)
    found: dict[tuple[str | None, bool, Path], list[int]] = {}

    def matching(source: SourceAudio) -> list[int]:
        key = (source.source_id, source.is_fill, source.path)
        if key not in found:
            found[key] = sorted(
                index
                for path, indexes in by_path.get(key[:2], {}).items()
                if same_recording(path, source.path)
                for index in indexes
            )
        return found[key]

    return matching


def _before_occurrences(
    old: Sequence[PlacedSource],
    new: Sequence[PlacedSource],
    introduced_clips: frozenset[str],
) -> list[int | None]:
    """Bind each surviving renderer leaf without conflating repeated source plays."""

    before_ids = {leaf.source.clip_id for leaf in old}
    bindings: list[int | None] = [None] * len(new)
    same_old_recording = _same_recording_leaves(old)
    origins_by_recording: dict[
        tuple[str | None, bool, Path], dict[str | None, int | list[int]]
    ] = {}
    parents_by_clip: dict[str | None, list[tuple[PlacedSource, PlacedSource]]] = {}
    non_fills: list[int] = []
    fills: list[int] = []
    for i, leaf in enumerate(new):
        (fills if leaf.source.is_fill else non_fills).append(i)
    order: Sequence[int] = non_fills + fills if fills else range(len(new))
    has_fills = bool(fills)
    for position in order:
        leaf = new[position]
        source = leaf.source
        cid = source.clip_id
        if cid in introduced_clips:
            continue
        qualified = same_old_recording(source)
        origin = cid if cid in before_ids else clip_split_origin(cid, before_ids)
        known_origin = origin in before_ids
        start_limit = source.src_start + SOURCE_GEOMETRY_TOLERANCE_SEC
        end_limit = source.src_end - SOURCE_GEOMETRY_TOLERANCE_SEC

        matches: list[int] = []
        if known_origin:
            recording_key = (source.source_id, source.is_fill, source.path)
            by_origin = origins_by_recording.get(recording_key)
            if by_origin is None:
                by_origin = _build_by_origin(old, qualified)
                origins_by_recording[recording_key] = by_origin
            origin_entry = by_origin.get(origin)
            if isinstance(origin_entry, int):
                old_src = old[origin_entry].source
                if old_src.src_start <= start_limit and old_src.src_end >= end_limit:
                    if not source.is_fill:
                        bindings[position] = origin_entry
                        if has_fills:
                            parents_by_clip.setdefault(cid, []).append((leaf, old[origin_entry]))
                        continue
                    matches = [origin_entry]
            elif origin_entry is not None:
                matches = [
                    index
                    for index in origin_entry
                    if old[index].source.src_start <= start_limit
                    and old[index].source.src_end >= end_limit
                ]

        if not matches:
            containing = [
                i
                for i in qualified
                if old[i].source.src_start <= start_limit and old[i].source.src_end >= end_limit
            ]
            if not containing and not source.is_fill:
                # A trim that extends a clip's edge keeps all of the clip's old audio inside the new
                # leaf; that old leaf is the one this leaf continues, not a removal.
                containing = [
                    i
                    for i in qualified
                    if old[i].source.clip_id == cid
                    and source.src_start <= old[i].source.src_start + SOURCE_GEOMETRY_TOLERANCE_SEC
                    and source.src_end >= old[i].source.src_end - SOURCE_GEOMETRY_TOLERANCE_SEC
                ]
            matches = (
                [i for i in containing if old[i].source.clip_id == origin]
                if known_origin
                else containing
            )
        if source.is_fill:
            parents = parents_by_clip.get(cid, [])
            matches = [
                i
                for i in matches
                if any(
                    old[i].source.clip_id == prior.source.clip_id
                    and abs(
                        old[i].timeline_start
                        - old[i].source.src_start
                        - leaf.timeline_start
                        + source.src_start
                        - prior.timeline_start
                        + prior.source.src_start
                        + parent.timeline_start
                        - parent.source.src_start
                    )
                    <= SOURCE_GEOMETRY_TOLERANCE_SEC
                    for parent, prior in parents
                )
            ]
        if len(matches) > 1:
            raise DuplicateSourceOccurrence("ambiguous BEFORE source occurrence")
        if matches:
            bindings[position] = matches[0]
            if not source.is_fill and has_fills:
                parents_by_clip.setdefault(cid, []).append((leaf, old[matches[0]]))
    _check_duplicate_replays(new, bindings, replays_fn=_replays_source)
    return bindings


def _replays_source(a: PlacedSource, b: PlacedSource) -> bool:
    """Whether two leaves bound to one old leaf play the same source audio twice.

    Widened ranges that overlap are a replay, except between the two leaves a blending join
    itself placed together.
    """

    tolerance = SOURCE_GEOMETRY_TOLERANCE_SEC
    widened_overlap = min(a.source.src_end, b.source.src_end) - max(
        a.source.src_start, b.source.src_start
    )
    if widened_overlap <= tolerance:
        return False
    first, second = (a, b) if a.timeline_start <= b.timeline_start else (b, a)
    return not _joined_partners(first, second)


def _joined_partners(first: PlacedSource, second: PlacedSource) -> bool:
    """Whether a blending join placed `second` directly after `first` over contiguous ranges."""

    tolerance = SOURCE_GEOMETRY_TOLERANCE_SEC
    left, right = first.source, second.source
    if left.reach_out <= 0 or right.reach_in <= 0:
        return False
    if abs(left.nominal_end - right.nominal_start) > tolerance:
        return False
    overlap = left.reach_out * first.rate + right.reach_in * second.rate
    joined_at = first.timeline_start + (left.src_end - left.src_start) * first.rate - overlap
    return abs(second.timeline_start - joined_at) <= tolerance


@dataclass(frozen=True)
class PadEffect:
    edit_id: str
    plan: RoomTonePad
    clip_ids: frozenset[str]


def native_pad_origins() -> dict[str, PadEffect]:
    """Native tile IDs and original insertion effects, retained only for this batch."""
    return scoped("cut_pad_origins", dict)


def pause_edge_clips(project: EpisodeProject, edge: PauseEdgeFade) -> list[Clip]:
    candidates = [
        clip for clip in clips_for_track(project, edge.track_id) if clip.source_id == edge.source_id
    ]
    if not candidates:
        return []
    try:
        media = recording_audio_path(project, edge.track_id, edge.source_id).resolve(strict=True)
    except (CodedError, OSError, ValueError):
        return []
    if not same_recording(media, edge._media):
        return []
    is_left = edge.side == "left"
    return [
        clip
        for clip in candidates
        if abs((clip.source_end if is_left else clip.source_start) - edge.source_sec) <= 1e-6
        and abs((clip.timeline_end if is_left else clip.timeline_start) - edge.timeline_sec) <= 1e-6
        and clip.source_start <= edge.source_start + 1e-6
        and clip.source_end >= edge.source_end - 1e-6
    ]


def unremoved_source_holds(
    before: EpisodeProject,
    candidate: EpisodeProject,
    accepted: Sequence[EditDecision],
) -> list[CutScopeHold]:
    """Check once across ``candidate.clips`` that none of ``accepted`` still play."""
    if not accepted:
        return []
    new_rows = candidate.editorial.edit_log[len(before.editorial.edit_log) :]
    written_by_edit = first_written_by_edit(accepted, index_rows_by_decision(new_rows))
    bad = find_unremoved_sources(before, candidate, accepted, written_by_edit, native_pad_origins())
    return [
        CutScopeHold(edit_id, (), "source_geometry", detail="source_receipt")
        for edit_id in sorted(bad)
    ]


def _log_append_valid(
    old: Sequence[Any],
    rows: Sequence[Any],
    new_rows: Sequence[Any],
    tail_state: TailReceiptState | None,
) -> bool:
    if tail_state is None:
        return (
            len(rows) >= len(old)
            and rows[: len(old)] == old
            and len({row.id for row in rows}) == len(rows)
        )
    if len(rows) < len(old):
        return False
    seen_tail: set[str] = set()
    for row in new_rows:
        if row.id in seen_tail or row.id in tail_state.known_row_ids:
            return False
        seen_tail.add(row.id)
    return True


def _bad_row_tracks_or_bounds(
    new_rows: Sequence[Any], candidate_track_ids: set[str], ids: frozenset[str]
) -> set[str]:
    bad: set[str] = set()
    for row in new_rows:
        if any(track_id not in candidate_track_ids for track_id in row.track_ids):
            bad.update(row.decision_ids or ids)
        for lo, hi in ((row.source_start, row.source_end), (row.timeline_start, row.timeline_end)):
            if (
                lo is not None
                and hi is not None
                and (not math.isfinite(lo) or not math.isfinite(hi) or lo < 0 or hi < lo)
            ):
                bad.update(row.decision_ids or ids)
    return bad


def _removal_receipts_bad(
    before: EpisodeProject,
    candidate: EpisodeProject,
    new_rows: Sequence[Any],
    *,
    removal: RippleRemoval,
    clip_ids: tuple[str, ...],
    ids: frozenset[str],
) -> set[str]:
    if clip_ids:
        selected = [clip for clip in before.clips if clip.id in clip_ids]
        if len(selected) != len(set(clip_ids)) or len(new_rows) != 1:
            return set(ids)
        row = new_rows[0]
        if row.params.get("mode") == "ripple":
            expected_spans = {
                tid: [list(span) for span in removal.spans]
                for tid in ripple_track_ids(before, removal.edited_track_ids)
            }
        else:
            expected_spans = {}
            for clip in sorted(selected, key=lambda c: c.timeline_start, reverse=True):
                expected_spans.setdefault(clip.track_id, []).append(
                    [clip.timeline_start, clip.timeline_end]
                )
        if (
            row.params.get("cut_spans") != expected_spans
            or row.params.get("clip_ids") != list(clip_ids)
            or any(clip.id in clip_ids for clip in candidate.clips)
        ):
            return set(ids)
        return set()

    bad: set[str] = set()
    if {(row.timeline_start, row.timeline_end) for row in new_rows} != set(removal.spans):
        bad.update(ids)
    for row in new_rows:
        if row.timeline_start is None or row.timeline_end is None:
            bad.update(ids)
            continue
        expected = seam_source_by_track(
            {tid: clips_for_track(before, tid) for tid in row.track_ids},
            row.timeline_start,
            row.timeline_end,
        )
        if row.params.get("per_track_source") != expected:
            bad.update(ids)
    return bad


def _accepted_decision_bad(
    before: EpisodeProject,
    candidate: EpisodeProject,
    accepted: Sequence[EditDecision],
    new_rows: Sequence[Any],
    *,
    tail_state: TailReceiptState | None,
    pad_origins: dict[str, PadEffect],
) -> set[str]:
    bad: set[str] = set()
    old = before.editorial.edit_log
    prior_decision_ids = (
        tail_state.known_decision_ids
        if tail_state is not None
        else ({did for row in old for did in row.decision_ids} if accepted else frozenset())
    )
    written_by_decision = index_rows_by_decision(new_rows) if accepted else {}
    written_by_edit = first_written_by_edit(accepted, written_by_decision)
    for edit in accepted:
        if edit.exact_range is not None and edit.type not in (
            EditDecisionType.REMOVE,
            EditDecisionType.MUTE,
        ):
            bad.add(edit.id)
        written = written_by_decision.get(edit.id)
        if edit.id in prior_decision_ids or not written:
            bad.add(edit.id)
            continue
        # A removal of several spans writes one row per span; every one must match the edit.
        for row in written:
            if edit.exact_range is None and (row.source_start, row.source_end) != (
                edit.start,
                edit.end,
            ):
                bad.add(edit.id)
            if (
                edit.source_timeline_span is not None
                and row.params.get("source_id") != edit.source_id
            ):
                bad.add(edit.id)
    if tail_state is None and accepted:
        remaining = [edit for edit in accepted if edit.id in written_by_edit and edit.id not in bad]
        bad.update(
            find_unremoved_sources(before, candidate, remaining, written_by_edit, pad_origins)
        )
    return bad


def complete_effect_receipts(
    before: EpisodeProject,
    candidate: EpisodeProject,
    accepted: Sequence[EditDecision] = (),
    *,
    operation_ids: frozenset[str] = frozenset(),
    removal: RippleRemoval | None = None,
    trim: TrimPlan | None = None,
    clip_ids: tuple[str, ...] = (),
    tail_state: TailReceiptState | None = None,
) -> list[CutScopeHold]:
    pad_origins = native_pad_origins()
    old = before.editorial.edit_log
    rows = candidate.editorial.edit_log
    ids = operation_ids | frozenset(edit.id for edit in accepted)
    new_rows = rows[len(old) :]
    bad: set[str] = set()
    if not _log_append_valid(old, rows, new_rows, tail_state):
        bad.update(ids)
    candidate_track_ids = {track.id for track in candidate.timeline.tracks}
    bad.update(_bad_row_tracks_or_bounds(new_rows, candidate_track_ids, ids))
    if trim is not None:
        if not trim_receipt_ok(before, candidate, new_rows, trim):
            bad.update(ids)
    elif removal is not None:
        bad.update(
            _removal_receipts_bad(
                before,
                candidate,
                new_rows,
                removal=removal,
                clip_ids=clip_ids,
                ids=ids,
            )
        )
    bad.update(
        _accepted_decision_bad(
            before,
            candidate,
            accepted,
            new_rows,
            tail_state=tail_state,
            pad_origins=pad_origins,
        )
    )
    return [
        CutScopeHold(edit_id, (), "source_geometry", detail="source_receipt")
        for edit_id in sorted(bad)
    ]

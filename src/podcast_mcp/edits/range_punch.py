from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, NamedTuple

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.edits.edit_log import RANGE_MUTE_SOURCE_SPANS, archive_decision
from podcast_mcp.edits.range_target import WORDS_SCOPE
from podcast_mcp.edits.word_mutes import clip_place, mute_on_siblings
from podcast_mcp.engines.clips_ops import punch_timeline_range_from_clips, set_track_clips
from podcast_mcp.engines.mute_regions import add_source_mute, range_mute_regions, spans_touch
from podcast_mcp.engines.split_lanes import own_silence, words_in
from podcast_mcp.models import (
    Clip,
    ClipMuteRegion,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
    UnmuteSource,
    UnmuteSpan,
)
from podcast_mcp.models.editorial import ExactRangeTarget, RangeInterval

RangePlan = tuple[EditDecision, ExactRangeTarget]

_PriorMute = tuple[str, Sequence[ClipMuteRegion]]
_SpanKey = tuple[str, str | None, int, int]
_BatchWrite = tuple[str, str, str, str | None, bool, float, float]


class RangeWrites(NamedTuple):
    written: dict[str, dict[_SpanKey, UnmuteSpan]]
    inexact: set[str]
    batch_writes: list[_BatchWrite]
    # The recording seconds that an edit muted on the lanes it names, and where its clips have them.
    muted: dict[str, list[tuple[Clip, float, float]]]

    def opens(self, edit_id: str, span: UnmuteSpan) -> None:
        key = (span.track_id, span.source_id, round(span.start * 1e6), round(span.end * 1e6))
        self.written.setdefault(edit_id, {})[key] = span


_OwnSilence = Callable[[tuple[float, float]], list[tuple[float, float]]]


def _touches_region(
    regions: Sequence[ClipMuteRegion], start: float, end: float, own: _OwnSilence
) -> bool:
    """True when a region overlaps or abuts ``[start, end)``, so a restore could not be exact.

    ``own`` takes off what only a speaker split silences there: Restore leaves that alone.
    """
    return any(
        spans_touch(r.start_s, r.end_s, start, end)
        and (
            r.gain_db is not None
            or r.fill is not None
            or any(spans_touch(lo, hi, start, end) for lo, hi in own((r.start_s, r.end_s)))
        )
        for r in regions
    )


def _same_source_neighbour_holds(
    neighbours: Iterable[_PriorMute], clip_id: str, start: float, end: float, own: _OwnSilence
) -> bool:
    """True when another clip of this recording on the track already mutes near the span.

    Restore takes the span back from every clip of the recording, so such a region would go too.
    """
    return any(
        _touches_region(regions, start, end, own)
        for other_id, regions in neighbours
        if other_id != clip_id
    )


def _mute_clip_range(
    clip: Clip,
    edit_id: str,
    start: float,
    end: float,
    regions_before_edit: dict[str, list[ClipMuteRegion]],
    prior_mutes: dict[tuple[str, str | None], list[_PriorMute]],
    writes: RangeWrites,
    own: _OwnSilence,
) -> None:
    for mute_region in range_mute_regions(clip, start, end, ClipMuteRegion, clip.mute_regions):
        start_s, end_s = mute_region.start_s, mute_region.end_s
        same_list_before = regions_before_edit.setdefault(edit_id, list(clip.mute_regions))
        wrote = add_source_mute(clip, mute_region)
        opens = own((start_s, end_s))
        exact = (
            wrote
            and bool(opens)
            and not _touches_region(same_list_before, start_s, end_s, own)
            and not _same_source_neighbour_holds(
                prior_mutes.get((clip.track_id, clip.source_id), ()), clip.id, start_s, end_s, own
            )
        )
        if wrote:
            writes.batch_writes.append(
                (edit_id, clip.id, clip.track_id, clip.source_id, False, start_s, end_s)
            )
            writes.muted.setdefault(edit_id, []).append((clip, start_s, end_s))
        if not exact:
            writes.inexact.add(edit_id)
            continue
        for lo, hi in opens:
            writes.opens(
                edit_id,
                UnmuteSpan(track_id=clip.track_id, source_id=clip.source_id, start=lo, end=hi),
            )


def _mute_words_on_siblings(
    project: EpisodeProject,
    published: EpisodeProject,
    plans: Sequence[RangePlan],
    prior_mutes: Mapping[tuple[str, str | None], list[_PriorMute]],
    writes: RangeWrites,
) -> None:
    """Words chosen in the script go silent on every lane of their split, in the same edit."""
    for edit, target in plans:
        if edit.type != EditDecisionType.MUTE or edit.scope != WORDS_SCOPE:
            continue
        for track_id in target.track_ids:
            own_recording = published.equivalent_source_ids(track_id, None)
            muted = [
                (clip, start, end)
                for clip, start, end in writes.muted.get(edit.id, ())
                if clip.track_id == track_id and clip.source_id in own_recording
            ]
            if not muted:
                continue
            spans = [(start, end) for _clip, start, end in muted]
            for opens in mute_on_siblings(
                project,
                published,
                track_id,
                None,
                words_in(published, track_id, spans),
                ClipMuteRegion(start_s=spans[0][0], end_s=spans[0][1]),
                places={clip_place(clip) for clip, _start, _end in muted},
            ):
                writes.opens(edit.id, opens)
                lane, start, end = opens.track_id, opens.start, opens.end
                writes.batch_writes.append((edit.id, "", lane, None, False, start, end))
                own = own_silence(published, lane)
                if _same_source_neighbour_holds(
                    prior_mutes.get((lane, None), ()), "", start, end, own
                ):
                    writes.inexact.add(edit.id)


def write_range_edits(
    project: EpisodeProject,
    published: EpisodeProject,
    plans: Sequence[RangePlan],
    *,
    defaults: EffectiveConfig,
) -> RangeWrites:
    prior_mutes: dict[tuple[str, str | None], list[_PriorMute]] = {}
    if any(edit.type == EditDecisionType.MUTE for edit, _target in plans):
        for other in published.clips:
            if other.mute_regions:
                prior_mutes.setdefault((other.track_id, other.source_id), []).append(
                    (other.id, other.mute_regions)
                )
    operations: dict[str, list[tuple[str, EditDecisionType, RangeInterval]]] = {}
    # An edit whose write Restore could not take back exactly stays a history-only record.
    writes = RangeWrites({}, set(), [], {})
    track_ids: set[str] = set()
    clip_ids = {clip.id for clip in project.clips}
    for edit, target in plans:
        track_ids.update(c.track_id for c in target.clips)
        for clip in target.clips:
            if clip.id not in clip_ids:
                project.clips.append(clip.model_copy(deep=True))
                clip_ids.add(clip.id)
            operations.setdefault(clip.id, []).extend(
                (edit.id, edit.type, interval) for interval in target.intervals
            )
    for tid in sorted(track_ids):
        replacements: list[Clip] = []
        own = own_silence(published, tid)
        for original in project.clips:
            if original.track_id != tid:
                continue
            actions = operations.get(original.id)
            if not actions:
                replacements.append(original)
                continue
            clip = original.model_copy(deep=True)
            cuts: list[tuple[float, float]] = []
            regions_before_edit: dict[str, list[ClipMuteRegion]] = {}
            for edit_id, action, interval in actions:
                a = max(interval.start, clip.timeline_start)
                b = min(interval.end, clip.timeline_end)
                if b <= a:
                    continue
                if action == EditDecisionType.MUTE:
                    _mute_clip_range(
                        clip, edit_id, a, b, regions_before_edit, prior_mutes, writes, own
                    )
                else:
                    cuts.append((a, b))
            if not cuts:
                replacements.append(clip)
                continue
            remaining = [clip]
            for start, end in sorted(cuts):
                remaining = punch_timeline_range_from_clips(
                    remaining, start, end, defaults=defaults
                )
            replacements.extend(remaining)
        set_track_clips(project, tid, replacements)
        if not replacements:
            track = project.track_by_id(tid)
            if track is not None:
                track.timeline_empty = True
    _mute_words_on_siblings(project, published, plans, prior_mutes, writes)
    return writes


def archive_range_edits(
    project: EpisodeProject, plans: Sequence[RangePlan], writes: RangeWrites
) -> None:
    written, inexact, batch_writes, _muted = writes
    # Restore takes a span from every clip of its recording, so two edits of one batch that
    # touch each other, on any clip, would carve each other: neither can be undone alone.
    for i, (edit_a, _c, write_track, source, off, lo, hi) in enumerate(batch_writes):
        for edit_b, _d, other_track, other_source, off_b, lo_b, hi_b in batch_writes[i + 1 :]:
            if (
                edit_a != edit_b
                and (write_track, source, off) == (other_track, other_source, off_b)
                and spans_touch(lo, hi, lo_b, hi_b)
            ):
                inexact.update((edit_a, edit_b))
    history_only_writes: dict[str, list[dict[str, Any]]] = {}
    for edit_id, _, track_id, source_id, _, start_s, end_s in batch_writes:
        if edit_id in inexact:
            span = UnmuteSpan(track_id=track_id, source_id=source_id, start=start_s, end=end_s)
            history_only_writes.setdefault(edit_id, []).append(span.model_dump(mode="json"))
    muted_on: dict[str, dict[str, None]] = {}
    for edit_id, _clip, track_id, *_rest in batch_writes:
        muted_on.setdefault(edit_id, {})[track_id] = None
    for edit, target in plans:
        spans = written.get(edit.id)
        archive_decision(
            project,
            edit,
            inverse=(
                UnmuteSource(spans=list(spans.values()))
                if spans and edit.id not in inexact and edit.type == EditDecisionType.MUTE
                else None
            ),
            operation="edit_selected_range",
            timeline_start=target.intervals[0].start,
            timeline_end=target.intervals[-1].end,
            track_ids=list(dict.fromkeys([*target.track_ids, *muted_on.get(edit.id, ())])),
            params={
                "exact_range": target.model_dump(mode="json"),
                "action_id": edit.id,
                "action": "mute" if edit.type == EditDecisionType.MUTE else "cut",
                **(
                    {RANGE_MUTE_SOURCE_SPANS: history_only_writes[edit.id]}
                    if edit.id in history_only_writes
                    else {}
                ),
            },
        )

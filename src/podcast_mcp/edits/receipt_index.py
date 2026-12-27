"""Indexing and tail verification helpers for :mod:`podcast_mcp.edits.cut_effects`."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from itertools import accumulate
from typing import TYPE_CHECKING, NamedTuple

from podcast_mcp.engines.clip_origin import origin_resolver
from podcast_mcp.engines.clips_ops import clip_split_origin
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.models import (
    AppliedEditRecord,
    Clip,
    EditDecision,
    EditDecisionType,
    EpisodeProject,
)
from podcast_mcp.util.timebase import SourceSec

if TYPE_CHECKING:
    from podcast_mcp.edits.cut_effects import PadEffect
    from podcast_mcp.edits.ripple import TrimPlan


class TailReceiptState(NamedTuple):
    """Running log-ID and decision-ID sets for tail-only batch receipt verification."""

    known_row_ids: set[str] | frozenset[str]
    known_decision_ids: set[str] | frozenset[str]


def is_recorded_pad(
    clip: Clip,
    pad_origins: Mapping[str, PadEffect],
    written_by_edit: Mapping[str, AppliedEditRecord],
    pad_origin_keys: set[str | None] | None = None,
) -> bool:
    """A native pad clip that the edit which laid it recorded: its window and its samples."""
    if not pad_origins:
        return False
    keys: set[str | None] = set(pad_origins) if pad_origin_keys is None else pad_origin_keys
    origin = pad_origins.get(clip_split_origin(clip.id, keys) or "")
    row = written_by_edit.get(origin.edit_id) if origin is not None else None
    return (
        origin is not None
        and row is not None
        and row.timeline_start is not None
        and origin.plan.at_time >= row.timeline_start - 1e-6
        and origin.plan.at_time + origin.plan.seconds
        <= row.timeline_start + float(row.params.get("replace_gap_sec") or 0) + 1e-6
        and any(
            sample["track_id"] == clip.track_id
            and sample.get("source_id") == clip.source_id
            and clip.source_start >= sample["source_start"] - 1e-6
            and clip.source_end <= sample["source_end"] + 1e-6
            for sample in row.params.get("pad_samples", [])
        )
    )


@dataclass(frozen=True)
class SourceIntervalIndex:
    """Sorted source intervals with prefix max ``source_end`` for ``O(log C)`` overlap queries."""

    clips: tuple[Clip, ...]
    starts: tuple[float, ...]
    end_reach: tuple[float, ...]

    @classmethod
    def build(cls, clips: list[Clip]) -> SourceIntervalIndex:
        ordered = tuple(sorted(clips, key=lambda clip: clip.source_start))
        return cls(
            ordered,
            tuple(clip.source_start for clip in ordered),
            tuple(accumulate((clip.source_end for clip in ordered), max)),
        )

    def played_sec(
        self,
        lo: float,
        hi: float,
        pad_origins: Mapping[str, PadEffect],
        pad_origin_keys: set[str | None] | None,
        written_by_edit: Mapping[str, AppliedEditRecord],
    ) -> float:
        """How long the clips play ``[lo, hi)``, twice over where two do; recorded pads aside."""
        if hi - lo <= 1e-6:
            return 0.0
        start, stop = bisect_left(self.end_reach, lo), bisect_right(self.starts, hi)
        return sum(
            played
            for clip in self.clips[start:stop]
            if (played := min(hi, clip.source_end) - max(lo, clip.source_start)) > 1e-6
            and (
                pad_origin_keys is None
                or not is_recorded_pad(clip, pad_origins, written_by_edit, pad_origin_keys)
            )
        )


def build_clip_source_index(
    candidate: EpisodeProject,
) -> dict[tuple[str, str | None], SourceIntervalIndex]:
    """Group ``candidate.clips`` by ``(playing_track_id, source_id)`` into interval indices."""
    origin = origin_resolver(candidate)
    takes_by_source: dict[str, set[str]] = {}
    for transcript in candidate.transcripts:
        if transcript.source_id is not None:
            takes_by_source.setdefault(transcript.source_id, set()).add(transcript.track_id)
    grouped: dict[tuple[str, str | None], list[Clip]] = {}
    for clip in candidate.clips:
        origin_tid = origin(clip)
        grouped.setdefault((origin_tid, clip.source_id), []).append(clip)
        if clip.source_id is not None:
            for take_tid in takes_by_source.get(clip.source_id, ()):
                if take_tid != origin_tid:
                    grouped.setdefault((take_tid, clip.source_id), []).append(clip)
    return {key: SourceIntervalIndex.build(clips) for key, clips in grouped.items()}


def should_check_source_absent(edit: EditDecision, row: AppliedEditRecord) -> bool:
    return (
        edit.type is EditDecisionType.REMOVE
        and edit.exact_range is None
        and edit.track_id is not None
        and not row.params.get("mute")
    )


def index_rows_by_decision(
    rows: Sequence[AppliedEditRecord],
) -> dict[str, list[AppliedEditRecord]]:
    by_decision: dict[str, list[AppliedEditRecord]] = {}
    for row in rows:
        for decision_id in row.decision_ids:
            by_decision.setdefault(decision_id, []).append(row)
    return by_decision


def first_written_by_edit(
    accepted: Sequence[EditDecision],
    written_by_decision: Mapping[str, list[AppliedEditRecord]],
) -> dict[str, AppliedEditRecord]:
    return {
        edit.id: min(written, key=lambda row: row.timeline_start or 0.0)
        for edit in accepted
        if (written := written_by_decision.get(edit.id))
    }


def find_unremoved_sources(
    before: EpisodeProject,
    candidate: EpisodeProject,
    accepted: Sequence[EditDecision],
    written_by_edit: Mapping[str, AppliedEditRecord],
    pad_origins: Mapping[str, PadEffect],
) -> set[str]:
    checks = [
        (edit, row)
        for edit in accepted
        if (row := written_by_edit.get(edit.id)) is not None
        and should_check_source_absent(edit, row)
    ]
    if not checks:
        return set()
    pad_origin_keys: set[str | None] | None = set(pad_origins) if pad_origins else None
    equiv_cache: dict[tuple[str, str | None], frozenset[str | None]] = {}

    def played_sec(
        index: Mapping[tuple[str, str | None], SourceIntervalIndex], edit: EditDecision
    ) -> float:
        assert edit.track_id is not None
        key = (edit.track_id, edit.source_id)
        if key not in equiv_cache:
            equiv_cache[key] = before.equivalent_source_ids(*key)
        return sum(
            bucket.played_sec(edit.start, edit.end, pad_origins, pad_origin_keys, written_by_edit)
            for sid in equiv_cache[key]
            if (bucket := index.get((edit.track_id, sid))) is not None
        )

    after = build_clip_source_index(candidate)
    left = [(edit, played) for edit, _row in checks if (played := played_sec(after, edit)) > 1e-6]
    if not left:
        return set()
    # A cut takes the words where the episode has them, and leaves a copy of their passage alone.
    was, timeline = build_clip_source_index(before), SessionTimeline(before)

    def elsewhere_sec(edit: EditDecision) -> float:
        assert edit.track_id is not None
        names = equiv_cache[edit.track_id, edit.source_id]
        start, end = SourceSec(edit.start), SourceSec(edit.end)
        places = timeline.map_placements_source_span(edit.track_id, names, start, end)
        once = sum(float(b - a) for a, b in places) <= edit.end - edit.start + 1e-6
        return 0.0 if once else played_sec(was, edit) - (edit.end - edit.start)

    return {edit.id for edit, played in left if played > elsewhere_sec(edit) + 1e-6}


def trim_receipt_ok(
    before: EpisodeProject,
    candidate: EpisodeProject,
    new_rows: Sequence[AppliedEditRecord],
    trim: TrimPlan,
) -> bool:
    original = next((clip for clip in before.clips if clip.id == trim.clip_id), None)
    clipped = next((clip for clip in candidate.clips if clip.id == trim.clip_id), None)
    if original is None or clipped is None or len(new_rows) != 1:
        return False
    row = new_rows[0]
    return not (
        (row.source_start, row.source_end, row.timeline_start, row.timeline_end)
        != (
            clipped.source_start,
            clipped.source_end,
            clipped.timeline_start,
            clipped.timeline_end,
        )
        or row.params.get("previous_source_start") != original.source_start
        or row.params.get("previous_source_end") != original.source_end
        or row.params.get("previous_timeline_start") != original.timeline_start
        or row.params.get("previous_timeline_end") != original.timeline_end
        or set(row.track_ids) != set(trim.track_ids)
        or any(
            not any(
                clip.id == move.clip_id
                and clip.track_id == move.track_id
                and abs(
                    (clip.source_start if trim.edge == "in" else clip.source_end) - move.source_sec
                )
                <= 1e-6
                for clip in candidate.clips
            )
            for move in trim.moves
        )
    )

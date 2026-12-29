from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, replace
from enum import Enum
from typing import Any

from podcast_mcp.models import AppliedEditRecord
from podcast_mcp.util.intervals import merge_intervals


class ImpactKind(Enum):
    CUT = "cut"
    MUTE = "mute"


Spans = dict[str, list[tuple[float, float]]]


@dataclass(frozen=True)
class RecordImpact:
    """What one ``editorial.edit_log`` record did to the audio, per track."""

    kind: ImpactKind
    spans_by_track: Spans
    pad_sec: float = 0.0
    leaves_gap: bool = False

    @property
    def shown_sec(self) -> float:
        """What a report says of this edit: what it saved, or its length when it saved no time."""
        if self.kind is ImpactKind.MUTE or self.leaves_gap:
            return self.span_sec
        return self.net_sec

    @property
    def span_sec(self) -> float:
        """Span length with overlaps across tracks counted once (a session ripple is one cut)."""
        return _spans_sec([s for spans in self.spans_by_track.values() for s in spans])

    def track_sec(self, track_id: str) -> float:
        return _spans_sec(self.spans_by_track[track_id])

    @property
    def net_sec(self) -> float:
        """Time the timeline actually shortened: the span minus the pad left behind, never negative.

        A cut that leaves a gap moves nothing, so it saves no time.
        """
        if self.kind is not ImpactKind.CUT or self.leaves_gap:
            return 0.0
        return max(0.0, self.span_sec - self.pad_sec)

    def net_track_sec(self, track_id: str) -> float:
        return 0.0 if self.leaves_gap else max(0.0, self.track_sec(track_id) - self.pad_sec)


def _spans_sec(spans: list[tuple[float, float]]) -> float:
    return sum(end - start for start, end in merge_intervals(spans))


def _decision_kind(record: AppliedEditRecord) -> ImpactKind:
    params = record.params
    if params.get("mute") is True or params.get("action") == "mute":
        return ImpactKind.MUTE
    return ImpactKind.CUT


def _always_cut(_record: AppliedEditRecord) -> ImpactKind:
    return ImpactKind.CUT


# Operations that change what is audible, keyed by ``AppliedEditRecord.operation``.
# Anything absent (splits, trims, moves, join rolls, gaps) is structural, not impact.
_IMPACT_KIND: dict[str, Callable[[AppliedEditRecord], ImpactKind]] = {
    "approve_edits": _decision_kind,
    "apply_prefix_edits": _decision_kind,
    "edit_selected_range": _decision_kind,
    "ripple_delete": _always_cut,
    "punch_delete": _always_cut,
    "ripple_delete_clips": _always_cut,
    "delete_clips": _always_cut,
}


def _span_pairs(raw: list[Any]) -> list[tuple[float, float]]:
    return [(float(start), float(end)) for start, end in raw]


def _record_spans(record: AppliedEditRecord) -> Spans:
    """Timeline spans per track; the source range stands in when no timeline range exists."""
    params = record.params
    exact = params.get("exact_range")
    if exact:
        spans = [(float(iv["start"]), float(iv["end"])) for iv in exact["intervals"]]
        return {tid: spans for tid in exact["track_ids"]}
    cut_spans = params.get("cut_spans")
    if cut_spans:
        return {tid: _span_pairs(raw) for tid, raw in cut_spans.items()}
    for start, end in (
        (record.timeline_start, record.timeline_end),
        (record.source_start, record.source_end),
    ):
        if start is not None and end is not None and end > start:
            return {tid: [(float(start), float(end))] for tid in record.track_ids}
    return {}


def _leaves_gap(record: AppliedEditRecord) -> bool:
    return (
        record.operation in {"punch_delete", "delete_clips"}
        or record.params.get("scope") == "track"
        or "exact_range" in record.params
    )


def _kept_pad_sec(record: AppliedEditRecord) -> float:
    """What came in place of the cut: a pause, or the re-recorded line somebody accepted."""
    if _leaves_gap(record):
        return 0.0
    line = record.params.get("replace") or {}
    return max(
        0.0,
        float(record.params.get("replace_gap_sec") or 0.0),
        float(line.get("inserted_s") or 0.0),
    )


def record_impact(record: AppliedEditRecord) -> RecordImpact | None:
    """Impact of an archived edit, or ``None`` for structural operations."""
    kind_of = _IMPACT_KIND.get(record.operation)
    if kind_of is None:
        return None
    kind = kind_of(record)
    return RecordImpact(
        kind=kind,
        spans_by_track=_record_spans(record),
        pad_sec=_kept_pad_sec(record) if kind is ImpactKind.CUT else 0.0,
        leaves_gap=kind is ImpactKind.CUT and _leaves_gap(record),
    )


def logged_impacts(
    records: Iterable[AppliedEditRecord],
) -> Iterator[tuple[AppliedEditRecord, RecordImpact]]:
    padded_edits: set[tuple[str, ...]] = set()
    for record in records:
        impact = record_impact(record)
        if impact is None:
            continue
        edit_key = tuple(record.decision_ids)
        if edit_key and edit_key in padded_edits:
            impact = replace(impact, pad_sec=0.0)
        if impact.kind is ImpactKind.CUT and impact.pad_sec:
            padded_edits.add(edit_key)
        yield record, impact

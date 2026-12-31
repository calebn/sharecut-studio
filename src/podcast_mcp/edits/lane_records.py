"""What earlier edits of a speaker split's recording say, on the lane that has the audio now."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from typing import Any

from podcast_mcp.edits.edit_log import (
    RANGE_MUTE_SOURCE_SPANS,
    history_only_mute_spans,
    recorded_source_spans,
)
from podcast_mcp.models import AppliedEditRecord, EpisodeProject, UnmuteSource, UnmuteSpan
from podcast_mcp.util.intervals import intersect_intervals, merge_intervals, subtract_intervals

_TRACK_PARAMS = frozenset(
    {
        "clips",
        "cut_spans",
        "exact_range",
        "pad_samples",
        "per_track_source",
        "skipped_track_ids",
        "split_source_by_track",
        "track_ids",
        RANGE_MUTE_SOURCE_SPANS,
    }
)
_EPS = 1e-9
_TOUCH_SEC = 1e-6

Span = tuple[float, float]


def share_unmutes(project: EpisodeProject, lane: str, owned: Mapping[str, Sequence[Span]]) -> None:
    """Hand each part of an earlier mute of ``lane`` to the lane that ``owned`` gives it.

    Restore then opens it there, or, where the mute can only be undone in History, knows
    that it still covers the audio there. Other recordings were never split and stay.
    """
    own = project.equivalent_source_ids(lane, None)

    def shared(span: UnmuteSpan, others: list[UnmuteSpan]) -> list[UnmuteSpan]:
        if span.track_id != lane or span.source_id not in own:
            return [span]
        if any(o.start <= span.start and o.end >= span.end for o in others):
            return [span]  # It muted the other lanes too.
        return [
            span.model_copy(update={"track_id": owner, "start": start, "end": end})
            for owner, spans in owned.items()
            for start, end in intersect_intervals([(span.start, span.end)], spans)
            if end > start + _EPS
        ] or [span]

    for record in project.editorial.edit_log:
        unmute = record.inverse if isinstance(record.inverse, UnmuteSource) else None
        written = unmute.spans if unmute is not None else history_only_mute_spans(record)
        if not any(span.track_id == lane for span in written):
            continue
        others = [] if unmute is not None else [o for o in written if o.track_id != lane]
        spans = together([part for span in written for part in shared(span, others)])
        if spans == written:
            continue
        if unmute is not None:
            unmute.spans = spans
        else:
            rows = [span.model_dump(mode="json") for span in spans]
            record.params = {**record.params, RANGE_MUTE_SOURCE_SPANS: rows}
        on = list(dict.fromkeys(span.track_id for span in spans))
        kept = [track_id for track_id in record.track_ids if track_id != lane or lane in on]
        record.track_ids = [*kept, *(track_id for track_id in on if track_id not in kept)]


def together(spans: list[UnmuteSpan]) -> list[UnmuteSpan]:
    """``spans``, with the parts of one mute that are on one lane again made into one."""
    out: list[UnmuteSpan] = []
    for span in sorted(spans, key=lambda s: (s.track_id, s.source_id or "", s.start)):
        last = out[-1] if out else None
        same = last is not None and (last.track_id, last.source_id) == (
            span.track_id,
            span.source_id,
        )
        if last is not None and same and span.start <= last.end + _TOUCH_SEC:
            out[-1] = last.model_copy(update={"end": max(last.end, span.end)})
        else:
            out.append(span)
    return out if len(out) < len(spans) else spans


def hand_gaps(project: EpisodeProject, lane: str, to: str, spans: Sequence[Span]) -> None:
    """Let the cuts that left a gap on ``lane`` alone name ``to``, once it has the gap."""
    own = project.equivalent_source_ids(lane, None)
    for record in project.editorial.edit_log:
        if record.inverse is not None or lane not in record.track_ids or to in record.track_ids:
            continue
        if record.params.get("action") == "mute" or record.params.get("mute"):
            continue
        taken = recorded_source_spans(record, lane)
        if not taken or any(source_id not in own for _, _, source_id in taken):
            continue
        cut = merge_intervals([(start, end) for start, end, _ in taken])
        if not subtract_intervals(cut, spans, epsilon=_TOUCH_SEC):
            rename_in_record(record, lane, to)


def rename_in_record(record: AppliedEditRecord, lane: str, to: str) -> None:
    """Let ``record`` name ``to`` wherever it names ``lane``, but in its inverse."""
    record.track_ids = _renamed(record.track_ids, lane, to)
    record.params = {
        key: _renamed(value, lane, to) if key in _TRACK_PARAMS else value
        for key, value in record.params.items()
    }


def _renamed(value: Any, lane: str, to: str) -> Any:
    if isinstance(value, dict):
        out = {key: _renamed(row, lane, to) for key, row in value.items() if key != lane}
        if lane in value:
            mine, theirs = _renamed(value[lane], lane, to), out.get(to)
            # What both had is a list of spans, or a pair of times that is the same on both.
            spans = isinstance(theirs, list) and any(isinstance(row, list) for row in theirs)
            out[to] = [*theirs, *mine] if theirs and spans else theirs or mine
        return out
    if isinstance(value, list):
        rows = [_renamed(row, lane, to) for row in value]
        return [row for n, row in enumerate(rows) if row != to or to not in rows[:n]]
    return to if value == lane else value


def named_lanes(names: Sequence[str], lost: Collection[str], found: Sequence[str]) -> list[str]:
    """``names`` with the lanes in ``found`` where the first one that is ``lost`` was."""
    new = [lane for lane in found if lane not in names]
    if not new:
        return list(names)
    at = next((n for n, name in enumerate(names) if name in lost), len(names))
    left = [name for name in names[:at] if name not in lost]
    return [*left, *new, *(name for name in names[at:] if name not in lost)]

"""Row-level timeline and word-flag mapping helpers for ``projection_mapper.py``."""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Collection, Iterable, Mapping, MutableMapping, Sequence
from typing import Any
from zlib import crc32

from podcast_mcp.engines.session_timeline import ZERO_LENGTH_WORD_PAD_SEC
from podcast_mcp.engines.utterance_runs import (
    RowTextKey,
    TrackWordSummary,
    covered_text_without_ignored,
    row_base_ordinals,
    row_word_ordinals,
    subset_flagged_word_indices,
    utterance_text,
)
from podcast_mcp.services.document.lane_recordings import LaneRecording, LaneRecordings
from podcast_mcp.util.intervals import HalfOpenIntervalIndex
from podcast_mcp.util.timebase import SourceSec
from podcast_mcp.util.word_spacing import is_unspaced


def word_split(words: Sequence[Any], ordinals: Iterable[int]) -> int:
    """Changes when these words are split otherwise, where the row's text has no spaces to show it."""
    return crc32(",".join(str(len(words[i].text)) for i in ordinals).encode())


def attach_word_splits(
    row: MutableMapping[str, Any],
    words: Sequence[Any],
    ordinals: Sequence[int],
    unheard: Collection[int],
) -> None:
    """The row's ``word_split``, and those of what a guest's text shows, where it hides words."""
    shown = [i for i in ordinals if not (words[i].suppressed or words[i].ignored)]
    heard = [i for i in shown if i not in unheard]
    row["word_split"] = word_split(words, ordinals)
    if len(shown) < len(ordinals):
        row["shown_word_split"] = word_split(words, shown)
    if len(heard) < len(shown):
        row["heard_word_split"] = word_split(words, heard)


def attach_row_word_flags(
    row: MutableMapping[str, Any],
    words: Sequence[Any],
    summary: TrackWordSummary,
    extra_indices: Sequence[int],
    struck_texts: dict[tuple[str, str | None], dict[RowTextKey, str]],
    words_key: tuple[str, str | None],
    *,
    span: tuple[float, float],
    boundary: Sequence[int],
    base_ordinals: Sequence[int],
) -> None:
    source_start, source_end = row["start"], row["end"]
    ignored_word_indices = (
        subset_flagged_word_indices(
            words,
            summary.ignored_indices,
            summary.ignored_intervals,
            source_start,
            source_end,
            "ignored",
            extra_indices=extra_indices,
            span=span,
        )
        if summary.ignored_indices
        else []
    )
    if ignored_word_indices:
        row["ignored_word_indices"] = ignored_word_indices
    if ignored_word_indices or summary.struck_texts:
        if words_key not in struck_texts:
            struck_texts[words_key] = dict(summary.struck_texts)
        text = str(row.get("text") or "")
        shown = struck_texts[words_key].get((source_start, source_end, text))
        if shown is None and (
            ignored_word_indices or any(getattr(words[i], "ignored", False) for i in boundary)
        ):
            shown = covered_text_without_ignored(
                words,
                summary.raw_intervals,
                source_start,
                source_end,
                text,
                has_ignored_word=bool(ignored_word_indices),
                boundary=boundary,
                span=span,
                base_ordinals=base_ordinals,
            )
        if shown is not None and shown != text:
            row["text_without_ignored"] = shown
    if summary.locked_indices:
        locked_word_indices = subset_flagged_word_indices(
            words,
            summary.locked_indices,
            summary.locked_intervals,
            source_start,
            source_end,
            "audibility_locked",
            extra_indices=extra_indices,
            span=span,
        )
        if locked_word_indices:
            row["locked_word_indices"] = locked_word_indices


def attach_row_heard_text(
    row: MutableMapping[str, Any],
    words: Sequence[Any],
    intervals: HalfOpenIntervalIndex,
    recording: LaneRecording,
    heard: LaneRecordings,
    *,
    span: tuple[float, float],
    boundary: Sequence[int],
    base_ordinals: Sequence[int],
    heard_spans: tuple[tuple[float, ...], tuple[float, ...]] | None,
) -> None:
    source_start, source_end = row["start"], row["end"]
    if not words:
        if not row["mappable"] or not heard.hears(recording, source_start, source_end, whole=True):
            row["unheard"] = True
        return
    if heard_spans is None:
        return
    text = str(row.get("text") or "")
    ordered = row_word_ordinals(
        words,
        intervals,
        source_start,
        source_end,
        text,
        boundary,
        span=span,
        base_ordinals=base_ordinals,
    )
    if not ordered:
        return
    starts, ends = heard_spans
    n = len(starts)
    if n:
        min_start = math.inf
        max_end = -math.inf
        has_non_ignored = False
        for i in ordered:
            w = words[i]
            if getattr(w, "ignored", False):
                continue
            has_non_ignored = True
            ws = w.start if type(w.start) is float else float(w.start)
            we = w.end if type(w.end) is float else float(w.end)
            if ws < min_start:
                min_start = ws
            pe = we if we > ws else ws + ZERO_LENGTH_WORD_PAD_SEC
            if pe > max_end:
                max_end = pe
        if not has_non_ignored:
            return
        at = bisect_right(ends, min_start)
        if at < n and starts[at] <= min_start and max_end <= ends[at]:
            return
    kept: list[int] = []
    unheard_seen = False
    for i in ordered:
        w = words[i]
        if getattr(w, "ignored", False):
            continue
        low, high = w.start, w.end
        at = bisect_right(ends, low)
        if (at < n and starts[at] <= low < high <= ends[at]) or LaneRecordings.hears_in_spans(
            starts, ends, low, high
        ):
            kept.append(i)
        else:
            unheard_seen = True
    if not unheard_seen:
        return
    if kept:
        row["heard_text"] = utterance_text([words[i] for i in kept])
    else:
        row["unheard"] = True


_INF = math.inf
_NEG_INF = -math.inf


def _to_finite_float(value: object) -> float | None:
    if type(value) is float:
        return value if _NEG_INF < value < _INF else None
    if type(value) is int:
        fval = float(value)
        return fval if _NEG_INF < fval < _INF else None
    if isinstance(value, int | float) and not isinstance(value, bool):
        fval = float(value)
        return fval if _NEG_INF < fval < _INF else None
    return None


def utterance_group_key(utterances: Sequence[dict[str, Any]]) -> tuple[Any, ...] | None:
    """Hashable key for a group of standard combined-utterance dicts, or ``None`` if non-standard."""
    items: list[tuple[str, str | None, str, float, float, str]] = []
    ninf, inf = _NEG_INF, _INF
    for u in utterances:
        if type(u) is not dict or len(u) != 6:
            return None
        try:
            tid = u["track_id"]
            sid = u["source_id"]
            spk = u["speaker"]
            txt = u["text"]
            start = u["start"]
            end = u["end"]
        except KeyError:
            return None
        if (
            type(tid) is not str
            or (sid is not None and type(sid) is not str)
            or type(spk) is not str
            or type(txt) is not str
        ):
            return None
        if type(start) is float and ninf < start < inf:
            s_val = start
        elif (s_maybe := _to_finite_float(start)) is not None:
            s_val = s_maybe
        else:
            return None
        if type(end) is float and ninf < end < inf:
            e_val = end
        elif (e_maybe := _to_finite_float(end)) is not None:
            e_val = e_maybe
        else:
            return None
        items.append((tid, sid, spk, s_val, e_val, txt))
    return tuple(items)


def finalize_recording_rows(
    rows: Sequence[MutableMapping[str, Any]],
    row_recordings: Sequence[LaneRecording],
    row_spans: Sequence[tuple[SourceSec, SourceSec]],
    words: Sequence[Any],
    summary: TrackWordSummary,
    *,
    words_key: tuple[str, str | None],
    edge_suppressed: Mapping[int, Sequence[int]],
    recordings: LaneRecordings,
    include_words: bool,
) -> tuple[list[list[int]], list[list[int]]]:
    """Attach word splits, flags, and heard text to one recording's mapped rows.

    Returns each row's word ordinals and, of those, the ones the timeline does not play.
    """
    struck_texts: dict[tuple[str, str | None], dict[RowTextKey, str]] = {}
    heard_spans_cache: dict[int, tuple[tuple[float, ...], tuple[float, ...]] | None] = {}
    row_ordinals: list[list[int]] = []
    row_unheard: list[list[int]] = []
    has_word_flags = bool(summary.ignored_indices or summary.struck_texts or summary.locked_indices)
    has_edge_suppressed = bool(edge_suppressed)
    boundary_by_start = summary.boundary_by_start
    has_boundaries = bool(boundary_by_start)
    has_words = bool(words)
    for position, (row, recording, span) in enumerate(
        zip(rows, row_recordings, row_spans, strict=True)
    ):
        extra_indices = edge_suppressed.get(position, ()) if has_edge_suppressed else ()
        if extra_indices:
            row["edge_suppressed_word_indices"] = sorted(extra_indices)
        raw_text = row.get("text")
        row_text = raw_text if type(raw_text) is str else str(raw_text or "")
        unspaced = is_unspaced(row_text)
        base_ordinals = row_base_ordinals(words, summary.raw_intervals, *span, summary=summary)
        ordinals: list[int] = []
        unheard: list[int] = []
        heard_checked = include_words or unspaced
        if heard_checked:
            ordinals = sorted({*base_ordinals, *extra_indices}) if extra_indices else base_ordinals
            unheard = recordings.unheard(recording, words, ordinals)
        if unspaced:
            attach_word_splits(row, words, ordinals, unheard)
        rec_id = id(recording)
        if rec_id in heard_spans_cache:
            heard_spans = heard_spans_cache[rec_id]
        else:
            heard_spans = heard_spans_cache[rec_id] = recordings.heard_spans(recording)
        boundary = boundary_by_start.get(row["end"], ()) if has_boundaries else ()
        if has_word_flags:
            attach_row_word_flags(
                row,
                words,
                summary,
                extra_indices,
                struck_texts,
                words_key,
                span=span,
                boundary=boundary,
                base_ordinals=base_ordinals,
            )
        if not (
            has_words and heard_spans is not None and heard_checked and not unheard and not boundary
        ):
            attach_row_heard_text(
                row,
                words,
                summary.raw_intervals,
                recording,
                recordings,
                span=span,
                boundary=boundary,
                base_ordinals=base_ordinals,
                heard_spans=heard_spans,
            )
        row_ordinals.append(ordinals)
        row_unheard.append(unheard)
    return row_ordinals, row_unheard

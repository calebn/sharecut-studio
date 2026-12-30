from __future__ import annotations

from bisect import bisect_right
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any
from zlib import crc32

from podcast_mcp.edits.timeline_span import (
    map_source_span_fields,
    timeline_span_dicts,
)
from podcast_mcp.engines.clips_ops import clips_for_track
from podcast_mcp.engines.session_timeline import (
    SessionTimeline,
    SourceSpanMapper,
    word_source_span,
)
from podcast_mcp.engines.utterance_runs import (
    RowTextKey,
    TrackWordSummary,
    covered_text_without_ignored,
    covered_word_ordinals,
    row_base_ordinals,
    row_word_ordinals,
    shown_runs,
    subset_flagged_word_indices,
    track_word_summary,
    utterance_speaker,
    utterance_text,
    word_in_source_window,
)
from podcast_mcp.models import (
    AppliedEditRecord,
    Clip,
    EpisodeProject,
    Transcript,
)
from podcast_mcp.services.collaboration import word_recordings
from podcast_mcp.services.document import (
    LaneRecording,
    LaneRecordings,
    boundary_word_index,
    clips_as_heard,
    heard_project,
)
from podcast_mcp.services.document import (
    map_pending_edits_to_timeline as map_pending_edits_to_timeline,
)
from podcast_mcp.util.batch_scope import frozen_state
from podcast_mcp.util.intervals import HalfOpenIntervalIndex
from podcast_mcp.util.timebase import SourceSec, TimelineSec
from podcast_mcp.util.tracks import wordless_tracks
from podcast_mcp.util.word_spacing import is_unspaced


def _flagged_word_indices_for_utterance(
    words: Sequence[Any],
    intervals: HalfOpenIntervalIndex,
    source_start: float,
    source_end: float,
    attr: str,
    *,
    extra_indices: Sequence[int] = (),
) -> list[int]:
    selected = {
        index
        for index in covered_word_ordinals(words, intervals, source_start, source_end)
        if bool(getattr(words[index], attr, False))
    }
    selected.update(
        index
        for index in extra_indices
        if index < len(words) and bool(getattr(words[index], attr, False))
    )
    return sorted(selected)


def _ignored_word_indices_for_utterance(
    words: Sequence[Any],
    intervals: HalfOpenIntervalIndex,
    source_start: float,
    source_end: float,
    *,
    extra_indices: Sequence[int] = (),
) -> list[int]:
    """Sorted per-track `word_index` values of ignored words overlapping the utterance (#633)."""
    return _flagged_word_indices_for_utterance(
        words, intervals, source_start, source_end, "ignored", extra_indices=extra_indices
    )


@dataclass(frozen=True, slots=True)
class _RowLookup:
    span: tuple[float, float]
    boundary: Sequence[int]
    base_ordinals: Sequence[int]
    heard_spans: tuple[tuple[float, ...], tuple[float, ...]] | None


def _attach_row_heard_text(
    row: dict[str, Any],
    words: Sequence[Any],
    intervals: HalfOpenIntervalIndex,
    recording: LaneRecording,
    heard: LaneRecordings,
    lookup: _RowLookup,
) -> None:
    source_start, source_end = row["start"], row["end"]
    if not words:
        if not row["mappable"] or not heard.hears(recording, source_start, source_end, whole=True):
            row["unheard"] = True
        return
    text = str(row.get("text") or "")
    ordered = row_word_ordinals(
        words,
        intervals,
        source_start,
        source_end,
        text,
        lookup.boundary,
        span=lookup.span,
        base_ordinals=lookup.base_ordinals,
    )
    spans = lookup.heard_spans
    if spans is None:
        return
    starts, ends = spans
    n = len(starts)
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


def _source_gap(word: Any, span: tuple[float, float]) -> float:
    """Source-time gap between ``word`` and an utterance window it lies outside."""
    return max(span[0] - float(word.end), float(word.start) - span[1])


def _edge_suppressed_word_indices(
    utterances: Sequence[dict[str, Any]],
    words_by_track: Mapping[Any, Sequence[Any]],
    intervals_by_track: Mapping[Any, HalfOpenIntervalIndex] | None = None,
    *,
    row_keys: Sequence[Any] | None = None,
    summaries_by_track: Mapping[Any, TrackWordSummary] | None = None,
) -> dict[int, list[int]]:
    """Attach edge-suppressed words to their nearest same-track utterance (#752)."""
    del intervals_by_track
    positions_by_track: dict[Any, list[int]] = {}
    for position, utterance in enumerate(utterances):
        key = row_keys[position] if row_keys is not None else str(utterance.get("track_id", ""))
        positions_by_track.setdefault(key, []).append(position)

    result: dict[int, list[int]] = {}
    for track_id, words in words_by_track.items():
        positions = positions_by_track.get(track_id)
        if not positions:
            continue
        summary = summaries_by_track.get(track_id) if summaries_by_track is not None else None
        suppressed = (
            summary.suppressed_indices
            if summary is not None
            else tuple(i for i, w in enumerate(words) if bool(getattr(w, "suppressed", False)))
        )
        if not suppressed:
            continue
        spans = [
            (
                float(utterances[position].get("start", 0.0)),
                float(utterances[position].get("end", 0.0)),
            )
            for position in positions
        ]
        padded_spans = [word_source_span(start, end) for start, end in spans]
        index = HalfOpenIntervalIndex.build(padded_spans)
        for word_index in suppressed:
            word = words[word_index]
            ws, we = word_source_span(word.start, word.end)
            if any(
                word_in_source_window(word, *padded_spans[u])
                for u in index.overlapping_ordinals(ws, we)
            ):
                continue
            rank = index.start_rank(float(word.start))
            neighbours = index.ordinals[max(rank - 1, 0) : rank + 1]
            gaps = {ordinal: _source_gap(word, spans[ordinal]) for ordinal in neighbours}
            target = min(neighbours, key=gaps.__getitem__)
            result.setdefault(positions[target], []).append(word_index)
    return result


def _suppressed_only_rows(
    project: EpisodeProject,
    timeline: SessionTimeline,
    sources_with_rows: set[tuple[str, str | None]],
    recordings: LaneRecordings,
    listed: dict[int, tuple[LaneRecording, list[int]]],
) -> list[dict[str, Any]]:
    """View-only rows for a track whose words are all suppressed (#758).

    A track whose combined transcript produced no utterance — every word is
    suppressed — still has words a user may want to Correct → Unsuppress.
    This lists them on synthetic rows instead of leaving them unreachable.
    There is one row per gap-run (the same 0.8 s split ``merge_transcripts``
    uses, ``engines/utterance_runs.py``), so each word appears on exactly one
    row and a bleed track's words spread across the episode rather than
    landing in one giant turn. ``text`` is the run's joined word text (the
    same format a real combined utterance would carry), which keeps the
    SHELL overlay's text guard meaningful for these rows too. A track with
    any unsuppressed word, or one that already has a row in the input
    combined transcript, gets no synthetic rows — that combined transcript
    is either accurate or (if a word is unsuppressed with no row) stale, and
    this function does not try to repair it. The saved combined transcript and
    ``merge_transcripts`` output are unchanged; these rows exist only in the GUI view. Rows
    come back in track order (each track's runs ascending); the caller sorts them into the
    transcript by timeline position.
    """
    rows: list[dict[str, Any]] = []
    wordless = wordless_tracks(project)
    for transcript in project.transcripts:
        track_id = transcript.track_id
        source_id = transcript.source_id
        if track_id in wordless or (track_id, source_id) in sources_with_rows:
            continue
        recording = recordings.for_source(track_id, source_id)
        words = transcript.words if transcript is not None else []
        if not words or not all(bool(w.suppressed) for w in words):
            continue
        speaker = utterance_speaker(project, track_id)
        mappers = recording.span_mappers(timeline)
        for shown in shown_runs(words):
            run_words = [words[i] for i in shown]
            row = _mapped_row(
                mappers,
                {
                    "track_id": track_id,
                    "source_id": source_id,
                    "speaker": speaker,
                    "start": float(run_words[0].start),
                    "end": float(run_words[-1].end),
                    "text": utterance_text(run_words),
                },
            )
            row["suppressed_only"] = True
            if is_unspaced(row["text"]):
                row["word_split"] = _word_split(words, shown)
            listed[id(row)] = (recording, list(shown))
            ignored = [i for i in shown if bool(getattr(words[i], "ignored", False))]
            if ignored:
                row["ignored_word_indices"] = ignored
            locked = [i for i in shown if bool(getattr(words[i], "audibility_locked", False))]
            if locked:
                row["locked_word_indices"] = locked
            rows.append(row)
    return rows


def _mapped_row(
    mappers: tuple[SourceSpanMapper, SourceSpanMapper | None],
    utterance: Mapping[str, Any],
    span: tuple[SourceSec, SourceSec] | None = None,
) -> dict[str, Any]:
    """Utterance row with timeline clocks, ``words`` dropped (padded like a zero-length word, #752).

    The row starts and ends on the episode's main line where a part of it also plays elsewhere.
    """
    raw_track = utterance.get("track_id", "")
    track_id = raw_track if type(raw_track) is str else str(raw_track)
    raw_start = utterance.get("start", 0.0)
    raw_end = utterance.get("end", 0.0)
    source_start = raw_start if type(raw_start) is float else float(raw_start)
    source_end = raw_end if type(raw_end) is float else float(raw_end)
    map_span, main_span = mappers
    span_start, span_end = word_source_span(source_start, source_end) if span is None else span
    raw_spans = map_span(span_start, span_end)
    mappable = bool(raw_spans)
    read_raw = (
        (main_span(span_start, span_end) or raw_spans) if main_span is not None else raw_spans
    )
    timeline_start = float(read_raw[0][0]) if read_raw else None
    timeline_end = float(read_raw[-1][1]) if read_raw else None
    if not raw_spans:
        timeline_spans: list[dict[str, float]] = []
    elif len(raw_spans) == 1:
        s0, e0 = raw_spans[0]
        timeline_spans = [
            {
                "start": s0 if type(s0) is float else float(s0),
                "end": e0 if type(e0) is float else float(e0),
            }
        ]
    else:
        timeline_spans = timeline_span_dicts(raw_spans)
    row: dict[str, Any] = {
        **utterance,
        "track_id": track_id,
        "start": source_start,
        "end": source_end,
        "timeline_start": timeline_start,
        "timeline_end": timeline_end,
        "timeline_spans": timeline_spans,
        "mappable": mappable,
    }
    row.pop("words", None)
    return row


def _word_split(words: Sequence[Any], ordinals: Iterable[int]) -> int:
    """Changes when these words are split otherwise, where the row's text has no spaces to show it.

    A reader that holds the words of a row keeps them for as long as the row stays the same.
    """
    return crc32(",".join(str(len(words[i].text)) for i in ordinals).encode())


def _attach_word_splits(
    row: dict[str, Any], words: Sequence[Any], ordinals: Sequence[int], unheard: Collection[int]
) -> None:
    """The row's ``word_split``, and those of what a guest's text shows, where it hides words.

    One of all the words would tell a guest how long a hidden word is.
    """
    shown = [i for i in ordinals if not (words[i].suppressed or words[i].ignored)]
    heard = [i for i in shown if i not in unheard]
    row["word_split"] = _word_split(words, ordinals)
    if len(shown) < len(ordinals):
        row["shown_word_split"] = _word_split(words, shown)
    if len(heard) < len(shown):
        row["heard_word_split"] = _word_split(words, heard)


def _attach_row_word_flags(
    row: dict[str, Any],
    words: Sequence[Any],
    summary: TrackWordSummary,
    extra_indices: Sequence[int],
    struck_texts: dict[tuple[str, str | None], dict[RowTextKey, str]],
    words_key: tuple[str, str | None],
    lookup: _RowLookup,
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
            span=lookup.span,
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
            ignored_word_indices
            or any(getattr(words[i], "ignored", False) for i in lookup.boundary)
        ):
            shown = covered_text_without_ignored(
                words,
                summary.raw_intervals,
                source_start,
                source_end,
                text,
                has_ignored_word=bool(ignored_word_indices),
                boundary=lookup.boundary,
                span=lookup.span,
                base_ordinals=lookup.base_ordinals,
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
            span=lookup.span,
        )
        if locked_word_indices:
            row["locked_word_indices"] = locked_word_indices


def _collect_mapped_rows(
    utterances: list[Any], recordings: LaneRecordings, timeline: SessionTimeline
) -> tuple[
    list[dict[str, Any]],
    list[LaneRecording],
    list[tuple[str, str | None]],
    list[tuple[SourceSec, SourceSec]],
    dict[tuple[str, str | None], Sequence[Any]],
    dict[tuple[str, str | None], TrackWordSummary],
]:
    rows: list[dict[str, Any]] = []
    row_recordings: list[LaneRecording] = []
    row_keys: list[tuple[str, str | None]] = []
    row_spans: list[tuple[SourceSec, SourceSec]] = []
    span_mappers: dict[
        tuple[str, frozenset[str | None] | None], tuple[SourceSpanMapper, SourceSpanMapper | None]
    ] = {}
    raw_words: dict[tuple[str, str | None], Sequence[Any]] = {}
    summaries: dict[tuple[str, str | None], TrackWordSummary] = {}
    row_rec_cache: dict[tuple[Any, Any], tuple[LaneRecording, tuple[str, str | None]]] = {}
    for utterance in utterances:
        if not isinstance(utterance, dict):
            continue
        raw_t = utterance.get("track_id")
        raw_s = utterance.get("source_id")
        rec_key = (
            (raw_t, raw_s) if type(raw_t) is str and (raw_s is None or type(raw_s) is str) else None
        )
        cached_rec = row_rec_cache.get(rec_key) if rec_key is not None else None
        if cached_rec is None:
            recording = recordings.for_row(utterance)
            words_key = recording.words_key
            if rec_key is not None:
                row_rec_cache[rec_key] = (recording, words_key)
        else:
            recording, words_key = cached_rec
        placement_key = (recording.track_id, recording.placements)
        if placement_key not in span_mappers:
            span_mappers[placement_key] = recording.span_mappers(timeline)
        raw_start = utterance.get("start", 0.0)
        raw_end = utterance.get("end", 0.0)
        span = word_source_span(
            raw_start if type(raw_start) is float else float(raw_start),
            raw_end if type(raw_end) is float else float(raw_end),
        )
        rows.append(_mapped_row(span_mappers[placement_key], utterance, span))
        if words_key not in raw_words:
            tr = recording.transcript
            raw_words[words_key] = tr.words if tr is not None else ()
            summaries[words_key] = track_word_summary(tr)
        row_recordings.append(recording)
        row_keys.append(words_key)
        row_spans.append(span)
    return rows, row_recordings, row_keys, row_spans, raw_words, summaries


def map_transcript_utterances_to_timeline(
    project: EpisodeProject,
    transcript: dict[str, Any] | None,
    *,
    include_words: bool = True,
    is_unsure: Callable[[Any], bool] | None = None,
    list_unheard: bool = True,
) -> dict[str, Any] | None:
    """Attach timeline clocks (+ optional words) to combined transcript utterances.

    With ``include_words`` the transcript gains ``words``: each word once per recording, with
    the runs each row lists (``services/collaboration/transcript_words.py``). Rows never hold
    words; the reader seats them.

    ``is_unsure`` decides each word's ``unsure`` flag (the document layer's one rule,
    ``TranscriptService.unsure_predicate``); without it every word reads ``unsure: false``.
    ``list_unheard`` off leaves out ``unheard_word_indices``, which only the guest filter reads.
    """
    if transcript is None:
        return None
    utterances = transcript.get("utterances")
    if not isinstance(utterances, list):
        return transcript
    project = heard_project(project)
    timeline = SessionTimeline(project)
    recordings = LaneRecordings(project)
    rows, row_recordings, row_keys, row_spans, raw_words, summaries = _collect_mapped_rows(
        utterances, recordings, timeline
    )

    edge_suppressed = _edge_suppressed_word_indices(
        rows, raw_words, row_keys=row_keys, summaries_by_track=summaries
    )

    mapped: list[dict[str, Any]] = []
    listed: dict[int, tuple[LaneRecording, list[int]]] = {}
    struck_texts: dict[tuple[str, str | None], dict[RowTextKey, str]] = {}
    heard_spans_cache: dict[int, tuple[tuple[float, ...], tuple[float, ...]] | None] = {}
    for position, (row, recording, words_key, span) in enumerate(
        zip(rows, row_recordings, row_keys, row_spans, strict=True)
    ):
        words = raw_words[words_key]
        summary = summaries[words_key]
        source_end = row["end"]
        extra_indices = edge_suppressed.get(position, ())
        if extra_indices:
            row["edge_suppressed_word_indices"] = sorted(extra_indices)
        unspaced = is_unspaced(str(row.get("text") or ""))
        base_ordinals = row_base_ordinals(words, summary.raw_intervals, *span)
        ordinals: list[int] = []
        if include_words or unspaced:
            ordinals = sorted({*base_ordinals, *extra_indices}) if extra_indices else base_ordinals
        unheard: list[int] = []
        if unspaced or (include_words and list_unheard):
            unheard = recordings.unheard(recording, words, ordinals)
        if unspaced:
            _attach_word_splits(row, words, ordinals, unheard)
        if include_words:
            listed[id(row)] = (recording, ordinals)
            if unheard and list_unheard:
                # Host only: the guest filter reads it and no guest row carries it.
                row["unheard_word_indices"] = unheard
        rec_id = id(recording)
        if rec_id not in heard_spans_cache:
            heard_spans_cache[rec_id] = recordings.heard_spans(recording)
        lookup = _RowLookup(
            span=span,
            boundary=summary.boundary_by_start.get(source_end, ()),
            base_ordinals=base_ordinals,
            heard_spans=heard_spans_cache[rec_id],
        )
        _attach_row_word_flags(row, words, summary, extra_indices, struck_texts, words_key, lookup)
        _attach_row_heard_text(row, words, summary.raw_intervals, recording, recordings, lookup)
        mapped.append(row)

    synthetic = _suppressed_only_rows(
        project,
        timeline,
        {(row["track_id"], row.get("source_id")) for row in rows},
        recordings,
        listed,
    )
    if synthetic:
        # Stable sort by source start: synthetic rows are ordered only within each
        # track, so a merge would not do. Input rows come first, so they win ties.
        mapped = sorted([*mapped, *synthetic], key=lambda row: row["start"])
    by_timeline = any(rec.placements for rec in row_recordings)
    ordered = _in_playback_order(mapped) if by_timeline else mapped
    out = {key: value for key, value in transcript.items() if key != "words"}
    out["utterances"] = ordered
    if include_words:
        out["words"] = word_recordings(
            ordered,
            [listed[id(row)][0] for row in ordered],
            [listed[id(row)][1] for row in ordered],
            timeline,
            is_unsure,
        )
    return out


def _in_playback_order(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Rows in the order the timeline plays them.

    The combined transcript is ordered by source start. That is wrong once a lane
    holds several takes: a later take's source clock restarts at 0, so its rows land
    among the first take's. Following the playhead walks this list, so such a view
    sorts every row by its timeline start. (A view without a multi-take lane keeps
    source order, which a clip move or paste does not disturb.) A row that does not
    play (cut away) keeps its place after the row before it. The sort is stable, so
    rows starting together keep their source order.
    """
    keys: list[float] = []
    last = float("-inf")
    for row in rows:
        if row.get("timeline_start") is not None:
            last = float(row["timeline_start"])
        keys.append(last)
    order = sorted(range(len(rows)), key=keys.__getitem__)
    return [rows[i] for i in order]


def map_applied_edits_to_timeline(
    project: EpisodeProject,
    applied: dict[str, Any] | list[AppliedEditRecord],
) -> dict[str, Any]:
    """Fill missing timeline_* on applied-edit records for the GUI view.

    Legacy edit_log rows may only have source clocks. Mapping is view-only -
    does not mutate ``editorial.edit_log`` on disk. The inverse stays in the stored record:
    it carries the removed clips and dropped comment bodies, and the client reads only
    ``restore``.
    """
    records_in = applied.get("records", []) if isinstance(applied, dict) else list(applied)

    timeline = SessionTimeline(project, frozen=True)
    records: list[dict[str, Any]] = []
    for raw in records_in:
        if isinstance(raw, AppliedEditRecord):
            row = raw.model_dump(exclude={"inverse"})
        elif isinstance(raw, dict):
            row = {k: v for k, v in raw.items() if k != "inverse"}
        else:
            continue

        tl_start = row.get("timeline_start")
        tl_end = row.get("timeline_end")
        src_start = row.get("source_start")
        src_end = row.get("source_end")
        track_ids = row.get("track_ids") or []
        needs_map = (
            (tl_start is None or tl_end is None)
            and src_start is not None
            and src_end is not None
            and bool(track_ids)
        )
        if needs_map:
            assert src_start is not None and src_end is not None
            mappable, _spans, mapped_start, mapped_end = map_source_span_fields(
                timeline,
                str(track_ids[0]),
                float(src_start),
                float(src_end),
            )
            if mappable:
                row["timeline_start"] = mapped_start
                row["timeline_end"] = mapped_end
        records.append(row)

    return {"count": len(records), "records": records}


def _spans_overlap_clip(spans: list[tuple[Any, Any]], clip: Clip) -> bool:
    """True when any mapped timeline span overlaps ``clip``'s timeline range."""
    clip_start = float(clip.timeline_start)
    clip_end = float(clip.timeline_end)
    return any(float(s) < clip_end and float(e) > clip_start for s, e in spans)


def map_edit_boundaries(project: EpisodeProject) -> list[dict[str, Any]]:
    """Derive edit boundaries from neighbouring clips + transcript words.

    Every neighbouring clip pair on a track is an edit point, whether the clips
    abut (see ``clips_abut``) or a timeline gap separates them, so the transcript
    marks each one. The row is keyed on the pair, not on the join tolerance.
    """
    project = heard_project(project)
    rows: list[dict[str, Any]] = []
    timeline = SessionTimeline(project)
    transcript_cache: dict[tuple[str, str | None], Transcript | None] = {}
    boundary_words: dict[int, tuple[list[tuple[int, int, Any]], HalfOpenIntervalIndex]] = {}
    zero_word_span_cache: dict[
        tuple[str, str | None, int], list[tuple[TimelineSec, TimelineSec]]
    ] = {}
    with frozen_state():
        for track_id in sorted({c.track_id for c in project.clips}):
            clips = clips_for_track(project, track_id)
            if len(clips) < 2:
                continue
            left = clips[0]
            left_key = (track_id, left.source_id)
            left_transcript = transcript_cache.setdefault(
                left_key, project.transcript_for_source(track_id, left.source_id)
            )
            for i in range(1, len(clips)):
                right = clips[i]
                right_key = (track_id, right.source_id)
                if right_key not in transcript_cache:
                    transcript_cache[right_key] = project.transcript_for_source(
                        track_id, right.source_id
                    )
                right_transcript = transcript_cache[right_key]
                same_recording = left.source_id == right.source_id or (
                    left_transcript is not None and left_transcript is right_transcript
                )
                shared_transcript = (
                    left_transcript is not None and left_transcript is right_transcript
                )
                cutaway_start, cutaway_end = float(left.source_end), float(right.source_start)
                if not same_recording or cutaway_end < cutaway_start:
                    cutaway_end = cutaway_start
                cutaway_word_ids: list[dict[str, Any]] = []
                if shared_transcript and cutaway_end > cutaway_start + 1e-9:
                    assert left_transcript is not None
                    tr_id = id(left_transcript)
                    if tr_id not in boundary_words:
                        boundary_words[tr_id] = boundary_word_index(left_transcript)
                    ordered_preview, preview_intervals = boundary_words[tr_id]
                    positions = preview_intervals.overlapping_ordinals(cutaway_start, cutaway_end)
                    for pos in positions if len(positions) <= 1 else sorted(positions):
                        word_index, _ordinal, word = ordered_preview[pos]
                        if word.end <= word.start:
                            span_key = (track_id, left.source_id, word_index)
                            spans = zero_word_span_cache.get(span_key)
                            if spans is None:
                                (spans,) = timeline.map_selected_word_spans(
                                    track_id, left.source_id, [(word.start, word.end)]
                                )
                                zero_word_span_cache[span_key] = spans
                            if _spans_overlap_clip(spans, left):
                                continue  # the timeline maps it onto the left clip (#621)
                        ref = {
                            "track_id": track_id,
                            "source_id": left_transcript.source_id,
                            # Cutaway references are previews, never active word identities.
                            "word_index": -1 - word_index,
                            "text": word.text,
                            "start": float(word.start),
                            "end": float(word.end),
                        }
                        if word.suppressed:
                            ref["suppressed"] = True
                        cutaway_word_ids.append(ref)
                rows.append(
                    {
                        "id": f"eb:{left.id}:{right.id}",
                        "track_id": track_id,
                        "left_clip_id": left.id,
                        "right_clip_id": right.id,
                        "timeline_join_sec": float(left.timeline_end),
                        "cutaway_source_start": cutaway_start,
                        "cutaway_source_end": cutaway_end,
                        "has_cutaway": cutaway_end > cutaway_start + 1e-9,
                        "cutaway_word_ids": cutaway_word_ids,
                    }
                )
                left, left_key, left_transcript = right, right_key, right_transcript
    return rows


def session_suggestions_for_view(project: EpisodeProject) -> list[dict[str, Any]]:
    """The staged record sessions still waiting for a decision, as a small host-only view."""
    rows: list[dict[str, Any]] = []
    for row in project.editorial.session_suggestions:
        if row.status != "pending":
            continue
        # One StagedTake per (take, track, segment): count distinct takes, the set Accept
        # and SelectSessionTake validate a take_index against.
        take_indexes = sorted({take.take_index for take in row.takes})
        rows.append(
            {
                "id": row.id,
                "kind": row.kind,
                "session_id": row.session_id,
                "session_number": row.session_number,
                "at_sec": row.at_sec,
                "from_sec": row.from_sec,
                "to_sec": row.to_sec,
                "track_ids": list(row.track_ids),
                "take_count": len(take_indexes),
                "take_indexes": take_indexes,
                "selected_take": row.selected_take,
            }
        )
    return rows


def social_clips_for_view(project: EpisodeProject) -> list[dict[str, Any]]:
    """Serialize social clip candidates (already on the timeline clock)."""
    rows: list[dict[str, Any]] = []
    for candidate in clips_as_heard(project, project.social.clip_candidates):
        rows.append(
            {
                "id": candidate.id,
                "track_id": candidate.track_id,
                "start": candidate.start,
                "end": candidate.end,
                "score": candidate.score,
                "title_suggestion": candidate.title_suggestion,
                "approved": candidate.approved,
                "review_required": candidate.review_required,
            }
        )
    return rows

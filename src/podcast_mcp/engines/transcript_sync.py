"""Keep per-track transcripts consistent with clip edits.

Invariant: ``TranscriptWord.start/end`` are ALWAYS source-media seconds.
Edits archive words whose source material was removed; surviving words are never
shifted or remapped. Consumers that need timeline positions map through
``podcast_mcp.engines.session_timeline.SessionTimeline`` at read time.
"""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import islice
from operator import itemgetter

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.dragged_clips import RecordingTranscripts, is_pad, reads_itself
from podcast_mcp.engines.off_record import hides_unplayed_words
from podcast_mcp.engines.ranges import SPAN_EPS_S, overlaps_remove_range
from podcast_mcp.engines.session_timeline import (
    map_timeline_spans_over_clips,
    word_source_span,
)
from podcast_mcp.engines.split_lanes import owned_spans, split_for_track
from podcast_mcp.engines.transcribe import TranscriptionEngine
from podcast_mcp.engines.utterance_runs import merge_project_transcripts
from podcast_mcp.models import (
    ArchivedTranscriptWord,
    Clip,
    CombinedTranscript,
    EpisodeProject,
    Transcript,
    TranscriptKey,
    TranscriptWord,
)
from podcast_mcp.models.words_revision import set_words
from podcast_mcp.util.intervals import intersect_intervals, merge_intervals, subtract_intervals
from podcast_mcp.util.tracks import wordless_tracks

MergeWord = tuple[float, float, str, bool]
# By transcript and ordinal, from 0 to 1.
WordShares = dict[tuple[TranscriptKey, int], float]
MergeTranscript = tuple[str, str | None, str, tuple[MergeWord, ...]]


@dataclass(frozen=True, slots=True)
class CombinedInputsKey:
    """Immutable values read by the combined merge, not a global dirty flag."""

    transcripts: tuple[MergeTranscript, ...]


def _merge_word_values(transcript: Transcript) -> tuple[MergeWord, ...]:
    return transcript.memoize_words(
        "combined.semantic_inputs",
        lambda: tuple((w.start, w.end, w.text, w.suppressed) for w in transcript.words),
    )


def combined_inputs_key(project: EpisodeProject) -> CombinedInputsKey:
    wordless = wordless_tracks(project)
    speakers = {track.id: track.speaker or track.id for track in project.tracks}
    return CombinedInputsKey(
        transcripts=tuple(
            (
                t.track_id,
                t.source_id,
                speakers.get(t.track_id, t.track_id),
                _merge_word_values(t),
            )
            for t in project.transcripts
            if t.track_id not in wordless
        ),
    )


_DEFAULT_TRANSCRIPTION_ENGINE = TranscriptionEngine
_DEFAULT_MERGE_TRANSCRIPTS = TranscriptionEngine.merge_transcripts


def merge_transcripts_via_engine(
    project: EpisodeProject,
    *,
    defaults: EffectiveConfig,
    engine_cls: type[TranscriptionEngine] = TranscriptionEngine,
) -> CombinedTranscript:
    """Merge transcripts directly unless ``engine_cls`` or its merge hook is patched."""
    if (
        engine_cls is _DEFAULT_TRANSCRIPTION_ENGINE
        and engine_cls.merge_transcripts is _DEFAULT_MERGE_TRANSCRIPTS
    ):
        return merge_project_transcripts(project)
    return engine_cls(defaults=defaults).merge_transcripts(project)


def rebuild_combined(project: EpisodeProject, *, defaults: EffectiveConfig) -> None:
    project.combined_transcript = merge_transcripts_via_engine(
        project, defaults=defaults, engine_cls=TranscriptionEngine
    )


def rebuild_combined_if_inputs_moved(
    project: EpisodeProject, key_before: CombinedInputsKey, *, defaults: EffectiveConfig
) -> None:
    # Decision D-combined-transcript-semantic-lifecycle (docs/history.md)
    if (
        project.combined_transcript is None
        or (not project.transcripts and not key_before.transcripts)
        or combined_inputs_key(project) == key_before
    ):
        return
    merged = merge_transcripts_via_engine(
        project, defaults=defaults, engine_cls=TranscriptionEngine
    )
    if merged != project.combined_transcript:
        project.combined_transcript = merged


def _heard_spans(project: EpisodeProject, transcript: Transcript) -> list[tuple[float, float]]:
    """The parts of the transcript's recording that its clips play, on whichever lane they are."""
    by_track, by_source = _partition_recorded_clips(project)
    return _heard_spans_for(project, transcript, by_track.get(transcript.track_id, ()), by_source)


def _own_played_spans(
    project: EpisodeProject, transcript: Transcript, clips: Sequence[Clip]
) -> list[tuple[float, float]]:
    if not clips:
        return []
    source_ids = {clip.source_id for clip in clips}
    track_id = transcript.track_id
    if len(source_ids) == 1:
        (only_sid,) = source_ids
        if project.transcript_for_source(track_id, only_sid) is not transcript:
            return []
        played: list[tuple[float, float]] = []
        for clip in clips:
            if clip.timing is None:
                played.append((clip.source_start, clip.source_end))
            else:
                played.extend((start, end) for start, end, _ in clip.virtual_pieces())
        return played
    own = {
        source_id
        for source_id in source_ids  # a lookup can read the disk
        if project.transcript_for_source(track_id, source_id) is transcript
    }
    if not own:
        return []
    played = []
    for clip in clips:
        if clip.source_id not in own:
            continue
        if clip.timing is None:
            played.append((clip.source_start, clip.source_end))
        else:
            played.extend((start, end) for start, end, _ in clip.virtual_pieces())
    return played


def _heard_spans_for(
    project: EpisodeProject,
    transcript: Transcript,
    clips: Sequence[Clip],
    away_with_src: Iterable[Clip] | Mapping[str, Sequence[Clip]],
    *,
    away_spans: Sequence[tuple[float, float]] | None = None,
) -> list[tuple[float, float]]:
    played = _own_played_spans(project, transcript, clips)
    away = (
        away_spans
        if away_spans is not None
        else _heard_on_other_lanes(project, transcript, away_with_src)
    )
    return merge_intervals([*played, *away], gap=1e-9)


def _track_source_signature(
    clips: Sequence[Clip],
) -> tuple[tuple[str | None, float, float, object], ...]:
    return tuple(
        (
            c.source_id,
            c.source_start,
            c.source_end,
            None if c.timing is None else tuple(c.virtual_pieces()),
        )
        for c in clips
    )


def _before_played_by_track(
    project: EpisodeProject,
    transcripts: Sequence[Transcript],
    by_track: Mapping[str, list[Clip]],
) -> dict[TranscriptKey, list[tuple[float, float]]]:
    return {
        tr.key: _own_played_spans(project, tr, by_track.get(tr.track_id, ())) for tr in transcripts
    }


def _partition_recorded_clips(
    project: EpisodeProject,
) -> tuple[dict[str, list[Clip]], dict[str, list[Clip]]]:
    by_track: dict[str, list[Clip]] = {}
    by_source: dict[str, list[Clip]] = {}
    for clip in project.clips:
        if is_pad(clip):
            continue
        by_track.setdefault(clip.track_id, []).append(clip)
        if clip.source_id is not None:
            by_source.setdefault(clip.source_id, []).append(clip)
    return by_track, by_source


def _heard_on_other_lanes(
    project: EpisodeProject,
    transcript: Transcript,
    clips: Iterable[Clip] | Mapping[str, Sequence[Clip]],
) -> Iterator[tuple[float, float]]:
    """What clips that were dragged to another lane play of the transcript's recording."""
    lane = transcript.track_id
    if isinstance(clips, Mapping):
        if not clips:
            return
        names = project.equivalent_source_ids(lane, transcript.source_id)
        away: list[Clip] | None = None
        for sid in names:
            if sid is None:
                continue
            for clip in clips.get(sid, ()):
                if clip.track_id != lane:
                    if away is None:
                        away = [clip]
                    else:
                        away.append(clip)
        if away is None:
            return
        away_sources = {(clip.track_id, clip.source_id) for clip in away}
    else:
        away = [clip for clip in clips if clip.track_id != lane and clip.source_id is not None]
        if not away:
            return
        names = project.equivalent_source_ids(lane, transcript.source_id)
        away_sources = {(clip.track_id, clip.source_id) for clip in away if clip.source_id in names}
        if not away_sources:
            return
    split = split_for_track(project, lane)
    owned = owned_spans(split) if split is not None else {}
    others = merge_intervals(
        span
        for other, spans in owned.items()
        if split is not None and other not in (lane, split.crosstalk_lane)
        for span in spans
    )
    own_words = {key: reads_itself(project, key[0], key[1], among=owned) for key in away_sources}
    for clip in away:
        if own_words.get((clip.track_id, clip.source_id), True):
            continue
        spans = [(start, end) for start, end, _ in clip.virtual_pieces()]
        mutes = [(r.start_s, r.end_s) for r in clip.mute_regions if r.gain_db is None]
        # Every lane of a split plays the same file, muted where the other speakers talk. A clip
        # that is silent in all of this speaker's own turns is somebody else's.
        turns = intersect_intervals(spans, subtract_intervals(owned.get(lane, []), others))
        theirs = turns and _length(subtract_intervals(turns, mutes)) <= 0.05
        silent = mutes if theirs else intersect_intervals(mutes, others)
        yield from subtract_intervals(spans, silent)


def _length(spans: Iterable[tuple[float, float]]) -> float:
    return sum((end - start for start, end in spans), 0.0)


_GRAZED = 0.9
"""How much of a word has to play for a cut on its own track to have only touched its edge."""


def _heard_share(word: TranscriptWord, heard: list[tuple[float, float]]) -> float:
    """How much of ``word`` plays, from 0 to 1, where ``heard`` spans are in order and apart."""
    start, end = word_source_span(word.start, word.end)
    total = 0.0
    for lo, hi in islice(heard, bisect_right(heard, start, key=itemgetter(1)), None):
        if lo >= end:
            break
        total += min(hi, end) - max(lo, start)
    return total / (end - start)


def _ordinals_for_indices(
    archived_words: Sequence[ArchivedTranscriptWord], indices: Sequence[int]
) -> list[int]:
    """Map sorted active-word indices to source ordinals without materializing all active words."""
    if not archived_words:
        return list(indices)
    archived_ords = sorted({entry.ordinal for entry in archived_words})
    k = len(archived_ords)
    a_idx = 0
    while a_idx < k and archived_ords[a_idx] < 0:
        a_idx += 1
    ordinal = 0
    pos = 0
    out: list[int] = []
    for target_idx in indices:
        while pos <= target_idx:
            if a_idx < k and archived_ords[a_idx] <= ordinal + (target_idx - pos):
                gap = archived_ords[a_idx] - ordinal
                pos += gap
                ordinal += gap + 1
                a_idx += 1
                while a_idx < k and archived_ords[a_idx] == ordinal:
                    ordinal += 1
                    a_idx += 1
            else:
                ordinal += target_idx - pos
                pos = target_idx + 1
                out.append(ordinal)
                ordinal += 1
                break
    return out


def apply_source_transcript_removes(
    project: EpisodeProject,
    removes_by_track: dict[str, list[tuple[float, float]]]
    | dict[TranscriptKey, list[tuple[float, float]]],
    *,
    edited_track_ids: Collection[str] | None = None,
) -> None:
    """Archive words overlapping source-time removes; keep surviving times unchanged.

    The project's clips are already cut. A word that still plays, because its audio was copied
    to another place or the cut only touched its edge, stays (:data:`_GRAZED`). With ``edited_track_ids``, the tracks whose speech the cut
    means to remove, a word of any other track stays while more than half of it plays: it only
    lost an edge.
    """
    if not removes_by_track:
        return
    for key, ranges in removes_by_track.items():
        track_id, source_id = (key, None) if isinstance(key, str) else key
        tr = project.transcript_for_source(track_id, source_id)
        if not tr or not ranges:
            continue
        sorted_removes = sorted(ranges, key=lambda r: r[0])
        min_rs = sorted_removes[0][0] + SPAN_EPS_S
        max_re = max(re for _, re in sorted_removes) - SPAN_EPS_S
        words = tr.words
        candidate_indices = [
            i
            for i, w in enumerate(words)
            if w.end > min_rs
            and w.start < max_re
            and overlaps_remove_range(w.start, w.end, sorted_removes)
        ]
        if not candidate_indices:
            continue
        bystander = edited_track_ids is not None and track_id not in edited_track_ids
        needed = 0.5 + SPAN_EPS_S if bystander else _GRAZED
        heard = _heard_spans(project, tr)
        remove_indices = [i for i in candidate_indices if _heard_share(words[i], heard) < needed]
        if not remove_indices:
            continue
        ordinals = _ordinals_for_indices(tr.archived_words, remove_indices)
        for idx, ordinal in zip(remove_indices, ordinals, strict=True):
            tr.archived_words.append(ArchivedTranscriptWord(ordinal=ordinal, word=words[idx]))
        remove_set = set(remove_indices)
        set_words(tr, [w for i, w in enumerate(words) if i not in remove_set])


def timeline_removes_to_source_ranges(
    clips: list[Clip],
    timeline_removes: list[tuple[float, float]],
) -> list[tuple[float, float]]:
    """Map session timeline remove ranges to source-media ranges for one track."""
    if not clips:
        return []
    return [(float(s), float(e)) for s, e in map_timeline_spans_over_clips(clips, timeline_removes)]


def timeline_removes_by_transcript(
    project: EpisodeProject,
    clips: list[Clip],
    timeline_removes: list[tuple[float, float]],
) -> dict[TranscriptKey, list[tuple[float, float]]]:
    """Map removed clip material to the transcript for each recording."""
    if not clips or not timeline_removes:
        return {}
    min_tl_start = min(start for start, _ in timeline_removes) + SPAN_EPS_S
    max_tl_end = max(end for _, end in timeline_removes) - SPAN_EPS_S
    if max_tl_end <= min_tl_start:
        return {}
    active = [
        (orig_idx, float(start), float(end))
        for orig_idx, (start, end) in enumerate(timeline_removes)
        if end > start
    ]
    if not active:
        return {}
    sorted_removes = sorted(active, key=itemgetter(1))
    starts = [item[1] for item in sorted_removes]
    prefix_max_ends: list[float] = []
    max_end = float("-inf")
    for _, _, tl_end in sorted_removes:
        if tl_end > max_end:
            max_end = tl_end
        prefix_max_ends.append(max_end)

    ranges: dict[TranscriptKey, list[tuple[float, float]]] = {}
    read = RecordingTranscripts(project)
    for clip in clips:
        if clip.timeline_end <= min_tl_start or clip.timeline_start >= max_tl_end:
            continue
        transcripts = read.of(clip)
        if not transcripts:
            continue
        lo_bound = clip.timeline_start + SPAN_EPS_S
        upper = bisect_left(starts, clip.timeline_end - SPAN_EPS_S + 1e-12)
        matched: list[int] = []
        for j in range(upper - 1, -1, -1):
            if prefix_max_ends[j] <= lo_bound - 1e-12:
                break
            orig_idx, tl_start, tl_end = sorted_removes[j]
            if (
                clip.timeline_end <= tl_start + SPAN_EPS_S
                or clip.timeline_start >= tl_end - SPAN_EPS_S
            ):
                continue
            matched.append(orig_idx)
        if not matched:
            continue
        if len(matched) > 1:
            matched.sort()
        for orig_idx in matched:
            spans = map_timeline_spans_over_clips(
                [clip], [timeline_removes[orig_idx]], merge_gap=SPAN_EPS_S
            )
            for transcript in transcripts if spans else ():
                ranges.setdefault(transcript.key, []).extend(
                    (float(start), float(end)) for start, end in spans
                )
    return ranges


def _with_origins(project: EpisodeProject, track_ids: Collection[str]) -> set[str]:
    """``track_ids``, and the tracks that recorded what was dragged onto them."""
    read = RecordingTranscripts(project)
    clips = [clip for clip in project.clips if clip.track_id in track_ids]
    return {*track_ids, *(tr.track_id for clip in clips for tr in read.of(clip))}


def word_shares(project: EpisodeProject, track_ids: set[str]) -> WordShares:
    """How much of each word plays, archived words too."""
    shares: WordShares = {}
    for tr in project.transcripts:
        if tr.track_id not in track_ids:
            continue
        heard = _heard_spans(project, tr)
        archived = [(entry.ordinal, entry.word) for entry in tr.archived_words]
        for ordinal, word in [*tr.active_words_with_ordinals(), *archived]:
            shares[(tr.track_id, tr.source_id), ordinal] = _heard_share(word, heard)
    return shares


def all_words(transcript: Transcript) -> list[tuple[TranscriptWord, bool]]:
    """Every word in order, with whether a cut took it."""
    entries = [(ordinal, word, False) for ordinal, word in transcript.active_words_with_ordinals()]
    entries += [(entry.ordinal, entry.word, True) for entry in transcript.archived_words]
    return [(word, cut) for _, word, cut in sorted(entries, key=lambda entry: entry[0])]


def set_all_words(transcript: Transcript, words: Sequence[tuple[TranscriptWord, bool]]) -> None:
    set_words(transcript, [word for word, cut in words if not cut])
    transcript.archived_words = [
        ArchivedTranscriptWord(ordinal=ordinal, word=word)
        for ordinal, (word, cut) in enumerate(words)
        if cut
    ]


def archive_unplayed_words(project: EpisodeProject, keys: Collection[TranscriptKey]) -> None:
    """Archive the words of new transcripts that lie in what the edits already took out.

    A transcription hears whole recordings. A word goes when half of it or less plays. A recording
    that no clip plays yet keeps all its words, and so does one made in a session, whose readers
    get only the words that play.
    """
    for tr in project.transcripts:
        if tr.key not in keys or hides_unplayed_words(project, tr):
            continue
        heard = _heard_spans(project, tr)
        if not heard and not _all_cut(project, tr):
            continue
        length = _recording_length(project, tr)
        if heard and (length is None or heard[-1][1] >= length - SPAN_EPS_S):
            # A word may be timed a little past the end of the file.
            heard[-1] = heard[-1][0], math.inf
        kept, gone = [], []
        for ordinal, word in tr.active_words_with_ordinals():
            if _heard_share(word, heard) <= 0.5:
                gone.append(ArchivedTranscriptWord(ordinal=ordinal, word=word))
            else:
                kept.append(word)
        if gone:
            tr.archived_words = [*tr.archived_words, *gone]
            set_words(tr, kept)


def _all_cut(project: EpisodeProject, transcript: Transcript) -> bool:
    track = project.track_by_id(transcript.track_id)
    return transcript.source_id is None and track is not None and track.timeline_empty


def _recording_length(project: EpisodeProject, transcript: Transcript) -> float | None:
    if transcript.source_id is not None:
        source = project.source_by_id(transcript.source_id)
        return None if source is None else source.duration_sec
    track = project.track_by_id(transcript.track_id)
    return None if track is None or track.media is None else track.media.duration_sec


def _overlaps_sorted_intervals(
    start: float, end: float, intervals: Sequence[tuple[float, float]]
) -> bool:
    """Return whether ``(start, end)`` overlaps any interval in a sorted, disjoint sequence."""
    idx = bisect_right(intervals, start, key=itemgetter(1))
    return idx < len(intervals) and intervals[idx][0] < end


def _archive_lost_words(
    transcript: Transcript,
    before_heard: list[tuple[float, float]],
    after_heard: list[tuple[float, float]],
) -> None:
    if before_heard == after_heard:
        return
    removed = subtract_intervals(before_heard, after_heard)
    if not removed:
        return
    r_lo = removed[0][0]
    r_hi = removed[-1][1]
    pad = 0.1
    if not any(w.end > r_lo - pad and w.start < r_hi + pad for w in transcript.words):
        return
    kept = []
    for ordinal, word in transcript.active_words_with_ordinals():
        w_start, w_end = word_source_span(word.start, word.end)
        if (
            w_end > r_lo
            and w_start < r_hi
            and _overlaps_sorted_intervals(w_start, w_end, removed)
            and _heard_share(word, after_heard)
            <= min(0.5, _heard_share(word, before_heard) - SPAN_EPS_S)
        ):
            transcript.archived_words.append(ArchivedTranscriptWord(ordinal=ordinal, word=word))
        else:
            kept.append(word)
    if len(kept) < len(transcript.words):
        set_words(transcript, kept)


def _restore_transcript_words(
    transcript: Transcript,
    before_heard: list[tuple[float, float]],
    after_heard: list[tuple[float, float]],
) -> None:
    if not transcript.archived_words or not after_heard:
        return
    added = subtract_intervals(after_heard, before_heard) if after_heard != before_heard else []
    a_lo = after_heard[0][0]
    a_hi = after_heard[-1][1]
    restored: list[ArchivedTranscriptWord] = []
    remaining: list[ArchivedTranscriptWord] = []
    for archived in transcript.archived_words:
        w_start, w_end = word_source_span(archived.word.start, archived.word.end)
        if w_end <= a_lo or w_start >= a_hi:
            remaining.append(archived)
            continue
        after_share = _heard_share(archived.word, after_heard)
        if after_share >= 1 - 1e-9 or (
            after_share > 0.5
            and added
            and _overlaps_sorted_intervals(w_start, w_end, added)
            and after_share > _heard_share(archived.word, before_heard) + SPAN_EPS_S
        ):
            restored.append(archived)
        else:
            remaining.append(archived)
    if restored:
        set_words(
            transcript,
            [
                word
                for _, word in sorted(
                    [
                        *transcript.active_words_with_ordinals(),
                        *((entry.ordinal, entry.word) for entry in restored),
                    ],
                    key=lambda item: (item[1].start, item[0]),
                )
            ],
        )
        transcript.archived_words = remaining


@contextmanager
def _sync_clips_to_transcripts(
    project: EpisodeProject, track_ids: set[str], *, archive: bool
) -> Iterator[None]:
    before_by_track, before_away = _partition_recorded_clips(project)
    before_sigs = {
        tr.key: _track_source_signature(before_by_track.get(tr.track_id, ()))
        for tr in project.transcripts
    }
    before_played = _before_played_by_track(project, project.transcripts, before_by_track)
    before_away_spans = (
        {
            tr.key: list(_heard_on_other_lanes(project, tr, before_away))
            for tr in project.transcripts
        }
        if before_away
        else {}
    )
    touched = _with_origins(project, track_ids)
    yield
    touched |= _with_origins(project, track_ids)
    touched_trs = [tr for tr in project.transcripts if tr.track_id in touched]
    after_by_track, after_away = _partition_recorded_clips(project)
    for tr in touched_trs:
        after_sig = _track_source_signature(after_by_track.get(tr.track_id, ()))
        after_away_spans = (
            list(_heard_on_other_lanes(project, tr, after_away)) if after_away else []
        )
        b_away = before_away_spans.get(tr.key, [])
        if before_sigs.get(tr.key) == after_sig and after_away_spans == b_away:
            if not tr.archived_words:
                continue
            b_heard = merge_intervals([*before_played.get(tr.key, ()), *b_away], gap=1e-9)
            _restore_transcript_words(tr, b_heard, b_heard)
            continue
        b_heard = merge_intervals([*before_played.get(tr.key, ()), *b_away], gap=1e-9)
        a_heard = _heard_spans_for(
            project,
            tr,
            after_by_track.get(tr.track_id, ()),
            after_away,
            away_spans=after_away_spans,
        )
        if archive:
            _archive_lost_words(tr, b_heard, a_heard)
        _restore_transcript_words(tr, b_heard, a_heard)


@contextmanager
def words_come_back(project: EpisodeProject, track_ids: set[str]) -> Iterator[None]:
    """Restore the archived words that a change of these tracks' clips gives sound back to.

    A change that fails restores none, so its caller only has to put the clips back.
    """
    with _sync_clips_to_transcripts(project, track_ids, archive=False):
        yield


@contextmanager
def words_follow_clips(project: EpisodeProject, track_ids: set[str]) -> Iterator[None]:
    """Archive the words that a change of these tracks' clips takes, and restore what it gives back.

    A word goes when it loses sound and half of it or less still plays. It comes back when it
    gets sound back and more than half of it plays again, or when all of it plays.
    """
    with _sync_clips_to_transcripts(project, track_ids, archive=True):
        yield


def apply_batch_transcript_removes(
    project: EpisodeProject,
    removes: list[tuple[float, float]],
    clips_by_track: Mapping[str, list[Clip]],
    *,
    edited_track_ids: Collection[str] | None = None,
) -> None:
    """Archive the words under timeline ``removes`` of each lane's pre-edit clips.

    Word times stay in source media coordinates. ``edited_track_ids`` as in
    :func:`apply_source_transcript_removes`.
    """
    removes_by_track: dict[TranscriptKey, list[tuple[float, float]]] = {}
    for clips in clips_by_track.values():
        for key, ranges in timeline_removes_by_transcript(project, clips, removes).items():
            removes_by_track.setdefault(key, []).extend(ranges)
    apply_source_transcript_removes(project, removes_by_track, edited_track_ids=edited_track_ids)

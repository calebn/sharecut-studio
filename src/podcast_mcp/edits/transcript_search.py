"""Transcript text search and the timeline span each match maps to (below the cut writers)."""

from __future__ import annotations

import math
from bisect import bisect_right
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from itertools import pairwise

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines import TranscriptionEngine
from podcast_mcp.engines.main_play import main_play, phrase_plays
from podcast_mcp.engines.off_record import heard_transcripts, spoken_transcripts
from podcast_mcp.engines.session_timeline import SessionTimeline
from podcast_mcp.engines.transcript_sync import merge_transcripts_via_engine
from podcast_mcp.engines.utterance_runs import combined_transcript_rows, placement_ids
from podcast_mcp.models import (
    CombinedTranscript,
    EpisodeProject,
    Transcript,
    TranscriptKey,
    TranscriptWord,
)
from podcast_mcp.util.paging import Page, page_of
from podcast_mcp.util.text import lexicon_form, normalize_text
from podcast_mcp.util.word_spacing import is_unspaced, letters_only, spaced

#: Words further apart than this were not said as one phrase.
PHRASE_PAUSE_SEC = 2.0


@dataclass
class TranscriptMatch:
    track_id: str
    source_id: str | None
    start: float
    end: float
    text: str
    speaker: str | None = None
    utterance_index: int | None = None
    word_start_index: int | None = None
    word_end_index: int | None = None
    timeline_start: float | None = None
    timeline_end: float | None = None


def timeline_span_for_source(
    timeline: SessionTimeline,
    track_id: str,
    source_id: str | None,
    src_start: float,
    src_end: float,
) -> tuple[float | None, float | None]:
    """The one place that plays most of the span, so an edit there never takes in another."""
    bounds = main_play(
        timeline,
        track_id,
        src_start,
        src_end,
        source_ids=placement_ids(timeline, track_id, source_id),
    )
    return (None, None) if bounds is None else bounds


def _with_timeline_spans(timeline: SessionTimeline, match: TranscriptMatch) -> TranscriptMatch:
    tl_start, tl_end = timeline_span_for_source(
        timeline, match.track_id, match.source_id, match.start, match.end
    )
    if match.timeline_start is None:
        match.timeline_start = tl_start
    if match.timeline_end is None:
        match.timeline_end = tl_end
    return match


def combined_transcript_dict(project: EpisodeProject) -> dict[str, list[dict[str, object]]]:
    """Combined transcript as a plain dict, avoiding ``CombinedUtterance`` allocation overhead."""
    return {
        "utterances": [
            {
                "track_id": track_id,
                "source_id": source_id,
                "speaker": speaker,
                "start": start,
                "end": end,
                "text": text,
            }
            for track_id, source_id, speaker, start, end, text in combined_transcript_rows(project)
        ]
    }


def derive_combined_transcript(
    project: EpisodeProject, *, defaults: EffectiveConfig
) -> CombinedTranscript:
    """Read current per-source text without initializing or repairing the stored artifact."""
    if not project.transcripts and project.combined_transcript is not None:
        return project.combined_transcript
    return merge_transcripts_via_engine(project, defaults=defaults, engine_cls=TranscriptionEngine)


def _searched(project: EpisodeProject, named: str | None) -> list[Transcript]:
    """A song's lyrics are found only when its own track or name is asked for."""
    return heard_transcripts(project) if named else spoken_transcripts(project)


def phrase_matches(
    project: EpisodeProject,
    query: str,
    *,
    track_id: str | None = None,
    speaker: str | None = None,
    copies: bool = False,
) -> list[TranscriptMatch]:
    """Every place where *query* is said, in the order that the show plays them.

    An edit takes these words and nothing else, where :func:`search_transcript` also lists the
    whole turns that they are said in. Case and the punctuation around a word don't count.
    A pause in the middle ends it. When nobody says the phrase as whole words, its last word may
    go on ("coffee" in "coffees"). Languages with no spaces (``util/word_spacing.py``) don't
    show where a word starts, so there it is found inside a word too. What plays twice, as in a teaser, is one place, the
    first, or each of them with *copies*. A project that has turns but no words gives the turns.
    A place that no longer plays comes last, with no time on the timeline.
    """
    asked = lexicon_form(query).split()
    if not asked:
        return []

    def wanted(on: str, said_by: str | None) -> bool:
        if track_id and on != track_id:
            return False
        return not speaker or normalize_text(said_by or "") == normalize_text(speaker)

    named = {t.id: t.speaker or t.id for t in project.tracks}
    heard = [
        (transcript, by)
        for transcript in _searched(project, track_id or speaker)
        if wanted(transcript.track_id, by := named.get(transcript.track_id, transcript.track_id))
    ]
    timeline = SessionTimeline(project, frozen=True)
    said = _said_unspaced if is_unspaced(letters_only(query)) else _said
    words = {t.key: t.words for t, _ in heard}
    found = [m for t, by in heard for m in said(t, by, asked)]
    if not found and said is _said:
        found = [m for t, by in heard for m in _said(t, by, asked, goes_on=True)]
    if not project.transcripts and project.combined_transcript is not None:
        found = [
            TranscriptMatch(
                track_id=turn.track_id,
                source_id=turn.source_id,
                start=turn.start,
                end=turn.end,
                text=turn.text,
                speaker=turn.speaker,
                utterance_index=index,
            )
            for index, turn in enumerate(project.combined_transcript.utterances)
            if wanted(turn.track_id, turn.speaker) and _has_phrase(turn.text, asked)
        ]
    placed = sorted(
        (play for match in found for play in _plays(timeline, _words_of(words, match), match)),
        key=lambda m: math.inf if m.timeline_start is None else m.timeline_start,
    )
    places: list[TranscriptMatch] = []
    seen: set[tuple[TranscriptKey, float]] = set()
    before: dict[TranscriptKey, TranscriptMatch] = {}
    for match in placed:
        key = (match.track_id, match.source_id)
        if key in before and _shares_a_word(before[key], match):
            continue  # "no no" in "no no no" is said once
        before[key] = match
        if copies or (key, match.start) not in seen:
            places.append(match)
        seen.add((key, match.start))
    return places


def _has_phrase(text: str, asked: Sequence[str]) -> bool:
    phrase = " ".join(asked)
    if is_unspaced(letters := letters_only(phrase)):
        return letters in letters_only(text.lower())
    return f" {phrase}" in f" {lexicon_form(text)}"


def _shares_a_word(one: TranscriptMatch, after: TranscriptMatch) -> bool:
    if one.word_end_index is None or after.word_start_index is None:
        return False
    if one.timeline_end is None or after.timeline_start is None:
        return False
    return after.timeline_start < one.timeline_end - 1e-6 and (
        (one.word_start_index or 0) <= after.word_start_index <= one.word_end_index
    )


def _words_of(
    words: Mapping[TranscriptKey, Sequence[TranscriptWord]], match: TranscriptMatch
) -> list[TranscriptWord]:
    if match.word_start_index is None or match.word_end_index is None:
        return []
    said = words[(match.track_id, match.source_id)]
    run = said[match.word_start_index : match.word_end_index + 1]
    return [word for word in run if not word.suppressed]


def _match(transcript: Transcript, speaker: str, first: int, last: int) -> TranscriptMatch:
    words = transcript.words[first : last + 1]
    return TranscriptMatch(
        track_id=transcript.track_id,
        source_id=transcript.source_id,
        start=words[0].start,
        end=words[-1].end,
        text=spaced([w.text for w in words if not w.suppressed]),
        speaker=speaker,
        word_start_index=first,
        word_end_index=last,
    )


def _plays(
    timeline: SessionTimeline, words: Sequence[TranscriptWord], match: TranscriptMatch
) -> list[TranscriptMatch]:
    """*match* at each place of the show that plays its *words* one after another.

    When some of them don't play any more, it is the place that plays most of the rest. When all
    of them do but never as one phrase, there is none.
    """
    if words:
        plays, all_heard = phrase_plays(
            timeline,
            match.track_id,
            words,
            source_ids=placement_ids(timeline, match.track_id, match.source_id),
            pause=PHRASE_PAUSE_SEC,
        )
        paused = any(b.start - a.end > PHRASE_PAUSE_SEC for a, b in pairwise(words))
        if plays or all_heard or paused:
            return [replace(match, timeline_start=at, timeline_end=to) for at, to in plays]
    return [_with_timeline_spans(timeline, match)]


def _lexicon_forms(transcript: Transcript) -> tuple[str, ...]:
    return transcript.memoize_words(
        "search.lexicon_forms",
        lambda: tuple(lexicon_form(w.text) for w in transcript.words),
    )


def _normalized_forms(transcript: Transcript) -> tuple[str, ...]:
    return transcript.memoize_words(
        "search.normalized_forms",
        lambda: tuple(normalize_text(w.text) for w in transcript.words),
    )


def _word_forms_for_search(
    transcript: Transcript, *, use_lexicon: bool, fuzzy: bool, unspaced: bool
) -> Sequence[str]:
    if not fuzzy:
        if not unspaced:
            return [w.text for w in transcript.words]
        return transcript.memoize_words(
            "search.raw_letters",
            lambda: tuple(letters_only(w.text) for w in transcript.words),
        )
    if use_lexicon:
        if not unspaced:
            return _lexicon_forms(transcript)
        return transcript.memoize_words(
            "search.lexicon_letters",
            lambda: tuple(letters_only(f) for f in _lexicon_forms(transcript)),
        )
    if not unspaced:
        return _normalized_forms(transcript)
    return transcript.memoize_words(
        "search.normalized_letters",
        lambda: tuple(letters_only(f) for f in _normalized_forms(transcript)),
    )


def _said_parts(transcript: Transcript) -> tuple[tuple[str, int, bool, bool], ...]:
    return transcript.memoize_words(
        "search.said_parts",
        lambda: tuple(
            (part, index, at == 0, at == len(forms) - 1)
            for index, (word, form_text) in enumerate(
                zip(transcript.words, _lexicon_forms(transcript), strict=True)
            )
            if not word.suppressed
            for forms in [form_text.split()]
            for at, part in enumerate(forms)
        ),
    )


def _unspaced_letters(transcript: Transcript) -> tuple[str, tuple[int, ...]]:
    def build() -> tuple[str, tuple[int, ...]]:
        letters: list[str] = []
        indices: list[int] = []
        for index, (word, form_text) in enumerate(
            zip(transcript.words, _lexicon_forms(transcript), strict=True)
        ):
            if word.suppressed:
                continue
            for letter in letters_only(form_text):
                letters.append(letter)
                indices.append(index)
        return "".join(letters), tuple(indices)

    return transcript.memoize_words("search.unspaced_letters", build)


def _said(
    transcript: Transcript,
    speaker: str,
    asked: Sequence[str],
    *,
    goes_on: bool = False,
) -> Iterator[TranscriptMatch]:
    """The runs of words of *transcript* that say *asked*; its last word may *goes_on*."""
    # One entry for each part of each word: "New York" can be one word of a transcript.
    parts = _said_parts(transcript)
    k = len(asked)
    limit = len(parts) - k + 1
    if limit <= 0:
        return
    *before, last = asked
    if k == 1:
        for part, index, is_first, is_last in parts:
            if is_first and is_last and (part.startswith(last) if goes_on else part == last):
                yield _match(transcript, speaker, index, index)
        return
    for n in range(limit):
        if not parts[n][2]:
            continue
        last_part = parts[n + k - 1]
        if not last_part[3]:
            continue
        end = last_part[0]
        if not (end.startswith(last) if goes_on else end == last):
            continue
        if all(parts[n + m][0] == before[m] for m in range(k - 1)):
            yield _match(transcript, speaker, parts[n][1], last_part[1])


def _said_unspaced(
    transcript: Transcript, speaker: str, asked: Sequence[str]
) -> Iterator[TranscriptMatch]:
    """The shortest runs of words of *transcript* that hold *asked*, wherever its words begin."""
    text, indices = _unspaced_letters(transcript)
    phrase = letters_only("".join(asked))
    at = text.find(phrase) if phrase else -1
    while at >= 0:
        yield _match(transcript, speaker, indices[at], indices[at + len(phrase) - 1])
        at = text.find(phrase, at + 1)


def phrase_place(
    project: EpisodeProject, query: str, at: float | None = None
) -> TranscriptMatch | None:
    """The place where *query* is said that starts nearest to second *at* of the show.

    With no *at* it is the first that the show plays, or one that doesn't play any more.
    """
    matches = phrase_matches(project, query, copies=at is not None)
    if at is None:
        return matches[0] if matches else None
    playing = [(m.timeline_start, m) for m in matches if m.timeline_start is not None]
    return min(playing, key=lambda row: abs(row[0] - at))[1] if playing else None


def _places_fallback(
    forms: Sequence[str], hidden: Sequence[bool], asked: str
) -> Iterator[tuple[int, int]]:
    def asked_in(first: int, last: int) -> bool:
        return asked in " ".join(filter(None, forms[first : last + 1]))

    after = 0
    for i in range(len(forms)):
        if i < after:
            continue
        for j in range(i, min(len(forms), i + 16)):
            if hidden[j]:
                break
            if asked_in(i, j):
                # The window opens up to 15 words early: keep only the words that match.
                yield next(k for k in range(j, i - 1, -1) if asked_in(k, j)), j
                after = j + 1
                break


_SearchSegment = tuple[str, tuple[int, ...], tuple[int, ...], tuple[int, ...]]


def _build_search_segments(
    forms: Sequence[str], hidden: Sequence[bool]
) -> tuple[_SearchSegment, ...]:
    n = len(forms)
    segments: list[_SearchSegment] = []
    idx = 0
    while idx < n:
        if hidden[idx]:
            idx += 1
            continue
        seg_words: list[str] = []
        word_indices: list[int] = []
        char_starts: list[int] = []
        char_ends: list[int] = []
        offset = 0
        while idx < n and not hidden[idx]:
            form = forms[idx]
            if form:
                if seg_words:
                    offset += 1
                seg_words.append(form)
                word_indices.append(idx)
                char_starts.append(offset)
                offset += len(form)
                char_ends.append(offset)
            idx += 1
        if seg_words:
            segments.append(
                (" ".join(seg_words), tuple(word_indices), tuple(char_starts), tuple(char_ends))
            )
    return tuple(segments)


def _iter_segment_matches(
    segments: Sequence[_SearchSegment], asked: str
) -> Iterator[tuple[int, int]]:
    q_len = len(asked)
    for seg_text, word_indices, char_starts, char_ends in segments:
        pos = seg_text.find(asked)
        while pos >= 0:
            m_last = bisect_right(char_ends, pos + q_len - 1)
            m_first = bisect_right(char_ends, pos)
            if m_first < m_last:
                tail_pos = seg_text.rfind(asked, pos, char_ends[m_last])
                m_first = bisect_right(char_ends, tail_pos)
            first = word_indices[m_first]
            last = word_indices[m_last]
            if last - first < 16:
                yield first, last
                if m_last + 1 >= len(char_starts):
                    break
                pos = seg_text.find(asked, char_starts[m_last + 1])
            elif m_first + 1 < len(char_starts):
                pos = seg_text.find(asked, char_starts[m_first + 1])
            else:
                break


def _places(
    forms: Sequence[str], hidden: Sequence[bool], asked: str, unspaced: bool
) -> Iterator[tuple[int, int]]:
    """The first and last word of each place that says *asked*, each word in one place only."""
    if unspaced:
        letters = [
            (letter, index)
            for index, form in enumerate(forms)
            for letter in ("\0" if hidden[index] else form)
        ]
        text = "".join(letter for letter, _ in letters)
        after, at = 0, text.find(asked)
        while at >= 0:
            first, last = letters[at][1], letters[at + len(asked) - 1][1]
            if first >= after:
                yield first, last
                after = last + 1
            at = text.find(asked, at + 1)
        return

    if not asked or asked != asked.strip():
        yield from _places_fallback(forms, hidden, asked)
        return

    yield from _iter_segment_matches(_build_search_segments(forms, hidden), asked)


def search_transcript(
    project: EpisodeProject,
    query: str,
    *,
    track_id: str | None = None,
    speaker: str | None = None,
    fuzzy: bool = True,
    include_suppressed: bool = False,
    defaults: EffectiveConfig,
) -> list[TranscriptMatch]:
    """The lines that have the words, then the words themselves, track by track.

    With *fuzzy*, case and the punctuation around a word don't count, as for
    :func:`phrase_matches`, unless *query* is all punctuation.
    """
    matches = _said_in(
        project,
        query,
        track_id=track_id,
        speaker=speaker,
        fuzzy=fuzzy,
        include_suppressed=include_suppressed,
        defaults=defaults,
    )
    return _placed(project, matches)


def search_transcript_part(
    project: EpisodeProject,
    query: str,
    *,
    track_id: str | None = None,
    speaker: str | None = None,
    offset: int,
    limit: int,
    defaults: EffectiveConfig,
) -> tuple[list[TranscriptMatch], Page]:
    """``limit`` matches of :func:`search_transcript` from ``offset`` on, and how many there are."""
    found = _said_in(project, query, track_id=track_id, speaker=speaker, defaults=defaults)
    part, page = page_of(found, offset=offset, limit=limit)
    return _placed(project, part), page


def _placed(project: EpisodeProject, matches: Sequence[TranscriptMatch]) -> list[TranscriptMatch]:
    timeline = SessionTimeline(project, frozen=True)
    return [_with_timeline_spans(timeline, match) for match in matches]


def _memoized_search_segments(
    transcript: Transcript,
    forms: Sequence[str],
    *,
    use_lexicon: bool,
    include_suppressed: bool,
) -> tuple[_SearchSegment, ...]:
    return transcript.memoize_words(
        "search.segments",
        lambda: _build_search_segments(
            forms, [word.suppressed and not include_suppressed for word in transcript.words]
        ),
        inputs=(use_lexicon, include_suppressed),
    )


def _said_in(
    project: EpisodeProject,
    query: str,
    *,
    track_id: str | None,
    speaker: str | None,
    fuzzy: bool = True,
    include_suppressed: bool = False,
    defaults: EffectiveConfig,
) -> list[TranscriptMatch]:
    """The matches of :func:`search_transcript`, without when the show plays them."""
    use_lexicon = bool(lexicon_form(query))
    form = lexicon_form if use_lexicon else normalize_text
    unspaced = is_unspaced(letters_only(query))
    speaker_norm = normalize_text(speaker) if speaker else ""

    def said(text: str) -> str:
        shown = form(text) if fuzzy else text
        return letters_only(shown) if unspaced else shown

    q = said(query) if fuzzy or unspaced else normalize_text(query)
    if not q:
        return []

    matches: list[TranscriptMatch] = []
    combined = derive_combined_transcript(project, defaults=defaults)
    for idx, utt in enumerate(combined.utterances):
        if track_id and utt.track_id != track_id:
            continue
        if speaker_norm and normalize_text(utt.speaker) != speaker_norm:
            continue
        if q in said(utt.text):
            matches.append(
                TranscriptMatch(
                    track_id=utt.track_id,
                    source_id=utt.source_id,
                    start=utt.start,
                    end=utt.end,
                    text=utt.text,
                    speaker=utt.speaker,
                    utterance_index=idx,
                )
            )

    for transcript in _searched(project, track_id):
        if track_id and transcript.track_id != track_id:
            continue
        words = transcript.words
        if not words:
            continue
        tr = project.track_by_id(transcript.track_id)
        sp = tr.speaker if tr else transcript.track_id
        if speaker_norm and sp and normalize_text(sp) != speaker_norm:
            continue
        forms = _word_forms_for_search(
            transcript, use_lexicon=use_lexicon, fuzzy=fuzzy, unspaced=unspaced
        )
        if fuzzy and not unspaced and q == q.strip():
            segments = _memoized_search_segments(
                transcript,
                forms,
                use_lexicon=use_lexicon,
                include_suppressed=include_suppressed,
            )
            hit_spans = _iter_segment_matches(segments, q)
        else:
            hidden = [word.suppressed and not include_suppressed for word in words]
            hit_spans = _places(forms, hidden, q, unspaced)
        for first, last in hit_spans:
            matches.append(
                TranscriptMatch(
                    track_id=transcript.track_id,
                    source_id=transcript.source_id,
                    start=words[first].start,
                    end=words[last].end,
                    text=spaced([w.text for w in words[first : last + 1]]),
                    speaker=sp,
                    word_start_index=first,
                    word_end_index=last,
                )
            )
    return matches

"""Words a person muted, kept through a new transcription of the same recording."""

from __future__ import annotations

import logging
from bisect import bisect_left, bisect_right
from collections.abc import Collection, Iterable

from podcast_mcp.models import EpisodeProject, Transcript, TranscriptKey, TranscriptWord
from podcast_mcp.models.words_revision import set_words
from podcast_mcp.util.text import lexicon_form

log = logging.getLogger(__name__)

_SAME_WORD_SEC = 0.25
"""How far apart one word may start in two transcriptions of a recording."""


class _ByStart:
    """Words in order of start, for the ones that touch a span."""

    def __init__(self, words: Iterable[TranscriptWord]) -> None:
        self.in_order = sorted(words, key=lambda word: (word.start, word.end))
        self._starts = [word.start for word in self.in_order]
        self._longest = max((word.end - word.start for word in self.in_order), default=0.0)

    def near(self, start: float, end: float) -> list[TranscriptWord]:
        first = bisect_left(self._starts, start - self._longest)
        return self.in_order[first : bisect_right(self._starts, end)]


def _overlap(one: TranscriptWord, other: TranscriptWord) -> float:
    return min(one.end, other.end) - max(one.start, other.start)


def _again(word: TranscriptWord, heard: _ByStart) -> TranscriptWord | None:
    """What ``heard`` holds for ``word``, if the same is said there."""
    text = lexicon_form(word.text)
    same = [
        h
        for h in heard.near(word.start - _SAME_WORD_SEC, word.end + _SAME_WORD_SEC)
        if (_overlap(h, word) > 0 or abs(h.start - word.start) <= _SAME_WORD_SEC)
        and lexicon_form(h.text) == text
    ]
    return min(same, key=lambda h: abs(h.start - word.start), default=None)


def _covered(word: TranscriptWord, muted: _ByStart) -> bool:
    """Whether at least half of ``word`` is in the ``muted`` words."""
    near = [
        m
        for m in muted.near(word.start, word.end)
        if m.start <= word.start < m.end or word.start < m.start < word.end
    ]
    return bool(near) and sum(_overlap(word, m) for m in near) >= (word.end - word.start) / 2


def keep_muted_words(
    project: EpisodeProject, new: Iterable[Transcript], *, changed: Collection[TranscriptKey] = ()
) -> None:
    """Put the muted words of the stored transcripts into the ``new`` ones that replace them.

    A muted word is what silences its audio, so a new transcription would make it heard again.
    It stays as it is, in place of what was heard there now, so the same audio stays silent.
    ``changed`` names the transcripts whose audio file is another one now. A cleaned copy says
    the same words at the same times. Another recording doesn't, and starts with none muted.
    """
    stored = {transcript.key: transcript for transcript in project.transcripts}
    for transcript in new:
        old = stored.get(transcript.key)
        if old is None:
            continue
        before = [*old.words, *(entry.word for entry in old.archived_words)]
        muted = _ByStart(word for word in before if word.ignored)
        if not muted.in_order:
            continue
        heard, all_before = _ByStart(transcript.words), _ByStart(before)
        if transcript.key in changed:
            found = sum(_again(word, heard) is not None for word in before)
            if found < len(before) / 2:
                log.warning("track %s holds another recording: none muted", transcript.track_id)
                continue
        said = [again for word in muted.in_order if (again := _again(word, heard)) is not None]
        # Of a word said twice, the one that was not muted stays.
        gone = {id(w) for w in said if (nearest := _again(w, all_before)) and nearest.ignored}
        words = [w for w in heard.in_order if id(w) not in gone and not _covered(w, muted)]
        words += [word.model_copy(deep=True) for word in muted.in_order]
        set_words(transcript, _ByStart(words).in_order)

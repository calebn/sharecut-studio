"""Process-wide revisions for transcript words (#729) and combined utterances (#4461).

Words and combined utterances are edited in place (``w.suspect_hallucination = True``,
``tr.words[i] = ...``, ``u.text = ...``), so object identity cannot key a memo.
``TranscriptWord.__setattr__`` / ``TranscriptWords`` mutators call :func:`bump_words_revision`,
and ``CombinedUtterance.__setattr__`` / ``CombinedUtterances`` mutators call
:func:`bump_combined_revision` after each change; a memo stamped with the revision read
*before* computing is valid only while that revision is unchanged. The two counters are
independent so combined-utterance edits never invalidate words memos or vice versa.
In-memory only: never persisted, restarts per process.

Process-wide on purpose: an edit on any transcript (any track, any project in the process)
costs every other memo on the same counter one recompute, never a stale hit. A per-transcript
counter would need each item to reach every list that holds it (pydantic validation and list
copies share item objects). Revisit if one process serves several concurrently edited projects
and the lower hit rate shows up.
"""

from __future__ import annotations

import functools
import itertools
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from podcast_mcp.models.transcript import Transcript, TranscriptWord


class _RevisionCounter:
    """Lock-free monotonic revision counter backed by ``itertools.count(1)``.

    ``next`` on an ``itertools.count`` is atomic under the GIL, so every bump stores a value
    no other bump stores. Two racing bumps may store theirs out of order, but a stamp
    matches only the single interval its value was current, never after a later bump.

    A free-threaded build (PEP 703, ``python3.13t``) does not document that guarantee for
    ``itertools.count``, so guard the ``next`` call with a ``threading.Lock`` before
    supporting one.
    """

    __slots__ = ("_counter", "_value")

    def __init__(self) -> None:
        self._counter = itertools.count(1)
        self._value = 0

    def current(self) -> int:
        return self._value

    def bump(self) -> None:
        self._value = next(self._counter)


_words = _RevisionCounter()
_combined = _RevisionCounter()


def _bumps_revision(counter: _RevisionCounter, method: Callable[..., Any]) -> Any:
    """Wrap a ``list`` method so it bumps ``counter`` after it runs.

    Typed ``Any`` on purpose: assigning the wrapper as a class attribute keeps ``list``'s own
    signatures for callers (``+=`` still returns the subclass: ``list.__iadd__`` returns self).
    """

    @functools.wraps(method)
    def wrapper(self: list[Any], /, *args: Any, **kwargs: Any) -> Any:
        result = method(self, *args, **kwargs)
        counter.bump()
        return result

    return wrapper


def words_revision() -> int:
    """The current revision; any in-place transcript words change moves it."""
    return _words.current()


def bump_words_revision() -> None:
    """Advance the words revision. Call after the change, never before it (a reader stamps first)."""
    _words.bump()


def bumps_words_revision(method: Callable[..., Any]) -> Any:
    """Wrap a ``list`` method so it bumps the words revision after it runs."""
    return _bumps_revision(_words, method)


def combined_revision() -> int:
    """The current revision; any in-place combined utterances change moves it."""
    return _combined.current()


def bump_combined_revision() -> None:
    """Advance the combined revision. Call after the change, never before it."""
    _combined.bump()


def bumps_combined_revision(method: Callable[..., Any]) -> Any:
    """Wrap a ``list`` method so it bumps the combined revision after it runs."""
    return _bumps_revision(_combined, method)


def set_word(transcript: Transcript, index: int, word: TranscriptWord) -> None:
    """Replace one transcript word. The only place a word is written by index."""
    transcript.words[index] = word


def set_words(transcript: Transcript, words: list[TranscriptWord]) -> None:
    """Replace a transcript's whole word list. The only place the list is reassigned."""
    transcript.words = words

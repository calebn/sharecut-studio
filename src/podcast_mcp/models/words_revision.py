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

    def bump(self) -> int:
        value = next(self._counter)
        self._value = value
        return value


_words = _RevisionCounter()
_word_attrs = _RevisionCounter()
_combined = _RevisionCounter()
_combined_attrs = _RevisionCounter()


def _bumps_revision(counter: _RevisionCounter, method: Callable[..., Any]) -> Any:
    """Wrap a ``list`` method so it bumps ``counter`` and the list's own revision after it runs.

    Typed ``Any`` on purpose: assigning the wrapper as a class attribute keeps ``list``'s own
    signatures for callers (``+=`` still returns the subclass: ``list.__iadd__`` returns self).
    """

    @functools.wraps(method)
    def wrapper(self: Any, /, *args: Any, **kwargs: Any) -> Any:
        result = method(self, *args, **kwargs)
        rev = counter.bump()
        if hasattr(self, "_list_revision"):
            self._list_revision = rev
        return result

    return wrapper


def words_revision() -> int:
    """The current revision; any in-place transcript words change moves it."""
    return _words.current()


def word_attr_revision() -> int:
    """Revision moved by in-place ``TranscriptWord`` attribute writes and manual global bumps."""
    return _word_attrs.current()


def bump_words_revision() -> None:
    """Advance both words and word-attribute revisions. Call after the change, never before."""
    _words.bump()
    _word_attrs.bump()


def bump_words_list_revision() -> None:
    """Advance only the process-wide words revision (for list-level replaces on one transcript)."""
    _words.bump()


def bumps_words_revision(method: Callable[..., Any]) -> Any:
    """Wrap a ``list`` method so it bumps the words revision and the list's own revision."""
    return _bumps_revision(_words, method)


def combined_revision() -> int:
    """The current revision; any in-place combined utterances change moves it."""
    return _combined.current()


def combined_attr_revision() -> int:
    """Revision moved by in-place ``CombinedUtterance`` attribute writes and manual global bumps."""
    return _combined_attrs.current()


def bump_combined_revision() -> None:
    """Advance both combined and utterance-attribute revisions. Call after the change."""
    _combined.bump()
    _combined_attrs.bump()


def bump_combined_list_revision() -> None:
    """Advance only the process-wide combined revision (for list-level replaces on one combined)."""
    _combined.bump()


def bumps_combined_revision(method: Callable[..., Any]) -> Any:
    """Wrap a ``list`` method so it bumps the combined revision and the list's own revision."""
    return _bumps_revision(_combined, method)


def set_word(transcript: Transcript, index: int, word: TranscriptWord) -> None:
    """Replace one transcript word. The only place a word is written by index."""
    transcript.words[index] = word


def set_words(transcript: Transcript, words: list[TranscriptWord]) -> None:
    """Replace a transcript's whole word list. The only place the list is reassigned."""
    transcript.words = words

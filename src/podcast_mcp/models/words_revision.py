"""A process-wide revision of transcript words, for memoizing derived values (#729).

Words are edited in place (``w.suspect_hallucination = True``, ``tr.words[i] = ...``),
so object identity cannot key a memo. ``TranscriptWord.__setattr__`` and every mutator
of ``TranscriptWords`` (``models.transcript``) call :func:`bump_words_revision` after the
change; a memo stamped with :func:`words_revision` read *before* computing is valid only
while the revision is unchanged. In-memory only: never persisted, restarts per process.

Process-wide on purpose: a words edit on any transcript (any track, any project in the
process) costs every other memo one recompute, never a stale hit. A per-transcript
counter would need each ``TranscriptWord`` to reach every list that holds it (pydantic
validation and ``TranscriptWords(...)`` copies share word objects). Revisit if one
process serves several concurrently edited projects and the lower hit rate shows up.
"""

from __future__ import annotations

import functools
import itertools
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from podcast_mcp.models.transcript import Transcript, TranscriptWord

_counter = itertools.count(1)
_revision = 0


def words_revision() -> int:
    """The current revision; any in-place transcript words change moves it."""
    return _revision


def bump_words_revision() -> None:
    """Advance the revision. Call after the change, never before it (a reader stamps first).

    Lock-free: ``next`` on an ``itertools.count`` is atomic, so every bump stores a value
    no other bump stores. Two racing bumps may store theirs out of order, but a stamp
    matches only the single interval its value was current, never after a later bump.

    This relies on the GIL making ``next(_counter)`` atomic. A free-threaded build
    (PEP 703, ``python3.13t``) does not document that guarantee for ``itertools.count``, so
    guard the ``next`` call with a ``threading.Lock`` before supporting one.
    """
    global _revision
    _revision = next(_counter)


def bumps_words_revision(method: Callable[..., Any]) -> Any:
    """Wrap a ``list`` method so it bumps the revision after it runs.

    Typed ``Any`` on purpose: assigning the wrapper as a class attribute keeps ``list``'s own
    signatures for callers (``+=`` still returns the subclass: ``list.__iadd__`` returns self).
    """

    @functools.wraps(method)
    def wrapper(self: list[Any], /, *args: Any, **kwargs: Any) -> Any:
        result = method(self, *args, **kwargs)
        bump_words_revision()
        return result

    return wrapper


def set_word(transcript: Transcript, index: int, word: TranscriptWord) -> None:
    """Replace one transcript word. The only place a word is written by index."""
    transcript.words[index] = word


def set_words(transcript: Transcript, words: list[TranscriptWord]) -> None:
    """Replace a transcript's whole word list. The only place the list is reassigned."""
    transcript.words = words

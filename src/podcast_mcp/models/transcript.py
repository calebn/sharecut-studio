from __future__ import annotations

import copy
from collections.abc import Callable, Hashable, Iterable
from typing import Any, SupportsIndex, TypeVar, cast

from pydantic import BaseModel, Field, PrivateAttr, field_validator, model_serializer

from podcast_mcp.models.project_format import serialize_transcript_word
from podcast_mcp.models.word_text_source import (
    DELIBERATE_TEXT_SOURCES,
    TextSource,
    WrittenSource,
    next_text_source,
)
from podcast_mcp.models.words_revision import (
    bump_combined_list_revision,
    bump_combined_revision,
    bump_words_list_revision,
    bump_words_revision,
    bumps_combined_revision,
    bumps_words_revision,
    combined_attr_revision,
    word_attr_revision,
)

_T = TypeVar("_T")
_ItemT = TypeVar("_ItemT")
_ModelT = TypeVar("_ModelT", bound=BaseModel)
_OBJECT_NEW = object.__new__
_OBJECT_SETATTR = object.__setattr__


def _copy_scalar_model(model: _ModelT, memo: dict[int, Any] | None = None) -> _ModelT:
    """Fast cycle-safe deep copy for models whose fields are immutable scalars/tuples."""
    cls = type(model)
    copied = _OBJECT_NEW(cls)
    if memo is not None:
        memo[id(model)] = copied
    _OBJECT_SETATTR(copied, "__dict__", model.__dict__.copy())
    _OBJECT_SETATTR(copied, "__pydantic_fields_set__", set(model.__pydantic_fields_set__))
    _OBJECT_SETATTR(copied, "__pydantic_extra__", None)
    _OBJECT_SETATTR(copied, "__pydantic_private__", None)
    return copied


_LIST_MUTATORS = (
    "__setitem__",
    "__delitem__",
    "__iadd__",
    "__imul__",
    "append",
    "extend",
    "insert",
    "pop",
    "remove",
    "clear",
    "sort",
    "reverse",
)


class TranscriptWord(BaseModel):
    text: str
    start: float
    end: float
    confidence: float | None = None
    segment_avg_logprob: float | None = None
    segment_no_speech_prob: float | None = None
    segment_compression_ratio: float | None = None
    suppressed: bool = False
    audibility_status: str | None = None
    dominant_track: str | None = None
    speaker_match_track: str | None = None
    speaker_match_score: float | None = None
    # Own-track audio under this word is digital silence (Whisper hallucination, #521).
    suspect_hallucination: bool = False
    # Mean CTC posterior (0..1) of forced-aligner frames; None = Whisper times (#195).
    alignment_score: float | None = None
    # ASR/aligner span before word-span plausibility trim shortened it (#979).
    trimmed_from: tuple[float, float] | None = None
    # Start before align_tracks snapped it onto own-mic onset (#1059).
    snapped_from: float | None = None
    # Person-set timing; align_tracks leaves it alone until re-timed.
    timing_edited: bool = False
    # Over its class cap with more voice than cap; times kept, queued for refine.
    overlong: bool = False
    # Text-and-audio hide without a cut or EditDecision (#633); distinct from bleed `suppressed`.
    ignored: bool = False
    # Explicit `suppressed` decision; reconcile leaves it alone (#768).
    audibility_locked: bool = False
    text_source: TextSource = "asr"

    _serialize_segment_metrics = model_serializer(mode="wrap")(
        lambda self, handler: serialize_transcript_word(self, handler)
    )

    @property
    def text_is_deliberate(self) -> bool:
        return self.text_source in DELIBERATE_TEXT_SOURCES

    def rewritten(
        self,
        text: str,
        *,
        source: WrittenSource,
        keep_evidence: bool,
        override_deliberate: bool = False,
    ) -> TranscriptWord:
        changed = text != self.text
        update: dict[str, object] = {
            "text": text,
            "confidence": 1.0,
            "text_source": next_text_source(
                [self.text_source],
                source=source,
                same_text=not changed,
                override_deliberate=override_deliberate,
            ),
        }
        if changed and not keep_evidence:
            update.update(alignment_score=None, suspect_hallucination=False)
        return self.model_copy(update=update)

    def retime(self, start: float, end: float, *, by_person: bool = False) -> None:
        """Set this word's source span, the one place a word's timing changes in place.

        The new start is the word's own: ``snapped_from`` (the start before an
        ``align_tracks`` move, #1059) no longer applies, so a later run cannot put the old
        start back. A person's timing also keeps ``align_tracks`` from judging the word.
        """
        self.start, self.end = start, end
        self.snapped_from = None
        self.timing_edited = by_person

    def resolve_auto_suppression(self, would_suppress: bool) -> bool:
        """Value an automatic suppression writer should use for `suppressed`.

        Speaker attribution (`engines/speaker_id.py`) and the low-audibility
        heuristic scan (`suppress_low_audibility_words`) route their `suppressed`
        decision through this instead of writing the field directly, so
        `audibility_locked` (a person or agent's explicit decision, #768/#781)
        can never be silently overwritten by a new writer. Reconcile
        (`engines/transcript_reconcile.py`) does not call this: it has its own
        equivalent guard, skipping a locked word (`w.ignored or w.audibility_locked`
        in `_reconcile_word`) before it ever computes a new verdict.
        """
        return self.suppressed if self.audibility_locked else would_suppress

    def __deepcopy__(self, memo: dict[int, Any] | None = None) -> TranscriptWord:
        if (
            type(self) is TranscriptWord
            and self.__pydantic_extra__ is None
            and self.__pydantic_private__ is None
        ):
            return _copy_scalar_model(self, memo)
        return super().__deepcopy__(memo)

    def __setattr__(self, name: str, value: Any) -> None:
        # In-place edits (refresh_silence_flags, word_align) must invalidate words memos (#729);
        # re-setting an equal value (the per-pass suspect_hallucination = False resets) does not.
        unchanged = name in type(self).model_fields and getattr(self, name) == value
        super().__setattr__(name, value)
        if not unchanged:
            bump_words_revision()


class ArchivedTranscriptWord(BaseModel):
    """A cut word retained with its source-clock position and original order."""

    ordinal: int = Field(ge=0)
    word: TranscriptWord

    def __deepcopy__(self, memo: dict[int, Any] | None = None) -> ArchivedTranscriptWord:
        if (
            type(self) is ArchivedTranscriptWord
            and self.__pydantic_extra__ is None
            and self.__pydantic_private__ is None
        ):
            copied = _copy_scalar_model(self, memo)
            word = self.word
            if (
                type(word) is TranscriptWord
                and word.__pydantic_extra__ is None
                and word.__pydantic_private__ is None
            ):
                hit = None if memo is None else memo.get(id(word))
                copied.__dict__["word"] = hit if hit is not None else _copy_scalar_model(word, memo)
            else:
                copied.__dict__["word"] = copy.deepcopy(word, memo)
            return copied
        return super().__deepcopy__(memo)


# One transcript per (track_id, source_id) within a project.
TranscriptKey = tuple[str, str | None]


class _MemoizedRevisionList(list[_ItemT]):
    """A ``list`` carrying a revision-stamped memo; copies start empty and do not bump."""

    __slots__ = ("_list_revision", "_memo")

    def __init_subclass__(
        cls,
        *,
        wrap_mutator: Callable[[Callable[..., Any]], Any] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init_subclass__(**kwargs)
        if wrap_mutator is not None:
            for name in _LIST_MUTATORS:
                setattr(cls, name, wrap_mutator(getattr(list, name)))

    def __init__(self, items: Iterable[_ItemT] = ()) -> None:
        super().__init__(items)
        self._list_revision: int = 0
        self._memo: dict[str, tuple[Hashable, Hashable, object]] = {}

    def __reduce_ex__(self, _protocol: SupportsIndex) -> tuple[Any, ...]:
        # deepcopy/pickle rebuild via __init__: no per-item append, so no revision bump.
        return (type(self), (list(self),))

    def __deepcopy__(self, memo: dict[int, Any] | None = None) -> _MemoizedRevisionList[_ItemT]:
        cls = type(self)
        copied = list.__new__(cls)
        if memo is None:
            memo = {}
        memo[id(self)] = copied
        deepcopy = copy.deepcopy
        memo_get = memo.get
        items: list[Any] = []
        append = items.append
        for item in self:
            if (
                isinstance(item, TranscriptWord | CombinedUtterance)
                and (type(item) is TranscriptWord or type(item) is CombinedUtterance)
                and item.__pydantic_extra__ is None
                and item.__pydantic_private__ is None
            ):
                hit = memo_get(id(item))
                append(hit if hit is not None else _copy_scalar_model(item, memo))
            else:
                append(deepcopy(item, memo))
        list.__init__(copied, items)
        copied._list_revision = 0
        copied._memo = {}
        return copied

    def _current_revision(self) -> Hashable:
        raise NotImplementedError

    def copy_preserving_memo(self) -> _MemoizedRevisionList[_ItemT]:
        """Shallow list copy over the same items, carrying forward currently valid memo entries."""
        copied = type(self)(self)
        if self._memo:
            current = self._current_revision()
            target_rev = copied._current_revision()
            copied._memo = {
                k: (target_rev, inputs, value)
                for k, (rev, inputs, value) in self._memo.items()
                if rev == current
            }
        return copied

    def current_revision(self) -> Hashable:
        """Current ``(list_revision, attr_revision)`` stamp for this list."""
        return self._current_revision()

    def peek_memoized(self, key: str, *, inputs: Hashable = None) -> tuple[bool, object]:
        """Return ``(True, value)`` when ``key`` is cached at the current revision and ``inputs``."""
        revision = self._current_revision()
        hit = self._memo.get(key)
        if hit is not None and hit[0] == revision and hit[1] == inputs:
            return True, hit[2]
        return False, None

    def put_memoized(
        self, key: str, value: object, *, revision: Hashable, inputs: Hashable = None
    ) -> None:
        """Store ``value`` under ``key`` stamped with a ``revision`` read before computation."""
        self._memo[key] = (revision, inputs, value)

    def memoized(self, key: str, compute: Callable[[], _T], *, inputs: Hashable = None) -> _T:
        """``compute()``, reused until the tracked revision changes in this process.

        ``inputs`` names what the value depends on besides the list items: a different value
        recomputes and replaces the entry under ``key``.

        The value is stored and returned by reference, so memoize only immutable values
        (``str``, ``int``, tuples, frozen dataclasses); mutating a returned list or dict would
        corrupt the entry for every later reader.

        Not a lock: call it the way every project read runs, from one thread or while
        holding ``util.project_state.project_state_lock(project)`` when another thread
        may edit these items in place. Without that, ``compute()`` may see a torn list,
        but the revision is stamped before computing and the writer bumps after its
        change to a never-seen revision, so a wrong value is served only until that
        bump lands and is never revalidated after it.
        """
        revision = self._current_revision()  # stamp before computing: a concurrent edit then misses
        hit = self._memo.get(key)
        if hit is not None and hit[0] == revision and hit[1] == inputs:
            return cast(_T, hit[2])
        value = compute()
        self._memo[key] = (revision, inputs, value)
        return value


class TranscriptWords(_MemoizedRevisionList[TranscriptWord], wrap_mutator=bumps_words_revision):
    """``Transcript.words``: a list whose every mutation bumps the words revision (#729).

    Carries a memo of values derived from these words (:meth:`memoized`); copies start
    with an empty memo and do not bump the revision. The memo lives on the list rather
    than in a module-level ``lru_cache`` keyed on ``(workspace path, track_id,
    words_revision())`` (the ``engines/asr_silence`` idiom): loading or deep-copying a
    project builds new words without moving the revision, so a path-keyed entry could
    answer for words it never saw, while a memo on the list dies with its words. Any
    value derived from one transcript's words can use it via
    :meth:`Transcript.memoize_words`.
    """

    __slots__ = ()

    def _current_revision(self) -> tuple[int, int]:
        return (self._list_revision, word_attr_revision())


class Transcript(BaseModel):
    track_id: str
    language: str = "en"
    # Normalized code ASR decoded in: the explicit language, or the detected one on an auto run.
    # None = never recorded (legacy, or an auto run that reported none).
    asr_language: str | None = None
    words: list[TranscriptWord] = Field(default_factory=TranscriptWords)
    archived_words: list[ArchivedTranscriptWord] = Field(default_factory=list)
    # When set, words are source-media seconds for that sources[] row (multi-file
    # speaker track). None = whole-track / primary media transcript.
    source_id: str | None = None
    # The transcript context's vocabulary_revision whose Whisper prompt produced these words.
    vocabulary_revision: str | None = None
    # Full SHA-256 of the media these words were transcribed from (None = legacy/seeded).
    audio_sha256: str | None = None
    # Size and mtime (ns) of that media when audio_sha256 was taken; both matching skips re-hashing.
    audio_size: int | None = None
    audio_mtime_ns: int | None = None
    # Fingerprint of media, silence filter settings and word spans last used to set flags.
    silence_filter_fingerprint: str | None = None
    # Forced aligner (engines.models.word_aligner catalog id) that re-timed these words; None =
    # Whisper's own times (transcribe.forced_alignment off, failed, or never run on them).
    word_aligner: str | None = None
    # ctc_forced_align.ALIGNMENT_SCORE_METHOD that produced words[].alignment_score; None = no
    # scores (Whisper's times, or re-timed before #195). A mismatch counts as not re-timed.
    alignment_score_method: str | None = None
    # True once a user/agent correction, suppression or verify changed the words.
    user_edited: bool = False
    _packed_base: Any = PrivateAttr(default=None)
    _refine_texts_base: Any = PrivateAttr(default=None)

    def __eq__(self, other: Any) -> bool:
        if not isinstance(other, Transcript):
            return NotImplemented
        if type(self) is not type(other) or (self.__pydantic_extra__ or {}) != (
            other.__pydantic_extra__ or {}
        ):
            return False
        if self.__dict__ == other.__dict__:
            return True
        fields = type(self).model_fields.keys()
        if self.__dict__.keys() <= fields and other.__dict__.keys() <= fields:
            return False
        return all(self.__dict__.get(k) == other.__dict__.get(k) for k in fields)

    def active_words_with_ordinals(self) -> list[tuple[int, TranscriptWord]]:
        """Place active words around archive slots without changing their list order."""
        if not self.archived_words:
            return list(enumerate(self.words))
        archived_ords = sorted({entry.ordinal for entry in self.archived_words})
        k = len(archived_ords)
        a_idx = 0
        while a_idx < k and archived_ords[a_idx] < 0:
            a_idx += 1
        ordinal = 0
        pos = 0
        words = self.words
        n = len(words)
        result: list[tuple[int, TranscriptWord]] = []
        while pos < n:
            if a_idx >= k:
                result.extend(enumerate(words[pos:], ordinal))
                break
            next_arch = archived_ords[a_idx]
            if next_arch == ordinal:
                ordinal += 1
                a_idx += 1
                while a_idx < k and archived_ords[a_idx] == ordinal:
                    ordinal += 1
                    a_idx += 1
                continue
            gap = min(n - pos, next_arch - ordinal)
            result.extend(enumerate(words[pos : pos + gap], ordinal))
            pos += gap
            ordinal += gap
        return result

    @field_validator("words", mode="after")
    @classmethod
    def _tracked_words(cls, words: list[TranscriptWord]) -> list[TranscriptWord]:
        return words if isinstance(words, TranscriptWords) else TranscriptWords(words)

    def __setattr__(self, name: str, value: Any) -> None:
        if name != "words":
            super().__setattr__(name, value)
            return
        if isinstance(value, TranscriptWords) and value is self.__dict__.get("words"):
            # `tr.words += [...]` / `*=`: the list mutator already bumped. Keep this list (and
            # its memo) but still go through pydantic so `words` joins model_fields_set.
            super().__setattr__(name, value)
            return
        # Always a fresh list: two transcripts never share one list or memo.
        super().__setattr__(name, TranscriptWords(value))
        bump_words_list_revision()

    def peek_memoized_words(self, key: str, *, inputs: Hashable = None) -> tuple[bool, object]:
        """Return ``(True, cached)`` if ``key`` is currently valid on ``self.words``."""
        words = self.words
        if isinstance(words, TranscriptWords):
            return words.peek_memoized(key, inputs=inputs)
        return False, None

    def memoize_words(self, key: str, compute: Callable[[], _T], *, inputs: Hashable = None) -> _T:
        """``compute()`` cached on ``self.words`` until any transcript words change (#729).

        ``key`` names the derived value (e.g. ``"prosody.words_fingerprint"``); the value is
        returned by reference, so it must be immutable. Words that skipped validation
        (``model_copy(update=...)``) are a plain list: computed every call.
        """
        words = self.words
        if isinstance(words, TranscriptWords):
            return words.memoized(key, compute, inputs=inputs)
        return compute()

    @property
    def key(self) -> TranscriptKey:
        """Identity within a project: ``(track_id, source_id)``."""
        return (self.track_id, self.source_id)


class CombinedUtterance(BaseModel):
    track_id: str
    source_id: str | None = None
    speaker: str
    start: float
    end: float
    text: str

    def __deepcopy__(self, memo: dict[int, Any] | None = None) -> CombinedUtterance:
        if (
            type(self) is CombinedUtterance
            and self.__pydantic_extra__ is None
            and self.__pydantic_private__ is None
        ):
            return _copy_scalar_model(self, memo)
        return super().__deepcopy__(memo)

    def __setattr__(self, name: str, value: Any) -> None:
        unchanged = (
            name in type(self).model_fields
            and name in self.__dict__
            and self.__dict__[name] == value
        )
        super().__setattr__(name, value)
        if not unchanged:
            bump_combined_revision()


class CombinedUtterances(
    _MemoizedRevisionList[CombinedUtterance], wrap_mutator=bumps_combined_revision
):
    """``CombinedTranscript.utterances``: a list whose every mutation bumps the combined revision.

    Carries a memo of values derived from these utterances (:meth:`memoized`); copies start
    with an empty memo and do not bump the revision.
    """

    __slots__ = ()

    def _current_revision(self) -> tuple[int, int]:
        return (self._list_revision, combined_attr_revision())


class CombinedTranscript(BaseModel):
    utterances: list[CombinedUtterance] = Field(default_factory=CombinedUtterances)

    @field_validator("utterances", mode="after")
    @classmethod
    def _tracked_utterances(cls, utterances: list[CombinedUtterance]) -> list[CombinedUtterance]:
        return (
            utterances
            if isinstance(utterances, CombinedUtterances)
            else CombinedUtterances(utterances)
        )

    def __setattr__(self, name: str, value: Any) -> None:
        if name != "utterances":
            super().__setattr__(name, value)
            return
        if isinstance(value, CombinedUtterances) and value is self.__dict__.get("utterances"):
            # `combined.utterances += [...]` / `*=`: the list mutator already bumped. Keep this
            # list (and its memo) but still go through pydantic so `utterances` joins model_fields_set.
            super().__setattr__(name, value)
            return
        # Always a fresh list: two combined transcripts never share one list or memo.
        super().__setattr__(name, CombinedUtterances(value))
        bump_combined_list_revision()


class TranscriptsSection(BaseModel):
    per_track: list[Transcript] = Field(default_factory=list)
    combined: CombinedTranscript | None = None

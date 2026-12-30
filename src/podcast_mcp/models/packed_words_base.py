"""Incremental base cache for ``pack_transcript`` and archive-invariant text digests."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any, TypeVar, cast

from podcast_mcp.models.transcript import (
    ArchivedTranscriptWord,
    Transcript,
    TranscriptWord,
    TranscriptWords,
)
from podcast_mcp.models.words_revision import word_attr_revision

_PackedT = TypeVar("_PackedT")
_RunT = TypeVar("_RunT")

ArchiveSignature = tuple[tuple[int, TranscriptWord], ...]


@dataclass(frozen=True, slots=True)
class PackedWordBase:
    """Immutable full-transcript blob & slot identity table for incremental packing."""

    word_attr_rev: int
    slots: tuple[TranscriptWord, ...]
    data: bytes
    ref: Any


def archive_signature(archive: Sequence[ArchivedTranscriptWord]) -> ArchiveSignature:
    """Identity signature over ``archived_words`` entries."""
    return tuple((entry.ordinal, entry.word) for entry in archive)


def same_archive_signature(old: ArchiveSignature, new: ArchiveSignature) -> bool:
    """True when ``old`` and ``new`` hold identical ``(ordinal, word_obj)`` pairs in order."""
    return len(old) == len(new) and all(
        a[0] == b[0] and a[1] is b[1] for a, b in zip(old, new, strict=True)
    )


def slots_match_by_identity(
    slots: tuple[TranscriptWord, ...],
    words: Sequence[TranscriptWord],
    archive: Sequence[ArchivedTranscriptWord],
) -> bool:
    """True when ``words`` and ``archive`` partition ``slots`` by exact ``is`` identity."""
    n_total = len(slots)
    if len(words) + len(archive) != n_total:
        return False
    if not archive:
        return all(w is s for w, s in zip(words, slots, strict=True))
    seen: set[int] = set()
    for entry in archive:
        ord_ = entry.ordinal
        if ord_ < 0 or ord_ >= n_total or ord_ in seen or entry.word is not slots[ord_]:
            return False
        seen.add(ord_)
    active_pos = 0
    slot_pos = 0
    for ord_ in sorted(seen):
        gap = ord_ - slot_pos
        if gap > 0:
            for j in range(gap):
                if words[active_pos + j] is not slots[slot_pos + j]:
                    return False
            active_pos += gap
        slot_pos = ord_ + 1
    return all(words[active_pos + j] is slots[slot_pos + j] for j in range(n_total - slot_pos))


def contiguous_slots(
    words: Sequence[TranscriptWord], archive: Sequence[ArchivedTranscriptWord]
) -> tuple[TranscriptWord, ...] | None:
    """Build contiguous ``0..N-1`` slot tuple when ordinals partition ``0..N-1`` cleanly."""
    if not archive:
        return tuple(words)
    n_total = len(words) + len(archive)
    slots: list[TranscriptWord | None] = [None] * n_total
    for entry in archive:
        ord_ = entry.ordinal
        if ord_ < 0 or ord_ >= n_total or slots[ord_] is not None:
            return None
        slots[ord_] = entry.word
    it = iter(words)
    return tuple(next(it) if item is None else item for item in slots)


def _incremental_runs(
    archive: Sequence[ArchivedTranscriptWord], make_run: Callable[[int, int, int], _RunT]
) -> tuple[_RunT, ...]:
    runs: list[_RunT] = []
    last_ord = -1
    last_len = 0
    for entry in archive:
        ord_ = entry.ordinal
        if runs and ord_ == last_ord + last_len:
            last_len += 1
            runs[-1] = make_run(last_ord, last_ord, last_len)
            continue
        last_ord = ord_
        last_len = 1
        runs.append(make_run(ord_, ord_, 1))
    return tuple(runs)


def remember_packed_entry(transcript: Transcript, packed: Any, memo_key: str) -> None:
    """Cache ``packed`` and a contiguous slot base on ``transcript`` after hydration."""
    words = transcript.words
    archive = transcript.archived_words
    attr_rev = word_attr_revision()
    if isinstance(words, TranscriptWords):
        sig = archive_signature(archive)
        words.memoized(memo_key, lambda: (sig, packed))
    if len(words) + len(archive) != packed.ref.count or not all(
        run.slot == run.ordinal for run in packed.archived
    ):
        transcript._packed_base = None
        return
    slots = contiguous_slots(words, archive)
    transcript._packed_base = (
        None
        if slots is None
        else PackedWordBase(word_attr_rev=attr_rev, slots=slots, data=packed.data, ref=packed.ref)
    )


def pack_transcript_cached(
    transcript: Transcript,
    *,
    memo_key: str,
    pack_fn: Callable[[Sequence[TranscriptWord], Sequence[ArchivedTranscriptWord]], _PackedT],
    make_run: Callable[[int, int, int], _RunT],
    make_packed: Callable[[bytes, Any, tuple[_RunT, ...]], _PackedT],
) -> _PackedT:
    """Pack ``transcript`` reusing word-list memo or incremental ``_packed_base`` when valid."""
    words = transcript.words
    archive = transcript.archived_words
    if not isinstance(words, TranscriptWords):
        return pack_fn(words, archive)
    sig = archive_signature(archive)
    revision = words.current_revision()
    hit, entry = words.peek_memoized(memo_key)
    if hit:
        cached_sig, cached_packed = cast(tuple[ArchiveSignature, _PackedT], entry)
        if same_archive_signature(cached_sig, sig):
            return cached_packed
    attr_rev = word_attr_revision()
    base = transcript._packed_base
    if (
        isinstance(base, PackedWordBase)
        and attr_rev == base.word_attr_rev
        and slots_match_by_identity(base.slots, words, archive)
    ):
        packed = make_packed(base.data, base.ref, _incremental_runs(archive, make_run))
        words.put_memoized(memo_key, (sig, packed), revision=revision)
        return packed
    packed = pack_fn(words, archive)
    slots = contiguous_slots(words, archive)
    ref = getattr(packed, "ref", None)
    data = getattr(packed, "data", None)
    transcript._packed_base = (
        PackedWordBase(word_attr_rev=attr_rev, slots=slots, data=data, ref=ref)
        if slots is not None and isinstance(data, bytes) and ref is not None
        else None
    )
    words.put_memoized(memo_key, (sig, packed), revision=revision)
    return packed

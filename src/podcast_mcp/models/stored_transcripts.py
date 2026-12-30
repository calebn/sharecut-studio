"""The packed form of one transcript's words: a columnar blob plus archive ranges (#6495).

``pack_words`` turns the live ``list[TranscriptWord]`` and the archived (cut) words into

* one blob of canonical bytes holding every word, active and cut, in original order, and
* ``archived`` runs ``[slot, ordinal, length]`` saying which slots of the blob are cut.

A cut moves words from ``words`` to ``archived_words`` without changing any word, so it
changes the runs and leaves the blob (and its sha256) byte-identical. Restoring a cut word
does the same in reverse. Only an edit to a word's own fields changes the blob.

The blob is compact JSON with a fixed key order::

    {"format":"words/1","count":N,"text":[..],"start":[..],"end":[..],"confidence":[..],
     "runs":{"segment_avg_logprob":[[-0.21,12],..]},"sparse":{"suppressed":[[4,true],..]}}

``COLUMNS`` is the only place that knows the 21 ``TranscriptWord`` fields: each field has a
kind (dense, runs or sparse), a coercion and its default, and a column that is all default
is left out. A field the table lacks fails at import (and in ``test_stored_transcripts``),
so a new ``TranscriptWord`` field can never be silently dropped from a project.

Times are float64 written as the shortest text that reads back as the same float64, so
every finite value, ``-0.0`` included, round-trips bit-exactly. ``TIME_FIELDS`` and
``_time`` are the one place a different time representation (#6497) swaps in; that change
also renames ``WORDS_FORMAT``.

This module is pure: it reads and writes no file. ``project/object_store.py`` keeps the
bytes. Decoding treats the blob as untrusted: run lengths, column lengths and archive
ranges are checked before anything is expanded.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import repeat
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from podcast_mcp.models.packed_words_base import (
    pack_transcript_cached,
    remember_packed_entry,
)
from podcast_mcp.models.stored_transcripts_codec import (
    _ACCEPTED as _ACCEPTED,
)
from podcast_mcp.models.stored_transcripts_codec import (
    MAX_WORDS as MAX_WORDS,
)
from podcast_mcp.models.stored_transcripts_codec import (
    TIME_FIELDS as TIME_FIELDS,
)
from podcast_mcp.models.stored_transcripts_codec import (
    WORDS_FORMAT as WORDS_FORMAT,
)
from podcast_mcp.models.stored_transcripts_codec import (
    ArchivedRun as ArchivedRun,
)
from podcast_mcp.models.stored_transcripts_codec import (
    Column as Column,
)
from podcast_mcp.models.stored_transcripts_codec import (
    ColumnTable as ColumnTable,
)
from podcast_mcp.models.stored_transcripts_codec import (
    DecodedColumns,
)
from podcast_mcp.models.stored_transcripts_codec import (
    Kind as Kind,
)
from podcast_mcp.models.stored_transcripts_codec import (
    StoredWordsError as StoredWordsError,
)
from podcast_mcp.models.stored_transcripts_codec import (
    _apply_sparse as _apply_sparse,
)
from podcast_mcp.models.stored_transcripts_codec import (
    _bad as _bad,
)
from podcast_mcp.models.stored_transcripts_codec import (
    _check_sparse as _check_sparse,
)
from podcast_mcp.models.stored_transcripts_codec import (
    _coerce_dense_values as _coerce_dense_values,
)
from podcast_mcp.models.stored_transcripts_codec import (
    _decode_columns as _decode_columns,
)
from podcast_mcp.models.stored_transcripts_codec import (
    _decode_dense_column as _decode_dense_column,
)
from podcast_mcp.models.stored_transcripts_codec import (
    _dump as _dump,
)
from podcast_mcp.models.stored_transcripts_codec import (
    _encode_runs_column as _encode_runs_column,
)
from podcast_mcp.models.stored_transcripts_codec import (
    _encode_sparse_column as _encode_sparse_column,
)
from podcast_mcp.models.stored_transcripts_codec import (
    _expand_runs_column as _expand_runs_column,
)
from podcast_mcp.models.stored_transcripts_codec import (
    _flag as _flag,
)
from podcast_mcp.models.stored_transcripts_codec import (
    _float as _float,
)
from podcast_mcp.models.stored_transcripts_codec import (
    _materialize_rows as _materialize_rows,
)
from podcast_mcp.models.stored_transcripts_codec import (
    _model_columns as _model_columns,
)
from podcast_mcp.models.stored_transcripts_codec import (
    _optional_float as _optional_float,
)
from podcast_mcp.models.stored_transcripts_codec import (
    _optional_text as _optional_text,
)
from podcast_mcp.models.stored_transcripts_codec import (
    _pair as _pair,
)
from podcast_mcp.models.stored_transcripts_codec import (
    _same_bit_value as _same_bit_value,
)
from podcast_mcp.models.stored_transcripts_codec import (
    _section as _section,
)
from podcast_mcp.models.stored_transcripts_codec import (
    _text as _text,
)
from podcast_mcp.models.stored_transcripts_codec import (
    _text_source as _text_source,
)
from podcast_mcp.models.stored_transcripts_codec import (
    _time as _time,
)
from podcast_mcp.models.stored_transcripts_codec import (
    accepted_rows as _codec_accepted_rows,
)
from podcast_mcp.models.stored_transcripts_codec import (
    check_archive as check_archive,
)
from podcast_mcp.models.stored_transcripts_codec import (
    check_columns_cover as _codec_check_columns_cover,
)
from podcast_mcp.models.stored_transcripts_codec import (
    decode_rows as _codec_decode_rows,
)
from podcast_mcp.models.stored_transcripts_codec import (
    encode_rows as _codec_encode_rows,
)
from podcast_mcp.models.transcript import (
    ArchivedTranscriptWord,
    CombinedTranscript,
    CombinedUtterance,
    CombinedUtterances,
    Transcript,
    TranscriptWord,
)

_MEMO_KEY = "stored_transcripts.pack"
_COMBINED_MEMO_KEY = "stored_transcripts.pack_combined"
_SHA256_PATTERN = r"^[0-9a-f]{64}$"
_OBJECT_SETATTR = object.__setattr__
_NEW_WORD = TranscriptWord.__new__
_NEW_UTTERANCE = CombinedUtterance.__new__


def _check_direct_construct_safe(model: type[BaseModel]) -> None:
    if (
        model.__pydantic_post_init__
        or model.__private_attributes__
        or model.__pydantic_root_model__
        or model.model_config.get("extra") == "allow"
        or any(
            field.alias is not None or field.validation_alias is not None
            for field in model.model_fields.values()
        )
    ):
        raise RuntimeError(f"{model.__name__} requires BaseModel.model_construct")


_check_direct_construct_safe(TranscriptWord)
_check_direct_construct_safe(CombinedUtterance)


class ObjectRef(BaseModel):
    """Names a stored blob: the sha256 of its uncompressed bytes and how many words it holds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sha256: str = Field(pattern=_SHA256_PATTERN)
    count: int = Field(ge=0, le=MAX_WORDS)


@dataclass(frozen=True, slots=True)
class PackedWords:
    data: bytes
    ref: ObjectRef
    archived: tuple[ArchivedRun, ...]


COLUMNS: tuple[Column, ...] = _model_columns(
    TranscriptWord,
    ("text", Kind.DENSE, _text),
    ("start", Kind.DENSE, _time),
    ("end", Kind.DENSE, _time),
    ("confidence", Kind.DENSE, _optional_float),
    ("alignment_score", Kind.DENSE, _optional_float),
    ("segment_avg_logprob", Kind.RUNS, _optional_float),
    ("segment_no_speech_prob", Kind.RUNS, _optional_float),
    ("segment_compression_ratio", Kind.RUNS, _optional_float),
    ("audibility_status", Kind.RUNS, _optional_text),
    ("dominant_track", Kind.RUNS, _optional_text),
    ("speaker_match_track", Kind.RUNS, _optional_text),
    ("speaker_match_score", Kind.RUNS, _optional_float),
    ("suppressed", Kind.SPARSE, _flag),
    ("suspect_hallucination", Kind.SPARSE, _flag),
    ("trimmed_from", Kind.SPARSE, _pair),
    ("snapped_from", Kind.SPARSE, _optional_float),
    ("timing_edited", Kind.SPARSE, _flag),
    ("overlong", Kind.SPARSE, _flag),
    ("ignored", Kind.SPARSE, _flag),
    ("audibility_locked", Kind.SPARSE, _flag),
    ("text_source", Kind.SPARSE, _text_source),
)

WORDS = ColumnTable(WORDS_FORMAT, COLUMNS)


def check_columns_cover(fields: Iterable[str], columns: Iterable[Column] = COLUMNS) -> None:
    """Fail when a ``TranscriptWord`` field has no column (or a column names no field)."""
    _codec_check_columns_cover(fields, columns)


check_columns_cover(TranscriptWord.model_fields)


def encode_rows(rows: Sequence[Mapping[str, Any]], table: ColumnTable = WORDS) -> bytes:
    """Canonical bytes for ``rows`` (live words pass ``word.__dict__``, a step passes raw dicts)."""
    return _codec_encode_rows(rows, table)


def accepted_rows(
    rows: Iterable[Mapping[str, Any]], table: ColumnTable = WORDS
) -> list[dict[str, Any]]:
    """Raw ``rows`` with each value read as the models read it: ``"1.5"`` is a time, ``1`` a flag."""
    return _codec_accepted_rows(rows, table)


def decode_rows(
    data: bytes, *, count: int | None = None, table: ColumnTable = WORDS
) -> list[dict[str, Any]]:
    """Validated word field dicts from ``data``; ``count`` is the ref's count, when known."""
    return _codec_decode_rows(data, count=count, table=table)


def _active_ordinals(count: int, archived: set[int]) -> list[int]:
    ordinals: list[int] = []
    ordinal = 0
    for _ in range(count):
        while ordinal in archived:
            ordinal += 1
        ordinals.append(ordinal)
        ordinal += 1
    return ordinals


def pack_rows(
    rows: Sequence[Mapping[str, Any]], archived: Sequence[tuple[int, Mapping[str, Any]]]
) -> PackedWords:
    """Pack active word ``rows`` and ``archived`` ``(ordinal, row)`` pairs."""
    if not archived:
        data = encode_rows(rows)
        ref = ObjectRef(sha256=hashlib.sha256(data).hexdigest(), count=len(rows))
        return PackedWords(data, ref, ())
    ordinals = _active_ordinals(len(rows), {ordinal for ordinal, _ in archived})
    items: list[tuple[int, int, int, Mapping[str, Any]]] = [
        (ordinal, 0, index, row)
        for index, (ordinal, row) in enumerate(zip(ordinals, rows, strict=True))
    ]
    items.extend((ordinal, 1, index, row) for index, (ordinal, row) in enumerate(archived))
    items.sort(key=lambda item: item[:3])
    slot_of_archived = {index: slot for slot, (_, kind, index, _) in enumerate(items) if kind == 1}
    runs: list[ArchivedRun] = []
    for index, (ordinal, _) in enumerate(archived):
        slot = slot_of_archived[index]
        last = runs[-1] if runs else None
        if (
            last is not None
            and slot == last.slot + last.length
            and ordinal == last.ordinal + last.length
        ):
            runs[-1] = last._replace(length=last.length + 1)
            continue
        runs.append(ArchivedRun(slot, ordinal, 1))
    data = encode_rows([item[3] for item in items])
    ref = ObjectRef(sha256=hashlib.sha256(data).hexdigest(), count=len(items))
    return PackedWords(data, ref, tuple(runs))


def pack_words(
    words: Sequence[TranscriptWord], archived: Sequence[ArchivedTranscriptWord]
) -> PackedWords:
    """Pack active ``words`` and the ``archived`` cut words into a blob and archive runs."""
    return pack_rows(
        [word.__dict__ for word in words],
        [(entry.ordinal, entry.word.__dict__) for entry in archived],
    )


def remember_packed(transcript: Transcript, packed: PackedWords) -> None:
    """Hand ``pack_transcript`` the packed form ``transcript`` was just decoded from."""
    remember_packed_entry(transcript, packed, _MEMO_KEY)


def pack_transcript(transcript: Transcript) -> PackedWords:
    """``pack_words`` for one transcript, reused until its words or its archive change."""
    return pack_transcript_cached(
        transcript,
        memo_key=_MEMO_KEY,
        pack_fn=pack_words,
        make_run=ArchivedRun,
        make_packed=PackedWords,
    )


def _sparse_values(
    sparse: Mapping[str, list[tuple[int, Any]]], name: str, default: Any, size: int
) -> Iterable[Any]:
    pairs = sparse.get(name)
    if pairs is None:
        return repeat(default, size)
    values = [default] * size
    for slot, value in pairs:
        values[slot] = value
    return values


def _sparse_field_sets(
    sparse: Mapping[str, list[tuple[int, Any]]], base_fields: set[str]
) -> dict[int, set[str]]:
    by_slot: dict[int, set[str]] = {}
    for name, pairs in sparse.items():
        for slot, _ in pairs:
            fset = by_slot.get(slot)
            if fset is None:
                fset = base_fields.copy()
                by_slot[slot] = fset
            fset.add(name)
    return by_slot


def _word_columns_iter(decoded: DecodedColumns) -> Iterable[tuple[Any, ...]]:
    size = decoded.size
    cols = decoded.columns
    sparse = decoded.sparse
    nones = [None] * size
    return zip(
        cols["text"],
        cols["start"],
        cols["end"],
        cols.get("confidence") or nones,
        cols.get("segment_avg_logprob") or nones,
        cols.get("segment_no_speech_prob") or nones,
        cols.get("segment_compression_ratio") or nones,
        _sparse_values(sparse, "suppressed", False, size),
        cols.get("audibility_status") or nones,
        cols.get("dominant_track") or nones,
        cols.get("speaker_match_track") or nones,
        cols.get("speaker_match_score") or nones,
        _sparse_values(sparse, "suspect_hallucination", False, size),
        cols.get("alignment_score") or nones,
        _sparse_values(sparse, "trimmed_from", None, size),
        _sparse_values(sparse, "snapped_from", None, size),
        _sparse_values(sparse, "timing_edited", False, size),
        _sparse_values(sparse, "overlong", False, size),
        _sparse_values(sparse, "ignored", False, size),
        _sparse_values(sparse, "audibility_locked", False, size),
        _sparse_values(sparse, "text_source", "asr", size),
        strict=True,
    )


def _construct_words(decoded: DecodedColumns) -> list[TranscriptWord]:
    if decoded.size == 0:
        return []
    base_fields = set(decoded.columns)
    by_slot = _sparse_field_sets(decoded.sparse, base_fields) if decoded.sparse else None
    new_word = _NEW_WORD
    obj_setattr = _OBJECT_SETATTR
    words: list[TranscriptWord] = []
    append = words.append
    for idx, (
        t,
        s,
        e,
        conf,
        sal,
        snsp,
        scr,
        sup,
        aud,
        dt,
        smt,
        sms,
        sh,
        als,
        tf,
        sf,
        te,
        ov,
        ig,
        al,
        ts,
    ) in enumerate(_word_columns_iter(decoded)):
        word = new_word(TranscriptWord)
        obj_setattr(
            word,
            "__dict__",
            {
                "text": t,
                "start": s,
                "end": e,
                "confidence": conf,
                "segment_avg_logprob": sal,
                "segment_no_speech_prob": snsp,
                "segment_compression_ratio": scr,
                "suppressed": sup,
                "audibility_status": aud,
                "dominant_track": dt,
                "speaker_match_track": smt,
                "speaker_match_score": sms,
                "suspect_hallucination": sh,
                "alignment_score": als,
                "trimmed_from": tf,
                "snapped_from": sf,
                "timing_edited": te,
                "overlong": ov,
                "ignored": ig,
                "audibility_locked": al,
                "text_source": ts,
            },
        )
        obj_setattr(
            word,
            "__pydantic_fields_set__",
            (by_slot.get(idx) or base_fields.copy()) if by_slot is not None else base_fields.copy(),
        )
        obj_setattr(word, "__pydantic_extra__", None)
        obj_setattr(word, "__pydantic_private__", None)
        append(word)
    return words


def unpack_words(
    data: bytes, archived: Sequence[ArchivedRun | Sequence[int]], *, count: int | None = None
) -> tuple[list[TranscriptWord], list[ArchivedTranscriptWord]]:
    """The active words and the archived words ``data`` and its archive runs describe."""
    try:
        runs = [ArchivedRun(*run) for run in archived]
    except TypeError as exc:
        raise _bad("an archive range is malformed") from exc
    decoded = _decode_columns(data, count=count, table=WORDS)
    cut = check_archive(runs, decoded.size)
    words = _construct_words(decoded)
    active = [word for word, is_cut in zip(words, cut, strict=True) if not is_cut]
    cut_words = [
        ArchivedTranscriptWord.model_construct(
            ordinal=run.ordinal + offset,
            word=words[run.slot + offset],
        )
        for run in runs
        for offset in range(run.length)
    ]
    return active, cut_words


COMBINED_FORMAT = "combined/1"
COMBINED_COLUMNS: tuple[Column, ...] = _model_columns(
    CombinedUtterance,
    ("text", Kind.DENSE, _text),
    ("start", Kind.DENSE, _time),
    ("end", Kind.DENSE, _time),
    ("track_id", Kind.RUNS, _text),
    ("source_id", Kind.RUNS, _optional_text),
    ("speaker", Kind.RUNS, _text),
)
COMBINED = ColumnTable(COMBINED_FORMAT, COMBINED_COLUMNS)
check_columns_cover(CombinedUtterance.model_fields, COMBINED_COLUMNS)


@dataclass(frozen=True, slots=True)
class PackedCombined:
    data: bytes
    ref: ObjectRef


def pack_combined_rows(rows: Sequence[Mapping[str, Any]]) -> PackedCombined:
    """Pack combined utterance rows (``utterance.__dict__`` or a raw dict) into one blob."""
    data = encode_rows(rows, COMBINED)
    return PackedCombined(data, ObjectRef(sha256=hashlib.sha256(data).hexdigest(), count=len(rows)))


def remember_packed_combined(combined: CombinedTranscript, packed: PackedCombined) -> None:
    """Hand ``pack_combined`` the packed form ``combined`` was just decoded from."""
    utterances = combined.utterances
    if isinstance(utterances, CombinedUtterances):
        utterances.memoized(_COMBINED_MEMO_KEY, lambda: packed)


def pack_combined(combined: CombinedTranscript) -> PackedCombined:
    """``pack_combined_rows`` for one combined transcript, reused until utterances change."""
    utterances = combined.utterances
    if not isinstance(utterances, CombinedUtterances):
        return pack_combined_rows([utterance.__dict__ for utterance in utterances])
    return utterances.memoized(
        _COMBINED_MEMO_KEY,
        lambda: pack_combined_rows([utterance.__dict__ for utterance in utterances]),
    )


def unpack_combined(data: bytes, *, count: int | None = None) -> CombinedTranscript:
    """Decode ``data`` directly into a tracked ``CombinedTranscript``."""
    decoded = _decode_columns(data, count=count, table=COMBINED)
    if decoded.size == 0:
        return CombinedTranscript(utterances=CombinedUtterances())
    cols = decoded.columns
    base_fields = set(cols)
    new_utterance = _NEW_UTTERANCE
    obj_setattr = _OBJECT_SETATTR
    utterances: list[CombinedUtterance] = []
    append = utterances.append
    for t, s, e, tid, sid, spk in zip(
        cols["text"],
        cols["start"],
        cols["end"],
        cols["track_id"],
        cols.get("source_id") or [None] * decoded.size,
        cols["speaker"],
        strict=True,
    ):
        utterance = new_utterance(CombinedUtterance)
        obj_setattr(
            utterance,
            "__dict__",
            {
                "track_id": tid,
                "source_id": sid,
                "speaker": spk,
                "start": s,
                "end": e,
                "text": t,
            },
        )
        obj_setattr(utterance, "__pydantic_fields_set__", base_fields.copy())
        obj_setattr(utterance, "__pydantic_extra__", None)
        obj_setattr(utterance, "__pydantic_private__", None)
        append(utterance)
    return CombinedTranscript(utterances=CombinedUtterances(utterances))

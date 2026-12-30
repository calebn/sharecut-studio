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
ranges are checked before anything is expanded, and then pydantic validates each word.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, NamedTuple, cast, get_args

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError

from podcast_mcp.models.project_errors import ProjectUnreadableError
from podcast_mcp.models.transcript import (
    ArchivedTranscriptWord,
    CombinedTranscript,
    CombinedUtterance,
    CombinedUtterances,
    Transcript,
    TranscriptWord,
    TranscriptWords,
)
from podcast_mcp.models.word_text_source import TextSource

WORDS_FORMAT = "words/1"
TIME_FIELDS = ("start", "end")
MAX_WORDS = 5_000_000
_MEMO_KEY = "stored_transcripts.pack"
_COMBINED_MEMO_KEY = "stored_transcripts.pack_combined"
_SHA256_PATTERN = r"^[0-9a-f]{64}$"
_TEXT_SOURCES: frozenset[str] = frozenset(get_args(TextSource))
_isfinite = math.isfinite
_copysign = math.copysign
_SENTINEL = object()
_WORDS_ADAPTER: TypeAdapter[list[TranscriptWord]] = TypeAdapter(list[TranscriptWord])
_UTTERANCES_ADAPTER: TypeAdapter[list[CombinedUtterance]] = TypeAdapter(list[CombinedUtterance])


class StoredWordsError(ProjectUnreadableError):
    """A words blob or archive range list is malformed (a damaged or hostile project)."""


class ObjectRef(BaseModel):
    """Names a stored blob: the sha256 of its uncompressed bytes and how many words it holds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sha256: str = Field(pattern=_SHA256_PATTERN)
    count: int = Field(ge=0, le=MAX_WORDS)


class ArchivedRun(NamedTuple):
    """``length`` consecutive blob slots from ``slot`` are cut words, ordinals ``ordinal``..."""

    slot: int
    ordinal: int
    length: int


@dataclass(frozen=True, slots=True)
class PackedWords:
    data: bytes
    ref: ObjectRef
    archived: tuple[ArchivedRun, ...]


class Kind(StrEnum):
    DENSE = "dense"
    RUNS = "runs"
    SPARSE = "sparse"


Coerce = Callable[[Any], Any]


@dataclass(frozen=True, slots=True)
class Column:
    name: str
    kind: Kind
    default: Any
    coerce: Coerce
    required: bool = False


def _bad(message: str) -> StoredWordsError:
    return StoredWordsError(
        f"A stored transcript is damaged ({message}). Restore the project from a backup."
    )


def _float(value: int | float) -> float:
    try:
        return float(value)
    except OverflowError:
        raise _bad("a number is too large") from None


def _time(value: Any) -> float:
    if type(value) is float and _isfinite(value):
        return value
    if type(value) is int:
        return _float(value)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _bad("a time is not a number")
    number = _float(value)
    if not _isfinite(number):
        raise _bad("a time is not finite")
    return number


def _optional_float(value: Any) -> float | None:
    if value is None:
        return None
    if type(value) is float:
        return value if _isfinite(value) else None
    if type(value) is int:
        return _float(value)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise _bad("a score is not a number")
    number = _float(value)
    return number if _isfinite(number) else None


def _text(value: Any) -> str:
    if type(value) is str and value.isascii():
        return value
    if not isinstance(value, str):
        raise _bad("a word is not text")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        raise _bad("text is not valid Unicode") from None
    return value


def _optional_text(value: Any) -> str | None:
    return None if value is None else _text(value)


def _text_source(value: Any) -> TextSource:
    if not isinstance(value, str) or value not in _TEXT_SOURCES:
        raise _bad("a word is not valid")
    return cast(TextSource, value)


def _flag(value: Any) -> bool:
    if not isinstance(value, bool):
        raise _bad("a flag is not true or false")
    return value


def _pair(value: Any) -> tuple[float, float] | None:
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        raise _bad("a trimmed span is not a pair")
    return (_time(value[0]), _time(value[1]))


_ACCEPTED: dict[Coerce, TypeAdapter[Any]] = {
    _time: TypeAdapter(float),
    _optional_float: TypeAdapter(float | None),
    _text: TypeAdapter(str),
    _optional_text: TypeAdapter(str | None),
    _text_source: TypeAdapter(TextSource),
    _flag: TypeAdapter(bool),
    _pair: TypeAdapter(tuple[float, float] | None),
}


def _model_columns(model: type[BaseModel], *specs: tuple[str, Kind, Coerce]) -> tuple[Column, ...]:
    """One column per spec; ``model`` alone decides which are required and what is default.

    A column that is all default is left out of the blob and read back as the model's own
    default. A field with no default has nothing to be read back as, so its column is
    required: always written, and refused when missing.
    """
    columns = []
    for name, kind, coerce in specs:
        field = model.model_fields[name]
        required = field.is_required()
        if required and kind is Kind.SPARSE:
            raise RuntimeError(f"required field {name!r} cannot be a sparse column")
        columns.append(Column(name, kind, None if required else field.default, coerce, required))
    return tuple(columns)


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


@dataclass(frozen=True, slots=True)
class ColumnTable:
    """One stored row type: its format name and the columns every row is split into."""

    format: str
    columns: tuple[Column, ...]

    def of_kind(self, kind: Kind) -> tuple[Column, ...]:
        return tuple(column for column in self.columns if column.kind is kind)


WORDS = ColumnTable(WORDS_FORMAT, COLUMNS)


def check_columns_cover(fields: Iterable[str], columns: Iterable[Column] = COLUMNS) -> None:
    """Fail when a ``TranscriptWord`` field has no column (or a column names no field)."""
    named = [column.name for column in columns]
    missing = set(fields) - set(named)
    extra = set(named) - set(fields)
    if missing or extra or len(named) != len(set(named)):
        raise RuntimeError(
            "stored_transcripts.COLUMNS must list every TranscriptWord field once "
            f"(missing {sorted(missing)}, unknown {sorted(extra)})"
        )
    for name in TIME_FIELDS:
        if name not in named:
            raise RuntimeError(f"stored_transcripts.COLUMNS must hold the time field {name!r}")


check_columns_cover(TranscriptWord.model_fields)


def _same_bit_value(a: Any, b: Any) -> bool:
    """Bit-exact equality: ``0.0`` and ``-0.0`` differ, ``0`` and ``0.0`` differ, tuples by element."""
    if a is b:
        return True
    if a is None or b is None:
        return False
    ta, tb = type(a), type(b)
    if ta is float or tb is float:
        if ta is not tb or a != b:
            return False
        return a != 0.0 or (_copysign(1.0, a) < 0.0) is (_copysign(1.0, b) < 0.0)
    if ta is tuple or tb is tuple:
        return (
            ta is tb
            and len(a) == len(b)
            and all(_same_bit_value(x, y) for x, y in zip(a, b, strict=True))
        )
    return bool(a == b)


def _dump(value: Any) -> Any:
    return list(value) if type(value) is tuple else value


def _coerce_dense_values(values: list[Any], coerce: Coerce) -> list[Any]:
    if coerce is _text:
        return [v if type(v) is str and v.isascii() else _text(v) for v in values]
    if coerce is _time:
        return [v if type(v) is float and _isfinite(v) else _time(v) for v in values]
    if coerce is _optional_float:
        return [
            None if v is None else (v if type(v) is float and _isfinite(v) else _optional_float(v))
            for v in values
        ]
    if coerce is _optional_text:
        return [
            None if v is None else (v if type(v) is str and v.isascii() else _text(v))
            for v in values
        ]
    return [coerce(v) for v in values]


def _encode_runs_column(
    rows: Sequence[Mapping[str, Any]], column: Column
) -> list[list[Any]] | None:
    if not rows:
        return None
    name, default, coerce = column.name, column.default, column.coerce
    encoded: list[list[Any]] = []
    last_val: Any = _SENTINEL
    for row in rows:
        raw = row.get(name, default)
        if encoded and (
            raw is last_val
            or (type(raw) is float and type(last_val) is float and raw == last_val and raw != 0.0)
            or (type(raw) is str and type(last_val) is str and raw == last_val)
        ):
            encoded[-1][1] += 1
            continue
        value = coerce(raw)
        if encoded and _same_bit_value(value, last_val):
            encoded[-1][1] += 1
        else:
            encoded.append([_dump(value), 1])
            last_val = value
    if not column.required and len(encoded) == 1 and _same_bit_value(last_val, default):
        return None
    return encoded


def _encode_sparse_column(rows: Sequence[Mapping[str, Any]], column: Column) -> list[list[Any]]:
    name, default, coerce = column.name, column.default, column.coerce
    fast_is = (default is None and coerce in (_optional_float, _optional_text, _pair)) or (
        type(default) is bool and coerce is _flag
    )
    fast_str = coerce is _text_source and type(default) is str and default in _TEXT_SOURCES
    pairs: list[list[Any]] = []
    for slot, row in enumerate(rows):
        raw = row.get(name, default)
        if (fast_is and raw is default) or (
            fast_str and (raw is default or (type(raw) is str and raw == default))
        ):
            continue
        value = coerce(raw)
        if not _same_bit_value(value, default):
            pairs.append([slot, _dump(value)])
    return pairs


def encode_rows(rows: Sequence[Mapping[str, Any]], table: ColumnTable = WORDS) -> bytes:
    """Canonical bytes for ``rows`` (live words pass ``word.__dict__``, a step passes raw dicts).

    A field a row lacks takes its default; a row that lacks a required field raises. Floats go
    through ``float()`` so ``1`` and ``1.0`` give the same bytes. A non-finite time raises; a
    non-finite optional score becomes null.
    """
    document: dict[str, Any] = {"format": table.format, "count": len(rows)}
    for column in table.of_kind(Kind.DENSE):
        default = column.default
        values = _coerce_dense_values(
            [row.get(column.name, default) for row in rows], column.coerce
        )
        if column.required or (
            any(v is not None for v in values)
            if default is None
            else any(not _same_bit_value(v, default) for v in values)
        ):
            document[column.name] = values
    if runs := {
        c.name: enc for c in table.of_kind(Kind.RUNS) if (enc := _encode_runs_column(rows, c))
    }:
        document["runs"] = runs
    if sparse := {
        c.name: pairs
        for c in table.of_kind(Kind.SPARSE)
        if (pairs := _encode_sparse_column(rows, c))
    }:
        document["sparse"] = sparse
    return json.dumps(document, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode(
        "ascii"
    )


def accepted_rows(
    rows: Iterable[Mapping[str, Any]], table: ColumnTable = WORDS
) -> list[dict[str, Any]]:
    """Raw ``rows`` with each value read as the models read it: ``"1.5"`` is a time, ``1`` a flag.

    For a file saved with inline words. A stored blob is only ever read strictly.
    """
    try:
        return [
            {
                column.name: _ACCEPTED[column.coerce].validate_python(row[column.name])
                for column in table.columns
                if column.name in row
            }
            for row in rows
        ]
    except ValidationError:
        raise _bad("a value is not valid") from None


def _decode_dense_column(values: Any, size: int, name: str, coerce: Coerce) -> list[Any]:
    if not isinstance(values, list) or len(values) != size:
        raise _bad(f"column {name} does not match the word count")
    return _coerce_dense_values(values, coerce)


def _expand_runs_column(raw: Any, count: int, name: str, coerce: Coerce) -> list[Any]:
    if not isinstance(raw, list):
        raise _bad(f"column {name} is not a list")
    total = 0
    expanded: list[Any] = []
    extend = expanded.extend
    last_raw: Any = _SENTINEL
    last_parsed: Any = None
    for item in raw:
        if not isinstance(item, list) or len(item) != 2:
            raise _bad(f"column {name} has a malformed run")
        length = item[1]
        if not isinstance(length, int) or isinstance(length, bool) or length < 1:
            raise _bad(f"column {name} has a bad run length")
        total += length
        if total > count:
            raise _bad(f"column {name} runs are longer than the word count")
        raw_value = item[0]
        # Reuse cached str/identical coercions without coalescing distinct 0.0 / -0.0 floats.
        if raw_value is last_raw or (
            type(raw_value) is str and type(last_raw) is str and raw_value == last_raw
        ):
            parsed = last_parsed
        else:
            parsed = coerce(raw_value)
            last_raw = raw_value
            last_parsed = parsed
        if length == 1:
            expanded.append(parsed)
        else:
            extend([parsed] * length)
    if total != count:
        raise _bad(f"column {name} runs do not add up to the word count")
    return expanded


def _check_sparse(raw: Any, count: int, name: str) -> list[tuple[int, Any]]:
    if not isinstance(raw, list):
        raise _bad(f"column {name} is not a list")
    pairs: list[tuple[int, Any]] = []
    previous = -1
    for item in raw:
        if not isinstance(item, list) or len(item) != 2:
            raise _bad(f"column {name} has a malformed entry")
        slot = item[0]
        if not isinstance(slot, int) or isinstance(slot, bool) or not previous < slot < count:
            raise _bad(f"column {name} has a slot out of order or out of range")
        previous = slot
        pairs.append((slot, item[1]))
    return pairs


def _section(raw: Any, kind: Kind, table: ColumnTable) -> tuple[dict[str, Any], dict[str, Column]]:
    by_name = {column.name: column for column in table.of_kind(kind)}
    if not isinstance(raw, dict) or set(raw) - set(by_name):
        raise _bad(f"its {kind.value} section is not valid")
    return raw, by_name


def _materialize_rows(columns: dict[str, list[Any]], size: int) -> list[dict[str, Any]]:
    """Build row dicts from aligned column lists, using dict literals on common table shapes."""
    if not columns:
        return [{} for _ in range(size)]
    keys = tuple(columns)
    if keys == ("text", "start", "end", "track_id", "speaker"):
        return [
            {"text": t, "start": s, "end": e, "track_id": tid, "speaker": spk}
            for t, s, e, tid, spk in zip(
                columns["text"],
                columns["start"],
                columns["end"],
                columns["track_id"],
                columns["speaker"],
                strict=True,
            )
        ]
    if keys == ("text", "start", "end", "track_id", "source_id", "speaker"):
        return [
            {
                "text": t,
                "start": s,
                "end": e,
                "track_id": tid,
                "source_id": sid,
                "speaker": spk,
            }
            for t, s, e, tid, sid, spk in zip(
                columns["text"],
                columns["start"],
                columns["end"],
                columns["track_id"],
                columns["source_id"],
                columns["speaker"],
                strict=True,
            )
        ]
    if keys == ("text", "start", "end", "confidence"):
        return [
            {"text": t, "start": s, "end": e, "confidence": conf}
            for t, s, e, conf in zip(
                columns["text"],
                columns["start"],
                columns["end"],
                columns["confidence"],
                strict=True,
            )
        ]
    if keys == ("text", "start", "end"):
        return [
            {"text": t, "start": s, "end": e}
            for t, s, e in zip(columns["text"], columns["start"], columns["end"], strict=True)
        ]
    return [dict(zip(keys, values, strict=True)) for values in zip(*columns.values(), strict=True)]


def _apply_sparse(rows: list[dict[str, Any]], raw: Any, count: int, table: ColumnTable) -> None:
    section, by_name = _section(raw, Kind.SPARSE, table)
    for name, entries in section.items():
        coerce = by_name[name].coerce
        for slot, value in _check_sparse(entries, count, name):
            rows[slot][name] = coerce(value)


def decode_rows(
    data: bytes, *, count: int | None = None, table: ColumnTable = WORDS
) -> list[dict[str, Any]]:
    """Validated word field dicts from ``data``; ``count`` is the ref's count, when known."""
    try:
        document = json.loads(data)
    except (ValueError, RecursionError) as exc:
        raise _bad("it is not valid JSON") from exc
    if not isinstance(document, dict) or document.get("format") != table.format:
        raise _bad(f"it is not a {table.format} blob")
    allowed = {"format", "count", "runs", "sparse", *(c.name for c in table.of_kind(Kind.DENSE))}
    if set(document) - allowed:
        raise _bad("it has an unknown column")
    size = document.get("count")
    if not isinstance(size, int) or isinstance(size, bool) or not 0 <= size <= MAX_WORDS:
        raise _bad("its word count is not valid")
    if count is not None and size != count:
        raise _bad("its word count does not match its reference")
    columns: dict[str, list[Any]] = {}
    for column in table.of_kind(Kind.DENSE):
        if column.name not in document:
            if column.required:
                raise _bad(f"column {column.name} is missing")
            continue
        columns[column.name] = _decode_dense_column(
            document[column.name], size, column.name, column.coerce
        )
    runs_section, run_columns = _section(document.get("runs", {}), Kind.RUNS, table)
    if size:
        for column in run_columns.values():
            if column.required and column.name not in runs_section:
                raise _bad(f"column {column.name} is missing")
    for name, raw_runs in runs_section.items():
        columns[name] = _expand_runs_column(raw_runs, size, name, run_columns[name].coerce)
    rows = _materialize_rows(columns, size)
    _apply_sparse(rows, document.get("sparse", {}), size, table)
    return rows


def _words_from_rows(rows: Iterable[Mapping[str, Any]]) -> list[TranscriptWord]:
    row_list = rows if isinstance(rows, list) else list(rows)
    try:
        return _WORDS_ADAPTER.validate_python(row_list)
    except ValidationError as exc:
        raise _bad("a word is not valid") from exc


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
    """Pack active word ``rows`` and ``archived`` ``(ordinal, row)`` pairs.

    Word rows are mappings (``word.__dict__`` for a live word, a raw dict for the step that
    migrates a document), so the migration needs no live model. The blob holds every word
    in original order; the runs name which of its slots are cut.
    """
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


def _archive_signature(
    archive: Sequence[ArchivedTranscriptWord],
) -> tuple[tuple[int, TranscriptWord], ...]:
    return tuple((entry.ordinal, entry.word) for entry in archive)


def remember_packed(transcript: Transcript, packed: PackedWords) -> None:
    """Hand ``pack_transcript`` the packed form ``transcript`` was just decoded from.

    An edited word or a changed archive packs afresh.
    """
    words = transcript.words
    if isinstance(words, TranscriptWords):
        signature = _archive_signature(transcript.archived_words)
        words.memoized(_MEMO_KEY, lambda: (signature, packed))


def pack_transcript(transcript: Transcript) -> PackedWords:
    """``pack_words`` for one transcript, reused until its words or its archive change.

    The bytes and ref are memoized on the words list (valid while the process-wide words
    revision is unchanged) together with the archive's ``(ordinal, word)`` objects, so a
    cut that only moves words between the lists is recognised as a different archive.
    """
    words = transcript.words
    archive = transcript.archived_words
    if not isinstance(words, TranscriptWords):
        return pack_words(words, archive)
    signature = _archive_signature(archive)
    cached_signature, packed = words.memoized(
        _MEMO_KEY, lambda: (signature, pack_words(words, archive))
    )
    if len(cached_signature) == len(signature) and all(
        old[0] == new[0] and old[1] is new[1]
        for old, new in zip(cached_signature, signature, strict=True)
    ):
        return packed
    return pack_words(words, archive)


def _check_archive(runs: Sequence[ArchivedRun], count: int) -> list[bool]:
    cut = [False] * count
    for run in runs:
        slot, ordinal, length = run
        if (
            not all(isinstance(n, int) and not isinstance(n, bool) for n in run)
            or slot < 0
            or ordinal < 0
            or length < 1
            or slot + length > count
        ):
            raise _bad("an archive range is out of bounds")
        if any(cut[slot : slot + length]):
            raise _bad("archive ranges overlap")
        cut[slot : slot + length] = [True] * length
    return cut


def unpack_words(
    data: bytes, archived: Sequence[ArchivedRun | Sequence[int]], *, count: int | None = None
) -> tuple[list[TranscriptWord], list[ArchivedTranscriptWord]]:
    """The active words and the archived words ``data`` and its archive runs describe."""
    try:
        runs = [ArchivedRun(*run) for run in archived]
    except TypeError as exc:
        raise _bad("an archive range is malformed") from exc
    rows = decode_rows(data, count=count)
    cut = _check_archive(runs, len(rows))
    words = _words_from_rows(rows)
    active = [word for word, is_cut in zip(words, cut, strict=True) if not is_cut]
    cut_words = [
        ArchivedTranscriptWord(ordinal=run.ordinal + offset, word=words[run.slot + offset])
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
    """Hand ``pack_combined`` the packed form ``combined`` was just decoded from.

    Any edit to an utterance or the utterances list packs afresh.
    """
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
    rows = decode_rows(data, count=count, table=COMBINED)
    try:
        return CombinedTranscript(utterances=_UTTERANCES_ADAPTER.validate_python(rows))
    except ValidationError as exc:
        raise _bad("an utterance is not valid") from exc

"""Pure columnar codec helpers for stored transcripts (#6495, #7446)."""

from __future__ import annotations

import json
import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, NamedTuple, cast, get_args

from pydantic import BaseModel, TypeAdapter, ValidationError

from podcast_mcp.models.project_errors import ProjectUnreadableError
from podcast_mcp.models.word_text_source import TextSource

WORDS_FORMAT = "words/1"
TIME_FIELDS = ("start", "end")
MAX_WORDS = 5_000_000
_TEXT_SOURCES: frozenset[str] = frozenset(get_args(TextSource))
_STR_CACHE_MAX = 1024
_isfinite = math.isfinite
_copysign = math.copysign
_SENTINEL = object()


class StoredWordsError(ProjectUnreadableError):
    """A words blob or archive range list is malformed (a damaged or hostile project)."""


class ArchivedRun(NamedTuple):
    """``length`` consecutive blob slots from ``slot`` are cut words, ordinals ``ordinal``..."""

    slot: int
    ordinal: int
    length: int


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


@dataclass(frozen=True, slots=True)
class ColumnTable:
    """One stored row type: its format name and the columns every row is split into."""

    format: str
    columns: tuple[Column, ...]

    def of_kind(self, kind: Kind) -> tuple[Column, ...]:
        return tuple(column for column in self.columns if column.kind is kind)


@dataclass(frozen=True, slots=True)
class DecodedColumns:
    """Validated dense/run column lists and sparse slot overrides for one decoded blob."""

    size: int
    columns: dict[str, list[Any]]
    sparse: dict[str, list[tuple[int, Any]]]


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


def check_columns_cover(fields: Iterable[str], columns: Iterable[Column]) -> None:
    """Fail when a model field has no column (or a column names no field)."""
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
        try:
            if "".join(values).isascii():
                return values
        except TypeError:
            pass
        return [v if type(v) is str and v.isascii() else _text(v) for v in values]
    if coerce is _time:
        if set(map(type, values)) <= {float} and _isfinite(sum(values)):
            return values
        return [v if type(v) is float and _isfinite(v) else _time(v) for v in values]
    if coerce is _optional_float:
        types = set(map(type, values))
        if types <= {type(None)} or (
            types <= {float, type(None)} and _isfinite(sum(filter(None, values)))
        ):
            return values
        return [
            None if v is None else (v if type(v) is float and _isfinite(v) else _optional_float(v))
            for v in values
        ]
    if coerce is _optional_text:
        types = set(map(type, values))
        if types <= {type(None)} or (
            types <= {str, type(None)} and "".join(filter(None, values)).isascii()
        ):
            return values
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
    last_raw: Any = _SENTINEL
    str_ok: set[str] | None = set() if coerce in (_text, _optional_text, _text_source) else None
    for row in rows:
        raw = row.get(name, default)
        if encoded and (
            raw is last_val
            or raw is last_raw
            or (type(raw) is float and type(last_val) is float and raw == last_val and raw != 0.0)
            or (type(raw) is str and type(last_val) is str and raw == last_val)
        ):
            encoded[-1][1] += 1
            continue
        if str_ok is not None and type(raw) is str and raw in str_ok:
            value = raw
        else:
            value = coerce(raw)
            if str_ok is not None and type(value) is str and len(str_ok) < _STR_CACHE_MAX:
                str_ok.add(value)
        if encoded and _same_bit_value(value, last_val):
            encoded[-1][1] += 1
            last_raw = raw
        else:
            encoded.append([_dump(value), 1])
            last_val = value
            last_raw = raw
    if not column.required and len(encoded) == 1 and _same_bit_value(last_val, default):
        return None
    return encoded


def _encode_sparse_column(rows: Sequence[Mapping[str, Any]], column: Column) -> list[list[Any]]:
    name, default, coerce = column.name, column.default, column.coerce
    pairs: list[list[Any]] = []
    if (default is None and coerce in (_optional_float, _optional_text, _pair)) or (
        type(default) is bool and coerce is _flag
    ):
        for slot, row in enumerate(rows):
            raw = row.get(name, default)
            if raw is default:
                continue
            value = coerce(raw)
            if not _same_bit_value(value, default):
                pairs.append([slot, _dump(value)])
        return pairs
    if coerce is _text_source and type(default) is str and default in _TEXT_SOURCES:
        for slot, row in enumerate(rows):
            raw = row.get(name, default)
            if raw is default or (type(raw) is str and raw == default):
                continue
            value = coerce(raw)
            if not _same_bit_value(value, default):
                pairs.append([slot, _dump(value)])
        return pairs
    for slot, row in enumerate(rows):
        value = coerce(row.get(name, default))
        if not _same_bit_value(value, default):
            pairs.append([slot, _dump(value)])
    return pairs


def encode_rows(rows: Sequence[Mapping[str, Any]], table: ColumnTable) -> bytes:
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


def accepted_rows(rows: Iterable[Mapping[str, Any]], table: ColumnTable) -> list[dict[str, Any]]:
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
    str_ok: set[str] | None = set() if coerce in (_text, _optional_text, _text_source) else None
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
        elif str_ok is not None and type(raw_value) is str and raw_value in str_ok:
            parsed = raw_value
            last_raw = raw_value
            last_parsed = parsed
        else:
            parsed = coerce(raw_value)
            if str_ok is not None and type(parsed) is str and len(str_ok) < _STR_CACHE_MAX:
                str_ok.add(parsed)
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
    if keys == ("text", "start", "end", "confidence", "alignment_score"):
        return [
            {"text": t, "start": s, "end": e, "confidence": conf, "alignment_score": aln}
            for t, s, e, conf, aln in zip(
                columns["text"],
                columns["start"],
                columns["end"],
                columns["confidence"],
                columns["alignment_score"],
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


def _apply_sparse(rows: list[dict[str, Any]], sparse: Mapping[str, list[tuple[int, Any]]]) -> None:
    for name, pairs in sparse.items():
        for slot, value in pairs:
            rows[slot][name] = value


def _decode_columns(data: bytes, *, count: int | None = None, table: ColumnTable) -> DecodedColumns:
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
    sparse_section, sparse_columns = _section(document.get("sparse", {}), Kind.SPARSE, table)
    sparse: dict[str, list[tuple[int, Any]]] = {}
    for name, entries in sparse_section.items():
        coerce = sparse_columns[name].coerce
        sparse[name] = [(slot, coerce(val)) for slot, val in _check_sparse(entries, size, name)]
    return DecodedColumns(size=size, columns=columns, sparse=sparse)


def decode_rows(
    data: bytes, *, count: int | None = None, table: ColumnTable
) -> list[dict[str, Any]]:
    """Validated word field dicts from ``data``; ``count`` is the ref's count, when known."""
    decoded = _decode_columns(data, count=count, table=table)
    rows = _materialize_rows(decoded.columns, decoded.size)
    _apply_sparse(rows, decoded.sparse)
    return rows


def check_archive(runs: Sequence[ArchivedRun], count: int) -> list[bool]:
    """Validate archive runs against ``count`` and return a boolean cut mask of length ``count``."""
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

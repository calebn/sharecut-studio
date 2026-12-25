import ast
import typing
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal, get_args

from pydantic import TypeAdapter

from podcast_mcp.services.record import landing_edits, landing_math
from podcast_mcp.services.record import live_comments_results as results
from podcast_mcp.services.record.landing_math import take_offsets_s
from podcast_mcp.services.record.live_comments import RecordLiveCommentStore
from podcast_mcp.services.record.live_comments_results import LiveCommentRow

COLUMNS = [
    "session_id",
    "comment_id",
    "take_index",
    "recording_ms",
    "pressed_wall_ms",
    "author",
    "body",
    "created_ns",
    "landed_ns",
    "visibility",
]


def _upsert(store):
    return store.upsert(
        session_id="s",
        comment_id="live-a",
        take_index=1,
        recording_ms=250,
        pressed_wall_ms=9,
        author="p_a",
        body="nice",
    )


def test_module_has_no_future_import():
    tree = ast.parse(Path(results.__file__).read_text(encoding="utf-8"))
    imports = [n for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    assert "__future__" not in {n.module for n in imports}


def test_typed_dicts_come_from_typing_extensions():
    source = Path(results.__file__).read_text(encoding="utf-8")
    assert "from typing_extensions import TypedDict" in source


def test_module_defines_only_the_closed_type():
    defined = {
        name
        for name, value in vars(results).items()
        if isinstance(value, type) and value.__module__ == results.__name__
    }
    assert defined == {"LiveCommentRow"}


def test_row_is_closed_in_select_order():
    assert list(LiveCommentRow.__annotations__) == COLUMNS
    assert LiveCommentRow.__required_keys__ == frozenset(COLUMNS)
    assert LiveCommentRow.__optional_keys__ == frozenset()


def test_row_hints_are_pinned():
    assert typing.get_type_hints(LiveCommentRow) == {
        "session_id": str,
        "comment_id": str,
        "take_index": int,
        "recording_ms": int,
        "pressed_wall_ms": int,
        "author": str,
        "body": str,
        "created_ns": int,
        "landed_ns": int | None,
        "visibility": Literal["everyone", "hosts"] | None,
    }


def test_row_matches_the_table_schema(tmp_path):
    store = RecordLiveCommentStore(tmp_path / "sync.db")
    try:
        info = store._conn.execute("PRAGMA table_info(record_live_comments)").fetchall()
    finally:
        store.close()
    assert [row[1] for row in info] == COLUMNS
    assert [row[1] for row in info if not row[3]] == ["landed_ns", "visibility"]


def test_store_return_hints():
    assert typing.get_type_hints(RecordLiveCommentStore.upsert)["return"] == Mapping[str, Any]
    hint = typing.get_type_hints(RecordLiveCommentStore.get)["return"]
    assert get_args(hint) == (LiveCommentRow, type(None))


def test_store_rows_match_the_closed_type(tmp_path):
    adapter = TypeAdapter(LiveCommentRow)
    store = RecordLiveCommentStore(tmp_path / "sync.db")
    try:
        written = _upsert(store)
        row = store.get("s", "live-a")
        assert type(written) is dict
        assert type(row) is dict
        assert written == row
        assert written is not row
        assert list(row) == COLUMNS
        assert row["landed_ns"] is None
        assert adapter.validate_python(row, strict=True) == row
        store.mark_landed("s", ["live-a"])
        landed = store.get("s", "live-a")
        assert type(landed["landed_ns"]) is int
        assert adapter.validate_python(landed, strict=True) == landed
        assert store.get("s", "live-missing") is None
    finally:
        store.close()


def test_upsert_keeps_the_empty_fallback(tmp_path, monkeypatch):
    store = RecordLiveCommentStore(tmp_path / "sync.db")
    try:
        monkeypatch.setattr(store, "get", lambda *_a: None)
        out = _upsert(store)
    finally:
        store.close()
    assert type(out) is dict
    assert out == {}


def test_offset_hints_are_read_only():
    for fn in (landing_math.session_take_offsets_s, landing_math.take_offsets_s):
        assert typing.get_type_hints(fn)["return"] == Mapping[int, float]
    assert typing.get_type_hints(landing_edits.comment_places)["offsets"] == Mapping[int, float]


def test_offsets_stay_plain_dicts():
    assert type(take_offsets_s([])) is dict
    assert type(take_offsets_s([], alternatives=True)) is dict
